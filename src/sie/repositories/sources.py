"""Repository functions for sources, source_runs, and raw_signals."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db import transaction


def source_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    try:
        data["schedule"] = json.loads(data.get("schedule_json") or "{}")
    except json.JSONDecodeError:
        data["schedule"] = {}
    try:
        data["config"] = json.loads(data.get("config_json") or "{}")
    except json.JSONDecodeError:
        data["config"] = {}
    if isinstance(data["config"], dict) and data["config"].get("route") is not None:
        data["route"] = data["config"]["route"]
    return data


def content_daily_limits(conn: sqlite3.Connection) -> dict[int, int]:
    """Return per-source daily content analysis limits from config_json."""
    rows = conn.execute("SELECT id, config_json FROM sources").fetchall()
    limits: dict[int, int] = {}
    for row in rows:
        try:
            config = json.loads(row["config_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(config, dict):
            continue
        raw = config.get("content_daily_job_limit")
        if raw is None:
            continue
        try:
            limit = int(raw)
        except (TypeError, ValueError):
            continue
        if limit >= 0:
            limits[int(row["id"])] = limit
    return limits


def list_sources(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM sources ORDER BY source_key").fetchall()
    return [source_row(row) or {} for row in rows]


def get_source(conn: sqlite3.Connection, source_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM sources WHERE source_key = ?", (source_key,)).fetchone()
    return source_row(row)


def get_source_by_id(conn: sqlite3.Connection, source_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM sources WHERE id = ?", (source_id,)).fetchone()
    return source_row(row)


def insert_source(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO sources (
              source_key, display_name, kind, enabled, schedule_json, next_run_at,
              last_run_at, quota_limit, quota_window_sec, terms_url,
              allows_automation, allows_llm, verified_at, config_json,
              create_time, update_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                data["source_key"],
                data["display_name"],
                data["kind"],
                1 if data.get("enabled", True) else 0,
                data["schedule_json"],
                data.get("next_run_at"),
                data.get("last_run_at"),
                data.get("quota_limit"),
                data.get("quota_window_sec"),
                data.get("terms_url"),
                1 if data.get("allows_automation") else 0,
                1 if data.get("allows_llm") else 0,
                data.get("verified_at"),
                data.get("config_json", "{}"),
                data["create_time"],
                data["update_time"],
            ),
        )
        return int(cur.lastrowid)


def update_enabled(conn: sqlite3.Connection, source_key: str, enabled: bool, now: str) -> bool:
    with transaction(conn):
        cur = conn.execute(
            "UPDATE sources SET enabled = ?, update_time = ? WHERE source_key = ?",
            (1 if enabled else 0, now, source_key),
        )
        return cur.rowcount > 0


def update_source(
    conn: sqlite3.Connection,
    source_key: str,
    data: dict[str, Any],
    now: str,
) -> bool:
    """Update editable source config while preserving enabled and runtime fields."""
    with transaction(conn):
        cur = conn.execute(
            """
            UPDATE sources
            SET display_name = ?, kind = ?, schedule_json = ?, quota_limit = ?,
                quota_window_sec = ?, terms_url = ?, allows_automation = ?,
                allows_llm = ?, verified_at = ?, config_json = ?, update_time = ?
            WHERE source_key = ?
            """,
            (
                data["display_name"],
                data["kind"],
                data["schedule_json"],
                data.get("quota_limit"),
                data.get("quota_window_sec"),
                data.get("terms_url"),
                1 if data.get("allows_automation") else 0,
                1 if data.get("allows_llm") else 0,
                data.get("verified_at"),
                data.get("config_json", "{}"),
                now,
                source_key,
            ),
        )
        return cur.rowcount > 0


def update_source_runtime(
    conn: sqlite3.Connection,
    source_id: int,
    *,
    last_run_at: str | None = None,
    next_run_at: str | None = None,
    update_time: str | None = None,
) -> None:
    fields: list[str] = []
    values: list[Any] = []
    if last_run_at is not None:
        fields.append("last_run_at = ?")
        values.append(last_run_at)
    if next_run_at is not None:
        fields.append("next_run_at = ?")
        values.append(next_run_at)
    if update_time is not None:
        fields.append("update_time = ?")
        values.append(update_time)
    if not fields:
        return
    values.append(source_id)
    with transaction(conn):
        conn.execute(f"UPDATE sources SET {', '.join(fields)} WHERE id = ?", values)


def due_sources(conn: sqlite3.Connection, now: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM sources
        WHERE enabled = 1 AND kind != 'csv' AND (next_run_at IS NULL OR next_run_at <= ?)
        ORDER BY COALESCE(next_run_at, ''), id
        """,
        (now,),
    ).fetchall()
    return [source_row(row) or {} for row in rows]


def create_source_run(conn: sqlite3.Connection, *, run_id: str, source_id: int, started_at: str) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO source_runs (run_id, source_id, started_at, status)
            VALUES (?, ?, ?, 'running')
            """,
            (run_id, source_id, started_at),
        )
        return int(cur.lastrowid)


def update_source_run(
    conn: sqlite3.Connection,
    run_id: str,
    *,
    finished_at: str,
    status: str,
    request_count: int,
    fetched: int,
    inserted: int,
    duplicate: int,
    error_count: int,
    error_excerpt: str | None,
    cursor_json: str | None,
) -> None:
    with transaction(conn):
        conn.execute(
            """
            UPDATE source_runs
            SET finished_at = ?, status = ?, request_count = ?, fetched = ?,
                inserted = ?, duplicate = ?, error_count = ?, error_excerpt = ?,
                cursor_json = ?
            WHERE run_id = ?
            """,
            (
                finished_at,
                status,
                request_count,
                fetched,
                inserted,
                duplicate,
                error_count,
                error_excerpt,
                cursor_json,
                run_id,
            ),
        )


def insert_raw_signal(conn: sqlite3.Connection, record: dict[str, Any]) -> bool:
    """Insert one raw signal. Returns True when inserted, False on duplicate."""
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO raw_signals (
              source_id, external_id, url, published_at, fetched_at,
              http_status, content_hash, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["source_id"],
                record["external_id"],
                record.get("url"),
                record.get("published_at"),
                record["fetched_at"],
                record.get("http_status"),
                record["content_hash"],
                record["payload_json"],
            ),
        )
        return cur.rowcount > 0


def list_raw_signals(conn: sqlite3.Connection, source_id: int | None = None) -> list[dict[str, Any]]:
    if source_id is None:
        rows = conn.execute("SELECT * FROM raw_signals ORDER BY id").fetchall()
    else:
        rows = conn.execute("SELECT * FROM raw_signals WHERE source_id = ? ORDER BY id", (source_id,)).fetchall()
    return [dict(row) for row in rows]


def count_raw_since(conn: sqlite3.Connection, since_iso: str) -> int:
    row = conn.execute("SELECT COUNT(*) FROM raw_signals WHERE fetched_at >= ?", (since_iso,)).fetchone()
    return int(row[0])


def recent_request_count(conn: sqlite3.Connection, source_id: int, since_iso: str) -> int:
    row = conn.execute(
        """
        SELECT COALESCE(SUM(request_count), 0)
        FROM source_runs
        WHERE source_id = ? AND started_at >= ?
        """,
        (source_id, since_iso),
    ).fetchone()
    return int(row[0] or 0)


def list_source_runs(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM source_runs ORDER BY id").fetchall()
    return [dict(row) for row in rows]
