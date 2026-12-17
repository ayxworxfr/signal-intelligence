from __future__ import annotations

import sqlite3

import pytest

from conftest import make_source


def test_append_only_triggers_and_check_constraints(conn, clock):
    source = make_source(conn, clock)
    conn.execute(
        """
        INSERT INTO raw_signals (source_id, external_id, fetched_at, content_hash, payload_json)
        VALUES (?, 'e1', ?, 'h', '{}')
        """,
        (source["id"], clock.now_iso()),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE raw_signals SET url='x'")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("DELETE FROM raw_signals")

    conn.execute(
        """
        INSERT INTO signal_bundles
        (bundle_key, bundle_type, algorithm_version, input_hash, window_start, window_end,
         member_count, author_count, source_count, max_e_grade, priority_key, create_time)
        VALUES ('bk', 'single', 'bundle-v1', 'ih', ?, ?, 1, 1, 1, 'E0', 1, ?)
        """,
        (clock.now_iso(), clock.now_iso(), clock.now_iso()),
    )
    bundle_id = conn.execute("SELECT id FROM signal_bundles").fetchone()[0]
    conn.execute(
        "INSERT INTO normalized_signals (raw_id, normalization_version, external_id, body, collected_at, content_hash, create_time) "
        "VALUES (1, 'norm-v1', 'e1', 'body text long enough', ?, 'h', ?)",
        (clock.now_iso(), clock.now_iso()),
    )
    signal_id = conn.execute("SELECT id FROM normalized_signals").fetchone()[0]
    conn.execute("INSERT INTO bundle_members (bundle_id, signal_id) VALUES (?, ?)", (bundle_id, signal_id))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE bundle_members SET signal_id = 1")

    conn.execute(
        """
        INSERT INTO analysis_jobs
        (bundle_id, prompt_version, schema_version, model_name, input_hash, task_type, status, priority_key, create_time)
        VALUES (?, 'v1', 'v1', 'm', 'ih', 'full', 'pending', 1, ?)
        """,
        (bundle_id, clock.now_iso()),
    )
    job_id = conn.execute("SELECT id FROM analysis_jobs").fetchone()[0]
    conn.execute(
        """
        INSERT INTO analyses
        (job_id, bundle_id, prompt_version, schema_version, model_name, input_hash,
         output_json, review_status, create_time)
        VALUES (?, ?, 'v1', 'v1', 'm', 'ih', '{"a":1}', 'needs_review', ?)
        """,
        (job_id, bundle_id, clock.now_iso()),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE analyses SET output_json = '{}'")


def test_relation_requires_from_less_than_to(conn, clock):
    source = make_source(conn, clock)
    for i in (1, 2):
        conn.execute(
            "INSERT INTO raw_signals (source_id, external_id, fetched_at, content_hash, payload_json) VALUES (?, ?, ?, 'h', '{}')",
            (source["id"], str(i), clock.now_iso()),
        )
        conn.execute(
            "INSERT INTO normalized_signals (raw_id, normalization_version, external_id, body, collected_at, content_hash, create_time) "
            "VALUES (?, 'norm-v1', ?, 'body text long enough', ?, 'h', ?)",
            (i, str(i), clock.now_iso(), clock.now_iso()),
        )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO signal_relations (from_signal_id, to_signal_id, rel_type, algorithm_version, create_time) "
            "VALUES (2, 1, 'similar_to', 'sim-v1', ?)",
            (clock.now_iso(),),
        )
