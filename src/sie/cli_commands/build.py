"""build subcommand."""

from __future__ import annotations

import json

from ..bundling import build_bundles
from ..clock import Clock
from ..db import connect_for_command


def handle_build(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        stats = build_bundles(
            conn,
            clock=clock,
            settings=settings,
            window=args.window,
            min_members=args.min_members,
            dry_run=args.dry_run,
        )
        print(json.dumps(stats.__dict__, ensure_ascii=False))
        return 0
    finally:
        conn.close()
