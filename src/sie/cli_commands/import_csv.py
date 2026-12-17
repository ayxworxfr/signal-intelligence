"""import csv subcommand."""

from __future__ import annotations

import json

from ..clock import Clock
from ..db import connect_for_command
from ..sources.csv_import import import_csv


def handle_import(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        stats = import_csv(
            conn,
            clock=clock,
            source_key=args.source,
            path=args.path,
            settings=settings,
            limit=getattr(args, "limit", None),
            dry_run=args.dry_run,
        )
        print(json.dumps(stats.__dict__, ensure_ascii=False))
        if stats.status == "failed":
            return 1
        return 0
    finally:
        conn.close()
