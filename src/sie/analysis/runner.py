"""Analysis queue runner: lease claim, heartbeat, Gateway call, validation, persistence."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import timedelta

from ..clock import Clock, to_iso
from ..db import connect
from ..errors import BudgetGateError, ConfigError
from ..gateway.client import AiGateway, GatewayResult
from ..gateway.usage import budget_window
from ..logging import get_logger, sanitize_error
from ..repositories import analyses as analyses_repo
from ..repositories import bundles as bundles_repo
from ..repositories import jobs as jobs_repo
from ..repositories import sources as sources_repo
from .hard_rules import check_hard_rules
from .prompt import build_messages, independent_author_count
from .schema import SchemaValidationError, parse_output
from .verify import verify_output


@dataclass
class RunnerStats:
    claimed: int = 0
    succeeded: int = 0
    needs_review: int = 0
    failed: int = 0
    retried: int = 0
    cache_hits: int = 0
    budget_blocked: bool = False
    dry_run: bool = False
    claimable: int = 0


def _connection_file(conn: sqlite3.Connection) -> str | None:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main":
            return str(row[2]) if row[2] else ":memory:"
    return None


class LeaseHeartbeat:
    """Background heartbeat thread for a claimed analysis job lease.

    SQLite connections cannot be shared across threads by default, so the
    heartbeat opens (and closes) its own connection inside the worker thread.
    """

    def __init__(
        self,
        source,
        *,
        job_id: int,
        owner: str,
        clock: Clock,
        interval_seconds: float,
        lease_minutes: int = 10,
        logger=None,
    ) -> None:
        if isinstance(source, (str, os.PathLike)):
            self.db_path = os.fspath(source)
            self._fallback_conn = None
        else:
            self._fallback_conn = source
            self.db_path = _connection_file(source)
        self.job_id = job_id
        self.owner = owner
        self.clock = clock
        self.interval = max(float(interval_seconds), 0.01)
        self.lease_minutes = lease_minutes
        self.logger = logger or get_logger()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name=f"sie-heartbeat-{self.job_id}", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        conn = None
        try:
            if self.db_path and self.db_path != ":memory:":
                conn = connect(self.db_path)
            else:
                conn = self._fallback_conn
            while not self._stop.wait(self.interval):
                try:
                    updated = jobs_repo.heartbeat(
                        conn,
                        job_id=self.job_id,
                        owner=self.owner,
                        now_iso=self.clock.now_iso(),
                        lease_minutes=self.lease_minutes,
                    )
                except Exception as exc:
                    # Keep the analysis thread alive; log without leaking row content.
                    self.logger.warning(
                        "lease_heartbeat_failed",
                        job_id=self.job_id,
                        error=sanitize_error(exc),
                    )
                    return
                if not updated:
                    self.logger.warning(
                        "lease_heartbeat_lost",
                        job_id=self.job_id,
                        owner=self.owner,
                    )
                    return
        except Exception as exc:
            self.logger.warning(
                "lease_heartbeat_start_failed",
                job_id=self.job_id,
                error=sanitize_error(exc),
            )
        finally:
            if conn is not None and conn is not self._fallback_conn:
                conn.close()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(self.interval, 1.0) + 1.0)


def _retry_delay_seconds(attempts: int, settings) -> float:
    base = float(getattr(settings, "validation_retry_base_seconds", 5.0))
    cap = float(getattr(settings, "validation_retry_max_seconds", 300.0))
    if base <= 0 or cap <= 0:
        return 0.0
    return min(base * (2 ** max(attempts - 1, 0)), cap)


def _next_retry_at(clock: Clock, attempts: int, settings) -> str:
    delay = _retry_delay_seconds(attempts, settings)
    if delay <= 0:
        return clock.now_iso()
    return to_iso(clock.now() + timedelta(seconds=delay))


def claim_job(
    conn,
    *,
    owner: str,
    clock: Clock,
    settings,
    exclude_content: bool = False,
    capped_content_source_ids: list[int] | None = None,
) -> dict | None:
    return jobs_repo.claim_job(
        conn,
        owner=owner,
        now_iso=clock.now_iso(),
        lease_minutes=settings.lease_minutes,
        max_attempts=settings.max_attempts,
        exclude_content=exclude_content,
        capped_content_source_ids=capped_content_source_ids,
    )


def _attempt_count(conn, job_id: int) -> int:
    row = conn.execute("SELECT attempts FROM analysis_jobs WHERE id = ?", (job_id,)).fetchone()
    return int(row["attempts"]) if row else 0


def _validation_failure(
    conn,
    *,
    job: dict,
    reason: str,
    raw_content: str | None,
    clock: Clock,
    settings,
    retry: bool = True,
) -> str:
    """Handle schema/hard-rule/evidence failure; returns outcome string."""
    job_id = int(job["id"])
    attempts = _attempt_count(conn, job_id)
    if retry and attempts < settings.max_attempts:
        jobs_repo.retry_job(
            conn,
            job_id,
            next_attempt_at=_next_retry_at(clock, attempts, settings),
            last_error=sanitize_error(reason, max_len=500),
        )
        return "retried"
    output_text = raw_content if isinstance(raw_content, str) and raw_content else "{}"
    confidence = None
    try:
        parsed_raw = json.loads(output_text)
        if isinstance(parsed_raw, dict) and parsed_raw.get("analysis_confidence") in {"low", "medium", "high"}:
            confidence = parsed_raw["analysis_confidence"]
    except (json.JSONDecodeError, TypeError):
        pass
    analyses_repo.insert_analysis(
        conn,
        job_id=job_id,
        bundle_id=int(job["bundle_id"]),
        prompt_version=str(job["prompt_version"]),
        schema_version=str(job["schema_version"]),
        model_name=str(job["model_name"]),
        input_hash=str(job["input_hash"]),
        output_json=output_text,
        analysis_confidence=confidence,
        review_status="needs_review",
        review_reason=sanitize_error(reason, max_len=500),
        create_time=clock.now_iso(),
    )
    jobs_repo.finish_job(
        conn,
        job_id,
        status="needs_review",
        finished_at=clock.now_iso(),
        last_error=sanitize_error(reason, max_len=500),
    )
    return "needs_review"


def _result_from_gateway(result) -> GatewayResult:
    if isinstance(result, GatewayResult):
        return result
    return GatewayResult(
        ok=bool(getattr(result, "ok", False)),
        content=getattr(result, "content", None),
        cached=bool(getattr(result, "cached", False)),
        error_code=getattr(result, "error_code", None),
        retryable=bool(getattr(result, "retryable", False)),
        http_status=getattr(result, "http_status", None),
        prompt_tokens=int(getattr(result, "prompt_tokens", 0) or 0),
        completion_tokens=int(getattr(result, "completion_tokens", 0) or 0),
        cached_tokens=int(getattr(result, "cached_tokens", 0) or 0),
        cost_usd=float(getattr(result, "cost_usd", 0.0) or 0.0),
        latency_ms=getattr(result, "latency_ms", None),
        error_excerpt=getattr(result, "error_excerpt", None),
        finish_reason=getattr(result, "finish_reason", None),
    )


def run_analysis_queue(
    conn,
    *,
    settings,
    clock: Clock,
    limit: int = 20,
    gateway: AiGateway | None = None,
    dry_run: bool = False,
    owner: str | None = None,
) -> RunnerStats:
    if limit <= 0:
        raise ConfigError("limit must be positive")
    stats = RunnerStats(dry_run=dry_run)
    if dry_run:
        now = clock.now_iso()
        row = conn.execute(
            """
            SELECT COUNT(*) FROM analysis_jobs
            WHERE attempts < ?
              AND (
                (status IN ('pending','failed') AND (next_attempt_at IS NULL OR next_attempt_at <= ?))
                OR (status = 'processing' AND lease_expires_at < ?)
              )
              AND EXISTS (
                SELECT 1 FROM signal_bundles b
                WHERE b.id = analysis_jobs.bundle_id AND b.status = 'active'
              )
            """,
            (settings.max_attempts, now, now),
        ).fetchone()
        stats.claimable = int(row[0] or 0)
        return stats

    owns_gateway = gateway is None
    if gateway is None:
        if not settings.deepseek_api_key:
            raise ConfigError("DEEPSEEK_API_KEY is required for model calls")
        from ..reporting.alerts import send_telegram_alert

        gateway = AiGateway(
            conn,
            settings=settings,
            clock=clock,
            alert_fn=lambda text: send_telegram_alert(text, settings),
        )
    owner = owner or f"worker:{uuid.uuid4()}"
    logger = get_logger()

    content_source_limits = sources_repo.content_daily_limits(conn)
    try:
        for _ in range(limit):
            exclude_content = False
            capped_content_source_ids: list[int] = []
            content_limit = int(getattr(settings, "content_daily_job_limit", 15))
            if content_limit >= 0 or content_source_limits:
                window = budget_window(
                    clock.now(),
                    str(getattr(settings, "display_tz", "Asia/Shanghai") or "Asia/Shanghai"),
                )
                day_end_iso = to_iso(window.day_start + timedelta(days=1))
                if content_limit >= 0:
                    content_started = jobs_repo.content_jobs_started_between(
                        conn, window.day_start_iso, day_end_iso
                    )
                    exclude_content = content_started >= content_limit
                if content_source_limits and not exclude_content:
                    started_by_source = jobs_repo.content_jobs_started_by_source_between(
                        conn, window.day_start_iso, day_end_iso
                    )
                    capped_content_source_ids = [
                        source_id
                        for source_id, source_limit in content_source_limits.items()
                        if started_by_source.get(source_id, 0) >= source_limit
                    ]
            job = claim_job(
                conn,
                owner=owner,
                clock=clock,
                settings=settings,
                exclude_content=exclude_content,
                capped_content_source_ids=capped_content_source_ids,
            )
            if job is None:
                break
            stats.claimed += 1
            job_id = int(job["id"])
            bundle = bundles_repo.get_bundle(conn, int(job["bundle_id"]))
            heartbeat = LeaseHeartbeat(
                settings.db_path,
                job_id=job_id,
                owner=owner,
                clock=clock,
                interval_seconds=settings.heartbeat_seconds,
                lease_minutes=settings.lease_minutes,
                logger=logger,
            )
            heartbeat.start()
            try:
                if bundle is None:
                    jobs_repo.fail_job(
                        conn,
                        job_id,
                        finished_at=clock.now_iso(),
                        last_error="bundle_not_found",
                    )
                    stats.failed += 1
                    continue
                content_single = bundles_repo.is_content_only_single_bundle(conn, int(bundle["id"]))
                try:
                    messages = build_messages(
                        conn,
                        bundle,
                        task_type=str(job["task_type"]),
                        settings=settings,
                        prompt_version=str(job["prompt_version"]),
                    )
                except Exception as exc:
                    jobs_repo.fail_job(
                        conn,
                        job_id,
                        finished_at=clock.now_iso(),
                        last_error=sanitize_error(exc),
                    )
                    stats.failed += 1
                    continue
                try:
                    raw_result = gateway.complete_json(
                        job_id=job_id,
                        task_type=str(job["task_type"]),
                        input_hash=str(job["input_hash"]),
                        messages=messages,
                        prompt_version=str(job["prompt_version"]),
                        schema_version=str(job["schema_version"]),
                        model_name=str(job["model_name"]),
                    )
                except BudgetGateError as exc:
                    jobs_repo.retry_job(
                        conn,
                        job_id,
                        next_attempt_at=clock.now_iso(),
                        last_error=exc.reason,
                        decrement_attempt=True,
                    )
                    stats.budget_blocked = True
                    logger.warning("analysis_budget_blocked", job_id=job_id, reason=exc.reason)
                    break
                except ConfigError:
                    jobs_repo.retry_job(
                        conn,
                        job_id,
                        next_attempt_at=clock.now_iso(),
                        last_error="config_error",
                        decrement_attempt=True,
                    )
                    raise

                result = _result_from_gateway(raw_result)
                if not result.ok:
                    error_code = result.error_code or "gateway_error"
                    if result.retryable:
                        attempts = _attempt_count(conn, job_id)
                        if attempts < settings.max_attempts:
                            jobs_repo.retry_job(
                                conn,
                                job_id,
                                next_attempt_at=_next_retry_at(clock, attempts, settings),
                                last_error=error_code,
                            )
                            stats.retried += 1
                        else:
                            jobs_repo.fail_job(
                                conn,
                                job_id,
                                finished_at=clock.now_iso(),
                                last_error=error_code,
                            )
                            stats.failed += 1
                    else:
                        jobs_repo.fail_job(
                            conn,
                            job_id,
                            finished_at=clock.now_iso(),
                            last_error=error_code,
                        )
                        stats.failed += 1
                    continue

                if result.cached:
                    stats.cache_hits += 1
                content = result.content
                author_count = independent_author_count(conn, int(bundle["id"]))
                validation_reason: str | None = None
                parsed_output = None
                if not content:
                    validation_reason = "empty model output"
                else:
                    try:
                        parsed_raw = json.loads(content)
                    except (json.JSONDecodeError, TypeError) as exc:
                        validation_reason = f"output is not valid JSON: {exc}"
                    if validation_reason is None:
                        violations = check_hard_rules(parsed_raw, author_count=author_count)
                        if violations:
                            validation_reason = "; ".join(violations[:3])
                    if validation_reason is None:
                        try:
                            parsed_output = parse_output(content)
                        except SchemaValidationError as exc:
                            validation_reason = str(exc)
                    if validation_reason is None and parsed_output is not None:
                        verify_result = verify_output(conn, parsed_output, int(bundle["id"]))
                        if not verify_result.ok:
                            validation_reason = verify_result.reason or "evidence verification failed"
                if validation_reason is not None:
                    outcome = _validation_failure(
                        conn,
                        job=job,
                        reason=validation_reason,
                        raw_content=content,
                        clock=clock,
                        settings=settings,
                        retry=(not content_single) and result.finish_reason != "length",
                    )
                    if outcome == "retried":
                        stats.retried += 1
                    else:
                        stats.needs_review += 1
                    continue

                assert parsed_output is not None and content is not None
                analysis_id = analyses_repo.insert_analysis(
                    conn,
                    job_id=job_id,
                    bundle_id=int(bundle["id"]),
                    prompt_version=str(job["prompt_version"]),
                    schema_version=str(job["schema_version"]),
                    model_name=str(job["model_name"]),
                    input_hash=str(job["input_hash"]),
                    output_json=content,
                    analysis_confidence=parsed_output.analysis_confidence,
                    review_status="verified",
                    review_reason=None,
                    create_time=clock.now_iso(),
                )
                verify_result = verify_output(conn, parsed_output, int(bundle["id"]), analysis_id=analysis_id)
                evidence_rows = [
                    {
                        "signal_id": item["signal_id"],
                        "field_path": item["field_path"],
                        "evidence_type": item["evidence_type"],
                        "quote": item["quote"],
                        "quote_offset": item["quote_offset"],
                    }
                    for item in verify_result.evidence_items
                ]
                analyses_repo.insert_evidence_items(
                    conn, analysis_id, evidence_rows, clock.now_iso()
                )
                jobs_repo.finish_job(
                    conn,
                    job_id,
                    status="succeeded",
                    finished_at=clock.now_iso(),
                )
                stats.succeeded += 1
                try:
                    from ..opportunities.service import match_analysis_to_opportunities

                    match_analysis_to_opportunities(
                        conn,
                        analysis_id=analysis_id,
                        clock=clock,
                        settings=settings,
                    )
                except Exception as exc:  # opportunity matching must not invalidate a verified analysis
                    logger.warning(
                        "opportunity_match_failed",
                        job_id=job_id,
                        error=sanitize_error(exc),
                    )
            finally:
                heartbeat.stop()
    finally:
        if owns_gateway and gateway is not None:
            gateway.close()
    return stats


run_queue = run_analysis_queue
analyze_queue = run_analysis_queue
