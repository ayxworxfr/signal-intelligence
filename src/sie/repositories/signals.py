"""Repository functions for normalized signals."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db import transaction


def row_to_normalized(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for key in ("category",):
        if key in data:
            continue
    return data


def insert_normalized(conn: sqlite3.Connection, record: dict[str, Any]) -> int | None:
    """Insert a normalized record, returning its id or None if already present."""
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO normalized_signals (
              raw_id, normalization_version, external_id, title, body,
              author_id, author_name, published_at, collected_at, source_url,
              lang, content_type, content_hash, metadata_json, create_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record["raw_id"],
                record["normalization_version"],
                record["external_id"],
                record.get("title"),
                record["body"],
                record.get("author_id"),
                record.get("author_name"),
                record.get("published_at"),
                record["collected_at"],
                record.get("source_url"),
                record.get("lang"),
                record.get("content_type"),
                record["content_hash"],
                record.get("metadata_json", "{}"),
                record["create_time"],
            ),
        )
        if cur.rowcount == 0:
            row = conn.execute(
                "SELECT id FROM normalized_signals WHERE raw_id = ? AND normalization_version = ?",
                (record["raw_id"], record["normalization_version"]),
            ).fetchone()
            return int(row["id"]) if row else None
        return int(cur.lastrowid)


def get_normalized(conn: sqlite3.Connection, signal_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT n.*, r.source_id, r.payload_json, r.http_status,
               s.source_key, s.kind AS source_kind
        FROM normalized_signals n
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        WHERE n.id = ?
        """,
        (signal_id,),
    ).fetchone()
    return dict(row) if row else None


def list_normalized(conn: sqlite3.Connection, version: str | None = None) -> list[dict[str, Any]]:
    if version is None:
        rows = conn.execute(
            """
            SELECT n.*, r.source_id, s.source_key
            FROM normalized_signals n
            JOIN raw_signals r ON r.id = n.raw_id
            JOIN sources s ON s.id = r.source_id
            ORDER BY n.id
            """
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT n.*, r.source_id, s.source_key
            FROM normalized_signals n
            JOIN raw_signals r ON r.id = n.raw_id
            JOIN sources s ON s.id = r.source_id
            WHERE n.normalization_version = ?
            ORDER BY n.id
            """,
            (version,),
        ).fetchall()
    return [dict(row) for row in rows]


def raw_without_normalization(
    conn: sqlite3.Connection, version: str, limit: int | None = None
) -> list[dict[str, Any]]:
    sql = """
        SELECT r.*, s.source_key, s.kind AS source_kind, s.display_name
        FROM raw_signals r
        JOIN sources s ON s.id = r.source_id
        WHERE NOT EXISTS (
          SELECT 1 FROM normalized_signals n
          WHERE n.raw_id = r.id AND n.normalization_version = ?
        )
        ORDER BY r.id
    """
    params: list[Any] = [version]
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)
    rows = conn.execute(sql, params).fetchall()
    return [dict(row) for row in rows]


def find_earlier_by_hash(
    conn: sqlite3.Connection, content_hash: str, signal_id: int
) -> int | None:
    row = conn.execute(
        """
        SELECT id FROM normalized_signals
        WHERE content_hash = ? AND id < ?
        ORDER BY id ASC LIMIT 1
        """,
        (content_hash, signal_id),
    ).fetchone()
    return int(row["id"]) if row else None


def count_signals(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM normalized_signals").fetchone()[0])


def normalized_metadata(record: dict[str, Any]) -> dict[str, Any]:
    raw = record.get("metadata_json")
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}


# Raw-signal SQL used to live in sources.py; expose it here too for callers that
# treat all signal tables as one repository.
def insert_raw_signal(conn: sqlite3.Connection, record: dict[str, Any]) -> bool:
    from .sources import insert_raw_signal as _insert

    return _insert(conn, record)


def list_raw_signals(conn: sqlite3.Connection, source_id: int | None = None) -> list[dict[str, Any]]:
    from .sources import list_raw_signals as _list

    return _list(conn, source_id=source_id)
