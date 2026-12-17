"""Repository for append-only manual feedback."""

from __future__ import annotations

import sqlite3

from ..db import transaction


def insert_feedback(
    conn: sqlite3.Connection,
    *,
    target_type: str,
    target_id: str,
    label: str,
    note: str | None,
    create_time: str,
) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO user_feedback (target_type, target_id, label, note, create_time)
            VALUES (?, ?, ?, ?, ?)
            """,
            (target_type, target_id, label, note, create_time),
        )
        return int(cur.lastrowid)


def list_feedback(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM user_feedback ORDER BY id").fetchall()
    return [dict(row) for row in rows]
