from __future__ import annotations

from pathlib import Path

import pytest

from sie.config import load_settings
from sie.clock import FixedClock, parse_iso, to_iso
from sie.errors import ConfigError
from datetime import datetime, timezone


def test_load_settings_defaults(tmp_path, monkeypatch):
    for key in ("SIE_DB_PATH", "DEEPSEEK_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "GITHUB_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    settings = load_settings(env={}, env_file=tmp_path / "missing.env", root=tmp_path)
    assert settings.display_tz == "Asia/Shanghai"
    assert settings.model_name == "deepseek-chat"
    assert settings.max_output_tokens == 3000
    assert settings.max_jobs_per_build == 120
    assert settings.db_path == tmp_path / "data" / "sie.db"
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
