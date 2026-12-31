"""Process orchestration: normalize raw signals, apply deterministic rules, exact dedup."""

from __future__ import annotations

from dataclasses import dataclass

from .clock import Clock
from .normalize import NORMALIZATION_VERSION, normalize_record
from .repositories import rules as rules_repo
from .repositories import signals as signals_repo
from .relations import exact_dedup_signal, run_exact_dedup
from .rules.classify import classify_signal
from .rules.egrade import derive_egrade
from .rules.filter import filter_signal
from .rules.service import load_all_rules
from .rules.tags import evaluate_tags


@dataclass
class ProcessStats:
    normalized_created: int = 0
    processed: int = 0
    accepted: int = 0
    rejected: int = 0
    needs_review: int = 0
    relations_created: int = 0
    dry_run: bool = False


def run_process(
    conn,
    *,
    clock: Clock,
    settings,
    limit: int = 500,
    dry_run: bool = False,
    normalization_version: str = NORMALIZATION_VERSION,
) -> ProcessStats:
    if limit <= 0:
        from .errors import ConfigError

        raise ConfigError("limit must be positive")
    stats = ProcessStats(dry_run=dry_run)
    rules = load_all_rules(settings.rules_dir)
    filters = rules["filters"]
    tags_rules = rules["tags"]
    classification = rules["classification"]

    raw_rows = signals_repo.raw_without_normalization(conn, normalization_version, limit=limit)
    for raw_row in raw_rows:
        source_row = {
            "source_key": raw_row.get("source_key"),
            "kind": raw_row.get("source_kind"),
            "source_id": raw_row.get("source_id"),
        }
        record = normalize_record(raw_row, source_row, version=normalization_version, create_time=clock.now_iso())
        if dry_run:
            stats.normalized_created += 1
            continue
        signal_id = signals_repo.insert_normalized(conn, record)
        stats.normalized_created += 1
        if signal_id is not None and exact_dedup_signal(conn, signal_id, clock):
            stats.relations_created += 1

    if not dry_run and stats.normalized_created == 0:
        # Still make sure exact relations exist for existing normalized rows.
        stats.relations_created += run_exact_dedup(conn, clock).created

    already_processed = rules_repo.processed_signal_ids(
        conn,
        filters.version,
        tags_rules.version,
        classification.version,
    )
    rows = conn.execute(
        """
        SELECT n.id, n.title, n.body, n.lang, s.source_key, s.route AS source_route
        FROM normalized_signals n
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        ORDER BY n.id
        """
    ).fetchall()
    pending = [row for row in rows if int(row["id"]) not in already_processed]
    for row in pending[:limit]:
        signal_id = int(row["id"])
        title = str(row["title"] or "")
        body = str(row["body"] or "")
        lang = str(row["lang"] or "und")
        source_key = str(row["source_key"] or "")
        route = str(row["source_route"] or "demand")
        tags = evaluate_tags(body, lang, tags_rules)
        filter_result = filter_signal(
            body, filters, title=title, lang=lang, tags=tags, source_key=source_key, route=route
        )
        categories = classify_signal(body, lang, classification)
        egrade = derive_egrade(tags)
        if filter_result.commercial_gate_bypassed:
            e_grade = "E0"
            e_grade_reason = "content_route_no_commercial_gate"
            needs_review = False
        else:
            e_grade = egrade.e_grade
            e_grade_reason = egrade.e_grade_reason
            needs_review = egrade.needs_review
        if filter_result.status == "rejected":
            status = "rejected"
            reason = filter_result.reason or filter_result.rule_id
        elif needs_review:
            status = "needs_review"
            unknown = ", ".join(egrade.unknown_tags)
            reason = f"unknown tag(s): {unknown}"
        else:
            status = "accepted"
            reason = None
        if dry_run:
            stats.processed += 1
            if status == "accepted":
                stats.accepted += 1
            elif status == "rejected":
                stats.rejected += 1
            else:
                stats.needs_review += 1
            continue
        rules_repo.insert_processing(
            conn,
            signal_id=signal_id,
            filter_status=status,
            filter_reason=reason,
            categories=categories,
            e_grade=e_grade,
            e_grade_reason=e_grade_reason,
            filter_rule_version=filters.version,
            tag_rule_version=tags_rules.version,
            classification_version=classification.version,
            processed_at=clock.now_iso(),
            tags=tags,
        )
        stats.processed += 1
        if status == "accepted":
            stats.accepted += 1
        elif status == "rejected":
            stats.rejected += 1
        else:
            stats.needs_review += 1
    return stats


process_signals = run_process
