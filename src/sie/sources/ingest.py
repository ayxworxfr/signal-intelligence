"""Collection orchestration: source_runs lifecycle, raw ingestion, quotas and cursors."""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from ..clock import Clock, to_iso
from ..dataset import is_reserved_test_url, test_data_blocked_message
from ..errors import AdapterError, AdapterUnavailable, BusinessError
from ..logging import get_logger, sanitize_error
from ..repositories import sources as sources_repo
from .base import FetchContext, FetchResult, RawCandidate, canonical_payload_json, payload_hash
from .http import HttpClient, RequestBudget
from .schedule import next_run_at


@dataclass
class CollectStats:
    source_key: str
    run_id: str | None
    status: str
    fetched: int = 0
    inserted: int = 0
    duplicate: int = 0
    request_count: int = 0
    error_count: int = 0
    test_data_blocked: int = 0
    error_excerpt: str | None = None
    cursor: dict[str, Any] | None = None
    dry_run: bool = False


def _load_latest_cursor(conn, source_id: int) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT cursor_json FROM source_runs
        WHERE source_id = ? AND cursor_json IS NOT NULL
        ORDER BY id DESC LIMIT 1
        """,
        (source_id,),
    ).fetchone()
    if row is None:
        return {}
    try:
        value = json.loads(row["cursor_json"])
    except (json.JSONDecodeError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _candidate_record(source_id: int, candidate: RawCandidate, fetched_at: str) -> dict[str, Any]:
    payload_json = canonical_payload_json(candidate.payload)
    return {
        "source_id": source_id,
        "external_id": str(candidate.external_id),
        "url": candidate.url,
        "published_at": candidate.published_at,
        "fetched_at": fetched_at,
        "http_status": candidate.http_status,
        "content_hash": candidate.content_hash or payload_hash(payload_json),
        "payload_json": payload_json,
    }


def collect_source(
    conn,
    *,
    source: dict[str, Any],
    adapter: Any,
    clock: Clock,
    settings: Any,
    http_client: HttpClient | None = None,
    limit: int = 200,
    since: str | None = None,
    dry_run: bool = False,
    sleep=time.sleep,
    monotonic=time.monotonic,
    run_id: str | None = None,
) -> CollectStats:
    """Run one source collection with network calls outside database transactions."""
    source_key = source["source_key"]
    if limit <= 0:
        raise BusinessError("limit must be positive")

    if dry_run:
        return CollectStats(
            source_key=source_key,
            run_id=None,
            status="dry_run",
            fetched=0,
            dry_run=True,
        )

    run_id = run_id or str(uuid.uuid4())
    logger = get_logger({"run_id": run_id, "source_key": source_key})
    started = clock.now_iso()
    run_pk = sources_repo.create_source_run(
        conn,
        run_id=run_id,
        source_id=int(source["id"]),
        started_at=started,
    )
    del run_pk

    budget_limit: int | None = None
    if source.get("quota_limit") is not None:
        window = int(source.get("quota_window_sec") or 3600)
        since_iso = to_iso(clock.now() - timedelta(seconds=window))
        used = sources_repo.recent_request_count(conn, int(source["id"]), since_iso)
        budget_limit = max(int(source["quota_limit"]) - used, 0)
    budget = RequestBudget(limit=budget_limit)

    owns_http = http_client is None
    effective_http = http_client
    started_monotonic = monotonic()
    deadline = started_monotonic + float(getattr(settings, "collect_timeout_sec", 900.0))
    if effective_http is None:
        import httpx

        timeout = float(getattr(settings, "http_timeout_sec", 20.0))
        effective_http = HttpClient(
            client=httpx.Client(timeout=timeout, follow_redirects=True),
            timeout=timeout,
            budget=budget,
            deadline=deadline,
            monotonic=monotonic,
        )
    else:
        effective_http.budget = budget
        effective_http.deadline = deadline
        effective_http.monotonic = monotonic

    cursor = _load_latest_cursor(conn, int(source["id"]))
    ctx = FetchContext(
        source=source,
        cursor=cursor,
        limit=limit,
        since=since,
        http=effective_http,
        budget=budget,
        deadline_monotonic=deadline,
        monotonic=monotonic,
        sleep=sleep,
        github_token=getattr(settings, "github_token", None),
    )

    result = FetchResult()
    failure: str | None = None
    try:
        result = adapter.fetch(ctx)
    except (AdapterError, AdapterUnavailable) as exc:
        failure = exc.code
        result = FetchResult(error_excerpt=sanitize_error(exc), error_count=1)
    except Exception as exc:  # defensive: adapters must not leak secrets or crash the worker
        failure = "adapter_error"
        result = FetchResult(error_excerpt=sanitize_error(exc), error_count=1)
    finally:
        if owns_http and effective_http is not None:
            effective_http.close()

    fetched_at = clock.now_iso()
    inserted = 0
    duplicate = 0
    test_data_blocked = 0
    candidates = result.candidates[:limit]
    allow_test_data = bool(getattr(settings, "allow_test_data", False))
    if failure is None:
        for candidate in candidates:
            if not allow_test_data and is_reserved_test_url(candidate.url):
                test_data_blocked += 1
                continue
            record = _candidate_record(int(source["id"]), candidate, fetched_at)
            if sources_repo.insert_raw_signal(conn, record):
                inserted += 1
            else:
                duplicate += 1

    if failure is not None:
        status = "failed"
        error_excerpt = result.error_excerpt or failure
        error_count = max(result.error_count, 1)
    elif result.partial_reason:
        status = "partial"
        parts = [result.error_excerpt or result.partial_reason]
        if test_data_blocked:
            parts.append(f"{test_data_blocked} blocked: {test_data_blocked_message()}")
        error_excerpt = "; ".join(parts)
        error_count = max(result.error_count, test_data_blocked)
    elif test_data_blocked:
        status = "partial" if inserted > 0 or duplicate > 0 else "failed"
        error_excerpt = f"{test_data_blocked} blocked: {test_data_blocked_message()}"
        error_count = max(result.error_count, test_data_blocked)
    else:
        status = "ok"
        error_excerpt = result.error_excerpt
        error_count = max(result.error_count, 0)

    cursor_json = None
    if result.cursor is not None and status in {"ok", "partial"}:
        cursor_json = json.dumps(result.cursor, ensure_ascii=False, sort_keys=True)
    elif status == "ok" and cursor:
        cursor_json = json.dumps(cursor, ensure_ascii=False, sort_keys=True)

    finished_at = clock.now_iso()
    sources_repo.update_source_run(
        conn,
        run_id,
        finished_at=finished_at,
        status=status,
        request_count=budget.used,
        fetched=len(candidates),
        inserted=inserted,
        duplicate=duplicate,
        error_count=error_count,
        error_excerpt=error_excerpt,
        cursor_json=cursor_json,
    )
    next_at = next_run_at(source["schedule"], clock.now())
    sources_repo.update_source_runtime(
        conn,
        int(source["id"]),
        last_run_at=started,
        next_run_at=next_at,
        update_time=finished_at,
    )
    logger.info(
        "source_collected",
        status=status,
        requests=budget.used,
        fetched=len(candidates),
        inserted=inserted,
        duplicate=duplicate,
        error_count=error_count,
        test_data_blocked=test_data_blocked,
    )
    return CollectStats(
        source_key=source_key,
        run_id=run_id,
        status=status,
        fetched=len(candidates),
        inserted=inserted,
        duplicate=duplicate,
        request_count=budget.used,
        error_count=error_count,
        test_data_blocked=test_data_blocked,
        error_excerpt=error_excerpt,
        cursor=result.cursor,
    )


def parse_cursor(raw: str | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


__all__ = ["CollectStats", "collect_source", "parse_cursor"]
