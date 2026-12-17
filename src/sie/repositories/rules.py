"""Repository functions for processing results and tags."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..db import transaction


def insert_processing(
    conn: sqlite3.Connection,
    *,
    signal_id: int,
    filter_status: str,
    filter_reason: str | None,
    categories: list[str],
    e_grade: str,
    e_grade_reason: str,
    filter_rule_version: str,
    tag_rule_version: str,
    classification_version: str,
    processed_at: str,
    tags: list[dict[str, Any]],
) -> int | None:
    with transaction(conn):
        conn.execute(
            """
            INSERT INTO processing_results (
              signal_id, filter_status, filter_reason, category_json, e_grade,
              e_grade_reason, filter_rule_version, tag_rule_version,
              classification_version, processed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(signal_id, filter_rule_version, tag_rule_version) DO UPDATE SET
              filter_status = excluded.filter_status,
              filter_reason = excluded.filter_reason,
              category_json = excluded.category_json,
              e_grade = excluded.e_grade,
              e_grade_reason = excluded.e_grade_reason,
              classification_version = excluded.classification_version,
              processed_at = excluded.processed_at
            """,
            (
                signal_id,
                filter_status,
                filter_reason,
                json.dumps(sorted(set(categories)), ensure_ascii=False),
                e_grade,
                e_grade_reason,
                filter_rule_version,
                tag_rule_version,
                classification_version,
                processed_at,
            ),
        )
        row = conn.execute(
            """
            SELECT id FROM processing_results
            WHERE signal_id = ? AND filter_rule_version = ? AND tag_rule_version = ?
            """,
            (signal_id, filter_rule_version, tag_rule_version),
        ).fetchone()
        if row is None:
            return None
        processing_id = int(row["id"])
        conn.execute("DELETE FROM signal_tags WHERE processing_id = ?", (processing_id,))
        for tag in tags:
            conn.execute(
                """
                INSERT OR IGNORE INTO signal_tags (
                  processing_id, tag, value, rule_id, evidence_offset, evidence_quote
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    processing_id,
                    tag["tag"],
                    tag["value"],
                    tag["rule_id"],
                    tag.get("evidence_offset"),
                    tag.get("evidence_quote"),
                ),
            )
        return processing_id


def list_processing(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute("SELECT * FROM processing_results ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def get_latest_processing(conn: sqlite3.Connection, signal_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM processing_results WHERE signal_id = ? ORDER BY id DESC LIMIT 1",
        (signal_id,),
    ).fetchone()
    if row is None:
        return None
    data = dict(row)
    data["categories"] = _decode_categories(data.pop("category_json", "[]"))
    return data


def get_tags(conn: sqlite3.Connection, processing_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM signal_tags WHERE processing_id = ? ORDER BY tag", (processing_id,)
    ).fetchall()
    return [dict(row) for row in rows]


def _decode_categories(raw: str | None) -> list[str]:
    try:
        value = json.loads(raw or "[]")
    except json.JSONDecodeError:
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def processed_signal_ids(
    conn: sqlite3.Connection,
    filter_rule_version: str,
    tag_rule_version: str,
    classification_version: str,
) -> set[int]:
    rows = conn.execute(
        """
        SELECT signal_id FROM processing_results
        WHERE filter_rule_version = ? AND tag_rule_version = ? AND classification_version = ?
        """,
        (filter_rule_version, tag_rule_version, classification_version),
    ).fetchall()
    return {int(row["signal_id"]) for row in rows}


def accepted_signals_with_rules(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT n.*, p.id AS processing_id, p.filter_status, p.category_json,
               p.e_grade, p.e_grade_reason, r.source_id, s.source_key,
               EXISTS (
                 SELECT 1 FROM signal_tags st
                 WHERE st.processing_id = p.id
                   AND st.tag = 'purchase_intent'
                   AND st.value = 'true'
               ) AS purchase_intent,
               EXISTS (
                 SELECT 1 FROM signal_tags st
                 WHERE st.processing_id = p.id
                   AND st.tag IN (
                     'purchase_intent', 'spending_signal',
                     'budget_evidence', 'supplier_seeking'
                   )
                   AND st.value = 'true'
               ) AS has_commercial_tag
        FROM normalized_signals n
        JOIN processing_results p ON p.signal_id = n.id
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        WHERE p.filter_status = 'accepted'
          AND p.id = (
            SELECT MAX(p2.id) FROM processing_results p2 WHERE p2.signal_id = n.id
          )
          AND NOT EXISTS (
            SELECT 1 FROM excluded_signals ex WHERE ex.signal_id = n.id
          )
        ORDER BY n.id
        """
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["categories"] = _decode_categories(item.get("category_json"))
        result.append(item)
    return result
