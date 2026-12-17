"""Ordered, checksum-verified SQL migrations."""

from __future__ import annotations

import hashlib
import os
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .db import connect
from .errors import ConfigError, MigrationError

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def _default_migrations_dir() -> Path:
    override = os.environ.get("SIE_MIGRATIONS_DIR")
    if override:
        return Path(override).expanduser()
    if DEFAULT_MIGRATIONS_DIR.is_dir():
        return DEFAULT_MIGRATIONS_DIR
    cwd_candidate = Path.cwd() / "migrations"
    if cwd_candidate.is_dir():
        return cwd_candidate
    return DEFAULT_MIGRATIONS_DIR


@dataclass
class MigrationReport:
    applied: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)


def split_sql_statements(sql: str) -> list[str]:
    """Split SQL into complete statements, preserving trigger bodies and comments."""
    statements: list[str] = []
    buffer = ""
    for ch in sql:
        buffer += ch
        if ch == ";" and sqlite3.complete_statement(buffer):
            stmt = buffer.strip()
            if stmt:
                statements.append(stmt)
            buffer = ""
    tail = buffer.strip()
    if tail:
        meaningful = [part.strip() for part in tail.splitlines() if part.strip() and not part.strip().startswith("--")]
        if meaningful:
            statements.append(tail)
    return statements


def _checksum(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _migration_files(migrations_dir: Path) -> list[Path]:
    if not migrations_dir.exists():
        raise ConfigError(f"migrations directory not found: {migrations_dir}")
    files = sorted(p for p in migrations_dir.glob("*.sql") if p.is_file())
    if not files:
        raise ConfigError(f"no migration files in {migrations_dir}")
    return files


def _ensure_migration_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          filename TEXT PRIMARY KEY,
          checksum TEXT NOT NULL,
          applied_at TEXT NOT NULL
        )
        """
    )


def _applied(conn: sqlite3.Connection) -> dict[str, str]:
    try:
        rows = conn.execute("SELECT filename, checksum FROM schema_migrations").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {row["filename"]: row["checksum"] for row in rows}


def pending_migrations(
    migrations_dir: Path | None = None,
    applied: dict[str, str] | None = None,
) -> list[Path]:
    directory = Path(migrations_dir) if migrations_dir else _default_migrations_dir()
    files = _migration_files(directory)
    applied = applied or {}
    pending: list[Path] = []
    for path in files:
        checksum = _checksum(path.read_text(encoding="utf-8"))
        if path.name in applied:
            if applied[path.name] != checksum:
                raise ConfigError(f"migration checksum changed for {path.name}")
            continue
        pending.append(path)
    return pending


def apply_migrations_to_connection(conn: sqlite3.Connection, migrations_dir: Path | str | None = None) -> None:
    """Apply all migrations directly to an existing connection (used for in-memory dry runs)."""
    directory = Path(migrations_dir) if migrations_dir else _default_migrations_dir()
    for path in _migration_files(directory):
        for statement in split_sql_statements(path.read_text(encoding="utf-8")):
            if statement.lstrip().upper().startswith("PRAGMA"):
                continue
            conn.execute(statement)


def apply_migrations(
    db_path: Path | str,
    migrations_dir: Path | str | None = None,
    *,
    dry_run: bool = False,
    target: str | None = None,
) -> MigrationReport:
    directory = Path(migrations_dir) if migrations_dir else _default_migrations_dir()
    files = _migration_files(directory)
    if target:
        if target not in {p.name for p in files}:
            raise ConfigError(f"unknown migration target: {target}")
        files = [p for p in files if p.name <= target]
    report = MigrationReport()

    if dry_run:
        applied: dict[str, str] = {}
        path_str = str(db_path)
        if path_str != ":memory:" and Path(path_str).exists():
            conn = connect(path_str)
            try:
                applied = _applied(conn)
            finally:
                conn.close()
        for path in files:
            checksum = _checksum(path.read_text(encoding="utf-8"))
            if path.name in applied:
                if applied[path.name] != checksum:
                    raise ConfigError(f"migration checksum changed for {path.name}")
                report.skipped.append(path.name)
            else:
                report.pending.append(path.name)
        return report

    conn = connect(db_path)
    try:
        _ensure_migration_table(conn)
        applied = _applied(conn)
        for path in files:
            sql_text = path.read_text(encoding="utf-8")
            checksum = _checksum(sql_text)
            if path.name in applied:
                if applied[path.name] != checksum:
                    raise ConfigError(f"migration checksum changed for {path.name}")
                report.skipped.append(path.name)
                continue
            statements = split_sql_statements(sql_text)
            pragmas = [s for s in statements if s.lstrip().upper().startswith("PRAGMA")]
            body = [s for s in statements if not s.lstrip().upper().startswith("PRAGMA")]
            for pragma in pragmas:
                try:
                    conn.execute(pragma)
                except sqlite3.Error as exc:
                    raise MigrationError(f"migration {path.name} failed on PRAGMA: {exc}") from exc
            try:
                conn.execute("BEGIN IMMEDIATE")
                for statement in body:
                    conn.execute(statement)
                applied_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                conn.execute(
                    "INSERT INTO schema_migrations(filename, checksum, applied_at) VALUES (?, ?, ?)",
                    (path.name, checksum, applied_at),
                )
                conn.execute("COMMIT")
            except Exception as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise MigrationError(f"migration {path.name} failed: {exc}") from exc
            report.applied.append(path.name)
        return report
    finally:
        conn.close()
