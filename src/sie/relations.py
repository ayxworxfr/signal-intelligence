"""Exact duplicate relations and approximate similarity relation persistence."""

from __future__ import annotations

from dataclasses import dataclass

from .clock import Clock
from .repositories import relations as relations_repo
from .repositories import rules as rules_repo
from .repositories import signals as signals_repo
from .similarity import (
    SIMILARITY_THRESHOLD,
    SIMILARITY_VERSION,
    WINDOW_DAYS,
    find_similar_pairs,
    make_doc,
)

EXACT_ALGORITHM_VERSION = "exact-v1"


@dataclass
class RelationStats:
    scanned: int = 0
    created: int = 0
    skipped: int = 0


def exact_dedup_signal(conn, signal_id: int, clock: Clock) -> bool:
    row = conn.execute(
        "SELECT content_hash FROM normalized_signals WHERE id = ?", (signal_id,)
    ).fetchone()
    if row is None:
        return False
    earlier = signals_repo.find_earlier_by_hash(conn, row["content_hash"], signal_id)
    if earlier is None:
        return False
    return relations_repo.insert_relation(
        conn,
        from_signal_id=earlier,
        to_signal_id=signal_id,
        rel_type="duplicate_of",
        score=1.0,
        algorithm_version=EXACT_ALGORITHM_VERSION,
        create_time=clock.now_iso(),
    )


def run_exact_dedup(conn, clock: Clock, *, dry_run: bool = False) -> RelationStats:
    stats = RelationStats()
    rows = conn.execute(
        "SELECT id, content_hash FROM normalized_signals ORDER BY id"
    ).fetchall()
    earliest_by_hash: dict[str, int] = {}
    for row in rows:
        stats.scanned += 1
        signal_id = int(row["id"])
        digest = row["content_hash"]
        earliest = earliest_by_hash.get(digest)
        if earliest is None:
            earliest_by_hash[digest] = signal_id
            continue
        if dry_run:
            continue
        if relations_repo.insert_relation(
            conn,
            from_signal_id=earliest,
            to_signal_id=signal_id,
            rel_type="duplicate_of",
            score=1.0,
            algorithm_version=EXACT_ALGORITHM_VERSION,
            create_time=clock.now_iso(),
        ):
            stats.created += 1
        else:
            stats.skipped += 1
    return stats


def similarity_candidate_pairs(
    conn,
    *,
    threshold: float = SIMILARITY_THRESHOLD,
    window_days: int = WINDOW_DAYS,
):
    accepted = rules_repo.accepted_signals_with_rules(conn)
    docs = [make_doc(record) for record in accepted]
    source_by_id = {int(record["id"]): int(record["source_id"]) for record in accepted}
    hash_by_id = {int(record["id"]): record["content_hash"] for record in accepted}
    pairs = find_similar_pairs(docs, threshold=threshold, window_days=window_days)
    filtered = []
    for pair in pairs:
        both = (pair.from_signal_id, pair.to_signal_id)
        if hash_by_id.get(both[0]) == hash_by_id.get(both[1]):
            continue
        if relations_repo.has_relation(conn, *both, rel_types=("duplicate_of",)):
            continue
        filtered.append((pair, source_by_id))
    return accepted, filtered


def run_similarity(
    conn,
    clock: Clock,
    *,
    threshold: float = SIMILARITY_THRESHOLD,
    window_days: int = WINDOW_DAYS,
    algorithm_version: str = SIMILARITY_VERSION,
    dry_run: bool = False,
) -> RelationStats:
    accepted, filtered = similarity_candidate_pairs(conn, threshold=threshold, window_days=window_days)
    stats = RelationStats(scanned=len(accepted))
    for pair, source_by_id in filtered:
        both = (pair.from_signal_id, pair.to_signal_id)
        rel_type = (
            "similar_to"
            if source_by_id.get(both[0]) == source_by_id.get(both[1])
            else "same_topic_candidate"
        )
        if dry_run:
            continue
        if relations_repo.insert_relation(
            conn,
            from_signal_id=both[0],
            to_signal_id=both[1],
            rel_type=rel_type,
            score=round(pair.score, 6),
            algorithm_version=algorithm_version,
            create_time=clock.now_iso(),
        ):
            stats.created += 1
        else:
            stats.skipped += 1
    return stats


# Intuitive alias for callers.
compute_similar_relations = run_similarity
run_approximate_relations = run_similarity
