"""Injectable UTC clock helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
DISPLAY_TZ = ZoneInfo("Asia/Shanghai")


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def to_iso(dt: datetime) -> str:
    """Serialize an aware datetime as UTC ISO8601 with a trailing Z."""
    dt = ensure_utc(dt).replace(microsecond=0)
    return dt.isoformat().replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    if value is None:
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    return ensure_utc(datetime.fromisoformat(text))


def now_iso() -> str:
    return to_iso(datetime.now(UTC))


class Clock:
    """A clock interface with deterministic implementations for tests."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def now_iso(self) -> str:
        return to_iso(self.now())

    def now_cst(self) -> datetime:
        return self.now().astimezone(DISPLAY_TZ)

    def today_cst(self) -> str:
        return self.now_cst().date().isoformat()


@dataclass
class FixedClock(Clock):
    """A clock frozen at a fixed aware datetime."""

    current: datetime

    def __post_init__(self) -> None:
        self.current = ensure_utc(self.current)

    def now(self) -> datetime:
        return self.current

    def set(self, value: datetime) -> None:
        self.current = ensure_utc(value)

    def advance(self, **kwargs: float) -> None:
        from datetime import timedelta

        self.current = self.current + timedelta(**kwargs)
