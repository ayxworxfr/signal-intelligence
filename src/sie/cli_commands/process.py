"""process subcommand."""

from __future__ import annotations

import json

from ..clock import Clock
from ..db import connect_for_command
from ..process import run_process


def handle_process(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        stats = run_process(
            conn,
            clock=clock,
            settings=settings,
            limit=args.limit,
            dry_run=args.dry_run,
        )
        print(json.dumps(stats.__dict__, ensure_ascii=False))
        return 0
    finally:
        conn.close()
