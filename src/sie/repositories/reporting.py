"""Read-only aggregate queries used by reporting and health modules."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..clock import parse_iso


def source_quality_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    sources = conn.execute("SELECT id, source_key, display_name FROM sources ORDER BY source_key").fetchall()
    result: list[dict[str, Any]] = []
    for source in sources:
        sid = int(source["id"])
        runs = conn.execute(
            """
            SELECT COUNT(*) AS runs,
                   SUM(CASE WHEN status='ok' THEN 1 ELSE 0 END) AS ok_runs,
                   SUM(CASE WHEN status='partial' THEN 1 ELSE 0 END) AS partial_runs,
                   SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed_runs,
                   COALESCE(SUM(fetched),0) AS fetched,
                   COALESCE(SUM(inserted),0) AS inserted,
                   COALESCE(SUM(duplicate),0) AS duplicate,
                   COALESCE(SUM(error_count),0) AS error_count
            FROM source_runs WHERE source_id = ?
            """,
            (sid,),
        ).fetchone()
        grades = {g: 0 for g in ("E0", "E1", "E2", "E3")}
        grade_rows = conn.execute(
            """
            SELECT p.e_grade, COUNT(DISTINCT n.id) AS n
            FROM normalized_signals n
            JOIN raw_signals r ON r.id = n.raw_id
            JOIN processing_results p ON p.signal_id = n.id
            WHERE r.source_id = ?
              AND p.filter_status = 'accepted'
              AND p.id = (SELECT MAX(p2.id) FROM processing_results p2 WHERE p2.signal_id = n.id)
            GROUP BY p.e_grade
            """,
            (sid,),
        ).fetchall()
        for row in grade_rows:
            if row["e_grade"] in grades:
                grades[row["e_grade"]] = int(row["n"] or 0)
        accepted = sum(grades.values())
        commercial = sum(grades[g] for g in ("E1", "E2", "E3"))
        e2_plus = grades["E2"] + grades["E3"]
        total_runs = int(runs["runs"] or 0)
        ok_runs = int(runs["ok_runs"] or 0)
        result.append(
            {
                "source_id": sid,
                "source_key": source["source_key"],
                "display_name": source["display_name"],
                "runs": total_runs,
                "ok_runs": ok_runs,
                "partial_runs": int(runs["partial_runs"] or 0),
                "failed_runs": int(runs["failed_runs"] or 0),
                "success_rate": round(ok_runs / total_runs, 4) if total_runs else 0.0,
                "fetched": int(runs["fetched"] or 0),
                "inserted": int(runs["inserted"] or 0),
                "duplicate": int(runs["duplicate"] or 0),
                "error_count": int(runs["error_count"] or 0),
                "accepted_signals": accepted,
                "grade_distribution": grades,
                "effective_commercial_ratio": round(commercial / accepted, 4) if accepted else 0.0,
                "e2_plus_ratio": round(e2_plus / accepted, 4) if accepted else 0.0,
            }
        )
    return result


def daily_counts(conn: sqlite3.Connection, since_iso: str) -> dict[str, int]:
    def count(table: str, column: str) -> int:
        return int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} >= ?", (since_iso,)).fetchone()[0])

    return {
        "raw_signals": count("raw_signals", "fetched_at"),
        "normalized_signals": count("normalized_signals", "create_time"),
        "processing_results": int(
            conn.execute(
                "SELECT COUNT(DISTINCT signal_id) FROM processing_results WHERE processed_at >= ?",
                (since_iso,),
            ).fetchone()[0]
        ),
        "signal_bundles": count("signal_bundles", "create_time"),
        "analyses": count("analyses", "create_time"),
        "pending_jobs": int(conn.execute("SELECT COUNT(*) FROM analysis_jobs WHERE status='pending'").fetchone()[0]),
    }


def usage_summary_between(conn: sqlite3.Connection, start_iso: str, end_iso: str) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT COUNT(*) AS calls,
               COALESCE(SUM(CASE WHEN cache_hit=0 THEN 1 ELSE 0 END),0) AS billable_calls,
               COALESCE(SUM(cache_hit),0) AS cache_hits,
               COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,
               COALESCE(SUM(completion_tokens),0) AS completion_tokens,
               COALESCE(SUM(cost_usd),0.0) AS cost_usd
        FROM ai_usage WHERE create_time >= ? AND create_time < ?
        """,
        (start_iso, end_iso),
    ).fetchone()
    return dict(row)


def operations_summary_between(conn: sqlite3.Connection, start_iso: str, end_iso: str) -> dict[str, int]:
    pending_jobs = int(
        conn.execute("SELECT COUNT(*) FROM analysis_jobs WHERE status = 'pending'").fetchone()[0]
    )
    needs_review = int(
        conn.execute(
            """
            SELECT COUNT(*) FROM analyses
            WHERE review_status = 'needs_review'
              AND create_time >= ? AND create_time < ?
            """,
            (start_iso, end_iso),
        ).fetchone()[0]
    )
    return {"pending_jobs": pending_jobs, "needs_review": needs_review}


def weekly_candidate_rows(conn: sqlite3.Connection, start_iso: str, end_iso: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT o.id AS opportunity_id, o.title, o.summary, o.buyer_segments_json,
               o.hypothesis, o.opportunity_score, o.scored_dims, o.score_version,
               o.status, o.v_grade, o.problem_statement, o.last_evidence_at,
               a.id AS analysis_id, a.bundle_id, a.output_json, a.create_time AS analysis_time,
               b.bundle_type, b.algorithm_version, b.member_count, b.author_count,
               b.source_count, b.max_e_grade, b.cluster_key, b.priority_key
        FROM analyses a
        JOIN signal_bundles b ON b.id = a.bundle_id
        JOIN opportunity_signals os ON os.signal_id IN (
            SELECT signal_id FROM bundle_members WHERE bundle_id = a.bundle_id
        )
        JOIN opportunities o ON o.id = os.opportunity_id
        WHERE a.review_status = 'verified'
          AND o.status = 'candidate'
          AND a.create_time >= ? AND a.create_time < ?
        ORDER BY o.id, a.create_time DESC, a.id DESC
        """,
        (start_iso, end_iso),
    ).fetchall()
    result: list[dict[str, Any]] = []
    seen: set[int] = set()
    for row in rows:
        opp_id = int(row["opportunity_id"])
        if opp_id in seen:
            continue
        seen.add(opp_id)
        item = dict(row)
        try:
            item["buyer_segments"] = json.loads(item.pop("buyer_segments_json", "[]") or "[]")
        except json.JSONDecodeError:
            item["buyer_segments"] = []
        try:
            item["output"] = json.loads(item["output_json"])
        except (json.JSONDecodeError, TypeError):
            item["output"] = {}
        result.append(item)
    return result
