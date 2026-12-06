"""The Omnigent server's REST API, as aif uses it: /v1/info, hosts, agents,
projects, scheduled tasks and sessions, and a session's shell.

Every request sends `Origin: omnigent://internal`, as Omnigent's own clients
do. M1 supports servers with login off only, so there is no token unless one
is given.
"""

import gzip
import io
import tarfile
import time
from collections.abc import Callable, Iterator, Mapping
from typing import Any

import httpx

from ai_factory.clients.http import Client, TokenSource, json_object, json_objects

ORIGIN = "omnigent://internal"
PAGE = 100

Json = dict[str, Any]


def bundle_archive(files: Mapping[str, str | bytes]) -> bytes:
    """An agent bundle as the `.tar.gz` Omnigent takes: the files at the
    archive's root, in path order, with fixed times and owners, so the same
    files always give the same bytes."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(files):
            content = files[path]
            data = content.encode() if isinstance(content, str) else content
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(buffer.getvalue(), mtime=0)


class Omnigent:
    def __init__(
        self,
        server: str,
        *,
        token: TokenSource | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.server = server.rstrip("/")
        self.http = Client(
            "omnigent",
            self.server,
            token=token,
            headers={"Origin": ORIGIN, "User-Agent": "ai-factory"},
            transport=transport,
            sleep=sleep,
        )

    def info(self) -> Json:
        """The server's version and features."""
        return self._send("GET", "/v1/info")

    def hosts(self) -> list[Json]:
        """Every host, online or not: `host_id`, `name`, `status`."""
        return json_objects(self._send("GET", "/v1/hosts").get("hosts", []))

    def host(self, host_id: str) -> Json | None:
        """One host, online or not; None for one the server has never seen."""
        return self._get(f"/v1/hosts/{host_id}")

    # agents

    def agents(self) -> list[Json]:
        """The agents uploaded to the server; its built-in ones aren't listed."""
        return list(self._pages("/v1/agents", {"scope": "user"}))

    def agent(self, agent_id: str) -> Json | None:
        return self._get(f"/v1/agents/{agent_id}")

    def upload_agent(self, archive: bytes) -> Json:
        """Create or update the agent a bundle names. The same bundle again gives
        the same agent and version."""
        files = {"bundle": ("bundle.tar.gz", archive, "application/gzip")}
        return json_object(self.http.request("POST", "/v1/agents", files=files))

    def delete_agent(self, agent_id: str, *, force: bool = False) -> None:
        params = {"force": "true"} if force else None
        self.http.request("DELETE", f"/v1/agents/{agent_id}", params=params)

    # projects

    def projects(self) -> list[Json]:
        return list(self._pages("/v1/projects"))

    def project(self, project_id: str) -> Json | None:
        return self._get(f"/v1/projects/{project_id}")

    def create_project(self, name: str, config: Mapping[str, Any] | None = None) -> Json:
        """A taken name gives 409."""
        body: Json = {"name": name}
        if config is not None:
            body["config"] = dict(config)
        return self._send("POST", "/v1/projects", body)

    def update_project(
        self, project_id: str, *, name: str | None = None, config: Mapping[str, Any] | None = None
    ) -> Json:
        """Rename it, or replace its config whole."""
        body: Json = {}
        if name is not None:
            body["name"] = name
        if config is not None:
            body["config"] = dict(config)
        return self._send("PATCH", f"/v1/projects/{project_id}", body)

    def delete_project(self, project_id: str) -> None:
        self.http.request("DELETE", f"/v1/projects/{project_id}")

    # scheduled tasks

    def scheduled_tasks(self) -> list[Json]:
        return json_objects(self._send("GET", "/v1/scheduled-tasks").get("scheduled_tasks", []))

    def scheduled_task(self, task_id: str) -> Json | None:
        return self._get(f"/v1/scheduled-tasks/{task_id}")

    def create_scheduled_task(self, task: Mapping[str, Any]) -> Json:
        """A task is created active, and takes no `state`: pause it after."""
        return self._send("POST", "/v1/scheduled-tasks", task)

    def update_scheduled_task(self, task_id: str, fields: Mapping[str, Any]) -> Json:
        return self._send("PATCH", f"/v1/scheduled-tasks/{task_id}", fields)

    def delete_scheduled_task(self, task_id: str) -> None:
        self.http.request("DELETE", f"/v1/scheduled-tasks/{task_id}")

    # sessions

    def sessions(
        self,
        *,
        agent_id: str | None = None,
        project: str | None = None,
        include_archived: bool = False,
    ) -> list[Json]:
        """Sessions, by agent or by project name."""
        params = {
            "agent_id": agent_id,
            "project": project,
            "include_archived": "true" if include_archived else None,
        }
        return list(self._pages("/v1/sessions", params))

    def create_session(self, fields: Mapping[str, Any]) -> Json:
        """Such as `{"agent_id", "host_id", "workspace", "title"}`: it starts the
        session's runner on the host, with no model turn."""
        return self._send("POST", "/v1/sessions", fields)

    def shell(self, session_id: str, command: str, timeout: int) -> Json:
        """Run a shell command in a session's environment, as its agent's
        `os_env` says, with no model turn: `stdout`, `stderr`, `exit_code` and
        `timed_out`. An agent with no `os_env` gives 404."""
        path = f"/v1/sessions/{session_id}/resources/environments/default/shell"
        return self._send("POST", path, {"command": command, "timeout": timeout})

    def update_session(self, session_id: str, fields: Mapping[str, Any]) -> Json:
        """Such as `{"archived": true, "delete_worktree": true}`."""
        return self._send("PATCH", f"/v1/sessions/{session_id}", fields)

    def interrupt(self, session_id: str) -> None:
        """Cancel the session's turn, as its web UI's stop button does. An
        unknown session gives 404."""
        self._send("POST", f"/v1/sessions/{session_id}/events", {"type": "interrupt"})

    def delete_session(self, session_id: str) -> None:
        self.http.request("DELETE", f"/v1/sessions/{session_id}")

    # helpers

    def _get(self, path: str) -> Json | None:
        response = self.http.request("GET", path, allow={404})
        return None if response.status_code == 404 else json_object(response)

    def _send(self, method: str, path: str, body: Mapping[str, Any] | None = None) -> Json:
        return json_object(self.http.request(method, path, json=body))

    def _pages(self, path: str, params: Mapping[str, Any] | None = None) -> Iterator[Json]:
        """Every item of an OpenAI-style list, page by page (`has_more`, `last_id`)."""
        query: dict[str, Any] = {**(params or {}), "limit": PAGE}
        while True:
            page = self._send_params(path, query)
            items = json_objects(page.get("data", []))
            yield from items
            if not page.get("has_more") or not items:
                return
            query["after"] = page.get("last_id") or items[-1]["id"]

    def _send_params(self, path: str, params: Mapping[str, Any]) -> Json:
        return json_object(self.http.request("GET", path, params=params))
