"""Configuration loading from environment variables and an optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .dataset import DATASET_PRODUCTION, DATASET_TEST, normalize_dataset
from .errors import ConfigError


def _load_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise ConfigError(f"cannot read env file {path}: {exc}") from exc
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            raise ConfigError(f"invalid env line in {path}: missing '='")
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            raise ConfigError(f"invalid env line in {path}: empty key")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[key] = value
    return values


def _env(env: dict[str, str], name: str, default: str | None = None) -> str | None:
    value = env.get(name)
    if value is None or value == "":
        return default
    return value


def _int_env(env: dict[str, str], name: str, default: int, minimum: int | None = None) -> int:
    raw = _env(env, name)
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _float_env(env: dict[str, str], name: str, default: float, minimum: float | None = None) -> float:
    raw = _env(env, name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {value}")
    return value


def _path_env(env: dict[str, str], name: str, default: Path, base: Path) -> Path:
    raw = _env(env, name)
    if raw is None:
        return default
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = base / path
    return path


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.expanduser().resolve(strict=False) == right.expanduser().resolve(strict=False)
    except OSError:
        return left == right


def _tz_env(env: dict[str, str], name: str, default: str) -> str:
    raw = _env(env, name, default)
    assert raw is not None
    try:
        ZoneInfo(raw)
    except ZoneInfoNotFoundError as exc:
        raise ConfigError(f"{name} is not a valid IANA timezone: {raw!r}") from exc
    return raw


@dataclass
class Settings:
    """Central settings object. Secrets are excluded from repr."""

    db_path: Path
    backup_dir: Path
    rules_dir: Path
    config_dir: Path
    prompts_dir: Path
    display_tz: str = "Asia/Shanghai"
    operator: str = "owner"
    dataset: str = DATASET_PRODUCTION

    deepseek_api_key: str | None = field(default=None, repr=False)
    model_name: str = "deepseek-chat"
    model_base_url: str = "https://api.deepseek.com"
    prompt_version: str = "v1"
    schema_version: str = "v1"
    input_price_per_mtok: float = 0.30
    output_price_per_mtok: float = 1.20
    daily_call_limit: int = 45
    monthly_usd_limit: float = 3.0
    max_input_tokens: int = 30000
    max_output_tokens: int = 3000
    http_timeout_sec: float = 20.0
    collect_timeout_sec: float = 900.0
    lease_minutes: int = 10
    heartbeat_seconds: int = 60
    max_attempts: int = 3
    validation_retry_base_seconds: float = 5.0
    validation_retry_max_seconds: float = 300.0
    worker_analysis_batch: int = 5
    max_jobs_per_build: int = 120
    content_daily_job_limit: int = 15

    telegram_bot_token: str | None = field(default=None, repr=False)
    telegram_chat_id: str | None = field(default=None, repr=False)
    github_token: str | None = field(default=None, repr=False)

    project_root: Path = field(default_factory=lambda: Path.cwd())

    @property
    def display_zone(self) -> ZoneInfo:
        return ZoneInfo(self.display_tz)

    @property
    def allow_test_data(self) -> bool:
        return self.dataset == DATASET_TEST

    def require_model_key(self) -> str:
        if not self.deepseek_api_key:
            raise ConfigError("DEEPSEEK_API_KEY is required for model calls")
        return self.deepseek_api_key

    def as_public_dict(self) -> dict[str, object]:
        return {
            "db_path": str(self.db_path),
            "backup_dir": str(self.backup_dir),
            "dataset": self.dataset,
            "allow_test_data": self.allow_test_data,
            "display_tz": self.display_tz,
            "model_name": self.model_name,
            "prompt_version": self.prompt_version,
            "schema_version": self.schema_version,
            "has_model_key": bool(self.deepseek_api_key),
            "has_telegram": bool(self.telegram_bot_token and self.telegram_chat_id),
            "has_github_token": bool(self.github_token),
        }


def _default_root() -> Path:
    # src/sie/config.py -> repository root
    candidate = Path(__file__).resolve().parents[2]
    if (candidate / "migrations").exists() or (candidate / "rules").exists():
        return candidate
    return Path.cwd()


def load_settings(
    env: dict[str, str] | None = None,
    *,
    env_file: Path | str | None = None,
    root: Path | None = None,
) -> Settings:
    """Load settings from a mapping overlaid on the process environment and .env."""
    base_root = Path(root).resolve() if root is not None else _default_root()
    merged: dict[str, str] = {}
    file_path = Path(env_file) if env_file is not None else Path(
        _env(os.environ, "SIE_ENV_FILE", str(base_root / ".env")) or base_root / ".env"
    )
    if env_file is None and not file_path.is_absolute():
        file_path = base_root / file_path
    merged.update(_load_dotenv(file_path))
    merged.update({k: v for k, v in os.environ.items() if v is not None})
    if env is not None:
        merged.update(env)

    cwd = base_root
    dataset = normalize_dataset(_env(merged, "SIE_DATASET", DATASET_PRODUCTION))
    production_db = base_root / "data" / "sie.db"
    production_backup = base_root / "backup"
    if dataset == DATASET_TEST:
        default_db = base_root / "data" / "test" / "sie.db"
        default_backup = base_root / "backup" / "test"
    else:
        default_db = production_db
        default_backup = production_backup
    db_path = _path_env(merged, "SIE_DB_PATH", default_db, cwd)
    backup_dir = _path_env(merged, "SIE_BACKUP_DIR", default_backup, cwd)
    if dataset == DATASET_TEST:
        if _env(merged, "SIE_DB_PATH") and _same_path(db_path, production_db):
            raise ConfigError(
                "SIE_DATASET=test must not use the production database path; "
                "unset SIE_DB_PATH or set a separate test path"
            )
        if _env(merged, "SIE_BACKUP_DIR") and _same_path(backup_dir, production_backup):
            raise ConfigError(
                "SIE_DATASET=test must not use the production backup path; "
                "unset SIE_BACKUP_DIR or set a separate test path"
            )
    rules_dir = _path_env(merged, "SIE_RULES_DIR", base_root / "rules", cwd)
    config_dir = _path_env(merged, "SIE_CONFIG_DIR", base_root / "config", cwd)
    prompts_dir = _path_env(merged, "SIE_PROMPTS_DIR", base_root / "prompts", cwd)

    display_tz = _tz_env(merged, "SIE_DISPLAY_TZ", "Asia/Shanghai")
    model_name = _env(merged, "SIE_MODEL_NAME", "deepseek-chat") or "deepseek-chat"
    model_base_url = _env(merged, "SIE_MODEL_BASE_URL", "https://api.deepseek.com") or "https://api.deepseek.com"
    if not (model_base_url.startswith("http://") or model_base_url.startswith("https://")):
        raise ConfigError("SIE_MODEL_BASE_URL must start with http:// or https://")

    return Settings(
        db_path=db_path,
        backup_dir=backup_dir,
        rules_dir=rules_dir,
        config_dir=config_dir,
        prompts_dir=prompts_dir,
        display_tz=display_tz,
        operator=_env(merged, "SIE_OPERATOR", "owner") or "owner",
        dataset=dataset,
        deepseek_api_key=_env(merged, "DEEPSEEK_API_KEY"),
        model_name=model_name,
        model_base_url=model_base_url,
        prompt_version=_env(merged, "SIE_PROMPT_VERSION", "v1") or "v1",
        schema_version=_env(merged, "SIE_SCHEMA_VERSION", "v1") or "v1",
        input_price_per_mtok=_float_env(merged, "SIE_INPUT_PRICE_PER_MTOK", 0.30, 0.0),
        output_price_per_mtok=_float_env(merged, "SIE_OUTPUT_PRICE_PER_MTOK", 1.20, 0.0),
        daily_call_limit=_int_env(merged, "SIE_DAILY_CALL_LIMIT", 45, 0),
        monthly_usd_limit=_float_env(merged, "SIE_MONTHLY_USD_LIMIT", 3.0, 0.0),
        max_input_tokens=_int_env(merged, "SIE_MAX_INPUT_TOKENS", 30000, 1),
        max_output_tokens=_int_env(merged, "SIE_MAX_OUTPUT_TOKENS", 3000, 256),
        http_timeout_sec=_float_env(merged, "SIE_HTTP_TIMEOUT_SEC", 20.0, 0.1),
        collect_timeout_sec=_float_env(merged, "SIE_COLLECT_TIMEOUT_SEC", 900.0, 0.1),
        lease_minutes=_int_env(merged, "SIE_LEASE_MINUTES", 10, 1),
        heartbeat_seconds=_int_env(merged, "SIE_HEARTBEAT_SECONDS", 60, 1),
        max_attempts=_int_env(merged, "SIE_MAX_ATTEMPTS", 3, 1),
        validation_retry_base_seconds=_float_env(
            merged, "SIE_VALIDATION_RETRY_BASE_SECONDS", 5.0, 0.0
        ),
        validation_retry_max_seconds=_float_env(
            merged, "SIE_VALIDATION_RETRY_MAX_SECONDS", 300.0, 0.0
        ),
        worker_analysis_batch=_int_env(merged, "SIE_WORKER_ANALYSIS_BATCH", 5, 1),
        max_jobs_per_build=_int_env(merged, "SIE_MAX_JOBS_PER_BUILD", 120, 0),
        content_daily_job_limit=_int_env(merged, "SIE_CONTENT_DAILY_JOB_LIMIT", 15, 0),
        telegram_bot_token=_env(merged, "TELEGRAM_BOT_TOKEN"),
        telegram_chat_id=_env(merged, "TELEGRAM_CHAT_ID"),
        github_token=_env(merged, "GITHUB_TOKEN"),
        project_root=base_root,
    )
