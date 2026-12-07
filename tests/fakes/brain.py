"""A fake of the Brains on this machine: each answers on its `brain.listen`
while its unit runs, and refuses the connection otherwise, as a closed port
does."""

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from fakes.server import reply


@dataclass
class Listener:
    """A Brain, as `/healthz` and `/api/status` show it."""

    factory: str | None
    """None: something that isn't a Brain."""
    prefix: Path | None = None
    status: str = "idle"
    reason: str = "no ready items"
    healthy: bool = True
    killed: dict[str, Any] | None = None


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
        if path == "/api/reload" and request.method == "POST":
            if request.headers.get("X-AIF-Request") != "1":
                return reply(403, {"detail": "needs X-AIF-Request: 1"})
            self.reloads.append(where)
            return reply(200, {"factory": found.factory, "status": found.status})
        return reply(404, {"detail": "Not Found"})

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
