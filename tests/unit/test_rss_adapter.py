from __future__ import annotations

from pathlib import Path

import httpx
import yaml

from conftest import make_source
from sie.process import run_process
from sie.repositories import sources as sources_repo
from sie.rules.service import load_all_rules
from sie.rules.tags import evaluate_tags
from sie.sources.http import HttpClient
from sie.sources.ingest import collect_source
from sie.sources.rss import RssAdapter, parse_rss_date
from sie.sources.service import resolve_adapter

ROOT = Path(__file__).resolve().parents[2]

FEED_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Test Feed</title>
    <item>
      <title><![CDATA[预算金额 180 万元采购项目]]></title>
      <link>https://36kr.com/p/1?f=rss</link>
      <guid>g-1</guid>
      <pubDate>2026-12-17 18:43:43  +0800</pubDate>
      <description><![CDATA[<p>预算金额：180.00万元。招标人：某市大数据局。项目：某政务系统采购项目招标公告，欢迎符合条件的供应商参加投标。</p>]]></description>
    </item>
    <item>
      <title>Second item</title>
      <link>https://36kr.com/p/2</link>
      <pubDate>Thu, 17 Dec 2026 10:00:00 GMT</pubDate>
      <content:encoded><![CDATA[<p>Hello &amp; <b>world</b></p>]]></content:encoded>
    </item>
    <item>
      <title>Missing identity</title>
      <pubDate>not a date</pubDate>
    </item>
  </channel>
</rss>
"""


def _rss_client(*, status: int = 200, body: str = FEED_XML):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            status,
            content=body.encode("utf-8"),
            headers={"content-type": "application/rss+xml; charset=utf-8"},
        )

    return HttpClient(client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_parse_rss_date_formats():
    assert parse_rss_date("2026-12-17 18:43:43  +0800") == "2026-12-17T10:43:43Z"
    assert parse_rss_date("Thu, 17 Dec 2026 10:00:00 GMT") == "2026-12-17T10:00:00Z"
    assert parse_rss_date("2026-12-17T18:43:43+08:00") == "2026-12-17T10:43:43Z"
    assert parse_rss_date("not a date") is None
    assert parse_rss_date(None) is None


def test_rss_adapter_parses_guid_link_html_and_dates(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        key="kr36_rss",
        kind="feed",
        config={"url": "https://www.36kr.com/feed"},
    )
    stats = collect_source(
        conn,
        source=source,
        adapter=RssAdapter(),
        clock=clock,
        settings=settings,
        http_client=_rss_client(),
        limit=10,
    )
    assert stats.status == "ok"
    assert stats.inserted == 2
    raw_rows = sources_repo.list_raw_signals(conn)
    assert len(raw_rows) == 2
    first = raw_rows[0]
    assert first["external_id"] == "g-1"
    assert first["url"] == "https://36kr.com/p/1?f=rss"
    assert first["published_at"] == "2026-12-17T10:43:43Z"
    assert "预算金额：180.00万元" in first["payload_json"]

    stats2 = collect_source(
        conn,
        source=source,
        adapter=RssAdapter(),
        clock=clock,
        settings=settings,
        http_client=_rss_client(),
        limit=10,
    )
    assert stats2.inserted == 0
    assert stats2.duplicate == 2

    processed = run_process(conn, clock=clock, settings=settings, limit=10)
    assert processed.normalized_created == 2
    normalized = conn.execute(
        "SELECT title, body, source_url, published_at, lang FROM normalized_signals ORDER BY id"
    ).fetchall()
    assert len(normalized) == 2
    assert normalized[0]["title"] == "预算金额 180 万元采购项目"
    assert normalized[0]["body"].startswith("预算金额：180.00万元。")
    assert "<p>" not in normalized[0]["body"]
    assert normalized[0]["source_url"] == "https://36kr.com/p/1?f=rss"
    assert normalized[0]["published_at"] == "2026-12-17T10:43:43Z"
    assert normalized[0]["lang"] == "zh"
    assert normalized[1]["body"] == "Hello & world"
    assert normalized[1]["published_at"] == "2026-12-17T10:00:00Z"
    statuses = {
        row["title"]: row["filter_status"]
        for row in conn.execute(
            "SELECT p.filter_status, n.title FROM processing_results p "
            "JOIN normalized_signals n ON n.id = p.signal_id"
        ).fetchall()
    }
    assert statuses["预算金额 180 万元采购项目"] == "accepted"
    assert statuses["Second item"] == "rejected"


def test_rss_invalid_xml_marks_run_failed(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        key="kr36_rss",
        kind="feed",
        config={"url": "https://www.36kr.com/feed"},
    )
    stats = collect_source(
        conn,
        source=source,
        adapter=RssAdapter(),
        clock=clock,
        settings=settings,
        http_client=_rss_client(body="<html>not a feed</html>"),
        limit=10,
    )
    assert stats.status == "failed"
    assert stats.inserted == 0
    assert sources_repo.list_source_runs(conn)[0]["status"] == "failed"
    assert sources_repo.list_raw_signals(conn) == []


def test_resolve_adapter_supports_rss_keys_and_kind():
    rss = resolve_adapter(
        {"source_key": "kr36_rss", "kind": "feed", "config": {"url": "https://www.36kr.com/feed"}}
    )
    assert isinstance(rss, RssAdapter)
    rss_by_kind = resolve_adapter({"source_key": "custom_feed", "kind": "rss", "config": {}})
    assert isinstance(rss_by_kind, RssAdapter)


def test_sources_yaml_defines_kr36_rss_feed():
    entries = yaml.safe_load((ROOT / "config" / "sources.yaml").read_text(encoding="utf-8"))
    kr36 = next(item for item in entries if item["source_key"] == "kr36_rss")
    assert kr36["kind"] == "feed"
    assert kr36["enabled"] is False
    assert kr36["schedule"]["minutes"] == 240
    assert kr36["config"]["url"] == "https://www.36kr.com/feed"
    assert kr36["terms_url"]
    appstore = next(item for item in entries if item["source_key"] == "appstore_cn")
    assert appstore["enabled"] is True
    assert appstore["schedule"]["minutes"] == 120
    assert appstore["config"]["max_rating"] == 3
    assert appstore["config"]["app_ids"] == [
        "869802614",
        "1229469444",
        "590217303",
        "6504617252",
        "1037725396",
    ]


ATOM_XML = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Atom Test Feed</title>
  <entry>
    <id>atom-1</id>
    <title>Atom entry one</title>
    <link rel="self" href="https://example.test/self/1"/>
    <link rel="alternate" href="https://example.test/posts/1"/>
    <published>2026-12-17T18:43:43+08:00</published>
    <updated>2026-12-17T19:00:00+08:00</updated>
    <summary>Summary &amp; details for the first entry.</summary>
  </entry>
  <entry>
    <id>atom-2</id>
    <title>Atom entry two</title>
    <link href="https://example.test/posts/2"/>
    <updated>2026-12-17T11:00:00Z</updated>
    <content type="html">&lt;p&gt;Content body &lt;b&gt;two&lt;/b&gt;&lt;/p&gt;</content>
  </entry>
  <entry>
    <title>Atom entry missing id and link</title>
  </entry>
</feed>
"""


def test_rss_adapter_supports_atom_entries(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        key="atom_feed",
        kind="feed",
        config={"url": "https://example.test/atom.xml"},
    )
    stats = collect_source(
        conn,
        source=source,
        adapter=RssAdapter(),
        clock=clock,
        settings=settings,
        http_client=_rss_client(body=ATOM_XML),
        limit=10,
    )
    assert stats.status == "ok"
    assert stats.inserted == 2
    rows = sources_repo.list_raw_signals(conn)
    assert [row["external_id"] for row in rows] == ["atom-1", "atom-2"]
    assert rows[0]["url"] == "https://example.test/posts/1"
    assert rows[0]["published_at"] == "2026-12-17T10:43:43Z"
    assert "Summary & details" in rows[0]["payload_json"]
    assert rows[1]["url"] == "https://example.test/posts/2"
    assert rows[1]["published_at"] == "2026-12-17T11:00:00Z"
    assert "Content body two" in rows[1]["payload_json"]


def test_rss_adapter_missing_channel_and_feed_is_invalid(conn, clock, settings):
    source = make_source(
        conn,
        clock,
        key="kr36_rss",
        kind="feed",
        config={"url": "https://www.36kr.com/feed"},
    )
    stats = collect_source(
        conn,
        source=source,
        adapter=RssAdapter(),
        clock=clock,
        settings=settings,
        http_client=_rss_client(body="<root><item/></root>"),
        limit=10,
    )
    assert stats.status == "failed"
    assert stats.inserted == 0


def test_chinese_tender_rules_mark_budget_and_supplier_evidence():
    rules = load_all_rules(ROOT / "rules")
    body = "预算金额：180.00万元。招标人：某市大数据局。项目：某政务系统采购项目招标公告，欢迎符合条件的供应商参加投标。"
    tags = {row["tag"]: row for row in evaluate_tags(body, "zh", rules["tags"])}
    assert tags["budget_evidence"]["value"] == "true"
    assert tags["budget_evidence"]["rule_id"] in {"budget_amount_zh", "budget_zh"}
    assert tags["supplier_seeking"]["value"] == "true"
    assert tags["supplier_seeking"]["rule_id"] in {"tender_notice_zh", "supplier_seeking_zh"}
