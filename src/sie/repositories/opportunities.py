"""Repository functions for opportunities and verification events."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db import transaction


def _decode_opportunity(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    try:
        data["buyer_segments"] = json.loads(data.pop("buyer_segments_json", "[]") or "[]")
    except json.JSONDecodeError:
        data["buyer_segments"] = []
    return data


def get_opportunity(conn: sqlite3.Connection, opportunity_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM opportunities WHERE id = ?", (opportunity_id,)).fetchone()
    return _decode_opportunity(row)


def get_by_key(conn: sqlite3.Connection, opp_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM opportunities WHERE opp_key = ?", (opp_key,)).fetchone()
    return _decode_opportunity(row)


def list_opportunities(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM opportunities ORDER BY id").fetchall()
    return [_decode_opportunity(row) or {} for row in rows]


def insert_opportunity(
    conn: sqlite3.Connection,
    *,
    opp_key: str,
    title: str,
    summary: str,
    problem_statement: str | None,
    buyer_segments: list[str],
    hypothesis: str | None,
    opportunity_score: int | None,
    scored_dims: int | None,
    score_version: str | None,
    status: str,
    v_grade: str,
    first_seen_at: str,
    last_evidence_at: str | None,
    create_time: str,
    update_time: str,
) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO opportunities (
              opp_key, title, summary, problem_statement, buyer_segments_json,
              hypothesis, opportunity_score, scored_dims, score_version, status,
              v_grade, first_seen_at, last_evidence_at, create_time, update_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                opp_key,
                title,
                summary,
                problem_statement,
                json.dumps(buyer_segments, ensure_ascii=False),
                hypothesis,
                opportunity_score,
                scored_dims,
                score_version,
                status,
                v_grade,
                first_seen_at,
                last_evidence_at,
                create_time,
                update_time,
            ),
        )
        return int(cur.lastrowid)


def update_opportunity_score(
    conn: sqlite3.Connection,
    opportunity_id: int,
    *,
    opportunity_score: int,
    scored_dims: int,
    score_version: str,
    update_time: str,
    summary: str | None = None,
    buyer_segments: list[str] | None = None,
) -> None:
    with transaction(conn):
        if summary is not None and buyer_segments is not None:
            conn.execute(
                """
                UPDATE opportunities
                SET opportunity_score = ?, scored_dims = ?, score_version = ?,
                    summary = ?, buyer_segments_json = ?, update_time = ?
                WHERE id = ?
                """,
                (
                    opportunity_score,
                    scored_dims,
                    score_version,
                    summary,
                    json.dumps(buyer_segments, ensure_ascii=False),
                    update_time,
                    opportunity_id,
                ),
            )
        else:
            conn.execute(
                """
                UPDATE opportunities
                SET opportunity_score = ?, scored_dims = ?, score_version = ?, update_time = ?
                WHERE id = ?
                """,
                (opportunity_score, scored_dims, score_version, update_time, opportunity_id),
            )


def touch_last_evidence(conn: sqlite3.Connection, opportunity_id: int, evidence_at: str, update_time: str) -> None:
    with transaction(conn):
        conn.execute(
            """
            UPDATE opportunities
            SET last_evidence_at = CASE
                  WHEN last_evidence_at IS NULL OR last_evidence_at < ? THEN ?
                  ELSE last_evidence_at END,
                update_time = ?
            WHERE id = ?
            """,
            (evidence_at, evidence_at, update_time, opportunity_id),
        )


def attach_signal(conn: sqlite3.Connection, opportunity_id: int, signal_id: int, analysis_id: int | None) -> None:
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO opportunity_signals (opportunity_id, signal_id, analysis_id)
            VALUES (?, ?, ?)
            ON CONFLICT(opportunity_id, signal_id)
            DO UPDATE SET analysis_id = COALESCE(excluded.analysis_id, opportunity_signals.analysis_id)
            """,
            (opportunity_id, signal_id, analysis_id),
        )


def signal_ids_for_opportunity(conn: sqlite3.Connection, opportunity_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT signal_id FROM opportunity_signals WHERE opportunity_id = ? ORDER BY signal_id",
        (opportunity_id,),
    ).fetchall()
    return [int(row["signal_id"]) for row in rows]


def insert_event(
    conn: sqlite3.Connection,
    *,
    opportunity_id: int,
    event_type: str,
    from_status: str | None,
    to_status: str | None,
    v_before: str | None,
    v_after: str | None,
    amount_value: float | None,
    amount_currency: str | None,
    payload: dict[str, Any],
    operator: str,
    occurred_at: str,
    create_time: str,
) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO opportunity_events (
              opportunity_id, event_type, from_status, to_status, v_before, v_after,
              amount_value, amount_currency, payload_json, operator, occurred_at, create_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                opportunity_id,
                event_type,
                from_status,
                to_status,
                v_before,
                v_after,
                amount_value,
                amount_currency,
                json.dumps(payload, ensure_ascii=False),
                operator,
                occurred_at,
                create_time,
            ),
        )
        return int(cur.lastrowid)


def update_after_event(
    conn: sqlite3.Connection,
    opportunity_id: int,
    *,
    status: str,
    v_grade: str,
    update_time: str,
) -> None:
    with transaction(conn):
        conn.execute(
            "UPDATE opportunities SET status = ?, v_grade = ?, update_time = ? WHERE id = ?",
            (status, v_grade, update_time, opportunity_id),
        )


def mark_merged(
    conn: sqlite3.Connection,
    opportunity_id: int,
    *,
    parent_id: int,
    update_time: str,
) -> None:
    with transaction(conn):
        conn.execute(
            """
            UPDATE opportunities
            SET status = 'merged', parent_id = ?, update_time = ?
            WHERE id = ?
            """,
            (parent_id, update_time, opportunity_id),
        )


def copy_signal_links(
    conn: sqlite3.Connection,
    *,
    from_opportunity_id: int,
    to_opportunity_id: int,
) -> int:
    rows = conn.execute(
        "SELECT signal_id, analysis_id FROM opportunity_signals WHERE opportunity_id = ?",
        (from_opportunity_id,),
    ).fetchall()
    with transaction(conn):
        copied = 0
        for row in rows:
            cur = conn.execute(
                """
                INSERT INTO opportunity_signals (opportunity_id, signal_id, analysis_id)
                VALUES (?, ?, ?)
                ON CONFLICT(opportunity_id, signal_id)
                DO UPDATE SET analysis_id = COALESCE(excluded.analysis_id, opportunity_signals.analysis_id)
                """,
                (to_opportunity_id, int(row["signal_id"]), row["analysis_id"]),
            )
            if cur.rowcount > 0:
                copied += 1
        return copied


def list_events(conn: sqlite3.Connection, opportunity_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM opportunity_events WHERE opportunity_id = ? ORDER BY id",
        (opportunity_id,),
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item.pop("payload_json", "{}") or "{}")
        except json.JSONDecodeError:
            item["payload"] = {}
        result.append(item)
    return result
