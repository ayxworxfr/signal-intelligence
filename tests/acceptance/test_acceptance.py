from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import httpx

from conftest import insert_hn_raw, make_source, valid_model_output
from sie.analysis.runner import run_analysis_queue
from sie.bundling import build_bundles
from sie.clock import FixedClock
from sie.config import load_settings
from sie.db import connect, table_counts
from sie.gateway.client import GatewayResult
from sie.migrations import apply_migrations
from sie.repositories import analyses as analyses_repo
from sie.repositories import jobs as jobs_repo
from sie.repositories import sources as sources_repo
from sie.reporting.backup import create_backup, verify_backup
from sie.sources.hn import HNAdapter
from sie.sources.http import HttpClient
from sie.sources.ingest import collect_source
from sie.process import run_process


def test_acceptance_migrations_twice(tmp_path):
    db_path = tmp_path / "sie.db"
    apply_migrations(db_path)
    first = connect(db_path)
    schema1 = [tuple(r) for r in first.execute("SELECT name, sql FROM sqlite_master ORDER BY name")]
    count1 = table_counts(first)
    first.close()
    second_report = apply_migrations(db_path)
    assert second_report.applied == []
    second = connect(db_path)
    schema2 = [tuple(r) for r in second.execute("SELECT name, sql FROM sqlite_master ORDER BY name")]
    assert table_counts(second) == count1
    assert schema2 == schema1
    second.close()


def test_acceptance_network_failure_leaves_no_partial_rows(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    other = make_source(conn, clock, key="stackexchange")

    def handler(request):
        raise httpx.TimeoutException("timeout", request=request)

    http = HttpClient(client=httpx.Client(transport=httpx.MockTransport(handler)))
    stats = collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=http, limit=10)
    assert stats.status == "failed"
    assert conn.execute("SELECT COUNT(*) FROM raw_signals").fetchone()[0] == 0
    runs = sources_repo.list_source_runs(conn)
    assert len(runs) == 1 and runs[0]["status"] == "failed"
    # Other sources remain unaffected and enabled.
    assert sources_repo.get_source(conn, "stackexchange")["enabled"] == 1


def test_acceptance_lease_expiry_reclaim_and_no_duplicate_results(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(conn, clock, source["id"], external_id="1")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]
    first = jobs_repo.claim_job(conn, owner="dead-worker", now_iso=clock.now_iso(), lease_minutes=10, max_attempts=3)
    assert first is not None
    # Simulate a dead worker: lease expires 10+ minutes later.
    later = FixedClock(clock.now().replace(minute=11))
    sid = conn.execute("SELECT id FROM normalized_signals").fetchone()[0]
    out = valid_model_output(sid)
    out["bundle_id"] = str(job["bundle_id"])

    class Fake:
        def complete_json(self, **kwargs):
            return GatewayResult(ok=True, content=json.dumps(out), cached=False)
        def close(self): pass

    stats = run_analysis_queue(conn, settings=settings, clock=later, limit=5, gateway=Fake())
    assert stats.succeeded == 1
    row = jobs_repo.get_job(conn, job["id"])
    assert row["status"] == "succeeded"
    assert row["attempts"] == 2
    assert conn.execute("SELECT COUNT(*) FROM analyses").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM evidence_items").fetchone()[0] == 3


def test_acceptance_backup_restore_row_counts(tmp_path, clock, settings):
    apply_migrations(settings.db_path)
    conn = connect(settings.db_path)
    try:
        source = make_source(conn, clock, key="hn")
        insert_hn_raw(conn, clock, source["id"], external_id="1")
        run_process(conn, clock=clock, settings=settings, limit=10)
        build_bundles(conn, clock=clock, settings=settings)
        result = create_backup(conn, clock=clock, backup_dir=tmp_path / "backup", retain=14)
        assert result.path and result.path.exists()
        assert verify_backup(conn, result.path).ok
        restored_path = tmp_path / "restored.db"
        restored_path.write_bytes(result.path.read_bytes())
        conn2 = connect(restored_path)
        try:
            assert table_counts(conn2) == table_counts(conn)
        finally:
            conn2.close()
    finally:
        conn.close()


def test_acceptance_dry_run_does_not_mutate_database(tmp_path, monkeypatch, clock):
    db_path = tmp_path / "sie.db"
    monkeypatch.setenv("SIE_DB_PATH", str(db_path))
    monkeypatch.setenv("SIE_BACKUP_DIR", str(tmp_path / "backup"))
    from sie.cli import main

    assert main(["db", "migrate"]) == 0
    conn = connect(db_path)
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(conn, clock, source["id"], external_id="1")
    before = table_counts(conn)
    conn.close()
    assert main(["process", "--dry-run"]) == 0
    assert main(["build", "--dry-run"]) == 0
    assert main(["backup", "--dry-run"]) == 0
    assert main(["source", "enable", "hn", "--dry-run"]) == 0
    assert main(["report", "weekly"]) == 0
    conn = connect(db_path)
    try:
        assert table_counts(conn) == before
    finally:
        conn.close()
    assert not (tmp_path / "backup").exists()
