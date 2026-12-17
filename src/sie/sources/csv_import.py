"""CSV import for curated job descriptions (and other tabular signals)."""

from __future__ import annotations

import csv
import hashlib
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..clock import Clock
from ..dataset import is_reserved_test_url, test_data_blocked_message
from ..errors import BusinessError
from ..logging import get_logger, sanitize_error
from ..repositories import signals as signals_repo
from ..repositories import sources as sources_repo
from .base import canonical_payload_json, payload_hash


@dataclass
class CsvImportStats:
    source_key: str
    run_id: str | None = None
    status: str = "ok"
    fetched: int = 0
    inserted: int = 0
    duplicate: int = 0
    error_count: int = 0
    test_data_blocked: int = 0
    errors: list[str] = field(default_factory=list)
    dry_run: bool = False


def _first(row: dict[str, str], *names: str) -> str | None:
    for name in names:
        value = row.get(name)
        if value is not None and str(value).strip() != "":
            return str(value).strip()
    return None


def _normalize_row(row: dict[str, str]) -> tuple[dict[str, Any] | None, str | None]:
    external_id = _first(row, "external_id", "id", "job_id")
    body = _first(row, "body", "content", "description", "jd", "text")
    if not external_id:
        return None, "missing external_id"
    if not body:
        return None, "empty body"
    title = _first(row, "title", "position", "job_title")
    author_id = _first(row, "author_id", "company_id")
    author_name = _first(row, "author_name", "author", "company")
    published_at = _first(row, "published_at", "date", "posted_at")
    url = _first(row, "source_url", "url", "link")
    lang = _first(row, "lang", "language")
    content_type = _first(row, "content_type") or "jd"
    metadata_raw = _first(row, "metadata_json")
    metadata: dict[str, Any] = {}
    if metadata_raw:
        try:
            parsed = json.loads(metadata_raw)
            if isinstance(parsed, dict):
                metadata.update(parsed)
        except json.JSONDecodeError:
            metadata["metadata_raw"] = metadata_raw
    known = {
        "external_id", "id", "job_id", "body", "content", "description", "jd", "text",
        "title", "position", "job_title", "author_id", "company_id", "author_name",
        "author", "company", "published_at", "date", "posted_at", "source_url", "url",
        "link", "lang", "language", "content_type", "metadata_json",
    }
    extras = {k: v for k, v in row.items() if k not in known and v not in (None, "")}
    if extras:
        metadata["extra"] = extras
    payload = {
        "external_id": external_id,
        "title": title,
        "body": body,
        "author_id": author_id,
        "author_name": author_name,
        "published_at": published_at,
        "source_url": url,
        "lang": lang,
        "content_type": content_type,
        "metadata": metadata,
        "fields": dict(row),
    }
    return {
        "external_id": external_id,
        "url": url,
        "published_at": published_at,
        "payload": payload,
    }, None


def import_csv(
    conn,
    *,
    clock: Clock,
    source_key: str,
    path: Path | str,
    settings: Any = None,
    limit: int | None = None,
    dry_run: bool = False,
    run_id: str | None = None,
) -> CsvImportStats:
    source = sources_repo.get_source(conn, source_key)
    if source is None:
        raise BusinessError(f"source {source_key!r} is not configured; add it before importing CSV")
    file_path = Path(path)
    if not file_path.exists():
        raise BusinessError(f"CSV file not found: {file_path}")

    run_id = run_id or str(uuid.uuid4())
    logger = get_logger({"run_id": run_id, "source_key": source_key})
    started = clock.now_iso()
    rows: list[tuple[int, dict[str, str]]] = []
    try:
        with file_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            if reader.fieldnames is None:
                raise BusinessError("CSV file has no header row")
            for idx, row in enumerate(reader, start=2):
                rows.append((idx, row))
                if limit is not None and len(rows) >= limit:
                    break
    except OSError as exc:
        raise BusinessError(f"cannot read CSV file: {exc}") from exc

    stats = CsvImportStats(source_key=source_key, run_id=None if dry_run else run_id, dry_run=dry_run)
    stats.fetched = len(rows)
    allow_test_data = bool(getattr(settings, "allow_test_data", False))
    records: list[tuple[int, dict[str, Any], str]] = []
    for line_no, row in rows:
        normalized, error = _normalize_row(row)
        if error:
            stats.errors.append(f"line {line_no}: {error}")
            continue
        assert normalized is not None
        if not allow_test_data and is_reserved_test_url(normalized["url"]):
            stats.test_data_blocked += 1
            stats.errors.append(f"line {line_no}: {test_data_blocked_message()}")
            continue
        payload_json = canonical_payload_json(normalized["payload"])
        records.append(
            (
                line_no,
                {
                    "source_id": int(source["id"]),
                    "external_id": normalized["external_id"],
                    "url": normalized["url"],
                    "published_at": normalized["published_at"],
                    "fetched_at": clock.now_iso(),
                    "http_status": None,
                    "content_hash": payload_hash(payload_json),
                    "payload_json": payload_json,
                },
                "",
            )
        )
    stats.error_count = len(stats.errors)

    if dry_run:
        stats.status = "dry_run"
        stats.inserted = 0
        stats.duplicate = 0
        return stats

    run_pk = sources_repo.create_source_run(
        conn,
        run_id=run_id,
        source_id=int(source["id"]),
        started_at=started,
    )
    del run_pk
    for _, record, _ in records:
        if sources_repo.insert_raw_signal(conn, record):
            stats.inserted += 1
        else:
            stats.duplicate += 1
    if stats.errors:
        stats.status = "partial" if stats.inserted > 0 or stats.duplicate > 0 else "failed"
    else:
        stats.status = "ok"
    error_excerpt = None
    if stats.errors:
        error_excerpt = sanitize_error("; ".join(stats.errors[:5]), max_len=500)
    finished_at = clock.now_iso()
    sources_repo.update_source_run(
        conn,
        run_id,
        finished_at=finished_at,
        status=stats.status,
        request_count=0,
        fetched=stats.fetched,
        inserted=stats.inserted,
        duplicate=stats.duplicate,
        error_count=stats.error_count,
        error_excerpt=error_excerpt,
        cursor_json=None,
    )
    from .schedule import next_run_at

    sources_repo.update_source_runtime(
        conn,
        int(source["id"]),
        last_run_at=started,
        next_run_at=next_run_at(source["schedule"], clock.now()),
        update_time=finished_at,
    )
    logger.info(
        "csv_imported",
        status=stats.status,
        fetched=stats.fetched,
        inserted=stats.inserted,
        duplicate=stats.duplicate,
        test_data_blocked=stats.test_data_blocked,
        error_count=stats.error_count,
    )
    return stats
