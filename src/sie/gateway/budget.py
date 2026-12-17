"""Hard budget gates for model calls."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..clock import Clock
from ..errors import BudgetGateError
from ..repositories import analyses as analyses_repo
from .usage import budget_window


@dataclass
class BudgetStatus:
    daily_calls: int
    monthly_cost_usd: float
    daily_limit: int
    monthly_limit_usd: float


def budget_status(conn, clock: Clock, settings: Any) -> BudgetStatus:
    window = budget_window(clock.now(), settings.display_tz)
    day_row = conn.execute(
        """
        SELECT COUNT(*) AS calls FROM ai_usage
        WHERE cache_hit = 0 AND create_time >= ?
        """,
        (window.day_start_iso,),
    ).fetchone()
    month_row = conn.execute(
        "SELECT COALESCE(SUM(cost_usd), 0.0) AS cost FROM ai_usage WHERE create_time >= ?",
        (window.month_start_iso,),
    ).fetchone()
    return BudgetStatus(
        daily_calls=int(day_row["calls"] or 0),
        monthly_cost_usd=float(month_row["cost"] or 0.0),
        daily_limit=int(settings.daily_call_limit),
        monthly_limit_usd=float(settings.monthly_usd_limit),
    )


def check_budget(
    conn,
    clock: Clock,
    settings: Any,
    *,
    input_tokens: int,
) -> None:
    if input_tokens > int(settings.max_input_tokens):
        raise BudgetGateError(
            "input_tokens_exceeded",
            f"input token estimate {input_tokens} exceeds limit {settings.max_input_tokens}",
        )
    status = budget_status(conn, clock, settings)
    if status.daily_calls >= status.daily_limit:
        raise BudgetGateError(
            "daily_call_limit",
            f"daily model call limit reached ({status.daily_calls}/{status.daily_limit})",
        )
    if status.monthly_cost_usd >= status.monthly_limit_usd:
        raise BudgetGateError(
            "monthly_cost_limit",
            f"monthly model cost limit reached (${status.monthly_cost_usd:.4f}/${status.monthly_limit_usd:.2f})",
        )


@dataclass
class BudgetGate:
    """Stateful gate that emits a single alert per gateway instance."""

    conn: Any
    clock: Clock
    settings: Any
    alert_fn: Any = None
    alerted_reasons: set[str] = field(default_factory=set)

    def enforce(self, input_tokens: int) -> None:
        try:
            check_budget(self.conn, self.clock, self.settings, input_tokens=input_tokens)
        except BudgetGateError as exc:
            if exc.reason not in self.alerted_reasons:
                self.alerted_reasons.add(exc.reason)
                if self.alert_fn is not None:
                    try:
                        self.alert_fn(f"SIE budget gate triggered: {exc.reason}")
                    except Exception:
                        pass
            raise

    check = enforce
