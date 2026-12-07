"""A factory's Brain, as aif uses it: its health, its status, its automations
and its reload (brain.md, REST API).

The Brain listens on `127.0.0.1`, so a call that fails fails fast: no
retries, and a short timeout. Mutating calls send `X-AIF-Request: 1`, which
the Brain needs of them.
"""

from typing import Any

import httpx

from ai_factory.clients.http import Client, json_object, json_objects

TIMEOUT = httpx.Timeout(10.0, connect=2.0)
REQUEST_HEADER = "X-AIF-Request"
"""Mutating calls carry it, so a page on another site can't make them."""

Json = dict[str, Any]


class Brain:
    def __init__(self, url: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self.url = url.rstrip("/")
        self.http = Client(
            "brain",
            self.url,
            headers={"User-Agent": "ai-factory"},
            transport=transport,
            timeout=TIMEOUT,
            retries=0,
        )

    def health(self) -> tuple[int, Json]:
        """`/healthz`'s status code and body: 200 or 503."""
        response = self.http.request("GET", "/healthz", allow=(503,))
        return response.status_code, json_object(response)

    def status(self) -> Json:
        return json_object(self.http.request("GET", "/api/status"))

    def history(self, since: str | None = None) -> list[Json]:
        response = self.http.request("GET", "/api/status/history", params={"since": since})
        return json_objects(response.json())

    def automations(self) -> list[Json]:
        return json_objects(self.http.request("GET", "/api/automations").json())

    def set_automation(self, key: str, state: str) -> Json:
        response = self._change("PUT", f"/api/automations/{key}/state", {"state": state})
        return json_object(response)

    def run_automation(self, key: str) -> Json:
        return json_object(self._change("POST", f"/api/automations/{key}/run"))

    def reload(self) -> Json:
        return json_object(self._change("POST", "/api/reload"))

    def close(self) -> None:
        self.http.close()

    def _change(self, method: str, path: str, body: Any = None) -> httpx.Response:
        return self.http.request(method, path, json=body, headers={REQUEST_HEADER: "1"})
