from __future__ import annotations

import json
import threading
from datetime import datetime, timezone, timedelta

from conftest import insert_hn_raw, make_source, valid_model_output
from sie.analysis.runner import run_analysis_queue
from sie.bundling import build_bundles
from sie.clock import FixedClock
from sie.gateway.client import GatewayResult
from sie.process import run_process
from sie.repositories import jobs as jobs_repo
from sie.repositories import sources as sources_repo
from sie.repositories import worker_tasks as tasks_repo
from sie.scheduler import run_due_sources, run_due_worker_tasks
from sie.sources.base import FetchResult, RawCandidate
from sie.worker import run_worker


class FakeAdapter:
    def __init__(self, candidates):
        self.candidates = candidates
        self.calls = 0

    def fetch(self, ctx):
        self.calls += 1
        return FetchResult(candidates=list(self.candidates), cursor={"last": 1})

    def probe(self, ctx):
        pass


def test_due_sources_only_runs_due_and_advances(conn, clock, settings):
    source = make_source(conn, clock)  # next_run_at = 13:00Z
    fake = FakeAdapter([RawCandidate(external_id="1", payload={"x": 1}, content_type="post")])
    results = run_due_sources(conn, clock=clock, settings=settings, adapter_resolver=lambda s: fake)
    assert results == []
    later = FixedClock(datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc))
    results = run_due_sources(conn, clock=later, settings=settings, adapter_resolver=lambda s: fake)
    assert len(results) == 1
    assert results[0].status == "ok"
    assert fake.calls == 1
    updated = sources_repo.get_source(conn, "hn")
    assert updated["last_run_at"] == "2026-12-17T13:00:00Z"
    assert updated["next_run_at"] == "2026-12-17T14:00:00Z"
    results2 = run_due_sources(conn, clock=later, settings=settings, adapter_resolver=lambda s: fake)
    assert results2 == []
    assert fake.calls == 1


def test_worker_tasks_fresh_catchup_and_once_per_day(conn, settings):
    # 2026-12-17 19:00 UTC == 2026-12-18 03:00 Asia/Shanghai
    clock = FixedClock(datetime(2026, 12, 17, 19, 0, tzinfo=timezone.utc))
    results = run_due_worker_tasks(conn, clock=clock, settings=settings)
    by_key = {r.task_key: r for r in results}
    assert by_key["pipeline"].status == "ok"
    assert by_key["backup"].status == "scheduled"
    pipeline = tasks_repo.get_task(conn, "pipeline")
    backup = tasks_repo.get_task(conn, "backup")
    assert pipeline["last_status"] == "ok"
    assert pipeline["next_run_at"] == "2026-12-18T18:20:00Z"
    assert backup["next_run_at"] == "2026-12-17T19:10:00Z"

    # Same day second poll: neither is due.
    assert run_due_worker_tasks(conn, clock=clock, settings=settings) == []

    # Backup becomes due at 03:10 local == 19:10 UTC.
    at_backup = FixedClock(datetime(2026, 12, 17, 19, 10, tzinfo=timezone.utc))
    results2 = run_due_worker_tasks(conn, clock=at_backup, settings=settings)
    assert any(r.task_key == "backup" and r.status == "ok" for r in results2)
    assert (settings.backup_dir / "sie-2026-12-18.db").exists()


def test_worker_tasks_dry_run_no_writes(conn, clock, settings):
    clock = FixedClock(datetime(2026, 12, 17, 19, 0, tzinfo=timezone.utc))
    before = {t["task_key"]: t["next_run_at"] for t in tasks_repo.list_tasks(conn)}
    results = run_due_worker_tasks(conn, clock=clock, settings=settings, dry_run=True)
    assert all(r.status in {"dry_run", "scheduled"} for r in results)
    assert {t["task_key"]: t["next_run_at"] for t in tasks_repo.list_tasks(conn)} == before


def test_worker_task_claim_is_atomic(conn, clock, settings):
    now = "2026-12-17T18:20:00Z"
    tasks_repo.update_task_runtime(
        conn,
        "pipeline",
        next_run_at=now,
        last_run_at=None,
        last_status=None,
        last_error=None,
        update_time=now,
    )
    assert tasks_repo.claim_due_task(
        conn,
        "pipeline",
        now_iso=now,
        started_at=now,
        next_run_at="2026-12-18T18:20:00Z",
        update_time=now,
    )
    assert not tasks_repo.claim_due_task(
        conn,
        "pipeline",
        now_iso=now,
        started_at=now,
        next_run_at="2026-12-18T18:20:00Z",
        update_time=now,
    )
    row = tasks_repo.get_task(conn, "pipeline")
    assert row["last_status"] == "running"
    assert row["next_run_at"] == "2026-12-18T18:20:00Z"


def test_claim_lease_contention_expiry_and_heartbeat(conn, clock, settings):
    source = make_source(conn, clock)
    insert_hn_raw(conn, clock, source["id"], external_id="1")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    job = jobs_repo.list_jobs(conn)[0]

    first = jobs_repo.claim_job(conn, owner="worker-a", now_iso=clock.now_iso(), lease_minutes=10, max_attempts=3)
    assert first is not None and first["id"] == job["id"] and first["attempts"] == 1
    second = jobs_repo.claim_job(conn, owner="worker-b", now_iso=clock.now_iso(), lease_minutes=10, max_attempts=3)
    assert second is None

    # Heartbeat extends the lease.
    later5 = FixedClock(clock.now() + timedelta(minutes=5))
    assert jobs_repo.heartbeat(conn, job_id=job["id"], owner="worker-a", now_iso=later5.now_iso(), lease_minutes=10)
    row = jobs_repo.get_job(conn, job["id"])
    assert row["heartbeat_at"] == later5.now_iso()
    assert row["lease_expires_at"] == (later5.now() + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")

    # After lease expiry another worker reclaims, attempts increments.
    expired = FixedClock(later5.now() + timedelta(minutes=11))
    reclaimed = jobs_repo.claim_job(conn, owner="worker-b", now_iso=expired.now_iso(), lease_minutes=10, max_attempts=3)
    assert reclaimed is not None and reclaimed["id"] == job["id"]
    assert reclaimed["attempts"] == 2


def test_worker_cycle_processes_queue_with_fake_gateway(conn, clock, settings):
    source = make_source(conn, clock)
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

    stats = run_worker(
        conn,
        clock=clock,
        settings=settings,
        poll_seconds=0,
        max_cycles=1,
        gateway=Fake(),
        check_health=False,
        install_signals=False,
    )
    assert stats.cycles == 1
    assert stats.cycles_detail[0].analysis.succeeded == 1
    assert jobs_repo.get_job(conn, job["id"])["status"] == "succeeded"


def test_worker_stop_event(conn, clock, settings):
    stop = threading.Event()
    stop.set()
    stats = run_worker(
        conn,
        clock=clock,
        settings=settings,
        poll_seconds=0,
        stop_event=stop,
        check_health=False,
        install_signals=False,
    )
    assert stats.cycles == 0
    assert stats.stopped
