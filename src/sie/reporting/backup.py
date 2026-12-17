"""Consistent SQLite backups, verification, and retention."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from ..clock import Clock
from ..db import connect, table_counts
from ..errors import BusinessError

_DATE_FORMAT = "%Y-%m-%d"


@dataclass
class BackupResult:
    path: Path | None
    integrity_ok: bool = True
    table_counts: dict[str, int] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)
    dry_run: bool = False


@dataclass
class VerifyResult:
    ok: bool
    differences: dict[str, tuple[int, int]] = field(default_factory=dict)
    error: str | None = None


def _backup_date(path: Path) -> date | None:
    name = path.name
    if not (name.startswith("sie-") and name.endswith(".db")):
        return None
    try:
        return date.fromisoformat(name[len("sie-") : -len(".db")])
    except ValueError:
        return None


def _table_names(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row["name"] for row in rows]


def verify_backup(source_conn: sqlite3.Connection, backup_path: Path | str) -> VerifyResult:
    path = Path(backup_path)
    if not path.exists():
        return VerifyResult(ok=False, error=f"backup file not found: {path}")
    backup_conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    backup_conn.row_factory = sqlite3.Row
    try:
        source_counts = table_counts(source_conn)
        backup_counts = table_counts(backup_conn)
        differences: dict[str, tuple[int, int]] = {}
        for name in sorted(set(source_counts) | set(backup_counts)):
            a = int(source_counts.get(name, 0))
            b = int(backup_counts.get(name, 0))
            if a != b:
                differences[name] = (a, b)
        return VerifyResult(ok=not differences, differences=differences)
    finally:
        backup_conn.close()


def create_backup(
    conn: sqlite3.Connection,
    *,
    clock: Clock,
    backup_dir: Path | str,
    retain: int = 14,
    dry_run: bool = False,
) -> BackupResult:
    if retain < 0:
        raise BusinessError("retain must be >= 0")
    directory = Path(backup_dir)
    today = clock.today_cst()
    target = directory / f"sie-{today}.db"
    if dry_run:
        return BackupResult(path=None, dry_run=True)
    directory.mkdir(parents=True, exist_ok=True)
    temp_target = target.with_suffix(".db.tmp")
    if temp_target.exists():
        temp_target.unlink()
    dest = sqlite3.connect(str(temp_target))
    try:
        conn.backup(dest)
        dest.commit()
        integrity = dest.execute("PRAGMA integrity_check").fetchone()
        integrity_ok = bool(integrity and integrity[0] == "ok")
    finally:
        dest.close()
    if not integrity_ok:
        temp_target.unlink(missing_ok=True)
        raise BusinessError("backup integrity_check failed")
    temp_target.replace(target)

    # Verify all table row counts before retention cleanup.
    check = verify_backup(conn, target)
    if not check.ok:
        raise BusinessError(f"backup verification failed: {check.differences}")
    removed: list[str] = []
    backups = sorted(
        [p for p in directory.glob("sie-*.db") if _backup_date(p) is not None],
        key=lambda p: (_backup_date(p) or date.min, p.name),
    )
    cutoff = date.fromisoformat(today) - timedelta(days=retain)
    keep = backups[-retain:] if retain > 0 else []
    keep_names = {p.name for p in keep}
    for path in backups:
        file_date = _backup_date(path)
        if path.name not in keep_names or (file_date is not None and file_date < cutoff):
            try:
                path.unlink()
                removed.append(path.name)
            except OSError:
                pass
    return BackupResult(
        path=target,
        integrity_ok=True,
        table_counts=table_counts(conn),
        removed=removed,
    )
