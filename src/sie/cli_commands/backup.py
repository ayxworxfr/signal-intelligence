"""backup subcommand."""

from __future__ import annotations

import json

from ..clock import Clock
from ..db import connect_for_command
from ..reporting.backup import create_backup, verify_backup


def handle_backup(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        verify_path = getattr(args, "verify", None)
        if verify_path:
            result = verify_backup(conn, verify_path)
            print(
                json.dumps(
                    {
                        "ok": result.ok,
                        "error": result.error,
                        "differences": result.differences,
                    },
                    ensure_ascii=False,
                )
            )
            return 0 if result.ok else 1
        result = create_backup(
            conn,
            clock=clock,
            backup_dir=settings.backup_dir,
            retain=args.retain,
            dry_run=args.dry_run,
        )
        print(
            json.dumps(
                {
                    "path": str(result.path) if result.path else None,
                    "integrity_ok": result.integrity_ok,
                    "removed": result.removed,
                    "dry_run": result.dry_run,
                },
                ensure_ascii=False,
            )
        )
        return 0
    finally:
        conn.close()
