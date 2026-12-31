"""source subcommands."""

from __future__ import annotations

import json

from ..clock import Clock
from ..db import connect_for_command
from ..errors import ConfigError
from ..sources import service as source_service


def _load_config(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigError("--config must be valid JSON") from exc
    if not isinstance(value, dict):
        raise ConfigError("--config must be a JSON object")
    return value


def handle_source(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        action = args.source_action
        if action == "list":
            for row in source_service.list_sources(conn):
                print(
                    "\t".join(
                        [
                            row["source_key"],
                            row["kind"],
                            row.get("route") or "demand",
                            "enabled" if row["enabled"] else "disabled",
                            "" if row.get("content_daily_job_limit") is None else str(row["content_daily_job_limit"]),
                            row["schedule_json"],
                            str(row.get("next_run_at") or ""),
                            str(row.get("terms_url") or ""),
                        ]
                    )
                )
            return 0
        if action == "add":
            if getattr(args, "file", None):
                results = source_service.add_sources_from_file(
                    conn,
                    clock,
                    path=args.file,
                    source_key=getattr(args, "key", None),
                    dry_run=args.dry_run,
                )
                for item in results:
                    print(
                        json.dumps(
                            {
                                "source_key": item["source_key"],
                                "kind": item["kind"],
                                "schedule": item["schedule"],
                                "next_run_at": item["next_run_at"],
                                "dry_run": args.dry_run,
                            },
                            ensure_ascii=False,
                        )
                    )
                return 0
            key = getattr(args, "key", None)
            if not key:
                raise ConfigError("source add requires --key or --file")
            schedule_raw = getattr(args, "schedule", None)
            if not schedule_raw:
                raise ConfigError("source add requires --schedule")
            try:
                schedule = json.loads(schedule_raw)
            except json.JSONDecodeError as exc:
                raise ConfigError("--schedule must be valid JSON") from exc
            data = {
                "source_key": key,
                "display_name": getattr(args, "name", None) or key,
                "kind": getattr(args, "kind", None),
                "route": getattr(args, "route", None),
                "schedule": schedule,
                "enabled": not getattr(args, "disabled", False),
                "quota_limit": getattr(args, "quota_limit", None),
                "quota_window_sec": getattr(args, "quota_window_sec", None),
                "content_daily_job_limit": getattr(args, "content_daily_job_limit", None),
                "terms_url": getattr(args, "terms_url", None),
                "verified_at": getattr(args, "verified_at", None),
                "allows_automation": getattr(args, "allows_automation", False),
                "allows_llm": getattr(args, "allows_llm", False),
                "config": _load_config(getattr(args, "config", None)),
            }
            result = source_service.add_source(conn, clock, data=data, dry_run=args.dry_run)
            print(
                json.dumps(
                    {
                        "source_key": result["source_key"],
                        "kind": result["kind"],
                        "schedule": result["schedule"],
                        "next_run_at": result["next_run_at"],
                        "dry_run": args.dry_run,
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        if action == "update":
            key = getattr(args, "key_option", None) or getattr(args, "key", None)
            if getattr(args, "file", None):
                results = source_service.update_sources_from_file(
                    conn,
                    clock,
                    path=args.file,
                    source_key=key,
                    dry_run=args.dry_run,
                )
                for item in results:
                    print(
                        json.dumps(
                            {
                                "source_key": item["source_key"],
                                "kind": item["kind"],
                                "schedule": item["schedule"],
                                "next_run_at": item["next_run_at"],
                                "enabled": bool(item["enabled"]),
                                "dry_run": args.dry_run,
                            },
                            ensure_ascii=False,
                        )
                    )
                return 0
            if not key:
                raise ConfigError("source update requires --key or a source key")
            changes: dict = {}
            schedule_raw = getattr(args, "schedule", None)
            if schedule_raw is not None:
                try:
                    changes["schedule"] = json.loads(schedule_raw)
                except json.JSONDecodeError as exc:
                    raise ConfigError("--schedule must be valid JSON") from exc
            for attr, field in (
                ("name", "display_name"),
                ("kind", "kind"),
                ("route", "route"),
                ("quota_limit", "quota_limit"),
                ("quota_window_sec", "quota_window_sec"),
                ("content_daily_job_limit", "content_daily_job_limit"),
                ("terms_url", "terms_url"),
                ("verified_at", "verified_at"),
            ):
                value = getattr(args, attr, None)
                if value is not None:
                    changes[field] = value
            for attr, field in (
                ("allows_automation", "allows_automation"),
                ("allows_llm", "allows_llm"),
            ):
                value = getattr(args, attr, None)
                if value is not None:
                    changes[field] = bool(value)
            config_raw = getattr(args, "config", None)
            if config_raw is not None:
                changes["config"] = _load_config(config_raw)
            result = source_service.update_source(
                conn,
                clock,
                source_key=key,
                data=changes,
                dry_run=args.dry_run,
            )
            print(
                json.dumps(
                    {
                        "source_key": result["source_key"],
                        "kind": result["kind"],
                        "schedule": result["schedule"],
                        "next_run_at": result["next_run_at"],
                        "enabled": bool(result["enabled"]),
                        "dry_run": args.dry_run,
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        if action in {"enable", "disable"}:
            key = getattr(args, "key", None) or getattr(args, "key_option", None)
            if not key:
                raise ConfigError(f"source {action} requires a source key")
            result = source_service.set_enabled(
                conn,
                clock,
                source_key=key,
                enabled=action == "enable",
                dry_run=args.dry_run,
            )
            print(json.dumps(result, ensure_ascii=False))
            return 0
        if action == "test":
            key = getattr(args, "key", None) or getattr(args, "key_option", None)
            if not key:
                raise ConfigError("source test requires a source key")
            result = source_service.test_source(
                conn,
                clock,
                source_key=key,
                settings=settings,
                http_client=getattr(args, "http_client", None),
                dry_run=args.dry_run,
            )
            print(
                json.dumps(
                    {
                        "source_key": result.source_key,
                        "ok": result.ok,
                        "message": result.message,
                        "request_count": result.request_count,
                    },
                    ensure_ascii=False,
                )
            )
            return 0 if result.ok else 1
        raise ConfigError(f"unknown source action: {action}")
    finally:
        conn.close()
