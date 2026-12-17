from __future__ import annotations

from conftest import insert_hn_raw, make_source
from sie.clock import FixedClock
from sie.relations import run_exact_dedup, run_similarity
from sie.repositories import relations as relations_repo
from sie.repositories import signals as signals_repo
from sie.similarity import (
    SIMILARITY_THRESHOLD,
    find_similar_pairs,
    jaccard,
    make_doc,
    ngrams,
    normalize_for_similarity,
    similarity,
)
from sie.process import run_process


def test_normalize_for_similarity_removes_noise():
    text = "> quote line\nCheck https://example.com/x and Email a@b.com  NOW"
    normalized = normalize_for_similarity(text)
    assert "http" not in normalized
    assert "a@b.com" not in normalized
    assert "quote" not in normalized
    assert "  " not in normalized
    assert normalized.startswith("check")


def test_ngrams_and_jaccard_en_zh():
    en = "we need a tool for billing automation"
    assert ngrams(en, "en")
    assert similarity(en, en) == 1.0
    assert similarity(en, "completely different words about cooking recipes", "en") == 0.0
    zh_a = "我们需要一个自动记账工具来处理发票"
    zh_b = "我们需要自动记账工具来处理每月的发票"
    assert similarity(zh_a, zh_b, "zh") >= 0.4
    assert similarity(zh_a, "今天天气很好适合出去散步", "zh") < 0.2
    assert similarity("", "anything") == 0.0
    assert similarity("😀😀", "😀😀") == 0.0
    assert jaccard({"a"}, {"b"}) == 0.0


def test_candidate_window_threshold_and_bucket_cap():
    docs = [
        {"id": 1, "body": "we pay a freelancer monthly for proofreading all documents", "lang": "en", "categories": ["software"], "source_id": 1, "published_at": "2026-12-01T00:00:00Z"},
        {"id": 2, "body": "we pay a freelancer monthly for proofreading all documents", "lang": "en", "categories": ["software"], "source_id": 2, "published_at": "2026-12-02T00:00:00Z"},
        {"id": 3, "body": "we pay a freelancer monthly for proofreading all documents", "lang": "en", "categories": ["software"], "source_id": 1, "published_at": "2026-12-20T00:00:00Z"},
    ]
    pairs = find_similar_pairs(docs)
    keys = {(p.from_signal_id, p.to_signal_id) for p in pairs}
    assert (1, 2) in keys
    assert (1, 3) not in keys  # time delta > 14 days
    assert (2, 3) not in keys
    low = find_similar_pairs(docs, threshold=1.01)
    assert low == []

    # 501 signals in one category must not degrade to full O(n^2) candidate comparison.
    many = [
        {
            "id": i,
            "body": f"shared automated billing workflow for teams with invoice item {i}",
            "lang": "en",
            "categories": ["software"],
            "source_id": 1,
            "published_at": "2026-12-01T00:00:00Z",
        }
        for i in range(1, 502)
    ]
    bounded = find_similar_pairs(many, top_hits=20)
    assert len(bounded) <= 501 * 20
    assert len(bounded) > 0


def test_similarity_and_exact_relations(conn, clock, settings):
    source_a = make_source(conn, clock, key="hn")
    source_b = make_source(conn, clock, key="stackexchange")
    body = "We are a small SaaS team and we pay $400 a month for manual proofreading of every document we publish online."
    insert_hn_raw(conn, clock, source_a["id"], external_id="a1", body=body, author="alice")
    insert_hn_raw(conn, clock, source_b["id"], external_id="b1", body=body, author="bob")
    insert_hn_raw(conn, clock, source_a["id"], external_id="a2", body=body, author="carol")
    run_process(conn, clock=clock, settings=settings, limit=10)
    rels = relations_repo.list_relations(conn)
    dup = [r for r in rels if r["rel_type"] == "duplicate_of"]
    assert len(dup) == 2
    assert all(r["from_signal_id"] < r["to_signal_id"] for r in rels)
    # Duplicate pairs do not also receive approximate relations.
    assert all(r["rel_type"] == "duplicate_of" for r in rels)

    # A non-duplicate near copy from a different source becomes same_topic_candidate.
    body2 = "We are a small SaaS team and we pay $400 a month for manual proofreading of every document that we publish."
    insert_hn_raw(conn, clock, source_b["id"], external_id="b2", body=body2, author="dave")
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = run_similarity(conn, clock)
    assert stats.created >= 1
    rels = relations_repo.list_relations(conn)
    cross = [r for r in rels if r["rel_type"] == "same_topic_candidate"]
    assert cross
    assert all(r["algorithm_version"] == "sim-v1" for r in cross)
    # Repeat is idempotent.
    stats2 = run_similarity(conn, clock)
    assert stats2.created == 0
