"""Repository functions for the internal maintenance-task scheduler table."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..db import transaction


def list_tasks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM worker_tasks ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def get_task(conn: sqlite3.Connection, task_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM worker_tasks WHERE task_key = ?", (task_key,)).fetchone()
    return dict(row) if row else None


def due_tasks(conn: sqlite3.Connection, now_iso: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT * FROM worker_tasks
        WHERE next_run_at IS NULL OR next_run_at <= ?
        ORDER BY COALESCE(next_run_at, ''), id
        """,
        (now_iso,),
    ).fetchall()
    return [dict(row) for row in rows]


def update_task_runtime(
    conn: sqlite3.Connection,
    task_key: str,
    *,
    next_run_at: str | None,
    last_run_at: str | None,
    last_status: str | None,
    last_error: str | None,
    update_time: str,
) -> None:
    with transaction(conn):
        conn.execute(
            """
            UPDATE worker_tasks
            SET next_run_at = ?, last_run_at = ?, last_status = ?, last_error = ?, update_time = ?
            WHERE task_key = ?
            """,
            (next_run_at, last_run_at, last_status, last_error, update_time, task_key),
        )


def claim_due_task(
    conn: sqlite3.Connection,
    task_key: str,
    *,
    now_iso: str,
    started_at: str,
    next_run_at: str | None,
    update_time: str,
) -> bool:
    """Atomically claim a due maintenance task by advancing its next run time."""
    with transaction(conn):
        cur = conn.execute(
            """
            UPDATE worker_tasks
            SET next_run_at = ?, last_run_at = ?, last_status = 'running',
                last_error = NULL, update_time = ?
            WHERE task_key = ?
              AND (next_run_at IS NULL OR next_run_at <= ?)
            """,
            (next_run_at, started_at, update_time, task_key, now_iso),
        )
        return cur.rowcount > 0
