"""The Omnigent provider: the factory's agents, its four projects and its
automations, and the `mcp` and `control` tokens (docs/design/m1-plan.md,
Resources, rows 12 to 15).

Every bundle is an agent, a disabled role's too, uploaded with the `mcp`
token filled in. The state records the archive's hash and the version the
server gave it, so a changed bundle, token or version uploads it again. The
four projects are `<prefix> · <phase>`. With `intake.conversation`, Plan's
config makes its "+" start the intake agent on the factory host, in the
clone. A project deleted on the server is made again, and its open sessions
and automations are moved into the new one. Each automation runs on the
factory host, in the clone, and is created paused: the Brain switches them on
(M2).

Something on the server by one of these names, but not by the id the state
records, is a clash: the plan stops rather than take it over. The tokens are
in the env file, made by the first agent's apply.
"""

import contextlib
import hashlib
import os
import secrets
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import cached_property, partial
from typing import Any

from ruamel.yaml import YAML

from ai_factory.catalog.load import PROJECT_NAMES, Project
from ai_factory.clients.http import SECRETS, HttpError
from ai_factory.clients.omnigent import bundle_archive
from ai_factory.errors import AifError
from ai_factory.provision import envfile
from ai_factory.provision.context import Context
from ai_factory.provision.host import HOST
from ai_factory.provision.host import NAME as HOST_PROVIDER
from ai_factory.provision.model import Change, Resource
from ai_factory.provision.state import Record
from ai_factory.render.automations import automation_path
from ai_factory.render.bundle import MCP_TOKEN, MCP_TOKEN_ENV, PERMISSION_MODES, Bundle
from ai_factory.render.context import agent_name, project_name
from ai_factory.runtime.lifecycle import ROUTE
from ai_factory.spec.resolve import automations

NAME = "omnigent"
AGENT = "agent"
PROJECT = "project"
AUTOMATION = "automation"
CONTROL_TOKEN_ENV = "AIF_CONTROL_TOKEN"
"""The Brain's control token (M2)."""
TOKENS = (MCP_TOKEN_ENV, CONTROL_TOKEN_ENV)
ARCHIVED = {"archived": True, "delete_worktree": True}
PAUSED = {"state": "paused"}
RUNNING = ("running", "waiting")
"""A session's statuses while it runs a turn."""
CONFIG = ("agent_id", "host_id", "workspace", "use_worktree")
"""The keys of Plan's config that aif sets, with `intake.conversation`."""
SHOWN = {
    "agent_id": "agent",
    "project_id": "project",
    "host_id": "host",
    "model_override": "model",
    "workflow_id": "workflow",
}
"""The task's fields by the names the automation's file gives them."""
ARCHIVES = "archives its sessions first"
AGAIN = "again, with its sessions and automations"
MOVES = "moves in the old one's sessions and automations"

Json = dict[str, Any]


@dataclass(frozen=True)
class Ids:
    """The ids an automation and Plan's config name: the agents' and the
    projects', by name, and the factory host's."""

    agents: Mapping[str, str]
    projects: Mapping[str, str]
    host: str | None
    workspace: str
    """The clone, as the host stores it: its real path."""


class OmnigentLive:
    """What the server has, read once."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.client = ctx.clients.omnigent

    @cached_property
    def agents(self) -> list[Json]:
        return self.client.agents()

    @cached_property
    def projects(self) -> list[Json]:
        return self.client.projects()

    @cached_property
    def tasks(self) -> list[Json]:
        return self.client.scheduled_tasks()

    def ids(self) -> Ids:
        """The ids the state records for what is on the server."""
        ctx = self.ctx
        agents = {a.get("id") for a in self.agents}
        projects = {p.get("id") for p in self.projects}
        return Ids(
            {
                name: record["id"]
                for name, record in _records(ctx, AGENT).items()
                if record.get("id") in agents
            },
            {
                project_name(ctx.spec, phase): record["id"]
                for phase in PROJECT_NAMES
                if (record := _project_record(ctx, phase)[1]) is not None
                and record.get("id") in projects
            },
            _host_id(ctx),
            _workspace(ctx),
        )


class OmnigentProvider:
    """Plans the agents, then the projects, then the automations. An
    automation's prune comes first, so no task names an agent being deleted."""

    name = NAME
    needs: tuple[str, ...] = (HOST_PROVIDER,)

    def plan(self, ctx: Context) -> list[Change]:
        live = OmnigentLive(ctx)
        agents, old_agents = _plan_agents(ctx, live)
        ids = live.ids()
        projects = _plan_projects(ctx, live, ids)
        tasks, old_tasks = _plan_automations(ctx, live, ids)
        return [*old_tasks, *agents, *old_agents, *projects, *tasks]

    def apply(self, ctx: Context, change: Change) -> None:
        kind, action = change.resource.kind, change.action
        if kind == AGENT and action in ("create", "update"):
            _upload(ctx, change.resource.name)
        elif kind == AGENT and action == "delete":
            _delete_agent(ctx, change.resource.name)
        elif kind == PROJECT and action in ("create", "update"):
            _apply_project(ctx, change)
        elif kind == AUTOMATION and action in ("create", "update"):
            _apply_automation(ctx, change)
        elif kind == AUTOMATION and action == "delete":
            _delete_automation(ctx, change.resource.name)
        else:
            raise ValueError(f"omnigent can't {action} {change.resource}")


# agents


def _plan_agents(ctx: Context, live: OmnigentLive) -> tuple[list[Change], list[Change]]:
    tokens = _tokens(ctx)
    token = tokens.get(MCP_TOKEN_ENV) if len(tokens) == len(TOKENS) else None
    rows, taken = [], []
    for bundle in ctx.tree.bundles:
        record = ctx.state.get(NAME, AGENT, bundle.name)
        found = [a for a in live.agents if a.get("name") == bundle.name]
        ours = _ours(record, found)
        if any(agent is not ours for agent in found):
            taken.append(bundle.name)
            continue
        resource = Resource(NAME, AGENT, bundle.name)
        if ours is None or record is None:
            rows.append(Change(resource, "create"))
        elif (
            token is None
            or record.get("hash") != _digest(_archive(bundle, token))
            or record.get("version") != ours.get("version")
        ):
            rows.append(Change(resource, "update"))
        else:
            rows.append(Change(resource, "no-op"))
    if taken:
        factory = ctx.spec.factory.name
        raise AifError(
            f"the Omnigent server already has {_count(len(taken), 'agent')} named "
            f"{_and(sorted(taken))}, not made by {factory}'s apply, which would replace them",
            "set factory.name to another name. If "
            + _lost(factory, "them" if len(taken) > 1 else "it"),
        )
    wanted = {bundle.name for bundle in ctx.tree.bundles}
    on_server = {a.get("id") for a in live.agents}
    old = []
    for name, record in _records(ctx, AGENT).items():
        if name in wanted:
            continue
        if record.get("id") in on_server:
            old.append(Change(Resource(NAME, AGENT, name), "delete", ARCHIVES))
        else:
            ctx.state.remove(NAME, AGENT, name)
    return rows, old


def _upload(ctx: Context, name: str) -> None:
    bundle = next((b for b in ctx.tree.bundles if b.name == name), None)
    if bundle is None:
        raise ValueError(f"no bundle makes the agent {name}")
    archive = _archive(bundle, _made_tokens(ctx)[MCP_TOKEN_ENV])
    agent = ctx.clients.omnigent.upload_agent(archive)
    record = {"id": agent["id"], "hash": _digest(archive), "version": agent.get("version")}
    ctx.state.put(NAME, AGENT, name, record)


def _delete_agent(ctx: Context, name: str) -> None:
    """Archive the agent's open sessions, then delete it, even if a session
    still uses it."""
    record = ctx.state.get(NAME, AGENT, name)
    if record is not None and record.get("id") is not None:
        _archive_sessions(ctx, record["id"])
        _deleted(partial(ctx.clients.omnigent.delete_agent, record["id"], force=True))
    ctx.state.remove(NAME, AGENT, name)


def _archive_sessions(ctx: Context, agent_id: str) -> int:
    client = ctx.clients.omnigent
    sessions = client.sessions(agent_id=agent_id)
    for session in sessions:
        client.update_session(session["id"], ARCHIVED)
    return len(sessions)


def _archive(bundle: Bundle, token: str) -> bytes:
    """The bundle as Omnigent takes it, with the `mcp` token filled in."""
    files = {path: text.replace(MCP_TOKEN, token) for path, text in bundle.files.items()}
    return bundle_archive(files)


def _digest(archive: bytes) -> str:
    return hashlib.sha256(archive).hexdigest()


# the tokens


def _tokens(ctx: Context) -> dict[str, str]:
    """The tokens the env file has."""
    env = envfile.read(ctx.paths.env)
    return {key: SECRETS.add(env[key]) for key in TOKENS if env.get(key)}


def _made_tokens(ctx: Context) -> dict[str, str]:
    """The tokens, with any the env file lacks made and written to it."""
    tokens = _tokens(ctx)
    made = {key: SECRETS.add(secrets.token_urlsafe(32)) for key in TOKENS if key not in tokens}
    if made:
        envfile.update(ctx.paths.env, made)
    return {**tokens, **made}


# projects


def _plan_projects(ctx: Context, live: OmnigentLive, ids: Ids) -> list[Change]:
    spec = ctx.spec
    by_id = {p.get("id"): p for p in live.projects}
    rows, taken = [], []
    for phase in PROJECT_NAMES:
        name = project_name(spec, phase)
        _, record = _project_record(ctx, phase)
        found = by_id.get(record.get("id")) if record is not None else None
        if any(p.get("name") == name and p is not found for p in live.projects):
            taken.append(name)
            continue
        resource = Resource(NAME, PROJECT, name)
        data = {"project": phase}
        starts = _starts(ctx, phase)
        if found is None or record is None:
            detail = AGAIN if record is not None else starts
            rows.append(Change(resource, "create", detail, data=data))
            continue
        parts = []
        if found.get("name") != name:
            parts.append(f"renamed from {found.get('name')}")
        config = found.get("config") or {}
        if config != _config(ctx, phase, config, ids):
            parts.append(starts or "its config")
        if record.get("moving") is not None:
            parts.append(MOVES)
        rows.append(Change(resource, "update" if parts else "no-op", ", ".join(parts), data=data))
    if taken:
        factory = spec.factory.name
        raise AifError(
            f"the Omnigent server already has {_count(len(taken), 'project')} named "
            f"{_and([repr(t) for t in sorted(taken)])}, not made by {factory}'s apply",
            "set omnigent.project_prefix to another name. If "
            + _lost(factory, "them" if len(taken) > 1 else "it"),
        )
    return rows


def _apply_project(ctx: Context, change: Change) -> None:
    phase: Project = change.data["project"]
    name = change.resource.name
    client = ctx.clients.omnigent
    held, record = _project_record(ctx, phase)
    ids = _recorded_ids(ctx, intake=True) if _conversation(ctx, phase) else None
    if change.action == "create":
        made = client.create_project(name, _config(ctx, phase, {}, ids))
        new: Record = {"id": made["id"], "project": phase}
        if record is not None and record.get("id") is not None:
            new["moving"] = record["id"]
        _put_project(ctx, held, name, new)
        record = new
    else:
        if record is None:
            raise ValueError(f"the state records no {change.resource}")
        found = client.project(record["id"])
        if found is None:
            raise AifError(f"{change.resource} is gone from the server", "run aif apply again")
        rename = name if found.get("name") != name else None
        have = found.get("config") or {}
        config = _config(ctx, phase, have, ids)
        if rename is not None or config != have:
            client.update_project(
                record["id"], name=rename, config=config if config != have else None
            )
        _put_project(ctx, held, name, record)
    moving = record.get("moving")
    if moving is not None:
        _move(ctx, moving, record["id"])
        _put_project(ctx, name, name, {k: v for k, v in record.items() if k != "moving"})


def _move(ctx: Context, old: str, new: str) -> None:
    """Move a deleted project's open sessions and its tasks into the new one."""
    client = ctx.clients.omnigent
    for session in client.sessions():
        if session.get("project_id") == old:
            client.update_session(session["id"], {"project_id": new})
    for task in client.scheduled_tasks():
        if task.get("project_id") == old:
            client.update_scheduled_task(task["id"], {"project_id": new})


def _config(ctx: Context, phase: Project, found: Json, ids: Ids | None) -> Json:
    """The project's config, from the one it has: with `intake.conversation`,
    Plan's "+" starts the intake agent on the factory host, in the clone. Only
    those keys are aif's, and only in Plan: the rest, such as an icon, stay as
    set. Without it, Plan loses them if they still start the intake agent."""
    if _conversation(ctx, phase):
        assert ids is not None
        return {
            **found,
            "agent_id": ids.agents.get(_intake(ctx)),
            "host_id": ids.host,
            "workspace": ids.workspace,
            "use_worktree": False,
        }
    intake = ctx.state.get(NAME, AGENT, _intake(ctx)) or {}
    if phase == "plan" and intake.get("id") is not None and found.get("agent_id") == intake["id"]:
        return {key: value for key, value in found.items() if key not in CONFIG}
    return found


def _conversation(ctx: Context, phase: Project) -> bool:
    return phase == "plan" and ctx.spec.intake.conversation.enabled


def _starts(ctx: Context, phase: Project) -> str:
    if not _conversation(ctx, phase):
        return ""
    return f'"+" in {PROJECT_NAMES["plan"]} starts {_intake(ctx)} in the clone'


def _intake(ctx: Context) -> str:
    role = ROUTE["conversation"].role
    assert role is not None
    return agent_name(ctx.spec, role)


def _project_record(ctx: Context, phase: Project) -> tuple[str | None, Record | None]:
    """The project's record, by the name it had when it was recorded."""
    for name, record in _records(ctx, PROJECT).items():
        if record.get("project") == phase:
            return name, record
    return None, None


def _put_project(ctx: Context, held: str | None, name: str, record: Record) -> None:
    if held is not None and held != name:
        ctx.state.remove(NAME, PROJECT, held)
    ctx.state.put(NAME, PROJECT, name, record)


# automations


def _plan_automations(
    ctx: Context, live: OmnigentLive, ids: Ids
) -> tuple[list[Change], list[Change]]:
    files = _files(ctx)
    rows, taken = [], []
    for name, file in files.items():
        record = ctx.state.get(NAME, AUTOMATION, name)
        found = [t for t in live.tasks if t.get("name") == name]
        ours = next((t for t in live.tasks if _is(record, t)), None)
        if any(task is not ours for task in found):
            taken.append(name)
            continue
        resource = Resource(NAME, AUTOMATION, name)
        if ours is None:
            rows.append(Change(resource, "create", "paused"))
            continue
        want = _task(ctx, file, ids)
        changed = [SHOWN.get(key, key) for key, value in want.items() if ours.get(key) != value]
        rows.append(Change(resource, "update" if changed else "no-op", ", ".join(changed)))
    if taken:
        factory = ctx.spec.factory.name
        raise AifError(
            f"the Omnigent server already has {_count(len(taken), 'automation')} named "
            f"{_and(sorted(taken))}, not made by {factory}'s apply",
            "set factory.name to another name. If "
            + _lost(factory, "them" if len(taken) > 1 else "it"),
        )
    on_server = {t.get("id") for t in live.tasks}
    old = []
    for name, record in _records(ctx, AUTOMATION).items():
        if name in files:
            continue
        if record.get("id") in on_server:
            old.append(Change(Resource(NAME, AUTOMATION, name), "delete"))
        else:
            ctx.state.remove(NAME, AUTOMATION, name)
    return rows, old


def _apply_automation(ctx: Context, change: Change) -> None:
    name = change.resource.name
    file = _files(ctx).get(name)
    if file is None:
        raise ValueError(f"no automation's file makes {name}")
    ids = _recorded_ids(ctx, agent=file["agent"], project=file["project"])
    assert ids.host is not None
    want = _task(ctx, file, ids)
    client = ctx.clients.omnigent
    _check_host(ctx, ids.host)
    record = ctx.state.get(NAME, AUTOMATION, name)
    if change.action == "update" and record is not None:
        client.update_scheduled_task(record["id"], want)
        return
    task = client.create_scheduled_task({k: v for k, v in want.items() if v is not None})
    try:
        client.update_scheduled_task(task["id"], PAUSED)
    except BaseException:
        with contextlib.suppress(Exception):
            client.delete_scheduled_task(task["id"])
        raise
    ctx.state.put(NAME, AUTOMATION, name, {"id": task["id"]})


def _delete_automation(ctx: Context, name: str) -> None:
    record = ctx.state.get(NAME, AUTOMATION, name)
    if record is not None and record.get("id") is not None:
        _deleted(partial(ctx.clients.omnigent.delete_scheduled_task, record["id"]))
    ctx.state.remove(NAME, AUTOMATION, name)


def _files(ctx: Context) -> dict[str, Json]:
    """Each automation's file, by its task's name."""
    yaml = YAML(typ="safe")
    out = {}
    for automation in automations(ctx.spec):
        data = yaml.load(ctx.tree.files[automation_path(automation.key)])
        out[str(data["name"])] = data
    return out


def _task(ctx: Context, file: Mapping[str, Any], ids: Ids) -> Json:
    """The task an automation's file makes, as the server holds it: every
    field it creates or updates, `state` aside. No saved workflow: an update
    sends `workflow_id` null, without which the server keeps a workflow someone
    attached and refuses the file's prompt."""
    bundle = next(b for b in ctx.tree.bundles if b.name == file["agent"])
    return {
        "name": file["name"],
        "prompt": file["prompt"],
        "workflow_id": None,
        "rrule": file["rrule"],
        "agent_id": ids.agents.get(file["agent"]),
        "timezone": file["timezone"],
        "model_override": file.get("model"),
        "reasoning_effort": None,
        "permission_mode": PERMISSION_MODES[bundle.role.harness],
        "max_cost_usd": file.get("max_cost_usd"),
        "session_mode": file["session_mode"],
        "workspace": ids.workspace,
        "base_branch": file.get("base_branch"),
        "host_id": ids.host,
        "project_id": ids.projects.get(file["project"]),
    }


def _check_host(ctx: Context, host_id: str) -> None:
    """The server checks an automation's workspace on its host, which must be online."""
    host = ctx.clients.omnigent.host(host_id)
    if host is None or host.get("status") != "online":
        raise AifError(
            f"the factory host {ctx.spec.omnigent.host} isn't online on "
            f"{ctx.spec.omnigent.server}, so its automations can't be checked there",
            f"run aif apply --only host, and see its log, {ctx.paths.host_log}",
        )


# ids


def _recorded_ids(
    ctx: Context, *, agent: str | None = None, project: str | None = None, intake: bool = False
) -> Ids:
    """The ids that apply needs, from the state, which the changes before it
    recorded: the host's, and the agent's and project's named."""
    spec = ctx.spec
    host = _host_id(ctx)
    if host is None:
        raise AifError(
            f"the state records no id for the factory host {spec.omnigent.host}",
            "run aif apply --only host",
        )
    agents = [agent] if agent is not None else []
    if intake:
        agents.append(_intake(ctx))
    agent_ids = {}
    for name in agents:
        record = ctx.state.get(NAME, AGENT, name)
        if record is None or record.get("id") is None:
            raise AifError(f"the state records no id for the agent {name}", "run aif apply again")
        agent_ids[name] = record["id"]
    project_ids = {}
    if project is not None:
        phase = next((p for p in PROJECT_NAMES if project_name(spec, p) == project), None)
        record = _project_record(ctx, phase)[1] if phase is not None else None
        if record is None or record.get("id") is None:
            raise AifError(
                f"the state records no id for the project {project!r}", "run aif apply again"
            )
        project_ids[project] = record["id"]
    return Ids(agent_ids, project_ids, host, _workspace(ctx))


def _host_id(ctx: Context) -> str | None:
    record = ctx.state.get(HOST_PROVIDER, HOST, ctx.spec.omnigent.host) or {}
    host_id = record.get("id")
    return host_id if isinstance(host_id, str) else None


def _workspace(ctx: Context) -> str:
    return os.path.realpath(ctx.paths.clone(ctx.spec.workspace.clone))


# retire


def retire(ctx: Context) -> list[str]:
    """Deletes the factory's automations, archives its agents' open sessions
    and deletes its agents, then deletes its projects (retiring, step 6), and
    removes the tokens from the env file. Only what the state records is
    deleted. Your sessions and automations filed in its projects are unfiled
    first: a deleted project's sessions show nowhere (S13). Returns what it
    did."""
    client = ctx.clients.omnigent
    done = []
    unfiled = _unfile_yours(ctx)
    if unfiled:
        done.append(f"{_and(unfiled)} of yours, unfiled from its projects")
    tasks = 0
    for name, record in _records(ctx, AUTOMATION).items():
        if record.get("id") is not None:
            tasks += _deleted(partial(client.delete_scheduled_task, record["id"]))
        ctx.state.remove(NAME, AUTOMATION, name)
    agents = sessions = 0
    for name, record in _records(ctx, AGENT).items():
        if record.get("id") is not None:
            sessions += _archive_sessions(ctx, record["id"])
            agents += _deleted(partial(client.delete_agent, record["id"], force=True))
        ctx.state.remove(NAME, AGENT, name)
    projects = 0
    for name, record in _records(ctx, PROJECT).items():
        if record.get("id") is not None:
            projects += _deleted(partial(client.delete_project, record["id"]))
        ctx.state.remove(NAME, PROJECT, name)
    tokens = [key for key in TOKENS if key in envfile.read(ctx.paths.env)]
    envfile.update(ctx.paths.env, dict.fromkeys(TOKENS))
    if tasks:
        done.append(_count(tasks, "automation"))
    if agents:
        archived = f", and {_count(sessions, 'open session')} archived" if sessions else ""
        done.append(_count(agents, "agent") + archived)
    if projects:
        done.append(_count(projects, "project"))
    if tokens:
        done.append(f"{_and(tokens)}, from {ctx.paths.env}")
    return done


def _unfile_yours(ctx: Context) -> list[str]:
    """Move the sessions and automations filed in the factory's projects that
    aren't the factory's out of them, archived sessions too. Returns how many
    of each it moved."""
    client = ctx.clients.omnigent
    if not _ids(ctx, PROJECT):
        return []
    sessions, tasks = _yours(ctx, client.sessions(include_archived=True), client.scheduled_tasks())
    for session in sessions:
        client.update_session(session["id"], {"project_id": ""})
    for task in tasks:
        client.update_scheduled_task(task["id"], {"project_id": None})
    return _counts([(len(sessions), "session"), (len(tasks), "automation")])


def _yours(ctx: Context, sessions: list[Json], tasks: list[Json]) -> tuple[list[Json], list[Json]]:
    """Of these, the sessions and automations filed in the factory's projects
    that aren't the factory's."""
    projects = _ids(ctx, PROJECT)
    agents, ours = _ids(ctx, AGENT), _ids(ctx, AUTOMATION)
    filed = [s for s in sessions if s.get("project_id") in projects]
    return (
        [s for s in filed if s.get("agent_id") not in agents],
        [t for t in tasks if t.get("project_id") in projects and t.get("id") not in ours],
    )


def _ids(ctx: Context, kind: str) -> set[str]:
    return {r["id"] for r in _records(ctx, kind).values() if r.get("id") is not None}


@dataclass(frozen=True)
class Held:
    """What the server holds of what the state records, by name, and what
    `retire` does besides deleting it."""

    automations: list[str]
    agents: list[str]
    projects: list[str]
    sessions: int
    """The factory's agents' open sessions, which are archived."""
    yours: list[str]
    """Yours filed in its projects, which are unfiled: `2 sessions`."""
    tokens: list[str]
    """The tokens in the env file."""
    running: list[Json]
    """The factory's agents' sessions running a turn."""


def held(ctx: Context) -> Held:
    """What `retire` would remove, as the server shows it."""
    client = ctx.clients.omnigent
    tasks, sessions = client.scheduled_tasks(), client.sessions(include_archived=True)
    agents = _ids(ctx, AGENT)
    theirs = [s for s in sessions if s.get("agent_id") in agents and not s.get("archived")]
    yours = _yours(ctx, sessions, tasks)
    return Held(
        automations=_live(ctx, AUTOMATION, tasks),
        agents=_live(ctx, AGENT, client.agents()),
        projects=_live(ctx, PROJECT, client.projects()),
        sessions=len(theirs),
        yours=_counts([(len(yours[0]), "session"), (len(yours[1]), "automation")]),
        tokens=[key for key in TOKENS if key in envfile.read(ctx.paths.env)],
        running=[s for s in theirs if s.get("status") in RUNNING],
    )


def pause(ctx: Context) -> list[str]:
    """Pause the factory's automations that aren't paused. Returns their names."""
    client = ctx.clients.omnigent
    names = {r["id"]: name for name, r in _records(ctx, AUTOMATION).items() if r.get("id")}
    paused = []
    for task in client.scheduled_tasks():
        if task.get("id") in names and task.get("state") != PAUSED["state"]:
            client.update_scheduled_task(task["id"], PAUSED)
            paused.append(names[task["id"]])
    return paused


def running(ctx: Context) -> list[Json]:
    """The factory's agents' sessions running a turn."""
    agents = _ids(ctx, AGENT)
    found = ctx.clients.omnigent.sessions()
    return [s for s in found if s.get("agent_id") in agents and s.get("status") in RUNNING]


def interrupt(ctx: Context, sessions: list[Json]) -> int:
    """Cancel these sessions' turns. Returns how many were still there."""
    client = ctx.clients.omnigent
    return sum(_deleted(partial(client.interrupt, str(s["id"]))) for s in sessions)


def agent_names(ctx: Context) -> dict[str, str]:
    """The factory's agents' names, by id."""
    return {r["id"]: name for name, r in _records(ctx, AGENT).items() if r.get("id")}


def _live(ctx: Context, kind: str, found: list[Json]) -> list[str]:
    ids = {item.get("id") for item in found}
    return [name for name, r in _records(ctx, kind).items() if r.get("id") in ids]


def _counts(counted: list[tuple[int, str]]) -> list[str]:
    return [_count(n, noun) for n, noun in counted if n]


# helpers


def _records(ctx: Context, kind: str) -> dict[str, Record]:
    """The state's records of a kind, copied, so they can be removed while read."""
    return dict(ctx.state.resources.get(NAME, {}).get(kind, {}))


def _is(record: Record | None, found: Mapping[str, Any]) -> bool:
    return record is not None and record.get("id") is not None and found.get("id") == record["id"]


def _ours(record: Record | None, found: list[Json]) -> Json | None:
    return next((item for item in found if _is(record, item)), None)


def _deleted(delete: Callable[[], None]) -> bool:
    """Delete something, or act on it; False if it was gone already."""
    try:
        delete()
    except HttpError as error:
        if error.status == 404:
            return False
        raise
    return True


def _lost(factory: str, them: str) -> str:
    return (
        f"{factory} made {them} before its .aif/state.json was lost, "
        f"delete {them} on the server first"
    )


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _and(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]
