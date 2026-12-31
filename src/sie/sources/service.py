"""Source registry, validation, and management operations."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from ..clock import Clock
from ..db import transaction
from ..errors import AdapterError, AdapterUnavailable, BusinessError, ConfigError
from ..logging import get_logger, sanitize_error
from ..repositories import sources as sources_repo
from .appstore import AppStoreAdapter
from .base import FetchContext, RequestLimitError
from .github import GitHubAdapter
from .hn import HNAdapter
from .http import HttpClient, RequestBudget
from .rss import RssAdapter
from .schedule import next_run_at, validate_schedule
from .stackexchange import StackExchangeAdapter


@dataclass
class TestResult:
    source_key: str
    ok: bool
    message: str
    request_count: int = 0


def resolve_adapter(source: dict[str, Any]) -> Any:
    source_key = str(source.get("source_key") or "").lower()
    kind = source.get("kind")
    if source_key in {"hn", "hackernews", "hacker_news"}:
        return HNAdapter()
    if source_key in {"se", "stackexchange", "stack_overflow", "stackoverflow"} or source_key.startswith("se_"):
        return StackExchangeAdapter()
    if source_key.startswith("appstore"):
        return AppStoreAdapter()
    if source_key == "github" or source_key.startswith("github_"):
        return GitHubAdapter()
    if kind == "rss" or source_key.endswith("_rss"):
        return RssAdapter()
    if kind == "csv" or source_key == "jd_csv":
        raise AdapterUnavailable(
            f"source {source_key!r} is CSV-based; use 'sie import csv <path> --source {source_key}'",
            code="csv_source",
        )
    raise AdapterUnavailable(f"no adapter for source key {source_key!r}", code="adapter_unknown")


def _load_source_entries(file_path: Path, source_key: str | None = None) -> list[dict[str, Any]]:
    if not file_path.exists():
        raise ConfigError(f"source file not found: {file_path}")
    try:
        raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"invalid YAML in {file_path}: {exc}") from exc
    entries = raw if isinstance(raw, list) else (raw or {}).get("sources", [])
    if not isinstance(entries, list) or not entries:
        raise ConfigError(f"no sources found in {file_path}")
    if source_key:
        entries = [entry for entry in entries if isinstance(entry, dict) and entry.get("source_key") == source_key]
        if not entries:
            raise BusinessError(f"source {source_key!r} not found in {file_path}")
    return entries


def _validate_source_input(data: dict[str, Any], *, existing_keys: set[str] | None = None) -> dict[str, Any]:
    key = str(data.get("source_key") or "").strip()
    if not key:
        raise ConfigError("source_key is required")
    if key in (existing_keys or set()):
        raise BusinessError(f"source_key already exists: {key}")
    display_name = str(data.get("display_name") or data.get("name") or key).strip()
    kind = str(data.get("kind") or "").strip()
    if kind not in {"api", "feed", "csv"}:
        raise ConfigError("source kind must be api, feed or csv")
    schedule = validate_schedule(data.get("schedule", data.get("schedule_json")))
    enabled = bool(data.get("enabled", True))
    terms_url = data.get("terms_url")
    verified_at = data.get("verified_at")
    if enabled and not terms_url:
        raise ConfigError("terms_url is required before a source can be enabled")
    if enabled and not verified_at:
        raise ConfigError("verified_at is required before a source can be enabled")
    quota_limit = data.get("quota_limit")
    quota_window_sec = data.get("quota_window_sec")
    if quota_limit is not None:
        try:
            quota_limit = int(quota_limit)
        except (TypeError, ValueError) as exc:
            raise ConfigError("quota_limit must be an integer") from exc
        if quota_limit <= 0:
            raise ConfigError("quota_limit must be positive")
    if quota_window_sec is not None:
        try:
            quota_window_sec = int(quota_window_sec)
        except (TypeError, ValueError) as exc:
            raise ConfigError("quota_window_sec must be an integer") from exc
        if quota_window_sec <= 0:
            raise ConfigError("quota_window_sec must be positive")
    config = data.get("config") or {}
    if not isinstance(config, dict):
        raise ConfigError("source config must be a mapping")
    config = dict(config)
    route_raw = data.get("route") if data.get("route") is not None else config.get("route")
    route: str | None = None
    if route_raw is not None:
        route = str(route_raw).strip().lower()
        if route not in {"demand", "content"}:
            raise ConfigError("source route must be demand or content")
        # Persisted inside config_json: no schema migration / new column required.
        config["route"] = route
    if config.get("content_daily_job_limit") is not None:
        try:
            content_limit = int(config["content_daily_job_limit"])
        except (TypeError, ValueError) as exc:
            raise ConfigError("content_daily_job_limit must be an integer") from exc
        if content_limit < 0:
            raise ConfigError("content_daily_job_limit must be >= 0")
        config["content_daily_job_limit"] = content_limit
    return {
        "source_key": key,
        "display_name": display_name,
        "kind": kind,
        "route": route,
        "enabled": enabled,
        "schedule": schedule,
        "schedule_json": json.dumps(schedule, ensure_ascii=False, sort_keys=True),
        "quota_limit": quota_limit,
        "quota_window_sec": quota_window_sec,
        "terms_url": terms_url,
        "allows_automation": bool(data.get("allows_automation", False)),
        "allows_llm": bool(data.get("allows_llm", False)),
        "verified_at": verified_at,
        "config": config,
        "config_json": json.dumps(config, ensure_ascii=False, sort_keys=True),
    }


def add_source(
    conn,
    clock: Clock,
    *,
    data: dict[str, Any],
    dry_run: bool = False,
) -> dict[str, Any]:
    existing = sources_repo.get_source(conn, str(data.get("source_key") or ""))
    normalized = _validate_source_input(data, existing_keys={existing["source_key"]} if existing else set())
    now = clock.now_iso()
    next_at = next_run_at(normalized["schedule"], clock.now())
    record = {
        **normalized,
        "id": None,
        "next_run_at": next_at,
        "create_time": now,
        "update_time": now,
    }
    if not dry_run:
        record["id"] = sources_repo.insert_source(conn, record)
    return record


def add_sources_from_file(
    conn,
    clock: Clock,
    *,
    path: Path | str,
    source_key: str | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    file_path = Path(path)
    entries = _load_source_entries(file_path, source_key)
    existing = {row["source_key"] for row in sources_repo.list_sources(conn)}
    validated: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ConfigError("each source entry must be a mapping")
        key = str(entry.get("source_key") or "").strip()
        if key in seen:
            raise BusinessError(f"duplicate source_key in file: {key}")
        seen.add(key)
        validated.append(_validate_source_input(entry, existing_keys=existing))
    now = clock.now_iso()
    results: list[dict[str, Any]] = []
    if dry_run:
        for item in validated:
            results.append(
                {
                    **item,
                    "id": None,
                    "next_run_at": next_run_at(item["schedule"], clock.now()),
                    "create_time": now,
                    "update_time": now,
                }
            )
        return results
    with transaction(conn):
        for item in validated:
            record = {
                **item,
                "next_run_at": next_run_at(item["schedule"], clock.now()),
                "create_time": now,
                "update_time": now,
            }
            record["id"] = sources_repo.insert_source(conn, record)
            results.append(record)
    return results


def _merged_source_data(existing: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    merged = {
        "source_key": existing["source_key"],
        "display_name": existing.get("display_name") or existing["source_key"],
        "kind": existing.get("kind"),
        "enabled": bool(existing.get("enabled")),
        "schedule": existing.get("schedule", existing.get("schedule_json")),
        "quota_limit": existing.get("quota_limit"),
        "quota_window_sec": existing.get("quota_window_sec"),
        "terms_url": existing.get("terms_url"),
        "allows_automation": bool(existing.get("allows_automation")),
        "allows_llm": bool(existing.get("allows_llm")),
        "verified_at": existing.get("verified_at"),
        "config": existing.get("config") or {},
    }
    for field in (
        "display_name",
        "kind",
        "schedule",
        "quota_limit",
        "quota_window_sec",
        "terms_url",
        "verified_at",
        "config",
    ):
        if field in changes and changes[field] is not None:
            merged[field] = changes[field]
    if "route" in changes and changes["route"] is not None:
        merged["route"] = changes["route"]
    existing_config = existing.get("config") if isinstance(existing.get("config"), dict) else {}
    merged_config = merged.get("config") if isinstance(merged.get("config"), dict) else {}
    if "route" not in changes and merged_config.get("route") is None and existing_config.get("route") is not None:
        merged["config"] = {**merged_config, "route": existing_config["route"]}
    for field in ("allows_automation", "allows_llm"):
        if field in changes and changes[field] is not None:
            merged[field] = bool(changes[field])
    # enabled, last_run_at, next_run_at and create_time deliberately stay unchanged.
    return merged


def update_source(
    conn,
    clock: Clock,
    *,
    source_key: str,
    data: dict[str, Any],
    dry_run: bool = False,
) -> dict[str, Any]:
    existing = sources_repo.get_source(conn, source_key)
    if existing is None:
        raise BusinessError(f"source not found: {source_key}")
    normalized = _validate_source_input(_merged_source_data(existing, data))
    now = clock.now_iso()
    record = {**existing, **normalized, "update_time": now}
    if not dry_run:
        sources_repo.update_source(conn, source_key, normalized, now)
        record = sources_repo.get_source(conn, source_key) or record
    return record


def update_sources_from_file(
    conn,
    clock: Clock,
    *,
    path: Path | str,
    source_key: str | None = None,
    dry_run: bool = False,
) -> list[dict[str, Any]]:
    entries = _load_source_entries(Path(path), source_key)
    prepared: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    seen: set[str] = set()
    now = clock.now_iso()
    for entry in entries:
        if not isinstance(entry, dict):
            raise ConfigError("each source entry must be a mapping")
        key = str(entry.get("source_key") or "").strip()
        if not key:
            raise ConfigError("source_key is required")
        if key in seen:
            raise BusinessError(f"duplicate source_key in file: {key}")
        seen.add(key)
        existing = sources_repo.get_source(conn, key)
        if existing is None:
            raise BusinessError(f"source not found: {key}")
        changes = {k: v for k, v in entry.items() if k not in {"source_key", "enabled"}}
        if "name" in changes and "display_name" not in changes:
            changes["display_name"] = changes.pop("name")
        normalized = _validate_source_input(_merged_source_data(existing, changes))
        prepared.append((existing, normalized, key))
    results: list[dict[str, Any]] = []
    for existing, normalized, key in prepared:
        record = {**existing, **normalized, "update_time": now}
        if not dry_run:
            with transaction(conn):
                sources_repo.update_source(conn, key, normalized, now)
            record = sources_repo.get_source(conn, key) or record
        results.append(record)
    return results


def list_sources(conn) -> list[dict[str, Any]]:
    return sources_repo.list_sources(conn)


def set_enabled(conn, clock: Clock, *, source_key: str, enabled: bool, dry_run: bool = False) -> dict[str, Any]:
    source = sources_repo.get_source(conn, source_key)
    if source is None:
        raise BusinessError(f"source not found: {source_key}")
    if enabled:
        if not source.get("terms_url"):
            raise ConfigError("terms_url is required before enabling a source")
        if not source.get("verified_at"):
            raise ConfigError("verified_at is required before enabling a source")
    now = clock.now_iso()
    if not dry_run:
        sources_repo.update_enabled(conn, source_key, enabled, now)
        source = sources_repo.get_source(conn, source_key) or source
    return {
        "source_key": source_key,
        "enabled": enabled,
        "update_time": now,
        "dry_run": dry_run,
    }


def test_source(
    conn,
    clock: Clock,
    *,
    source_key: str,
    settings: Any,
    http_client: HttpClient | None = None,
    dry_run: bool = False,
) -> TestResult:
    source = sources_repo.get_source(conn, source_key)
    if source is None:
        raise BusinessError(f"source not found: {source_key}")
    if dry_run:
        return TestResult(source_key=source_key, ok=True, message="dry-run: no request sent", request_count=0)
    logger = get_logger({"source_key": source_key})
    try:
        adapter = resolve_adapter(source)
    except AdapterUnavailable as exc:
        result = TestResult(source_key=source_key, ok=False, message=str(exc))
        logger.warning("source_test_warning", error=sanitize_error(exc), enabled=bool(source.get("enabled")))
        return result
    timeout = float(getattr(settings, "http_timeout_sec", 20.0))
    budget = RequestBudget(limit=2)
    owns = http_client is None
    client = http_client
    if client is None:
        import httpx

        client = HttpClient(
            client=httpx.Client(timeout=timeout, follow_redirects=True),
            timeout=timeout,
            budget=budget,
            deadline=time.monotonic() + timeout,
        )
    else:
        client.budget = budget
        client.deadline = time.monotonic() + timeout
    ctx = FetchContext(
        source=source,
        cursor={},
        limit=1,
        since=None,
        http=client,
        budget=budget,
        deadline_monotonic=time.monotonic() + timeout,
        monotonic=time.monotonic,
        sleep=time.sleep,
        github_token=getattr(settings, "github_token", None),
    )
    try:
        adapter.probe(ctx)
        result = TestResult(source_key=source_key, ok=True, message="ok", request_count=budget.used)
    except (AdapterError, BusinessError) as exc:
        result = TestResult(
            source_key=source_key,
            ok=False,
            message=sanitize_error(exc),
            request_count=budget.used,
        )
        logger.warning(
            "source_test_warning",
            error=sanitize_error(exc),
            enabled=bool(source.get("enabled")),
            requests=budget.used,
        )
    except Exception as exc:
        result = TestResult(
            source_key=source_key,
            ok=False,
            message=sanitize_error(exc),
            request_count=budget.used,
        )
        logger.warning("source_test_warning", error=sanitize_error(exc), enabled=bool(source.get("enabled")))
    finally:
        if owns and client is not None:
            client.close()
    return result


test_source.__test__ = False
