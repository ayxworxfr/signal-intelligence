"""report weekly/daily/source-quality subcommands."""

from __future__ import annotations

from pathlib import Path

from ..clock import Clock
from ..db import connect_for_command
from ..errors import ConfigError
from ..reporting.daily import generate_daily_report
from ..reporting.explainer import generate_explainer_report
from ..reporting.source_quality import build_source_quality, render_source_quality_markdown
from ..reporting.weekly import generate_weekly_report


def handle_report(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        kind = args.report_kind
        if kind == "weekly":
            text = generate_weekly_report(
                conn,
                clock=clock,
                settings=settings,
                week=getattr(args, "week", None),
            )
        elif kind == "daily":
            text = generate_daily_report(conn, clock=clock, settings=settings)
        elif kind == "explainer":
            text = generate_explainer_report(
                conn,
                clock=clock,
                settings=settings,
                limit=getattr(args, "limit", 5),
            )
        elif kind == "source-quality":
            rows = build_source_quality(conn)
            text = render_source_quality_markdown(rows) + "\n"
        else:
            raise ConfigError(f"unknown report kind: {kind}")
        output = getattr(args, "output", None)
        if output and not getattr(args, "dry_run", False):
            Path(output).write_text(text, encoding="utf-8")
        else:
            print(text)
        return 0
    finally:
        conn.close()
