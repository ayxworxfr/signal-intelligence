from __future__ import annotations

import json

from conftest import insert_hn_raw, make_source
from sie.normalize import NORMALIZATION_VERSION, content_hash, detect_language, normalize_text, strip_html
from sie.process import run_process
from sie.repositories import rules as rules_repo
from sie.repositories import signals as signals_repo
from sie.rules.classify import classify_signal
from sie.rules.egrade import derive_egrade
from sie.rules.filter import filter_signal
from sie.rules.service import load_all_rules
from sie.rules.tags import TAG_NAMES, evaluate_tags
from sie.clock import FixedClock


def test_normalize_text_and_html():
    assert strip_html("<p>Hello &amp; <b>world</b></p>") == "Hello & world"
    assert normalize_text("  a\r\nb  ") == "a\nb"
    assert content_hash("a") == content_hash("a")
    assert detect_language("这是一个中文句子") == "zh"
    assert detect_language("This is an English sentence") == "en"
    assert detect_language("123 !!!") == "und"
    assert detect_language("") == "und"


def test_normalize_normal_record_13_fields_and_dedupe(conn, clock, settings):
    source = make_source(conn, clock)
    insert_hn_raw(conn, clock, source["id"], external_id="1", body="<p>Hello &amp; world</p>", published_at="2026-12-17T10:00:00Z")
    insert_hn_raw(conn, clock, source["id"], external_id="2", body="Hello & world", published_at="2026-12-17T10:00:00Z")
    stats = run_process(conn, clock=clock, settings=settings, limit=10)
    assert stats.normalized_created == 2
    rows = signals_repo.list_normalized(conn)
    assert len(rows) == 2
    for row in rows:
        assert row["normalization_version"] == NORMALIZATION_VERSION
        assert row["body"] == "Hello & world"
        assert row["lang"] == "en"
        assert row["content_type"] in {"comment", "post"}
        assert row["content_hash"]
        assert json.loads(row["metadata_json"])["source_key"] == "hn"
    rels = conn.execute("SELECT * FROM signal_relations WHERE rel_type='duplicate_of'").fetchall()
    assert len(rels) == 1
    assert rels[0]["from_signal_id"] < rels[0]["to_signal_id"]

    again = run_process(conn, clock=clock, settings=settings, limit=10)
    assert again.normalized_created == 0
    assert len(signals_repo.list_normalized(conn)) == 2
    assert len(conn.execute("SELECT * FROM signal_relations").fetchall()) == 1


def test_normalize_edge_inputs(conn, clock, settings):
    source = make_source(conn, clock)
    insert_hn_raw(conn, clock, source["id"], external_id="emoji", body="😀😀😀😀😀😀😀😀😀😀😀😀😀😀😀")
    insert_hn_raw(conn, clock, source["id"], external_id="long", body="x" * 60000)
    run_process(conn, clock=clock, settings=settings, limit=10)
    rows = {r["external_id"]: r for r in signals_repo.list_normalized(conn)}
    assert rows["emoji"]["lang"] == "und"
    assert len(rows["long"]["body"]) == 60000


def test_filter_and_tag_boundaries():
    rules = load_all_rules("rules")
    assert filter_signal("", rules["filters"]).status == "rejected"
    assert filter_signal("hello world this is enough", rules["filters"]).status == "accepted"
    assert filter_signal("https://example.com/only-link", rules["filters"]).status == "rejected"
    noise = "The weather is lovely today and we enjoyed a long walk through the park with friends."
    noise_tags = evaluate_tags(noise, "en", rules["tags"])
    rejected = filter_signal(noise, rules["filters"], lang="en", tags=noise_tags)
    assert rejected.status == "rejected"
    assert rejected.reason == "weak_commercial_signal"
    short = filter_signal("We would pay for a tool.", rules["filters"], lang="en")
    assert short.reason == "body_too_short"
    tags_und = evaluate_tags("plain text", "und", rules["tags"])
    assert len(tags_und) == 10
    assert all(t["value"] == "unknown" for t in tags_und)
    eg = derive_egrade(tags_und)
    assert eg.needs_review is True
    assert eg.e_grade == "E0"


def _gate_tags(*true_names: str, value: str = "false") -> list[dict]:
    names = (
        "pain_signal",
        "spending_signal",
        "purchase_intent",
        "supplier_seeking",
        "budget_evidence",
        "workaround_signal",
        "buyer_identifiable",
        "alternative_signal",
        "recurring_signal",
        "urgency_signal",
    )
    return [
        {"tag": name, "value": "true" if name in true_names else value}
        for name in names
    ]


def test_content_route_skips_commercial_gate_but_keeps_safety_filters():
    rules = load_all_rules("rules")
    filters = rules["filters"]
    body = "A sufficiently long commercial signal body for deterministic filter gate tests."
    weak_tags = _gate_tags("alternative_signal")

    content = filter_signal(
        body, filters, lang="en", tags=weak_tags, source_key="simon_willison_rss", route="content"
    )
    assert content.status == "accepted"
    assert content.commercial_gate_bypassed is True
    assert content.reason is None

    demand = filter_signal(
        body, filters, lang="en", tags=weak_tags, source_key="simon_willison_rss", route="demand"
    )
    assert demand.status == "rejected"
    assert demand.reason == "weak_commercial_signal"

    assert (
        filter_signal(
            "https://example.com/only-link", filters, source_key="simon_willison_rss", route="content"
        ).reason
        == "pure_url"
    )
    assert (
        filter_signal("too short", filters, lang="en", route="content").reason
        == "body_too_short"
    )
    assert (
        filter_signal(
            body, filters, title="开发者大会开始报名啦", lang="en", route="content"
        ).reason
        == "advert_content"
    )
    spam = "Buy now limited time offer for this tool, act now before the deal ends today."
    assert (
        filter_signal(spam, filters, lang="en", route="content").reason
        == "promo_spam"
    )


def test_process_content_accepts_weak_commercial_as_e0_and_leaves_demand_unchanged(conn, clock, settings):
    content = make_source(conn, clock, key="simon_willison_rss", kind="feed", route="content")
    demand = make_source(conn, clock, key="jd_csv", kind="csv", route="demand")
    noise = "The weather is lovely today and we enjoyed a long walk through the park with friends."
    insert_hn_raw(conn, clock, content["id"], external_id="content-noise", body=noise, author="alice")
    insert_hn_raw(conn, clock, demand["id"], external_id="demand-noise", body=noise, author="bob")
    stats = run_process(conn, clock=clock, settings=settings, limit=10)
    assert stats.accepted == 1
    assert stats.rejected == 1
    rows = {
        row["source_key"]: dict(row)
        for row in conn.execute(
            """
            SELECT s.source_key, p.filter_status, p.filter_reason, p.e_grade,
                   p.e_grade_reason, p.filter_rule_version
            FROM processing_results p
            JOIN normalized_signals n ON n.id = p.signal_id
            JOIN raw_signals r ON r.id = n.raw_id
            JOIN sources s ON s.id = r.source_id
            """
        ).fetchall()
    }
    assert rows["simon_willison_rss"]["filter_status"] == "accepted"
    assert rows["simon_willison_rss"]["filter_reason"] is None
    assert rows["simon_willison_rss"]["e_grade"] == "E0"
    assert rows["simon_willison_rss"]["e_grade_reason"] == "content_route_no_commercial_gate"
    assert rows["simon_willison_rss"]["filter_rule_version"] == "filters-v9"
    assert rows["jd_csv"]["filter_status"] == "rejected"
    assert rows["jd_csv"]["filter_reason"] == "weak_commercial_signal"


def test_filter_tag_gate_threshold_combo_and_source_overrides():
    rules = load_all_rules("rules")
    filters = rules["filters"]
    assert filters.version == "filters-v9"
    body = "A sufficiently long commercial signal body for deterministic filter gate tests."

    weak = filter_signal(body, filters, lang="en", tags=_gate_tags("alternative_signal"), source_key="jd_csv")
    assert weak.status == "rejected"
    assert weak.reason == "weak_commercial_signal"

    combo = filter_signal(body, filters, lang="en", tags=_gate_tags("pain_signal"), source_key="jd_csv")
    assert combo.status == "rejected"
    assert combo.reason == "weak_commercial_signal"

    pain_plus_alt = filter_signal(
        body, filters, lang="en", tags=_gate_tags("pain_signal", "alternative_signal"), source_key="jd_csv"
    )
    assert pain_plus_alt.status == "rejected"
    assert pain_plus_alt.reason == "weak_commercial_signal"

    pain_plus_recurring = filter_signal(
        body, filters, lang="en", tags=_gate_tags("pain_signal", "recurring_signal"), source_key="jd_csv"
    )
    assert pain_plus_recurring.status == "accepted"

    pain_plus_buyer = filter_signal(
        body, filters, lang="en", tags=_gate_tags("pain_signal", "buyer_identifiable"), source_key="jd_csv"
    )
    assert pain_plus_buyer.status == "accepted"

    alt_plus_buyer = filter_signal(
        body, filters, lang="en", tags=_gate_tags("alternative_signal", "buyer_identifiable"), source_key="jd_csv"
    )
    assert alt_plus_buyer.status == "accepted"

    assert filter_signal(body, filters, lang="en", tags=_gate_tags(), source_key="hn").status == "accepted"
    assert (
        filter_signal(body, filters, lang="en", tags=_gate_tags("pain_signal"), source_key="stackexchange").status
        == "accepted"
    )

    kr36_one = _gate_tags("alternative_signal")
    assert filter_signal(body, filters, lang="en", tags=kr36_one, source_key="kr36_rss").status == "accepted"
    kr36_none = _gate_tags()
    rejected = filter_signal(body, filters, lang="en", tags=kr36_none, source_key="kr36_rss")
    assert rejected.status == "rejected"
    assert rejected.reason == "weak_commercial_signal"
    assert "cebpub" not in filters.meta["tag_gate"]["source_overrides"]


def test_english_and_chinese_tags_positive_and_negative():
    rules = load_all_rules("rules")
    en_text = (
        "Our team is frustrated and we would pay for an alternative to the manual spreadsheet workflow. "
        "We spend $400 every week; looking for a vendor because the urgent budget is $5000 and requires a workaround."
    )
    tags = {t["tag"]: t for t in evaluate_tags(en_text, "en", rules["tags"])}
    for name in TAG_NAMES:
        assert tags[name]["value"] == "true", name
        assert tags[name]["rule_id"] != "none"
        offset = tags[name]["evidence_offset"]
        assert en_text[offset : offset + len(tags[name]["evidence_quote"])] == tags[name]["evidence_quote"]

    zh_text = "我们公司这个流程太慢很麻烦，每天都要重复手工整理，现在用表格凑合，愿意付费，预算 50000 元，很紧急尽快找替代方案，求推荐外包团队。"
    zh_tags = {t["tag"]: t for t in evaluate_tags(zh_text, "zh", rules["tags"])}
    for name in TAG_NAMES:
        assert zh_tags[name]["value"] == "true", name

    negative = evaluate_tags("The weather is nice today and the sky is blue.", "en", rules["tags"])
    assert any(t["value"] == "false" for t in negative)

    e3 = derive_egrade([
        {"tag": "budget_evidence", "value": "true"},
        *[{"tag": t, "value": "false"} for t in TAG_NAMES if t != "budget_evidence"],
    ])
    assert e3.e_grade == "E3"
    e2 = derive_egrade([
        {"tag": "spending_signal", "value": "true"},
        *[{"tag": t, "value": "false"} for t in TAG_NAMES if t != "spending_signal" and t not in {"budget_evidence", "supplier_seeking"}],
    ])
    assert e2.e_grade == "E2"
    e1 = derive_egrade([
        {"tag": "pain_signal", "value": "true"},
        *[{"tag": t, "value": "false"} for t in TAG_NAMES if t != "pain_signal" and t not in {"budget_evidence", "supplier_seeking", "spending_signal", "workaround_signal"}],
    ])
    assert e1.e_grade == "E1"
    unknown_higher = derive_egrade([
        {"tag": "pain_signal", "value": "true"},
        {"tag": "spending_signal", "value": "unknown"},
        *[{"tag": t, "value": "false"} for t in TAG_NAMES if t not in {"pain_signal", "spending_signal"}],
    ])
    assert unknown_higher.e_grade == "E1"
    assert unknown_higher.needs_review is True
    assert "spending_signal" in unknown_higher.e_grade_reason


def test_filter_title_rejections_and_appstore_min_body_length():
    rules = load_all_rules("rules")
    filters = rules["filters"]
    body = "这个软件真的很难用，老是卡顿闪退，客服也找不到人。"

    digest = filter_signal(body, filters, title="8点1氪丨今日热点速览", lang="zh")
    assert digest.status == "rejected"
    assert digest.reason == "digest_article"

    advert = filter_signal(body, filters, title="开发者大会开始报名啦", lang="zh")
    assert advert.status == "rejected"
    assert advert.reason == "advert_content"

    short = "太卡了老是闪退，客服也找不到人，真的很烦"
    assert filter_signal(short, filters, lang="zh").reason == "body_too_short"
    override = filter_signal(short, filters, lang="zh", source_key="appstore_cn")
    assert override.status == "accepted"

    assert filter_signal(
        short,
        filters,
        title="正常评论标题",
        lang="zh",
        source_key="appstore_cn",
        tags=_gate_tags(),
    ).reason == "weak_commercial_signal"
    pain_only = filter_signal(
        short,
        filters,
        title="正常评论标题",
        lang="zh",
        source_key="appstore_cn",
        tags=_gate_tags("pain_signal"),
    )
    assert pain_only.status == "accepted"


def test_complaint_and_wish_rules_map_to_existing_tags():
    rules = load_all_rules("rules")
    text = "这个软件老是闪退，客服也找不到，希望能增加批量导出功能。"
    tags = {row["tag"]: row for row in evaluate_tags(text, "zh", rules["tags"])}
    assert tags["pain_signal"]["value"] == "true"
    assert tags["pain_signal"]["rule_id"] == "complaint_zh"
    assert tags["workaround_signal"]["value"] == "true"
    assert tags["workaround_signal"]["rule_id"] == "wish_zh"


def test_budget_rules_exclude_financing_and_require_keyword_near_amount():
    rules = load_all_rules("rules")

    financing = "公司完成 A+ 轮融资，本轮估值 10 亿元，预计明年预算 5000 万元。"
    tags = {t["tag"]: t for t in evaluate_tags(financing, "zh", rules["tags"])}
    assert tags["budget_evidence"]["value"] == "false"

    mixed = "公司本轮融资 5000 万元。项目预算金额 180 万元，采购内容为服务器。"
    tags = {t["tag"]: t for t in evaluate_tags(mixed, "zh", rules["tags"])}
    assert tags["budget_evidence"]["value"] == "true"
    assert "预算金额 180 万元" in tags["budget_evidence"]["evidence_quote"]

    near = evaluate_tags("项目采购内容为服务器，预算安排 500 万元。", "zh", rules["tags"])
    near_budget = next(t for t in near if t["tag"] == "budget_evidence")
    assert near_budget["value"] == "true"

    far = evaluate_tags("采购" + "甲" * 15 + "500 万元。", "zh", rules["tags"])
    far_budget = next(t for t in far if t["tag"] == "budget_evidence")
    assert far_budget["value"] == "false"

    special = evaluate_tags("专项资金 300 万元，补贴 120.5 万元。", "zh", rules["tags"])
    special_budget = next(t for t in special if t["tag"] == "budget_evidence")
    assert special_budget["value"] == "true"
    assert special_budget["rule_id"] == "budget_amount_zh"

    en_financing = "Our startup raised a $20M Series A round and set a $2M budget for hiring."
    en_tags = {t["tag"]: t for t in evaluate_tags(en_financing, "en", rules["tags"])}
    assert en_tags["budget_evidence"]["value"] == "false"

    en_budget = "Our team has a $2M budget for this project."
    en_budget_tags = {t["tag"]: t for t in evaluate_tags(en_budget, "en", rules["tags"])}
    assert en_budget_tags["budget_evidence"]["value"] == "true"


def test_classification_and_process_idempotency(conn, clock, settings):
    rules = load_all_rules("rules")
    cats = classify_signal("We need a tool for our api and developer workflow", "en", rules["classification"])
    assert "software_and_technology" in cats
    assert classify_signal("nothing relevant here at all", "en", rules["classification"]) == ["other"]

    source = make_source(conn, clock)
    insert_hn_raw(conn, clock, source["id"], external_id="1")
    stats = run_process(conn, clock=clock, settings=settings, limit=10)
    assert stats.accepted == 1
    row = rules_repo.list_processing(conn)[0]
    assert row["filter_rule_version"] == "filters-v9"
    assert row["tag_rule_version"] == "tags-v6"
    assert row["classification_version"] == "cls-v1"
    assert len(rules_repo.get_tags(conn, row["id"])) == 10
    again = run_process(conn, clock=clock, settings=settings, limit=10)
    assert again.processed == 0
    assert len(rules_repo.list_processing(conn)) == 1
