"""Health criteria and single-message Telegram alerting."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from ..clock import Clock, to_iso
from .alerts import send_telegram_alert


@dataclass
class HealthIssue:
    code: str
    message: str
    count: int = 0


@dataclass
class HealthReport:
    ok: bool
    issues: list[HealthIssue] = field(default_factory=list)
    alert_sent: bool | None = None
    alert_reason: str | None = None

    def message(self) -> str:
        if not self.issues:
            return "SIE health: ok"
        return "SIE health alert: " + "; ".join(issue.message for issue in self.issues)


def check_health(conn, clock: Clock) -> HealthReport:
    now = clock.now()
    since_24h = to_iso(now - timedelta(hours=24))
    six_hours_ago = to_iso(now - timedelta(hours=6))
    two_hours_ago = to_iso(now - timedelta(hours=2))
    issues: list[HealthIssue] = []

    raw_recent = int(
        conn.execute("SELECT COUNT(*) FROM raw_signals WHERE fetched_at >= ?", (since_24h,)).fetchone()[0]
    )
    if raw_recent == 0:
        issues.append(
            HealthIssue("no_recent_raw_signals", "no new raw signals in the last 24h", raw_recent)
        )

    backlog = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM raw_signals r
            WHERE r.fetched_at < ?
              AND NOT EXISTS (
                SELECT 1
                FROM normalized_signals n
                JOIN processing_results p ON p.signal_id = n.id
                WHERE n.raw_id = r.id
              )
            """,
            (two_hours_ago,),
        ).fetchone()[0]
    )
    if backlog > 1000:
        issues.append(
            HealthIssue(
                "unprocessed_backlog",
                f"{backlog} raw signals unprocessed for more than 2h",
                backlog,
            )
        )

    old_pending = int(
        conn.execute(
            "SELECT COUNT(*) FROM analysis_jobs WHERE status = 'pending' AND create_time < ?",
            (six_hours_ago,),
        ).fetchone()[0]
    )
    if old_pending > 0:
        issues.append(
            HealthIssue(
                "old_pending_jobs",
                f"{old_pending} analysis job(s) pending for more than 6h",
                old_pending,
            )
        )

    stale_leases = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM analysis_jobs
            WHERE status = 'processing'
              AND (lease_expires_at IS NULL OR lease_expires_at < ?)
            """,
            (clock.now_iso(),),
        ).fetchone()[0]
    )
    if stale_leases > 0:
        issues.append(
            HealthIssue(
                "stale_leases",
                f"{stale_leases} analysis job lease(s) older than 10m",
                stale_leases,
            )
        )
    return HealthReport(ok=not issues, issues=issues)


def run_health_check(
    conn,
    clock: Clock,
    settings: Any = None,
    *,
    send_alert: bool = True,
    dry_run: bool = False,
    http_client: Any = None,
) -> HealthReport:
    report = check_health(conn, clock)
    if not report.issues:
        return report
    if not send_alert:
        report.alert_sent = False
        report.alert_reason = "disabled"
        return report
    if dry_run:
        report.alert_sent = False
        report.alert_reason = "dry_run"
        return report
    if settings is None:
        report.alert_sent = False
        report.alert_reason = "no_settings"
        return report
    result = send_telegram_alert(report.message(), settings, http_client=http_client)
    report.alert_sent = result.sent
    report.alert_reason = result.reason
    return report
