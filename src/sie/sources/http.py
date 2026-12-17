"""HTTP wrapper with request budget, deadline, and secret-free error messages."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from ..errors import AdapterError, ConfigError
from .base import DeadlineExceeded, RequestLimitError


@dataclass
class RequestBudget:
    limit: int | None = None
    used: int = 0

    def consume(self) -> None:
        if self.limit is not None and self.used >= self.limit:
            raise RequestLimitError("quota_exhausted")
        self.used += 1


@dataclass
class HttpResponse:
    status_code: int
    headers: dict[str, str]
    data: Any
    latency_ms: int
    text: str | None = None


class HttpClient:
    """Thin wrapper around httpx.Client with deterministic error classification."""

    def __init__(
        self,
        *,
        client: httpx.Client | None = None,
        timeout: float = 20.0,
        budget: RequestBudget | None = None,
        deadline: float | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        user_agent: str = "SIE/1.0 (+read-only public signal collection)",
    ) -> None:
        self._owns_client = client is None
        self.timeout = timeout
        self.client = client or httpx.Client(timeout=timeout, follow_redirects=True)
        self.budget = budget or RequestBudget()
        self.deadline = deadline
        self.monotonic = monotonic
        self.user_agent = user_agent

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def _check_deadline(self) -> None:
        if self.deadline is not None and self.monotonic() >= self.deadline:
            raise DeadlineExceeded()

    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        json_body: Any = None,
    ) -> HttpResponse:
        self._check_deadline()
        self.budget.consume()
        merged_headers = {"User-Agent": self.user_agent}
        if headers:
            merged_headers.update(headers)
        started = self.monotonic()
        try:
            response = self.client.request(
                method,
                url,
                params=params,
                headers=merged_headers,
                json=json_body,
                timeout=self.timeout,
            )
            latency_ms = int((self.monotonic() - started) * 1000)
        except httpx.TimeoutException as exc:
            raise AdapterError("request timeout", code="timeout") from exc
        except httpx.RequestError as exc:
            raise AdapterError(f"network error: {type(exc).__name__}", code="network_error") from exc
        try:
            data = response.json()
        except ValueError:
            data = None
        return HttpResponse(
            status_code=response.status_code,
            headers={k.lower(): v for k, v in response.headers.items()},
            data=data,
            latency_ms=latency_ms,
            text=response.text,
        )

    def get_json(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        allow_status: tuple[int, ...] = (),
    ) -> HttpResponse:
        response = self.request("GET", url, params=params, headers=headers)
        if response.status_code >= 400 and response.status_code not in allow_status:
            raise AdapterError(
                f"HTTP {response.status_code}",
                code=f"http_{response.status_code}",
            )
        return response

    def get_text(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        allow_status: tuple[int, ...] = (),
    ) -> HttpResponse:
        response = self.request("GET", url, params=params, headers=headers)
        if response.status_code >= 400 and response.status_code not in allow_status:
            raise AdapterError(
                f"HTTP {response.status_code}",
                code=f"http_{response.status_code}",
            )
        return response


def build_http_client(settings: Any, *, transport: httpx.BaseTransport | None = None) -> HttpClient:
    if settings is None:
        raise ConfigError("settings are required to build an HTTP client")
    client = httpx.Client(
        timeout=settings.http_timeout_sec,
        follow_redirects=True,
        transport=transport,
    )
    return HttpClient(client=client, timeout=settings.http_timeout_sec)
