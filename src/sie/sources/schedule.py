"""Source schedule validation and next-run computation."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..clock import ensure_utc, parse_iso, to_iso
from ..errors import ConfigError

_AT_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def validate_schedule(schedule: Any) -> dict[str, Any]:
    if isinstance(schedule, str):
        try:
            schedule = json.loads(schedule)
        except json.JSONDecodeError as exc:
            raise ConfigError("schedule_json is not valid JSON") from exc
    if not isinstance(schedule, dict):
        raise ConfigError("schedule must be a JSON object")
    kind = schedule.get("kind")
    if kind == "interval":
        if set(schedule.keys()) != {"kind", "minutes"}:
            raise ConfigError("interval schedule only allows kind and minutes")
        minutes = schedule.get("minutes")
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes <= 0:
            raise ConfigError("interval schedule minutes must be a positive integer")
        return {"kind": "interval", "minutes": minutes}
    if kind == "daily":
        if set(schedule.keys()) != {"kind", "at", "tz"}:
            raise ConfigError("daily schedule requires exactly kind, at and tz")
        at = schedule.get("at")
        if not isinstance(at, str) or not _AT_RE.match(at):
            raise ConfigError("daily schedule at must be HH:MM")
        tz = schedule.get("tz")
        if not isinstance(tz, str) or not tz:
            raise ConfigError("daily schedule requires an IANA tz")
        try:
            ZoneInfo(tz)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(f"unknown timezone: {tz}") from exc
        return {"kind": "daily", "at": at, "tz": tz}
    if kind == "weekly":
        if set(schedule.keys()) != {"kind", "weekday", "at", "tz"}:
            raise ConfigError("weekly schedule requires exactly kind, weekday, at and tz")
        weekday = schedule.get("weekday")
        if isinstance(weekday, bool) or not isinstance(weekday, int) or not 1 <= weekday <= 7:
            raise ConfigError("weekly schedule weekday must be an integer 1-7 (Monday=1)")
        at = schedule.get("at")
        if not isinstance(at, str) or not _AT_RE.match(at):
            raise ConfigError("weekly schedule at must be HH:MM")
        tz = schedule.get("tz")
        if not isinstance(tz, str) or not tz:
            raise ConfigError("weekly schedule requires an IANA tz")
        try:
            ZoneInfo(tz)
        except ZoneInfoNotFoundError as exc:
            raise ConfigError(f"unknown timezone: {tz}") from exc
        return {"kind": "weekly", "weekday": weekday, "at": at, "tz": tz}
    raise ConfigError("schedule kind must be interval, daily or weekly")


def parse_schedule_json(value: str | dict[str, Any]) -> dict[str, Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ConfigError("schedule_json is not valid JSON") from exc
    return validate_schedule(value)


def next_run_at(schedule: str | dict[str, Any], now: datetime | str) -> str:
    """Compute the next UTC run timestamp in ISO8601 Z form."""
    spec = parse_schedule_json(schedule)
    now_dt = parse_iso(now) if isinstance(now, str) else ensure_utc(now)
    assert now_dt is not None
    if spec["kind"] == "interval":
        return to_iso(now_dt + timedelta(minutes=spec["minutes"]))
    tz = ZoneInfo(spec["tz"])
    hour, minute = (int(part) for part in spec["at"].split(":"))
    local_now = now_dt.astimezone(tz)
    if spec["kind"] == "daily":
        candidate = local_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= local_now:
            candidate = candidate + timedelta(days=1)
    else:
        days_ahead = (spec["weekday"] - 1 - local_now.weekday()) % 7
        candidate = (local_now + timedelta(days=days_ahead)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )
        if candidate <= local_now:
            candidate = candidate + timedelta(days=7)
    # Re-anchor through the timezone to handle DST transitions safely.
    candidate = candidate.astimezone(timezone.utc).astimezone(tz)
    return to_iso(candidate)


compute_next_run = next_run_at
parse_schedule = parse_schedule_json
