"""Opportunity creation/matching, scoring refresh, and manual verification events."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from ..clock import Clock, parse_iso, to_iso
from ..db import transaction
from ..errors import BusinessError, ConfigError
from ..repositories import analyses as analyses_repo
from ..repositories import bundles as bundles_repo
from ..repositories import opportunities as opp_repo
from ..repositories import rules as rules_repo
from ..similarity import SIMILARITY_THRESHOLD, similarity
from .scoring import SCORE_VERSION, score_opportunity

VALID_STATUSES = (
    "candidate",
    "researching",
    "validation",
    "pilot",
    "active",
    "paused",
    "rejected",
    "stale",
    "merged",
)
TERMINAL_STATUSES = ("rejected", "stale", "merged")
MERGE_TITLE_SIMILARITY = 0.14
MERGE_PAIN_TERMS = (
    "仅退款", "退款", "保证金", "扣款", "罚款", "客服", "工单", "卡顿", "白屏",
    "语音", "深色模式", "适老化", "批量", "导出", "适销", "申诉", "举证", "取证",
    "绑卡", "绑定", "就诊卡", "订单", "发货", "招聘", "提醒", "消息", "登录",
    "封号", "支付", "结算", "对账", "开票", "库存", "权限", "审核", "风控",
)
EVENT_TYPES = ("status_change", "interview", "quote", "pilot", "payment", "note")
EVENT_V_MAP = {"interview": "V1", "quote": "V2", "pilot": "V3", "payment": "V4"}
V_ORDER = {"V0": 0, "V1": 1, "V2": 2, "V3": 3, "V4": 4}


def normalize_problem_statement(text: str) -> str:
    value = " ".join(str(text or "").strip().lower().split())
    return value


def opportunity_key(statement: str) -> str:
    normalized = normalize_problem_statement(statement)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@dataclass
class EventResult:
    opportunity_id: int
    event_id: int | None
    event_type: str
    from_status: str
    to_status: str
    v_before: str
    v_after: str
    amount_value: float | None = None
    amount_currency: str | None = None
    dry_run: bool = False


def _aggregate_tags(conn, signal_ids: list[int]) -> dict[str, str]:
    result: dict[str, str] = {}
    for signal_id in signal_ids:
        processing = rules_repo.get_latest_processing(conn, signal_id)
        if not processing:
            continue
        for tag in rules_repo.get_tags(conn, int(processing["id"])):
            if tag["value"] == "true" or tag["tag"] not in result:
                result[tag["tag"]] = tag["value"]
    return result


def _buyer_buckets(text: str) -> set[str]:
    buckets: set[str] = set()
    if re.search(r"商家|商户|卖家|店主|merchant|seller|vendor", text, re.I):
        buckets.add("merchant")
    if re.search(r"患者|病人|就医|挂号|问诊|patient", text, re.I):
        buckets.add("patient")
    if re.search(r"求职|招聘|蓝领|job seeker|candidate", text, re.I):
        buckets.add("job_seeker")
    if re.search(r"客服团队|客服管理者|support team|customer service team", text, re.I):
        buckets.add("support_team")
    if re.search(r"开发者|developer|程序员", text, re.I):
        buckets.add("developer")
    return buckets


def _opportunity_text(opp: dict[str, Any], *, include_summary: bool = True) -> str:
    segments = " ".join(str(s) for s in (opp.get("buyer_segments") or []))
    parts = [
        str(opp.get("title") or ""),
        str(opp.get("hypothesis") or ""),
        str(opp.get("problem_statement") or ""),
        segments,
    ]
    if include_summary:
        parts.append(str(opp.get("summary") or ""))
    return " ".join(parts)


def _pain_terms(opp: dict[str, Any]) -> set[str]:
    text = _opportunity_text(opp, include_summary=True)
    return {term for term in MERGE_PAIN_TERMS if term in text}


def is_duplicate_opportunity(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Conservative secondary-merge predicate for two opportunity records.

    Requires the same buyer class, at least one shared pain phrase, and similar
    opportunity titles. Title similarity keeps generic terms like "客服" from
    collapsing unrelated product hypotheses.
    """
    buckets_a = _buyer_buckets(_opportunity_text(a, include_summary=False))
    buckets_b = _buyer_buckets(_opportunity_text(b, include_summary=False))
    if not buckets_a or not buckets_b or not (buckets_a & buckets_b):
        return False
    if not (_pain_terms(a) & _pain_terms(b)):
        return False
    title_a = str(a.get("title") or "")
    title_b = str(b.get("title") or "")
    return similarity(title_a, title_b) >= MERGE_TITLE_SIMILARITY


def _find_similar_opportunity(
    conn,
    statement: str,
    threshold: float = SIMILARITY_THRESHOLD,
    *,
    buyer_segments: list[str] | None = None,
    summary: str = "",
) -> dict[str, Any] | None:
    best: dict[str, Any] | None = None
    best_score = 0.0
    candidate = {
        "title": statement,
        "hypothesis": statement,
        "problem_statement": statement,
        "buyer_segments": list(buyer_segments or []),
        "summary": summary,
    }
    for existing in opp_repo.list_opportunities(conn):
        if existing.get("status") in TERMINAL_STATUSES:
            continue
        problem = existing.get("problem_statement")
        score = similarity(statement, problem) if problem else 0.0
        if score >= threshold and score > best_score:
            best = existing
            best_score = score
        elif is_duplicate_opportunity(candidate, existing):
            return existing
    return best


def _bundle_source_routes(conn, bundle_id: int) -> set[str]:
    """Return the configured route (demand/content) for each source in a bundle."""
    rows = conn.execute(
        """
        SELECT DISTINCT s.config_json
        FROM bundle_members bm
        JOIN normalized_signals n ON n.id = bm.signal_id
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        WHERE bm.bundle_id = ?
        """,
        (int(bundle_id),),
    ).fetchall()
    routes: set[str] = set()
    for row in rows:
        try:
            config = json.loads(row["config_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            config = {}
        route = "demand"
        if isinstance(config, dict) and config.get("route") is not None:
            route = str(config.get("route")).strip().lower() or "demand"
        routes.add(route)
    return routes


def match_analysis_to_opportunities(
    conn,
    *,
    analysis_id: int,
    clock: Clock,
    settings: Any = None,
) -> list[int]:
    analysis = analyses_repo.get_analysis(conn, analysis_id)
    if analysis is None or analysis.get("review_status") != "verified":
        return []
    try:
        output = json.loads(analysis["output_json"])
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(output, dict):
        return []
    bundle = bundles_repo.get_bundle(conn, int(analysis["bundle_id"]))
    if bundle is None:
        return []
    member_ids = bundles_repo.get_members(conn, int(bundle["id"]))
    # "How do we know where the money is": content-only bundles are explainers and
    # must not create opportunities; any demand-route member unlocks normal matching.
    routes = _bundle_source_routes(conn, int(bundle["id"]))
    if not any(route == "demand" for route in routes):
        analyses_repo.mark_analysis_explainer(conn, analysis_id)
        return []
    evidence = analyses_repo.list_evidence_for_analysis(conn, analysis_id)
    tags = _aggregate_tags(conn, member_ids)
    hypotheses = output.get("opportunity_hypotheses") or []
    if not isinstance(hypotheses, list):
        return []
    buyer_segments = [
        str(seg.get("segment"))
        for seg in (output.get("buyer_segments") or [])
        if isinstance(seg, dict) and seg.get("segment")
    ]
    now = clock.now_iso()
    evidence_time = str(analysis.get("create_time") or now)
    matched_ids: list[int] = []
    for hypothesis in hypotheses:
        if not isinstance(hypothesis, dict):
            continue
        statement = str(hypothesis.get("hypothesis") or "").strip()
        if not statement:
            continue
        normalized_statement = normalize_problem_statement(statement)
        key = opportunity_key(statement)
        existing = opp_repo.get_by_key(conn, key)
        if existing is None:
            existing = _find_similar_opportunity(
                conn,
                normalized_statement,
                buyer_segments=buyer_segments,
                summary=str(output.get("finding_summary") or ""),
            )
        if existing is None:
            created_id = opp_repo.insert_opportunity(
                conn,
                opp_key=key,
                title=statement[:200],
                summary=str(output.get("finding_summary") or statement),
                problem_statement=normalized_statement,
                buyer_segments=buyer_segments,
                hypothesis=statement,
                opportunity_score=None,
                scored_dims=None,
                score_version=SCORE_VERSION,
                status="candidate",
                v_grade="V0",
                first_seen_at=evidence_time,
                last_evidence_at=evidence_time,
                create_time=now,
                update_time=now,
            )
            opp_id = created_id
            existing = opp_repo.get_opportunity(conn, opp_id)
        else:
            opp_id = int(existing["id"])
            existing_segments = list(existing.get("buyer_segments") or [])
            merged_segments = existing_segments + [s for s in buyer_segments if s not in existing_segments]
            opp_repo.update_opportunity_score(
                conn,
                opp_id,
                opportunity_score=int(existing.get("opportunity_score") or 0),
                scored_dims=int(existing.get("scored_dims") or 0),
                score_version=existing.get("score_version") or SCORE_VERSION,
                update_time=now,
                summary=str(existing.get("summary") or output.get("finding_summary") or statement),
                buyer_segments=merged_segments,
            )
        for signal_id in member_ids:
            opp_repo.attach_signal(conn, opp_id, signal_id, analysis_id)
        opp_repo.touch_last_evidence(conn, opp_id, evidence_time, now)
        score = score_opportunity(
            {
                **output,
                "opportunity_hypotheses": [hypothesis],
            },
            evidence_items=evidence,
            tags=tags,
        )
        opp_repo.update_opportunity_score(
            conn,
            opp_id,
            opportunity_score=score.opportunity_score,
            scored_dims=score.scored_dims,
            score_version=score.score_version,
            update_time=now,
        )
        if opp_id not in matched_ids:
            matched_ids.append(opp_id)
    if matched_ids:
        merge_duplicate_opportunities(conn, clock=clock)
    return matched_ids


def add_opportunity_event(
    conn,
    *,
    clock: Clock,
    opportunity_id: int,
    event_type: str,
    to_status: str | None = None,
    amount: float | None = None,
    currency: str | None = None,
    occurred_at: str | None = None,
    operator: str = "owner",
    note: str | None = None,
    payload: dict[str, Any] | None = None,
    dry_run: bool = False,
) -> EventResult:
    if event_type not in EVENT_TYPES:
        raise ConfigError(f"event_type must be one of {', '.join(EVENT_TYPES)}")
    opp = opp_repo.get_opportunity(conn, opportunity_id)
    if opp is None:
        raise BusinessError(f"opportunity not found: {opportunity_id}")
    if to_status is not None and to_status not in VALID_STATUSES:
        raise ConfigError(f"to_status must be one of {', '.join(VALID_STATUSES)}")
    if event_type == "status_change" and not to_status:
        raise ConfigError("--to-status is required for status_change events")
    if event_type in {"quote", "pilot", "payment"} and amount is None:
        raise BusinessError(f"amount is required for {event_type} events")
    if to_status in {"pilot", "payment"} and amount is None:
        raise BusinessError(f"amount is required when to_status is {to_status}")
    amount_value: float | None = None
    if amount is not None:
        try:
            amount_value = float(amount)
        except (TypeError, ValueError) as exc:
            raise ConfigError("amount must be a number") from exc
        if amount_value < 0:
            raise ConfigError("amount must not be negative")
    occurred_iso = clock.now_iso()
    if occurred_at:
        try:
            parsed = parse_iso(occurred_at)
        except ValueError as exc:
            raise ConfigError("occurred_at must be ISO8601") from exc
        if parsed is None:
            raise ConfigError("occurred_at must be ISO8601")
        occurred_iso = to_iso(parsed)

    from_status = str(opp["status"])
    v_before = str(opp["v_grade"])
    mapped_v = EVENT_V_MAP.get(event_type)
    v_after = v_before
    if mapped_v and V_ORDER[mapped_v] > V_ORDER[v_before]:
        v_after = mapped_v

    new_status = from_status
    if event_type == "status_change" and to_status:
        new_status = to_status
    elif event_type == "pilot" and from_status != "active":
        new_status = "pilot"
    elif event_type == "payment":
        new_status = "active"
    event_payload = dict(payload or {})
    if note is not None:
        event_payload["note"] = note
    now = clock.now_iso()
    event_id: int | None = None
    if not dry_run:
        with transaction(conn):
            event_id = opp_repo.insert_event(
                conn,
                opportunity_id=opportunity_id,
                event_type=event_type,
                from_status=from_status,
                to_status=new_status,
                v_before=v_before,
                v_after=v_after,
                amount_value=amount_value,
                amount_currency=currency,
                payload=event_payload,
                operator=operator,
                occurred_at=occurred_iso,
                create_time=now,
            )
            opp_repo.update_after_event(
                conn,
                opportunity_id,
                status=new_status,
                v_grade=v_after,
                update_time=now,
            )
    return EventResult(
        opportunity_id=opportunity_id,
        event_id=event_id,
        event_type=event_type,
        from_status=from_status,
        to_status=new_status,
        v_before=v_before,
        v_after=v_after,
        amount_value=amount_value,
        amount_currency=currency,
        dry_run=dry_run,
    )


@dataclass
class MergeResult:
    into_id: int
    merged_ids: list[int]
    dry_run: bool = False


def merge_opportunities(
    conn,
    *,
    into_id: int,
    ids: list[int],
    clock: Clock,
    dry_run: bool = False,
) -> MergeResult:
    into_id = int(into_id)
    loser_ids = sorted({int(opportunity_id) for opportunity_id in ids if int(opportunity_id) != into_id})
    if not loser_ids:
        raise ConfigError("at least one distinct opportunity id is required to merge")
    all_ids = [into_id, *loser_ids]
    placeholders = ",".join("?" for _ in all_ids)
    rows = conn.execute(
        f"SELECT id, status FROM opportunities WHERE id IN ({placeholders})",
        tuple(all_ids),
    ).fetchall()
    found = {int(row["id"]): str(row["status"]) for row in rows}
    missing = [opportunity_id for opportunity_id in all_ids if opportunity_id not in found]
    if missing:
        raise BusinessError("opportunity not found: " + ", ".join(str(i) for i in missing))
    if found[into_id] in TERMINAL_STATUSES:
        raise BusinessError(f"target opportunity is not mergeable: {into_id}")
    now = clock.now_iso()
    if not dry_run:
        winner = opp_repo.get_opportunity(conn, into_id) or {}
        merged_segments = list(winner.get("buyer_segments") or [])
        for loser_id in loser_ids:
            loser = opp_repo.get_opportunity(conn, loser_id) or {}
            opp_repo.copy_signal_links(
                conn,
                from_opportunity_id=loser_id,
                to_opportunity_id=into_id,
            )
            for segment in loser.get("buyer_segments") or []:
                if segment not in merged_segments:
                    merged_segments.append(segment)
            opp_repo.mark_merged(
                conn,
                loser_id,
                parent_id=into_id,
                update_time=now,
            )
        if merged_segments != list(winner.get("buyer_segments") or []):
            opp_repo.update_opportunity_score(
                conn,
                into_id,
                opportunity_score=int(winner.get("opportunity_score") or 0),
                scored_dims=int(winner.get("scored_dims") or 0),
                score_version=winner.get("score_version") or SCORE_VERSION,
                update_time=now,
                summary=str(winner.get("summary") or ""),
                buyer_segments=merged_segments,
            )
    return MergeResult(into_id=into_id, merged_ids=loser_ids, dry_run=dry_run)


def merge_duplicate_opportunities(
    conn,
    *,
    clock: Clock,
    dry_run: bool = False,
) -> list[MergeResult]:
    """Merge duplicate active opportunities, keeping the highest-scoring record."""
    active = [
        opp
        for opp in opp_repo.list_opportunities(conn)
        if opp.get("status") not in TERMINAL_STATUSES
    ]
    if len(active) < 2:
        return []
    signal_counts = {
        int(opp["id"]): len(opp_repo.signal_ids_for_opportunity(conn, int(opp["id"])))
        for opp in active
    }
    active.sort(
        key=lambda opp: (
            -int(opp.get("opportunity_score") or 0),
            -signal_counts[int(opp["id"])],
            int(opp["id"]),
        )
    )
    assigned: set[int] = set()
    results: list[MergeResult] = []
    for index, winner in enumerate(active):
        winner_id = int(winner["id"])
        if winner_id in assigned:
            continue
        losers = [
            int(candidate["id"])
            for candidate in active[index + 1 :]
            if int(candidate["id"]) not in assigned
            and is_duplicate_opportunity(winner, candidate)
        ]
        if not losers:
            continue
        result = merge_opportunities(
            conn,
            into_id=winner_id,
            ids=losers,
            clock=clock,
            dry_run=dry_run,
        )
        results.append(result)
        assigned.add(winner_id)
        assigned.update(losers)
    return results


@dataclass
class RejectResult:
    opportunity_ids: list[int]
    bundle_ids: list[int]
    dry_run: bool = False


def reject_opportunities(
    conn,
    *,
    opportunity_ids: list[int],
    clock: Clock,
    dry_run: bool = False,
) -> RejectResult:
    ids = sorted({int(opportunity_id) for opportunity_id in opportunity_ids})
    if not ids:
        raise ConfigError("opportunity ids are required")
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"SELECT id FROM opportunities WHERE id IN ({placeholders})",
        tuple(ids),
    ).fetchall()
    found = {int(row["id"]) for row in rows}
    missing = [opportunity_id for opportunity_id in ids if opportunity_id not in found]
    if missing:
        raise BusinessError("opportunity not found: " + ", ".join(str(i) for i in missing))
    bundle_rows = conn.execute(
        f"""
        SELECT DISTINCT a.bundle_id
        FROM opportunity_signals os
        JOIN analyses a ON a.id = os.analysis_id
        WHERE os.opportunity_id IN ({placeholders})
          AND a.bundle_id IS NOT NULL
        ORDER BY a.bundle_id
        """,
        tuple(ids),
    ).fetchall()
    bundle_ids = sorted({int(row["bundle_id"]) for row in bundle_rows})
    if not dry_run:
        now = clock.now_iso()
        with transaction(conn):
            conn.execute(
                f"UPDATE opportunities SET status = 'rejected', update_time = ? WHERE id IN ({placeholders})",
                (now, *ids),
            )
            if bundle_ids:
                bundle_placeholders = ",".join("?" for _ in bundle_ids)
                conn.execute(
                    f"UPDATE signal_bundles SET status = 'superseded' WHERE id IN ({bundle_placeholders})",
                    tuple(bundle_ids),
                )
    return RejectResult(opportunity_ids=ids, bundle_ids=bundle_ids, dry_run=dry_run)


def get_opportunity_detail(conn, opportunity_id: int) -> dict[str, Any] | None:
    opp = opp_repo.get_opportunity(conn, opportunity_id)
    if opp is None:
        return None
    opp["signal_ids"] = opp_repo.signal_ids_for_opportunity(conn, opportunity_id)
    opp["events"] = opp_repo.list_events(conn, opportunity_id)
    return opp


add_event = add_opportunity_event
