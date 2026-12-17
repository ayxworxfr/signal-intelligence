from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pytest

from conftest import insert_hn_raw, make_source, valid_model_output
from sie.analysis.runner import run_analysis_queue
from sie.bundling import build_bundles
from sie.clock import FixedClock
from sie.db import transaction
from sie.gateway.client import GatewayResult
from sie.process import run_process
from sie.reporting.alerts import send_telegram_alert
from sie.reporting.backup import create_backup, verify_backup
from sie.reporting.daily import generate_daily_report
from sie.reporting.health import check_health, run_health_check
from sie.reporting.source_quality import build_source_quality, render_source_quality_markdown
from sie.reporting.weekly import generate_weekly_report, week_window
from sie.repositories import analyses as analyses_repo
from sie.repositories import jobs as jobs_repo
from sie.repositories import opportunities as opp_repo
from sie.repositories.reporting import daily_counts


def _run_pipeline(conn, clock, settings):
    source = make_source(conn, clock, key="hn", display_name="HN")
    insert_hn_raw(conn, clock, source["id"], external_id="1")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]
    sid = conn.execute("SELECT id FROM normalized_signals").fetchone()[0]
    out = valid_model_output(sid)
    out["bundle_id"] = str(job["bundle_id"])

    class Fake:
        def complete_json(self, **kwargs):
            return GatewayResult(ok=True, content=json.dumps(out), cached=False)
        def close(self): pass

    run_analysis_queue(conn, settings=settings, clock=clock, limit=2, gateway=Fake())
    return source, job, sid


def test_weekly_report_content_and_empty(conn, clock, settings, tmp_path):
    empty = generate_weekly_report(conn, clock=clock, settings=settings)
    assert "暂无满足证据标准" in empty
    assert "来源质量" in empty and "成本摘要" in empty
    assert "本周运转" in empty and "待分析包：0 个" in empty

    source, job, sid = _run_pipeline(conn, clock, settings)
    report = generate_weekly_report(conn, clock=clock, settings=settings)
    assert "Proofreading API for small SaaS teams" in report
    assert "we would pay $400 a month" in report
    assert "https://news.ycombinator.com/item?id=1" in report
    assert "4 项中" in report
    assert "hn" in report

    # Week window is CST ISO week Monday-Sunday converted to UTC.
    start, end, label = week_window("2026-W51", clock)
    assert label == "2026-W51"
    assert start == "2026-12-13T16:00:00Z"
    assert end == "2026-12-20T16:00:00Z"
    outside = generate_weekly_report(conn, clock=clock, settings=settings, week="2026-W10")
    assert "暂无满足证据标准" in outside


def test_weekly_report_sorts_and_caps_at_eight(conn, clock, settings):
    # Insert eight+ opportunities with verified analyses directly through the service helpers.
    source = make_source(conn, clock, key="hn")
    for i in range(10):
        insert_hn_raw(conn, clock, source["id"], external_id=f"e{i}", body=f"Body {i}: We are a small team and we would pay $400 a month for an alternative to manual proofreading. It is too slow and frustrating.", author=f"a{i}")
    run_process(conn, clock=clock, settings=settings, limit=50)
    build_bundles(conn, clock=clock, settings=settings)
    jobs = jobs_repo.list_jobs(conn, "pending")
    sids = [r[0] for r in conn.execute("SELECT id FROM normalized_signals ORDER BY id")]
    outputs = []
    for idx, (job, sid) in enumerate(zip(jobs, sids)):
        out = valid_model_output(sid)
        out["bundle_id"] = str(job["bundle_id"])
        out["opportunity_hypotheses"] = [{"hypothesis": f"Opportunity {idx}", "buyer": "team", "why_now": "now", "key_unknowns": []}]
        outputs.append(GatewayResult(ok=True, content=json.dumps(out), cached=False))

    class Fake:
        def __init__(self):
            self.outputs = list(outputs)
        def complete_json(self, **kwargs):
            return self.outputs.pop(0)
        def close(self): pass

    run_analysis_queue(conn, settings=settings, clock=clock, limit=50, gateway=Fake())
    assert len(opp_repo.list_opportunities(conn)) == 10
    report = generate_weekly_report(conn, clock=clock, settings=settings)
    assert report.count("### ") == 8
    daily = generate_daily_report(conn, clock=clock, settings=settings)
    top = _daily_top_section(daily)
    numbered = [line for line in top if line[:3] in {"1. ", "2. ", "3. ", "4. "}]
    assert [line[:2] for line in numbered] == ["1.", "2.", "3."]
    assert len(top) <= 12


def test_weekly_report_explains_pending_queue_without_candidates(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(conn, clock, source["id"], external_id="pending1")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    report = generate_weekly_report(conn, clock=clock, settings=settings)
    assert "暂无满足证据标准" in report
    assert "本周运转" in report
    assert "待分析包：1 个" in report
    assert "回验未通过：0 个" in report


def _daily_top_section(report: str) -> list[str]:
    start = report.index("## 今日机会 Top 3")
    end = report.find("\n## ", start + 1)
    return report[start:end].splitlines() if end >= 0 else report[start:].splitlines()


def test_daily_report_empty_top_opportunities(conn, clock, settings):
    report = generate_daily_report(conn, clock=clock, settings=settings)
    assert "## 今日机会 Top 3" in report
    assert "今日暂无通过回验的机会（待分析 0 个包）" in report
    section = _daily_top_section(report)
    assert len(section) <= 12


def test_daily_counts_distinct_processed_signals(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(conn, clock, source["id"], external_id="dup-process")
    run_process(conn, clock=clock, settings=settings, limit=10)
    row = conn.execute("SELECT signal_id, processed_at FROM processing_results").fetchone()
    conn.execute(
        """
        INSERT INTO processing_results (
          signal_id, filter_status, filter_reason, category_json, e_grade,
          e_grade_reason, filter_rule_version, tag_rule_version,
          classification_version, processed_at
        ) VALUES (?, 'rejected', 'test', '[]', 'E0', 'test', 'filters-old', 'tags-old', 'cls-v1', ?)
        """,
        (row["signal_id"], row["processed_at"]),
    )
    counts = daily_counts(conn, "2000-01-01T00:00:00Z")
    assert counts["processing_results"] == 1


def test_daily_report_top_opportunities_include_summary_and_first_link(conn, clock, settings):
    source, job, sid = _run_pipeline(conn, clock, settings)
    long_summary = "A" * 120
    conn.execute("UPDATE opportunities SET summary = ?", (long_summary,))
    conn.commit()
    report = generate_daily_report(conn, clock=clock, settings=settings)
    assert "Proofreading API for small SaaS teams" in report
    assert "展示分" in report
    assert "https://news.ycombinator.com/item?id=1" in report
    assert "[原文](https://news.ycombinator.com/item?id=1)" in report
    assert "A" * 80 not in report
    assert "…" in report
    section = _daily_top_section(report)
    assert len(section) <= 12


def test_source_quality_and_health(conn, clock, settings):
    source, job, sid = _run_pipeline(conn, clock, settings)
    rows = build_source_quality(conn)
    assert len(rows) == 1
    row = rows[0]
    assert row["source_key"] == "hn"
    assert row["accepted_signals"] == 1
    assert row["grade_distribution"]["E2"] == 1
    assert row["effective_commercial_ratio"] == 1.0
    assert row["e2_plus_ratio"] == 1.0
    md = render_source_quality_markdown(rows)
    assert "hn" in md and "来源质量" in md
    assert "有效商业信号比例" in md and "E2+ 占比" in md

    report = check_health(conn, clock)
    assert report.ok, [i.code for i in report.issues]

    old_clock = FixedClock(datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc))
    stale = check_health(conn, old_clock)
    codes = {i.code for i in stale.issues}
    assert "no_recent_raw_signals" in codes

    # old pending job
    conn.execute(
        "INSERT INTO analysis_jobs (bundle_id, prompt_version, schema_version, model_name, input_hash, task_type, status, priority_key, create_time) "
        "VALUES (?, 'v1', 'v1', 'm', 'old', 'full', 'pending', 1, '2026-12-16T00:00:00Z')",
        (job["bundle_id"],),
    )
    assert "old_pending_jobs" in {i.code for i in check_health(conn, clock).issues}

    # expired lease
    conn.execute(
        "INSERT INTO analysis_jobs (bundle_id, prompt_version, schema_version, model_name, input_hash, task_type, status, priority_key, create_time, lease_expires_at, heartbeat_at) "
        "VALUES (?, 'v1', 'v1', 'm', 'lease', 'full', 'processing', 1, ?, '2026-12-17T11:00:00Z', '2026-12-17T11:00:00Z')",
        (job["bundle_id"], clock.now_iso()),
    )
    assert "stale_leases" in {i.code for i in check_health(conn, clock).issues}


def test_telegram_alert_behaviour():
    result = send_telegram_alert("hello", None)
    assert result.sent is False and result.reason == "telegram_not_configured"

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"ok": True})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    result = send_telegram_alert("alert text", token="123:secret", chat_id="42", http_client=client)
    assert result.sent is True
    assert seen["body"]["chat_id"] == "42"
    assert seen["body"]["text"] == "alert text"
    assert "secret" not in result.reason if result.reason else True

    def failing(request):
        return httpx.Response(500)

    client2 = httpx.Client(transport=httpx.MockTransport(failing))
    result2 = send_telegram_alert("x", token="t", chat_id="1", http_client=client2)
    assert result2.sent is False


def test_backup_create_verify_tamper_and_retention(tmp_path, clock, settings, conn):
    # Make settings backup dir under tmp_path
    _run_pipeline(conn, clock, settings)
    result = create_backup(conn, clock=clock, backup_dir=tmp_path / "backup", retain=14)
    assert result.path and result.path.exists()
    assert result.integrity_ok
    verify = verify_backup(conn, result.path)
    assert verify.ok

    # Retention removes older files beyond retain count/date.
    backup_dir = tmp_path / "backup"
    for day in ("2026-11-01", "2026-11-02", "2026-12-17"):
        p = backup_dir / f"sie-{day}.db"
        if not p.exists():
            sqlite3.connect(p).close()
    result2 = create_backup(conn, clock=clock, backup_dir=backup_dir, retain=2)
    remaining = sorted(p.name for p in backup_dir.glob("sie-*.db"))
    assert len(remaining) <= 2

    # Tamper with the backup and verify detects row count difference.
    tampered = backup_dir / "sie-2026-12-17.db"
    if not tampered.exists():
        tampered = result.path
    conn2 = sqlite3.connect(str(tampered))
    conn2.execute("DELETE FROM sources")
    conn2.commit()
    conn2.close()
    check = verify_backup(conn, tampered)
    assert not check.ok
    assert "sources" in check.differences

    dry = create_backup(conn, clock=clock, backup_dir=tmp_path / "dry", dry_run=True)
    assert dry.path is None and not (tmp_path / "dry").exists()


def test_health_unprocessed_backlog_threshold_and_clearance(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    old = "2026-12-17T09:00:00Z"
    with transaction(conn):
        conn.executemany(
            "INSERT INTO raw_signals (source_id, external_id, fetched_at, content_hash, payload_json) "
            "VALUES (?, ?, ?, 'h', '{}')",
            [(source["id"], f"old-{i}", old) for i in range(1000)],
        )
    at_threshold = {i.code for i in check_health(conn, clock).issues}
    assert "unprocessed_backlog" not in at_threshold

    with transaction(conn):
        conn.execute(
            "INSERT INTO raw_signals (source_id, external_id, fetched_at, content_hash, payload_json) "
            "VALUES (?, ?, ?, 'h', '{}')",
            (source["id"], "old-over", old),
        )
    report = check_health(conn, clock)
    backlog = next(issue for issue in report.issues if issue.code == "unprocessed_backlog")
    assert backlog.count == 1001
    assert "1001 raw signals unprocessed for more than 2h" == backlog.message

    with transaction(conn):
        conn.execute(
            """
            INSERT INTO normalized_signals (
              raw_id, normalization_version, external_id, body, collected_at,
              content_hash, create_time
            )
            SELECT id, 'norm-v1', external_id, 'processed body', fetched_at,
                   content_hash, fetched_at
            FROM raw_signals
            """
        )
        conn.execute(
            """
            INSERT INTO processing_results (
              signal_id, filter_status, filter_reason, category_json, e_grade,
              e_grade_reason, filter_rule_version, tag_rule_version,
              classification_version, processed_at
            )
            SELECT id, 'rejected', 'weak_commercial_signal', '[]', 'E0',
                   'none', 'filters-v3', 'tags-v2', 'class-v1', '2026-12-17T12:00:00Z'
            FROM normalized_signals
            """
        )
    cleared = {i.code for i in check_health(conn, clock).issues}
    assert "unprocessed_backlog" not in cleared


def test_health_alert_not_configured_does_not_raise(conn, clock, settings):
    settings.telegram_bot_token = None
    settings.telegram_chat_id = None
    report = run_health_check(conn, clock, settings)
    assert not report.ok
    assert report.alert_sent is False
