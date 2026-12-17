"""analyze subcommand."""

from __future__ import annotations

import json

from ..analysis.runner import run_analysis_queue
from ..clock import Clock
from ..db import connect_for_command


def handle_analyze(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        stats = run_analysis_queue(
            conn,
            settings=settings,
            clock=clock,
            limit=args.limit,
            gateway=getattr(args, "gateway", None),
            dry_run=args.dry_run,
        )
        print(json.dumps(stats.__dict__, ensure_ascii=False))
        return 0
    finally:
        conn.close()
