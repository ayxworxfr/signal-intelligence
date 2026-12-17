"""SQLite connection helpers and transaction management."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


def connect(path: Path | str) -> sqlite3.Connection:
    """Open a UTF-8 SQLite connection with the project's required PRAGMAs."""
    path_str = str(path)
    if path_str != ":memory:":
        Path(path_str).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path_str, timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    if path_str != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def connect_for_command(path: Path | str, *, dry_run: bool = False) -> sqlite3.Connection:
    """Open the DB, using an empty in-memory schema for dry runs before first creation."""
    path_str = str(path)
    if dry_run and path_str != ":memory:" and not Path(path_str).exists():
        conn = connect(":memory:")
        from .migrations import apply_migrations_to_connection

        apply_migrations_to_connection(conn)
        return conn
    return connect(path)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """Explicit immediate transaction; rolls back on error."""
    if conn.in_transaction:
        yield conn
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def row_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


def rows_dict(rows: list[sqlite3.Row]) -> list[dict]:
    return [row_dict(row) or {} for row in rows]


def table_counts(conn: sqlite3.Connection, table_names: list[str] | None = None) -> dict[str, int]:
    if table_names is None:
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        table_names = [row["name"] for row in rows]
    counts: dict[str, int] = {}
    for name in table_names:
        safe = name.replace('"', '""')
        try:
            counts[name] = int(conn.execute(f'SELECT COUNT(*) FROM "{safe}"').fetchone()[0])
        except sqlite3.Error:
            continue
    return counts
