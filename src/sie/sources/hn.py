"""Hacker News Algolia adapter."""

from __future__ import annotations

import time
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

        def _tags_param(value: object) -> str:
            if isinstance(value, (list, tuple)):
                # Algolia treats comma-separated tags as AND; parentheses select either tag.
                joined = ",".join(str(tag) for tag in value)
                return f"({joined})" if len(value) > 1 else joined
            return str(value)

        def _query_specs() -> list[tuple[str, str]]:
            specs: list[tuple[str, str]] = []
            for item in queries:
                if isinstance(item, dict):
                    specs.append((str(item.get("query") or ""), _tags_param(item.get("tags") or tags)))
                else:
                    specs.append((str(item), _tags_param(tags)))
            fallback_queries = config.get("fallback_queries") or []
            if isinstance(fallback_queries, (str, dict)):
                fallback_queries = [fallback_queries]
            for item in fallback_queries:
                if isinstance(item, dict):
                    specs.append(
                        (
                            str(item.get("query") or ""),
                            _tags_param(item.get("tags") or ["ask_hn"]),
                        )
                    )
                else:
                    specs.append((str(item), _tags_param(["ask_hn"])))
            return specs

        hits_per_page = int(config.get("hits_per_page") or 50)
        hits_per_page = max(1, min(hits_per_page, 1000, ctx.limit))
        cursor_ts = ctx.cursor.get("last_created_at_i")
        if not isinstance(cursor_ts, int):
            cursor_ts = None
        since_ts: int | None = None
        if ctx.since:
            try:
                since_ts = int(datetime.fromisoformat(ctx.since.replace("Z", "+00:00")).timestamp())
            except ValueError:
                since_ts = None
        floor_ts = int(time.time()) - 14 * 24 * 3600
        if cursor_ts is not None:
            since_filter = max(floor_ts, cursor_ts)
        elif since_ts is not None:
            since_filter = max(floor_ts, since_ts)
        else:
            since_filter = floor_ts

        candidates: list[RawCandidate] = []
        seen: set[str] = set()
        partial_reason: str | None = None
        error_count = 0
        max_created_at_i: int | None = cursor_ts
        last_success_page = -1

        try:
            for query, tags_param in _query_specs():
                if len(candidates) >= ctx.limit:
                    break
                page = 0
                query_exhausted = False
                while len(candidates) < ctx.limit and not query_exhausted:
                    remaining = ctx.limit - len(candidates)
                    params: dict[str, object] = {
                        "query": query,
                        "tags": tags_param,
                        "hitsPerPage": min(hits_per_page, remaining),
                        "page": page,
                    }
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
                        query_exhausted = True
                        break
                    if added_this_page == 0:
                        query_exhausted = True
                        break
                    nb_pages = response.data.get("nbPages")
                    page += 1
                    if isinstance(nb_pages, int) and page >= nb_pages:
                        query_exhausted = True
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
