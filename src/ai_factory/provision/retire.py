"""`aif retire`: what the factory has, the retire plan, and carrying it out.

`--list` reads what the factory has at each step of the checklist
(docs/design/operations.md, Retiring a factory), and its open work, into
`.aif/retire/inventory.json`. With `--write` it also writes the default plan,
`.aif/retire.yaml`. `--apply` shows the plan with what each step removes,
asks for the factory's name, stops the factory, then carries out the steps in
the checklist's order. A step that needs someone else stops it with exit 3;
the re-run carries on, since each step reads the live state again. The state
is saved after each step.
"""

import json
import math
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, cast, get_args

from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from ai_factory.clients.github import Json
from ai_factory.clients.http import HttpError
from ai_factory.errors import AifError
from ai_factory.identity.credential import APP_ID, APP_KEY, INSTALLATION_ID, REPOS
from ai_factory.provision import app as fa
from ai_factory.provision import brain as fb
from ai_factory.provision import databricks as fd
from ai_factory.provision import envfile, registration
from ai_factory.provision import github as gh
from ai_factory.provision import host as fh
from ai_factory.provision import omnigent as fo
from ai_factory.provision.context import Context, Waiting
from ai_factory.provision.registration import Registration
from ai_factory.provision.run import DONE, FAILED, WAITING
from ai_factory.provision.state import atomic_write
from ai_factory.runtime.lifecycle import STATE_NAMES
from ai_factory.spec.model import SLUG_PATTERN, FactorySpec

Step = Literal["installation", "principals", "omnigent", "machine", "github", "repos", "app"]
STEPS: tuple[Step, ...] = get_args(Step)
NUMBERS: dict[Step, int] = dict(zip(STEPS, (2, 3, 6, 7, 8, 9, 10), strict=True))
"""Each step's number in the checklist. Step 1, stopping, has no entry: it
always comes first. Steps 4 and 5 get entries in M4."""
Action = Literal["delete", "keep", "by_hand"]
ACTIONS: tuple[Action, ...] = get_args(Action)
MACHINE_KEEPS = ("app_key", "databricks_file", "host_config", "owner_login")
"""What step 7 can keep: the files in the last column of m1-plan's Machine paths."""
HOST_KEEPS = frozenset({"databricks_file", "host_config", "owner_login"})
"""What of MACHINE_KEEPS the host's own retire keeps."""
APP_LINES = (APP_ID, APP_KEY, INSTALLATION_ID, REPOS)
"""The env file's lines that `app_key` keeps."""
PLAN = Path(".aif") / "retire.yaml"
INVENTORY = Path(".aif") / "retire" / "inventory.json"
RETIRE_VERSION = 1
INVENTORY_VERSION = 1
IDS = ("host", "principal")
DRAIN = 600.0
"""Seconds to wait for the factory's sessions to finish their turns."""
DRAIN_POLL = 10.0
"""Seconds between looks, while waiting."""
LATER = "notices, questions and release gates: later (M2)"
FIX = "fix it, or run aif retire --list --write for the default plan"
ABOUT: dict[Step, str] = {
    "installation": "uninstall the App",
    "principals": "the factory's principal and its secret",
    "omnigent": "automations, sessions (with delete_worktree), agents, projects",
    "machine": "the units, ~/.config/ai-factory/{name}/, the factory HOME, the clone",
    "github": "factory labels, the ai-factory rulesets, the control issue",
    "repos": "keep | archive | delete",
    "app": "",
}
"""The default plan's comments."""
BY_HAND: dict[Step, str] = {
    "installation": "uninstall the App {app} from {owner}",
    "principals": "delete the principal {principal}'s secrets, then remove it from the workspace",
    "omnigent": "delete the factory's automations, agents and projects on its Omnigent server",
    "machine": "remove the factory host's unit and the factory's files on this machine",
    "github": "remove the factory's labels, rulesets and control issue",
    "repos": "keep, archive or delete the repos",
    "app": "delete the App {app}",
}
ROLE_NAMES: dict[gh.Role, str] = {"factory": "the factory repo", "monorepo": "the monorepo"}


# the plan


@dataclass(frozen=True)
class Entry:
    """A step's entry in the retire plan. `keep` is what of MACHINE_KEEPS
    step 7 keeps; `repos`, step 9's choice for each repo."""

    action: Action
    who: str = ""
    link: str = ""
    keep: frozenset[str] = frozenset()
    repos: Mapping[gh.Role, gh.RepoChoice] = field(default_factory=dict)

    def text(self) -> str:
        """The entry, as `--apply` shows it."""
        if self.action == "by_hand":
            return f"by hand ({self.who})"
        if self.repos and self.action != "keep":
            return ", ".join(f"{self.repos[role]} {ROLE_NAMES[role]}" for role in gh.ROLES)
        if self.keep:
            return f"delete, but keep {_and(sorted(self.keep))}"
        return self.action


@dataclass(frozen=True)
class RetirePlan:
    factory: str
    steps: Mapping[Step, Entry]


def read_plan(ctx: Context) -> RetirePlan:
    """The factory repo's `.aif/retire.yaml`."""
    path = ctx.root / PLAN
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise AifError(
            f"there is no retire plan, {PLAN}", "run aif retire --list --write"
        ) from None
    except (OSError, UnicodeDecodeError) as error:
        raise AifError(f"can't read {PLAN}: {error}", FIX) from None
    return parse(text, ctx.spec)


def parse(text: str, spec: FactorySpec) -> RetirePlan:
    """A retire plan for this spec's factory. Anything else is an AifError."""
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError as error:
        first = str(error).strip().splitlines()[0] if str(error).strip() else "it can't be read"
        raise AifError(f"{PLAN} isn't valid YAML: {first}", FIX) from None
    if not isinstance(data, dict):
        raise AifError(f"{PLAN} isn't a mapping", FIX)
    _keys(data, "", ("retire_version", "factory", "steps"), required=True)
    version = data["retire_version"]
    if version != RETIRE_VERSION or isinstance(version, bool):
        raise _invalid("retire_version", f"is {version!r}: this aif reads {RETIRE_VERSION}")
    name = spec.factory.name
    if data["factory"] != name:
        raise AifError(
            f"{PLAN} is for {data['factory']!r}, not {name}",
            "run aif retire --list --write, which writes this factory's plan",
        )
    steps = data["steps"]
    if not isinstance(steps, dict):
        raise _invalid("steps", "isn't a mapping")
    _keys(steps, "steps", STEPS)
    return RetirePlan(name, {s: _entry(s, steps[s], spec) for s in STEPS if s in steps})


def _entry(step: Step, value: Any, spec: FactorySpec) -> Entry:
    where = f"steps.{step}"
    if step == "repos" and isinstance(value, dict) and "action" not in value:
        return _repos(value, spec)
    shorthand = isinstance(value, str)
    if shorthand:
        value = {"action": value}
    if not isinstance(value, dict):
        raise _invalid(where, f"is {value!r}: give delete, keep, or a mapping with its action")
    action = value.get("action")
    at = where if shorthand else f"{where}.action"
    if action not in ACTIONS:
        raise _invalid(at, f"is {action!r}: give delete, keep or by_hand")
    if step == "app" and action == "delete":
        raise _invalid(at, "GitHub has no API to delete an App: make it by_hand, with who and link")
    if step == "repos" and action == "delete":
        raise _invalid(at, "give keep, by_hand, or a choice for each repo: factory and monorepo")
    allowed = {"action"}
    if action == "by_hand":
        allowed |= {"who", "link"}
    if step == "machine" and action == "delete":
        allowed.add("keep")
    _keys(value, where, sorted(allowed))
    if action == "by_hand":
        who, link = (_text(value, where, key) for key in ("who", "link"))
        return Entry("by_hand", who=who, link=link)
    return Entry(cast(Action, action), keep=_machine_keeps(value.get("keep", []), where))


def _repos(value: dict[Any, Any], spec: FactorySpec) -> Entry:
    where = "steps.repos"
    _keys(value, where, gh.ROLES, required=True)
    choices: dict[gh.Role, gh.RepoChoice] = {}
    for role in gh.ROLES:
        choice = value[role]
        if not isinstance(choice, str) or choice not in gh.REPO_CHOICES:
            raise _invalid(f"{where}.{role}", f"is {choice!r}: give keep, archive or delete")
        choices[role] = choice
    if choices["monorepo"] == "delete" and spec.repos.monorepo.mode == "adopt":
        raise _invalid(
            f"{where}.monorepo", "was adopted, so aif never deletes it: keep or archive it"
        )
    action: Action = "keep" if set(choices.values()) == {"keep"} else "delete"
    return Entry(action, repos=choices)


def _machine_keeps(value: Any, where: str) -> frozenset[str]:
    if not isinstance(value, list):
        raise _invalid(f"{where}.keep", f"is {value!r}: give a list")
    for item in value:
        if item not in MACHINE_KEEPS:
            raise _invalid(f"{where}.keep", f"{item!r} isn't one of {', '.join(MACHINE_KEEPS)}")
    return frozenset(value)


def _keys(
    data: dict[Any, Any], where: str, allowed: Sequence[str], *, required: bool = False
) -> None:
    prefix = f"{where}." if where else ""
    for key in data:
        if key not in allowed:
            raise _invalid(
                f"{prefix}{key}", f"is an unknown key: the keys here are {_and(list(allowed))}"
            )
    for key in allowed if required else ():
        if key not in data:
            raise _invalid(f"{prefix}{key}", "is missing")


def _text(value: dict[Any, Any], where: str, key: str) -> str:
    found = value.get(key)
    if not isinstance(found, str) or not found.strip():
        raise _invalid(f"{where}.{key}", "is missing: by_hand takes who does it, and the link")
    return found.strip()


def _invalid(where: str, message: str) -> AifError:
    return AifError(f"{PLAN}: {where}: {message}", FIX)


def default_plan(spec: FactorySpec, *, in_org: bool, identities: bool = False) -> str:
    """The plan `--list --write` writes. With `identities`, one that keeps the
    App, its installation, the principal and the files that let the factory
    host reconnect as itself, so `aif apply` brings the factory back."""
    name = spec.factory.name
    owner = spec.repos.factory.name.split("/", 1)[0]
    slug = spec.identity.github.app.lower()
    lines = [f"retire_version: {RETIRE_VERSION}", f"factory: {_scalar(name)}", "steps:"]

    def add(step: Step, value: str = "", nested: tuple[str, ...] = ()) -> None:
        about = ABOUT[step].format(name=name)
        comment = f"# {NUMBERS[step]}: {about}" if about else f"# {NUMBERS[step]}"
        head = f"  {step}: {value}" if value else f"  {step}:"
        lines.append(f"{head:<27} {comment}")
        lines.extend(f"    {line}" for line in nested)

    kept = "keep" if identities else "delete"
    add("installation", kept)
    add("principals", kept)
    add("omnigent", "delete")
    if identities:
        add("machine", nested=("action: delete", f"keep: [{', '.join(MACHINE_KEEPS)}]"))
    else:
        add("machine", "delete")
    add("github", "delete")
    add("repos", nested=("factory: keep", "monorepo: keep"))
    if identities:
        add("app", "keep")
    else:
        who = f"an owner of the {owner} organisation" if in_org else "you"
        link = fa.delete_link(owner, in_org, slug)
        add("app", nested=("action: by_hand", f"who: {who}", f"link: {link}"))
    return "\n".join(lines) + "\n"


def _scalar(name: str) -> str:
    plain = re.match(SLUG_PATTERN, name) and name not in ("true", "false", "null")
    return name if plain else json.dumps(name)


# the inventory


@dataclass(frozen=True)
class Row:
    kind: str
    name: str
    detail: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"kind": self.kind, "name": self.name, "detail": self.detail}


@dataclass(frozen=True)
class Work:
    """The factory's open work: its tracker's issues with a state label, the
    open PRs on its repos, and its sessions running a turn."""

    tracker: str
    prefix: str
    issues: list[Json]
    pulls: list[Json]
    sessions: list[Json]

    def rows(self) -> list[Row]:
        rows = []
        if self.issues:
            counts = {name: 0 for name in STATE_NAMES}
            for issue in self.issues:
                counts[issue["state"]] += 1
            states = [f"{n} {self.prefix}{name}" for name, n in counts.items() if n]
            rows.append(Row("issues", self.tracker, ", ".join(states)))
        by_repo: dict[str, list[str]] = {}
        for pull in self.pulls:
            by_repo.setdefault(pull["repo"], []).append(f"#{pull['number']}")
        rows += [Row("pulls", repo, ", ".join(numbers)) for repo, numbers in by_repo.items()]
        for session in self.sessions:
            title = session.get("title") or session["id"]
            rows.append(Row("session", str(title), f"{session['agent']}, {session['status']}"))
        return rows

    def summary(self) -> str:
        counted = [
            (len(self.issues), "issue"),
            (len(self.pulls), "PR"),
            (len(self.sessions), "running session"),
        ]
        parts = [_count(n, noun) for n, noun in counted if n]
        return f"open work: {_and(parts)}" if parts else "no open work"

    def as_dict(self) -> dict[str, Any]:
        return {
            "issues": self.issues,
            "pulls": self.pulls,
            "sessions": self.sessions,
            "later": LATER,
        }


@dataclass(frozen=True)
class Inventory:
    """What the factory has at each step, as the services and this machine
    show it; its open work; and the ids of what stays: its Omnigent host's,
    and its principal's."""

    factory: str
    steps: dict[Step, list[Row]]
    work: Work
    ids: dict[str, str | None]

    def summary(self) -> str:
        found = sum(1 for rows in self.steps.values() if rows)
        return (
            f"{self.factory}: something to remove in {found} of {len(STEPS)} steps; "
            f"{self.work.summary()}"
        )

    def lines(self, plan: RetirePlan | None = None) -> list[str]:
        """Each step and what it has, then the open work. With a plan, each
        step's entry too."""
        work = self.work.rows()
        rows = [row for found in self.steps.values() for row in found] + work
        kinds = max((len(row.kind) for row in rows), default=0)
        names = max((len(row.name) for row in rows), default=0)

        def shown(row: Row) -> str:
            return f"  {row.kind:<{kinds}}  {row.name:<{names}}  {row.detail}".rstrip()

        out = []
        if plan is not None:
            out.append(
                f"1. stop: pause the automations, then wait up to {_duration(DRAIN)} "
                "for the sessions"
            )
        for step in STEPS:
            found = self.steps[step]
            head = f"{NUMBERS[step]}. {step}"
            entry = plan.steps.get(step) if plan is not None else None
            if entry is not None and (found or entry.action == "by_hand"):
                head += f": {entry.text()}"
            elif not found:
                head += ": nothing to remove"
            out.append(head)
            out += [shown(row) for row in found]
        out.append("")
        if work:
            out.append("Open work:")
            out += [shown(row) for row in work]
        else:
            out.append("Open work: none")
        out.append(f"  {LATER}")
        return out

    def as_dict(self) -> dict[str, Any]:
        return {
            "inventory_version": INVENTORY_VERSION,
            "factory": self.factory,
            "ids": self.ids,
            "steps": [
                {"step": step, "number": NUMBERS[step], "rows": [r.as_dict() for r in rows]}
                for step, rows in self.steps.items()
            ],
            "open_work": self.work.as_dict(),
        }


def inventory(ctx: Context, repos: gh.Live) -> Inventory:
    """What the factory has, and its open work. The ids that are gone are the
    last inventory's, so a re-run still names what stays."""
    app = fa.AppLive(ctx)
    held = fo.held(ctx)
    host = ctx.state.get(fh.NAME, fh.HOST, ctx.spec.omnigent.host) or {}
    ids: dict[str, str | None] = {"host": host.get("id"), "principal": None}
    steps: dict[Step, list[Row]] = {
        "installation": _installation(ctx, app),
        "principals": _principals(ctx, ids),
        "omnigent": _omnigent(ctx, held),
        "machine": _machine(ctx),
        "github": _github(ctx, repos),
        "repos": _repos_found(ctx, repos),
        "app": _app(app),
    }
    for key, value in _last_ids(ctx).items():
        if ids.get(key) is None:
            ids[key] = value
    return Inventory(ctx.spec.factory.name, steps, _work(ctx, repos, held), ids)


def _installation(ctx: Context, live: fa.AppLive) -> list[Row]:
    found = live.find_installation()
    if found is not None:
        return [Row("installation", live.slug, f"on {live.owner}, id {found['id']}")]
    env_id, state_id = fa.recorded(live.env, ctx.state, live.name)
    if live.client is None and (env_id or state_id):
        detail = (
            f"on {live.owner}, id {env_id or state_id}, as this machine records it. The App's "
            "key isn't here, so deleting the App (step 10) uninstalls it"
        )
        return [Row("installation", live.slug, detail)]
    return []


def _principals(ctx: Context, ids: dict[str, str | None]) -> list[Row]:
    live = fd.PrincipalLive(ctx)
    rows = []
    found = live.principal
    if found is not None:
        scim_id = str(found["id"])
        ids["principal"] = scim_id
        try:
            secrets = _count(len(live.client.secrets(scim_id)), "OAuth secret")
        except HttpError as error:
            if error.status != 403:
                raise
            secrets = "its secrets show only to its manager"
        rows.append(Row("principal", live.name, f"id {scim_id}; {secrets}"))
    if live.profile is not None:
        rows.append(Row("profile", live.profile_name, _tilde(ctx, ctx.paths.databricks_file)))
    return rows


def _omnigent(ctx: Context, held: fo.Held) -> list[Row]:
    rows = []
    if held.automations:
        rows.append(Row("automations", _first(held.automations)))
    if held.agents:
        sessions = _count(held.sessions, "open session")
        archived = f"{sessions}, archived with their worktrees" if held.sessions else ""
        rows.append(Row("agents", _first(held.agents), archived))
    if held.projects:
        yours = f"{_and(held.yours)} of yours, unfiled first" if held.yours else ""
        rows.append(Row("projects", _first(held.projects), yours))
    if held.tokens:
        rows.append(Row("tokens", _and(held.tokens), f"in {_tilde(ctx, ctx.paths.env)}"))
    return rows


def _machine(ctx: Context) -> list[Row]:
    paths = ctx.paths
    live = fh.HostLive(ctx, shutil.which)
    worktrees = paths.worktrees(ctx.spec.workspace.clone)
    rows = []
    for label, unit in ((paths.brain_unit_name, paths.brain_unit), (paths.unit_name, paths.unit)):
        if unit.exists():
            rows.append(Row("unit", label, _tilde(ctx, unit)))
    for kind, path in (("config", paths.config), ("data", paths.share)):
        entries = _entries(path, {live.clone, worktrees})
        if entries is not None:
            rows.append(Row(kind, _tilde(ctx, path), entries))
    try:
        cloned = live.cloned
    except AifError:
        cloned = False
    if cloned:
        detail = f"and its worktrees, {_tilde(ctx, worktrees)}" if worktrees.exists() else ""
        rows.append(Row("clone", _tilde(ctx, live.clone), detail))
    for kind, path in (("log", paths.state), ("cache", paths.cache)):
        entries = _entries(path, set())
        if entries is not None:
            rows.append(Row(kind, _tilde(ctx, path), entries))
    return rows


def _github(ctx: Context, live: gh.Live) -> list[Row]:
    added = gh.added(ctx, live)
    tracker = ctx.spec.tracker.repo
    rows = []
    if added.issue is not None:
        is_open = added.issue.get("state") == "open"
        how = [w for w, on in (("pinned", added.pinned), ("open", is_open)) if on]
        number = added.issue["number"]
        rows.append(Row("issue", tracker, f"#{number}, the control issue, {_and(how)}"))
    if added.labels:
        rows.append(Row("labels", tracker, _count(len(added.labels), "label")))
    for role, found in added.rulesets.items():
        rows.append(Row("rulesets", live.name(role), _and([str(r["name"]) for r in found])))
    return rows


def _repos_found(ctx: Context, live: gh.Live) -> list[Row]:
    rows = []
    for role in gh.ROLES:
        found = live.repo(role)
        if found is None:
            continue
        what = ROLE_NAMES[role]
        if role == "monorepo" and ctx.spec.repos.monorepo.mode == "adopt":
            what += ", adopted"
        if found.get("archived"):
            what += ", archived"
        if gh.unrecorded(ctx, live, {role: "delete"}):
            what += "; not recorded: run aif plan"
        rows.append(Row("repo", live.name(role), what))
    return rows


def _app(live: fa.AppLive) -> list[Row]:
    """The App, if it is the factory's: it sees itself with the key here, or
    it has the id this machine records."""
    if live.app is not None:
        app_id = live.app.get("id")
    elif (
        live.by_slug is not None
        and live.app_id is not None
        and live.by_slug.get("id") == live.app_id
    ):
        app_id = live.app_id
    else:
        return []
    return [Row("github app", live.slug, f"id {app_id}, on {live.owner}")]


def _work(ctx: Context, live: gh.Live, held: fo.Held) -> Work:
    spec = ctx.spec
    prefix = spec.tracker.label_prefix
    states = {(prefix + name).casefold(): name for name in STATE_NAMES}
    issues = []
    if live.repo(live.tracker_role) is not None:
        for issue in live.github.issues(spec.tracker.repo):
            labels = [str(label.get("name", "")) for label in issue.get("labels") or []]
            state = next((states[n.casefold()] for n in labels if n.casefold() in states), None)
            if state is not None:
                issues.append(
                    {"number": issue["number"], "title": issue.get("title"), "state": state}
                )
    pulls = []
    for role in gh.ROLES:
        if live.repo(role) is not None:
            name = live.name(role)
            for pull in live.github.pulls(name):
                pulls.append({"repo": name, "number": pull["number"], "title": pull.get("title")})
    agents = fo.agent_names(ctx)
    sessions = [
        {
            "id": session["id"],
            "agent": agents.get(session.get("agent_id", "")),
            "title": session.get("title"),
            "status": session.get("status"),
        }
        for session in held.running
    ]
    return Work(spec.tracker.repo, prefix, issues, pulls, sessions)


def _last_ids(ctx: Context) -> dict[str, str]:
    """The ids the last inventory of this factory holds."""
    try:
        data = json.loads((ctx.root / INVENTORY).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict) or data.get("factory") != ctx.spec.factory.name:
        return {}
    ids = data.get("ids")
    if not isinstance(ids, dict):
        return {}
    return {key: ids[key] for key in IDS if isinstance(ids.get(key), str)}


def _save(ctx: Context, found: Inventory) -> None:
    path = ctx.root / INVENTORY
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write(path, json.dumps(found.as_dict(), indent=2, ensure_ascii=False) + "\n")


# the commands


def list_(ctx: Context, *, write: bool = False, identities: bool = False) -> None:
    """`--list`: what the factory has and its open work, into the inventory.
    With `write`, the default plan too. Writes nothing else."""
    _check_name(ctx)
    repos = gh.Live.of(ctx)
    found = inventory(ctx, repos)
    for line in (found.summary(), "", *found.lines(), ""):
        ctx.echo(line)
    _save(ctx, found)
    if not write:
        ctx.echo(f"Wrote {INVENTORY}.")
        return
    text = default_plan(ctx.spec, in_org=repos.in_org, identities=identities)
    atomic_write(ctx.root / PLAN, text)
    which = "keeps the identities" if identities else "is the default"
    ctx.echo(f"Wrote {INVENTORY}, and {PLAN}, whose plan {which}.")
    ctx.echo(f"Edit {PLAN} if need be, then run aif retire --apply.")


def apply(ctx: Context, *, ask: Callable[[str], str]) -> int:
    """`--apply`: show the plan, ask for the factory's name, stop the
    factory, then carry out the plan. Returns the exit code."""
    _check_name(ctx)
    name = ctx.spec.factory.name
    plan = read_plan(ctx)
    repos = gh.Live.of(ctx)
    found = inventory(ctx, repos)
    _save(ctx, found)
    _check(ctx, plan, found, repos)
    for line in (f"Retiring {name}, as {PLAN} says:", "", *found.lines(plan), ""):
        ctx.echo(line)
    answer = ask(f"Type {name} to retire it").strip()
    if answer != name:
        wrong = f" {answer} isn't {name}, so" if answer else ""
        ctx.echo(f"Cancelled:{wrong} nothing changed.")
        return FAILED
    try:
        ctx.echo("1. stop")
        drain(ctx)
        for step in STEPS:
            head = f"{NUMBERS[step]}. {step}"
            entry = plan.steps.get(step)
            if entry is None:
                ctx.echo(f"{head}: nothing to remove")
                continue
            if entry.action != "delete":
                ctx.echo(f"{head}: {'kept' if entry.action == 'keep' else 'by hand (below)'}")
                continue
            ctx.echo(head)
            try:
                done = _carry_out(ctx, step, entry)
            except Waiting as waiting:
                _stopped(ctx, step, waiting)
                return WAITING
            finally:
                ctx.state.save()
            home = f"{ctx.paths.home}/"
            for line in done or ["nothing to remove"]:
                ctx.echo(f"  {line.replace(home, '~/')}")
    finally:
        ctx.state.save()
    _by_hand(ctx, plan)
    ctx.echo("")
    ctx.echo("What stays:")
    for line in _stays(ctx, plan, found):
        ctx.echo(f"  - {line}")
    return DONE


def _check(ctx: Context, plan: RetirePlan, found: Inventory, repos: gh.Live) -> None:
    """What `--apply` refuses before it asks: a missing entry for a step
    with something to remove, and a repo to remove that the state doesn't
    record."""
    for step in STEPS:
        if step not in plan.steps and found.steps[step]:
            raise AifError(
                f"{PLAN}: steps.{step} is missing, and step {NUMBERS[step]} has something "
                "to remove",
                "add it: delete, keep, or by_hand with who and link",
            )
    entry = plan.steps.get("repos")
    if entry is not None and entry.repos:
        gh.check_recorded(ctx, repos, entry.repos)


def _carry_out(ctx: Context, step: Step, entry: Entry) -> list[str]:
    match step:
        case "installation":
            return _uninstall(ctx)
        case "principals":
            return fd.retire(ctx)
        case "omnigent":
            return fo.retire(ctx)
        case "machine":
            return remove_machine(ctx, entry.keep)
        case "github":
            return gh.retire(ctx)
        case "repos":
            return gh.retire_repos(ctx, entry.repos)
        case "app":
            raise AssertionError("the plan can't delete the App")


def _uninstall(ctx: Context) -> list[str]:
    live = fa.AppLive(ctx)
    if live.client is None and any(fa.recorded(live.env, ctx.state, live.name)):
        ctx.warn(
            f"{live.slug}'s private key isn't on this machine, so aif can't uninstall it; "
            "deleting the App, at step 10, uninstalls it"
        )
    return fa.retire(ctx)


def drain(ctx: Context, timeout: float = DRAIN, poll: float = DRAIN_POLL) -> None:
    """Stop the factory (retiring, step 1): pause its automations, then wait
    for its sessions to finish their turns, and interrupt those still
    running when the wait runs out."""
    paused = fo.pause(ctx)
    if paused:
        ctx.echo(f"  {_count(len(paused), 'automation')}, paused")
    found = fo.running(ctx)
    if not found:
        ctx.echo("  nothing running")
        return
    agents = fo.agent_names(ctx)
    waiting = f"waiting up to {_duration(timeout)} for {_count(len(found), 'session')}"
    ctx.echo(f"  {waiting} to finish {'its turn' if len(found) == 1 else 'their turns'}:")
    for session in found:
        ctx.echo(f"    {agents.get(session.get('agent_id', ''))}: {session.get('title') or ''}")
    tries = max(1, math.ceil(timeout / poll)) if poll > 0 else 1
    for _ in range(tries):
        ctx.clients.sleep(poll)
        found = fo.running(ctx)
        if not found:
            ctx.echo("  all finished")
            return
    stopped = fo.interrupt(ctx, found)
    if stopped:
        ctx.echo(f"  {_count(stopped, 'session')} still running, interrupted")


def remove_machine(ctx: Context, keep: frozenset[str] = frozenset()) -> list[str]:
    """Step 7: the Brain, its unit and the applied spec; the factory host and
    its files, with the Brain's store and log; then the rest of the
    factory's files on this machine, but for what `keep` names of
    MACHINE_KEEPS. Returns what it removed."""
    paths = ctx.paths
    done = fb.retire(ctx)
    done += fh.retire(ctx, keep & HOST_KEEPS)
    if "app_key" in keep:
        have = envfile.read(paths.env)
        if envfile.update(paths.env, {key: None for key in have if key not in APP_LINES}):
            done.append(f"{paths.env}, but for the App's lines")
    else:
        for path in (paths.env, paths.app_key):
            if fh.remove_path(path):
                done.append(str(path))
    profile = ctx.spec.identity.databricks.profile
    if "databricks_file" in keep:
        pass
    elif "owner_login" in keep:
        if fd.remove_profile(paths.databricks_file, profile):
            done.append(f"the profile {profile} in {paths.databricks_file}")
    elif fh.remove_path(paths.databricks_file):
        done.append(str(paths.databricks_file))
    if "databricks_file" not in keep and fh.remove_path(paths.databricks_backup):
        done.append(str(paths.databricks_backup))
    for path in (paths.registration, paths.cache):
        if fh.remove_path(path):
            done.append(str(path))
    for path in (paths.factory_home, paths.shim.parent, paths.share, paths.config):
        with suppress(OSError):
            path.rmdir()
    return done


def _stopped(ctx: Context, step: Step, waiting: Waiting) -> None:
    ctx.echo("")
    ctx.echo(f"Stopped at step {NUMBERS[step]}, {step}: {waiting.request}")
    if waiting.link:
        ctx.echo(f"  {waiting.link}")
    ctx.echo("Run aif retire --apply again once that is done.")


def _by_hand(ctx: Context, plan: RetirePlan) -> None:
    steps = [s for s in STEPS if (e := plan.steps.get(s)) is not None and e.action == "by_hand"]
    if not steps:
        return
    spec = ctx.spec
    names = {
        "app": spec.identity.github.app.lower(),
        "owner": spec.repos.factory.name.split("/", 1)[0],
        "principal": spec.identity.databricks.service_principal,
    }
    ctx.echo("")
    ctx.echo("By hand:")
    for step in steps:
        entry = plan.steps[step]
        ctx.echo(f"  {NUMBERS[step]}. {step}: {BY_HAND[step].format(**names)} ({entry.who})")
        ctx.echo(f"     {entry.link}")


def _stays(ctx: Context, plan: RetirePlan, found: Inventory) -> list[str]:
    """What stays once the plan is carried out (operations.md, What stays)."""
    spec = ctx.spec
    out = []
    machine = plan.steps.get("machine")
    host_id = found.ids.get("host")
    if host_id and (machine is None or machine.action == "delete"):
        after = (
            "it reconnects as itself when aif apply makes it again"
            if machine is not None and "host_config" in machine.keep
            else "Omnigent 0.24 can't delete one"
        )
        out.append(
            f"the host {spec.omnigent.host} on the Omnigent server, offline, id {host_id}: {after}"
        )
    app = plan.steps.get("app")
    if app is not None and app.action == "by_hand":
        out.append(f"the App {spec.identity.github.app.lower()}, until step 10 is done by hand")
    principals = plan.steps.get("principals")
    principal = found.ids.get("principal")
    if principal and principals is not None and principals.action == "delete":
        out.append(
            f"the principal {spec.identity.databricks.service_principal} in the account, where "
            "the workspace shares its identities with it: an account admin deletes it with "
            f"databricks account service-principals delete {principal}"
        )
    repos = plan.steps.get("repos")
    choices = repos.repos if repos is not None else {}
    there = {row.name for row in found.steps["repos"]}
    left = [
        name
        for role, name in zip(gh.ROLES, fa.repo_names(spec), strict=True)
        if name in there and choices.get(role, "keep") != "delete"
    ]
    if left:
        out.append(f"the issues, PRs, comments and commits the App's bot made, in {_and(left)}")
    out.append("the factory's spend record, in system.ai_gateway.usage")
    kept = [s for s in STEPS if (e := plan.steps.get(s)) is not None and e.action == "keep"]
    kept = [s for s in kept if found.steps[s]]
    if kept:
        out.append("what the plan keeps: " + _and([f"{s} (step {NUMBERS[s]})" for s in kept]))
    if machine is not None and machine.keep:
        out.append(f"on this machine, what the plan keeps: {_and(sorted(machine.keep))}")
    return out


# helpers


def _check_name(ctx: Context) -> None:
    registration.check(ctx.paths, Registration.of(ctx.spec, ctx.root))


def _entries(path: Path, skip: set[Path]) -> str | None:
    """A directory's entries, directories with a `/`; None if it isn't there."""
    try:
        found = sorted(path.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return None
    names = [p.name + ("/" if p.is_dir() else "") for p in found if p not in skip]
    return ", ".join(names)


def _tilde(ctx: Context, path: Path) -> str:
    home = f"{ctx.paths.home}/"
    text = str(path)
    return "~/" + text[len(home) :] if text.startswith(home) else text


def _first(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{names[0]} and {len(names) - 1} more"


def _duration(seconds: float) -> str:
    if seconds >= 60 and seconds % 60 == 0:
        return _count(int(seconds // 60), "minute")
    return f"{seconds:g} seconds"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _and(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]
