"""Repository functions for signal bundles and members."""

from __future__ import annotations

import sqlite3
from typing import Any

from ..db import transaction


def get_bundle_by_key(conn: sqlite3.Connection, bundle_key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM signal_bundles WHERE bundle_key = ?", (bundle_key,)).fetchone()
    return dict(row) if row else None


def get_bundle(conn: sqlite3.Connection, bundle_id: int) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM signal_bundles WHERE id = ?", (bundle_id,)).fetchone()
    return dict(row) if row else None


def is_content_only_single_bundle(conn: sqlite3.Connection, bundle_id: int) -> bool:
    """Whether bundle is a single-signal bundle whose member source route is content."""
    row = conn.execute(
        """
        SELECT b.bundle_type,
               EXISTS (
                 SELECT 1 FROM bundle_members bm
                 JOIN normalized_signals n ON n.id = bm.signal_id
                 JOIN raw_signals r ON r.id = n.raw_id
                 JOIN sources s ON s.id = r.source_id
                 WHERE bm.bundle_id = b.id
                   AND COALESCE(json_extract(s.config_json, '$.route'), 'demand') <> 'content'
               ) AS has_non_content
        FROM signal_bundles b
        WHERE b.id = ?
        """,
        (int(bundle_id),),
    ).fetchone()
    return bool(row) and row["bundle_type"] == "single" and not bool(row["has_non_content"])


def active_bundle_for_cluster(conn: sqlite3.Connection, cluster_key: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT * FROM signal_bundles WHERE cluster_key = ? AND status = 'active' LIMIT 1",
        (cluster_key,),
    ).fetchone()
    return dict(row) if row else None


def active_overlapping_bundles(
    conn: sqlite3.Connection, member_ids: list[int]
) -> list[dict[str, Any]]:
    """Find active cluster bundles substantially overlapped by a candidate cluster."""
    ids = sorted({int(sid) for sid in member_ids})
    if not ids:
        return []
    placeholders = ",".join("?" for _ in ids)
    rows = conn.execute(
        f"""
        SELECT b.*, COUNT(*) AS overlap_count
        FROM signal_bundles b
        JOIN bundle_members bm ON bm.bundle_id = b.id
        WHERE b.status = 'active'
          AND b.cluster_key IS NOT NULL
          AND bm.signal_id IN ({placeholders})
        GROUP BY b.id
        HAVING COUNT(*) >= 1
        ORDER BY b.id
        """,
        tuple(ids),
    ).fetchall()
    return [dict(row) for row in rows]


def supersede_bundles(conn: sqlite3.Connection, bundle_ids: list[int]) -> int:
    ids = sorted({int(bid) for bid in bundle_ids})
    if not ids:
        return 0
    placeholders = ",".join("?" for _ in ids)
    with transaction(conn):
        cur = conn.execute(
            f"""
            UPDATE signal_bundles SET status = 'superseded'
            WHERE status = 'active' AND id IN ({placeholders})
            """,
            tuple(ids),
        )
        return int(cur.rowcount or 0)


def get_members(conn: sqlite3.Connection, bundle_id: int) -> list[int]:
    rows = conn.execute(
        "SELECT signal_id FROM bundle_members WHERE bundle_id = ? ORDER BY signal_id",
        (bundle_id,),
    ).fetchall()
    return [int(row["signal_id"]) for row in rows]


def insert_bundle(
    conn: sqlite3.Connection,
    *,
    bundle_key: str,
    bundle_type: str,
    cluster_key: str | None,
    algorithm_version: str,
    input_hash: str,
    window_start: str,
    window_end: str,
    member_ids: list[int],
    author_count: int,
    source_count: int,
    max_e_grade: str,
    priority_key: int,
    create_time: str,
) -> int:
    with transaction(conn):
        cur = conn.execute(
            """
            INSERT INTO signal_bundles (
              bundle_key, bundle_type, cluster_key, algorithm_version, input_hash,
              window_start, window_end, member_count, author_count, source_count,
              max_e_grade, priority_key, status, create_time
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?)
            """,
            (
                bundle_key,
                bundle_type,
                cluster_key,
                algorithm_version,
                input_hash,
                window_start,
                window_end,
                len(member_ids),
                author_count,
                source_count,
                max_e_grade,
                priority_key,
                create_time,
            ),
        )
        bundle_id = int(cur.lastrowid)
        for signal_id in sorted(member_ids):
            conn.execute(
                "INSERT OR IGNORE INTO bundle_members (bundle_id, signal_id) VALUES (?, ?)",
                (bundle_id, signal_id),
            )
        return bundle_id


def supersede_active_cluster(
    conn: sqlite3.Connection, cluster_key: str, *, keep_bundle_id: int | None = None
) -> None:
    with transaction(conn):
        if keep_bundle_id is None:
            conn.execute(
                """
                UPDATE signal_bundles SET status = 'superseded'
                WHERE cluster_key = ? AND status = 'active'
                """,
                (cluster_key,),
            )
        else:
            conn.execute(
                """
                UPDATE signal_bundles SET status = 'superseded'
                WHERE cluster_key = ? AND status = 'active' AND id != ?
                """,
                (cluster_key, keep_bundle_id),
            )


def list_bundles(conn: sqlite3.Connection, active_only: bool = False) -> list[dict[str, Any]]:
    sql = "SELECT * FROM signal_bundles"
    if active_only:
        sql += " WHERE status = 'active'"
    sql += " ORDER BY id"
    rows = conn.execute(sql).fetchall()
    return [dict(row) for row in rows]


def bundles_for_signal(conn: sqlite3.Connection, signal_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT b.* FROM signal_bundles b
        JOIN bundle_members m ON m.bundle_id = b.id
        WHERE m.signal_id = ? ORDER BY b.id
        """,
        (signal_id,),
    ).fetchall()
    return [dict(row) for row in rows]
