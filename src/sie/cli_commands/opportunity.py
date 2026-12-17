"""opportunity list/show/event subcommands."""

from __future__ import annotations

import json

from ..clock import Clock
from ..db import connect_for_command
from ..errors import ConfigError
from ..opportunities.service import (
    add_opportunity_event,
    get_opportunity_detail,
    merge_duplicate_opportunities,
    merge_opportunities,
    reject_opportunities,
)
from ..repositories import opportunities as opp_repo


def handle_opportunity(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        action = args.opportunity_action
        if action == "list":
            for opp in opp_repo.list_opportunities(conn):
                print(
                    "\t".join(
                        [
                            str(opp["id"]),
                            opp["status"],
                            opp["v_grade"],
                            str(opp.get("opportunity_score") if opp.get("opportunity_score") is not None else ""),
                            opp["title"],
                        ]
                    )
                )
            return 0
        if action == "reject":
            raw_ids = str(getattr(args, "ids", "") or "")
            try:
                ids = [int(part.strip()) for part in raw_ids.split(",") if part.strip()]
            except ValueError as exc:
                raise ConfigError("--ids must be comma-separated integers") from exc
            result = reject_opportunities(
                conn,
                opportunity_ids=ids,
                clock=clock,
                dry_run=args.dry_run,
            )
            print(json.dumps(result.__dict__, ensure_ascii=False))
            return 0
        if action == "merge":
            if args.auto:
                results = merge_duplicate_opportunities(
                    conn,
                    clock=clock,
                    dry_run=args.dry_run,
                )
                print(json.dumps([item.__dict__ for item in results], ensure_ascii=False))
                return 0
            if args.into is None:
                raise ConfigError("--into is required (or use --auto)")
            raw_ids = str(getattr(args, "ids", "") or "")
            try:
                ids = [int(part.strip()) for part in raw_ids.split(",") if part.strip()]
            except ValueError as exc:
                raise ConfigError("--ids must be comma-separated integers") from exc
            result = merge_opportunities(
                conn,
                into_id=args.into,
                ids=ids,
                clock=clock,
                dry_run=args.dry_run,
            )
            print(json.dumps(result.__dict__, ensure_ascii=False))
            return 0
        if action == "show":
            detail = get_opportunity_detail(conn, args.opportunity_id)
            if detail is None:
                print(json.dumps({"error": f"opportunity not found: {args.opportunity_id}"}, ensure_ascii=False))
                return 1
            print(json.dumps(detail, ensure_ascii=False, indent=2))
            return 0
        if action == "event":
            if getattr(args, "event_action", None) != "add":
                raise ConfigError("opportunity event supports only 'add'")
            result = add_opportunity_event(
                conn,
                clock=clock,
                opportunity_id=args.opportunity_id,
                event_type=args.type,
                to_status=getattr(args, "to_status", None),
                amount=getattr(args, "amount", None),
                currency=getattr(args, "currency", None),
                occurred_at=getattr(args, "occurred_at", None),
                operator=getattr(args, "operator", None) or settings.operator,
                note=getattr(args, "note", None),
                dry_run=args.dry_run,
            )
            print(json.dumps(result.__dict__, ensure_ascii=False))
            return 0
        raise ConfigError(f"unknown opportunity action: {action}")
    finally:
        conn.close()
