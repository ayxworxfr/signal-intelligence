from __future__ import annotations

import json
import re
import time

import pytest

from conftest import insert_hn_raw, make_source, valid_model_output
from sie.analysis.prompt import build_messages, load_template, template_path
from sie.analysis.runner import LeaseHeartbeat, claim_job, run_analysis_queue
from sie.bundling import build_bundles
from sie.errors import ConfigError
from sie.gateway.client import GatewayResult
from sie.gateway.usage import estimate_messages_tokens
from sie.process import run_process
from sie.repositories import analyses as analyses_repo
from sie.repositories import bundles as bundles_repo
from sie.repositories import jobs as jobs_repo


class FakeGateway:
    def __init__(self, outputs=None, *, result=None):
        self.outputs = list(outputs or [])
        self.result = result
        self.calls = []

    def complete_json(self, **kwargs):
        self.calls.append(kwargs)
        if self.result is not None:
            return self.result
        if self.outputs:
            output = self.outputs.pop(0)
            if isinstance(output, GatewayResult):
                return output
            return GatewayResult(ok=True, content=json.dumps(output), cached=False, prompt_tokens=200, completion_tokens=100, cost_usd=0.001)
        raise AssertionError("no scripted output")

    def close(self):
        pass


def prepare_one_job(conn, clock, settings, *, body=None, author="alice", external_id="1"):
    source = make_source(conn, clock, key="hn", display_name="HN")
    if body is None:
        body = "We are a small team and we would pay $400 a month for an alternative to manual proofreading. It is too slow and frustrating."
    insert_hn_raw(conn, clock, source["id"], external_id=external_id, body=body, author=author)
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]
    signal_id = conn.execute("SELECT id FROM normalized_signals ORDER BY id LIMIT 1").fetchone()[0]
    return job, int(signal_id)


def test_runner_verified_path_writes_analysis_evidence_and_opportunity(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    output = valid_model_output(signal_id)
    gw = FakeGateway([output])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.succeeded == 1
    job_row = jobs_repo.get_job(conn, job["id"])
    assert job_row["status"] == "succeeded"
    assert job_row["attempts"] == 1
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_status"] == "verified"
    assert len(analyses_repo.list_evidence_for_analysis(conn, analysis["id"])) == 3
    assert conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM opportunity_signals").fetchone()[0] == 1
    # default opportunities candidate V0
    opp = conn.execute("SELECT * FROM opportunities").fetchone()
    assert opp["status"] == "candidate" and opp["v_grade"] == "V0"


def test_runner_uses_v2_prompt_and_missing_template_is_an_error(conn, clock, settings):
    settings.prompt_version = "v2"
    job, signal_id = prepare_one_job(conn, clock, settings)
    assert job["prompt_version"] == "v2"
    v2 = load_template(settings, "v2")
    assert template_path(settings).name == "analysis_v2.txt"
    assert "Output budget" in v2
    assert "never exceed 2500 tokens" in v2
    assert "{{task_type}}" in v2 and "{{bundle_json}}" in v2 and "{{previous_analysis}}" in v2
    with pytest.raises(ConfigError):
        load_template(settings, "missing")

    gw = FakeGateway([valid_model_output(signal_id)])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.succeeded == 1
    prompt_text = gw.calls[0]["messages"][1]["content"]
    assert "Output budget" in prompt_text
    assert "Task type: full" in prompt_text


def test_long_content_body_is_truncated_to_fit_input_budget(conn, clock, settings):
    source = make_source(conn, clock, key="latent_space_rss", kind="feed", route="content")
    body = (
        "Our team pays $500 monthly for a manual reporting workflow that keeps losing data. "
        * 600
    )
    insert_hn_raw(conn, clock, source["id"], external_id="long-form", body=body, author="alice")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]
    bundle = bundles_repo.get_bundle(conn, int(job["bundle_id"]))
    messages = build_messages(conn, bundle, task_type="full", settings=settings)
    prompt = messages[1]["content"]
    assert "正文已截断" in prompt
    assert len(prompt) < 22000
    assert estimate_messages_tokens(messages) <= settings.max_input_tokens


def test_runner_validation_failure_backoff_then_needs_review(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    bad = valid_model_output(signal_id)
    bad["evidence_grade"] = "E3"
    gw = FakeGateway([bad, bad, bad])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.retried == 1
    assert stats.needs_review == 0
    assert len(gw.calls) == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["next_attempt_at"] == "2026-12-17T12:00:05Z"

    clock.advance(seconds=5)
    stats2 = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats2.retried == 1
    assert len(gw.calls) == 2
    assert jobs_repo.get_job(conn, job["id"])["next_attempt_at"] == "2026-12-17T12:00:15Z"

    clock.advance(seconds=10)
    stats3 = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats3.needs_review == 1
    assert len(gw.calls) == 3
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "needs_review"
    assert row["attempts"] == 3
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_status"] == "needs_review"
    assert analysis["review_reason"]
    assert conn.execute("SELECT COUNT(*) FROM evidence_items").fetchone()[0] == 0


def _drain_with_backoff(conn, clock, settings, gw):
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    for _ in range(2):
        clock.advance(seconds=float(settings.validation_retry_max_seconds))
        stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    return stats


def test_runner_evidence_failure_becomes_needs_review(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    bad = valid_model_output(signal_id, quote="fabricated quote that is definitely not in the original body")
    gw = FakeGateway([bad, bad, bad])
    stats = _drain_with_backoff(conn, clock, settings, gw)
    assert stats.needs_review == 1
    assert conn.execute("SELECT COUNT(*) FROM evidence_items").fetchone()[0] == 0
    assert jobs_repo.get_job(conn, job["id"])["status"] == "needs_review"


def test_runner_inference_amount_and_single_author_high_confidence_fail(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    bad_amount = valid_model_output(signal_id)
    bad_amount["inferences"] = [{"statement": "Their budget is $5000", "basis_signal_ids": [signal_id], "confidence": "medium"}]
    gw = FakeGateway([bad_amount, bad_amount, bad_amount])
    stats = _drain_with_backoff(conn, clock, settings, gw)
    assert stats.needs_review == 1
    assert "amount" in (analyses_repo.list_analyses(conn)[0]["review_reason"] or "") or "budget" in (analyses_repo.list_analyses(conn)[0]["review_reason"] or "")


def test_lease_heartbeat_uses_independent_connection_in_thread(conn, clock, settings):
    job, _ = prepare_one_job(conn, clock, settings)
    claimed = claim_job(conn, owner="worker-hb", clock=clock, settings=settings)
    assert claimed is not None
    heartbeat = LeaseHeartbeat(
        settings.db_path,
        job_id=int(job["id"]),
        owner="worker-hb",
        clock=clock,
        interval_seconds=0.05,
        lease_minutes=10,
    )
    heartbeat.start()
    try:
        time.sleep(0.15)
        assert heartbeat._thread is not None and heartbeat._thread.is_alive()
        clock.advance(seconds=30)
        expected = clock.now_iso()
        deadline = time.monotonic() + 2.0
        row = None
        while time.monotonic() < deadline:
            row = jobs_repo.get_job(conn, int(job["id"]))
            if row and row["heartbeat_at"] == expected:
                break
            time.sleep(0.03)
        assert row is not None
        assert row["heartbeat_at"] == expected
        assert row["lease_expires_at"] == "2026-12-17T12:10:30Z"
        assert heartbeat._thread.is_alive()
    finally:
        heartbeat.stop()
    assert not heartbeat._thread.is_alive()


def test_runner_permanent_4xx_fails_without_retry(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    gw = FakeGateway(result=GatewayResult(ok=False, retryable=False, error_code="http_401", http_status=401))
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.failed == 1
    assert len(gw.calls) == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "failed"
    assert row["attempts"] == 1
    assert row["last_error"] == "http_401"


def test_runner_dry_run_does_not_claim(conn, clock, settings):
    job, _ = prepare_one_job(conn, clock, settings)
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=FakeGateway(), dry_run=True)
    assert stats.dry_run
    assert stats.claimable == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "pending"
    assert row["attempts"] == 0


def test_runner_cache_hit_path(conn, clock, settings):
    job, signal_id = prepare_one_job(conn, clock, settings)
    output = valid_model_output(signal_id)
    gw = FakeGateway([GatewayResult(ok=True, content=json.dumps(output), cached=True)])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.succeeded == 1
    assert stats.cache_hits == 1
    assert analyses_repo.list_analyses(conn)[0]["review_status"] == "verified"


def test_runner_truncated_output_does_not_retry(conn, clock, settings):
    job, _ = prepare_one_job(conn, clock, settings)
    gw = FakeGateway(
        [
            GatewayResult(
                ok=True,
                content='{"finding_summary": "cut off',
                cached=False,
                prompt_tokens=200,
                completion_tokens=3000,
                cost_usd=0.005,
                finish_reason="length",
            )
        ]
    )
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.retried == 0
    assert stats.needs_review == 1
    assert len(gw.calls) == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "needs_review"
    assert row["attempts"] == 1
    analysis = analyses_repo.list_analyses(conn)[0]
    assert analysis["review_status"] == "needs_review"


def test_content_single_validation_failure_does_not_retry(conn, clock, settings):
    source = make_source(conn, clock, key="woshipm_rss", kind="feed", route="content")
    insert_hn_raw(
        conn,
        clock,
        source["id"],
        external_id="content-single-fail",
        body="Our company needs to build an automated invoice integration for our team and internal reporting workflows.",
        author="alice",
    )
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]
    signal_id = conn.execute("SELECT id FROM normalized_signals ORDER BY id LIMIT 1").fetchone()[0]

    bad = valid_model_output(int(signal_id), quote="this quote is not present in the signal body at all")
    gw = FakeGateway([bad, bad, bad])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.retried == 0
    assert stats.needs_review == 1
    assert len(gw.calls) == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "needs_review"
    assert row["attempts"] == 1

    clock.advance(seconds=float(settings.validation_retry_max_seconds))
    again = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert again.claimed == 0
    assert len(gw.calls) == 1


def test_incremental_cluster_analysis_only_sends_new_members(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    body_a = (
        "Our accounting team wastes hours every week manually reconciling invoices inside spreadsheets. "
        "The billing software offers no automation, so staff retype payment records by hand."
    )
    body_b = (
        "Our accounting team wastes hours every week manually reconciling invoices inside spreadsheets. "
        "The billing software offers no automation, so staff retype payment records by hand daily."
    )
    body_c = (
        "Our accounting team wastes hours every week manually reconciling invoices inside spreadsheets. "
        "The billing software offers no automation, so staff retype payment records by hand each day."
    )
    insert_hn_raw(conn, clock, source["id"], external_id="inc-a", body=body_a, author="alice")
    insert_hn_raw(conn, clock, source["id"], external_id="inc-b", body=body_b, author="bob")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    first_bundle = bundles_repo.list_bundles(conn)[0]
    first_members = bundles_repo.get_members(conn, first_bundle["id"])
    quote = "Our accounting team wastes hours every week manually reconciling invoices inside spreadsheets"
    first_output = valid_model_output(first_members[0], quote=quote)
    first_output["buyer_segments"][0]["evidence"][0]["quote"] = quote
    first_output["commercial_evidence"]["spending"][0]["quote"] = quote
    gw = FakeGateway([first_output])
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.succeeded == 1
    assert len(gw.calls) == 1

    insert_hn_raw(conn, clock, source["id"], external_id="inc-c", body=body_c, author="carol")
    run_process(conn, clock=clock, settings=settings, limit=10)
    rebuild = build_bundles(conn, clock=clock, settings=settings)
    assert rebuild.clusters_created == 1
    assert rebuild.superseded == 1
    new_job = jobs_repo.list_jobs(conn, "pending")[0]
    assert new_job["task_type"] == "incremental"
    active = [b for b in bundles_repo.list_bundles(conn) if b["status"] == "active"][0]
    new_member = sorted(set(bundles_repo.get_members(conn, active["id"])) - set(first_members))[0]

    second_output = valid_model_output(new_member, quote=quote)
    second_output["buyer_segments"][0]["evidence"][0]["quote"] = quote
    second_output["commercial_evidence"]["spending"][0]["quote"] = quote
    gw2 = FakeGateway([second_output])
    stats2 = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw2)
    assert stats2.succeeded == 1
    assert gw2.calls[-1]["task_type"] == "incremental"
    prompt = gw2.calls[-1]["messages"][1]["content"]
    match = re.search(r"Bundle:\n(\{.*?\})\nPrevious verified analysis", prompt, re.S)
    assert match
    payload = json.loads(match.group(1))
    assert [signal["signal_id"] for signal in payload["signals"]] == [new_member]
    assert "Small teams pay for manual proofreading" in prompt


def test_runner_enforces_content_daily_job_limit_at_claim_time(conn, clock, settings):
    source = make_source(conn, clock, key="huxiu_rss", kind="feed", route="content")
    insert_hn_raw(
        conn,
        clock,
        source["id"],
        external_id="content-runner-1",
        body="Our company needs to build an automated invoice integration for our team and internal reporting workflows.",
        author="alice",
    )
    insert_hn_raw(
        conn,
        clock,
        source["id"],
        external_id="content-runner-2",
        body="Our clinic wants a simple way to coordinate appointment reminders across front desk staff and nurses.",
        author="bob",
    )
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    assert len(jobs_repo.list_jobs(conn)) == 2

    settings.content_daily_job_limit = 1
    gw = FakeGateway(result=GatewayResult(ok=False, retryable=False, error_code="http_401", http_status=401))
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.claimed == 1
    assert stats.failed == 1
    statuses = sorted(row["status"] for row in jobs_repo.list_jobs(conn))
    assert statuses == ["failed", "pending"]


def test_runner_enforces_per_source_content_daily_job_limit_at_claim_time(conn, clock, settings):
    huxiu = make_source(conn, clock, key="huxiu_rss", kind="feed", route="content")
    woshipm = make_source(conn, clock, key="woshipm_rss", kind="feed", route="content")
    insert_hn_raw(
        conn, clock, huxiu["id"], external_id="huxiu-runner-1",
        body="Our team pays $400 a month for a spreadsheet subscription to track customer orders every week, and the entries are often wrong.",
        author="alice",
    )
    insert_hn_raw(
        conn, clock, huxiu["id"], external_id="huxiu-runner-2",
        body="We spend $500 monthly on a legacy billing service that keeps losing our invoices and support is slow.",
        author="bob",
    )
    insert_hn_raw(
        conn, clock, woshipm["id"], external_id="woshipm-runner-1",
        body="Our company needs to build an automated invoice integration for our team and internal reporting workflows.",
        author="carol",
    )
    run_process(conn, clock=clock, settings=settings, limit=20)
    build_bundles(conn, clock=clock, settings=settings)
    assert len(jobs_repo.list_jobs(conn)) == 3

    conn.execute(
        "UPDATE sources SET content_daily_job_limit = 1 WHERE source_key = 'huxiu_rss'"
    )
    conn.commit()

    gw = FakeGateway(result=GatewayResult(ok=False, retryable=False, error_code="http_401", http_status=401))
    stats = run_analysis_queue(conn, settings=settings, clock=clock, limit=5, gateway=gw)
    assert stats.claimed == 2
    assert stats.failed == 2
    rows = conn.execute(
        """
        SELECT s.source_key, j.status, COUNT(*) AS n
        FROM analysis_jobs j
        JOIN bundle_members bm ON bm.bundle_id = j.bundle_id
        JOIN normalized_signals n ON n.id = bm.signal_id
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        GROUP BY s.source_key, j.status
        """
    ).fetchall()
    counts = {(row["source_key"], row["status"]): row["n"] for row in rows}
    assert counts.get(("huxiu_rss", "failed")) == 1
    assert counts.get(("huxiu_rss", "pending")) == 1
    assert counts.get(("woshipm_rss", "failed")) == 1


def test_claim_skips_jobs_for_non_active_bundles(conn, clock, settings):
    stale_job, signal_id = prepare_one_job(conn, clock, settings)

    active_bundle_id = bundles_repo.insert_bundle(
        conn,
        bundle_key="active-other-bundle",
        bundle_type="single",
        cluster_key=None,
        algorithm_version="v1",
        input_hash="hash-active-other",
        window_start=clock.now_iso(),
        window_end=clock.now_iso(),
        member_ids=[signal_id],
        author_count=1,
        source_count=1,
        max_e_grade="E3",
        priority_key=1,
        create_time=clock.now_iso(),
    )
    active_job_id = jobs_repo.create_job(
        conn,
        bundle_id=active_bundle_id,
        prompt_version=settings.prompt_version,
        schema_version=settings.schema_version,
        model_name=settings.model_name,
        input_hash="hash-active-other",
        task_type="full",
        priority_key=1,
        create_time=clock.now_iso(),
    )

    # Simulate a superseded bundle whose old pending job was never cancelled.
    bundles_repo.supersede_bundles(conn, [int(stale_job["bundle_id"])])
    assert jobs_repo.get_job(conn, stale_job["id"])["status"] == "pending"

    dry = run_analysis_queue(
        conn, settings=settings, clock=clock, limit=5, gateway=FakeGateway(), dry_run=True
    )
    assert dry.claimable == 1

    claimed = claim_job(conn, owner="worker-test", clock=clock, settings=settings)
    assert claimed is not None
    assert int(claimed["id"]) == active_job_id
    assert claim_job(conn, owner="worker-test", clock=clock, settings=settings) is None
    # Claiming must not rewrite or cancel the superseded bundle's existing job.
    assert jobs_repo.get_job(conn, stale_job["id"])["status"] == "pending"
