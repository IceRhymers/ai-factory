"""A fake of the Brains on this machine: each answers on its `brain.listen`
while its unit runs, and refuses the connection otherwise, as a closed port
does."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ai_factory.catalog import FACTORY_TOOLS

from fakes.server import body_of, reply

MCP = "the-factory-mcp-token"
"""The env file's `mcp` token, which `/mcp` wants as a bearer token."""


@dataclass
class Listener:
    """A Brain, as `/healthz`, `/api/status` and `/mcp` show it."""

    factory: str | None
    """None: something that isn't a Brain."""
    prefix: Path | None = None
    status: str = "idle"
    reason: str = "no ready items"
    healthy: bool = True
    killed: dict[str, Any] | None = None
    tools: tuple[str, ...] | None = FACTORY_TOOLS
    """What `/mcp` lists; None: a Brain with no `/mcp`."""
    token: str = MCP
    """The `mcp` token it read from the env file."""


@dataclass
class FakeBrain:
    """`lookup` finds what listens on a `host:port`; None when nothing does."""

    lookup: Callable[[str], Listener | None]
    requests: list[httpx.Request] = field(default_factory=list)
    reloads: list[str] = field(default_factory=list)
    """The listens reloaded, in order."""

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        where = f"{request.url.host}:{request.url.port}"
        found = self.lookup(where)
        if found is None:
            raise httpx.ConnectError("[Errno 61] Connection refused", request=request)
        path = request.url.path
        if found.factory is None:
            return reply(404, {"detail": "Not Found"})
        if path == "/healthz":
            body: dict[str, Any] = {
                "status": "ok" if found.healthy else "failing",
                "factory": found.factory,
                "prefix": str(found.prefix),
            }
            if not found.healthy:
                body["failures"] = {"omnigent": "Omnigent: connection refused"}
            return reply(200 if found.healthy else 503, body)
        if path == "/api/status" and request.method == "GET":
            return reply(200, self.status(found, where))
        if path == "/mcp" and request.method == "POST" and found.tools is not None:
            return self.mcp(found, request)
        if path == "/api/reload" and request.method == "POST":
            if request.headers.get("X-AIF-Request") != "1":
                return reply(403, {"detail": "needs X-AIF-Request: 1"})
            self.reloads.append(where)
            return reply(200, {"factory": found.factory, "status": found.status})
        return reply(404, {"detail": "Not Found"})

    @staticmethod
    def mcp(found: Listener, request: httpx.Request) -> httpx.Response:
        """`tools/list`, with the token as the Brain checks it."""
        if request.headers.get("Authorization") != f"Bearer {found.token}":
            return reply(401, {"detail": "Unauthorized"}, {"WWW-Authenticate": "Bearer"})
        if "text/event-stream" not in request.headers.get("Accept", ""):
            return reply(406, {"detail": "Not Acceptable"})
        body = body_of(request) or {}
        if body.get("method") != "tools/list":
            error = {"code": -32601, "message": "Method not found"}
            return reply(200, {"jsonrpc": "2.0", "id": body.get("id"), "error": error})
        tools = [{"name": name, "inputSchema": {"type": "object"}} for name in found.tools or ()]
        return reply(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": {"tools": tools}})

    @staticmethod
    def status(found: Listener, where: str) -> dict[str, Any]:
        return {
            "factory": found.factory,
            "status": found.status,
            "reason": found.reason,
            "killed": found.killed,
            "automations": [],
            "items": {},
            "waiting": {"notices": 0, "questions": 0},
            "credentials": [],
            "spend": None,
            "brain": f"http://{where}",
            "timezone": "UTC",
        }
