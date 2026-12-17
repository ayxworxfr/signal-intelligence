from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from sie import migrations as migrations_module
from sie.db import connect
from sie.errors import ConfigError, MigrationError
from sie.migrations import apply_migrations, split_sql_statements


def test_migrations_create_tables_views_triggers(tmp_path):
    db_path = tmp_path / "sie.db"
    report = apply_migrations(db_path)
    assert report.applied == [
        "001_schema_core.sql",
        "002_schema_opportunity.sql",
        "003_internal_scheduler.sql",
    ]
    conn = connect(db_path)
    try:
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        }
        business = {
            "sources", "source_runs", "raw_signals", "normalized_signals",
            "processing_results", "signal_tags", "signal_relations", "signal_bundles",
            "bundle_members", "analysis_jobs", "analyses", "evidence_items", "ai_usage",
            "opportunities", "opportunity_signals", "opportunity_events", "user_feedback",
        }
        assert business <= tables
        assert "worker_tasks" in tables
        views = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='view'")}
        assert {"v_queue_stats", "v_daily_cost"} <= views
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    finally:
        conn.close()


def test_migrations_idempotent(tmp_path):
    db_path = tmp_path / "sie.db"
    apply_migrations(db_path)
    second = apply_migrations(db_path)
    assert second.applied == []
    assert len(second.skipped) == 3


def test_migration_failure_rolls_back(tmp_path):
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "001_ok.sql").write_text("CREATE TABLE t1 (id INTEGER PRIMARY KEY);", encoding="utf-8")
    (migrations / "002_bad.sql").write_text(
        "CREATE TABLE t2 (id INTEGER PRIMARY KEY);\nTHIS IS NOT SQL;", encoding="utf-8"
    )
    db_path = tmp_path / "sie.db"
    with pytest.raises(MigrationError):
        apply_migrations(db_path, migrations)
    conn = connect(db_path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "t1" in tables
        assert "t2" not in tables
        applied = [r[0] for r in conn.execute("SELECT filename FROM schema_migrations")]
        assert applied == ["001_ok.sql"]
    finally:
        conn.close()


def test_migration_checksum_mismatch(tmp_path):
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    path = migrations / "001_ok.sql"
    path.write_text("CREATE TABLE t1 (id INTEGER PRIMARY KEY);", encoding="utf-8")
    db_path = tmp_path / "sie.db"
    apply_migrations(db_path, migrations)
    path.write_text("CREATE TABLE t1 (id INTEGER PRIMARY KEY, x TEXT);", encoding="utf-8")
    with pytest.raises(ConfigError):
        apply_migrations(db_path, migrations)


def test_split_trigger_statement():
    sql = "CREATE TABLE a(x); CREATE TRIGGER t BEFORE UPDATE ON a BEGIN SELECT RAISE(ABORT,'no'); END;"
    statements = split_sql_statements(sql)
    assert len(statements) == 2
    assert "CREATE TRIGGER" in statements[1]


def test_migrations_resolve_directory_from_env_or_cwd(tmp_path, monkeypatch):
    migrations_dir = tmp_path / "migrations"
    migrations_dir.mkdir()
    (migrations_dir / "001_ok.sql").write_text(
        "CREATE TABLE t1 (id INTEGER PRIMARY KEY);", encoding="utf-8"
    )
    monkeypatch.setattr(migrations_module, "DEFAULT_MIGRATIONS_DIR", tmp_path / "missing")
    monkeypatch.delenv("SIE_MIGRATIONS_DIR", raising=False)
    monkeypatch.chdir(tmp_path)

    cwd_report = apply_migrations(tmp_path / "cwd.db")
    assert cwd_report.applied == ["001_ok.sql"]

    other_dir = tmp_path / "other" / "migrations"
    other_dir.mkdir(parents=True)
    (other_dir / "001_ok.sql").write_text(
        "CREATE TABLE t2 (id INTEGER PRIMARY KEY);", encoding="utf-8"
    )
    monkeypatch.setenv("SIE_MIGRATIONS_DIR", str(other_dir))
    env_report = apply_migrations(tmp_path / "env.db")
    assert env_report.applied == ["001_ok.sql"]
