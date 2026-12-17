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
        "004_worker_schedule_and_reports.sql",
        "005_processing_results_dedupe.sql",
        "006_excluded_signals.sql",
        "007_opportunity_merge.sql",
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
    assert len(second.skipped) == 7


def test_migration_004_schedules_pipeline_reports_and_is_idempotent(tmp_path):
    db_path = tmp_path / "sie.db"
    apply_migrations(db_path)
    conn = connect(db_path)
    try:
        rows = {
            row["task_key"]: dict(row)
            for row in conn.execute("SELECT * FROM worker_tasks ORDER BY id").fetchall()
        }
        assert set(rows) == {
            "pipeline",
            "backup",
            "pipeline_full",
            "report_daily",
            "report_weekly",
        }
        assert rows["pipeline"]["schedule_json"] == '{"kind":"interval","minutes":120}'
        assert rows["pipeline"]["next_run_at"] == "1970-01-01T00:00:00Z"
        assert rows["pipeline_full"]["schedule_json"] == (
            '{"kind":"daily","at":"02:20","tz":"Asia/Shanghai"}'
        )
        assert rows["report_daily"]["schedule_json"] == (
            '{"kind":"daily","at":"07:10","tz":"Asia/Shanghai"}'
        )
        assert rows["report_weekly"]["schedule_json"] == (
            '{"kind":"daily","at":"08:10","tz":"Asia/Shanghai"}'
        )
    finally:
        conn.close()

    again = apply_migrations(db_path)
    assert again.applied == []
    conn = connect(db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM worker_tasks").fetchone()[0] == 5
    finally:
        conn.close()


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


def test_migration_007_supports_merged_status_and_parent_id(tmp_path):
    db_path = tmp_path / "sie.db"
    apply_migrations(db_path)
    conn = connect(db_path)
    try:
        conn.execute(
            """
            INSERT INTO opportunities (
              opp_key, title, summary, status, v_grade, first_seen_at, create_time, update_time
            ) VALUES ('k1', 't1', 's1', 'candidate', 'V0', '2026-12-17T00:00:00Z',
                      '2026-12-17T00:00:00Z', '2026-12-17T00:00:00Z')
            """
        )
        parent_id = conn.execute("SELECT id FROM opportunities WHERE opp_key='k1'").fetchone()[0]
        conn.execute(
            """
            INSERT INTO opportunities (
              opp_key, title, summary, status, parent_id, v_grade, first_seen_at, create_time, update_time
            ) VALUES ('k2', 't2', 's2', 'merged', ?, 'V0', '2026-12-17T00:00:00Z',
                      '2026-12-17T00:00:00Z', '2026-12-17T00:00:00Z')
            """,
            (parent_id,),
        )
        row = conn.execute("SELECT status, parent_id FROM opportunities WHERE opp_key='k2'").fetchone()
        assert row["status"] == "merged" and row["parent_id"] == parent_id
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "excluded_signals" in tables
    finally:
        conn.close()
