"""`aif doctor`'s checks, and its output.

The setup checks run before `aif apply`: the Omnigent server, your logins,
the names the factory will use, its GitHub repos, org-managed harness config,
the models, the tools and the machine. Each provider task adds the checks of what it
creates (docs/design/m1-plan.md, `aif doctor`), which run once `apply` has
made it: the App's, the principal's, and the factory host's, its sandbox's and
its unit's.

Each check gives findings: a pass, a warning or a failure, with a fix for
what isn't a pass; or a skip, when what it needs failed first. A check that
raises an AifError or a failed call fails with it.
"""

import dataclasses
import difflib
import json
import os
import re
import shlex
import shutil
import tomllib
from collections.abc import Callable, Generator, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from ai_factory.catalog.load import FACTORY_TOOLS, PROJECT_NAMES
from ai_factory.clients.brain import Brain as BrainClient
from ai_factory.clients.command import MISSING, TIMED_OUT
from ai_factory.clients.databricks import CONSUME, workspace_host
from ai_factory.clients.http import SECRETS, HttpError
from ai_factory.clients.omnigent import bundle_archive
from ai_factory.clients.tokens import FLAKY, REFUSED
from ai_factory.doctor import managed
from ai_factory.doctor.system import System
from ai_factory.errors import AifError
from ai_factory.identity import credential, shim
from ai_factory.provision import app as gh_app
from ai_factory.provision import databricks as dbx
from ai_factory.provision import envfile, registration
from ai_factory.provision import github as gh
from ai_factory.provision import host as fh
from ai_factory.provision.context import Clients
from ai_factory.provision.git import Git
from ai_factory.provision.paths import Paths
from ai_factory.provision.registration import Registration
from ai_factory.provision.state import State
from ai_factory.render.bundle import MCP_TOKEN_ENV, doctor_bundle
from ai_factory.render.context import agent_name, project_name, roles
from ai_factory.render.files import Tree
from ai_factory.spec.issues import format_loc
from ai_factory.spec.load import SpecReadError, load
from ai_factory.spec.model import (
    DOCTOR_ROLE,
    SLUG_PATTERN,
    FactorySpec,
    Harness,
    duration,
    is_alias,
)
from ai_factory.spec.resolve import automations, model_refs, resolve_model

Status = Literal["pass", "warn", "fail", "skip"]


@dataclass(frozen=True)
class Finding:
    status: Status
    message: str
    fix: str | None = None
    check: str = ""
    """The check's key, which `run` sets."""

    def as_dict(self) -> dict[str, str | None]:
        return {
            "check": self.check,
            "result": self.status,
            "message": self.message,
            "fix": self.fix,
        }


def passed(message: str) -> Finding:
    return Finding("pass", message)


def warned(message: str, fix: str | None = None) -> Finding:
    return Finding("warn", message, fix)


def failed(message: str, fix: str | None = None) -> Finding:
    return Finding("fail", message, fix)


def skipped(message: str) -> Finding:
    return Finding("skip", message)


@dataclass(frozen=True)
class Other:
    """Another factory registered on this machine, under this Unix user."""

    name: str
    spec: FactorySpec | None
    problem: str | None = None
    """Why its spec can't be read."""
    registration: Registration | None = None


@dataclass
class Doctor:
    """What the checks read, and what the first checks found."""

    spec: FactorySpec
    root: Path
    """The factory repo."""
    tree: Tree
    state: State
    paths: Paths
    clients: Clients
    system: System
    omnigent_read: bool = False
    """Whether the Omnigent check read the server, with login off."""
    databricks_read: bool = False
    """Whether your Databricks login worked."""
    github_read: bool = False
    """Whether your `gh` login worked."""
    host_id: str | None = None
    """The factory host's id, once the host check has found it connected."""
    host_env: dict[str, str] | None = None
    """`host.env`'s settings, once the host check has read them."""

    @cached_property
    def harnesses(self) -> list[Harness]:
        """The harnesses the enabled roles run on."""
        return sorted({r.harness for r in roles(self.spec).values() if r.enabled})

    @cached_property
    def others(self) -> list[Other]:
        """The other factories registered on this machine, by name."""
        try:
            entries = sorted(self.paths.config.parent.iterdir())
        except OSError:
            return []
        found = []
        for entry in entries:
            name = entry.name
            if name == self.spec.factory.name or not re.match(SLUG_PATTERN, name):
                continue
            paths = Paths(name, self.paths.home, self.paths.platform)
            try:
                mine = registration.read(paths)
            except AifError as error:
                found.append(Other(name, None, error.message))
                continue
            if mine is None:
                continue
            path = mine.repo / registration.SPEC
            try:
                loaded = load(path)
            except SpecReadError as error:
                found.append(Other(name, None, f"{path}: {error.message}", mine))
                continue
            if loaded.spec is None:
                found.append(Other(name, None, f"{path} isn't a valid spec", mine))
                continue
            if loaded.spec.factory.name != name:
                renamed = loaded.spec.factory.name
                found.append(Other(name, None, f"{path} now names the factory {renamed}", mine))
                continue
            found.append(Other(name, loaded.spec, registration=mine))
        return found


# Omnigent

MIN_OMNIGENT = (0, 24)
OMNIGENT_FLOOR = ".".join(map(str, MIN_OMNIGENT))
FEATURES = (
    "automations_enabled",
    "inbox_items_available",
    "session_orchestration",
    "archive_worktree_cleanup",
)
"""What aif needs in /v1/info, at its top level or under `features`."""


def omnigent(d: Doctor) -> Iterator[Finding]:
    server = d.spec.omnigent.server
    try:
        info = d.clients.omnigent.info()
    except HttpError as error:
        yield failed(
            f"can't read the Omnigent server at {server}: {_said(error)}",
            "start the server, or set omnigent.server to its URL",
        )
        return
    except ValueError:
        yield failed(
            f"{server} answered /v1/info with something other than Omnigent's info",
            "set omnigent.server to the Omnigent server's URL",
        )
        return
    version = str(info.get("server_version") or "")
    parsed = _version(version)
    good = True
    if parsed is None or parsed[:2] < MIN_OMNIGENT:
        good = False
        which = f"is {version}" if version else "doesn't say its version"
        yield failed(
            f"the Omnigent server at {server} {which}; aif needs {OMNIGENT_FLOOR} or newer",
            f"upgrade the server to Omnigent {OMNIGENT_FLOOR} or newer",
        )
    features = info.get("features")
    features = features if isinstance(features, dict) else {}
    missing = [k for k in FEATURES if info.get(k, features.get(k)) is not True]
    if missing:
        good = False
        yield failed(
            f"the Omnigent server at {server} lacks {_and(missing)} in /v1/info",
            f"run Omnigent {OMNIGENT_FLOOR} or newer, with those features on",
        )
    if info.get("accounts_enabled") is True:
        yield failed(
            f"the Omnigent server at {server} has login on (accounts_enabled); "
            "M1 supports login off only",
            "use an Omnigent server with login off",
        )
        return
    d.omnigent_read = True
    if good:
        yield passed(f"Omnigent {version} at {server}, with login off and the features aif needs")


# your logins

GITHUB_SCOPES: dict[str, tuple[str, ...]] = {
    "repo": ("repo",),
    "read:org": ("read:org", "write:org", "admin:org"),
    "workflow": ("workflow",),
}
"""The scopes `aif apply` needs of your gh login, each with those that include
it: to create the repos and their rulesets, to read your organisations, and
to push the workflow files."""


def logins(d: Doctor) -> Iterator[Finding]:
    yield _github(d)
    yield _databricks(d)


def _github(d: Doctor) -> Finding:
    github = d.clients.github
    try:
        login = str(github.user().get("login"))
        scopes = github.scopes()
    except AifError as error:
        return failed(f"GitHub: {error.message}", error.fix)
    except HttpError as error:
        if error.status == 401:
            return failed("GitHub: GitHub refused your gh login's token", "run gh auth login")
        raise
    d.github_read = True
    if scopes is None:
        return warned(
            f"GitHub: logged in to gh as {login}, with a token whose scopes GitHub doesn't list",
            "check that it can create repos, read your organisations and push workflow files",
        )
    lacking = [s for s, covered in GITHUB_SCOPES.items() if not set(covered) & set(scopes)]
    if lacking:
        return failed(
            f"GitHub: your gh login, {login}, lacks the {_and(lacking)} "
            f"{_plural(len(lacking), 'scope')} that aif apply needs",
            f"run gh auth refresh --scopes {','.join(lacking)}",
        )
    return passed(f"GitHub: logged in to gh as {login}, with the scopes aif apply needs")


def _databricks(d: Doctor) -> Finding:
    workspace = workspace_host(d.spec.identity.databricks.workspace)
    try:
        profile = d.clients.profile
        me = d.clients.databricks.me()
    except AifError as error:
        return failed(f"Databricks: {error.message}", error.fix)
    except HttpError as error:
        if error.status is None:
            return failed(
                f"Databricks: can't reach {workspace}: {error.detail}",
                "check identity.databricks.workspace, and your network",
            )
        if error.status in (401, 403):
            name = d.clients.profile.name
            return failed(
                f"Databricks: {workspace} refused the token of your profile {name}",
                f"run databricks auth login --profile {name}",
            )
        raise
    d.databricks_read = True
    who = me.get("userName") or me.get("displayName") or "you"
    return passed(f"Databricks: {who} at {workspace}, through the profile {profile.name}")


# names

STATE: dict[str, tuple[str, str]] = {
    "agent": ("omnigent", "agent"),
    "automation": ("omnigent", "automation"),
    "project": ("omnigent", "project"),
    "host": ("host", "host"),
}
"""Where `.aif/state.json` records, by name, the id of what `apply` made: the
Omnigent and host providers' records. A resource with a factory's name is its
own only when the state records that id."""
FIRST_BRAIN_PORT = 6790


def names(d: Doctor) -> Iterator[Finding]:
    """Another factory, or anything of yours, using this factory's names. On
    the Brain's port, only this factory's own Brain may listen."""
    spec = d.spec
    local = list(_registered(d))
    host, port = _listen(spec)
    ours = False
    if d.system.listening(host, port):
        ours = _our_brain(d)
        if not ours:
            local.append(
                failed(
                    f"something already listens on {spec.brain.listen}, the Brain's address",
                    f"set brain.listen to a free port, such as {_free_listen(d)}",
                )
            )
    if not local:
        listener = "only its own Brain listens" if ours else "nothing listens"
        local.append(
            passed(
                f"no other factory on this machine uses {spec.factory.name}'s project prefix, "
                f"host or port, and {listener} on port {port}"
            )
        )
    yield from local
    if not d.omnigent_read:
        yield skipped("the names on the Omnigent server: not checked, since it can't be read")
        return
    on_server = list(_on_server(d))
    yield from on_server or [
        passed(
            f"nothing on the Omnigent server but {spec.factory.name}'s own uses its agent, "
            "automation, project or host names"
        )
    ]


def _registered(d: Doctor) -> Iterator[Finding]:
    spec = d.spec
    try:
        registration.check(d.paths, Registration.of(spec, d.root))
    except AifError as error:
        yield failed(error.message, error.fix)
    server = _server(spec.omnigent.server)
    for other in d.others:
        if other.spec is None:
            gone = Paths(other.name, d.paths.home, d.paths.platform).registration
            yield warned(
                f"can't compare names with {other.name}, registered on this machine: "
                f"{other.problem}",
                f"fix its spec; if that factory is gone, delete {gone}",
            )
            if other.registration is not None and (
                _url_port(other.registration.brain) == spec.brain.port
            ):
                yield failed(
                    f"{other.name}'s Brain uses port {spec.brain.port} too",
                    f"set brain.listen to another port, such as {_free_listen(d)}",
                )
            continue
        theirs = other.spec
        shared = _server(theirs.omnigent.server) == server
        if shared and theirs.omnigent.project_prefix == spec.omnigent.project_prefix:
            yield failed(
                f"{other.name}, on the same Omnigent server, uses the project prefix "
                f"{spec.omnigent.project_prefix!r} too",
                "set omnigent.project_prefix to another name",
            )
        if shared and theirs.omnigent.host == spec.omnigent.host:
            yield failed(
                f"{other.name}, on the same Omnigent server, uses the host name "
                f"{spec.omnigent.host} too",
                "set omnigent.host to another name",
            )
        registered = other.registration is not None and (
            _url_port(other.registration.brain) == spec.brain.port
        )
        if theirs.brain.port == spec.brain.port or registered:
            yield failed(
                f"{other.name}'s Brain uses port {spec.brain.port} too",
                f"set brain.listen to another port, such as {_free_listen(d)}",
            )


def _our_brain(d: Doctor) -> bool:
    """Whether what listens on the Brain's port is this factory's Brain."""
    client = d.clients.brain(f"http://{d.spec.brain.listen}")
    try:
        _, body = client.health()
    except (HttpError, ValueError):
        return False
    finally:
        client.close()
    return body.get("factory") == d.spec.factory.name


def _url_port(url: str) -> int | None:
    try:
        return urlparse(url).port
    except ValueError:
        return None


def _on_server(d: Doctor) -> Iterator[Finding]:
    spec = d.spec
    factory = spec.factory.name
    omnigent = d.clients.omnigent
    agents = {bundle.name for bundle in d.tree.bundles}
    taken = _taken(d, "agent", [a for a in omnigent.agents() if a.get("name") in agents])
    if taken:
        yield failed(
            f"the Omnigent server already has {_count(len(taken), 'agent')} named "
            f"{_and(taken)}, not made by {factory}'s apply, which would replace them",
            "set factory.name to another name",
        )
    tasks = [t for t in omnigent.scheduled_tasks() if str(t.get("name")).startswith(f"{factory}:")]
    taken = _taken(d, "automation", tasks)
    if taken:
        yield failed(
            f"the Omnigent server already has {_count(len(taken), 'automation')} named "
            f"{_and(taken)}, not made by {factory}'s apply",
            "set factory.name to another name",
        )
    projects = {project_name(spec, p) for p in PROJECT_NAMES}
    taken = _taken(d, "project", [p for p in omnigent.projects() if p.get("name") in projects])
    if taken:
        yield failed(
            f"the Omnigent server already has {_count(len(taken), 'project')} named "
            f"{_and([repr(t) for t in taken])}, not made by {factory}'s apply",
            "set omnigent.project_prefix to another name",
        )
    host = spec.omnigent.host
    hosts = [
        h
        for h in omnigent.hosts()
        if h.get("name") == host and not _ours(d, "host", host, h.get("host_id"))
    ]
    if any(h.get("status") == "online" for h in hosts):
        yield failed(
            f"a host named {host} that isn't {factory}'s own is connected to the Omnigent server",
            "set omnigent.host to another name",
        )
    elif hosts:
        yield warned(
            f"the Omnigent server lists an offline host named {host} that isn't {factory}'s "
            "own. A retired factory's host stays listed, so this may be harmless",
            "unless that host is gone for good, set omnigent.host to another name",
        )


def _taken(d: Doctor, kind: str, found: list[dict[str, Any]]) -> list[str]:
    return sorted(
        {str(r["name"]) for r in found if not _ours(d, kind, str(r["name"]), r.get("id"))}
    )


def _ours(d: Doctor, kind: str, name: str, found_id: Any) -> bool:
    provider, state_kind = STATE[kind]
    record = d.state.get(provider, state_kind, name)
    return record is not None and found_id is not None and record.get("id") == found_id


def _listen(spec: FactorySpec) -> tuple[str, int]:
    host = spec.brain.listen.rsplit(":", 1)[0]
    return ("127.0.0.1" if host == "0.0.0.0" else host), spec.brain.port


def _free_listen(d: Doctor) -> str:
    """The Brain's address on the first port from 6790 that no factory here
    uses and nothing listens on."""
    host, _ = _listen(d.spec)
    used = {d.spec.brain.port, *(o.spec.brain.port for o in d.others if o.spec)}
    port = FIRST_BRAIN_PORT
    while port in used or d.system.listening(host, port):
        port += 1
    return f"{d.spec.brain.listen.rsplit(':', 1)[0]}:{port}"


def _server(url: str) -> str:
    return url.rstrip("/").lower()


# GitHub


def github(d: Doctor) -> Iterator[Finding]:
    """Whether `apply` can make the factory's repos where the spec names them:
    you can create them, no repo of someone else's has their names, and a
    monorepo to adopt has its base branch. Warns about what `apply` goes on
    without: rulesets on GitHub Free, and what needs an admin of a repo."""
    if not d.github_read:
        yield skipped("the factory's repos: not checked, since your gh login failed")
        return
    live = gh.Live(d.spec, d.clients.github)
    origin = Git(d.root, d.clients.run).origin()
    problems = gh.problems(live, d.state, origin)
    for problem in problems:
        yield failed(problem.message, problem.fix)
    if problems:
        return
    warnings = gh.warnings(live)
    for warning in warnings:
        yield warned(warning.message, warning.fix)
    if not warnings:
        repos = [f"{live.name(role)} {gh.status(live, d.state, role)}" for role in gh.ROLES]
        yield passed(f"the factory's repos: {'; '.join(repos)}")


def github_app(d: Doctor) -> Iterator[Finding]:
    """Whether the App mints a token for the two repos by name, and is
    installed on them only. It acts with the App's own key, not your login,
    and checks nothing until `apply` has recorded the App on this machine."""
    env = envfile.read(d.paths.env)
    raw = env.get(credential.APP_ID)
    if not raw:
        return
    name = d.spec.identity.github.app
    slug = name.lower()
    repos = gh_app.repo_names(d.spec)
    both = _and(list(repos))
    owner = repos[0].split("/", 1)[0]
    if not raw.isdigit():
        yield failed(
            f"{d.paths.env} has an App id that isn't a number",
            f"delete {credential.APP_ID} from it, and run aif apply",
        )
        return
    path = Path(env.get(credential.APP_KEY) or d.paths.app_key)
    key = gh_app.read_key(path)
    if key is None:
        yield failed(
            f"{slug}'s private key isn't on this machine, at {path}",
            f"generate a private key in {slug}'s settings on GitHub, and save it as {path}",
        )
        return
    client = d.clients.app(int(raw), key)
    found = gh_app.read_app(client)
    if found is None or str(found.get("slug", "")).lower() != slug:
        what = (
            f"GitHub refused {slug}'s private key at {path}, or the App is gone"
            if found is None
            else f"this machine's App is {found.get('slug')}, not {slug}"
        )
        yield failed(what, "run aif plan, which says what to do")
        return
    recorded = gh_app.recorded(env, d.state, name)
    installation = gh_app.find_installation(client, owner, recorded)
    if installation is None:
        yield failed(f"{slug} isn't installed on {owner}", "run aif apply")
        return
    problem = gh_app.installation_problem(client, d.clients, installation, repos)
    if problem is not None:
        yield failed(problem.message, problem.fix())
        return
    installation_id = int(installation["id"])
    lines = (env.get(credential.INSTALLATION_ID), env.get(credential.REPOS))
    if lines != (str(installation_id), ",".join(repos)):
        yield failed(
            f"this machine doesn't record {slug}'s installation on {both}", "run aif apply"
        )
        return
    names = [repo.rsplit("/", 1)[-1] for repo in repos]
    try:
        client.create_installation_token(installation_id, names)
    except HttpError as error:
        yield failed(
            f"{slug} can't mint a token for {both}: {_said(error)}",
            "run aif plan, which says what to do",
        )
        return
    yield passed(f"{slug} is installed on {both} only, and mints their tokens")


# the principal


def principal(d: Doctor) -> Iterator[Finding]:
    """Whether the principal's profile mints a token, the token is the
    principal's, and the principal has `workspace-consume`; and how long its
    secret has left. It signs in with the profile, and checks nothing until
    `apply` has written it."""
    identity = d.spec.identity.databricks
    path = d.paths.databricks_file
    profile = dbx.read_profile(path, identity.profile)
    if profile is None:
        return
    name = identity.service_principal
    workspace = workspace_host(identity.workspace)
    where = f"the profile {profile.name} in {path}"
    renew = "run aif apply, which makes a new secret"
    problem = profile.problem(workspace)
    if problem is not None:
        yield failed(f"{where} {problem}", renew)
        return
    client_id = profile.client_id or ""
    try:
        token = d.clients.m2m(client_id, profile.client_secret or "", retry_on=FLAKY)
    except HttpError as error:
        if error.status not in REFUSED:
            raise
        yield failed(f"{workspace} refuses the secret in {where}", renew)
        return
    try:
        me = d.clients.as_principal(token.value).me()
    except HttpError as error:
        if error.status not in (401, 403):
            raise
        yield failed(
            f"{workspace} refuses the tokens of {where}: {_said(error)}",
            f"run aif apply, which adds {CONSUME} or says whom to ask",
        )
        return
    if not dbx.is_principal(me, client_id, name):
        yield failed(f"{where} is another principal's, not {name}'s", renew)
        return
    scim_id = str(me.get("id", ""))
    if d.databricks_read:
        found = d.clients.databricks.service_principal(scim_id)
        if found is not None and CONSUME not in dbx.entitlements(found):
            yield failed(
                f"the service principal {name} lacks {CONSUME}",
                "run aif apply, which adds it or says whom to ask",
            )
            return
    else:
        yield skipped(f"{name}'s {CONSUME}: not checked, since your Databricks login failed")
    signs = f"{name} signs in through the profile {profile.name}"
    if d.databricks_read:
        signs += f", with {CONSUME}"
    expires = _secret_expiry(d, name, scim_id)
    if expires is None:
        yield passed(signs)
        return
    date = expires.date().isoformat()
    if expires - datetime.now(UTC) <= duration(d.spec.identity.warn_before):
        yield warned(
            f"{name}'s secret, in {where}, expires on {date}",
            f"remove the profile {profile.name} from {path}, then run aif apply for a new secret",
        )
        return
    yield passed(f"{signs}; its secret expires on {date}")


def _secret_expiry(d: Doctor, name: str, scim_id: str) -> datetime | None:
    """When the profile's secret expires: as the state records it, or else
    the principal's only active secret, listed with your login."""
    record = d.state.get(dbx.NAME, dbx.SECRET, name)
    if record is not None and record.get("principal") == scim_id:
        return dbx.expiry(record)
    if not d.databricks_read:
        return None
    try:
        listed = d.clients.databricks.secrets(scim_id)
    except HttpError as error:
        if error.status == 403:
            return None
        raise
    active = [s for s in listed if s.get("status") == "ACTIVE"]
    return dbx.expiry(active[0]) if len(active) == 1 else None


# the factory host

GATEWAY_SKIP = frozenset({".claude", ".codex", ".config", ".databricks"})
"""The factory `HOME`'s own directories, which hold no gateway setup state."""
APPLY = "run aif apply"


def _host_applied(d: Doctor) -> bool:
    paths = d.paths
    return any(p.exists() for p in (paths.host_env, fh.config_path(paths), paths.unit))


def factory_host(d: Doctor) -> Iterator[Finding]:
    """Whether the factory host is connected, as itself; has its factory-only
    settings; has no per-user gateway setup state for the workspace under its
    `HOME`; and mints tokens for whom `inference.identity` names. Warns about
    plugins, hooks, MCP servers and skills under its `HOME`. It checks nothing
    until `apply` has made the host."""
    if not _host_applied(d):
        return
    yield from _connected(d)
    env = yield from _host_env(d)
    d.host_env = env
    yield from _gateway_state(d)
    if env is not None:
        yield from _mints(d, env)
    yield from _extras(d)


def _connected(d: Doctor) -> Iterator[Finding]:
    spec, paths = d.spec, d.paths
    path = fh.config_path(paths)
    config = fh.load_config(paths)
    if config is None:
        yield failed(f"the factory host has no Omnigent config, {path}", APPLY)
        return
    host = config.get("host")
    name = host.get("name") if isinstance(host, dict) else None
    host_id = fh.config_host_id(config)
    if name != spec.omnigent.host or host_id is None:
        yield failed(f"{path} doesn't name the host {spec.omnigent.host}, with its id", APPLY)
        return
    providers = config.get("providers")
    if not isinstance(providers, dict) or providers.get(spec.factory.name) != fh.provider(
        spec, paths
    ):
        yield failed(f"{path} lacks the provider {spec.factory.name}, as aif writes it", APPLY)
        return
    if not d.omnigent_read:
        yield skipped(
            "whether the factory host is connected: not checked, since the "
            "Omnigent server can't be read"
        )
        return
    server = spec.omnigent.server
    found = d.clients.omnigent.host(host_id)
    log = f"see its log, {paths.host_log}"
    if found is None:
        yield failed(f"the factory host {name} has never connected to {server}", log)
    elif found.get("status") != "online":
        yield failed(f"the factory host {name} isn't connected to {server}", log)
    else:
        d.host_id = host_id
        yield passed(f"the factory host {name} is connected to {server}")


def _host_env(d: Doctor) -> Generator[Finding, None, dict[str, str] | None]:
    """The checks of `host.env`, the gh shim and Codex's login shell. Returns
    `host.env`'s settings, if it can be read."""
    spec, paths = d.spec, d.paths
    path = paths.host_env
    try:
        env = fh.parse_host_env(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        yield failed(f"the factory host has no {path}", APPLY)
        return None
    except (OSError, UnicodeDecodeError, ValueError):
        yield failed(f"{path} can't be read as the shell reads it", f"delete it, and {APPLY}")
        return None
    want = fh.host_env(paths, [])
    wrong = [key for key, value in want.items() if key != "PATH" and env.get(key) != value]
    first, _, rest = env.get("PATH", "").partition(":")
    commands = [*fh.TOOLS, *(fh.HARNESS_COMMANDS[h] for h in d.harnesses)]
    missing = [c for c in commands if shutil.which(c, path=rest) is None]
    good = True
    if wrong:
        good = False
        yield failed(f"{path} doesn't set {_and(wrong)} as aif does", APPLY)
    if first != str(paths.shim.parent) or not rest:
        good = False
        yield failed(f"the PATH in {path} doesn't start with the gh shim's directory", APPLY)
    elif missing:
        good = False
        yield failed(
            f"the factory host can't find {_and(missing)} on the PATH in {path}",
            f"install {'it' if len(missing) == 1 else 'them'} on your PATH, then {APPLY}",
        )
    tmp = env.get("TMPDIR")
    if "TMPDIR" not in wrong and tmp and not Path(tmp).is_dir():
        good = False
        yield failed(f"the factory host's TMPDIR, {tmp}, isn't there", APPLY)
    aif = str(paths.venv / "bin" / "aif")
    if not shim.current(paths.shim, spec.factory.name, aif):
        good = False
        yield failed(f"{paths.shim} isn't {spec.factory.name}'s gh shim", APPLY)
    if not _login_shell_off(fh.codex_config(paths)):
        good = False
        yield failed(f"{fh.codex_config(paths)} doesn't set allow_login_shell = false", APPLY)
    if good:
        yield passed(
            f"{path} gives the factory host its own HOME and config, and a PATH with "
            f"the gh shim first, then {_and(commands)}"
        )
    return env


def _login_shell_off(path: Path) -> bool:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")).get("allow_login_shell") is False
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False


def _gateway_state(d: Doctor) -> Iterator[Finding]:
    """A `state.json` naming the workspace in a dot-directory of the factory
    `HOME`, as per-user gateway setup leaves: Omnigent would use its login,
    not the factory's provider."""
    home = d.paths.factory_home
    hostname = (
        urlparse(workspace_host(d.spec.identity.databricks.workspace)).hostname or ""
    ).lower()
    try:
        entries = sorted(home.iterdir())
    except OSError:
        yield failed(f"the factory HOME, {home}, isn't there", APPLY)
        return
    found = False
    for entry in entries:
        if not entry.name.startswith(".") or entry.name in GATEWAY_SKIP or not entry.is_dir():
            continue
        try:
            text = (entry / "state.json").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if hostname and hostname in text.lower():
            found = True
            yield failed(
                f"{entry} holds per-user gateway setup state for {hostname}, whose login "
                "Omnigent would use instead of the factory's provider",
                f"remove {entry}",
            )
    if not found:
        yield passed(f"no per-user gateway setup state for {hostname} in the factory HOME")


def _mints(d: Doctor, env: dict[str, str]) -> Iterator[Finding]:
    """Whether the provider's `auth_command`, run with `host.env`, gives a
    token for the identity `inference.identity` names."""
    spec, paths = d.spec, d.paths
    identity = spec.identity.databricks
    owner = spec.inference.identity == "owner"
    profile = fh.auth_profile(spec)
    where = f"the profile {profile} in {paths.databricks_file}"
    result = d.system.command(["/bin/sh", "-c", fh.auth_command(spec, paths)], env=env)
    token = result.stdout.strip()
    if not result.ok or not token:
        yield failed(f"the factory host's auth_command mints no token from {where}", APPLY)
        return
    SECRETS.add(token)
    workspace = workspace_host(identity.workspace)
    try:
        me = d.clients.as_principal(token).me()
    except HttpError as error:
        if error.status not in (401, 403):
            raise
        yield failed(
            f"{workspace} refuses the token the factory host mints from {where}: {_said(error)}",
            APPLY,
        )
        return
    mints = "the factory host's auth_command mints tokens for {}, from " + where
    if owner:
        if not d.databricks_read:
            yield skipped(
                f"whose tokens {where} mints: not checked, since your Databricks login failed"
            )
            return
        mine = d.clients.databricks.me()
        if me.get("id") != mine.get("id"):
            who = me.get("userName") or me.get("displayName") or "someone else"
            yield failed(
                f"{mints.format(who)}, not for you, though inference.identity is owner", APPLY
            )
            return
        yield passed(mints.format(f"you, {mine.get('userName') or mine.get('displayName')}"))
        return
    name = identity.service_principal
    found = dbx.read_profile(paths.databricks_file, identity.profile)
    client_id = found.client_id if found is not None else None
    if not dbx.is_principal(me, client_id or "", name):
        who = me.get("displayName") or me.get("userName") or "someone else"
        yield failed(f"{mints.format(who)}, not for {name}", APPLY)
        return
    yield passed(mints.format(name))


def _extras(d: Doctor) -> Iterator[Finding]:
    """Plugins, hooks, MCP servers and skills under the factory `HOME`: the
    factory's agents load what Claude Code's and Codex's config there names."""
    paths = d.paths
    claude, codex = fh.claude_dir(paths), fh.codex_dir(paths)
    found: list[tuple[str, Path]] = []
    settings = _json_file(claude / "settings.json")
    plugins = settings.get("enabledPlugins")
    if settings.get("hooks"):
        found.append(("hooks", claude / "settings.json"))
    if isinstance(plugins, dict) and any(on is True for on in plugins.values()):
        found.append(("plugins", claude / "settings.json"))
    if settings.get("mcpServers"):
        found.append(("MCP servers", claude / "settings.json"))
    state = _json_file(claude / ".claude.json")
    projects = state.get("projects")
    per_project = isinstance(projects, dict) and any(
        isinstance(p, dict) and p.get("mcpServers") for p in projects.values()
    )
    if state.get("mcpServers") or per_project:
        found.append(("MCP servers", claude / ".claude.json"))
    for kind, directory in (
        ("skills", claude / "skills"),
        ("skills", codex / "skills"),
        ("plugins", codex / "plugins"),
        ("skills", paths.factory_home / ".agents" / "skills"),
    ):
        if _has_entries(directory):
            found.append((kind, directory))
    try:
        mcp = tomllib.loads(fh.codex_config(paths).read_text(encoding="utf-8")).get("mcp_servers")
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        mcp = None
    if mcp:
        found.append(("MCP servers", fh.codex_config(paths)))
    for kind, where in found:
        yield warned(
            f"the factory HOME has {kind}, in {where}, which the factory's agents load",
            "remove them, unless every agent of the factory should have them",
        )
    if not found:
        yield passed("no plugins, hooks, MCP servers or skills in the factory HOME")


def _json_file(path: Path) -> dict[str, Any]:
    """A JSON object from a file; an empty one when there is none, or it isn't one."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _has_entries(directory: Path) -> bool:
    """Whether a directory has any entry but hidden ones, such as Codex's own `.system`."""
    try:
        return any(not entry.name.startswith(".") for entry in directory.iterdir())
    except OSError:
        return False


# the sandbox

DOCTOR_TITLE = "aif doctor: {factory}"
PROBE = "doctor-probe"
SHELL_TIMEOUT = 30
SHELL_TRIES = 3
"""Tries at the session's shell, while its runner starts on the host."""
STARTING = frozenset({409, 502, 503})
BOUNDARY = "run the factory in a container or VM, as its boundary, and set agents.sandbox: none"


def sandbox(d: Doctor) -> Iterator[Finding]:
    """Whether a command runs in the clone, in a session of `<factory>-doctor`
    on the factory host, with no sandbox, as the factory's sessions do: it
    writes to the factory's state directory. Omnigent sandboxes only an agent
    whose bundle declares one, and the factory's bundles declare none, whether
    `agents.sandbox` is default or none. So it warns on default: the sessions
    can reach whatever your user can. It runs through the session's shell
    route, with no model turn, then deletes the session and the agent."""
    if not _host_applied(d):
        return
    if d.host_id is None:
        yield skipped("not checked: needs the factory host connected")
        return
    spec, paths = d.spec, d.paths
    role = next((r for r in roles(spec).values() if r.enabled), None)
    if role is None:
        return
    if not paths.state.is_dir():
        yield failed(f"the factory's state directory, {paths.state}, isn't there", APPLY)
        return
    clone = paths.clone(spec.workspace.clone)
    client = d.clients.omnigent
    name = agent_name(spec, DOCTOR_ROLE)
    try:
        agent = client.upload_agent(bundle_archive(doctor_bundle(spec, role)))
    except HttpError as error:
        yield failed(f"the Omnigent server refuses aif doctor's agent, {name}: {_said(error)}")
        return
    agent_id = str(agent["id"])
    session_id: str | None = None
    try:
        session = client.create_session(
            {
                "agent_id": agent_id,
                "host_id": d.host_id,
                "workspace": str(clone),
                "title": DOCTOR_TITLE.format(factory=spec.factory.name),
            }
        )
        session_id = str(session["id"])
        result = _shell(d, session_id, _probe(paths.state / PROBE))
        found = list(_probed(d, result, clone))
    except HttpError as error:
        found = [
            failed(
                f"can't run a command in a session of {name} on the factory host: {_said(error)}",
                f"see the factory host's log, {paths.host_log}",
            )
        ]
    finally:
        left = _delete(d, session_id, agent_id)
    yield from found
    if left:
        yield warned(
            f"can't delete {_and(left)} on the Omnigent server",
            f"delete {'them' if len(left) > 1 else 'it'} in Omnigent",
        )


def _probe(path: Path) -> str:
    """Prints the working directory, then `on` when something keeps `path`
    from being written, or `off`. The write is in a subshell: when a special
    builtin's redirection fails, a POSIX shell such as dash exits."""
    target = shlex.quote(str(path))
    return f"pwd && if (: > {target}) 2>/dev/null; then rm -f {target}; echo off; else echo on; fi"


def _shell(d: Doctor, session_id: str, command: str) -> dict[str, Any]:
    attempt = 1
    while True:
        try:
            return d.clients.omnigent.shell(session_id, command, SHELL_TIMEOUT)
        except HttpError as error:
            if error.status not in STARTING or attempt >= SHELL_TRIES:
                raise
        attempt += 1
        d.clients.sleep(fh.POLL)


def _probed(d: Doctor, result: dict[str, Any], clone: Path) -> Iterator[Finding]:
    paths = d.paths
    log = f"see the factory host's log, {paths.host_log}"
    if result.get("timed_out"):
        yield failed(
            f"a command didn't finish within {SHELL_TIMEOUT} seconds in a session on the "
            "factory host",
            log,
        )
        return
    lines = str(result.get("stdout") or "").strip().splitlines()
    if result.get("exit_code") != 0 or not lines:
        said = _last_line(str(result.get("stderr") or ""))
        yield failed(
            "a command fails in a session on the factory host" + (f": {said}" if said else ""),
            log,
        )
        return
    cwd, state = lines[0].strip(), lines[-1].strip()
    if os.path.realpath(cwd) != os.path.realpath(clone):
        yield failed(f"a session on the factory host runs in {cwd}, not the clone, {clone}", log)
        return
    if state not in ("on", "off"):
        yield failed(f"the sandbox probe printed {state!r}, not on or off", log)
        return
    if state == "on":
        yield failed(
            f"a session on the factory host can't write to {paths.state}, though "
            "aif doctor's agent declares no sandbox",
            log,
        )
    elif d.spec.agents.sandbox == "none":
        yield passed("a session on the factory host runs in the clone, with no sandbox")
    else:
        yield warned(
            "the factory's sessions run in the clone with no Omnigent sandbox, so they can "
            "reach whatever your user can",
            BOUNDARY,
        )


def _delete(d: Doctor, session_id: str | None, agent_id: str) -> list[str]:
    """Delete the doctor's session and agent. Returns what it couldn't."""
    client = d.clients.omnigent
    left = []
    if session_id is not None:
        try:
            client.delete_session(session_id)
        except HttpError as error:
            if error.status != 404:
                left.append(f"the session {session_id}")
    try:
        client.delete_agent(agent_id, force=True)
    except HttpError as error:
        if error.status != 404:
            left.append(f"the agent {agent_name(d.spec, DOCTOR_ROLE)}")
    return left


# the services


def services(d: Doctor) -> Iterator[Finding]:
    """Whether launchd or systemd runs the factory host, from its unit."""
    if not _host_applied(d):
        return
    paths = d.paths
    darwin = paths.platform == "darwin"
    manager = "launchd" if darwin else "systemd"
    if not paths.unit.is_file():
        yield failed(f"the factory host has no {fh.unit_part(paths)}, {paths.unit}", APPLY)
        return
    service = fh.service_status(paths, d.system.command)
    if not service.loaded:
        state = "hasn't loaded" if darwin else "doesn't enable"
        yield failed(f"{manager} {state} the factory host's unit, {paths.unit_name}", APPLY)
    elif not service.running:
        yield failed(
            f"{manager} has the factory host's unit, {paths.unit_name}, but the host isn't running",
            f"see its log, {paths.host_log}, then {APPLY}",
        )
    else:
        yield passed(f"{manager} runs the factory host, as {paths.unit_name}")


# the Brain


def brain(d: Doctor) -> Iterator[Finding]:
    """Whether the Brain runs as its unit, answers `/healthz` on
    `brain.listen` as this factory's, from the host's venv, isn't killed or
    draining, and serves the Factory MCP tools on `/mcp`. It checks nothing
    until `apply` has made the Brain."""
    paths = d.paths
    if not (paths.brain_unit.exists() or paths.brain_spec.exists()):
        return
    darwin = paths.platform == "darwin"
    manager = "launchd" if darwin else "systemd"
    label = paths.brain_unit_name
    if not paths.brain_unit.is_file():
        yield failed(f"the Brain has no {fh.unit_part(paths)}, {paths.brain_unit}", APPLY)
        return
    service = fh.service_status(paths, d.system.command, label)
    if not service.loaded:
        state = "hasn't loaded" if darwin else "doesn't enable"
        yield failed(f"{manager} {state} the Brain's unit, {label}", APPLY)
        return
    if not service.running:
        yield failed(
            f"{manager} has the Brain's unit, {label}, but the Brain isn't running",
            f"see its log, {paths.brain_log}, then {APPLY}",
        )
        return
    url = f"http://{d.spec.brain.listen}"
    client = d.clients.brain(url)
    try:
        yield from _brain_answers(d, client, url)
    finally:
        client.close()


def _brain_answers(d: Doctor, client: BrainClient, url: str) -> Iterator[Finding]:
    paths = d.paths
    logged = f"see its log, {paths.brain_log}"
    try:
        code, health = client.health()
        status = client.status()
    except (HttpError, ValueError) as error:
        said = _said(error) if isinstance(error, HttpError) else str(error)
        yield failed(f"the Brain doesn't answer on {url}: {said}", f"{logged}, then {APPLY}")
        return
    factory = d.spec.factory.name
    for name in (health.get("factory"), status.get("factory")):
        if name != factory:
            yield failed(
                f"the Brain on {url} is {name!r}'s, not {factory}'s",
                "set brain.listen to a free port, then " + APPLY,
            )
            return
    if code != 200:
        failures = "; ".join(str(v) for v in (health.get("failures") or {}).values())
        yield failed(f"the Brain's /healthz answers {code}: {failures}", logged)
    prefix = health.get("prefix")
    if not isinstance(prefix, str) or os.path.realpath(prefix) != os.path.realpath(paths.venv):
        yield failed(
            f"the Brain runs from {prefix}, not the factory host's venv, {paths.venv}", APPLY
        )
    kill = status.get("killed")
    if kill:
        yield warned(
            f"the factory is killed ({kill.get('mode')}): {kill.get('reason')}",
            "resume the factory once what stopped it is fixed",
        )
    elif status.get("status") == "draining":
        yield warned(f"the factory is draining: {status.get('reason')}", "wait for it")
    if code == 200:
        yield passed(f"the Brain answers on {url}: {status.get('status')}: {status.get('reason')}")
    yield from _brain_mcp(d, client, url)


def _brain_mcp(d: Doctor, client: BrainClient, url: str) -> Iterator[Finding]:
    """Whether `/mcp` takes the env file's `mcp` token, as the agents send it,
    and lists every Factory MCP tool the enabled roles call."""
    paths = d.paths
    token = envfile.read(paths.env).get(MCP_TOKEN_ENV)
    if not token:
        yield failed(f"{paths.env} has no {MCP_TOKEN_ENV}, which the agents call /mcp with", APPLY)
        return
    try:
        listed = client.mcp_tools(token)
    except HttpError as error:
        if error.status == 401:
            yield failed(
                f"the Brain's /mcp refuses the {MCP_TOKEN_ENV} in {paths.env}",
                f"restart the Brain, {paths.brain_unit_name}, so it reads the env file again",
            )
        else:
            yield failed(
                f"the Brain's /mcp doesn't list its tools: {_said(error)}",
                f"see its log, {paths.brain_log}, then {APPLY}",
            )
        return
    except ValueError as error:
        yield failed(f"the Brain's /mcp doesn't list its tools: {error}", APPLY)
        return
    called = {
        tool for role in roles(d.spec).values() if role.enabled for tool in role.meta.tools.factory
    }
    missing = [tool for tool in FACTORY_TOOLS if tool in called and tool not in listed]
    if missing:
        yield failed(
            f"the Brain's /mcp lacks {_and(missing)}, which the agents call",
            f"{APPLY}, to run this ai-factory's Brain",
        )
    else:
        yield passed(f"the Brain serves the Factory MCP tools on {url}/mcp")


# managed config

SOURCE_NAMES: dict[Harness, str] = {"claude-native": "Claude Code", "codex-native": "Codex"}
BYPASS_OFF: dict[Harness, str] = {
    "claude-native": "claude-native agents run in auto, not bypassPermissions",
    "codex-native": "codex-native agents run with the approvals and sandbox it allows",
}
UNMANAGED = "run the factory on a machine without org-managed harness config"
ELSEWHERE = f"{UNMANAGED}, or set inference.identity: owner to run inference as you"
HELPER_TIMEOUT = 30
"""The seconds a managed token helper has to give a token."""


def managed_config(d: Doctor) -> Iterator[Finding]:
    """Org-managed config of a harness the factory uses. It names keys only:
    managed values may hold secrets or internal URLs. In owner mode, once the
    host check has read `host.env`, it runs the token helper of a route the
    config pins with `host.env`, as the factory host's sessions would, and
    never shows what it prints."""
    principal = d.spec.inference.identity == "principal"
    found = [
        s
        for s in managed.sources(d.system.root, d.paths.platform, d.system.user)
        if s.harness in d.harnesses
    ]
    if not found:
        used = _and([SOURCE_NAMES[h] for h in d.harnesses])
        yield passed(f"no org-managed {used} config")
        return
    for source in found:
        where = f"{SOURCE_NAMES[source.harness]}: {source.where}"
        if source.error is not None:
            message = f"{where} can't be read ({source.error})"
            if principal:
                yield failed(f"{message}, so it may pin inference", ELSEWHERE)
            else:
                yield warned(message)
            continue
        if source.pins:
            pins = f"{where} pins inference with {_and(list(source.pins))}"
            if principal:
                yield failed(
                    f"{pins}: {source.harness} agents would run on its route and login, "
                    "not as the factory's principal",
                    ELSEWHERE,
                )
            elif (why := _no_token(d, source)) is not None:
                yield failed(
                    f"{pins}, and its token helper gives no token on the factory host ({why}): "
                    f"{source.harness} agents' turns would fail",
                    UNMANAGED,
                )
            else:
                yield warned(
                    f"{pins}: {source.harness} agents use its route and login, "
                    "not the factory's workspace"
                )
        if source.bypass_off:
            off = f"{where} turns bypass mode off with {_and(list(source.bypass_off))}"
            effect = BYPASS_OFF[source.harness]
            if principal:
                yield failed(f"{off}: {effect}", ELSEWHERE)
            else:
                yield warned(f"{off}: {effect}")
        if source.others:
            yield warned(
                f"{where} also sets {_keys(source.others)} for every {source.harness} agent"
            )
        if not (source.pins or source.bypass_off or source.others):
            yield passed(f"{where} sets nothing")


def _no_token(d: Doctor, source: managed.Source) -> str | None:
    """Why the source's token helper, run with `host.env`, gives no token.
    None when it gives one, which becomes a secret, or when it isn't run:
    there is no helper, or no `host.env` was read."""
    if not source.helper or d.host_env is None:
        return None
    result = d.system.command(source.helper, env=d.host_env, timeout=HELPER_TIMEOUT)
    token = result.stdout.strip()
    if result.ok and token:
        SECRETS.add(token)
        return None
    if result.returncode == TIMED_OUT:
        return f"it didn't finish within {HELPER_TIMEOUT} seconds"
    if result.returncode == MISSING:
        return "its command isn't found"
    if not result.ok:
        return f"it exits {result.returncode}"
    return "it prints nothing"


def _keys(keys: tuple[str, ...]) -> str:
    """The keys, with Claude Code's environment variables counted, not named."""
    env = [k for k in keys if k.startswith("env.")]
    shown = [k for k in keys if not k.startswith("env.")]
    if env:
        shown.append(_count(len(env), "env variable"))
    return _and(shown)


# models

ROUTES: dict[Harness, str] = {
    "claude-native": "anthropic/v1/messages",
    "codex-native": "codex/v1/responses",
}
"""The AI Gateway route each harness uses, as `api_types` names it."""


def models(d: Doctor) -> Iterator[Finding]:
    if not d.databricks_read:
        yield skipped("not checked: needs your Databricks login")
        return
    spec = d.spec
    served = {str(m["query_name"]): m for m in d.clients.databricks.models() if m.get("query_name")}
    problems = False
    named = _named_models(spec)
    for model, where in named.items():
        if model not in served:
            problems = True
            close = difflib.get_close_matches(model, list(served), n=1)
            yield failed(
                f"the AI Gateway doesn't serve {model} ({_and(where)})",
                "set it to a model the AI Gateway serves"
                + (f", such as {close[0]}" if close else ""),
            )
    for (model, harness), where in _routes(spec).items():
        api_types = served.get(model, {}).get("api_types")
        if model in served and ROUTES[harness] not in (api_types or []):
            problems = True
            yield warned(
                f"{model} doesn't list {ROUTES[harness]}, the route {harness} uses, "
                f"in its api_types ({_and(where)})",
                "if its sessions fail, pick a model that lists it",
            )
    if not problems:
        yield passed(f"the AI Gateway serves {_and(list(named))}")


def _named_models(spec: FactorySpec) -> dict[str, list[str]]:
    """Every model the spec names, with where it names it."""
    named: dict[str, list[str]] = {}
    for alias, model in spec.inference.models.items():
        named.setdefault(model, []).append(f"inference.models.{alias}")
    for loc, ref in model_refs(spec):
        if not is_alias(ref):
            named.setdefault(ref, []).append(format_loc(loc))
    for role in roles(spec).values():
        if role.enabled and role.model not in named:
            named[role.model] = [format_loc(role.loc)]
    return named


def _routes(spec: FactorySpec) -> dict[tuple[str, Harness], list[str]]:
    """Each model the enabled roles and their automations run, on each harness."""
    listed = roles(spec)
    used: dict[tuple[str, Harness], list[str]] = {}
    for role in listed.values():
        if role.enabled:
            used.setdefault((role.model, role.harness), []).append(format_loc(role.loc))
    for automation in automations(spec):
        ref = automation.settings.model
        model = resolve_model(spec, ref) if ref is not None else None
        if model is not None:
            harness = listed[automation.role].harness
            used.setdefault((model, harness), []).append(f"automations.{automation.key}")
    return used


# tools


@dataclass(frozen=True)
class Tool:
    name: str
    args: tuple[str, ...]
    """The command that prints its version."""
    install: str
    minimum: tuple[int, int] | None = None
    without: str = ""
    """What fails without it, when its name doesn't say."""


HARNESS_TOOLS: dict[Harness, Tool] = {
    "claude-native": Tool(
        "Claude Code", ("claude", "--version"), "install Claude Code, with claude on PATH"
    ),
    "codex-native": Tool(
        "Codex",
        ("codex", "--version"),
        "install Codex 0.146 or newer: npm install -g @openai/codex",
        (0, 146),
    ),
}
TOOLS = (
    Tool("git", ("git", "--version"), "install git"),
    Tool("gh", ("gh", "--version"), "install the GitHub CLI, gh"),
    Tool("the Databricks CLI", ("databricks", "--version"), "install the Databricks CLI"),
    Tool("tmux", ("tmux", "-V"), "install tmux 3.3 or newer", (3, 3)),
)
"""The factory host's tools besides the harnesses (T0)."""
BUBBLEWRAP = Tool(
    "bubblewrap",
    ("bwrap", "--version"),
    "install bubblewrap, or set agents.sandbox: none where a container or VM is the boundary",
    without="with agents.sandbox: default no session on this host starts its terminal",
)
"""Omnigent's default sandbox on Linux. With `agents.sandbox: default` a
session there starts no terminal without `bwrap` on PATH, though the bundles
declare no sandbox (spike S10d)."""


def tools(d: Doctor) -> Iterator[Finding]:
    for harness in d.harnesses:
        yield _tool(d, HARNESS_TOOLS[harness])
    for tool in TOOLS:
        yield _tool(d, tool)
    if d.paths.platform != "darwin" and d.spec.agents.sandbox == "default":
        yield _tool(d, BUBBLEWRAP)
    yield _service_manager(d)


def _tool(d: Doctor, tool: Tool) -> Finding:
    result = d.system.command(tool.args)
    without = f", so {tool.without}" if tool.without else ""
    if result.returncode == MISSING:
        return failed(f"{tool.name} isn't installed, or isn't on PATH{without}", tool.install)
    if not result.ok:
        said = _last_line(result.stderr)
        return failed(
            f"{' '.join(tool.args)} failed" + (f": {said}" if said else "") + without,
            tool.install,
        )
    version = _version_text(result.stdout or result.stderr)
    if tool.minimum is not None:
        parsed = _version(version)
        if parsed is None or parsed[:2] < tool.minimum:
            least = ".".join(map(str, tool.minimum))
            return failed(
                f"{tool.name} is {version or 'of an unknown version'}; aif needs {least} or newer",
                f"upgrade {tool.name} to {least} or newer",
            )
    return passed(f"{tool.name} {version}" if version else f"{tool.name} is installed")


def _service_manager(d: Doctor) -> Finding:
    if d.paths.platform == "darwin":
        result = d.system.command(("launchctl", "version"))
        if not result.ok:
            return failed(
                "launchctl isn't on PATH, so launchd can't run the factory's services",
                "put /bin on PATH",
            )
        return passed("launchd, to run the factory's services")
    user = d.system.user
    result = d.system.command(("systemctl", "--user", "show-environment"))
    if result.returncode == MISSING:
        return failed(
            "there is no systemd to run the factory's services",
            "run the factory on Linux with systemd --user, or on a Mac",
        )
    if not result.ok:
        return failed(
            f"systemd --user isn't running for {user}",
            f"run loginctl enable-linger {user}, then log in again",
        )
    linger = d.system.command(("loginctl", "show-user", user, "--property=Linger"))
    if linger.stdout.strip() != "Linger=yes":
        return failed(
            f"lingering is off for {user}, so its services stop when it logs out",
            f"run loginctl enable-linger {user}",
        )
    return passed("systemd --user, with lingering on, to run the factory's services")


# the machine

GB = 2**30
SESSION_MEMORY = GB // 2
"""What each session that can run at once needs (operations.md, Where to run it)."""
HOST_MEMORY = GB // 2
"""What each factory host needs."""


def machine(d: Doctor) -> Iterator[Finding]:
    """The totals across this machine's factories, and their owners."""
    factories = [d.spec, *(o.spec for o in d.others if o.spec is not None)]
    sessions = sum(_sessions(s) for s in factories)
    worktrees = sum(s.limits.host.max_worktrees for s in factories)
    need = sessions * SESSION_MEMORY + len(factories) * HOST_MEMORY
    which = d.spec.factory.name if len(factories) == 1 else f"the {len(factories)} factories here"
    totals = (
        f"{which}: {sessions} sessions at once (max_concurrent, and the automations) and "
        f"{worktrees} worktrees (max_worktrees), needing about {_gb(need)} of memory"
    )
    have = d.system.memory()
    if have is None:
        yield warned(f"{totals}; how much this machine has can't be read")
    elif need > have:
        yield warned(
            f"{totals}, more than this machine's {_gb(have)}",
            "lower roles.<role>.max_concurrent, or run on a machine with more memory",
        )
    else:
        yield passed(f"{totals}, of this machine's {_gb(have)}")
    owners: dict[str, list[str]] = {}
    for spec in factories:
        owners.setdefault(spec.trust.owner.lower(), []).append(
            f"{spec.factory.name} ({spec.trust.owner})"
        )
    if len(owners) > 1:
        each = [name for group in owners.values() for name in group]
        yield warned(
            f"{_and(each)} share this Unix user but have different owners, and each "
            "factory's agents could read the others' credentials",
            "run each factory host as its own Unix user "
            "(operations.md: Several factories on one Omnigent)",
        )


def _sessions(spec: FactorySpec) -> int:
    listed = roles(spec).values()
    return sum(r.max_concurrent for r in listed if r.enabled) + len(automations(spec))


def _gb(n: int) -> str:
    return f"{n / GB:.1f} GB"


# running them

CheckFunction = Callable[[Doctor], Iterable[Finding]]
SETUP: tuple[tuple[str, str, CheckFunction], ...] = (
    ("omnigent", "Omnigent", omnigent),
    ("logins", "Your logins", logins),
    ("names", "Names", names),
    ("github", "GitHub", github),
    ("app", "The App", github_app),
    ("principal", "The principal", principal),
    ("host", "The factory host", factory_host),
    ("sandbox", "The sandbox", sandbox),
    ("services", "The services", services),
    ("brain", "The Brain", brain),
    ("managed", "Managed config", managed_config),
    ("models", "Models", models),
    ("tools", "Tools", tools),
    ("machine", "The machine", machine),
)
"""Each check's key, its title and its function, in the order they run."""


def run(d: Doctor) -> list[Finding]:
    """Every check's findings."""
    found: list[Finding] = []
    for key, _, check in SETUP:
        try:
            for finding in check(d):
                found.append(dataclasses.replace(finding, check=key))
        except AifError as error:
            found.append(Finding("fail", error.message, error.fix, key))
        except HttpError as error:
            found.append(Finding("fail", str(error), None, key))
    return found


def show(findings: list[Finding], factory: str, echo: Callable[[str], None]) -> None:
    """The findings by check, each failure's and warning's fix, and a summary."""
    for key, title, _ in SETUP:
        mine = [f for f in findings if f.check == key]
        if not mine:
            continue
        echo(title)
        for finding in mine:
            echo(f"  {finding.status}  {finding.message}")
            if finding.fix:
                echo(f"        fix: {finding.fix}")
        echo("")
    echo(summary(findings, factory))


def summary(findings: list[Finding], factory: str) -> str:
    counts = {s: sum(f.status == s for f in findings) for s in ("fail", "warn", "pass", "skip")}
    words = {"fail": "failed", "warn": "", "pass": "passed", "skip": "not checked"}
    parts = [
        _count(n, "warning") if s == "warn" else f"{n} {words[s]}" for s, n in counts.items() if n
    ]
    return f"{factory}: {', '.join(parts)}."


def as_dict(findings: list[Finding], factory: str) -> dict[str, Any]:
    return {
        "factory": factory,
        "passed": not any(f.status == "fail" for f in findings),
        "checks": [f.as_dict() for f in findings],
    }


def any_failed(findings: list[Finding]) -> bool:
    return any(f.status == "fail" for f in findings)


# helpers

_VERSION = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?([a-z]?)")


def _version_text(text: str) -> str:
    """The first version number in the first line, such as 2.50.1 or 3.6b."""
    first = text.strip().splitlines()[0] if text.strip() else ""
    match = _VERSION.search(first)
    return match.group(0) if match else ""


def _version(text: str) -> tuple[int, ...] | None:
    match = _VERSION.search(text)
    if match is None:
        return None
    return tuple(int(n) for n in match.groups()[:3] if n is not None)


def _said(error: HttpError) -> str:
    if error.status is None:
        return error.detail
    return f"it returned {error.status}" + (f": {error.detail}" if error.detail else "")


def _last_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[-1].strip() if lines else ""


def _and(names: list[str]) -> str:
    if not names:
        return ""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _plural(n: int, noun: str) -> str:
    return noun if n == 1 else f"{noun}s"


def _count(n: int, noun: str) -> str:
    return f"{n} {_plural(n, noun)}"
