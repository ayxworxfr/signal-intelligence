"""bundle feedback/merge/split subcommands."""

from __future__ import annotations

import json

from ..bundling import record_bundle_feedback, record_bundle_merge, record_bundle_split
from ..clock import Clock
from ..db import connect_for_command
from ..errors import ConfigError


def handle_bundle(args, settings, clock: Clock) -> int:
    conn = connect_for_command(settings.db_path, dry_run=getattr(args, "dry_run", False))
    try:
        action = args.bundle_action
        if action == "feedback":
            feedback_id = record_bundle_feedback(
                conn,
                clock,
                bundle_id=args.bundle_id,
                label=args.label,
                note=getattr(args, "note", None),
                dry_run=args.dry_run,
            )
            print(json.dumps({"feedback_id": feedback_id, "dry_run": args.dry_run}))
            return 0
        if action == "merge":
            if not args.into or not args.from_ids:
                raise ConfigError("bundle merge requires --into and at least one --from")
            feedback_id = record_bundle_merge(
                conn,
                clock,
                into_bundle_id=args.into,
                from_bundle_ids=args.from_ids,
                note=getattr(args, "note", None),
                dry_run=args.dry_run,
            )
            print(json.dumps({"feedback_id": feedback_id, "dry_run": args.dry_run}))
            return 0
        if action == "split":
            if args.bundle_id is None or args.signal_id is None:
                raise ConfigError("bundle split requires --bundle-id and --signal-id")
            feedback_id = record_bundle_split(
                conn,
                clock,
                bundle_id=args.bundle_id,
                signal_id=args.signal_id,
                note=getattr(args, "note", None),
                dry_run=args.dry_run,
            )
            print(json.dumps({"feedback_id": feedback_id, "dry_run": args.dry_run}))
            return 0
        raise ConfigError(f"unknown bundle action: {action}")
    finally:
        conn.close()
