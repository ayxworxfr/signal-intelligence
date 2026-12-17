from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from sie.cli import main


def _env(monkeypatch, tmp_path: Path):
    backup = tmp_path / "backup"
    monkeypatch.setenv("SIE_DB_PATH", str(tmp_path / "sie.db"))
    monkeypatch.setenv("SIE_BACKUP_DIR", str(backup))
    monkeypatch.setenv("SIE_RULES_DIR", str(Path("rules").resolve()))
    monkeypatch.setenv("SIE_PROMPTS_DIR", str(Path("prompts").resolve()))
    monkeypatch.setenv("SIE_CONFIG_DIR", str(Path("config").resolve()))
    monkeypatch.setenv("SIE_MODEL_BASE_URL", "https://mock.local")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-cli")
    return backup


def test_cli_source_import_process_build_report_backup(tmp_path, monkeypatch, capsys):
    backup = _env(monkeypatch, tmp_path)
    assert main(["db", "migrate"]) == 0
    assert main([
        "source", "add", "--key", "hn", "--name", "HN", "--kind", "api",
        "--schedule", '{"kind":"interval","minutes":60}',
        "--quota-limit", "500", "--quota-window-sec", "3600",
        "--terms-url", "https://example.test/terms", "--verified-at", "2026-12-17",
        "--allows-automation", "--allows-llm",
    ]) == 0
    assert main([
        "source", "add", "--key", "jd_csv", "--name", "JD", "--kind", "csv",
        "--schedule", '{"kind":"daily","at":"02:20","tz":"Asia/Shanghai"}',
        "--terms-url", "https://example.test/terms", "--verified-at", "2026-12-17",
    ]) == 0
    assert main(["source", "list"]) == 0
    assert "hn" in capsys.readouterr().out
    assert main(["source", "disable", "hn", "--dry-run"]) == 0
    assert main(["source", "enable", "--key", "hn", "--dry-run"]) == 0
    assert main(["source", "test", "hn", "--dry-run"]) == 0

    csv_path = tmp_path / "jd.csv"
    csv_path.write_text(
        "external_id,title,body,author_name,source_url\n"
        "jd1,Analyst,We need an analyst to build a reporting dashboard for our team with a $5000 budget.,Acme,https://jobs/1\n",
        encoding="utf-8",
    )
    assert main(["import", "csv", str(csv_path), "--source", "jd_csv"]) == 0
    assert main(["process", "--limit", "10", "--dry-run"]) == 0
    assert main(["process", "--limit", "10"]) == 0
    conn = sqlite3.connect(str(tmp_path / "sie.db"))
    conn.row_factory = sqlite3.Row
    assert conn.execute("SELECT COUNT(*) FROM raw_signals").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM processing_results").fetchone()[0] == 1
    assert main(["build", "--window", "14d"]) == 0
    bundle = conn.execute("SELECT id FROM signal_bundles LIMIT 1").fetchone()
    assert bundle is not None
    assert main(["bundle", "feedback", "--bundle-id", str(bundle["id"]), "--label", "good", "--note", "fine"]) == 0
    assert main(["bundle", "merge", "--into", str(bundle["id"]), "--from", str(bundle["id"]), "--dry-run"]) == 0
    assert main(["bundle", "split", "--bundle-id", str(bundle["id"]), "--signal-id", "1", "--dry-run"]) == 0
    assert main(["report", "weekly"]) == 0
    assert "SIE 周报" in capsys.readouterr().out
    assert main(["report", "source-quality"]) == 0
    assert main(["backup", "--retain", "14"]) == 0
    assert list(backup.glob("sie-*.db"))
    assert main(["health", "--no-alert"]) in {0, 1}
    conn.close()


def test_cli_rejects_invalid_params(tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    assert main(["db", "migrate"]) == 0
    assert main(["source", "add", "--key", "bad", "--kind", "api", "--schedule", '{"kind":"interval","minutes":-1}', "--terms-url", "x", "--verified-at", "y"]) == 2
    assert main(["import", "csv", str(tmp_path / "missing.csv")]) == 1
    assert main(["report", "weekly", "--week", "bad"]) == 2
