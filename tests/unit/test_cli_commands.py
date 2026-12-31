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


def test_cli_source_list_shows_route_and_content_limit(tmp_path, monkeypatch, capsys):
    _env(monkeypatch, tmp_path)
    assert main(["db", "migrate"]) == 0
    assert main([
        "source", "add", "--key", "content_src", "--name", "Content", "--kind", "feed",
        "--route", "content", "--content-daily-job-limit", "3",
        "--schedule", '{"kind":"interval","minutes":60}',
        "--terms-url", "https://example.test/terms", "--verified-at", "2026-12-17",
    ]) == 0
    assert main(["source", "list"]) == 0
    out = capsys.readouterr().out
    fields = next(line for line in out.splitlines() if line.startswith("content_src")).split("\t")
    assert fields[2] == "content"
    assert fields[4] == "3"


def test_cli_rejects_invalid_params(tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    assert main(["db", "migrate"]) == 0
    assert main(["source", "add", "--key", "bad", "--kind", "api", "--schedule", '{"kind":"interval","minutes":-1}', "--terms-url", "x", "--verified-at", "y"]) == 2
    assert main(["import", "csv", str(tmp_path / "missing.csv")]) == 1
    assert main(["report", "weekly", "--week", "bad"]) == 2


def test_cli_source_update_dry_run_and_preserves_enabled(tmp_path, monkeypatch):
    _env(monkeypatch, tmp_path)
    assert main(["db", "migrate"]) == 0
    assert main([
        "source", "add", "--key", "hn", "--name", "HN", "--kind", "api",
        "--schedule", '{"kind":"interval","minutes":60}',
        "--quota-limit", "500", "--quota-window-sec", "3600",
        "--terms-url", "https://example.test/terms", "--verified-at", "2026-12-17",
        "--config", '{"queries":["old"]}', "--disabled",
    ]) == 0
    conn = sqlite3.connect(str(tmp_path / "sie.db"))
    conn.row_factory = sqlite3.Row
    conn.execute(
        "UPDATE sources SET last_run_at = ?, next_run_at = ? WHERE source_key = 'hn'",
        ("2026-12-17T10:00:00Z", "2026-12-17T13:00:00Z"),
    )
    conn.commit()
    before = dict(conn.execute("SELECT * FROM sources WHERE source_key = 'hn'").fetchone())

    update_args = [
        "source", "update", "hn",
        "--schedule", '{"kind":"interval","minutes":120}',
        "--quota-limit", "200", "--quota-window-sec", "1200",
        "--terms-url", "https://example.test/new-terms", "--verified-at", "2026-12-18",
        "--config", '{"queries":["new-a","new-b"]}',
        "--allows-llm",
    ]
    assert main(update_args + ["--dry-run"]) == 0
    unchanged = dict(conn.execute("SELECT * FROM sources WHERE source_key = 'hn'").fetchone())
    assert unchanged == before

    assert main(update_args) == 0
    after = dict(conn.execute("SELECT * FROM sources WHERE source_key = 'hn'").fetchone())
    assert json.loads(after["config_json"]) == {"queries": ["new-a", "new-b"]}
    assert json.loads(after["schedule_json"]) == {"kind": "interval", "minutes": 120}
    assert after["quota_limit"] == 200
    assert after["quota_window_sec"] == 1200
    assert after["terms_url"] == "https://example.test/new-terms"
    assert after["verified_at"] == "2026-12-18"
    assert after["allows_llm"] == 1
    assert after["enabled"] == before["enabled"] == 0
    assert after["last_run_at"] == before["last_run_at"]
    assert after["next_run_at"] == before["next_run_at"]
    assert after["create_time"] == before["create_time"]
    conn.close()
