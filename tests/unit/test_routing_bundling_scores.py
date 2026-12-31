from __future__ import annotations

import json

from conftest import insert_hn_raw, make_source
from sie.bundling import (
    build_bundles,
    parse_window_days,
    record_bundle_feedback,
    record_bundle_merge,
    record_bundle_split,
)
from sie.process import run_process
from sie.repositories import bundles as bundles_repo
from sie.repositories import feedback as feedback_repo
from sie.repositories import jobs as jobs_repo
from sie.repositories import relations as relations_repo
from sie.repositories import rules as rules_repo
from sie.repositories import signals as signals_repo
from sie.routing import load_routing_rules, match_fast_track
from sie.reporting.health import check_health
from sie.scoring import compute_display_score, compute_priority_key
from sie.similarity import similarity
from sie.sources.schedule import next_run_at


def test_five_fast_track_classes_en_zh():
    rules = load_routing_rules("rules/routing.yaml")
    en_cases = [
        "We have a $5000 budget for procurement of this service.",
        "We are seeking suppliers for an annual contract and request proposals.",
        "Who can build a custom reporting dashboard for our team?",
        "We would pay for a tool because this manual process is a real problem.",
        "Our company needs to build an automated invoice integration.",
    ]
    zh_cases = [
        "我们公司有 50000 元采购预算，需要购买设备。",
        "现公开征集供应商，欢迎投标报价。",
        "谁能承接这个数据整理项目？",
        "我们愿意付费，因为手工对账太耗时。",
        "我们公司需要开发一套自动报表系统。",
    ]
    for text in en_cases:
        assert match_fast_track(text, "en", rules) is not None, text
    for text in zh_cases:
        assert match_fast_track(text, "zh", rules) is not None, text
    assert match_fast_track("The weather is nice today and we had lunch.", "en", rules) is None
    assert match_fast_track("今天天气很好，我们出去散步。", "zh", rules) is None


def test_scoring_formulas():
    assert compute_priority_key("E3", "single", 5, 10) == 3 * 1_000_000 + 100_000 + 5_000 + 989
    assert compute_priority_key("E0", "cluster", 200, 1000) == 0 + 0 + 99 * 1_000 + 0
    assert compute_display_score("E0", 0, 1, missing_time=False, missing_link=False) == 20
    assert compute_display_score("E3", 10, 2, missing_time=False, missing_link=False) == 100
    assert compute_display_score("E2", 1, 1, missing_time=True, missing_link=True) == 52
    assert compute_display_score("E0", 0, 1, missing_time=True, missing_link=False) == 10
    assert parse_window_days("14d") == 14


def _insert_and_process(conn, clock, settings, source_id, *, external_id, body, author="alice", title="t", published_at="2026-12-17T10:00:00Z"):
    insert_hn_raw(conn, clock, source_id, external_id=external_id, body=body, author=author, title=title, published_at=published_at)
    run_process(conn, clock=clock, settings=settings, limit=50)


def test_single_and_cluster_bundles_supersede_and_dry_run(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(conn, clock, source["id"], external_id="single1", body="Who can build a custom reporting dashboard for our team? We are ready.")
    run_process(conn, clock=clock, settings=settings, limit=10)
    dry = build_bundles(conn, clock=clock, settings=settings, dry_run=True)
    assert dry.singles_created == 1
    assert bundles_repo.list_bundles(conn) == []
    assert jobs_repo.list_jobs(conn) == []

    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 1
    assert stats.jobs_created == 1
    bundle = bundles_repo.list_bundles(conn)[0]
    assert bundle["bundle_type"] == "single"
    assert bundle["cluster_key"] is None
    assert len(bundles_repo.get_members(conn, bundle["id"])) == 1
    again = build_bundles(conn, clock=clock, settings=settings)
    assert again.singles_created == 0
    assert len(bundles_repo.list_bundles(conn)) == 1

    # Cluster: 2 different authors and a very similar body (not fast-track).
    body = "We run a small accounting firm and manual invoice reconciliation takes too much time every week for our staff."
    other = "We run a small accounting firm and manual invoice reconciliation takes too much time every week for the staff."
    insert_hn_raw(conn, clock, source["id"], external_id="c1", body=body, author="alice")
    insert_hn_raw(conn, clock, source["id"], external_id="c2", body=other, author="bob")
    run_process(conn, clock=clock, settings=settings, limit=10)
    from sie.relations import run_similarity

    rels = run_similarity(conn, clock)
    assert rels.created >= 1
    cluster_dry = build_bundles(conn, clock=clock, settings=settings, dry_run=True)
    assert cluster_dry.clusters_created >= 1
    cluster_stats = build_bundles(conn, clock=clock, settings=settings)
    assert cluster_stats.clusters_created == 1
    clusters = [b for b in bundles_repo.list_bundles(conn) if b["bundle_type"] == "cluster"]
    assert len(clusters) == 1
    old = clusters[0]
    assert old["status"] == "active"
    assert old["author_count"] == 2
    assert old["cluster_key"]

    # Add a third member: new bundle supersedes old active one with same cluster_key.
    third = "We run a small accounting firm and manual invoice reconciliation takes too much time every week for staff."
    insert_hn_raw(conn, clock, source["id"], external_id="c3", body=third, author="carol")
    run_process(conn, clock=clock, settings=settings, limit=10)
    run_similarity(conn, clock)
    stats3 = build_bundles(conn, clock=clock, settings=settings)
    assert stats3.clusters_created == 1
    assert stats3.superseded == 1
    active = bundles_repo.active_bundle_for_cluster(conn, old["cluster_key"])
    assert active is not None and active["id"] != old["id"]
    old_row = bundles_repo.get_bundle(conn, old["id"])
    assert old_row["status"] == "superseded"
    assert len(bundles_repo.get_members(conn, active["id"])) == 3


def test_cluster_requires_three_members_or_two_authors(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    body = "Our small clinic spends too much time weekly on manual patient scheduling and phone reminders."
    other = "Our small clinic spends too much time weekly on manual patient scheduling and phone reminder calls."
    insert_hn_raw(conn, clock, source["id"], external_id="p1", body=body, author="same")
    insert_hn_raw(conn, clock, source["id"], external_id="p2", body=other, author="same")
    run_process(conn, clock=clock, settings=settings, limit=10)
    from sie.relations import run_similarity

    run_similarity(conn, clock)
    stats = build_bundles(conn, clock=clock, settings=settings, min_members=3)
    assert stats.clusters_created == 0

    # Same two-author setup would qualify; verify independent author counting.
    insert_hn_raw(conn, clock, source["id"], external_id="p3", body=body + " Extra detail.", author="other")
    run_process(conn, clock=clock, settings=settings, limit=10)
    run_similarity(conn, clock)
    stats2 = build_bundles(conn, clock=clock, settings=settings, min_members=3)
    assert stats2.clusters_created == 1


def test_bundle_feedback_does_not_mutate_bundle(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(conn, clock, source["id"], external_id="single", body="Who can build a custom reporting dashboard for our team? We are ready.")
    run_process(conn, clock=clock, settings=settings, limit=10)
    build_bundles(conn, clock=clock, settings=settings)
    bundle = bundles_repo.list_bundles(conn)[0]
    before = dict(bundle)
    fid = record_bundle_feedback(conn, clock, bundle_id=bundle["id"], label="good", note="useful")
    assert fid is not None
    assert bundles_repo.get_bundle(conn, bundle["id"])["status"] == before["status"]
    merge_id = record_bundle_merge(conn, clock, into_bundle_id=bundle["id"], from_bundle_ids=[bundle["id"]])
    assert merge_id is not None
    split_id = record_bundle_split(conn, clock, bundle_id=bundle["id"], signal_id=bundles_repo.get_members(conn, bundle["id"])[0])
    assert split_id is not None
    assert len(feedback_repo.list_feedback(conn)) == 3


def test_merged_cluster_supersedes_all_overlapping_active_bundles(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    a1 = (
        "Our accounting team wastes hours every week manually reconciling invoices inside spreadsheets. "
        "The billing software offers no automation, so staff retype payment records by hand."
    )
    a2 = (
        "Our accounting team wastes hours every week manually reconciling invoices inside spreadsheets. "
        "The billing software offers no automation, so staff retype payment records by hand daily."
    )
    b1 = (
        "Clinic nurses struggle daily with a clunky scheduling platform that drops patient reminders. "
        "Front desk coordinators phone each family and rewrite appointment changes onto paper every day."
    )
    b2 = (
        "Clinic nurses struggle daily with a clunky scheduling platform that drops patient reminders. "
        "Front desk coordinators phone each family and rewrite appointment changes onto paper each day."
    )
    rows = [
        ("a1", a1, "alice"),
        ("a2", a2, "bob"),
        ("b1", b1, "carol"),
        ("b2", b2, "dave"),
    ]
    for external_id, body, author in rows:
        insert_hn_raw(conn, clock, source["id"], external_id=external_id, body=body, author=author)
    run_process(conn, clock=clock, settings=settings, limit=10)
    first = build_bundles(conn, clock=clock, settings=settings)
    assert first.clusters_created == 2
    active_before = [b for b in bundles_repo.list_bundles(conn) if b["status"] == "active"]
    assert len(active_before) == 2
    ids = {
        row["external_id"]: int(row["nid"])
        for row in conn.execute(
            """
            SELECT r.external_id, n.id AS nid
            FROM normalized_signals n JOIN raw_signals r ON r.id = n.raw_id
            WHERE r.source_id = ?
            """,
            (source["id"],),
        ).fetchall()
    }
    assert relations_repo.insert_relation(
        conn,
        from_signal_id=ids["a2"],
        to_signal_id=ids["b2"],
        rel_type="similar_to",
        score=0.6,
        algorithm_version="sim-v1",
        create_time=clock.now_iso(),
    )
    second = build_bundles(conn, clock=clock, settings=settings)
    assert second.clusters_created == 1
    assert second.superseded == 2
    active = [b for b in bundles_repo.list_bundles(conn) if b["status"] == "active"]
    assert len(active) == 1
    assert set(bundles_repo.get_members(conn, active[0]["id"])) == set(ids.values())
    for old in active_before:
        assert bundles_repo.get_bundle(conn, old["id"])["status"] == "superseded"


def test_single_bundle_requires_e2_or_purchase_intent(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    insert_hn_raw(
        conn,
        clock,
        source["id"],
        external_id="e0",
        body="Our company needs to build an automated invoice integration for our team and internal reporting workflows.",
        author="alice",
    )
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 0
    assert bundles_repo.list_bundles(conn) == []


def test_e2_without_commercial_tag_does_not_create_single(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    body = "Our team currently uses a spreadsheet to track customer orders, and the entries are often wrong."
    assert match_fast_track(body, "en", load_routing_rules("rules/routing.yaml")) is None
    insert_hn_raw(conn, clock, source["id"], external_id="e2-direct", body=body, author="alice")
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 0
    assert stats.jobs_created == 0
    assert bundles_repo.list_bundles(conn) == []


def test_e2_with_commercial_tag_creates_single_once(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    body = (
        "Our team pays $400 a month for a spreadsheet subscription to track customer orders every week, "
        "and the entries are often wrong."
    )
    assert match_fast_track(body, "en", load_routing_rules("rules/routing.yaml")) is None
    insert_hn_raw(conn, clock, source["id"], external_id="e2-commercial", body=body, author="alice")
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 1
    assert stats.jobs_created == 1
    bundles = bundles_repo.list_bundles(conn)
    assert len(bundles) == 1
    assert bundles[0]["bundle_type"] == "single"
    assert bundles[0]["max_e_grade"] == "E2"

    again = build_bundles(conn, clock=clock, settings=settings)
    assert again.singles_created == 0
    assert again.jobs_created == 0
    assert len(bundles_repo.list_bundles(conn)) == 1


def test_e3_creates_single_without_routing(conn, clock, settings):
    source = make_source(conn, clock, key="hn")
    body = (
        "We are seeking suppliers for an annual contract and request proposals for our warehouse "
        "operations and reporting."
    )
    insert_hn_raw(conn, clock, source["id"], external_id="e3-direct", body=body, author="alice")
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 1
    bundles = bundles_repo.list_bundles(conn)
    assert bundles[0]["bundle_type"] == "single"
    assert bundles[0]["max_e_grade"] == "E3"


def test_build_caps_pending_jobs_and_marks_excess_backlog(conn, clock, settings, capsys):
    source = make_source(conn, clock, key="hn")
    body_template = (
        "We are seeking suppliers for an annual contract and request proposals for warehouse "
        "operations, budget $5000 for vendor services, project {i}."
    )
    for i in range(200):
        insert_hn_raw(
            conn,
            clock,
            source["id"],
            external_id=f"cap-{i}",
            body=body_template.format(i=i),
            author=f"user{i}",
        )
    run_process(conn, clock=clock, settings=settings, limit=500)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 200
    assert stats.jobs_created == 200
    assert stats.jobs_backlogged == 80
    pending = conn.execute(
        "SELECT COUNT(*) FROM analysis_jobs WHERE status = 'pending'"
    ).fetchone()[0]
    backlog_jobs = conn.execute(
        "SELECT COUNT(*) FROM analysis_jobs WHERE status = 'backlog'"
    ).fetchone()[0]
    backlog_bundles = conn.execute(
        "SELECT COUNT(*) FROM signal_bundles WHERE status = 'backlog'"
    ).fetchone()[0]
    assert pending == 120
    assert backlog_jobs == 80
    assert backlog_bundles == 80
    # All kept jobs have priority_key >= every backlogged job.
    kept_min = conn.execute(
        "SELECT MIN(priority_key) FROM analysis_jobs WHERE status = 'pending'"
    ).fetchone()[0]
    dropped_max = conn.execute(
        "SELECT MAX(priority_key) FROM analysis_jobs WHERE status = 'backlog'"
    ).fetchone()[0]
    assert kept_min >= dropped_max
    log = capsys.readouterr().err
    assert "bundle_jobs_backlogged" in log
    assert '"jobs_created": 200' in log
    assert '"max_jobs_per_build": 120' in log

    # Backlogged jobs are old in the queue but must not trigger stale-pending health alerts.
    from sie.clock import FixedClock
    from sie.db import transaction

    with transaction(conn):
        conn.execute(
            "UPDATE analysis_jobs SET create_time = '2026-12-17T09:00:00Z' WHERE status = 'backlog'"
        )
    report = check_health(conn, clock)
    assert "old_pending_jobs" not in {issue.code for issue in report.issues}


def _insert_review(conn, clock, source_id, *, external_id, body, author, url):
    import hashlib
    import json as _json

    from sie.repositories import sources as sources_repo

    payload = {
        "external_id": external_id,
        "title": "review",
        "body": body,
        "author_name": author,
        "published_at": "2026-12-17T10:00:00Z",
        "source_url": url,
        "content_type": "review",
    }
    payload_json = _json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    sources_repo.insert_raw_signal(
        conn,
        {
            "source_id": source_id,
            "external_id": external_id,
            "url": url,
            "published_at": "2026-12-17T10:00:00Z",
            "fetched_at": clock.now_iso(),
            "http_status": 200,
            "content_hash": hashlib.sha256(payload_json.encode()).hexdigest(),
            "payload_json": payload_json,
        },
    )


def test_review_clusters_group_same_page_across_categories_and_skip_excluded(conn, clock, settings):
    source = make_source(conn, clock, key="appstore_cn", kind="feed", display_name="App Store")
    url = "https://itunes.apple.com/cn/review?id=999000111&type=Purple%20Software"
    _insert_review(
        conn,
        clock,
        source["id"],
        external_id="r1",
        body="商家背锅，买家退款不退货，还要赔货款物流，扣虚假物流费。",
        author="alice",
        url=url,
    )
    _insert_review(
        conn,
        clock,
        source["id"],
        external_id="r2",
        body="垃圾平台纵容无理由退款，还乱扣钱，商家申诉无门。",
        author="bob",
        url=url,
    )
    run_process(conn, clock=clock, settings=settings, limit=10)
    rows = conn.execute(
        """
        SELECT p.signal_id, p.filter_status, p.category_json
        FROM processing_results p ORDER BY p.signal_id
        """
    ).fetchall()
    assert len(rows) == 2
    assert all(row["filter_status"] == "accepted" for row in rows)
    assert rows[0]["category_json"] != rows[1]["category_json"]

    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.clusters_created == 1
    clusters = [b for b in bundles_repo.list_bundles(conn) if b["bundle_type"] == "cluster"]
    assert len(clusters) == 1
    assert len(bundles_repo.get_members(conn, clusters[0]["id"])) == 2

    # Excluding a signal keeps it out of future bundling without deleting raw rows.
    signal_id = int(rows[0]["signal_id"])
    conn.execute(
        "INSERT INTO excluded_signals (signal_id, reason, create_time) VALUES (?, 'test', ?)",
        (signal_id, clock.now_iso()),
    )
    accepted_ids = {int(row["id"]) for row in rules_repo.accepted_signals_with_rules(conn)}
    assert signal_id not in accepted_ids
    assert int(rows[1]["signal_id"]) in accepted_ids


E0_BODY = (
    "Our company needs to build an automated invoice integration for our team "
    "and internal reporting workflows."
)


def test_content_route_e0_creates_single_bundle_and_job(conn, clock, settings):
    source = make_source(conn, clock, key="huxiu_rss", kind="feed", route="content")
    insert_hn_raw(conn, clock, source["id"], external_id="content-e0", body=E0_BODY, author="alice")
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 1
    assert stats.jobs_created == 1
    bundles = bundles_repo.list_bundles(conn)
    assert len(bundles) == 1
    assert bundles[0]["bundle_type"] == "single"
    assert bundles[0]["max_e_grade"] == "E0"
    jobs = jobs_repo.list_jobs(conn, "pending")
    assert len(jobs) == 1
    assert jobs[0]["bundle_id"] == bundles[0]["id"]


def test_demand_route_e0_does_not_create_bundle(conn, clock, settings):
    source = make_source(conn, clock, key="hn", kind="api", route="demand")
    insert_hn_raw(conn, clock, source["id"], external_id="demand-e0", body=E0_BODY, author="alice")
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 0
    assert stats.jobs_created == 0
    assert bundles_repo.list_bundles(conn) == []


def test_mixed_route_cluster_keeps_existing_cluster_logic(conn, clock, settings):
    demand = make_source(conn, clock, key="hn", kind="api", route="demand")
    content = make_source(conn, clock, key="huxiu_rss", kind="feed", route="content")
    body_a = (
        "Our accounting team wastes hours every week manually reconciling invoices in spreadsheets "
        "and retyping payment records."
    )
    body_b = (
        "Our accounting team wastes hours every week manually reconciling invoices in spreadsheets "
        "and retyping payment records daily."
    )
    insert_hn_raw(
        conn,
        clock,
        demand["id"],
        external_id="mixed-route-a",
        body=body_a,
        author="alice",
        url="https://news.ycombinator.com/item?id=101",
    )
    insert_hn_raw(
        conn,
        clock,
        content["id"],
        external_id="mixed-route-b",
        body=body_b,
        author="bob",
        url="https://www.huxiu.com/article/101",
    )
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings, window="14d", min_members=2)
    assert stats.clusters_created == 1
    assert stats.singles_created == 0
    assert stats.jobs_created == 1
    bundles = bundles_repo.list_bundles(conn)
    assert len(bundles) == 1
    assert bundles[0]["bundle_type"] == "cluster"
    assert len(bundles_repo.get_members(conn, bundles[0]["id"])) == 2


def test_content_daily_job_limit_caps_and_prioritizes(conn, clock, settings):
    from datetime import datetime, timezone

    settings.content_daily_job_limit = 1
    source = make_source(conn, clock, key="huxiu_rss", kind="feed", route="content")
    insert_hn_raw(conn, clock, source["id"], external_id="cap-e0", body=E0_BODY, author="alice")
    insert_hn_raw(
        conn,
        clock,
        source["id"],
        external_id="cap-e2",
        body=(
            "Our team pays $400 a month for a spreadsheet subscription to track customer orders "
            "every week, and the entries are often wrong."
        ),
        author="bob",
    )
    run_process(conn, clock=clock, settings=settings, limit=10)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 1
    assert stats.jobs_created == 1
    bundles = bundles_repo.list_bundles(conn)
    assert len(bundles) == 1
    assert bundles[0]["max_e_grade"] == "E2"

    # Same day rebuild must not add more content single jobs beyond the cap.
    again = build_bundles(conn, clock=clock, settings=settings)
    assert again.singles_created == 0
    assert again.jobs_created == 0

    # Next local day the cap resets and the remaining E0 content signal can be bundled.
    clock.set(datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc))
    next_day = build_bundles(conn, clock=clock, settings=settings)
    assert next_day.singles_created == 1
    assert any(b["max_e_grade"] == "E0" for b in bundles_repo.list_bundles(conn))


def test_content_per_source_daily_limit_caps_huxiu_but_allows_other_sources(conn, clock, settings):
    from datetime import datetime, timezone

    settings.content_daily_job_limit = 2
    huxiu = make_source(
        conn,
        clock,
        key="huxiu_rss",
        kind="feed",
        route="content",
        content_daily_job_limit=1,
    )
    woshipm = make_source(conn, clock, key="woshipm_rss", kind="feed", route="content")
    insert_hn_raw(
        conn, clock, huxiu["id"], external_id="huxiu-high-1",
        body="Our team pays $400 a month for a spreadsheet subscription to track customer orders every week, and the entries are often wrong.",
        author="alice",
    )
    insert_hn_raw(
        conn, clock, huxiu["id"], external_id="huxiu-high-2",
        body="We spend $500 monthly on a legacy billing service that keeps losing our invoices and support is slow.",
        author="bob",
    )
    insert_hn_raw(conn, clock, woshipm["id"], external_id="woshipm-low", body=E0_BODY, author="carol")
    run_process(conn, clock=clock, settings=settings, limit=20)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 2
    assert stats.jobs_created == 2

    rows = conn.execute(
        """
        SELECT s.source_key, COUNT(*) AS n
        FROM signal_bundles b
        JOIN bundle_members bm ON bm.bundle_id = b.id
        JOIN normalized_signals n ON n.id = bm.signal_id
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        WHERE b.bundle_type = 'single'
        GROUP BY s.source_key
        """
    ).fetchall()
    counts = {row["source_key"]: row["n"] for row in rows}
    assert counts == {"huxiu_rss": 1, "woshipm_rss": 1}

    again = build_bundles(conn, clock=clock, settings=settings)
    assert again.singles_created == 0

    clock.set(datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc))
    next_day = build_bundles(conn, clock=clock, settings=settings)
    assert next_day.singles_created == 1


def test_content_selection_round_robins_sources_and_respects_burst_headroom(conn, clock, settings):
    settings.content_daily_job_limit = 2
    burst = make_source(
        conn,
        clock,
        key="simon_willison_rss",
        kind="feed",
        route="content",
        content_daily_job_limit=10,
    )
    deep = make_source(
        conn,
        clock,
        key="latent_space_rss",
        kind="feed",
        route="content",
        content_daily_job_limit=8,
    )
    insert_hn_raw(
        conn,
        clock,
        burst["id"],
        external_id="burst-high-1",
        body=(
            "Our team pays $400 a month for a spreadsheet subscription to track customer orders "
            "every week, and the entries are often wrong."
        ),
        author="alice",
    )
    insert_hn_raw(
        conn,
        clock,
        burst["id"],
        external_id="burst-high-2",
        body="We spend $500 monthly on a legacy billing service that keeps losing our invoices and support is slow.",
        author="bob",
    )
    insert_hn_raw(
        conn,
        clock,
        deep["id"],
        external_id="deep-low",
        body=(
            "Our small accounting firm manually reconciles invoices every week and it takes "
            "too much time for our staff."
        ),
        author="carol",
    )
    run_process(conn, clock=clock, settings=settings, limit=20)
    stats = build_bundles(conn, clock=clock, settings=settings)
    assert stats.singles_created == 2
    rows = conn.execute(
        """
        SELECT s.source_key, COUNT(*) AS n
        FROM signal_bundles b
        JOIN bundle_members bm ON bm.bundle_id = b.id
        JOIN normalized_signals n ON n.id = bm.signal_id
        JOIN raw_signals r ON r.id = n.raw_id
        JOIN sources s ON s.id = r.source_id
        WHERE b.bundle_type = 'single'
        GROUP BY s.source_key
        """
    ).fetchall()
    counts = {row["source_key"]: row["n"] for row in rows}
    assert counts == {"simon_willison_rss": 1, "latent_space_rss": 1}
