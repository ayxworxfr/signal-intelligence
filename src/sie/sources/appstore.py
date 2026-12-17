"""iTunes App Store customer reviews feed adapter."""

from __future__ import annotations

from typing import Any

from ..errors import AdapterError
from .base import DeadlineExceeded, FetchContext, FetchResult, RawCandidate, RequestLimitError


def _entries(data: Any) -> list[dict[str, Any]]:
    if not isinstance(data, dict):
        return []
    feed = data.get("feed")
    if not isinstance(feed, dict):
        return []
    entries = feed.get("entry")
    if entries is None:
        return []
    if isinstance(entries, dict):
        return [entries]
    return [e for e in entries if isinstance(e, dict)]


def _review_external_id(entry: dict[str, Any]) -> str | None:
    identifier = entry.get("id")
    if isinstance(identifier, dict):
        if identifier.get("label") is not None:
            return str(identifier.get("label"))
        attrs = identifier.get("attributes")
        if isinstance(attrs, dict) and attrs.get("im:id") is not None:
            return str(attrs.get("im:id"))
        return None
    if isinstance(identifier, str):
        return identifier
    return None


class AppStoreAdapter:
    """Read public App Store review feeds."""

    def fetch(self, ctx: FetchContext) -> FetchResult:
        config = ctx.source.get("config") or {}
        base_url = str(config.get("base_url") or "https://itunes.apple.com").rstrip("/")
        country = str(config.get("country") or "cn")
        sortby = str(config.get("sortby") or "mostrecent")
        app_ids = config.get("app_ids") or []
        if isinstance(app_ids, (str, int)):
            app_ids = [str(app_ids)]
        if not app_ids:
            return FetchResult(candidates=[], cursor=None)
        max_pages = int(config.get("max_pages") or 1)
        max_rating = int(config.get("max_rating", 5))

        candidates: list[RawCandidate] = []
        seen: set[str] = set()
        partial_reason: str | None = None
        error_count = 0
        last_page = 1

        try:
            for app_id in app_ids:
                for page in range(1, max_pages + 1):
                    if len(candidates) >= ctx.limit:
                        break
                    url = f"{base_url}/{country}/rss/customerreviews/page={page}/id={app_id}/sortby={sortby}/json"
                    response = ctx.http.get_json(url)
                    entries = _entries(response.data)
                    if not entries:
                        break
                    added = 0
                    for entry in entries:
                        if len(candidates) >= ctx.limit:
                            break
                        # The first entry in an App Store feed is app metadata, not a review.
                        rating_entry = entry.get("im:rating")
                        if not isinstance(rating_entry, dict):
                            continue
                        try:
                            rating = int(str(rating_entry.get("label")).strip())
                        except (TypeError, ValueError):
                            rating = None
                        if rating is not None and rating > max_rating:
                            continue
                        external_id = _review_external_id(entry)
                        if not external_id:
                            error_count += 1
                            continue
                        key = f"{app_id}:{external_id}"
                        if key in seen:
                            continue
                        seen.add(key)
                        updated = entry.get("updated")
                        published = updated.get("label") if isinstance(updated, dict) else updated
                        link = entry.get("link")
                        link_url = None
                        if isinstance(link, dict):
                            attrs = link.get("attributes")
                            if isinstance(attrs, dict):
                                link_url = attrs.get("href")
                            link_url = link_url or link.get("label")
                        elif isinstance(link, str):
                            link_url = link
                        candidates.append(
                            RawCandidate(
                                external_id=str(external_id),
                                url=link_url,
                                published_at=published,
                                payload=entry,
                                http_status=response.status_code,
                                content_type="review",
                            )
                        )
                        added += 1
                    last_page = page
                    if added == 0:
                        break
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
            cursor={"page": last_page},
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
