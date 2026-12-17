"""Token estimation, cost calculation, and budget window helpers."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from ..clock import Clock, ensure_utc, to_iso
from ..repositories import analyses as analyses_repo


def estimate_tokens(text: str | None) -> int:
    """Conservative estimate: ASCII chars / 4 plus one token per non-ASCII char."""
    if not text:
        return 0
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return int(math.ceil(ascii_chars / 4.0 + non_ascii))


def estimate_messages_tokens(messages: list[dict[str, str]]) -> int:
    total = 0
    for message in messages:
        total += 4  # per-message framing overhead
        total += estimate_tokens(str(message.get("content") or ""))
    return total + 2


def compute_cost_usd(
    prompt_tokens: int,
    completion_tokens: int,
    *,
    input_price_per_mtok: float,
    output_price_per_mtok: float,
) -> float:
    cost = (max(0, int(prompt_tokens)) / 1_000_000.0) * float(input_price_per_mtok)
    cost += (max(0, int(completion_tokens)) / 1_000_000.0) * float(output_price_per_mtok)
    return round(cost, 8)


@dataclass
class BudgetWindow:
    day_start: datetime
    month_start: datetime
    day_start_iso: str
    month_start_iso: str


def budget_window(now: datetime, tz_name: str = "Asia/Shanghai") -> BudgetWindow:
    tz = ZoneInfo(tz_name)
    local_now = ensure_utc(now).astimezone(tz)
    local_day = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    local_month = local_day.replace(day=1)
    day_utc = local_day.astimezone(timezone.utc)
    month_utc = local_month.astimezone(timezone.utc)
    return BudgetWindow(
        day_start=day_utc,
        month_start=month_utc,
        day_start_iso=to_iso(day_utc),
        month_start_iso=to_iso(month_utc),
    )


def summarize_usage(conn, since_iso: str | None = None) -> dict[str, Any]:
    return analyses_repo.usage_summary(conn, since_iso)
