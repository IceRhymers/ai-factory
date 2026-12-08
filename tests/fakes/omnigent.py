"""An in-memory Omnigent 0.24 server, with login off: /v1/info, hosts and their
worktrees, agents, projects, scheduled tasks and their runs, sessions, their
children and asks, and the Inbox, answering as the real one does.

Agents' own acts are seeding calls: `ask` for an AskUserQuestion, `post_inbox`
for an Inbox post, and `press` for the owner's press of a button.

A host's files are this machine's: a workspace is checked, and a session's
shell runs its command for real, with `/bin/sh` in the session's workspace, as
a host with no sandbox would; a test may swap `shell` for one of its own."""

import email.parser
import hashlib
import io
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx
from ruamel.yaml import YAML

from fakes.server import FakeServer, body_of, cursor_page, list_page, reply

SERVER = "http://127.0.0.1:16767"
TOPIC_SEPARATORS = re.compile(r"[\s_]+")
"""Omnigent 0.24 stores an Inbox topic with each run of these as one hyphen."""
VERSION = "0.24.0"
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
"""The keys of a real 0.24 server's /v1/info that aif reads, out of many more."""
TASK_DEFAULTS: dict[str, Any] = {
    "timezone": "UTC",
    "model_override": None,
    "reasoning_effort": None,
    "permission_mode": None,
    "mcp_services": [],
    "max_cost_usd": None,
    "session_mode": "new",
    "session_id": None,
    "source_session_id": None,
    "kind": "automation",
    "workspace": None,
    "base_branch": None,
    "host_id": None,
    "execution_target": "connected_host",
    "project_id": None,
    "workflow_id": None,
    "workflow_details": None,
}
"""A task's fields as the server gives them, but for those it must be sent."""
TASK_FIELDS = ("name", "prompt", "rrule", "agent_id", *TASK_DEFAULTS, "first_run_at")
"""The fields of a task's create."""
TASK_UPDATE_FIELDS = (
    *(f for f in TASK_FIELDS if f not in ("source_session_id", "kind", "first_run_at")),
    "state",
)
"""The fields of a task's PATCH."""
PERMISSION_MODES = {
    "claude-native": ("default", "auto", "acceptEdits", "plan", "dontAsk", "bypassPermissions"),
    "codex-native": (
        "default",
        "ask-for-approval",
        "approve-for-me",
        "full-access",
        "read-only",
        "bypass",
    ),
}
"""Each native harness's permission modes for a task."""
RESOLUTION_STATUS = {
    "none": "read",
    "action_taken": "done",
    "already_done": "done",
    "useful": "dismissed",
    "not_relevant": "dismissed",
    "incorrect": "dismissed",
    "not_now": "dismissed",
}
"""The status each Inbox resolution moves an item to; `none` reopens it."""
INBOX_STATUSES = ("unread", "read", "done", "dismissed")
WORKTREE = "random worktree requires a connected host and repository workspace"
PROJECT_FIELDS = ("name", "config")
SESSION_FIELDS = ("agent_id", "host_id", "workspace", "title", "git", "project_id", "labels")
"""The fields of a session's create that aif sends, of many more."""
GIT_FIELDS = ("branch_name", "base_branch", "existing_branch", "existing_worktree")
"""The fields of a session's `git` block."""
SERVER_LABELS = {"omnigent.client_surface": "cli", "omnigent.ui": "terminal"}
"""The labels the server adds to a session it creates over REST."""
ORIGIN_LABEL = "omnigent.scheduled_task_origin"
"""The label on a scheduled task run's session: the task's id."""
NO_GIT_HOST = "git worktree creation requires host_id"
PROMPT_OR_WORKFLOW = "prompt is required unless workflow_id names a saved workflow to run"
DETAILS_WITHOUT_WORKFLOW = "workflow_details needs a saved workflow; send workflow_id"
PROMPT_WITH_WORKFLOW = (
    "with workflow_id or workflow_details, leave out prompt, or on an update resend it "
    "unchanged: the server writes the message that runs the workflow, and "
    "workflow_details carries this run's specifics"
)
WORKFLOW_PROMPT_OWNED = (
    "this automation runs a saved workflow, so the server writes its prompt: change the "
    "run's specifics with workflow_details, or send workflow_id null with a new prompt to "
    "stop running the workflow"
)
STOP_WORKFLOW_NEEDS_PROMPT = (
    "workflow_id null stops running the saved workflow, so it needs a new prompt that runs none"
)

Json = dict[str, Any]
Shell = Callable[[Json, str, int], Json]
"""Runs a command in a session: its result, as the runner gives it."""


def _not_found() -> httpx.Response:
    """The real server's 404 for a session or task the caller can't see."""
    return _error(404, "not_found", "Not found.")


def _listed(session: Json) -> Json:
    """A session as `GET /v1/sessions` lists it, as 0.24's `SessionListItem`
    has it: counts and flags where a session read alone has lists, and no
    `kind`."""
    row = {
        k: v
        for k, v in session.items()
        if k not in ("kind", "pending_elicitations", "background_task_count")
    }
    row["pending_elicitations_count"] = len(session["pending_elicitations"])
    row["background_work_running"] = session["background_task_count"] > 0
    return row


def _now() -> int:
    return int(time.time())


def _error(status: int, code: str, message: str) -> httpx.Response:
    return reply(status, {"error": {"code": code, "message": message}})


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def agent_id(name: str) -> str:
    """An uploaded agent's id, as Omnigent derives it from its owner, `local`
    with login off, and its name."""
    return hashlib.sha256(f"installed:local\0{name}".encode()).hexdigest()[:32]


class Refused(Exception):
    """A request the server refuses, with its answer."""

    def __init__(self, response: httpx.Response) -> None:
        super().__init__(response.status_code)
        self.response = response


def _invalid(message: str) -> Refused:
    return Refused(_error(400, "invalid_input", message))


def _value_error(message: str) -> Refused:
    """FastAPI's 422 for a model validator's error."""
    detail = [{"type": "value_error", "loc": ["body"], "msg": f"Value error, {message}"}]
    return Refused(reply(422, {"detail": detail}))


@dataclass
class Agent:
    data: Json
    digest: str
    config: Json = field(default_factory=dict)
    """The bundle's `config.yaml`."""


def run_shell(session: Json, command: str, timeout: int, sh: str = "/bin/sh") -> Json:
    """The command, run for real by `sh` in the session's workspace."""
    try:
        done = subprocess.run(
            [sh, "-c", command],
            cwd=session["workspace"],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"stdout": "", "stderr": "", "exit_code": -1, "timed_out": True}
    return {
        "stdout": done.stdout,
        "stderr": done.stderr,
        "exit_code": done.returncode,
        "timed_out": False,
    }


@dataclass
class State:
    hosts: list[Json] = field(default_factory=list)
    agents: dict[str, Agent] = field(default_factory=dict)
    projects: dict[str, Json] = field(default_factory=dict)
    tasks: dict[str, Json] = field(default_factory=dict)
    sessions: dict[str, Json] = field(default_factory=dict)
    workflows: dict[str, str] = field(default_factory=dict)
    """Saved workflows' names, by id."""
    runs: dict[str, list[Json]] = field(default_factory=dict)
    """Each task's runs, newest first."""
    inbox: list[Json] = field(default_factory=list)
    """The owner's Inbox items, newest first."""
    worktrees: dict[tuple[str, str], list[Json]] = field(default_factory=dict)
    """Each host's repos' worktrees, by host id and the repo's path."""
    branches: dict[tuple[str, str], set[str]] = field(default_factory=dict)
    """Each host's repos' local branches, by host id and the repo's path."""


class FakeOmnigent(FakeServer):
    def __init__(self, server: str = SERVER) -> None:
        super().__init__(server)
        self.info = dict(INFO)
        self.state = State()
        self.origins: list[str | None] = []
        self.shell: Shell = run_shell
        self.commands: list[str] = []
        """The commands sessions' shells were given."""
        self.made: set[str] = set()
        """The worktrees sessions' `git` blocks made on this machine."""
        self.interrupts: list[str] = []
        """The sessions interrupted, in order."""
        self.messages: list[tuple[str, str]] = []
        """Each user message sent, with its session's id, in order."""
        self.answers: list[tuple[str, str, Json]] = []
        """Each ask answered: its session, its id, and the answers."""
        self.running: dict[str, int | None] = {}
        """The sessions `run_session` runs: how many more session lists show
        each running, or None until it is interrupted."""
        self.builtin = {
            "id": "agent_builtin",
            "object": "agent",
            "name": "omnigent",
            "builtin": True,
        }
        r = self.route
        r("GET", "/v1/info", self._info)
        r("GET", "/v1/hosts", self._hosts)
        r("GET", "/v1/hosts/(?P<id>[^/]+)", self._host)
        r("GET", "/v1/hosts/(?P<id>[^/]+)/worktrees", self._worktrees)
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
        r("POST", "/v1/scheduled-tasks/(?P<id>[^/]+)/run", self._run_task)
        r("GET", "/v1/scheduled-tasks/(?P<id>[^/]+)/runs", self._task_runs)
        r("GET", "/v1/sessions", self._sessions)
        r("POST", "/v1/sessions", self._create_session)
        r("GET", "/v1/sessions/(?P<id>[^/]+)", self._session)
        r("GET", "/v1/sessions/(?P<id>[^/]+)/child_sessions", self._children)
        r(
            "POST",
            "/v1/sessions/(?P<id>[^/]+)/elicitations/(?P<eid>[^/]+)/resolve",
            self._resolve,
        )
        r("GET", "/v1/inbox/items", self._inbox)
        r("PATCH", "/v1/inbox/items/(?P<id>[^/]+)", self._update_item)
        r(
            "POST",
            "/v1/sessions/(?P<id>[^/]+)/resources/environments/(?P<env>[^/]+)/shell",
            self._shell,
        )
        r("POST", "/v1/sessions/(?P<id>[^/]+)/events", self._event)
        r("PATCH", "/v1/sessions/(?P<id>[^/]+)", self._update_session)
        r("DELETE", "/v1/sessions/(?P<id>[^/]+)", self._delete_session)

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.origins.append(request.headers.get("origin"))
        try:
            return super().handle(request)
        except Refused as refused:
            return refused.response

    def not_found(self, request: httpx.Request) -> httpx.Response:
        return reply(404, {"detail": "Not Found"})

    # seeding

    def add_host(self, name: str, *, online: bool = True, host_id: str | None = None) -> str:
        """A host as it registers, by default with an id of the fake's own;
        a real host's id is 32 bare hex digits."""
        host_id = host_id or _new_id("host")
        self.state.hosts.append(
            {
                "host_id": host_id,
                "name": name,
                "owner": "local",
                "status": "online" if online else "offline",
            }
        )
        return host_id

    def connect(self, name: str, host_id: str, *, online: bool = True) -> None:
        """The host comes online, or goes offline, registering if it is new."""
        host = next((h for h in self.state.hosts if h["host_id"] == host_id), None)
        if host is None:
            self.add_host(name, online=online, host_id=host_id)
            return
        host.update(name=name, status="online" if online else "offline")

    def add_session(
        self,
        title: str,
        *,
        agent_id: str,
        project_id: str | None = None,
        host_id: str | None = None,
        workspace: str | None = None,
        labels: dict[str, str] | None = None,
        parent: str | None = None,
    ) -> str:
        """A session, or with `parent` a sub-agent's session under it."""
        session_id = _new_id("conv")
        agent = self.state.agents.get(agent_id)
        self.state.sessions[session_id] = {
            "id": session_id,
            "object": "session",
            "title": title,
            "agent_id": agent_id,
            "agent_name": agent.data["name"] if agent else None,
            "kind": "default" if parent is None else "sub_agent",
            "parent_session_id": parent,
            "project_id": project_id,
            "host_id": host_id,
            "workspace": workspace,
            "labels": dict(labels or {}),
            "status": "idle",
            "archived": False,
            "pending_elicitations": [],
            "background_task_count": 0,
            "created_at": _now(),
        }
        return session_id

    def ask(self, session_id: str, questions: dict[str, list[str]]) -> str:
        """The session's agent asks the owner, as AskUserQuestion does: each
        question's text and its options. Returns the ask's id."""
        elicitation_id = f"elicit_{secrets.token_hex(16)}"
        asked = [
            {"question": q, "options": [{"label": label} for label in options]}
            for q, options in questions.items()
        ]
        self.state.sessions[session_id]["pending_elicitations"].append(
            {
                "elicitation_id": elicitation_id,
                "tool_name": "AskUserQuestion",
                "params": {"phase": "pre_tool_use", "ask_user_question": {"questions": asked}},
            }
        )
        self.state.sessions[session_id]["status"] = "running"
        return elicitation_id

    def post_inbox(
        self,
        session_id: str,
        *,
        title: str,
        topic: str,
        actions: Sequence[str | Json] = (),
        kind: str = "followup",
        body_md: str = "",
        links: Sequence[Json] = (),
        expires_at: int | None = None,
    ) -> str:
        """The session's agent posts an item to the owner's Inbox, with a
        button per action, as `sys_user_inbox_post` does. The topic is stored
        lowercased, its words joined by hyphens. A repeat of an item (the same
        kind, first link and topic) returns that item, whatever its status,
        unless it has expired. Returns the item's id."""
        session = self.state.sessions[session_id]
        first = links[0]["ref"] if links else None
        topic = TOPIC_SEPARATORS.sub("-", topic.strip().lower()).strip("-")
        for posted in self.state.inbox:
            same = (posted["kind"], posted["primary_link"], posted["topic"]) == (kind, first, topic)
            expired = posted["expires_at"] is not None and posted["expires_at"] <= _now()
            if same and not expired:
                return str(posted["id"])
        item = {
            "id": secrets.token_hex(16),
            "user_id": "local",
            "agent_id": session["agent_id"],
            "source_session_id": session_id,
            "kind": kind,
            "title": title,
            "body_md": body_md or title,
            "links": [dict(link) for link in links],
            "actions": [
                {"label": a, "prompt": a} if isinstance(a, str) else dict(a) for a in actions
            ],
            "media": [],
            "primary_link": first,
            "topic": topic,
            "dedupe_key": secrets.token_hex(8),
            "status": "unread",
            "resolution": "none",
            "resolution_action": None,
            "feedback_text": None,
            "expires_at": expires_at,
            "created_at": _now(),
            "resolved_at": None,
        }
        self.state.inbox.insert(0, item)
        return str(item["id"])

    def press(self, item_id: str, action: int, feedback: str | None = None) -> None:
        """The owner presses one of an item's buttons, with feedback text if given."""
        item = next(i for i in self.state.inbox if i["id"] == item_id)
        item.update(
            status="done",
            resolution="action_taken",
            resolution_action=action,
            feedback_text=feedback,
            resolved_at=_now(),
        )

    def topic(self, topic: str) -> Json:
        """The Inbox item posted with a topic, as given in the post."""
        stored = TOPIC_SEPARATORS.sub("-", topic.strip().lower()).strip("-")
        return next(i for i in self.state.inbox if i["topic"] == stored)

    def add_worktree(self, host_id: str, repo: str, path: str, branch: str) -> None:
        """A worktree of the repo at `repo` on the host; the first is the main one."""
        trees = self.state.worktrees.setdefault((host_id, repo), [])
        trees.append({"path": path, "branch": branch, "is_main": not trees, "detached": False})
        self.state.branches.setdefault((host_id, repo), set()).add(branch)

    def run_session(self, session_id: str, polls: int | None = None) -> None:
        """The session runs a turn: until it is interrupted, or for the next
        `polls` session lists. The lists show it `running`, as the real
        server's do for `waiting` too."""
        self.state.sessions[session_id]["status"] = "running"
        self.running[session_id] = polls

    def stop_session(self, session_id: str) -> None:
        """The session's turn ends, and it is idle."""
        self._stop(session_id)

    # info and hosts

    def _info(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        return reply(200, self.info)

    def _hosts(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        return reply(200, {"hosts": self.state.hosts})

    def _host(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        host = next((h for h in self.state.hosts if h["host_id"] == m["id"]), None)
        if host is None:
            return reply(404, {"detail": "host not found"})
        return reply(200, {**host, "runners": []})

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
                existing.digest, existing.config = digest, config
                existing.data.update(version=existing.data["version"] + 1, updated_at=_now())
            return reply(200, existing.data)
        data = {
            "id": agent_id(name),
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
        self.state.agents[data["id"]] = Agent(data, digest, config)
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
        return reply(200, list_page(request, list(self.state.projects.values())))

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
        missing = [k for k in ("name", "rrule", "agent_id") if k not in body]
        if missing:
            return reply(
                422, {"detail": [{"type": "missing", "loc": ["body", k]} for k in missing]}
            )
        if body.get("workflow_id") is None:
            if body.get("prompt") is None:
                raise _value_error(PROMPT_OR_WORKFLOW)
            if body.get("workflow_details") is not None:
                raise _value_error(DETAILS_WITHOUT_WORKFLOW)
        elif body.get("prompt") is not None:
            raise _value_error(PROMPT_WITH_WORKFLOW)
        fields = {**TASK_DEFAULTS, **{k: v for k, v in body.items() if k != "first_run_at"}}
        if fields["base_branch"] is not None and (
            fields["host_id"] is None or fields["workspace"] is None
        ):
            raise _value_error(WORKTREE)
        fields["workspace"] = self._placement(
            fields["agent_id"], fields["permission_mode"], fields["host_id"], fields["workspace"]
        )
        if fields["project_id"] is not None:
            self._project_or_404(fields["project_id"])
        if fields["workflow_id"] is not None:
            fields.update(self._run(fields["agent_id"], fields["workflow_id"], fields))
        task: Json = {
            "id": _new_id("task"),
            "object": "scheduled_task",
            **fields,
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
        extra = _extra(body, TASK_UPDATE_FIELDS)
        if extra is not None:
            return extra
        if body.get("state", "active") not in ("active", "paused"):
            raise _value_error("state must be 'active' or 'paused'; use DELETE to delete a task")
        for key in ("host_id", "agent_id"):
            if key in body and body[key] is None:
                raise _value_error(f"{key} cannot be null")
        unset = ("session_mode", "mcp_services")
        fields = {k: v for k, v in body.items() if v is not None or k not in unset}
        fields.update(self._workflow(task, fields))
        agent = fields.get("agent_id") or task["agent_id"]
        if agent != task["agent_id"]:
            for stale in ("model_override", "reasoning_effort", "permission_mode"):
                fields.setdefault(stale, None)
        if "workspace" in fields and fields["workspace"] is None:
            raise _value_error("workspace cannot be null")
        host = fields.get("host_id", task["host_id"])
        workspace = fields.get("workspace", task["workspace"])
        if fields.get("base_branch", task["base_branch"]) is not None and (
            host is None or workspace is None
        ):
            raise _invalid(WORKTREE)
        if agent != task["agent_id"] or {"workspace", "host_id"} & fields.keys():
            mode = fields.get("permission_mode", task["permission_mode"])
            checked = self._placement(agent, mode, host, workspace)
            if "workspace" in fields:
                fields["workspace"] = checked
        elif "permission_mode" in fields:
            self._placement(agent, fields["permission_mode"], None, None)
        if fields.get("project_id") is not None:
            self._project_or_404(fields["project_id"])
        task.update(fields)
        if body.get("state") == "paused":
            task["next_run_at"] = None
        elif body.get("state") == "active":
            task["next_run_at"] = _now() + 3600
        task["updated_at"] = _now()
        return reply(200, task)

    def save_workflow(self, name: str) -> str:
        """A saved workflow an automation can run, as the web app makes one: its id."""
        workflow_id = secrets.token_hex(16)
        self.state.workflows[workflow_id] = name
        return workflow_id

    def _workflow(self, task: Json, fields: Json) -> Json:
        """What an update's prompt, `workflow_id` and `workflow_details` save: while
        a task runs a saved workflow the server writes its prompt, and only
        `workflow_id` null stops running it."""
        if fields.get("prompt") == task["prompt"]:
            fields.pop("prompt")
        current = task["workflow_id"]
        details_given = "workflow_details" in fields
        prompt_changed = fields.get("prompt") is not None
        if "workflow_id" in fields and fields["workflow_id"] is None:
            if details_given:
                raise _invalid(DETAILS_WITHOUT_WORKFLOW)
            if current is not None and not prompt_changed:
                raise _invalid(STOP_WORKFLOW_NEEDS_PROMPT)
            return {"workflow_details": None}
        if "workflow_id" in fields or details_given:
            target = fields.get("workflow_id") or current
            if target is None:
                raise _invalid(DETAILS_WITHOUT_WORKFLOW)
            if prompt_changed:
                raise _invalid(PROMPT_WITH_WORKFLOW)
            agent = fields.get("agent_id") or task["agent_id"]
            details = fields if details_given else task
            return self._run(agent, target, details)
        if prompt_changed and current is not None:
            raise _invalid(WORKFLOW_PROMPT_OWNED)
        return {}

    def _run(self, agent_id: str, workflow_id: str, fields: Json) -> Json:
        """The prompt that runs a saved workflow, as the server writes it."""
        name = self.state.workflows.get(workflow_id)
        if name is None:
            raise Refused(_error(404, "not_found", f"Workflow {workflow_id} not found"))
        agent = self.state.agents.get(agent_id)
        prefix = "$" if agent and agent.data.get("harness") == "codex-native" else "/"
        details = (fields.get("workflow_details") or "").strip()
        prompt = f'{prefix}workflow Run the saved workflow "{name}" (ID {workflow_id}).'
        return {
            "prompt": f"{prompt}\n\n{details}" if details else prompt,
            "workflow_id": workflow_id,
            "workflow_details": details,
        }

    def _delete_task(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if self.state.tasks.pop(m["id"], None) is None:
            return _error(404, "not_found", "Scheduled task not found")
        return reply(200, {"deleted": True, "id": m["id"]})

    # sessions

    def _sessions(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        for session_id, polls in list(self.running.items()):
            if polls is None:
                continue
            if polls > 0:
                self.running[session_id] = polls - 1
            else:
                self._stop(session_id)
        params = request.url.params
        sessions = list(self.state.sessions.values())
        if params.get("include_archived") != "true":
            sessions = [s for s in sessions if not s["archived"]]
        kind = params.get("kind", "default")
        if kind != "any":
            sessions = [s for s in sessions if s["kind"] == kind]
        if params.get("agent_id"):
            sessions = [s for s in sessions if s["agent_id"] == params["agent_id"]]
        if params.get("agent_name"):
            sessions = [s for s in sessions if s["agent_name"] == params["agent_name"]]
        if params.get("project"):
            ids = {p["id"] for p in self.state.projects.values() if p["name"] == params["project"]}
            sessions = [s for s in sessions if s["project_id"] in ids]
        listed = [_listed(s) for s in sessions]
        return reply(200, {**list_page(request, listed), "page_boundary": None})

    def _create_session(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        body = body_of(request) or {}
        extra = _extra(body, SESSION_FIELDS)
        if extra is not None:
            return extra
        if "agent_id" not in body:
            return reply(422, {"detail": [{"type": "missing", "loc": ["body", "agent_id"]}]})
        git = body.get("git")
        if git is not None:
            _check_git(git)
        host_id = body.get("host_id")
        if git is not None and host_id is None:
            raise _value_error(NO_GIT_HOST)
        labels = body.get("labels") or {}
        for key, value in labels.items():
            if not isinstance(value, str):
                detail = {
                    "type": "string_type",
                    "loc": ["labels", key],
                    "msg": "Input should be a valid string",
                }
                return reply(422, {"detail": [detail]})
        if host_id is not None and body.get("workspace") is None:
            raise _invalid("workspace required when host_id is set")
        project_id = body.get("project_id")
        if project_id and project_id not in self.state.projects:
            return _not_found()
        workspace = self._placement(body["agent_id"], None, host_id, body.get("workspace"))
        if git is not None and host_id is not None and workspace is not None:
            workspace = self._worktree(host_id, workspace, git)
        session_id = self.add_session(
            body.get("title") or "",
            agent_id=body["agent_id"],
            host_id=host_id,
            workspace=workspace,
            project_id=project_id or None,
            labels={**labels, **SERVER_LABELS},
        )
        return reply(201, self.state.sessions[session_id])

    def _worktree(self, host_id: str, workspace: str, git: Json) -> str:
        """The worktree a session's `git` block makes, as `git worktree add`
        would: at `<clone>-worktrees/<branch with / as ->`, or, with
        `existing_worktree`, the one `workspace` names. Returns its path."""
        branch = git["branch_name"]
        failed = "worktree creation failed: "
        if git.get("existing_worktree"):
            for (host, _), listed in self.state.worktrees.items():
                for tree in listed:
                    if host == host_id and tree["path"] == workspace and not tree["is_main"]:
                        if tree["branch"] != branch:
                            raise _invalid(f"{failed}{workspace} is on '{tree['branch']}'")
                        return workspace
            raise _invalid(f"{failed}no worktree at {workspace}")
        trees = self.state.worktrees.get((host_id, workspace))
        if trees is None:
            raise _invalid(f"{failed}not a git repository: {workspace}")
        branches = self.state.branches.setdefault((host_id, workspace), set())
        if git.get("existing_branch"):
            if branch not in branches:
                raise _invalid(f"{failed}invalid reference: {branch}")
            used = next((t["path"] for t in trees if t["branch"] == branch), None)
            if used is not None:
                raise _invalid(f"{failed}'{branch}' is already used by worktree at '{used}'")
        elif branch in branches:
            raise _invalid(f"{failed}a branch named '{branch}' already exists")
        path = f"{workspace}-worktrees/{branch.replace('/', '-')}"
        try:
            os.makedirs(path)
        except FileExistsError:
            raise _invalid(f"{failed}'{path}' already exists") from None
        self.made.add(path)
        trees.append({"path": path, "branch": branch, "is_main": False, "detached": False})
        branches.add(branch)
        return path

    def _shell(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        session = self.state.sessions.get(m["id"])
        if session is None:
            return _error(404, "not_found", "Session not found")
        agent = self.state.agents.get(session["agent_id"])
        if agent is None or "os_env" not in agent.config or m["env"] != "default":
            return _error(404, "not_found", f"Resource {m['env']!r} not found")
        body = body_of(request) or {}
        self.commands.append(body["command"])
        result = self.shell(session, body["command"], int(body.get("timeout") or 30))
        return reply(200, {"object": "session.environment.shell_result", "cwd": None, **result})

    def _event(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        """A user message, recorded with no turn run, or an interrupt, which
        bypasses the session's items."""
        if m["id"] not in self.state.sessions:
            return _error(404, "not_found", "Session not found")
        body = body_of(request) or {}
        if body.get("type") == "message":
            text = "".join(c.get("text", "") for c in body["data"]["content"])
            self.messages.append((m["id"], text))
            return reply(202, {"queued": False, "item_id": _new_id("item")})
        if body.get("type") != "interrupt":
            raise _invalid(f"Unknown event type: {body.get('type')!r}")
        self.interrupts.append(m["id"])
        self._stop(m["id"])
        return reply(202, {"queued": False})

    def _stop(self, session_id: str) -> None:
        self.running.pop(session_id, None)
        self.state.sessions[session_id]["status"] = "idle"

    def _update_session(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        session = self.state.sessions.get(m["id"])
        if session is None:
            return _error(404, "not_found", "Session not found")
        body = body_of(request) or {}
        if "project_id" in body:
            if body["project_id"] is None:
                raise _invalid(
                    'project_id must be a project id or "" to unfile; '
                    "omit the field to leave membership unchanged"
                )
            if body["project_id"]:
                self._project_or_404(body["project_id"])
            body["project_id"] = body["project_id"] or None
        if body.get("archived") and body.get("delete_worktree"):
            self._remove_worktree(session)
        session.update({k: v for k, v in body.items() if k != "delete_worktree"})
        return reply(200, session)

    def _remove_worktree(self, session: Json) -> None:
        """An archive's `delete_worktree`: the session's worktree goes, if it
        isn't a repo's main one, and its branch stays."""
        for (host, _), trees in self.state.worktrees.items():
            for tree in list(trees):
                if host == session["host_id"] and tree["path"] == session["workspace"]:
                    if tree["is_main"]:
                        return
                    trees.remove(tree)
                    if tree["path"] in self.made:
                        shutil.rmtree(tree["path"], ignore_errors=True)
                    return

    def _delete_session(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if self.state.sessions.pop(m["id"], None) is None:
            return _error(404, "not_found", "Session not found")
        self.running.pop(m["id"], None)
        return reply(200, {"id": m["id"], "deleted": True})

    def _session(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        session = self.state.sessions.get(m["id"])
        return reply(200, session) if session else _not_found()

    def _children(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        """Breadth-first; an archived child hides its subtree."""
        if m["id"] not in self.state.sessions:
            return _not_found()
        descendants = request.url.params.get("descendants") == "true"
        rows: list[Json] = []
        level, depth = [m["id"]], 1
        while level:
            children = [
                s
                for parent in level
                for s in reversed(list(self.state.sessions.values()))
                if s["parent_session_id"] == parent and not s["archived"]
            ]
            rows += [{**s, "depth": depth} if descendants else s for s in children]
            level = [s["id"] for s in children] if descendants else []
            depth += 1
        return reply(200, list_page(request, rows))

    def _resolve(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        session = self.state.sessions.get(m["id"])
        if session is None:
            return _not_found()
        body = body_of(request) or {}
        pending = session["pending_elicitations"]
        session["pending_elicitations"] = [e for e in pending if e["elicitation_id"] != m["eid"]]
        if len(session["pending_elicitations"]) < len(pending):
            self.answers.append((m["id"], m["eid"], body.get("content") or {}))
        return reply(202, {"queued": False})

    # scheduled tasks' runs

    def _run_task(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        task = self.state.tasks.get(m["id"])
        if task is None:
            return _not_found()
        run = {
            "id": secrets.token_hex(16),
            "scheduled_task_id": task["id"],
            "status": "scheduled",
            "scheduled_at": _now(),
            "conversation_id": None,
            "fired_at": None,
            "finished_at": None,
            "error_code": None,
            "error_detail": None,
        }
        self.state.runs.setdefault(task["id"], []).insert(0, run)
        return reply(202, {"triggered": True, "id": task["id"], "run_id": run["id"]})

    def settle_run(self, run_id: str, status: str, *, conversation_id: str | None = None) -> None:
        """A run moves on: `running`, `succeeded`, `failed` or `skipped`. A run
        that fires with no `conversation_id` gets a session of the task's agent,
        labelled with its origin as the server labels it: busy while `running`,
        idle after."""
        run = next(r for runs in self.state.runs.values() for r in runs if r["id"] == run_id)
        if conversation_id is None and status != "skipped":
            conversation_id = run["conversation_id"]
            if conversation_id is None:
                task = self.state.tasks[run["scheduled_task_id"]]
                conversation_id = self.add_session(
                    f"{task['name']} run",
                    agent_id=task["agent_id"],
                    labels={ORIGIN_LABEL: task["id"]},
                )
            if status == "running":
                self.run_session(conversation_id)
            else:
                self.stop_session(conversation_id)
        run.update(status=status, conversation_id=conversation_id)
        run["fired_at"] = run["fired_at"] or _now()
        if status in ("succeeded", "failed", "skipped"):
            run["finished_at"] = _now()

    def _task_runs(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        if m["id"] not in self.state.tasks:
            return _not_found()
        runs, cursor = cursor_page(request, self.state.runs.get(m["id"], []), default=100)
        return reply(200, {"runs": runs, "next_cursor": cursor})

    # hosts' worktrees

    def _worktrees(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        host = next((h for h in self.state.hosts if h["host_id"] == m["id"]), None)
        if host is None:
            return reply(404, {"detail": "host not found"})
        if host["status"] != "online":
            return reply(409, {"detail": f"host '{host['name']}' is offline"})
        path = request.url.params.get("path", "")
        trees = self.state.worktrees.get((host["host_id"], path))
        if trees is None:
            return reply(400, {"detail": f"not a git repository: {path}"})
        return reply(200, {"object": "list", "data": trees})

    # the Inbox

    def _inbox(self, request: httpx.Request, _: dict[str, str]) -> httpx.Response:
        statuses = request.url.params.get_list("status")
        for n, status in enumerate(statuses):
            if status not in INBOX_STATUSES:
                expected = " or ".join(f"'{s}'" for s in INBOX_STATUSES)
                detail = {"type": "literal_error", "loc": ["query", "status", n], "msg": expected}
                return reply(422, {"detail": [detail]})
        items = [i for i in self.state.inbox if not statuses or i["status"] in statuses]
        after = request.url.params.get("created_after")
        if after is not None:
            items = [i for i in items if i["created_at"] > int(after)]
        page, cursor = cursor_page(
            request, items, default=50, cursor=lambda i: f"{i['created_at']}:{i['id']}"
        )
        unread = sum(i["status"] == "unread" for i in self.state.inbox)
        return reply(
            200,
            {
                "data": page,
                "next_cursor": cursor,
                "unread_count": unread,
                "unread_count_capped": unread >= 100,
            },
        )

    def _update_item(self, request: httpx.Request, m: dict[str, str]) -> httpx.Response:
        body = body_of(request) or {}
        if (body.get("resolution") == "action_taken") != ("resolution_action" in body):
            raise _value_error("resolution_action goes only with resolution action_taken")
        item = next((i for i in self.state.inbox if i["id"] == m["id"]), None)
        if item is None:
            return _error(404, "not_found", "Inbox item not found")
        action = body.get("resolution_action")
        if action is not None and action >= len(item["actions"]):
            raise _invalid("No such action on this item")
        resolution = body.get("resolution")
        if resolution is not None:
            item.update(
                resolution=resolution,
                resolution_action=action,
                status=RESOLUTION_STATUS[resolution],
                resolved_at=None if resolution == "none" else _now(),
            )
        elif "status" in body:
            item["status"] = body["status"]
        unread = sum(i["status"] == "unread" for i in self.state.inbox)
        return reply(200, {**item, "unread_count": unread, "unread_count_capped": False})

    # checks

    def _placement(
        self, agent_id: str, mode: str | None, host_id: str | None, workspace: str | None
    ) -> str | None:
        """Where a task or session runs, checked as the server does: its agent,
        its permission mode, its host, and its workspace on that host. Returns
        the workspace's real path."""
        if mode is not None and not any(mode in modes for modes in PERMISSION_MODES.values()):
            raise _invalid(f"Unsupported permission_mode: {mode!r}")
        agent = self.state.agents.get(agent_id)
        if agent is None:
            raise Refused(_error(404, "not_found", f"Agent {agent_id} not found"))
        harness = agent.data.get("harness")
        if mode is not None and mode not in PERMISSION_MODES.get(str(harness), ()):
            raise _invalid(f"permission_mode {mode!r} is not supported for {harness!r}")
        host = None
        if host_id is not None:
            host = next((h for h in self.state.hosts if h["host_id"] == host_id), None)
            if host is None:
                raise Refused(reply(404, {"detail": "host not found"}))
        if workspace is None:
            return None
        if host is None:
            raise _invalid("host_id required when workspace is set")
        if not workspace.startswith("/"):
            raise _invalid("workspace must be an absolute path starting with /")
        name = host["name"]
        if host["status"] != "online":
            raise _invalid(f"host '{name}' is offline; reconnect the host and try again")
        if not os.path.exists(workspace):
            raise _invalid(f"workspace path does not exist on host '{name}': {workspace}")
        if not os.path.isdir(workspace):
            raise _invalid(f"workspace path is not a directory on host '{name}': {workspace}")
        return os.path.realpath(workspace)

    def _project_or_404(self, project_id: str) -> None:
        if project_id not in self.state.projects:
            raise Refused(_error(404, "not_found", "Project not found"))


def _check_git(git: Json) -> None:
    """The `git` block's own checks, which come before the session's. A field
    aif doesn't send is refused, as for the session's."""
    extra = [key for key in git if key not in GIT_FIELDS]
    if extra:
        detail = [{"type": "extra_forbidden", "loc": ["git", key]} for key in extra]
        raise Refused(reply(422, {"detail": detail}))
    if "branch_name" not in git:
        detail = [{"type": "missing", "loc": ["git", "branch_name"], "msg": "Field required"}]
        raise Refused(reply(422, {"detail": detail}))
    if git.get("existing_branch") and git.get("existing_worktree"):
        raise _value_error("existing_branch and existing_worktree cannot both be true")
    for flag in ("existing_branch", "existing_worktree"):
        if git.get(flag) and git.get("base_branch") is not None:
            raise _value_error(f"base_branch cannot be set when {flag} is true")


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
