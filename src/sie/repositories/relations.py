"""Repository functions for signal relations."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..db import transaction


def insert_relation(
    conn: sqlite3.Connection,
    *,
    from_signal_id: int,
    to_signal_id: int,
    rel_type: str,
    score: float | None,
    algorithm_version: str,
    create_time: str,
) -> bool:
    if from_signal_id == to_signal_id:
        return False
    a, b = sorted((from_signal_id, to_signal_id))
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO signal_relations (
              from_signal_id, to_signal_id, rel_type, score, algorithm_version, create_time
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (a, b, rel_type, score, algorithm_version, create_time),
        )
        return cur.rowcount > 0


def list_relations(conn: sqlite3.Connection, rel_type: str | None = None) -> list[dict[str, Any]]:
    if rel_type:
        rows = conn.execute(
            "SELECT * FROM signal_relations WHERE rel_type = ? ORDER BY id", (rel_type,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM signal_relations ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def has_relation(
    conn: sqlite3.Connection,
    a: int,
    b: int,
    rel_types: tuple[str, ...] | None = None,
) -> bool:
    a, b = sorted((a, b))
    if rel_types:
        placeholders = ",".join("?" for _ in rel_types)
        row = conn.execute(
            f"""
            SELECT 1 FROM signal_relations
            WHERE from_signal_id = ? AND to_signal_id = ? AND rel_type IN ({placeholders})
            LIMIT 1
            """,
            (a, b, *rel_types),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT 1 FROM signal_relations WHERE from_signal_id = ? AND to_signal_id = ? LIMIT 1",
            (a, b),
        ).fetchone()
    return row is not None
