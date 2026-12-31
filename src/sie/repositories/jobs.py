"""Repository functions for analysis_jobs and leases."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from ..clock import parse_iso, to_iso
from ..db import transaction


CLAIM_SQL = """
UPDATE analysis_jobs
   SET status = 'processing', lease_owner = ?, attempts = attempts + 1,
       started_at = ?, heartbeat_at = ?, lease_expires_at = ?
 WHERE id = (
   SELECT id FROM analysis_jobs
    WHERE attempts < ?
      AND (
        (status IN ('pending','failed') AND (next_attempt_at IS NULL OR next_attempt_at <= ?))
        OR (status = 'processing' AND lease_expires_at < ?)
      )
      AND EXISTS (
        SELECT 1 FROM signal_bundles b
        WHERE b.id = analysis_jobs.bundle_id AND b.status = 'active'
      )
      AND (
        ? = 0
        OR EXISTS (
          SELECT 1 FROM bundle_members bm
          JOIN normalized_signals n ON n.id = bm.signal_id
          JOIN raw_signals r ON r.id = n.raw_id
          JOIN sources s ON s.id = r.source_id
          WHERE bm.bundle_id = analysis_jobs.bundle_id
            AND COALESCE(json_extract(s.config_json, '$.route'), 'demand') <> 'content'
        )
      )
      AND (
        ? = 0
        OR NOT (
          EXISTS (
            SELECT 1 FROM bundle_members bm
            JOIN normalized_signals n ON n.id = bm.signal_id
            JOIN raw_signals r ON r.id = n.raw_id
            JOIN sources s ON s.id = r.source_id
            WHERE bm.bundle_id = analysis_jobs.bundle_id
              AND COALESCE(json_extract(s.config_json, '$.route'), 'demand') = 'content'
              AND s.id IN (SELECT value FROM json_each(?))
          )
          AND NOT EXISTS (
            SELECT 1 FROM bundle_members bm
            JOIN normalized_signals n ON n.id = bm.signal_id
            JOIN raw_signals r ON r.id = n.raw_id
            JOIN sources s ON s.id = r.source_id
            WHERE bm.bundle_id = analysis_jobs.bundle_id
              AND COALESCE(json_extract(s.config_json, '$.route'), 'demand') <> 'content'
          )
        )
      )
    ORDER BY priority_key DESC, id ASC
    LIMIT 1
 )
RETURNING id, bundle_id, attempts, task_type, input_hash, prompt_version, schema_version, model_name
"""


def content_jobs_started_by_source_between(
    conn: sqlite3.Connection,
    start_iso: str,
    end_iso: str,
) -> dict[int, int]:
    """Count content-only analysis jobs started per content source in a local-day window."""
    rows = conn.execute(
        """
        SELECT r.source_id AS source_id, COUNT(DISTINCT j.id) AS jobs
        FROM analysis_jobs j
        JOIN bundle_members bm ON bm.bundle_id = j.bundle_id
        JOIN normalized_signals n ON n.id = bm.signal_id
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        WHERE j.started_at >= ? AND j.started_at < ?
          AND COALESCE(json_extract(s.config_json, '$.route'), 'demand') = 'content'
          AND NOT EXISTS (
            SELECT 1 FROM bundle_members bm2
            JOIN normalized_signals n2 ON n2.id = bm2.signal_id
            JOIN raw_signals r2 ON r2.id = n2.raw_id
            JOIN sources s2 ON s2.id = r2.source_id
            WHERE bm2.bundle_id = j.bundle_id
              AND COALESCE(json_extract(s2.config_json, '$.route'), 'demand') <> 'content'
          )
        GROUP BY r.source_id
        """,
        (start_iso, end_iso),
    ).fetchall()
    return {int(row["source_id"]): int(row["jobs"] or 0) for row in rows}


def content_jobs_started_between(
    conn: sqlite3.Connection,
    start_iso: str,
    end_iso: str,
) -> int:
    """Count content-only analysis jobs started in a local-day window."""
    row = conn.execute(
        """
        SELECT COUNT(DISTINCT j.id)
        FROM analysis_jobs j
        WHERE j.started_at >= ? AND j.started_at < ?
          AND EXISTS (
            SELECT 1 FROM bundle_members bm WHERE bm.bundle_id = j.bundle_id
          )
          AND NOT EXISTS (
            SELECT 1 FROM bundle_members bm
            JOIN normalized_signals n ON n.id = bm.signal_id
            JOIN raw_signals r ON r.id = n.raw_id
            JOIN sources s ON s.id = r.source_id
            WHERE bm.bundle_id = j.bundle_id
              AND COALESCE(json_extract(s.config_json, '$.route'), 'demand') <> 'content'
          )
        """,
        (start_iso, end_iso),
    ).fetchone()
    return int(row[0] or 0)


def create_job(
    conn: sqlite3.Connection,
    *,
    bundle_id: int,
    prompt_version: str,
    schema_version: str,
    model_name: str,
    input_hash: str,
    task_type: str,
    priority_key: int,
    create_time: str,
) -> int | None:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO analysis_jobs (
              bundle_id, prompt_version, schema_version, model_name, input_hash,
              task_type, status, priority_key, attempts, create_time
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, 0, ?)
            """,
            (
                bundle_id,
                prompt_version,
                schema_version,
                model_name,
                input_hash,
                task_type,
                priority_key,
                create_time,
            ),
        )
        if cur.rowcount == 0:
            row = conn.execute(
                """
                SELECT id FROM analysis_jobs
                WHERE bundle_id = ? AND prompt_version = ? AND schema_version = ?
                  AND model_name = ? AND input_hash = ?
                """,
                (bundle_id, prompt_version, schema_version, model_name, input_hash),
            ).fetchone()
            return int(row["id"]) if row else None
        return int(cur.lastrowid)


def claim_job(
    conn: sqlite3.Connection,
    *,
    owner: str,
    now_iso: str,
    lease_minutes: int = 10,
    max_attempts: int = 3,
    exclude_content: bool = False,
    capped_content_source_ids: list[int] | None = None,
) -> dict[str, Any] | None:
    now = parse_iso(now_iso)
    assert now is not None
    expires = to_iso(now + timedelta(minutes=lease_minutes))
    capped_ids = sorted({int(source_id) for source_id in (capped_content_source_ids or [])})
    with transaction(conn):
        row = conn.execute(
            CLAIM_SQL,
            (
                owner,
                now_iso,
                now_iso,
                expires,
                max_attempts,
                now_iso,
                now_iso,
                1 if exclude_content else 0,
                1 if capped_ids else 0,
                json.dumps(capped_ids),
            ),
        ).fetchone()
    return dict(row) if row else None


def heartbeat(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    owner: str,
    now_iso: str,
    lease_minutes: int = 10,
) -> bool:
    now = parse_iso(now_iso)
    assert now is not None
    expires = to_iso(now + timedelta(minutes=lease_minutes))
    with transaction(conn):
        cur = conn.execute(
            """
            UPDATE analysis_jobs
            SET heartbeat_at = ?, lease_expires_at = ?
            WHERE id = ? AND lease_owner = ? AND status = 'processing'
            """,
            (now_iso, expires, job_id, owner),
        )
        return cur.rowcount > 0


def finish_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    status: str,
    finished_at: str,
    last_error: str | None = None,
) -> None:
    with transaction(conn):
        conn.execute(
            """
            UPDATE analysis_jobs
            SET status = ?, finished_at = ?, lease_owner = NULL,
                lease_expires_at = NULL, heartbeat_at = NULL, last_error = ?
            WHERE id = ?
            """,
            (status, finished_at, last_error, job_id),
        )


def retry_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    next_attempt_at: str | None,
    last_error: str | None,
    decrement_attempt: bool = False,
) -> None:
    with transaction(conn):
        if decrement_attempt:
            conn.execute(
                """
                UPDATE analysis_jobs
                SET status = 'pending', lease_owner = NULL, lease_expires_at = NULL,
                    heartbeat_at = NULL, next_attempt_at = ?, last_error = ?,
                    attempts = MAX(attempts - 1, 0), started_at = NULL
                WHERE id = ?
                """,
                (next_attempt_at, last_error, job_id),
            )
        else:
            conn.execute(
                """
                UPDATE analysis_jobs
                SET status = 'pending', lease_owner = NULL, lease_expires_at = NULL,
                    heartbeat_at = NULL, next_attempt_at = ?, last_error = ?
                WHERE id = ?
                """,
                (next_attempt_at, last_error, job_id),
            )


def fail_job(
    conn: sqlite3.Connection,
    job_id: int,
    *,
    finished_at: str,
    last_error: str,
) -> None:
    with transaction(conn):
        conn.execute(
            """
            UPDATE analysis_jobs
            SET status = 'failed', finished_at = ?, lease_owner = NULL,
                lease_expires_at = NULL, heartbeat_at = NULL, last_error = ?,
                next_attempt_at = '9999-12-31T23:59:59Z'
            WHERE id = ?
            """,
            (finished_at, last_error, job_id),
        )


def cancel_pending_for_bundles(
    conn: sqlite3.Connection,
    bundle_ids: list[int],
    *,
    finished_at: str,
    reason: str,
) -> int:
    ids = sorted({int(bid) for bid in bundle_ids})
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with transaction(conn):
        cur = conn.execute(
            f"""
            UPDATE analysis_jobs
            SET status = 'cancelled', finished_at = ?, lease_owner = NULL,
                lease_expires_at = NULL, heartbeat_at = NULL, last_error = ?
            WHERE bundle_id IN ({placeholders})
              AND status IN ('pending', 'failed')
            """,
            (finished_at, reason, *ids),
        )
        return int(cur.rowcount or 0)


def get_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM analysis_jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def list_jobs(conn: sqlite3.Connection, status: str | None = None) -> list[dict[str, Any]]:
    if status:
        rows = conn.execute(
            "SELECT * FROM analysis_jobs WHERE status = ? ORDER BY id", (status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM analysis_jobs ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def pending_count(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM analysis_jobs WHERE status = 'pending'").fetchone()[0])
