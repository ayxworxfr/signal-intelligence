"""Stack Exchange API 2.3 adapter."""

from __future__ import annotations

from datetime import datetime, timezone

from ..errors import AdapterError
from .base import DeadlineExceeded, FetchContext, FetchResult, RawCandidate, RequestLimitError


class StackExchangeAdapter:
    """Search Stack Exchange questions with bodies via API 2.3."""

    def fetch(self, ctx: FetchContext) -> FetchResult:
        config = ctx.source.get("config") or {}
        base_url = str(config.get("base_url") or "https://api.stackexchange.com/2.3/search/advanced").rstrip("/")
        sites = config.get("sites") or ["stackoverflow"]
        if isinstance(sites, str):
            sites = [sites]
        queries = config.get("queries") or ["looking for a tool"]
        if isinstance(queries, str):
            queries = [queries]
        page_size = max(1, min(int(config.get("pagesize") or 50), 100, ctx.limit))

        candidates: list[RawCandidate] = []
        seen: set[str] = set()
        partial_reason: str | None = None
        error_count = 0
        last_page = 0
        last_query: str | None = None
        max_creation_date: int | None = None
        exhausted = False

        try:
            for site in sites:
                for query in queries:
                    if len(candidates) >= ctx.limit:
                        exhausted = True
                        break
                    same_cursor = ctx.cursor.get("query") == query
                    page = int(ctx.cursor.get("page") or 1) if same_cursor else 1
                    if same_cursor and ctx.cursor.get("last_creation_date"):
                        try:
                            existing_date = int(ctx.cursor["last_creation_date"])
                            max_creation_date = max(max_creation_date or existing_date, existing_date)
                        except (TypeError, ValueError):
                            pass
                    while len(candidates) < ctx.limit:
                        remaining = ctx.limit - len(candidates)
                        params: dict[str, object] = {
                            "order": "desc",
                            "sort": "creation",
                            "site": site,
                            "q": query,
                            "filter": "withbody",
                            "page": page,
                            "pagesize": min(page_size, remaining),
                        }
                        if same_cursor and ctx.cursor.get("last_creation_date"):
                            params["fromdate"] = int(ctx.cursor["last_creation_date"])
                        response = ctx.http.get_json(base_url, params=params)
                        if not isinstance(response.data, dict):
                            raise AdapterError("invalid Stack Exchange response", code="invalid_response")
                        items = response.data.get("items") or []
                        quota_remaining = response.data.get("quota_remaining")
                        backoff = response.data.get("backoff")
                        if backoff:
                            ctx.sleep(float(backoff))
                        for item in items:
                            if len(candidates) >= ctx.limit:
                                break
                            question_id = item.get("question_id")
                            if question_id is None:
                                error_count += 1
                                continue
                            key = f"{site}:{question_id}"
                            if key in seen:
                                continue
                            seen.add(key)
                            created = item.get("creation_date")
                            if isinstance(created, (int, float)):
                                created_int = int(created)
                                max_creation_date = (
                                    created_int if max_creation_date is None else max(max_creation_date, created_int)
                                )
                            published = None
                            if isinstance(created, (int, float)):
                                published = (
                                    datetime.fromtimestamp(created, tz=timezone.utc)
                                    .replace(microsecond=0)
                                    .isoformat()
                                    .replace("+00:00", "Z")
                                )
                            candidates.append(
                                RawCandidate(
                                    external_id=str(question_id),
                                    url=item.get("link"),
                                    published_at=published,
                                    payload=item,
                                    http_status=response.status_code,
                                    content_type="post",
                                )
                            )
                        last_page = page
                        last_query = query
                        has_more = bool(response.data.get("has_more"))
                        if quota_remaining is not None and int(quota_remaining) <= 0:
                            partial_reason = "quota_exhausted"
                            exhausted = True
                            break
                        if not items or not has_more:
                            break
                        page += 1
                    if partial_reason:
                        break
                if exhausted or partial_reason:
                    break
        except RequestLimitError as exc:
            partial_reason = exc.reason
        except DeadlineExceeded:
            partial_reason = "deadline_exceeded"
        except AdapterError as exc:
            if not candidates:
                raise
            partial_reason = exc.code

        cursor: dict[str, object] = {}
        if last_page:
            cursor["page"] = last_page + 1
        if last_query is not None:
            cursor["query"] = last_query
        if max_creation_date is not None:
            cursor["last_creation_date"] = max_creation_date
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
            self.fetch(ctx)
        finally:
            ctx.limit = original_limit
