"""Database-backed scheduler for due sources and maintenance tasks."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .bundling import build_bundles
from .clock import Clock
from .errors import AdapterUnavailable
from .logging import get_logger, sanitize_error
from .process import run_process
from .repositories import sources as sources_repo
from .repositories import worker_tasks as tasks_repo
from .reporting.backup import create_backup
from .sources.ingest import CollectStats, collect_source
from .sources.schedule import next_run_at, parse_schedule_json, validate_schedule
from .sources.service import resolve_adapter

parse_schedule = parse_schedule_json
compute_next_run = next_run_at


class _FailingAdapter:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def fetch(self, ctx):  # pragma: no cover - only raises
        raise self.exc

    def probe(self, ctx):  # pragma: no cover - only raises
        raise self.exc


@dataclass
class TaskRunResult:
    task_key: str
    status: str
    detail: str | None = None


@dataclass
class SchedulerStats:
    collections: list[CollectStats] = field(default_factory=list)
    tasks: list[TaskRunResult] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def _resolve(source: dict[str, Any], settings: Any, resolver: Callable | None = None) -> Any:
    if resolver is not None:
        return resolver(source)
    try:
        return resolve_adapter(source)
    except AdapterUnavailable as exc:
        return _FailingAdapter(exc)


def run_due_sources(
    conn,
    *,
    clock: Clock,
    settings: Any,
    limit: int = 200,
    dry_run: bool = False,
    http_client=None,
    adapter_resolver: Callable | None = None,
    sleep=time.sleep,
    monotonic=time.monotonic,
) -> list[CollectStats]:
    stats: list[CollectStats] = []
    due = sources_repo.due_sources(conn, clock.now_iso())
    for source in due:
        if dry_run:
            stats.append(
                CollectStats(
                    source_key=source["source_key"],
                    run_id=None,
                    status="dry_run",
                    dry_run=True,
                )
            )
            continue
        adapter = _resolve(source, settings, adapter_resolver)
        try:
            result = collect_source(
                conn,
                source=source,
                adapter=adapter,
                clock=clock,
                settings=settings,
                http_client=http_client,
                limit=limit,
                dry_run=False,
                sleep=sleep,
                monotonic=monotonic,
            )
        except Exception as exc:
            # Keep one bad source from blocking the others; advance its schedule.
            logger = get_logger({"source_key": source["source_key"]})
            logger.error("source_collection_failed", error=sanitize_error(exc))
            now = clock.now_iso()
            try:
                sources_repo.update_source_runtime(
                    conn,
                    int(source["id"]),
                    last_run_at=now,
                    next_run_at=next_run_at(source["schedule"], clock.now()),
                    update_time=now,
                )
            except Exception:
                pass
            result = CollectStats(
                source_key=source["source_key"],
                run_id=None,
                status="failed",
                error_count=1,
                error_excerpt=sanitize_error(exc),
            )
        stats.append(result)
    return stats


def _execute_task(conn, *, task_key: str, clock: Clock, settings: Any) -> tuple[str, str | None]:
    if task_key == "pipeline":
        proc = run_process(conn, clock=clock, settings=settings, limit=1000)
        build = build_bundles(
            conn,
            clock=clock,
            settings=settings,
            window="14d",
            min_members=3,
        )
        detail = (
            f"processed={proc.processed} bundles={build.singles_created + build.clusters_created}"
        )
        return "ok", detail
    if task_key == "backup":
        result = create_backup(
            conn,
            clock=clock,
            backup_dir=settings.backup_dir,
            retain=14,
        )
        return "ok", str(result.path) if result.path else None
    return "skipped", "unknown task"


def _fresh_task_due_now(schedule: dict[str, Any], clock: Clock) -> bool:
    """For a newly seeded task, decide whether today's scheduled time has passed."""
    from datetime import datetime, time as dt_time
    from zoneinfo import ZoneInfo

    if schedule.get("kind") != "daily":
        return False
    tz = ZoneInfo(schedule["tz"])
    hour, minute = (int(part) for part in str(schedule["at"]).split(":"))
    local_now = clock.now().astimezone(tz)
    today_scheduled = datetime.combine(local_now.date(), dt_time(hour, minute), tzinfo=tz)
    return local_now >= today_scheduled


def run_due_worker_tasks(
    conn,
    *,
    clock: Clock,
    settings: Any,
    dry_run: bool = False,
) -> list[TaskRunResult]:
    results: list[TaskRunResult] = []
    logger = get_logger()
    tasks = tasks_repo.due_tasks(conn, clock.now_iso())
    for task in tasks:
        task_key = str(task["task_key"])
        schedule = parse_schedule_json(task["schedule_json"])
        if task.get("next_run_at") is None:
            if not _fresh_task_due_now(schedule, clock):
                # Before today's scheduled time: materialize the next run and wait.
                if not dry_run:
                    tasks_repo.update_task_runtime(
                        conn,
                        task_key,
                        next_run_at=next_run_at(schedule, clock.now()),
                        last_run_at=task.get("last_run_at"),
                        last_status=task.get("last_status"),
                        last_error=task.get("last_error"),
                        update_time=clock.now_iso(),
                    )
                results.append(TaskRunResult(task_key=task_key, status="scheduled"))
                continue
            # After today's scheduled time: fall through and catch up once.
        if dry_run:
            results.append(TaskRunResult(task_key=task_key, status="dry_run"))
            continue
        started = clock.now_iso()
        next_at = next_run_at(schedule, clock.now())
        claimed = tasks_repo.claim_due_task(
            conn,
            task_key,
            now_iso=started,
            started_at=started,
            next_run_at=next_at,
            update_time=started,
        )
        if not claimed:
            # Another worker or CLI invocation claimed this task first.
            continue
        status = "ok"
        error_excerpt: str | None = None
        detail: str | None = None
        try:
            status, detail = _execute_task(conn, task_key=task_key, clock=clock, settings=settings)
        except Exception as exc:
            status = "failed"
            error_excerpt = sanitize_error(exc)
            logger.error("maintenance_task_failed", task_key=task_key, error=error_excerpt)
        tasks_repo.update_task_runtime(
            conn,
            task_key,
            next_run_at=next_at,
            last_run_at=started,
            last_status=status,
            last_error=error_excerpt,
            update_time=clock.now_iso(),
        )
        results.append(TaskRunResult(task_key=task_key, status=status, detail=detail))
    return results


def run_due(
    conn,
    *,
    clock: Clock,
    settings: Any,
    limit: int = 200,
    dry_run: bool = False,
    **kwargs: Any,
) -> SchedulerStats:
    return SchedulerStats(
        collections=run_due_sources(conn, clock=clock, settings=settings, limit=limit, dry_run=dry_run, **kwargs),
        tasks=run_due_worker_tasks(conn, clock=clock, settings=settings, dry_run=dry_run),
    )
