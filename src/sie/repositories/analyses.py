"""Repository functions for analyses, evidence_items, and ai_usage."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..db import transaction


def find_cached_analysis(
    conn: sqlite3.Connection,
    *,
    input_hash: str,
    prompt_version: str,
    model_name: str,
    task_type: str,
    schema_version: str,
) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT a.* FROM analyses a
        JOIN analysis_jobs j ON j.id = a.job_id
        WHERE a.review_status = 'verified'
          AND a.input_hash = ?
          AND a.prompt_version = ?
          AND a.model_name = ?
          AND a.schema_version = ?
          AND j.task_type = ?
        ORDER BY a.id DESC LIMIT 1
        """,
        (input_hash, prompt_version, model_name, schema_version, task_type),
    ).fetchone()
    return dict(row) if row else None


def insert_analysis(
    conn: sqlite3.Connection,
    *,
    job_id: int,
    bundle_id: int,
    prompt_version: str,
    schema_version: str,
    model_name: str,
    input_hash: str,
    output_json: str,
    analysis_confidence: str | None,
    review_status: str,
    review_reason: str | None,
    create_time: str,
) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO analyses (
              job_id, bundle_id, prompt_version, schema_version, model_name,
              input_hash, output_json, analysis_confidence, review_status,
              review_reason, create_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                bundle_id,
                prompt_version,
                schema_version,
                model_name,
                input_hash,
                output_json,
                analysis_confidence,
                review_status,
                review_reason,
                create_time,
            ),
        )
        if cur.rowcount > 0:
            return int(cur.lastrowid)
        row = conn.execute(
            """
            SELECT id FROM analyses
            WHERE bundle_id = ? AND prompt_version = ? AND schema_version = ?
              AND model_name = ? AND input_hash = ?
            """,
            (bundle_id, prompt_version, schema_version, model_name, input_hash),
        ).fetchone()
        return int(row["id"]) if row else 0


def insert_evidence_items(conn: sqlite3.Connection, analysis_id: int, items: list[dict[str, Any]], verified_at: str) -> int:
    inserted = 0
    with transaction(conn):
        for item in items:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO evidence_items (
                  analysis_id, signal_id, field_path, evidence_type, quote,
                  quote_offset, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    analysis_id,
                    item["signal_id"],
                    item["field_path"],
                    item["evidence_type"],
                    item["quote"],
                    item.get("quote_offset"),
                    verified_at,
                ),
            )
            inserted += 1 if cur.rowcount > 0 else 0
    return inserted


def get_analysis(conn: sqlite3.Connection, analysis_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM analyses WHERE id = ?", (analysis_id,)).fetchone()
    return dict(row) if row else None


def mark_analysis_explainer(conn: sqlite3.Connection, analysis_id: int) -> None:
    """Tag a verified content-only analysis as explainer without schema changes."""
    with transaction(conn):
        conn.execute(
            "UPDATE analyses SET review_reason = 'explainer' WHERE id = ? AND review_status = 'verified'",
            (analysis_id,),
        )


def list_analyses(conn: sqlite3.Connection, review_status: str | None = None) -> list[dict[str, Any]]:
    if review_status:
        rows = conn.execute(
            "SELECT * FROM analyses WHERE review_status = ? ORDER BY id", (review_status,)
        ).fetchall()
    else:
        rows = conn.execute("SELECT * FROM analyses ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def list_evidence_for_analysis(conn: sqlite3.Connection, analysis_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM evidence_items WHERE analysis_id = ? ORDER BY id", (analysis_id,)
    ).fetchall()
    return [dict(row) for row in rows]


def analysis_for_job(conn: sqlite3.Connection, job_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM analyses WHERE job_id = ? ORDER BY id DESC LIMIT 1", (job_id,)).fetchone()
    return dict(row) if row else None


def cache_contains(
    conn: sqlite3.Connection,
    *,
    input_hash: str,
    prompt_version: str,
    model_name: str,
    task_type: str,
    schema_version: str,
) -> bool:
    return (
        find_cached_analysis(
            conn,
            input_hash=input_hash,
            prompt_version=prompt_version,
            model_name=model_name,
            task_type=task_type,
            schema_version=schema_version,
        )
        is not None
    )


def insert_ai_usage(
    conn: sqlite3.Connection,
    *,
    job_id: int | None,
    model_name: str,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cached_tokens: int = 0,
    cost_usd: float = 0.0,
    cache_hit: bool = False,
    http_status: int | None = None,
    latency_ms: int | None = None,
    error_code: str | None = None,
    create_time: str,
) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO ai_usage (
              job_id, model_name, prompt_tokens, completion_tokens, cached_tokens,
              cost_usd, cache_hit, http_status, latency_ms, error_code, create_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job_id,
                model_name,
                prompt_tokens,
                completion_tokens,
                cached_tokens,
                cost_usd,
                1 if cache_hit else 0,
                http_status,
                latency_ms,
                error_code,
                create_time,
            ),
        )
        return int(cur.lastrowid)


def usage_summary(conn: sqlite3.Connection, since_iso: str | None = None) -> dict[str, Any]:
    where = ""
    params: list[Any] = []
    if since_iso:
        where = "WHERE create_time >= ?"
        params.append(since_iso)
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS calls,
               COALESCE(SUM(CASE WHEN cache_hit = 0 THEN 1 ELSE 0 END), 0) AS billable_calls,
               COALESCE(SUM(cache_hit), 0) AS cache_hits,
               COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
               COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
               COALESCE(SUM(cost_usd), 0.0) AS cost_usd
        FROM ai_usage {where}
        """,
        params,
    ).fetchone()
    return dict(row)


def daily_cost_rows(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM v_daily_cost ORDER BY day DESC").fetchall()
    return [dict(row) for row in rows]
