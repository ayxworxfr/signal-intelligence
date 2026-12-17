"""collect subcommand."""

from __future__ import annotations

import json

from ..clock import Clock
from ..db import connect_for_command
from ..errors import AdapterUnavailable, BusinessError
from ..repositories import sources as sources_repo
from ..sources.ingest import collect_source
from ..sources.service import resolve_adapter


def handle_collect(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        source = sources_repo.get_source(conn, args.source)
        if source is None:
            raise BusinessError(f"source not found: {args.source}")
        if args.dry_run:
            print(
                json.dumps(
                    {
                        "source_key": source["source_key"],
                        "limit": args.limit,
                        "dry_run": True,
                        "status": "dry_run",
                    },
                    ensure_ascii=False,
                )
            )
            return 0
        try:
            adapter = resolve_adapter(source)
        except AdapterUnavailable as exc:
            raise BusinessError(str(exc)) from exc
        stats = collect_source(
            conn,
            source=source,
            adapter=adapter,
            clock=clock,
            settings=settings,
            limit=args.limit,
            since=getattr(args, "since", None),
            dry_run=False,
        )
        print(json.dumps(stats.__dict__, ensure_ascii=False, default=str))
        return 0 if stats.status in {"ok", "partial"} else 1
    finally:
        conn.close()
