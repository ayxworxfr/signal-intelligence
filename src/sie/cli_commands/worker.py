"""worker and health subcommands."""

from __future__ import annotations

import json

from ..clock import Clock
from ..db import connect_for_command
from ..reporting.health import run_health_check
from ..worker import run_worker


def handle_worker(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        stats = run_worker(
            conn,
            clock=clock,
            settings=settings,
            poll_seconds=args.poll,
            max_cycles=getattr(args, "max_cycles", None),
            dry_run=getattr(args, "dry_run", False),
            check_health=not getattr(args, "no_health", False),
        )
        print(
            json.dumps(
                {"cycles": stats.cycles, "stopped": stats.stopped},
                ensure_ascii=False,
            )
        )
        return 0
    finally:
        conn.close()


def handle_health(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        report = run_health_check(
            conn,
            clock,
            settings,
            send_alert=not getattr(args, "no_alert", False),
            dry_run=getattr(args, "dry_run", False),
        )
        print(
            json.dumps(
                {
                    "ok": report.ok,
                    "issues": [
                        {"code": issue.code, "message": issue.message, "count": issue.count}
                        for issue in report.issues
                    ],
                    "alert_sent": report.alert_sent,
                    "alert_reason": report.alert_reason,
                },
                ensure_ascii=False,
            )
        )
        return 0 if report.ok else 1
    finally:
        conn.close()
