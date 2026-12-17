"""Single-process resident worker loop."""

from __future__ import annotations

import signal
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .analysis.runner import RunnerStats, run_analysis_queue
from .clock import Clock
from .gateway.client import AiGateway
from .logging import get_logger, sanitize_error
from .reporting.alerts import send_telegram_alert
from .reporting.health import run_health_check
from .scheduler import SchedulerStats, run_due
from .scheduler import run_due_worker_tasks, run_due_sources


@dataclass
class WorkerCycleStats:
    scheduler: SchedulerStats = field(default_factory=SchedulerStats)
    analysis: RunnerStats = field(default_factory=RunnerStats)
    health_ok: bool | None = None


@dataclass
class WorkerStats:
    cycles: int = 0
    cycles_detail: list[WorkerCycleStats] = field(default_factory=list)
    stopped: bool = False


def _install_signal_handlers(stop_event: threading.Event) -> list[tuple[int, Any]]:
    previous: list[tuple[int, Any]] = []

    def handler(signum, frame):  # noqa: ARG001
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            previous.append((sig, signal.getsignal(sig)))
            signal.signal(sig, handler)
        except (ValueError, OSError):
            pass
    return previous


def _restore_signal_handlers(previous: list[tuple[int, Any]]) -> None:
    for sig, old in previous:
        try:
            signal.signal(sig, old)
        except (ValueError, OSError):
            pass


def run_worker_cycle(
    conn,
    *,
    clock: Clock,
    settings: Any,
    gateway: Any = None,
    dry_run: bool = False,
    http_client=None,
    adapter_resolver: Callable | None = None,
    source_limit: int = 200,
    analysis_limit: int | None = None,
    check_health: bool = True,
) -> WorkerCycleStats:
    logger = get_logger()
    scheduler_stats = SchedulerStats(
        collections=run_due_sources(
            conn,
            clock=clock,
            settings=settings,
            limit=source_limit,
            dry_run=dry_run,
            http_client=http_client,
            adapter_resolver=adapter_resolver,
        ),
        tasks=run_due_worker_tasks(conn, clock=clock, settings=settings, dry_run=dry_run),
    )
    analysis_stats = RunnerStats(dry_run=dry_run)
    owns_gateway = False
    if gateway is None and getattr(settings, "deepseek_api_key", None):
        gateway = AiGateway(
            conn,
            settings=settings,
            clock=clock,
            alert_fn=lambda text: send_telegram_alert(text, settings),
        )
        owns_gateway = True
    if gateway is not None:
        try:
            analysis_stats = run_analysis_queue(
                conn,
                settings=settings,
                clock=clock,
                limit=analysis_limit or settings.worker_analysis_batch,
                gateway=gateway,
                dry_run=dry_run,
            )
        except Exception as exc:
            logger.error("worker_analysis_failed", error=sanitize_error(exc))
        finally:
            if owns_gateway:
                gateway.close()
    else:
        # No model key: record why analysis is idle without crashing the worker.
        logger.warning("worker_analysis_skipped", reason="deepseek_api_key_missing")
    health_ok = None
    if check_health and not dry_run:
        report = run_health_check(conn, clock, settings, send_alert=True)
        health_ok = report.ok
    return WorkerCycleStats(scheduler=scheduler_stats, analysis=analysis_stats, health_ok=health_ok)


def run_worker(
    conn,
    *,
    clock: Clock,
    settings: Any,
    poll_seconds: float = 30.0,
    max_cycles: int | None = None,
    stop_event: threading.Event | None = None,
    gateway: Any = None,
    dry_run: bool = False,
    http_client=None,
    adapter_resolver: Callable | None = None,
    source_limit: int = 200,
    analysis_limit: int | None = None,
    check_health: bool = True,
    install_signals: bool = True,
    wait: Callable[[float], bool] | None = None,
) -> WorkerStats:
    stop_event = stop_event or threading.Event()
    logger = get_logger()
    stats = WorkerStats()
    previous_handlers: list[tuple[int, Any]] = []
    if install_signals:
        previous_handlers = _install_signal_handlers(stop_event)
    owns_gateway = False
    if gateway is None and getattr(settings, "deepseek_api_key", None):
        gateway = AiGateway(
            conn,
            settings=settings,
            clock=clock,
            alert_fn=lambda text: send_telegram_alert(text, settings),
        )
        owns_gateway = True

    def do_wait(seconds: float) -> bool:
        """Returns True when a stop was requested while waiting."""
        if wait is not None:
            return bool(wait(seconds))
        return stop_event.wait(seconds)

    try:
        while not stop_event.is_set():
            cycle = run_worker_cycle(
                conn,
                clock=clock,
                settings=settings,
                gateway=gateway,
                dry_run=dry_run,
                http_client=http_client,
                adapter_resolver=adapter_resolver,
                source_limit=source_limit,
                analysis_limit=analysis_limit,
                check_health=check_health,
            )
            stats.cycles += 1
            stats.cycles_detail.append(cycle)
            if max_cycles is not None and stats.cycles >= max_cycles:
                break
            if do_wait(poll_seconds):
                stop_event.set()
                break
    finally:
        if owns_gateway and gateway is not None:
            gateway.close()
        if install_signals:
            _restore_signal_handlers(previous_handlers)
    stats.stopped = stop_event.is_set()
    return stats


class Worker:
    """Small wrapper around run_worker for programmatic use."""

    def __init__(self, conn, *, settings: Any, clock: Clock, **kwargs: Any) -> None:
        self.conn = conn
        self.settings = settings
        self.clock = clock
        self.kwargs = kwargs

    def run(self, **kwargs: Any) -> WorkerStats:
        merged = {**self.kwargs, **kwargs}
        return run_worker(self.conn, clock=self.clock, settings=self.settings, **merged)
