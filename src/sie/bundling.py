"""Fast-track single bundles, clustered bundles, supersede flow, and job creation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from .clock import Clock, parse_iso, to_iso
from .db import transaction
from .errors import BusinessError, ConfigError
from .gateway.usage import budget_window
from .repositories import bundles as bundles_repo
from .repositories import feedback as feedback_repo
from .repositories import jobs as jobs_repo
from .repositories import relations as relations_repo
from .repositories import rules as rules_repo
from .repositories import sources as sources_repo
from .logging import get_logger
from .relations import run_similarity, similarity_candidate_pairs
from .scoring import (
    BUNDLE_ALGORITHM_VERSION,
    compute_display_score,
    compute_priority_key,
    grade_number,
)
from .similarity import keyword_fingerprint, normalize_for_similarity


@dataclass
class BuildStats:
    singles_created: int = 0
    clusters_created: int = 0
    superseded: int = 0
    jobs_created: int = 0
    jobs_backlogged: int = 0
    candidates: int = 0
    dry_run: bool = False


def parse_window_days(window: str | int) -> int:
    if isinstance(window, int):
        if window <= 0:
            raise ConfigError("window must be positive")
        return window
    text = str(window).strip().lower()
    if text.endswith("d"):
        text = text[:-1]
    try:
        days = int(text)
    except ValueError as exc:
        raise ConfigError("window must look like 14d") from exc
    if days <= 0:
        raise ConfigError("window must be positive")
    return days


parse_window = parse_window_days


def _parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    try:
        return parse_iso(str(value))
    except ValueError:
        return None


def _author_identity(record: dict[str, Any]) -> str:
    author_id = record.get("author_id")
    if author_id not in (None, ""):
        return f"id:{author_id}"
    author_name = record.get("author_name")
    if author_name not in (None, ""):
        return f"name:{str(author_name).strip().lower()}"
    return f"signal:{record['id']}"


def _member_time(record: dict[str, Any]) -> str:
    return str(record.get("published_at") or record.get("create_time") or "")


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bundle_input_hash(prefix: str, members: list[dict[str, Any]]) -> str:
    parts = []
    for record in sorted(members, key=lambda r: int(r["id"])):
        parts.append(
            "|".join(
                [
                    str(record["id"]),
                    str(record.get("content_hash") or ""),
                    str(record.get("normalization_version") or ""),
                    str(record.get("source_id") or ""),
                ]
            )
        )
    return _sha256(prefix + "||" + "||".join(parts))


def _cluster_key(members: list[dict[str, Any]]) -> str:
    representative = min(members, key=lambda r: int(r["id"]))
    categories = representative.get("categories") or ["other"]
    category_part = ",".join(sorted(str(c) for c in categories))
    text_part = keyword_fingerprint(str(representative.get("body") or ""))
    return _sha256(f"{category_part}|{text_part}")


_COMMERCIAL_SINGLE_TAGS = frozenset(
    {"purchase_intent", "spending_signal", "budget_evidence", "supplier_seeking"}
)
_TRUE_VALUES = frozenset({True, 1, "1", "true", "True"})


def _has_commercial_tag(record: dict[str, Any]) -> bool:
    """Whether the accepted record carries one of the strong commercial tags."""
    if record.get("has_commercial_tag") or record.get("purchase_intent"):
        return True
    tags = record.get("tags")
    if isinstance(tags, dict):
        return any(tag in _COMMERCIAL_SINGLE_TAGS and value in _TRUE_VALUES for tag, value in tags.items())
    if isinstance(tags, (list, tuple, set)):
        if all(isinstance(item, str) for item in tags):
            return any(item in _COMMERCIAL_SINGLE_TAGS for item in tags)
        for item in tags:
            if not isinstance(item, dict):
                continue
            if item.get("tag") in _COMMERCIAL_SINGLE_TAGS and item.get("value") in _TRUE_VALUES:
                return True
    return False


def _source_route_map(conn) -> dict[int, str]:
    """Load source_id -> route once."""
    rows = conn.execute("SELECT id, route FROM sources").fetchall()
    return {int(row["id"]): str(row["route"] or "demand") for row in rows}


def _content_single_jobs_by_source_between(
    conn,
    source_routes: dict[int, str],
    start_iso: str,
    end_iso: str,
) -> dict[int, int]:
    content_source_ids = sorted(
        source_id for source_id, route in source_routes.items() if route == "content"
    )
    if not content_source_ids:
        return {}
    placeholders = ",".join("?" for _ in content_source_ids)
    rows = conn.execute(
        f"""
        SELECT r.source_id AS source_id, COUNT(DISTINCT j.id) AS jobs
        FROM analysis_jobs j
        JOIN signal_bundles b ON b.id = j.bundle_id
        JOIN bundle_members bm ON bm.bundle_id = b.id
        JOIN normalized_signals n ON n.id = bm.signal_id
        JOIN raw_signals r ON r.id = n.raw_id
        WHERE b.bundle_type = 'single'
          AND r.source_id IN ({placeholders})
          AND j.create_time >= ? AND j.create_time < ?
        GROUP BY r.source_id
        """,
        (*content_source_ids, start_iso, end_iso),
    ).fetchall()
    return {int(row["source_id"]): int(row["jobs"] or 0) for row in rows}


def _select_content_candidates(
    candidate_ids: set[int],
    records: dict[int, dict[str, Any]],
    *,
    source_limits: dict[int, int],
    used_by_source: dict[int, int],
    limit: int,
    sort_key,
) -> list[int]:
    """Pick content singles round-robin across sources, honoring per-source caps.

    Every source with candidates gets a turn before any source gets a second,
    so a bursty feed cannot take another source's daily slots. Per-source caps
    remain hard ceilings; their sum can exceed the global limit to leave burst
    headroom without starving slower/deeper sources.
    """
    groups: dict[int | None, list[int]] = {}
    for sid in candidate_ids:
        record = records[sid]
        source_id = int(record["source_id"]) if record.get("source_id") is not None else None
        if source_id in source_limits and used_by_source.get(source_id, 0) >= source_limits[source_id]:
            continue
        groups.setdefault(source_id, []).append(sid)
    for group in groups.values():
        group.sort(key=sort_key)

    picked: list[int] = []
    used = {
        source_id: used_by_source.get(source_id, 0) if source_id is not None else 0
        for source_id in groups
    }
    while len(picked) < limit and groups:
        ordered_sources = sorted(groups, key=lambda src: sort_key(groups[src][0]))
        progressed = False
        for source_id in ordered_sources:
            if len(picked) >= limit:
                break
            group = groups.get(source_id)
            if not group:
                continue
            if source_id is not None and source_id in source_limits:
                if used[source_id] >= source_limits[source_id]:
                    del groups[source_id]
                    continue
            picked.append(group.pop(0))
            if source_id is not None:
                used[source_id] = used[source_id] + 1
            progressed = True
            if not group:
                del groups[source_id]
        if not progressed:
            break
    return picked


def _single_bundle_eligible(record: dict[str, Any], route: str = "demand") -> bool:
    """Content-route signals bypass E grade; demand keeps E3/E2+commercial gate."""
    if str(route or "demand").strip().lower() == "content":
        return True
    grade = grade_number(str(record.get("e_grade") or "E0"))
    if grade >= 3:
        return True
    if grade == 2:
        return _has_commercial_tag(record)
    return False


def _create_bundle_and_job(
    conn,
    *,
    settings: Any,
    clock: Clock,
    bundle_type: str,
    bundle_key: str,
    cluster_key: str | None,
    input_hash: str,
    members: list[dict[str, Any]],
    author_count: int,
    source_count: int,
    max_e_grade: str,
    priority_key: int,
    task_type: str,
    dry_run: bool,
    stats: BuildStats,
    supersede_ids: list[int] | None = None,
) -> tuple[int | None, int | None]:
    times = [_member_time(m) for m in members]
    valid_times = [t for t in times if t]
    window_start = min(valid_times) if valid_times else clock.now_iso()
    window_end = max(valid_times) if valid_times else clock.now_iso()
    if dry_run:
        return None, None
    with transaction(conn):
        if supersede_ids:
            stats.superseded += bundles_repo.supersede_bundles(conn, supersede_ids)
            jobs_repo.cancel_pending_for_bundles(
                conn,
                supersede_ids,
                finished_at=clock.now_iso(),
                reason="bundle_superseded",
            )
        bundle_id = bundles_repo.insert_bundle(
            conn,
            bundle_key=bundle_key,
            bundle_type=bundle_type,
            cluster_key=cluster_key,
            algorithm_version=BUNDLE_ALGORITHM_VERSION,
            input_hash=input_hash,
            window_start=window_start,
            window_end=window_end,
            member_ids=[int(m["id"]) for m in members],
            author_count=author_count,
            source_count=source_count,
            max_e_grade=max_e_grade,
            priority_key=priority_key,
            create_time=clock.now_iso(),
        )
        job_id = jobs_repo.create_job(
            conn,
            bundle_id=bundle_id,
            prompt_version=settings.prompt_version,
            schema_version=settings.schema_version,
            model_name=settings.model_name,
            input_hash=input_hash,
            task_type=task_type,
            priority_key=priority_key,
            create_time=clock.now_iso(),
        )
        stats.jobs_created += 1
    return bundle_id, job_id


def _mark_backlog(conn, *, job_ids: list[int], bundle_ids: list[int], limit: int) -> None:
    """Move excess bundles and their jobs out of pending."""
    if not job_ids and not bundle_ids:
        return
    with transaction(conn):
        for start in range(0, len(job_ids), 500):
            chunk = job_ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            conn.execute(
                f"""
                UPDATE analysis_jobs
                SET status = 'backlog', last_error = ?
                WHERE id IN ({placeholders})
                """,
                (f"backlogged: max_jobs_per_build={limit}", *chunk),
            )
        for start in range(0, len(bundle_ids), 500):
            chunk = bundle_ids[start : start + 500]
            placeholders = ",".join("?" for _ in chunk)
            conn.execute(
                f"UPDATE signal_bundles SET status = 'backlog' WHERE id IN ({placeholders})",
                tuple(chunk),
            )


def _enforce_job_budget(
    conn,
    created_jobs: list[tuple[int, int, int]],
    *,
    settings: Any,
    stats: BuildStats,
) -> None:
    limit = int(getattr(settings, "max_jobs_per_build", 120))
    if limit < 0:
        limit = 0
    actual = len(created_jobs)
    if actual <= limit:
        return
    ordered = sorted(created_jobs, key=lambda item: (-item[2], item[0]))
    kept = ordered[:limit]
    dropped = ordered[limit:]
    dropped_job_ids = [item[0] for item in dropped]
    dropped_bundle_ids = [item[1] for item in dropped]
    _mark_backlog(conn, job_ids=dropped_job_ids, bundle_ids=dropped_bundle_ids, limit=limit)
    stats.jobs_backlogged += len(dropped)
    logger = get_logger()
    logger.warning(
        "bundle_jobs_backlogged",
        jobs_created=actual,
        jobs_kept=len(kept),
        jobs_backlogged=len(dropped),
        max_jobs_per_build=limit,
    )


def build_bundles(
    conn,
    *,
    clock: Clock,
    settings: Any,
    window: str | int = "14d",
    min_members: int = 2,
    dry_run: bool = False,
) -> BuildStats:
    window_days = parse_window_days(window)
    if min_members < 1:
        raise ConfigError("min_members must be >= 1")
    stats = BuildStats(dry_run=dry_run)
    accepted = rules_repo.accepted_signals_with_rules(conn)
    stats.candidates = len(accepted)
    if not accepted:
        return stats
    dry_run_pairs: list[tuple[int, int]] | None = None
    if not dry_run:
        metric = run_similarity(conn, clock, window_days=window_days, algorithm_version="sim-v1")
        del metric
    else:
        _, filtered = similarity_candidate_pairs(conn, window_days=window_days)
        dry_run_pairs = [(p.from_signal_id, p.to_signal_id) for p, _ in filtered]
    records: dict[int, dict[str, Any]] = {}
    fast_ids: set[int] = set()
    fast_content_ids: set[int] = set()
    content_pending_ids: set[int] = set()
    source_routes = _source_route_map(conn)
    for record in accepted:
        sid = int(record["id"])
        records[sid] = record
        source_id = record.get("source_id")
        route = source_routes.get(int(source_id), "demand") if source_id is not None else "demand"
        e_fast = _single_bundle_eligible(record, "demand")
        if _single_bundle_eligible(record, route):
            if route == "content":
                if e_fast:
                    fast_ids.add(sid)
                    fast_content_ids.add(sid)
                else:
                    # Content signals stay in the cluster pool first so mixed-route
                    # clusters keep their existing behavior; unclustered ones fall
                    # back to single bundles below.
                    content_pending_ids.add(sid)
            else:
                fast_ids.add(sid)

    now = clock.now()
    created_jobs: list[tuple[int, int, int]] = []

    def create_single(record: dict[str, Any]) -> bool:
        sid = int(record["id"])
        bundle_key = _sha256(f"single|{BUNDLE_ALGORITHM_VERSION}|{sid}")
        existing = bundles_repo.get_bundle_by_key(conn, bundle_key)
        if existing is not None:
            return False
        times = _parse_ts(_member_time(record))
        days_since = max(0, (now - times).days) if times else 0
        e_grade = str(record.get("e_grade") or "E0")
        pkey = compute_priority_key(e_grade, "single", 1, days_since)
        input_hash = _bundle_input_hash("single", [record])
        if not dry_run:
            bundle_id, job_id = _create_bundle_and_job(
                conn,
                settings=settings,
                clock=clock,
                bundle_type="single",
                bundle_key=bundle_key,
                cluster_key=None,
                input_hash=input_hash,
                members=[record],
                author_count=1,
                source_count=1,
                max_e_grade=e_grade,
                priority_key=pkey,
                task_type="full",
                dry_run=False,
                stats=stats,
            )
            if bundle_id is not None and job_id is not None:
                created_jobs.append((job_id, bundle_id, pkey))
        stats.singles_created += 1
        return True

    # Fast-track demand single-signal bundles.
    for sid in sorted(fast_ids - fast_content_ids):
        create_single(records[sid])

    # Cluster graph from persisted similar relations between non-fast accepted signals.
    relevant = {sid: rec for sid, rec in records.items() if sid not in fast_ids}
    parent = {sid: sid for sid in relevant}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    if dry_run_pairs is not None:
        relation_pairs = dry_run_pairs
    else:
        relation_pairs = [
            (int(row["from_signal_id"]), int(row["to_signal_id"]))
            for row in conn.execute(
                """
                SELECT from_signal_id, to_signal_id FROM signal_relations
                WHERE rel_type IN ('similar_to','same_topic_candidate')
                ORDER BY id
                """
            ).fetchall()
        ]
    for a, b in relation_pairs:
        if a not in relevant or b not in relevant:
            continue
        rec_a, rec_b = relevant[a], relevant[b]
        cats_a = set(rec_a.get("categories") or [])
        cats_b = set(rec_b.get("categories") or [])
        if not (cats_a & cats_b):
            continue
        ta = _parse_ts(_member_time(rec_a))
        tb = _parse_ts(_member_time(rec_b))
        if ta is not None and tb is not None and abs((ta - tb).total_seconds()) > window_days * 86400:
            continue
        union(a, b)

    # Same-page review clustering: all reviews of one product page (for example,
    # reviews of one App Store app) belong to the same product context even when
    # they are short, hit different category buckets, and are textually dissimilar.
    by_url: dict[str, list[int]] = {}
    for sid, rec in relevant.items():
        if str(rec.get("content_type") or "") != "review":
            continue
        source_url = str(rec.get("source_url") or "").strip()
        if source_url:
            by_url.setdefault(source_url, []).append(sid)
    for member_ids in by_url.values():
        if len(member_ids) < 2:
            continue
        ordered_ids = sorted(member_ids)
        anchor = ordered_ids[0]
        for sid in ordered_ids[1:]:
            union(anchor, sid)

    groups: dict[int, list[int]] = {}
    for sid in sorted(relevant):
        groups.setdefault(find(sid), []).append(sid)

    clustered_ids: set[int] = set()
    for root in sorted(groups):
        member_ids = sorted(groups[root])
        if len(member_ids) < 2:
            continue
        members = [relevant[sid] for sid in member_ids]
        authors = {_author_identity(m) for m in members}
        sources = {int(m["source_id"]) for m in members if m.get("source_id") is not None}
        author_count = len(authors)
        source_count = len(sources)
        if len(member_ids) < min_members and author_count < 2:
            continue
        clustered_ids.update(member_ids)
        cluster_key = _cluster_key(members)
        bundle_key = _sha256(
            f"cluster|{BUNDLE_ALGORITHM_VERSION}|" + ",".join(str(sid) for sid in member_ids)
        )
        existing_same = bundles_repo.get_bundle_by_key(conn, bundle_key)
        if existing_same is not None:
            continue
        overlapping = {
            int(b["id"]): b
            for b in bundles_repo.active_overlapping_bundles(conn, member_ids)
        }
        active_same = bundles_repo.active_bundle_for_cluster(conn, cluster_key)
        if active_same is not None:
            overlapping[int(active_same["id"])] = active_same
        old_member_ids: set[int] = set()
        for old_bundle in overlapping.values():
            old_member_ids.update(bundles_repo.get_members(conn, int(old_bundle["id"])))
        new_member_ids = set(member_ids) - old_member_ids
        if overlapping and not new_member_ids and len(overlapping) == 1:
            # The candidate is only a subset of the single active cluster; keep
            # the existing active bundle instead of rebuilding and re-analyzing.
            continue
        task_type = "full"
        supersede = bool(overlapping)
        supersede_ids = sorted(overlapping)
        if overlapping:
            new_member_count = len(new_member_ids)
            task_type = "incremental" if new_member_count < 3 else "full"
        max_grade = "E0"
        for member in members:
            grade = str(member.get("e_grade") or "E0")
            if grade_number(grade) > grade_number(max_grade):
                max_grade = grade
        times = [_parse_ts(_member_time(m)) for m in members]
        valid_times = [t for t in times if t is not None]
        latest = max(valid_times) if valid_times else now
        days_since = max(0, (now - latest).days)
        pkey = compute_priority_key(max_grade, "cluster", author_count, days_since)
        input_hash = _bundle_input_hash("cluster", members)
        if not dry_run:
            bundle_id, job_id = _create_bundle_and_job(
                conn,
                settings=settings,
                clock=clock,
                bundle_type="cluster",
                bundle_key=bundle_key,
                cluster_key=cluster_key,
                input_hash=input_hash,
                members=members,
                author_count=author_count,
                source_count=source_count,
                max_e_grade=max_grade,
                priority_key=pkey,
                task_type=task_type,
                dry_run=False,
                stats=stats,
                supersede_ids=supersede_ids,
            )
            if bundle_id is not None and job_id is not None:
                created_jobs.append((job_id, bundle_id, pkey))
            stats.clusters_created += 1
        else:
            stats.clusters_created += 1
            stats.jobs_created += 1
            if supersede:
                stats.superseded += len(supersede_ids)

    # Content-route singles bypass the E gate. Pick them round-robin across
    # sources under per-source burst caps so a large feed cannot flood the model
    # queue or starve slower/deeper sources.
    content_single_ids = fast_content_ids | (content_pending_ids - clustered_ids)
    if content_single_ids:
        window = budget_window(
            clock.now(), str(getattr(settings, "display_tz", "Asia/Shanghai") or "Asia/Shanghai")
        )
        day_end_iso = to_iso(window.day_start + timedelta(days=1))
        content_jobs_by_source = _content_single_jobs_by_source_between(
            conn, source_routes, window.day_start_iso, day_end_iso
        )
        content_jobs_today = sum(content_jobs_by_source.values())
        content_limit = int(getattr(settings, "content_daily_job_limit", 20))
        content_source_limits = sources_repo.content_daily_limits(conn)
        remaining_content_jobs = max(0, content_limit - content_jobs_today)
        if remaining_content_jobs > 0:
            existing_single_ids = {
                int(row[0])
                for row in conn.execute(
                    """
                    SELECT bm.signal_id
                    FROM signal_bundles b
                    JOIN bundle_members bm ON bm.bundle_id = b.id
                    WHERE b.bundle_type = 'single'
                    """
                ).fetchall()
            }
            selectable = content_single_ids - existing_single_ids

            def content_single_key(sid: int) -> tuple[int, int]:
                record = records[sid]
                times = _parse_ts(_member_time(record))
                days_since = max(0, (now - times).days) if times else 0
                pkey = compute_priority_key(
                    str(record.get("e_grade") or "E0"), "single", 1, days_since
                )
                return (-pkey, sid)

            candidates = _select_content_candidates(
                selectable,
                records,
                source_limits=content_source_limits,
                used_by_source=content_jobs_by_source,
                limit=remaining_content_jobs,
                sort_key=content_single_key,
            )
            for sid in candidates:
                create_single(records[sid])

    if not dry_run:
        _enforce_job_budget(conn, created_jobs, settings=settings, stats=stats)
    return stats


def record_bundle_feedback(
    conn,
    clock: Clock,
    *,
    bundle_id: int,
    label: str,
    note: str | None = None,
    dry_run: bool = False,
) -> int | None:
    if not label.strip():
        raise BusinessError("feedback label is required")
    bundle = bundles_repo.get_bundle(conn, int(bundle_id))
    if bundle is None:
        raise BusinessError(f"bundle not found: {bundle_id}")
    if dry_run:
        return None
    return feedback_repo.insert_feedback(
        conn,
        target_type="bundle",
        target_id=str(bundle_id),
        label=label.strip(),
        note=note,
        create_time=clock.now_iso(),
    )


def record_bundle_merge(
    conn,
    clock: Clock,
    *,
    into_bundle_id: int,
    from_bundle_ids: list[int],
    note: str | None = None,
    dry_run: bool = False,
) -> int | None:
    if not from_bundle_ids:
        raise BusinessError("--from is required at least once")
    for bid in [into_bundle_id, *from_bundle_ids]:
        if bundles_repo.get_bundle(conn, int(bid)) is None:
            raise BusinessError(f"bundle not found: {bid}")
    if dry_run:
        return None
    return feedback_repo.insert_feedback(
        conn,
        target_type="bundle",
        target_id=str(into_bundle_id),
        label="merge",
        note=json.dumps({"from": from_bundle_ids, "note": note}, ensure_ascii=False),
        create_time=clock.now_iso(),
    )


def record_bundle_split(
    conn,
    clock: Clock,
    *,
    bundle_id: int,
    signal_id: int,
    note: str | None = None,
    dry_run: bool = False,
) -> int | None:
    bundle = bundles_repo.get_bundle(conn, int(bundle_id))
    if bundle is None:
        raise BusinessError(f"bundle not found: {bundle_id}")
    if signal_id not in bundles_repo.get_members(conn, int(bundle_id)):
        raise BusinessError(f"signal {signal_id} is not a member of bundle {bundle_id}")
    if dry_run:
        return None
    return feedback_repo.insert_feedback(
        conn,
        target_type="bundle",
        target_id=str(bundle_id),
        label="split",
        note=json.dumps({"signal_id": signal_id, "note": note}, ensure_ascii=False),
        create_time=clock.now_iso(),
    )
