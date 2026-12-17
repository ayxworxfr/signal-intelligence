"""Hacker News Algolia adapter."""

from __future__ import annotations

from datetime import datetime, timezone

from ..errors import AdapterError
from .base import DeadlineExceeded, FetchContext, FetchResult, RawCandidate, RequestLimitError


class HNAdapter:
    """Collect Hacker News stories/comments via Algolia search_by_date."""

    def fetch(self, ctx: FetchContext) -> FetchResult:
        config = ctx.source.get("config") or {}
        base_url = str(config.get("base_url") or "https://hn.algolia.com/api/v1/search_by_date").rstrip("/")
        queries = config.get("queries") or ['"looking for an alternative to"']
        if isinstance(queries, str):
            queries = [queries]
        tags = config.get("tags") or ["comment", "story"]
        if isinstance(tags, (list, tuple)):
            # Algolia treats comma-separated tags as AND; parentheses select either tag.
            tags_param = ",".join(str(tag) for tag in tags)
            if len(tags) > 1:
                tags_param = f"({tags_param})"
        else:
            tags_param = str(tags)
        hits_per_page = int(config.get("hits_per_page") or 50)
        hits_per_page = max(1, min(hits_per_page, 1000, ctx.limit))
        since_ts = ctx.cursor.get("last_created_at_i")
        if ctx.since and not since_ts:
            try:
                since_ts = int(datetime.fromisoformat(ctx.since.replace("Z", "+00:00")).timestamp())
            except ValueError:
                since_ts = None
        since_filter = since_ts if isinstance(since_ts, int) else None

        candidates: list[RawCandidate] = []
        seen: set[str] = set()
        partial_reason: str | None = None
        error_count = 0
        max_created_at_i: int | None = since_ts if isinstance(since_ts, int) else None
        page = 0
        last_success_page = -1
        exhausted = False

        try:
            for query in queries:
                if len(candidates) >= ctx.limit:
                    break
                page = 0
                while len(candidates) < ctx.limit and not exhausted:
                    remaining = ctx.limit - len(candidates)
                    params: dict[str, object] = {
                        "query": query,
                        "tags": tags_param,
                        "hitsPerPage": min(hits_per_page, remaining),
                        "page": page,
                    }
                    if since_filter is not None:
                        params["numericFilters"] = f"created_at_i>{int(since_filter)}"
                    response = ctx.http.get_json(base_url, params=params)
                    if not isinstance(response.data, dict):
                        raise AdapterError("invalid HN response", code="invalid_response")
                    hits = response.data.get("hits") or []
                    if not hits:
                        break
                    added_this_page = 0
                    for hit in hits:
                        if len(candidates) >= ctx.limit:
                            break
                        object_id = hit.get("objectID")
                        if object_id is None:
                            error_count += 1
                            continue
                        external_id = str(object_id)
                        if external_id in seen:
                            continue
                        seen.add(external_id)
                        created_at = hit.get("created_at")
                        created_at_i = hit.get("created_at_i")
                        if isinstance(created_at_i, int):
                            max_created_at_i = max(max_created_at_i or created_at_i, created_at_i)
                            if not created_at:
                                created_at = datetime.fromtimestamp(created_at_i, tz=timezone.utc).replace(
                                    microsecond=0
                                ).isoformat().replace("+00:00", "Z")
                        url = hit.get("url") or f"https://news.ycombinator.com/item?id={object_id}"
                        candidates.append(
                            RawCandidate(
                                external_id=external_id,
                                url=url,
                                published_at=created_at,
                                payload=hit,
                                http_status=response.status_code,
                                content_type="comment" if hit.get("comment_text") is not None else "post",
                            )
                        )
                        added_this_page += 1
                    last_success_page = page
                    if len(hits) < params["hitsPerPage"]:
                        exhausted = True
                        break
                    if added_this_page == 0:
                        exhausted = True
                        break
                    nb_pages = response.data.get("nbPages")
                    page += 1
                    if isinstance(nb_pages, int) and page >= nb_pages:
                        exhausted = True
        except RequestLimitError as exc:
            partial_reason = exc.reason
        except DeadlineExceeded:
            partial_reason = "deadline_exceeded"
        except AdapterError as exc:
            if not candidates:
                raise
            partial_reason = exc.code

        cursor: dict[str, object] = {}
        if max_created_at_i is not None:
            cursor["last_created_at_i"] = max_created_at_i
        if last_success_page >= 0:
            cursor["last_page"] = last_success_page
        return FetchResult(
            candidates=candidates,
            cursor=cursor or None,
            partial_reason=partial_reason,
            error_count=error_count,
        )

    def probe(self, ctx: FetchContext) -> None:
        original_limit = ctx.limit
        ctx.limit = 1
        try:
            result = self.fetch(ctx)
            if result.error_excerpt:
                raise AdapterError(result.error_excerpt)
        finally:
            ctx.limit = original_limit


HackerNewsAdapter = HNAdapter
