"""SIE command-line interface."""

from __future__ import annotations

import argparse
import sys
from typing import Any

from .clock import Clock
from .config import load_settings
from .errors import ConfigError, SieError
from .logging import configure_logging, get_logger, sanitize_error
from .migrations import apply_migrations


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sie", description="Signal Intelligence Engine CLI")
    parser.add_argument("--version", action="version", version="sie 1.0.0")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    # db
    db = sub.add_parser("db", help="database management")
    db_sub = db.add_subparsers(dest="db_action", required=True)
    migrate = db_sub.add_parser("migrate", help="apply SQL migrations")
    migrate.add_argument("--dry-run", action="store_true")
    migrate.add_argument("--target", default=None)

    # source
    source = sub.add_parser("source", help="manage sources")
    source_sub = source.add_subparsers(dest="source_action", required=True)
    source_add = source_sub.add_parser("add", help="add one or more sources")
    source_add.add_argument("--key", "--source-key", dest="key", default=None)
    source_add.add_argument("--file", default=None)
    source_add.add_argument("--name", "--display-name", dest="name", default=None)
    source_add.add_argument("--kind", choices=["api", "feed", "csv"], default=None)
    source_add.add_argument("--route", choices=["demand", "content"], default=None)
    source_add.add_argument("--schedule", "--schedule-json", dest="schedule", default=None, help="schedule JSON")
    source_add.add_argument("--quota-limit", "--quota", dest="quota_limit", type=int, default=None)
    source_add.add_argument("--quota-window-sec", "--quota-window", dest="quota_window_sec", type=int, default=None)
    source_add.add_argument("--content-daily-job-limit", dest="content_daily_job_limit", type=int, default=None)
    source_add.add_argument("--terms-url", default=None)
    source_add.add_argument("--verified-at", default=None)
    source_add.add_argument("--allows-automation", action="store_true")
    source_add.add_argument("--allows-llm", action="store_true")
    source_add.add_argument("--config", default=None, help="source config JSON")
    source_add.add_argument("--disabled", action="store_true")
    source_add.add_argument("--dry-run", action="store_true")
    source_update = source_sub.add_parser("update", help="update source configuration")
    source_update.add_argument("key", nargs="?", default=None)
    source_update.add_argument("--key", "--source-key", dest="key_option", default=None)
    source_update.add_argument("--file", default=None)
    source_update.add_argument("--name", "--display-name", dest="name", default=None)
    source_update.add_argument("--kind", choices=["api", "feed", "csv"], default=None)
    source_update.add_argument("--route", choices=["demand", "content"], default=None)
    source_update.add_argument("--schedule", "--schedule-json", dest="schedule", default=None, help="schedule JSON")
    source_update.add_argument("--quota-limit", "--quota", dest="quota_limit", type=int, default=None)
    source_update.add_argument("--quota-window-sec", "--quota-window", dest="quota_window_sec", type=int, default=None)
    source_update.add_argument("--content-daily-job-limit", dest="content_daily_job_limit", type=int, default=None)
    source_update.add_argument("--terms-url", default=None)
    source_update.add_argument("--verified-at", default=None)
    source_update.add_argument("--allows-automation", action="store_true", default=None)
    source_update.add_argument("--allows-llm", action="store_true", default=None)
    source_update.add_argument("--config", default=None, help="source config JSON")
    source_update.add_argument("--disabled", action="store_true", help=argparse.SUPPRESS)
    source_update.add_argument("--dry-run", action="store_true")
    source_list = source_sub.add_parser("list", help="list sources")
    source_list.add_argument("--dry-run", action="store_true")
    for action in ("enable", "disable", "test"):
        p = source_sub.add_parser(action, help=f"{action} a source")
        p.add_argument("key", nargs="?")
        p.add_argument("--key", dest="key_option", default=None)
        p.add_argument("--dry-run", action="store_true")

    # collect
    collect = sub.add_parser("collect", help="collect one source")
    collect.add_argument("--source", required=True)
    collect.add_argument("--limit", type=int, default=200)
    collect.add_argument("--since", default=None)
    collect.add_argument("--dry-run", action="store_true")

    # import csv
    imp = sub.add_parser("import", help="import external files")
    imp_sub = imp.add_subparsers(dest="import_kind", required=True)
    imp_csv = imp_sub.add_parser("csv", help="import CSV rows")
    imp_csv.add_argument("path")
    imp_csv.add_argument("--source", default="jd_csv")
    imp_csv.add_argument("--limit", type=int, default=None)
    imp_csv.add_argument("--dry-run", action="store_true")

    # process
    process = sub.add_parser("process", help="normalize and apply rules")
    process.add_argument("--limit", type=int, default=500)
    process.add_argument("--dry-run", action="store_true")

    # build
    build = sub.add_parser("build", help="routing, bundling, and analysis job creation")
    build.add_argument("--window", default="14d")
    build.add_argument("--min-members", type=int, default=2)
    build.add_argument("--dry-run", action="store_true")

    # analyze
    analyze = sub.add_parser("analyze", help="consume analysis queue")
    analyze.add_argument("--limit", type=int, default=20)
    analyze.add_argument("--dry-run", action="store_true")

    # bundle
    bundle = sub.add_parser("bundle", help="manual bundle feedback")
    bundle_sub = bundle.add_subparsers(dest="bundle_action", required=True)
    bf = bundle_sub.add_parser("feedback")
    bf.add_argument("--bundle-id", type=int, required=True)
    bf.add_argument("--label", required=True)
    bf.add_argument("--note", default=None)
    bf.add_argument("--dry-run", action="store_true")
    bm = bundle_sub.add_parser("merge")
    bm.add_argument("--into", type=int, required=True)
    bm.add_argument("--from", dest="from_ids", action="append", type=int, default=[])
    bm.add_argument("--note", default=None)
    bm.add_argument("--dry-run", action="store_true")
    bs = bundle_sub.add_parser("split")
    bs.add_argument("--bundle-id", type=int, required=True)
    bs.add_argument("--signal-id", type=int, required=True)
    bs.add_argument("--note", default=None)
    bs.add_argument("--dry-run", action="store_true")

    # opportunity
    opp = sub.add_parser("opportunity", help="opportunities and manual events")
    opp_sub = opp.add_subparsers(dest="opportunity_action", required=True)
    opp_list = opp_sub.add_parser("list")
    opp_list.add_argument("--dry-run", action="store_true")
    opp_show = opp_sub.add_parser("show")
    opp_show.add_argument("opportunity_id", type=int)
    opp_show.add_argument("--dry-run", action="store_true")
    opp_reject = opp_sub.add_parser("reject")
    opp_reject.add_argument("--ids", required=True)
    opp_reject.add_argument("--dry-run", action="store_true")
    opp_merge = opp_sub.add_parser("merge")
    opp_merge.add_argument("--into", type=int, default=None)
    opp_merge.add_argument("--ids", default=None)
    opp_merge.add_argument("--auto", action="store_true")
    opp_merge.add_argument("--dry-run", action="store_true")
    opp_event = opp_sub.add_parser("event")
    opp_event_sub = opp_event.add_subparsers(dest="event_action", required=True)
    ev_add = opp_event_sub.add_parser("add")
    ev_add.add_argument("--opportunity-id", type=int, required=True)
    ev_add.add_argument(
        "--type",
        required=True,
        choices=["status_change", "interview", "quote", "pilot", "payment", "note"],
    )
    ev_add.add_argument("--to-status", default=None)
    ev_add.add_argument("--amount", type=float, default=None)
    ev_add.add_argument("--currency", default=None)
    ev_add.add_argument("--occurred-at", default=None)
    ev_add.add_argument("--note", default=None)
    ev_add.add_argument("--operator", default=None)
    ev_add.add_argument("--dry-run", action="store_true")

    # report
    report = sub.add_parser("report", help="reports")
    report_sub = report.add_subparsers(dest="report_kind", required=True)
    rw = report_sub.add_parser("weekly")
    rw.add_argument("--week", default=None)
    rw.add_argument("--output", default=None)
    rw.add_argument("--dry-run", action="store_true")
    rd = report_sub.add_parser("daily")
    rd.add_argument("--output", default=None)
    rd.add_argument("--dry-run", action="store_true")
    re = report_sub.add_parser("explainer")
    re.add_argument("--limit", type=int, default=5)
    re.add_argument("--output", default=None)
    re.add_argument("--dry-run", action="store_true")
    rq = report_sub.add_parser("source-quality")
    rq.add_argument("--dry-run", action="store_true")

    # backup
    backup = sub.add_parser("backup", help="create or verify backups")
    backup.add_argument("--retain", type=int, default=14)
    backup.add_argument("--verify", default=None)
    backup.add_argument("--dry-run", action="store_true")

    # health
    health = sub.add_parser("health", help="health checks")
    health.add_argument("--no-alert", action="store_true")
    health.add_argument("--dry-run", action="store_true")

    # worker
    worker = sub.add_parser("worker", help="resident worker")
    worker.add_argument("--poll", type=int, default=30)
    worker.add_argument("--max-cycles", type=int, default=None)
    worker.add_argument("--no-health", action="store_true")
    worker.add_argument("--dry-run", action="store_true")

    return parser


def _run_migrate(args, settings) -> int:
    report = apply_migrations(
        settings.db_path,
        dry_run=args.dry_run,
        target=getattr(args, "target", None),
    )
    if args.dry_run:
        print("pending: " + (", ".join(report.pending) if report.pending else "none"))
    else:
        print("applied: " + (", ".join(report.applied) if report.applied else "none"))
    return 0


def _dispatch(args, settings, clock: Clock) -> int:
    if args.command == "db":
        if args.db_action == "migrate":
            return _run_migrate(args, settings)
        raise ConfigError(f"unknown db action: {args.db_action}")
    if args.command == "source":
        from .cli_commands.source import handle_source

        return handle_source(args, settings, clock)
    if args.command == "collect":
        from .cli_commands.collect import handle_collect

        return handle_collect(args, settings, clock)
    if args.command == "import":
        if args.import_kind == "csv":
            from .cli_commands.import_csv import handle_import

            return handle_import(args, settings, clock)
        raise ConfigError(f"unknown import kind: {args.import_kind}")
    if args.command == "process":
        from .cli_commands.process import handle_process

        return handle_process(args, settings, clock)
    if args.command == "build":
        from .cli_commands.build import handle_build

        return handle_build(args, settings, clock)
    if args.command == "analyze":
        from .cli_commands.analyze import handle_analyze

        return handle_analyze(args, settings, clock)
    if args.command == "bundle":
        from .cli_commands.bundle import handle_bundle

        return handle_bundle(args, settings, clock)
    if args.command == "opportunity":
        from .cli_commands.opportunity import handle_opportunity

        return handle_opportunity(args, settings, clock)
    if args.command == "report":
        from .cli_commands.report import handle_report

        return handle_report(args, settings, clock)
    if args.command == "backup":
        from .cli_commands.backup import handle_backup

        return handle_backup(args, settings, clock)
    if args.command == "health":
        from .cli_commands.worker import handle_health

        return handle_health(args, settings, clock)
    if args.command == "worker":
        from .cli_commands.worker import handle_worker

        return handle_worker(args, settings, clock)
    raise ConfigError(f"unknown command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    configure_logging()
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    try:
        settings = load_settings()
        clock = Clock()
        return _dispatch(args, settings, clock)
    except ConfigError as exc:
        get_logger().error("config_error", error=sanitize_error(exc))
        print(f"config error: {sanitize_error(exc)}", file=sys.stderr)
        return 2
    except SieError as exc:
        get_logger().error("business_error", error=sanitize_error(exc))
        print(f"error: {sanitize_error(exc)}", file=sys.stderr)
        return int(getattr(exc, "exit_code", 1))
    except Exception as exc:
        get_logger().error("unexpected_error", error=sanitize_error(exc))
        print(f"error: {sanitize_error(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
