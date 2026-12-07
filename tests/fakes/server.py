"""What every fake shares: routing, JSON replies, paging, and injected failures."""

import itertools
import json
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

Handler = Callable[[httpx.Request, dict[str, str]], httpx.Response]


def reply(status: int, body: Any = None, headers: dict[str, str] | None = None) -> httpx.Response:
    if body is None:
        return httpx.Response(status, headers=headers)
    return httpx.Response(status, json=body, headers=headers)


def body_of(request: httpx.Request) -> Any:
    return json.loads(request.content) if request.content else None


@dataclass
class Failure:
    method: str
    path: re.Pattern[str]
    times: int
    status: int | None
    """None: the connection fails instead."""
    body: Any
    headers: dict[str, str]


@dataclass
class FakeServer:
    """Routes requests to handlers by method and path pattern."""

    base_url: str
    requests: list[httpx.Request] = field(default_factory=list)
    _routes: list[tuple[str, re.Pattern[str], Handler]] = field(default_factory=list)
    _failures: list[Failure] = field(default_factory=list)
    _ids: Any = field(default_factory=lambda: itertools.count(1001))

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def route(self, method: str, pattern: str, handler: Handler) -> None:
        self._routes.append((method, re.compile(f"^{pattern}$"), handler))

    def next_id(self) -> int:
        return int(next(self._ids))

    def fail(
        self,
        method: str,
        path: str,
        *,
        status: int | None = 503,
        times: int = 1,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        """Answer the next `times` matching requests with `status`, or with a
        failed connection when `status` is None."""
        self._failures.append(
            Failure(method, re.compile(f"^{path}$"), times, status, body, headers or {})
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        # Still quoted, as a real server routes it: a quoted `/` stays in its segment.
        path = request.url.raw_path.decode().partition("?")[0]
        for failure in self._failures:
            if failure.times and failure.method == request.method and failure.path.match(path):
                failure.times -= 1
                if failure.status is None:
                    raise httpx.ConnectError("connection refused", request=request)
                return reply(failure.status, failure.body, failure.headers)
        allowed = False
        for method, pattern, handler in self._routes:
            match = pattern.match(path)
            if match is None:
                continue
            if method != request.method:
                allowed = True
                continue
            return handler(request, match.groupdict())
        if allowed:
            return reply(405, {"message": "Method Not Allowed"})
        return self.not_found(request)

    def not_found(self, request: httpx.Request) -> httpx.Response:
        return reply(404, {"message": "Not Found"})

    def calls(self, method: str | None = None) -> list[str]:
        """Each request as `METHOD path`, in order."""
        return [
            f"{r.method} {r.url.path}"
            for r in self.requests
            if method is None or r.method == method
        ]


def link_pages(
    request: httpx.Request, items: Sequence[Any], *, default: int = 30
) -> tuple[list[Any], dict[str, str]]:
    """GitHub-style paging: `per_page` and `page`, and a Link header to the next page."""
    per_page = int(request.url.params.get("per_page", default))
    page = int(request.url.params.get("page", 1))
    start = (page - 1) * per_page
    chunk = list(items[start : start + per_page])
    headers = {}
    if start + per_page < len(items):
        following = request.url.copy_set_param("page", str(page + 1))
        headers["Link"] = f'<{following}>; rel="next"'
    return chunk, headers


def cursor_page(
    request: httpx.Request,
    items: Sequence[dict[str, Any]],
    *,
    default: int,
    cursor: Callable[[dict[str, Any]], str] = lambda item: str(item["id"]),
) -> tuple[list[dict[str, Any]], str | None]:
    """Cursor paging: `limit` and `after`, and the next page's cursor, or None
    on the last page."""
    limit = int(request.url.params.get("limit", default))
    after = request.url.params.get("after")
    start = 0
    if after is not None:
        start = next((i + 1 for i, item in enumerate(items) if cursor(item) == after), len(items))
    chunk = list(items[start : start + limit])
    more = start + limit < len(items)
    return chunk, cursor(chunk[-1]) if more and chunk else None


def list_page(request: httpx.Request, items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """OpenAI-style paging: `limit` and `after`, with `has_more` and `last_id`."""
    limit = int(request.url.params.get("limit", 20))
    after = request.url.params.get("after")
    start = 0
    if after is not None:
        start = next((i + 1 for i, item in enumerate(items) if item["id"] == after), len(items))
    chunk = list(items[start : start + limit])
    return {
        "object": "list",
        "data": chunk,
        "first_id": chunk[0]["id"] if chunk else None,
        "last_id": chunk[-1]["id"] if chunk else None,
        "has_more": start + limit < len(items),
    }
