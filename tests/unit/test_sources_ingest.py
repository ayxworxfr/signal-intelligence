from __future__ import annotations

import json
import time

import httpx
import pytest

from conftest import make_source
from sie.errors import BusinessError, ConfigError
from sie.repositories import sources as sources_repo
from sie.sources.appstore import AppStoreAdapter
from sie.sources.github import GitHubAdapter
from sie.sources.hn import HNAdapter
from sie.sources.http import HttpClient, RequestBudget
from sie.sources.ingest import collect_source
from sie.sources.service import (
    add_sources_from_file,
    set_enabled,
    test_source as run_source_test,
    update_source,
    update_sources_from_file,
)
from sie.sources.stackexchange import StackExchangeAdapter


def _client(handler, *, timeout=20.0):
    transport = httpx.MockTransport(handler)
    http = HttpClient(client=httpx.Client(transport=transport), timeout=timeout)
    return http


def test_source_service_add_duplicate_enable_disable(conn, clock, settings):
    source = make_source(conn, clock)
    assert source["source_key"] == "hn"
    with pytest.raises(BusinessError):
        make_source(conn, clock)
    disabled = set_enabled(conn, clock, source_key="hn", enabled=False)
    assert disabled["enabled"] is False
    row = sources_repo.get_source(conn, "hn")
    assert row["enabled"] == 0
    set_enabled(conn, clock, source_key="hn", enabled=True)
    assert sources_repo.get_source(conn, "hn")["enabled"] == 1


def test_source_add_dry_run_and_missing_terms(conn, clock):
    from sie.sources.service import add_source

    before = len(sources_repo.list_sources(conn))
    dry = add_source(
        conn,
        clock,
        data={
            "source_key": "hn2",
            "display_name": "HN2",
            "kind": "api",
            "schedule": {"kind": "interval", "minutes": 60},
            "terms_url": "https://example.test/terms",
            "verified_at": "2026-12-17",
        },
        dry_run=True,
    )
    assert dry["id"] is None
    assert len(sources_repo.list_sources(conn)) == before
    with pytest.raises(ConfigError):
        add_source(
            conn,
            clock,
            data={
                "source_key": "bad",
                "display_name": "Bad",
                "kind": "api",
                "schedule": {"kind": "interval", "minutes": 5},
            },
        )


def test_yaml_import_and_duplicate(tmp_path, conn, clock, settings):
    yaml_path = tmp_path / "sources.yaml"
    yaml_path.write_text(
        """
- source_key: hn
  display_name: HN
  kind: api
  schedule: {kind: interval, minutes: 60}
  terms_url: https://example.test/terms
  verified_at: "2026-12-17"
  allows_automation: true
  allows_llm: true
""",
        encoding="utf-8",
    )
    result = add_sources_from_file(conn, clock, path=yaml_path)
    assert len(result) == 1
    with pytest.raises(BusinessError):
        add_sources_from_file(conn, clock, path=yaml_path)
    rows = sources_repo.list_sources(conn)
    assert len(rows) == 1


def test_source_update_changes_config_and_preserves_runtime_enabled(conn, clock):
    source = make_source(
        conn,
        clock,
        key="hn",
        enabled=False,
        config={"queries": ["old"]},
        schedule={"kind": "interval", "minutes": 60},
    )
    sources_repo.update_source_runtime(
        conn,
        int(source["id"]),
        last_run_at="2026-12-17T10:00:00Z",
        next_run_at="2026-12-17T13:00:00Z",
        update_time="2026-12-17T10:00:00Z",
    )
    before = sources_repo.get_source(conn, "hn")
    changes = {
        "config": {"queries": ["new-a", "new-b"]},
        "schedule": {"kind": "interval", "minutes": 120},
        "quota_limit": 200,
        "quota_window_sec": 1200,
        "terms_url": "https://example.test/new-terms",
        "verified_at": "2026-12-18",
    }
    dry = update_source(conn, clock, source_key="hn", data=changes, dry_run=True)
    assert dry["config"] == changes["config"]
    assert dry["schedule"] == changes["schedule"]
    assert sources_repo.get_source(conn, "hn")["config"] == {"queries": ["old"]}

    updated = update_source(conn, clock, source_key="hn", data=changes)
    assert updated["config"] == changes["config"]
    assert updated["schedule"] == changes["schedule"]
    assert updated["quota_limit"] == 200
    assert updated["quota_window_sec"] == 1200
    assert updated["terms_url"] == changes["terms_url"]
    assert updated["verified_at"] == changes["verified_at"]
    assert updated["enabled"] == before["enabled"] == 0
    assert updated["last_run_at"] == before["last_run_at"] == "2026-12-17T10:00:00Z"
    assert updated["next_run_at"] == before["next_run_at"] == "2026-12-17T13:00:00Z"
    assert updated["create_time"] == before["create_time"]
    assert updated["update_time"] == clock.now_iso()

    with pytest.raises(BusinessError):
        update_source(conn, clock, source_key="missing", data={"config": {}})
    with pytest.raises(ConfigError):
        update_source(conn, clock, source_key="hn", data={"schedule": {"kind": "interval", "minutes": 0}})


def test_source_update_from_file_preserves_enabled(conn, clock, tmp_path):
    make_source(conn, clock, key="hn", enabled=False, config={"queries": ["old"]})
    yaml_path = tmp_path / "sources.yaml"
    yaml_path.write_text(
        """
- source_key: hn
  display_name: HN Updated
  kind: api
  enabled: true
  schedule: {kind: interval, minutes: 90}
  quota_limit: 321
  quota_window_sec: 1800
  terms_url: https://example.test/terms-new
  verified_at: "2026-12-18"
  config:
    queries: ["file-query"]
""",
        encoding="utf-8",
    )
    results = update_sources_from_file(conn, clock, path=yaml_path)
    assert len(results) == 1
    assert results[0]["display_name"] == "HN Updated"
    assert results[0]["config"] == {"queries": ["file-query"]}
    assert results[0]["schedule"] == {"kind": "interval", "minutes": 90}
    assert results[0]["quota_limit"] == 321
    assert results[0]["enabled"] == 0


def test_source_content_daily_job_limit_validation(conn, clock):
    with pytest.raises(ConfigError, match="content_daily_job_limit"):
        make_source(
            conn, clock, key="bad_content", kind="feed", route="content",
            config={"content_daily_job_limit": -1},
        )
    source = make_source(
        conn, clock, key="capped_content", kind="feed", route="content",
        config={"content_daily_job_limit": 6},
    )
    assert source["config"]["content_daily_job_limit"] == 6
    assert source["route"] == "content"


def test_hn_collect_and_duplicates(conn, clock, settings):
    source = make_source(conn, clock)
    count = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        count["n"] += 1
        assert request.url.params["tags"] == "(comment,story)"
        return httpx.Response(
            200,
            json={
                "hits": [
                    {"objectID": "1", "title": "t1", "comment_text": "<p>hello world long enough</p>", "author": "a", "created_at": "2026-12-17T10:00:00Z", "created_at_i": 100},
                    {"objectID": "2", "title": "t2", "story_text": "story", "author": "b", "created_at": "2026-12-17T10:01:00Z", "created_at_i": 101},
                    {"objectID": "1", "title": "dup", "comment_text": "dup", "author": "a", "created_at": "2026-12-17T10:00:00Z", "created_at_i": 100},
                ],
                "nbPages": 1,
            },
        )

    stats = collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=200)
    assert stats.status == "ok"
    assert stats.fetched == 2
    assert stats.inserted == 2
    assert stats.duplicate == 0
    assert count["n"] == 1
    runs = sources_repo.list_source_runs(conn)
    assert len(runs) == 1 and runs[0]["status"] == "ok"

    stats2 = collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=200)
    assert stats2.inserted == 0
    assert stats2.duplicate == 2
    assert len(sources_repo.list_raw_signals(conn)) == 2
    assert len(sources_repo.list_source_runs(conn)) == 2


def test_hn_pagination_does_not_filter_by_previous_page_max(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        config={"queries": ["q1"], "tags": ["comment"], "hits_per_page": 2},
    )
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen.append(params)
        page = int(params["page"])
        if page == 0:
            hits = [
                {"objectID": "1", "comment_text": "first page body", "created_at_i": 100},
                {"objectID": "2", "comment_text": "first page body two", "created_at_i": 99},
            ]
        elif page == 1:
            hits = [
                {"objectID": "3", "comment_text": "second page body", "created_at_i": 98},
                {"objectID": "4", "comment_text": "second page body two", "created_at_i": 97},
            ]
        else:
            hits = []
        return httpx.Response(200, json={"hits": hits, "nbPages": 2})

    stats = collect_source(
        conn,
        source=source,
        adapter=HNAdapter(),
        clock=clock,
        settings=settings,
        http_client=_client(handler),
        limit=4,
    )
    assert stats.status == "ok"
    assert stats.fetched == 4
    assert [p["page"] for p in seen] == ["0", "1"]
    assert all(params["numericFilters"].startswith("created_at_i>") for params in seen)


def test_hn_network_error_no_partial_raw(conn, clock, settings):
    source = make_source(conn, clock)

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom", request=request)

    stats = collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=10)
    assert stats.status == "failed"
    assert stats.inserted == 0
    assert sources_repo.list_raw_signals(conn) == []
    run = sources_repo.list_source_runs(conn)[0]
    assert run["status"] == "failed"
    assert "Authorization" not in (run["error_excerpt"] or "")


def test_hn_quota_exhausted_partial_keeps_first_page(conn, clock, settings):
    source = make_source(conn, clock, config={"hits_per_page": 2, "queries": ["alt"], "tags": ["comment"]})
    source["quota_limit"] = 1
    source["quota_window_sec"] = 3600

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(dict(request.url.params).get("page", "0"))
        if page == 0:
            return httpx.Response(200, json={"hits": [
                {"objectID": "1", "title": "t1", "comment_text": "a", "created_at_i": 1},
                {"objectID": "2", "title": "t2", "comment_text": "b", "created_at_i": 2},
            ], "nbPages": 2})
        return httpx.Response(200, json={"hits": [], "nbPages": 2})

    stats = collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=200)
    assert stats.status == "partial"
    assert stats.inserted == 2
    assert stats.request_count == 1
    assert sources_repo.list_source_runs(conn)[0]["cursor_json"] is not None


def test_hn_dry_run_no_network(conn, clock, settings):
    source = make_source(conn, clock)
    called = {"n": 0}

    def handler(request):
        called["n"] += 1
        return httpx.Response(200, json={})

    stats = collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), dry_run=True)
    assert stats.status == "dry_run"
    assert called["n"] == 0
    assert sources_repo.list_source_runs(conn) == []


def test_source_test_failure_warns_without_disabling(conn, clock, settings):
    make_source(conn, clock)

    def handler(request):
        raise httpx.ConnectError("no network", request=request)

    result = run_source_test(conn, clock, source_key="hn", settings=settings, http_client=_client(handler))
    assert result.ok is False
    assert sources_repo.get_source(conn, "hn")["enabled"] == 1


def test_hn_since_filter_uses_max_of_14_days_and_cursor(conn, clock, settings):
    source = make_source(conn, clock, config={"queries": ["q1"], "tags": ["comment"], "hits_per_page": 2})
    seen: list[dict] = []
    ts = {"value": int(time.time()) - 3600}

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen.append(params)
        return httpx.Response(200, json={"hits": [
            {"objectID": "1", "comment_text": "body", "created_at_i": ts["value"]},
        ], "nbPages": 1})

    collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=10)
    assert seen[0]["numericFilters"].startswith("created_at_i>")

    seen.clear()
    collect_source(conn, source=source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=10)
    # cursor (now - 1h) is newer than now - 14d, so it wins
    assert int(seen[0]["numericFilters"].split(">")[1]) == ts["value"]

    seen.clear()
    old_source = make_source(conn, clock, key="hn_old", config={"queries": ["q1"], "tags": ["comment"], "hits_per_page": 2})
    ts["value"] = int(time.time()) - 20 * 24 * 3600
    collect_source(conn, source=old_source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=10)
    seen.clear()
    before = int(time.time()) - 14 * 24 * 3600
    collect_source(conn, source=old_source, adapter=HNAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=10)
    after = int(time.time()) - 14 * 24 * 3600
    assert before <= int(seen[0]["numericFilters"].split(">")[1]) <= after


def test_hn_fallback_query_runs_when_phrase_query_is_sparse(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        config={
            "queries": ["rare phrase"],
            "fallback_queries": [{"query": "", "tags": ["ask_hn"]}],
            "tags": ["comment"],
            "hits_per_page": 2,
        },
    )
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen.append(params)
        if params["tags"] == "ask_hn":
            return httpx.Response(200, json={"hits": [
                {"objectID": "10", "title": "Ask HN: one", "created_at_i": 200},
                {"objectID": "11", "title": "Ask HN: two", "created_at_i": 201},
            ], "nbPages": 1})
        return httpx.Response(200, json={"hits": [
            {"objectID": "1", "comment_text": "sparse hit", "created_at_i": 100},
        ], "nbPages": 1})

    stats = collect_source(
        conn,
        source=source,
        adapter=HNAdapter(),
        clock=clock,
        settings=settings,
        http_client=_client(handler),
        limit=10,
    )
    assert stats.status == "ok"
    assert stats.inserted == 3
    assert len(seen) == 2
    assert seen[1]["query"] == ""
    assert seen[1]["tags"] == "ask_hn"


def test_stackexchange_restarts_at_page_one_and_increments_cursor(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        key="stackexchange",
        config={"sites": ["stackoverflow"], "queries": ["alt"], "pagesize": 2},
    )
    seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        seen.append(params)
        page = int(params.get("page", "1"))
        fromdate = int(params.get("fromdate", "0"))
        if fromdate <= 1700000003:
            if page == 1:
                items = [
                    {"question_id": 10, "link": "https://se/10", "creation_date": 1700000000},
                    {"question_id": 11, "link": "https://se/11", "creation_date": 1700000001},
                ]
                return httpx.Response(200, json={"items": items, "has_more": True})
            return httpx.Response(200, json={"items": [
                {"question_id": 12, "link": "https://se/12", "creation_date": 1700000002},
                {"question_id": 13, "link": "https://se/13", "creation_date": 1700000003},
            ], "has_more": False})
        return httpx.Response(200, json={"items": [
            {"question_id": 14, "link": "https://se/14", "creation_date": 1700000004},
            {"question_id": 15, "link": "https://se/15", "creation_date": 1700000005},
        ], "has_more": False})

    first = collect_source(conn, source=source, adapter=StackExchangeAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=4)
    assert first.inserted == 4
    assert first.cursor == {"last_creation_date": 1700000003, "page": 2}

    seen.clear()
    second = collect_source(conn, source=source, adapter=StackExchangeAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=4)
    assert second.inserted == 2
    assert second.duplicate == 0
    assert second.cursor == {"last_creation_date": 1700000005, "page": 1}
    assert [p["page"] for p in seen] == ["1"]
    assert all(int(p["fromdate"]) == 1700000004 for p in seen)


def test_stackexchange_pagination_and_quota_partial(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        key="stackexchange",
        config={"sites": ["stackoverflow"], "queries": ["alt"], "pagesize": 2},
    )
    pages = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        pages["n"] += 1
        params = dict(request.url.params)
        page = int(params.get("page", "1"))
        if page == 1:
            return httpx.Response(200, json={
                "items": [
                    {"question_id": 10, "title": "q1", "body": "<p>body one</p>", "link": "https://se/10", "creation_date": 1700000000, "owner": {"user_id": 1, "display_name": "u"}},
                    {"question_id": 11, "title": "q2", "body": "<p>body two</p>", "link": "https://se/11", "creation_date": 1700000001, "owner": {"user_id": 2, "display_name": "v"}},
                ],
                "has_more": True,
                "quota_remaining": 10,
            })
        return httpx.Response(200, json={"items": [], "has_more": True, "quota_remaining": 0})

    stats = collect_source(conn, source=source, adapter=StackExchangeAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=4)
    assert stats.status == "partial"
    assert stats.inserted == 2
    assert stats.request_count == 2


def test_appstore_skips_metadata_and_empty_feed(conn, clock, settings):
    source = make_source(conn, clock, key="appstore_cn", kind="feed", config={"country": "cn", "app_ids": ["123"]})

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "feed": {
                "entry": [
                    {"im:name": {"label": "App metadata"}},
                    {"id": {"label": "review-1"}, "title": {"label": "Great"}, "content": {"label": "This review body is long enough"}, "author": {"name": {"label": "A"}}, "updated": {"label": "2026-12-17T10:00:00Z"}, "link": {"attributes": {"href": "https://apps/1"}}, "im:rating": {"label": "5"}},
                    {"id": {"label": "review-2"}, "title": {"label": "Bad"}, "content": {"label": "This review body is also long enough"}, "author": {"name": {"label": "B"}}, "updated": {"label": "2026-12-17T11:00:00Z"}, "link": {"attributes": {"href": "https://apps/2"}}, "im:rating": {"label": "2"}},
                ]
            }
        })

    stats = collect_source(conn, source=source, adapter=AppStoreAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=10)
    assert stats.status == "ok"
    assert stats.inserted == 2
    empty_source = make_source(conn, clock, key="appstore_us", kind="feed", config={"app_ids": ["999"]})
    empty = collect_source(conn, source=empty_source, adapter=AppStoreAdapter(), clock=clock, settings=settings, http_client=_client(lambda r: httpx.Response(200, json={"feed": {}})), limit=10)
    assert empty.status == "ok"
    assert empty.inserted == 0


def test_appstore_filters_reviews_above_max_rating(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        key="appstore_filter",
        kind="feed",
        config={"country": "cn", "app_ids": ["123"], "max_rating": 3},
    )

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={
            "feed": {
                "entry": [
                    {"im:name": {"label": "App metadata"}},
                    {"id": {"label": "r5"}, "content": {"label": "five star review body long enough"}, "im:rating": {"label": "5"}},
                    {"id": {"label": "r4"}, "content": {"label": "four star review body long enough"}, "im:rating": {"label": "4"}},
                    {"id": {"label": "r3"}, "content": {"label": "three star review body long enough"}, "im:rating": {"label": "3"}},
                    {"id": {"label": "r1"}, "content": {"label": "one star review body long enough"}, "im:rating": {"label": "1"}},
                ]
            }
        })

    stats = collect_source(
        conn,
        source=source,
        adapter=AppStoreAdapter(),
        clock=clock,
        settings=settings,
        http_client=_client(handler),
        limit=10,
    )
    assert stats.status == "ok"
    assert stats.inserted == 2
    raw = conn.execute("SELECT external_id FROM raw_signals ORDER BY external_id").fetchall()
    assert [row[0] for row in raw] == ["r1", "r3"]


def test_github_requires_token_and_sets_accept_header(conn, clock, settings):
    source = make_source(conn, clock, key="github", enabled=False, config={"queries": ["x"]})
    called = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        called["n"] += 1
        assert request.headers.get("authorization") == "Bearer pat-test"
        assert request.headers.get("accept") == "application/vnd.github+json"
        return httpx.Response(200, json={"items": [
            {"id": 7, "title": "Need tool", "body": "body", "html_url": "https://github.com/a/b/issues/7", "created_at": "2026-12-17T10:00:00Z", "user": {"id": 1, "login": "u"}}
        ]})

    settings_no_token = settings
    settings_no_token.github_token = None
    stats = collect_source(conn, source=source, adapter=GitHubAdapter(), clock=clock, settings=settings_no_token, http_client=_client(handler), limit=10)
    assert stats.status == "failed"
    assert called["n"] == 0
    settings.github_token = "pat-test"
    stats2 = collect_source(conn, source=source, adapter=GitHubAdapter(), clock=clock, settings=settings, http_client=_client(handler), limit=10)
    assert stats2.status == "ok"
    assert stats2.inserted == 1


def test_github_401_failed(conn, clock, settings):
    settings.github_token = "pat-bad"
    source = make_source(conn, clock, key="github", enabled=False, config={"queries": ["x"]})
    stats = collect_source(conn, source=source, adapter=GitHubAdapter(), clock=clock, settings=settings, http_client=_client(lambda r: httpx.Response(401, json={"message": "Bad credentials"})), limit=10)
    assert stats.status == "failed"
    run = sources_repo.list_source_runs(conn)[0]
    assert run["error_excerpt"] == "HTTP 401"


def test_default_hn_queries_keep_phrase_quotes():
    from pathlib import Path
    import yaml

    root = Path(__file__).resolve().parents[2]
    config = yaml.safe_load((root / "config" / "sources.yaml").read_text(encoding="utf-8"))
    hn = next(item for item in config if item["source_key"] == "hn")
    assert hn["config"]["queries"] == [
        '"looking for an alternative to"',
        '"is there a service that"',
        '"can anyone recommend"',
    ]


def test_collect_source_blocks_reserved_test_urls_in_production(conn, clock, settings):
    from dataclasses import replace

    from sie.sources.base import RawCandidate

    class FakeAdapter:
        def __init__(self, candidates):
            self.candidates = candidates

        def fetch(self, ctx):
            from sie.sources.base import FetchResult

            return FetchResult(candidates=list(self.candidates))

    production = replace(settings, dataset="production")
    source = make_source(conn, clock, key="hn")
    adapter = FakeAdapter(
        [
            RawCandidate(external_id="1", url="https://jobs.example/jd/1", payload={"id": 1}),
            RawCandidate(external_id="2", url="https://news.ycombinator.com/item?id=2", payload={"id": 2}),
        ]
    )
    stats = collect_source(conn, source=source, adapter=adapter, clock=clock, settings=production, limit=10)
    assert stats.test_data_blocked == 1
    assert stats.inserted == 1
    assert stats.status == "partial"
    assert stats.error_excerpt and "test-data" in stats.error_excerpt
    rows = sources_repo.list_raw_signals(conn)
    assert len(rows) == 1
    assert rows[0]["url"] == "https://news.ycombinator.com/item?id=2"

    test_source = make_source(conn, clock, key="stackexchange")
    test_adapter = FakeAdapter(
        [RawCandidate(external_id="3", url="https://jobs.example/jd/3", payload={"id": 3})]
    )
    test_stats = collect_source(conn, source=test_source, adapter=test_adapter, clock=clock, settings=settings, limit=10)
    assert test_stats.test_data_blocked == 0
    assert test_stats.inserted == 1
    assert test_stats.status == "ok"
