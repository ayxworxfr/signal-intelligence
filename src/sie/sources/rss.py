"""Generic RSS 2.0 / Atom feed adapter built on the standard library XML parser."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from ..errors import AdapterError
from ..normalize import strip_html
from .base import DeadlineExceeded, FetchContext, FetchResult, RawCandidate, RequestLimitError

_ATOM_NS = "http://www.w3.org/2005/Atom"
_ATOM_FEED = f"{{{_ATOM_NS}}}feed"
_ATOM_LINK = f"{{{_ATOM_NS}}}link"
_CONTENT_ENCODED = "{http://purl.org/rss/1.0/modules/content/}encoded"


def _clean_text(value: str | None) -> str:
    return " ".join(str(value or "").split())


def _atom_tag(name: str) -> str:
    return f"{{{_ATOM_NS}}}{name}"


def _find_child(element: ET.Element, name: str) -> ET.Element | None:
    child = element.find(_atom_tag(name))
    if child is not None:
        return child
    return element.find(name)


def _find_children(element: ET.Element, name: str) -> list[ET.Element]:
    children = element.findall(_atom_tag(name))
    if children:
        return children
    return element.findall(name)


def _find_child_text(element: ET.Element, name: str) -> str:
    child = _find_child(element, name)
    return _clean_text(child.text if child is not None else "")


def _element_text(element: ET.Element | None) -> str:
    if element is None:
        return ""
    return _clean_text("".join(element.itertext()))


def parse_rss_date(value: str | None) -> str | None:
    """Parse RFC 822 or common feed date formats into UTC ISO8601."""
    text = " ".join(str(value or "").split())
    if not text:
        return None
    parsed: datetime | None = None
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        parsed = None
    if parsed is None:
        for fmt in (
            "%Y-%m-%d %H:%M:%S %z",
            "%Y-%m-%d %H:%M:%S%z",
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%dT%H:%M:%S%z",
            "%Y-%m-%dT%H:%M:%S",
        ):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                continue
    if parsed is None:
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _item_link(item: ET.Element) -> str:
    link = _clean_text(item.findtext("link"))
    if link:
        return link
    atom_link = item.find(_ATOM_LINK)
    if atom_link is not None:
        return _clean_text(atom_link.get("href"))
    return ""


def _atom_link(entry: ET.Element) -> str:
    for link in _find_children(entry, "link"):
        rel = (link.get("rel") or "alternate").strip().lower()
        if rel != "alternate":
            continue
        href = _clean_text(link.get("href"))
        if href:
            return href
    return ""


def _add_candidate(
    candidates: list[RawCandidate],
    seen: set[str],
    *,
    external_id: str,
    title: str,
    body: str,
    link: str,
    published_at: str | None,
    guid: str,
    status_code: int,
) -> None:
    if not external_id or external_id in seen:
        return
    seen.add(external_id)
    payload = {
        "external_id": external_id,
        "title": title,
        "body": body,
        "source_url": link or None,
        "published_at": published_at,
        "content_type": "post",
        "metadata": {"guid": guid or None},
    }
    candidates.append(
        RawCandidate(
            external_id=external_id,
            url=link or None,
            published_at=published_at,
            payload=payload,
            http_status=status_code,
            title=title,
            body=body,
            content_type="post",
        )
    )


class RssAdapter:
    """Collect items from a configured RSS 2.0 or Atom feed URL."""

    def fetch(self, ctx: FetchContext) -> FetchResult:
        config = ctx.source.get("config") or {}
        url = str(config.get("url") or config.get("feed_url") or "").strip()
        if not url:
            raise AdapterError("RSS source requires config.url", code="config_error")

        candidates: list[RawCandidate] = []
        seen: set[str] = set()
        error_count = 0
        partial_reason: str | None = None
        try:
            response = ctx.http.get_text(
                url,
                headers={"Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.1"},
            )
            if not response.text:
                raise AdapterError("empty RSS response", code="invalid_response")
            try:
                root = ET.fromstring(response.text)
            except ET.ParseError as exc:
                raise AdapterError("invalid RSS XML", code="invalid_response") from exc

            channel = root.find("channel")
            atom_feed = root if root.tag in {_ATOM_FEED, "feed"} else root.find(_ATOM_FEED)
            if channel is None and atom_feed is None:
                raise AdapterError("invalid RSS/Atom feed: missing channel or feed", code="invalid_response")

            if atom_feed is not None:
                for entry in _find_children(atom_feed, "entry"):
                    if len(candidates) >= ctx.limit:
                        break
                    title = _element_text(_find_child(entry, "title"))
                    link = _atom_link(entry)
                    atom_id = _clean_text(_find_child_text(entry, "id"))
                    external_id = atom_id or link
                    if not external_id:
                        error_count += 1
                        continue
                    raw_body = (
                        _element_text(_find_child(entry, "summary"))
                        or _element_text(_find_child(entry, "content"))
                    )
                    body = strip_html(raw_body)
                    date_text = _find_child_text(entry, "published") or _find_child_text(entry, "updated")
                    published_at = parse_rss_date(date_text)
                    _add_candidate(
                        candidates,
                        seen,
                        external_id=external_id,
                        title=title,
                        body=body,
                        link=link,
                        published_at=published_at,
                        guid=atom_id,
                        status_code=response.status_code,
                    )
            else:
                assert channel is not None
                for item in channel.findall("item"):
                    if len(candidates) >= ctx.limit:
                        break
                    title = _clean_text(item.findtext("title"))
                    link = _item_link(item)
                    guid = _clean_text(item.findtext("guid"))
                    external_id = guid or link
                    if not external_id:
                        error_count += 1
                        continue
                    raw_body = item.findtext(_CONTENT_ENCODED) or item.findtext("description") or ""
                    body = strip_html(raw_body)
                    published_at = parse_rss_date(item.findtext("pubDate"))
                    _add_candidate(
                        candidates,
                        seen,
                        external_id=external_id,
                        title=title,
                        body=body,
                        link=link,
                        published_at=published_at,
                        guid=guid,
                        status_code=response.status_code,
                    )
        except RequestLimitError as exc:
            partial_reason = exc.reason
        except DeadlineExceeded:
            partial_reason = "deadline_exceeded"
        except AdapterError as exc:
            if not candidates:
                raise
            partial_reason = exc.code

        return FetchResult(
            candidates=candidates,
            cursor=None,
            partial_reason=partial_reason,
            error_count=error_count,
        )

    def probe(self, ctx: FetchContext) -> None:
        original_limit = ctx.limit
        ctx.limit = 1
        try:
            self.fetch(ctx)
        finally:
            ctx.limit = original_limit
