from __future__ import annotations

from sie.cli import main


def test_cli_help_and_unknown_command(capsys):
    assert main(["--help"]) == 0
    assert main(["not-a-command"]) == 2
    captured = capsys.readouterr()
    assert "usage" in captured.out.lower() or "usage" in captured.err.lower()


def test_db_migrate_dry_run_does_not_create_file(tmp_path, monkeypatch):
    db_path = tmp_path / "new.db"
    monkeypatch.setenv("SIE_DB_PATH", str(db_path))
    assert main(["db", "migrate", "--dry-run"]) == 0
    assert not db_path.exists()


def test_db_migrate_twice(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "sie.db"
    monkeypatch.setenv("SIE_DB_PATH", str(db_path))
    assert main(["db", "migrate"]) == 0
    assert main(["db", "migrate"]) == 0
    out = capsys.readouterr().out
    assert "001_schema_core.sql" in out
    assert "applied: none" in out
