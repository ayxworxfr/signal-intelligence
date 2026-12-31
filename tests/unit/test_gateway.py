from __future__ import annotations

import json

import httpx
import pytest

from conftest import make_source
from sie.errors import BudgetGateError, ConfigError
from sie.gateway.budget import budget_status, check_budget
from sie.gateway.cache import lookup_cache
from sie.gateway.client import AiGateway
from sie.gateway.usage import budget_window, compute_cost_usd, estimate_tokens
from sie.repositories import analyses as analyses_repo


def _gateway(conn, clock, settings, handler, *, sleeps=None, max_retries=3):
    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport)
    recorded = sleeps if sleeps is not None else []
    gw = AiGateway(
        conn,
        settings=settings,
        clock=clock,
        http_client=client,
        sleep=lambda s: recorded.append(s),
        monotonic=lambda: 1.0,
        max_retries=max_retries,
    )
    return gw


def test_token_estimate_and_cost():
    assert estimate_tokens("") == 0
    assert estimate_tokens("abcd") == 1
    assert estimate_tokens("你好") == 2
    assert estimate_tokens("abcd你好") == 3
    cost = compute_cost_usd(1_000_000, 0, input_price_per_mtok=0.30, output_price_per_mtok=1.20)
    assert cost == 0.3
    cost2 = compute_cost_usd(0, 1_000_000, input_price_per_mtok=0.30, output_price_per_mtok=1.20)
    assert cost2 == 1.2


def test_successful_call_records_usage_and_redacts_key(conn, clock, settings):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        assert request.headers["authorization"].startswith("Bearer ")
        body = json.loads(request.content)
        assert body["response_format"] == {"type": "json_object"}
        assert body["temperature"] == 0
        assert body["max_tokens"] == 3000
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({"ok": True})}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 400, "prompt_cache_hit_tokens": 100},
            },
        )

    gw = _gateway(conn, clock, settings, handler)
    result = gw.complete_json(job_id=None, task_type="full", input_hash="h1", prompt_text="analyze this")
    assert result.ok and not result.cached
    assert result.finish_reason == "stop"
    assert json.loads(result.content) == {"ok": True}
    assert calls["n"] == 1
    usage = conn.execute("SELECT * FROM ai_usage").fetchall()
    assert len(usage) == 1
    row = dict(usage[0])
    assert row["prompt_tokens"] == 1000
    assert row["completion_tokens"] == 400
    assert row["cached_tokens"] == 100
    assert row["cache_hit"] == 0
    assert row["http_status"] == 200
    assert row["cost_usd"] > 0


def test_max_output_tokens_follows_settings(conn, clock, settings):
    settings.max_output_tokens = 4096
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "{}"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )

    gw = _gateway(conn, clock, settings, handler)
    result = gw.complete_json(job_id=None, task_type="full", input_hash="h-max-out", prompt_text="x")
    assert result.ok
    assert seen["body"]["max_tokens"] == 4096


def test_retry_429_then_success(conn, clock, settings):
    responses = [429, 200]
    sleeps: list[float] = []

    def handler(request):
        status = responses.pop(0)
        if status == 429:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 10, "completion_tokens": 5}})

    gw = _gateway(conn, clock, settings, handler, sleeps=sleeps)
    result = gw.complete_json(job_id=None, task_type="full", input_hash="h-retry", prompt_text="x")
    assert result.ok
    assert sleeps == [2.0]
    rows = conn.execute("SELECT * FROM ai_usage ORDER BY id").fetchall()
    assert len(rows) == 2
    assert rows[0]["error_code"] == "http_429"
    assert rows[1]["http_status"] == 200


def test_5xx_exhausts_retries_and_records_each_request(conn, clock, settings):
    sleeps: list[float] = []
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(500, json={"error": {"message": "server down"}})

    gw = _gateway(conn, clock, settings, handler, sleeps=sleeps, max_retries=3)
    result = gw.complete_json(job_id=None, task_type="full", input_hash="h-500", prompt_text="x")
    assert not result.ok
    assert result.retryable is True
    assert calls["n"] == 4
    assert sleeps == [2.0, 4.0, 8.0]
    assert len(conn.execute("SELECT * FROM ai_usage").fetchall()) == 4


def test_non_retryable_4xx(conn, clock, settings):
    calls = {"n": 0}
    sleeps: list[float] = []

    def handler(request):
        calls["n"] += 1
        return httpx.Response(400, json={"error": {"message": "bad request"}})

    gw = _gateway(conn, clock, settings, handler, sleeps=sleeps)
    result = gw.complete_json(job_id=None, task_type="full", input_hash="h-400", prompt_text="x")
    assert not result.ok
    assert result.retryable is False
    assert calls["n"] == 1
    assert sleeps == []
    row = dict(conn.execute("SELECT * FROM ai_usage").fetchone())
    assert row["http_status"] == 400
    assert row["error_code"] == "http_400"


def _create_bundle_and_job(conn, clock, *, bundle_key="bk", input_hash="h-cache"):
    source = make_source(conn, clock, key=f"src-{bundle_key}")
    conn.execute(
        "INSERT INTO raw_signals (source_id, external_id, fetched_at, content_hash, payload_json) VALUES (?, ?, ?, 'h', '{}')",
        (source["id"], bundle_key, clock.now_iso()),
    )
    raw_id = conn.execute("SELECT id FROM raw_signals WHERE external_id=?", (bundle_key,)).fetchone()[0]
    conn.execute(
        "INSERT INTO normalized_signals (raw_id, normalization_version, external_id, body, collected_at, content_hash, create_time) "
        "VALUES (?, 'norm-v1', ?, 'body text long enough for quote', ?, 'h', ?)",
        (raw_id, bundle_key, clock.now_iso(), clock.now_iso()),
    )
    signal_id = conn.execute("SELECT id FROM normalized_signals WHERE external_id=?", (bundle_key,)).fetchone()[0]
    conn.execute(
        "INSERT INTO signal_bundles (bundle_key, bundle_type, algorithm_version, input_hash, window_start, window_end, member_count, author_count, source_count, max_e_grade, priority_key, create_time) "
        "VALUES (?, 'single', 'bundle-v1', ?, ?, ?, 1, 1, 1, 'E0', 1, ?)",
        (bundle_key, input_hash, clock.now_iso(), clock.now_iso(), clock.now_iso()),
    )
    bundle_id = conn.execute("SELECT id FROM signal_bundles WHERE bundle_key=?", (bundle_key,)).fetchone()[0]
    conn.execute("INSERT INTO bundle_members (bundle_id, signal_id) VALUES (?, ?)", (bundle_id, signal_id))
    conn.execute(
        "INSERT INTO analysis_jobs (bundle_id, prompt_version, schema_version, model_name, input_hash, task_type, status, priority_key, create_time) "
        "VALUES (?, ?, ?, ?, ?, 'full', 'succeeded', 1, ?)",
        (bundle_id, settings_prompt := "v1", "v1", "deepseek-chat", input_hash, clock.now_iso()),
    )
    job_id = conn.execute("SELECT id FROM analysis_jobs ORDER BY id DESC LIMIT 1").fetchone()[0]
    conn.execute(
        "INSERT INTO analyses (job_id, bundle_id, prompt_version, schema_version, model_name, input_hash, output_json, review_status, create_time) "
        "VALUES (?, ?, 'v1', 'v1', 'deepseek-chat', ?, '{\"cached\":true}', 'verified', ?)",
        (job_id, bundle_id, input_hash, clock.now_iso()),
    )
    return job_id, bundle_id


def test_cache_hit_skips_http_and_records_zero_cost(conn, clock, settings):
    _create_bundle_and_job(conn, clock)
    called = {"n": 0}

    def handler(request):
        called["n"] += 1
        return httpx.Response(500)

    gw = _gateway(conn, clock, settings, handler)
    result = gw.complete_json(job_id=None, task_type="full", input_hash="h-cache", prompt_text="x", prompt_version="v1")
    assert result.ok and result.cached
    assert json.loads(result.content) == {"cached": True}
    assert called["n"] == 0
    row = dict(conn.execute("SELECT * FROM ai_usage ORDER BY id DESC LIMIT 1").fetchone())
    assert row["cache_hit"] == 1
    assert row["cost_usd"] == 0
    assert lookup_cache(
        conn,
        input_hash="h-cache",
        prompt_version="v1",
        model_name="deepseek-chat",
        task_type="full",
        schema_version="v1",
    ) is not None


def test_budget_gates_and_single_alert(conn, clock, settings):
    # daily call limit
    settings.daily_call_limit = 1
    analyses_repo.insert_ai_usage(
        conn, job_id=None, model_name="deepseek-chat", cost_usd=0.01, cache_hit=False,
        http_status=200, create_time=clock.now_iso(),
    )
    status = budget_status(conn, clock, settings)
    assert status.daily_calls == 1
    alerts: list[str] = []
    gw = AiGateway(
        conn,
        settings=settings,
        clock=clock,
        http_client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))),
        alert_fn=alerts.append,
    )
    with pytest.raises(BudgetGateError) as exc:
        gw.complete_json(job_id=None, task_type="full", input_hash="h-budget1", prompt_text="x")
    assert exc.value.reason == "daily_call_limit"
    with pytest.raises(BudgetGateError):
        gw.complete_json(job_id=None, task_type="full", input_hash="h-budget2", prompt_text="x")
    assert len(alerts) == 1

    # monthly cost limit
    settings.daily_call_limit = 200
    settings.monthly_usd_limit = 8.0
    conn.execute("DELETE FROM ai_usage")
    analyses_repo.insert_ai_usage(
        conn, job_id=None, model_name="deepseek-chat", cost_usd=8.0, cache_hit=False,
        http_status=200, create_time=clock.now_iso(),
    )
    with pytest.raises(BudgetGateError) as exc:
        check_budget(conn, clock, settings, input_tokens=10)
    assert exc.value.reason == "monthly_cost_limit"

    # input token cap
    settings.monthly_usd_limit = 100.0
    with pytest.raises(BudgetGateError) as exc:
        check_budget(conn, clock, settings, input_tokens=30001)
    assert exc.value.reason == "input_tokens_exceeded"


def test_missing_model_key_raises_config_error(conn, clock, settings):
    settings.deepseek_api_key = None
    gw = _gateway(conn, clock, settings, lambda r: httpx.Response(200))
    with pytest.raises(ConfigError):
        gw.complete_json(job_id=None, task_type="full", input_hash="h-nokey", prompt_text="x")


def test_budget_window_cst(conn, clock):
    window = budget_window(clock.now())
    # 2026-12-17 20:00 CST -> day start 2026-12-16T16:00Z; month start 2026-11-30T16:00Z
    assert window.day_start_iso == "2026-12-16T16:00:00Z"
    assert window.month_start_iso == "2026-11-30T16:00:00Z"
