from __future__ import annotations

import json

import pytest

from conftest import make_source, valid_model_output
from sie.analysis.hard_rules import HardRuleError, check_hard_rules, contains_money_or_budget_number, enforce_hard_rules
from sie.analysis.schema import AnalysisOutput, SchemaValidationError, parse_output
from sie.analysis.verify import (
    expected_evidence_type,
    find_quote_offset,
    verify_output,
    verify_quote,
)
from sie.normalize import content_hash
from sie.repositories import bundles as bundles_repo
from sie.repositories import signals as signals_repo


def setup_signal(conn, clock, *, body, lang="en", external_id="sig1", bundle_key="bk1", source_key="hn"):
    source = make_source(conn, clock, key=source_key)
    conn.execute(
        "INSERT INTO raw_signals (source_id, external_id, fetched_at, content_hash, payload_json) "
        "VALUES (?, ?, ?, ?, ?)",
        (source["id"], external_id, clock.now_iso(), content_hash(body), json.dumps({"body": body})),
    )
    raw_id = conn.execute("SELECT id FROM raw_signals WHERE source_id=? AND external_id=?", (source["id"], external_id)).fetchone()[0]
    conn.execute(
        "INSERT INTO normalized_signals (raw_id, normalization_version, external_id, body, lang, content_type, collected_at, source_url, content_hash, create_time) "
        "VALUES (?, 'norm-v1', ?, ?, ?, 'comment', ?, 'https://example.test/s', ?, ?)",
        (raw_id, external_id, body, lang, clock.now_iso(), content_hash(body), clock.now_iso()),
    )
    signal_id = conn.execute("SELECT id FROM normalized_signals WHERE external_id=?", (external_id,)).fetchone()[0]
    conn.execute(
        "INSERT INTO signal_bundles (bundle_key, bundle_type, algorithm_version, input_hash, window_start, window_end, member_count, author_count, source_count, max_e_grade, priority_key, create_time) "
        "VALUES (?, 'single', 'bundle-v1', ?, ?, ?, 1, 1, 1, 'E2', 1, ?)",
        (bundle_key, bundle_key, clock.now_iso(), clock.now_iso(), clock.now_iso()),
    )
    bundle_id = conn.execute("SELECT id FROM signal_bundles WHERE bundle_key=?", (bundle_key,)).fetchone()[0]
    conn.execute("INSERT INTO bundle_members (bundle_id, signal_id) VALUES (?, ?)", (bundle_id, signal_id))
    return int(signal_id), int(bundle_id)


def test_schema_accepts_contract_and_rejects_bad_shapes():
    output = valid_model_output(1)
    parsed = parse_output(json.dumps(output))
    assert isinstance(parsed, AnalysisOutput)
    assert parsed.analysis_confidence == "medium"
    with pytest.raises(SchemaValidationError):
        parse_output("not json")
    bad = dict(output)
    bad.pop("facts")
    with pytest.raises(SchemaValidationError):
        parse_output(bad)
    with pytest.raises(SchemaValidationError):
        parse_output({**output, "extra_key": 1})
    with pytest.raises(SchemaValidationError):
        parse_output({**output, "analysis_confidence": "certain"})


def test_hard_rules_forbidden_money_author():
    output = valid_model_output(1)
    assert check_hard_rules(output, author_count=2) == []
    assert check_hard_rules({**output, "evidence_grade": "E3"}, author_count=2)
    assert check_hard_rules({**output, "facts": [{"statement": "x", "evidence": [], "opportunity_score": 10}]}, author_count=2)
    bad_inf = dict(output)
    bad_inf["inferences"] = [{"statement": "They have a budget of $5000", "basis_signal_ids": [1], "confidence": "medium"}]
    assert any("amount" in v for v in check_hard_rules(bad_inf, author_count=2))
    assert contains_money_or_budget_number("预计预算 5000 元")
    assert not contains_money_or_budget_number("three independent authors agree")
    high = dict(output, analysis_confidence="high")
    assert check_hard_rules(high, author_count=1)
    assert check_hard_rules(high, author_count=2) == []
    with pytest.raises(HardRuleError):
        enforce_hard_rules({**output, "validation_grade": "V2"}, author_count=2)


def test_expected_evidence_type_mapping():
    assert expected_evidence_type("buyer_segments[0]") == "buyer"
    assert expected_evidence_type("facts[2]") == "fact"
    for key in ("spending", "budget", "purchase_intent", "supplier_seeking", "workaround"):
        assert expected_evidence_type(f"commercial_evidence.{key}") == key
    assert expected_evidence_type("unknown[0]") is None


def test_quote_offset_whitespace_and_lengths():
    body = "We  pay a\nfreelancer   $400 a month just for proofreading every release."
    quote = "We pay a freelancer $400 a month"
    offset = find_quote_offset(body, quote)
    assert offset == 0
    assert verify_quote(body, quote, "en")[0]
    assert verify_quote(body, "short", "en")[0] is False
    assert verify_quote("tiny body", "tiny body", "en")[0]
    # Punctuation and whitespace differences are normalized before substring matching.
    punctuated = "We would pay $400/month, and it's too slow."
    assert find_quote_offset(punctuated, "We would pay $400/month and it's too slow") == 0
    assert verify_quote(punctuated, "We would pay $400/month and it's too slow", "en")[0]
    zh_body = "我们愿意付费，因为手工对账太慢。"
    assert find_quote_offset(zh_body, "我们愿意付费因为手工对账太慢") == 0
    assert verify_quote(zh_body, "我们愿意付费因为手工对账太慢", "zh")[0]


def test_verify_six_checks(conn, clock):
    body = "We are a small team and we would pay $400 a month for an alternative to manual proofreading. It is too slow and frustrating."
    signal_id, bundle_id = setup_signal(conn, clock, body=body)
    output = valid_model_output(signal_id)
    result = verify_output(conn, output, bundle_id)
    assert result.ok
    assert len(result.evidence_items) == 3
    assert result.evidence_items[0]["quote_offset"] == 0

    # 1. signal_id missing
    bad = valid_model_output(99999)
    assert not verify_output(conn, bad, bundle_id).ok

    # 2. signal not in bundle
    other_signal, other_bundle = setup_signal(conn, clock, body=body, external_id="sig2", bundle_key="bk2", source_key="se")
    bad = valid_model_output(other_signal)
    assert not verify_output(conn, bad, bundle_id).ok

    # 3. quote not contiguous substring
    bad = valid_model_output(signal_id, quote="this text does not appear in the body at all")
    assert not verify_output(conn, bad, bundle_id).ok

    # 4. quote length 9 and 201; 10 and 200 pass
    base = "a" * 300
    long_signal, long_bundle = setup_signal(conn, clock, body=base, external_id="sig3", bundle_key="bk3", source_key="gh")

    def minimal(quote: str):
        output = valid_model_output(long_signal, quote=quote)
        output["buyer_segments"] = []
        output["facts"] = [{"statement": "fact", "evidence": [{"signal_id": long_signal, "field_path": "facts[0]", "type": "fact", "quote": quote}]}]
        output["commercial_evidence"] = {k: [] for k in ("spending", "budget", "purchase_intent", "supplier_seeking", "workaround")}
        return output

    short_quote = base[:9]
    assert not verify_output(conn, minimal(short_quote), long_bundle).ok
    exact10 = base[:10]
    assert verify_output(conn, minimal(exact10), long_bundle).ok
    two_hundred = base[:200]
    assert verify_output(conn, minimal(two_hundred), long_bundle).ok
    too_long = base[:201]
    assert not verify_output(conn, minimal(too_long), long_bundle).ok

    # 5. type mismatch
    bad = valid_model_output(signal_id)
    bad["facts"][0]["evidence"][0]["type"] = "buyer"
    assert not verify_output(conn, bad, bundle_id).ok

    # 6. language mismatch (Chinese quote inside an English-labelled signal)
    zh_quote = "这是一段足够长的中文引用用来测试语言不一致的问题"
    mixed_body = body + " " + zh_quote
    mixed_signal, mixed_bundle = setup_signal(conn, clock, body=mixed_body, lang="en", external_id="sig4", bundle_key="bk4", source_key="hn2")
    bad = valid_model_output(mixed_signal, quote=zh_quote)
    assert not verify_output(conn, bad, mixed_bundle).ok
