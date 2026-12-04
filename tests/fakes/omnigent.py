"""An in-memory Omnigent 0.23 server, with login off: /v1/info, hosts, agents,
projects, scheduled tasks and sessions, answering as the real one does."""

import email.parser
import hashlib
import io
import secrets
import tarfile
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from ruamel.yaml import YAML

from fakes.server import FakeServer, body_of, list_page, reply

SERVER = "http://127.0.0.1:16767"
VERSION = "0.23.0"
INFO = {
    "server_version": VERSION,
    "accounts_enabled": False,
    "single_user": True,
    "login_url": None,
    "needs_setup": False,
    "automations_enabled": True,
    "inbox_items_available": True,
    "archive_worktree_cleanup": True,
    "scheduled_task_projects": True,
    "scripted_sessions": False,
    "session_message_max_chars": 32000,
    "features": {"session_orchestration": True, "automations_v2": True},
}
"""The keys of a real 0.23 server's /v1/info that aif reads, out of many more."""
TASK_FIELDS = (
    "name",
    "prompt",
    "rrule",
    "agent_id",
    "timezone",
    "model_override",
    "reasoning_effort",
    "permission_mode",
    "mcp_services",
    "max_cost_usd",
    "session_mode",
    "session_id",
    "workspace",
    "base_branch",
    "host_id",
    "execution_target",
    "project_id",
    "source_session_id",
    "first_run_at",
    "kind",
)
PROJECT_FIELDS = ("name", "config")

Json = dict[str, Any]


def _now() -> int:
    return int(time.time())


def _error(status: int, code: str, message: str) -> httpx.Response:
    return reply(status, {"error": {"code": code, "message": message}})


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


@dataclass
class Agent:
    data: Json
    digest: str


@dataclass
class State:
    hosts: list[Json] = field(default_factory=list)
    agents: dict[str, Agent] = field(default_factory=dict)
    projects: dict[str, Json] = field(default_factory=dict)
    tasks: dict[str, Json] = field(default_factory=dict)
    sessions: dict[str, Json] = field(default_factory=dict)


class FakeOmnigent(FakeServer):
    def __init__(self, server: str = SERVER) -> None:
        super().__init__(server)
        self.info = dict(INFO)
        self.state = State()
        self.origins: list[str | None] = []
        self.builtin = {
            "id": "agent_builtin",
            "object": "agent",
            "name": "omnigent",
            "builtin": True,
        }
        r = self.route
        r("GET", "/v1/info", self._info)
        r("GET", "/v1/hosts", self._hosts)
        r("GET", "/v1/agents", self._agents)
        r("POST", "/v1/agents", self._upload)
        r("GET", "/v1/agents/(?P<id>[^/]+)", self._agent)
        r("DELETE", "/v1/agents/(?P<id>[^/]+)", self._delete_agent)
        r("GET", "/v1/projects", self._projects)
        r("POST", "/v1/projects", self._create_project)
        r("GET", "/v1/projects/(?P<id>[^/]+)", self._project)
        r("PATCH", "/v1/projects/(?P<id>[^/]+)", self._update_project)
        r("DELETE", "/v1/projects/(?P<id>[^/]+)", self._delete_project)
        r("GET", "/v1/scheduled-tasks", self._tasks)
        r("POST", "/v1/scheduled-tasks", self._create_task)
        r("GET", "/v1/scheduled-tasks/(?P<id>[^/]+)", self._task)
        r("PATCH", "/v1/scheduled-tasks/(?P<id>[^/]+)", self._update_task)
        r("DELETE", "/v1/scheduled-tasks/(?P<id>[^/]+)", self._delete_task)
        r("GET", "/v1/sessions", self._sessions)
        r("PATCH", "/v1/sessions/(?P<id>[^/]+)", self._update_session)
        r("DELETE", "/v1/sessions/(?P<id>[^/]+)", self._delete_session)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.origins.append(request.headers.get("origin"))
        return super().handle(request)

    def not_found(self, request: httpx.Request) -> httpx.Response:
        return reply(404, {"detail": "Not Found"})

    # seeding

    def add_host(self, name: str, *, online: bool = True) -> str:
        host_id = _new_id("host")
        self.state.hosts.append(
            {
                "host_id": host_id,
                "name": name,
                "owner": "local",
                "status": "online" if online else "offline",
            }
        )
        return host_id

    def add_session(self, title: str, *, agent_id: str, project_id: str | None = None) -> str:
        session_id = _new_id("conv")
        self.state.sessions[session_id] = {
            "id": session_id,
            "object": "session",
            "title": title,
            "agent_id": agent_id,
            "project_id": project_id,
            "archived": False,
            "created_at": _now(),
        }
        return session_id

    # info and hosts

    def _info(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        return reply(200, self.info)

    def _hosts(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        return reply(200, {"hosts": self.state.hosts})

    # agents

    def _agents(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        agents = [a.data for a in self.state.agents.values()]
        if request.url.params.get("scope") != "user":
            agents = [self.builtin, *agents]
        return reply(200, {**list_page(request, agents), "suppressed_agent_names": []})

    def _upload(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        archive = _multipart_file(request, "bundle")
        if archive is None:
            return reply(422, {"detail": [{"type": "missing", "loc": ["body", "bundle"]}]})
        try:
            config = _bundle_config(archive)
        except (tarfile.TarError, KeyError, OSError):
            return _error(400, "invalid_bundle", "the bundle isn't a .tar.gz with a config.yaml")
        digest = hashlib.sha256(archive).hexdigest()
        name = config["name"]
        existing = next((a for a in self.state.agents.values() if a.data["name"] == name), None)
        if existing is not None:
            if existing.digest != digest:
                existing.digest = digest
                existing.data.update(version=existing.data["version"] + 1, updated_at=_now())
            return reply(200, existing.data)
        data = {
            "id": _new_id("agent"),
            "object": "agent",
            "name": name,
            "version": 1,
            "description": config.get("description"),
            "created_at": _now(),
            "updated_at": _now(),
            "harness": config.get("executor", {}).get("config", {}).get("harness"),
            "mcp_servers": [],
            "builtin": False,
        }
        self.state.agents[data["id"]] = Agent(data, digest)
        return reply(200, data)

    def _agent(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        agent = self.state.agents.get(m["id"])
        return (
            reply(200, agent.data)
            if agent
            else _error(404, "not_found", f"Agent {m['id']} not found")
        )

    def _delete_agent(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if m["id"] not in self.state.agents:
            return _error(404, "not_found", f"Agent {m['id']} not found")
        in_use = any(s["agent_id"] == m["id"] for s in self.state.sessions.values())
        if in_use and request.url.params.get("force") != "true":
            return _error(409, "agent_in_use", "Agent is used by sessions")
        del self.state.agents[m["id"]]
        return reply(200, {"id": m["id"], "deleted": True})

    # projects

    def _projects(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        projects = sorted(self.state.projects.values(), key=lambda p: p["name"])
        return reply(200, list_page(request, projects))

    def _create_project(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        body = body_of(request) or {}
        extra = _extra(body, PROJECT_FIELDS)
        if extra is not None:
            return extra
        if any(p["name"] == body["name"] for p in self.state.projects.values()):
            return _error(409, "already_exists", f"Project {body['name']!r} already exists")
        project = {
            "id": _new_id("proj"),
            "object": "project",
            "name": body["name"],
            "created_at": _now(),
            "updated_at": _now(),
            "config": body.get("config") or {},
        }
        self.state.projects[project["id"]] = project
        return reply(200, project)

    def _project(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        project = self.state.projects.get(m["id"])
        return reply(200, project) if project else _error(404, "not_found", "Project not found")

    def _update_project(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        project = self.state.projects.get(m["id"])
        if project is None:
            return _error(404, "not_found", "Project not found")
        body = body_of(request) or {}
        extra = _extra(body, PROJECT_FIELDS)
        if extra is not None:
            return extra
        name = body.get("name")
        if name and any(
            p["name"] == name and p is not project for p in self.state.projects.values()
        ):
            return _error(409, "already_exists", f"Project {name!r} already exists")
        if name:
            project["name"] = name
        if "config" in body:
            project["config"] = body["config"] or {}
        project["updated_at"] = _now()
        return reply(200, project)

    def _delete_project(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if self.state.projects.pop(m["id"], None) is None:
            return _error(404, "not_found", "Project not found")
        return reply(200, {"id": m["id"], "object": "project.deleted", "deleted": True})

    # scheduled tasks

    def _tasks(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        return reply(200, {"scheduled_tasks": list(self.state.tasks.values())})

    def _create_task(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        body = body_of(request) or {}
        extra = _extra(body, TASK_FIELDS)
        if extra is not None:
            return extra
        missing = [k for k in ("name", "prompt", "rrule", "agent_id") if k not in body]
        if missing:
            return reply(
                422, {"detail": [{"type": "missing", "loc": ["body", k]} for k in missing]}
            )
        if body["agent_id"] not in self.state.agents:
            return _error(404, "not_found", f"Agent {body['agent_id']} not found")
        task: Json = {
            "id": _new_id("task"),
            "object": "scheduled_task",
            **{k: body.get(k) for k in TASK_FIELDS},
            "state": "active",
            "next_run_at": _now() + 3600,
            "created_at": _now(),
            "updated_at": _now(),
        }
        self.state.tasks[task["id"]] = task
        return reply(200, task)

    def _task(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        task = self.state.tasks.get(m["id"])
        return reply(200, task) if task else _error(404, "not_found", "Scheduled task not found")

    def _update_task(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        task = self.state.tasks.get(m["id"])
        if task is None:
            return _error(404, "not_found", "Scheduled task not found")
        body = body_of(request) or {}
        extra = _extra(body, (*TASK_FIELDS, "state"))
        if extra is not None:
            return extra
        task.update(body)
        if body.get("state") == "paused":
            task["next_run_at"] = None
        elif body.get("state") == "active":
            task["next_run_at"] = _now() + 3600
        task["updated_at"] = _now()
        return reply(200, task)

    def _delete_task(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if self.state.tasks.pop(m["id"], None) is None:
            return _error(404, "not_found", "Scheduled task not found")
        return reply(200, {"deleted": True, "id": m["id"]})

    # sessions

    def _sessions(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        params = request.url.params
        sessions = list(self.state.sessions.values())
        if params.get("include_archived") != "true":
            sessions = [s for s in sessions if not s["archived"]]
        if params.get("agent_id"):
            sessions = [s for s in sessions if s["agent_id"] == params["agent_id"]]
        if params.get("project"):
            ids = {p["id"] for p in self.state.projects.values() if p["name"] == params["project"]}
            sessions = [s for s in sessions if s["project_id"] in ids]
        return reply(200, {**list_page(request, sessions), "page_boundary": None})

    def _update_session(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        session = self.state.sessions.get(m["id"])
        if session is None:
            return _error(404, "not_found", "Session not found")
        body = body_of(request) or {}
        session.update({k: v for k, v in body.items() if k != "delete_worktree"})
        return reply(200, session)

    def _delete_session(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if self.state.sessions.pop(m["id"], None) is None:
            return _error(404, "not_found", "Session not found")
        return reply(200, {"id": m["id"], "deleted": True})


def _extra(body: Json, allowed: tuple[str, ...]) -> httpx.Response | None:
    """FastAPI's 422 for a field the model doesn't have."""
    extra = [key for key in body if key not in allowed]
    if not extra:
        return None
    detail = [
        {"type": "extra_forbidden", "loc": ["body", key], "msg": "Extra inputs are not permitted"}
        for key in extra
    ]
    return reply(422, {"detail": detail})


def _multipart_file(request: httpx.Request, name: str) -> bytes | None:
    head = f"Content-Type: {request.headers.get('content-type', '')}\r\n\r\n".encode()
    message = email.parser.BytesParser().parsebytes(head + request.content)
    if not message.is_multipart():
        return None
    for part in message.walk():
        if part.get_param("name", header="content-disposition") == name:
            payload = part.get_payload(decode=True)
            return payload if isinstance(payload, bytes) else None
    return None


def _bundle_config(archive: bytes) -> Json:
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = tar.extractfile("config.yaml")
        if member is None:
            raise KeyError("config.yaml")
        data = YAML(typ="safe").load(member.read())
    if not isinstance(data, dict):
        raise KeyError("config.yaml")
    return data
