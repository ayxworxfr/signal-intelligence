"""GitHub REST Search adapter (requires a read-only PAT)."""

from __future__ import annotations

from ..errors import AdapterError, AdapterUnavailable
from .base import DeadlineExceeded, FetchContext, FetchResult, RawCandidate, RequestLimitError


class GitHubAdapter:
    """Search GitHub issues; disabled unless a read-only PAT is present."""

    def _ensure_token(self, ctx: FetchContext) -> str:
        token = ctx.github_token or (ctx.source.get("config") or {}).get("token")
        if not token:
            raise AdapterUnavailable(
                "GITHUB_TOKEN is required for the GitHub adapter",
                code="github_token_missing",
            )
        return str(token)

    def fetch(self, ctx: FetchContext) -> FetchResult:
        token = self._ensure_token(ctx)
        config = ctx.source.get("config") or {}
        base_url = str(config.get("base_url") or "https://api.github.com/search/issues").rstrip("/")
        queries = config.get("queries") or ['"looking for" in:title,body']
        if isinstance(queries, str):
            queries = [queries]
        per_page = max(1, min(int(config.get("per_page") or 50), 100, ctx.limit))
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
        }

        candidates: list[RawCandidate] = []
        seen: set[str] = set()
        partial_reason: str | None = None
        error_count = 0
        last_page = 1

        try:
            for query in queries:
                page = int(ctx.cursor.get("page") or 1) if ctx.cursor.get("query") == query else 1
                while len(candidates) < ctx.limit:
                    remaining = ctx.limit - len(candidates)
                    params = {
                        "q": query,
                        "per_page": min(per_page, remaining),
                        "page": page,
                        "sort": "created",
                        "order": "desc",
                    }
                    response = ctx.http.get_json(base_url, params=params, headers=headers)
                    if not isinstance(response.data, dict):
                        raise AdapterError("invalid GitHub response", code="invalid_response")
                    items = response.data.get("items") or []
                    for item in items:
                        if len(candidates) >= ctx.limit:
                            break
                        item_id = item.get("id") or item.get("number")
                        if item_id is None:
                            error_count += 1
                            continue
                        key = str(item_id)
                        if key in seen:
                            continue
                        seen.add(key)
                        user = item.get("user") if isinstance(item.get("user"), dict) else {}
                        candidates.append(
                            RawCandidate(
                                external_id=key,
                                url=item.get("html_url"),
                                published_at=item.get("created_at"),
                                payload=item,
                                http_status=response.status_code,
                                author_id=str(user.get("id")) if user.get("id") is not None else None,
                                author_name=user.get("login"),
                                content_type="issue",
                            )
                        )
                    last_page = page
                    if len(items) < params["per_page"]:
                        break
                    page += 1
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
        self._ensure_token(ctx)
        original_limit = ctx.limit
        ctx.limit = 1
        try:
            self.fetch(ctx)
        finally:
            ctx.limit = original_limit
