"""Generic RSS 2.0 feed adapter built on the standard library XML parser."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

from ..errors import AdapterError
from ..normalize import strip_html
from .base import DeadlineExceeded, FetchContext, FetchResult, RawCandidate, RequestLimitError

_CONTENT_ENCODED = "{http://purl.org/rss/1.0/modules/content/}encoded"
_ATOM_LINK = "{http://www.w3.org/2005/Atom}link"


def _clean_text(value: str | None) -> str:
    return " ".join(str(value or "").split())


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


class RssAdapter:
    """Collect items from a configured RSS feed URL."""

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
                headers={"Accept": "application/rss+xml, application/xml;q=0.9, text/xml;q=0.8, */*;q=0.1"},
            )
            if not response.text:
                raise AdapterError("empty RSS response", code="invalid_response")
            try:
                root = ET.fromstring(response.text)
            except ET.ParseError as exc:
                raise AdapterError("invalid RSS XML", code="invalid_response") from exc
            channel = root.find("channel")
            if channel is None:
                raise AdapterError("invalid RSS feed: missing channel", code="invalid_response")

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
                if external_id in seen:
                    continue
                seen.add(external_id)
                raw_body = item.findtext(_CONTENT_ENCODED) or item.findtext("description") or ""
                body = strip_html(raw_body)
                published_at = parse_rss_date(item.findtext("pubDate"))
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
                        http_status=response.status_code,
                        title=title,
                        body=body,
                        content_type="post",
                    )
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
