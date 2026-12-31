from __future__ import annotations

from pathlib import Path

import pytest

from sie.config import load_settings
from sie.clock import FixedClock, parse_iso, to_iso
from sie.errors import ConfigError
from datetime import datetime, timezone


def test_load_settings_defaults(tmp_path, monkeypatch):
    for key in (
        "SIE_DATASET",
        "SIE_DB_PATH",
        "SIE_BACKUP_DIR",
        "DEEPSEEK_API_KEY",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_CHAT_ID",
        "GITHUB_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)
    settings = load_settings(env={}, env_file=tmp_path / "missing.env", root=tmp_path)
    assert settings.dataset == "production"
    assert settings.allow_test_data is False
    assert settings.display_tz == "Asia/Shanghai"
    assert settings.model_name == "deepseek-chat"
    assert settings.prompt_version == "v2"
    assert settings.max_output_tokens == 3000
    assert settings.max_jobs_per_build == 120
    assert settings.daily_call_limit == 45
    assert settings.monthly_usd_limit == 3.0
    assert settings.content_daily_job_limit == 15
    assert settings.db_path == tmp_path / "data" / "sie.db"
    assert settings.backup_dir == tmp_path / "backup"
    assert settings.deepseek_api_key is None
    assert "sk-" not in repr(settings).lower()


def test_secret_not_in_public_dict(tmp_path):
    settings = load_settings(
        env={"DEEPSEEK_API_KEY": "sk-secret", "TELEGRAM_BOT_TOKEN": "bot:token"},
        env_file=tmp_path / "missing.env",
        root=tmp_path,
    )
    assert "sk-secret" not in repr(settings)
    public = settings.as_public_dict()
    assert "deepseek_api_key" not in public
    assert "TELEGRAM_BOT_TOKEN" not in repr(public)


def test_invalid_config_values(tmp_path):
    with pytest.raises(ConfigError) as exc:
        load_settings(env={"SIE_DAILY_CALL_LIMIT": "abc"}, env_file=tmp_path / "x", root=tmp_path)
    assert "SIE_DAILY_CALL_LIMIT" in str(exc.value)
    with pytest.raises(ConfigError):
        load_settings(env={"SIE_DISPLAY_TZ": "Not/AZone"}, env_file=tmp_path / "x", root=tmp_path)
    with pytest.raises(ConfigError):
        load_settings(env={"SIE_MODEL_BASE_URL": "ftp://bad"}, env_file=tmp_path / "x", root=tmp_path)
    with pytest.raises(ConfigError):
        load_settings(env={"SIE_MAX_OUTPUT_TOKENS": "255"}, env_file=tmp_path / "x", root=tmp_path)
    configured = load_settings(
        env={"SIE_MAX_OUTPUT_TOKENS": "4096", "SIE_MAX_JOBS_PER_BUILD": "30"},
        env_file=tmp_path / "x",
        root=tmp_path,
    )
    assert configured.max_output_tokens == 4096
    assert configured.max_jobs_per_build == 30


def test_dotenv_does_not_override_explicit_env(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("SIE_MODEL_NAME=from-file\nSIE_DB_PATH=file.db\n", encoding="utf-8")
    settings = load_settings(env={"SIE_MODEL_NAME": "explicit"}, env_file=env_file, root=tmp_path)
    assert settings.model_name == "explicit"
    assert settings.db_path == tmp_path / "file.db"


def test_clock_utc_cst_conversion():
    clock = FixedClock(datetime(2026, 12, 16, 18, 20, tzinfo=timezone.utc))
    assert clock.now_iso() == "2026-12-16T18:20:00Z"
    assert clock.today_cst() == "2026-12-17"
    assert clock.now_cst().hour == 2
    assert to_iso(parse_iso("2026-12-16T18:20:00Z")) == "2026-12-16T18:20:00Z"


def test_test_dataset_uses_isolated_defaults(tmp_path, monkeypatch):
    for key in ("SIE_DB_PATH", "SIE_BACKUP_DIR"):
        monkeypatch.delenv(key, raising=False)
    settings = load_settings(
        env={"SIE_DATASET": "test"},
        env_file=tmp_path / "missing.env",
        root=tmp_path,
    )
    assert settings.dataset == "test"
    assert settings.allow_test_data is True
    assert settings.db_path == tmp_path / "data" / "test" / "sie.db"
    assert settings.backup_dir == tmp_path / "backup" / "test"
    public = settings.as_public_dict()
    assert public["dataset"] == "test"
    assert public["allow_test_data"] is True


def test_test_dataset_rejects_production_paths(tmp_path):
    with pytest.raises(ConfigError, match="production database path"):
        load_settings(
            env={"SIE_DATASET": "test", "SIE_DB_PATH": str(tmp_path / "data" / "sie.db")},
            env_file=tmp_path / "missing.env",
            root=tmp_path,
        )
    with pytest.raises(ConfigError, match="production backup path"):
        load_settings(
            env={"SIE_DATASET": "test", "SIE_BACKUP_DIR": str(tmp_path / "backup")},
            env_file=tmp_path / "missing.env",
            root=tmp_path,
        )


def test_invalid_dataset_rejected(tmp_path):
    with pytest.raises(ConfigError, match="SIE_DATASET"):
        load_settings(
            env={"SIE_DATASET": "demo"},
            env_file=tmp_path / "missing.env",
            root=tmp_path,
        )


def test_reserved_test_urls():
    from sie.dataset import is_reserved_test_url

    assert is_reserved_test_url("https://jobs.example/jd/255")
    assert is_reserved_test_url("https://spam.example.com/offer/1")
    assert is_reserved_test_url("http://example.com/x")
    assert is_reserved_test_url("https://foo.test/x")
    assert is_reserved_test_url("https://example.test/terms")
    assert is_reserved_test_url("http://localhost:8000/x")
    assert is_reserved_test_url("http://127.0.0.1/x")
    assert is_reserved_test_url("jobs.example/jd/1")
    assert not is_reserved_test_url("https://news.ycombinator.com/item?id=1")
    assert not is_reserved_test_url("https://myexample.com/x")
    assert not is_reserved_test_url("https://jobs/1")
    assert not is_reserved_test_url(None)
    assert not is_reserved_test_url("")
