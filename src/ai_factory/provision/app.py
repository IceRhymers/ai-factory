"""The App provider: the factory's GitHub App, and its installation on the two
repos (docs/design/m1-plan.md, Resources, row 3).

GitHub's manifest flow makes the App in your browser. aif serves a page on
127.0.0.1 that posts the manifest to GitHub; once you create the App, GitHub
sends the browser back with a code, which aif trades for the App's id and
private key. The key goes to the factory's `github-app.pem`, and the id to its
env file. Then the install page opens with the two repos picked, and aif
waits for the installation. It finds it with the App's own key, so someone
else may install it, and checks that it is on the two repos only. A `gh`
login can't change an installation, so what is wrong with one waits for a
person, in the browser.
"""

import html
import json
import queue
import secrets
import threading
import time
import webbrowser
import zlib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property, partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt

from ai_factory.clients.github import GitHub, Json
from ai_factory.clients.http import HttpError
from ai_factory.errors import AifError
from ai_factory.identity import credential
from ai_factory.identity.credential import APP_ID, APP_KEY, INSTALLATION_ID, REPOS
from ai_factory.provision import envfile
from ai_factory.provision import github as gh
from ai_factory.provision.context import Clients, Context, Waiting
from ai_factory.provision.model import Change, Resource
from ai_factory.provision.paths import write_private
from ai_factory.provision.state import State
from ai_factory.spec.model import FactorySpec

NAME = "app"
APP = "github app"
INSTALLATION = "installation"
TIMEOUT = 15 * 60
"""Seconds to wait for you to create the App, and then for its installation."""
POLL = 5.0
"""Seconds between looks for the installation, while waiting for it."""
CHUNK = 1.0
SHUTDOWN = 0.1
"""Seconds the flow's server takes to notice it is closed."""
FIRST_PORT = 6900
PORTS = 100
"""The flow's port is one of these, the same for a factory each time, since
the App's `setup_url` names it."""
PERMISSIONS: dict[str, str] = {
    "metadata": "read",
    "contents": "write",
    "pull_requests": "write",
    "issues": "write",
    "workflows": "write",
    "checks": "read",
    "statuses": "read",
    "actions": "read",
}
"""The App's repository permissions, and no organisation ones, so that an
admin of both repos may install it."""
LEVELS = {"read": 1, "write": 2, "admin": 3}

Browser = Callable[[str], None]


def flow_port(factory: str) -> int:
    return FIRST_PORT + zlib.crc32(factory.encode()) % PORTS


def repo_names(spec: FactorySpec) -> tuple[str, str]:
    """The two repos, `owner/name`: the factory repo, then the monorepo."""
    return spec.repos.factory.name, spec.repos.monorepo.name


# links


def settings_link(owner: str, org: bool) -> str:
    return (
        f"https://github.com/organizations/{owner}/settings"
        if org
        else "https://github.com/settings"
    )


def app_link(owner: str, org: bool, slug: str) -> str:
    """The App's settings, where its private keys are made."""
    return f"{settings_link(owner, org)}/apps/{slug}"


def permissions_link(owner: str, org: bool, slug: str) -> str:
    return f"{app_link(owner, org, slug)}/permissions"


def delete_link(owner: str, org: bool, slug: str) -> str:
    """Where the App is deleted, at the foot of the page."""
    return f"{app_link(owner, org, slug)}/advanced"


def installation_link(owner: str, org: bool, installation_id: int) -> str:
    """The installation's settings: its repos, and its suspension."""
    return f"{settings_link(owner, org)}/installations/{installation_id}"


def new_app_link(owner: str, org: bool, state: str) -> str:
    """Where the manifest is posted."""
    return f"{settings_link(owner, org)}/apps/new?{urlencode({'state': state})}"


# permissions


def lacking(have: Any, want: Mapping[str, str] = PERMISSIONS) -> list[str]:
    """The permissions in `want` that `have` lacks, or has at a lower level."""
    have = have if isinstance(have, dict) else {}
    return [
        name for name, level in want.items() if LEVELS.get(str(have.get(name)), 0) < LEVELS[level]
    ]


def _access(names: Iterable[str]) -> str:
    """`write access to contents and workflows, and read access to actions`."""
    by_level: dict[str, list[str]] = {}
    for name in names:
        by_level.setdefault(PERMISSIONS[name], []).append(name.replace("_", " "))
    parts = [f"{level} access to {_and(found)}" for level, found in by_level.items()]
    return ", and ".join(parts)


# what GitHub holds


def read_key(path: Path) -> str | None:
    """The App's private key, or None when there is none."""
    return credential.read_key(path) if path.exists() else None


def read_app(client: GitHub) -> Json | None:
    """The App its JWT is for; None when GitHub refuses the JWT, or the key
    can't sign one."""
    try:
        return client.app()
    except HttpError as error:
        if error.status in (401, 404):
            return None
        raise
    except (ValueError, jwt.PyJWTError):
        return None


def find_installation(client: GitHub, owner: str, ids: Iterable[Any]) -> Json | None:
    """The App's installation on `owner`: by one of `ids`, or else from its
    list of installations."""
    for installation_id in ids:
        if not str(installation_id or "").isdigit():
            continue
        found = client.installation(int(installation_id))
        if found is not None and on_account(found, owner):
            return found
    return next((i for i in client.installations() if on_account(i, owner)), None)


def on_account(installation: Json, owner: str) -> bool:
    return _same(str((installation.get("account") or {}).get("login", "")), owner)


def reach(client: GitHub, clients: Clients, installation_id: int) -> list[str]:
    """The repos the installation reaches, `owner/name`, read with a token
    that isn't narrowed to any."""
    token = str(client.create_installation_token(installation_id, None)["token"])
    found = clients.installation(token).installation_repos()
    return [str(repo.get("full_name", "")) for repo in found]


@dataclass(frozen=True)
class Problem:
    """What is wrong with an installation: what doctor says, the plan's
    detail, what to ask of whoever can fix it, and where they fix it."""

    message: str
    detail: str
    ask: str
    link: str
    org: str | None
    """The organisation whose owners can fix it, if it is one."""

    def fix(self) -> str:
        return f"{self.request(False)}: {self.link}"

    def request(self, yours: bool) -> str:
        """The request; yours when you can fix it yourself."""
        return (
            self.ask if yours or self.org is None else f"ask an owner of {self.org} to {self.ask}"
        )


def installation_problem(
    client: GitHub, clients: Clients, found: Json, repos: Sequence[str]
) -> Problem | None:
    """Whether the installation is suspended, reaches more or less than the
    two repos, or hasn't accepted the App's permissions."""
    slug = str(found.get("app_slug", ""))
    login = str((found.get("account") or {}).get("login", ""))
    org = found.get("target_type") == "Organization"
    installation_id = int(found["id"])
    link = installation_link(login, org, installation_id)
    wanted = _and(list(repos))
    only = f"set {slug}'s repository access to only {wanted}"
    who = login if org else None
    if found.get("suspended_at"):
        ask = f"unsuspend {slug}'s installation"
        return Problem(
            f"{slug}'s installation on {login} is suspended", "suspended (below)", ask, link, who
        )
    if found.get("repository_selection") != "selected":
        message = f"{slug} is installed on all of {login}'s repos, not only {wanted}"
        return Problem(message, f"on all of {login}'s repos (below)", only, link, who)
    have = reach(client, clients, installation_id)
    if sorted(r.casefold() for r in have) != sorted(r.casefold() for r in repos):
        shown = _and(sorted(have)) if have else "no repos"
        message = f"{slug} is installed on {shown}, not only {wanted}"
        return Problem(message, "not on only the two repos (below)", only, link, who)
    if lacking(found.get("permissions")):
        message = f"{slug}'s installation on {login} hasn't accepted the App's permissions"
        ask = f"accept {slug}'s new permissions"
        return Problem(message, "new permissions to accept (below)", ask, link, who)
    return None


class AppLive:
    """What GitHub and this machine hold for the App, each read once: your
    side through `gh.Live`, and the App's through its own key."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.repos = gh.Live.of(ctx)
        self.name = ctx.spec.identity.github.app
        self.slug = self.name.lower()
        self.repo_names = repo_names(ctx.spec)

    @property
    def owner(self) -> str:
        return self.repos.owner

    @property
    def yours(self) -> bool:
        """Whether the repos are your account's, or you own their organisation."""
        if self.repos.mine:
            return True
        membership = self.repos.membership or {}
        return membership.get("state") == "active" and membership.get("role") == "admin"

    @cached_property
    def env(self) -> dict[str, str]:
        return envfile.read(self.ctx.paths.env)

    @cached_property
    def key(self) -> str | None:
        return read_key(self.ctx.paths.app_key)

    @cached_property
    def by_slug(self) -> Json | None:
        """The App by its name, as you see it."""
        return self.ctx.clients.github.app_by_slug(self.slug)

    @cached_property
    def app_id(self) -> int | None:
        """The env file's, or else the state's, or else GitHub's for the
        App's name, when there is a key to try it with."""
        for found in (self.env.get(APP_ID), (self._record(APP) or {}).get("id")):
            if str(found or "").isdigit():
                return int(str(found))
        if self.key is None or self.by_slug is None:
            return None
        return int(self.by_slug["id"])

    @cached_property
    def client(self) -> GitHub | None:
        """The App's own client, with a JWT signed with its key."""
        if self.app_id is None or self.key is None:
            return None
        return self.ctx.clients.app(self.app_id, self.key)

    @cached_property
    def app(self) -> Json | None:
        """The App, as it sees itself; None without a key GitHub takes."""
        return None if self.client is None else read_app(self.client)

    def find_installation(self) -> Json | None:
        """The installation on the repos' owner; None without a key GitHub takes."""
        if self.client is None:
            return None
        try:
            return find_installation(
                self.client, self.owner, recorded(self.env, self.ctx.state, self.name)
            )
        except HttpError as error:
            # 404: the App was deleted by hand
            if error.status in (401, 404):
                return None
            raise

    def require_client(self) -> GitHub:
        if self.client is None:
            raise AifError(
                f"{self.slug}'s private key isn't on this machine, at {self.ctx.paths.app_key}",
                "run aif apply again",
            )
        return self.client

    def install_link(self, state: str | None = None) -> str:
        """The install page, with the owner and the two repos picked."""
        params: list[tuple[str, Any]] = []
        account = self.repos.account or {}
        if account.get("id") is not None:
            params.append(("suggested_target_id", account["id"]))
        for role in gh.ROLES:
            repo = self.repos.repo(role)
            if repo is not None and repo.get("id") is not None:
                params.append(("repository_ids[]", repo["id"]))
        if state is not None:
            params.append(("state", state))
        query = f"?{urlencode(params)}" if params else ""
        return f"https://github.com/apps/{self.slug}/installations/new/permissions{query}"

    def recorded_app(self, app_id: int) -> bool:
        paths = self.ctx.paths
        return self.env.get(APP_ID) == str(app_id) and self.env.get(APP_KEY) == str(paths.app_key)

    def recorded_installation(self, installation_id: int) -> bool:
        return self.env.get(INSTALLATION_ID) == str(installation_id) and self.env.get(
            REPOS
        ) == ",".join(self.repo_names)

    def _record(self, kind: str) -> dict[str, Any] | None:
        return self.ctx.state.get(NAME, kind, self.name)


def can_install(live: AppLive) -> bool:
    """Whether you may install the App: on your own account, as an owner of
    the organisation, or as an admin of both repos."""
    return live.yours or all(_admin(live.repos.repo(role)) for role in gh.ROLES)


def cannot_create(live: AppLive) -> AifError | None:
    """Why you can't create the App on the repos' owner, if you can't."""
    repos = live.repos
    if repos.mine:
        return None
    account = repos.account
    fix = (
        "name repos that you, or an organisation you belong to, will own, in "
        "repos.factory.name and repos.monorepo.name"
    )
    if account is None:
        return AifError(f"there is no GitHub account {live.owner} to own the factory's App", fix)
    if account.get("type") != "Organization":
        return AifError(
            f"{live.owner} is another user's account: only they can create the factory's App there",
            f"ask {live.owner} to run aif apply, or {fix}",
        )
    membership = repos.membership or {}
    if membership.get("state") != "active":
        return AifError(
            f"you ({repos.me}) aren't a member of {live.owner}, so you can't create its App",
            f"ask an owner of {live.owner} to add you",
        )
    return None


def mismatch(live: AppLive, found: Json) -> AifError | None:
    """The App on this machine, if it isn't the one the spec names, or isn't
    on the repos' owner."""
    theirs = str(found.get("slug", ""))
    owner = found.get("owner") or {}
    login = str(owner.get("login", ""))
    link = delete_link(login, owner.get("type") == "Organization", theirs)
    if not _same(theirs, live.slug):
        return AifError(
            f"this machine's App for {live.ctx.spec.factory.name} is {theirs}, not {live.slug}",
            f"set identity.github.app back to {theirs}, or delete {theirs} at {link} so that "
            f"aif apply makes {live.slug}",
        )
    if not _same(login, live.owner):
        return AifError(
            f"{theirs} belongs to {login}, not to {live.owner}, which owns the factory's repos",
            f"delete {theirs} at {link} so that aif apply makes it on {live.owner}",
        )
    return None


def unusable(live: AppLive) -> AifError | None:
    """Why the App GitHub has by the spec's name can't be this factory's,
    when this machine has no key GitHub takes for it."""
    found = live.by_slug
    if found is None:
        return None
    owner = found.get("owner") or {}
    login = str(owner.get("login", ""))
    if not _same(login, live.owner):
        return AifError(
            f"there is already a GitHub App named {live.name}, owned by {login}",
            "name another in identity.github.app",
        )
    path = live.ctx.paths.app_key
    org = owner.get("type") == "Organization"
    if live.key is None:
        message = f"{live.slug} exists, but its private key isn't on this machine, at {path}"
    else:
        message = f"GitHub refused {live.slug}'s private key at {path}"
    return AifError(
        message,
        f"generate a private key at {app_link(login, org, live.slug)} and save it as {path}, "
        f"or delete {live.slug} at {delete_link(login, org, live.slug)} so that aif apply "
        "makes it again",
    )


# the provider


class AppProvider:
    """Plans the App, then its installation. `browser` opens a page; the
    tests' drives the fake GitHub. `port` 0 serves the flow on any free port."""

    name = NAME
    needs: tuple[str, ...] = ("github",)

    def __init__(
        self,
        *,
        browser: Browser | None = None,
        timeout: float = TIMEOUT,
        poll: float = POLL,
        port: int | None = None,
    ) -> None:
        self.browser = browser or _open
        self.timeout = timeout
        self.poll = poll
        self.port = port
        self._flow: Flow | None = None
        """The flow the App was made in, kept for its installation."""

    def plan(self, ctx: Context) -> list[Change]:
        live = AppLive(ctx)
        app = _plan_app(ctx, live)
        installation = _plan_installation(ctx, live)
        if app.action == "create":
            app.data["install"] = installation.action == "create"
        return [app, installation]

    def apply(self, ctx: Context, change: Change) -> None:
        live = AppLive(ctx)
        kind, action = change.resource.kind, change.action
        if kind == APP and action == "create":
            self._create(ctx, live, install=bool(change.data.get("install")))
        elif kind == APP and action == "update":
            found = live.app
            if found is None:
                raise AifError(f"{live.slug} is gone from GitHub", "run aif apply again")
            _record_app(ctx, int(found["id"]))
        elif kind == INSTALLATION and action == "create":
            self._install(ctx, live)
        elif kind == INSTALLATION and action == "update":
            installation = live.find_installation()
            if installation is None:
                raise AifError(
                    f"{live.slug} isn't installed on {live.owner}", "run aif apply again"
                )
            _record_installation(ctx, live, int(installation["id"]))
        else:
            raise ValueError(f"app can't {action} {change.resource}")

    def _start(self, factory: str) -> "Flow":
        if self.port is not None:
            return Flow(self.port)
        try:
            return Flow(flow_port(factory))
        except OSError:
            return Flow(0)

    def _create(self, ctx: Context, live: AppLive, *, install: bool) -> None:
        flow = self._start(ctx.spec.factory.name)
        try:
            action = new_app_link(live.owner, live.repos.in_org, flow.state)
            flow.form = form_page(action, manifest(ctx.spec, flow.url))
            flow.created = partial(_convert, ctx, live)
            if install:
                flow.install = live.install_link(flow.state)
            ctx.echo(
                f"Opening {flow.url} in your browser, to create {live.slug} on GitHub. "
                "If it doesn't open, open it yourself."
            )
            self.browser(flow.url)
            app_id = self._wait_created(live, flow)
        except BaseException:
            flow.close()
            raise
        ctx.state.put(NAME, APP, live.name, {"id": app_id})
        if install:
            self._flow = flow
        else:
            flow.close()

    def _wait_created(self, live: AppLive, flow: "Flow") -> int:
        deadline = time.monotonic() + self.timeout
        while (left := deadline - time.monotonic()) > 0:
            try:
                event = flow.events.get(timeout=min(CHUNK, left))
            except queue.Empty:
                continue
            if event.kind == "created" and event.app_id is not None:
                return event.app_id
            if event.kind == "failed":
                raise AifError(event.error or "GitHub's App flow failed", event.fix)
        fix = (
            "run aif apply again, and create the App on the GitHub page it opens; if GitHub "
            "says the name is taken, name another in identity.github.app"
        )
        if live.repos.in_org and not live.yours:
            fix += (
                f"; if GitHub doesn't let you create it, ask an owner of {live.owner} to make you "
                f"an App manager at https://github.com/organizations/{live.owner}/settings/apps"
            )
        raise AifError(
            f"{live.slug} wasn't created on GitHub within {_duration(self.timeout)}", fix
        )

    def _install(self, ctx: Context, live: AppLive) -> None:
        kept, self._flow = self._flow, None
        flow = kept or self._start(ctx.spec.factory.name)
        try:
            factory, monorepo = live.repo_names
            if kept is not None:
                ctx.echo(f"Waiting for {live.slug}'s installation on {factory} and {monorepo}.")
            else:
                link = live.install_link(flow.state)
                flow.install = link
                ctx.echo(
                    f"Opening {live.slug}'s install page in your browser, with {factory} and "
                    f"{monorepo} picked. If it doesn't open, open it yourself: {link}"
                )
                self.browser(link)
            found = self._wait_installed(ctx, live, flow)
        finally:
            flow.close()
        installation_id = int(found["id"])
        ctx.state.put(NAME, INSTALLATION, live.name, {"id": installation_id})
        problem = installation_problem(live.require_client(), ctx.clients, found, live.repo_names)
        if problem is not None:
            raise Waiting(problem.request(live.yours), problem.link)
        _record_installation(ctx, live, installation_id)

    def _wait_installed(self, ctx: Context, live: AppLive, flow: "Flow") -> Json:
        """The installation: from the flow's `/installed`, or found while
        polling, since someone else may install it."""
        client = live.require_client()
        deadline = time.monotonic() + self.timeout
        poll_at = time.monotonic()
        while (now := time.monotonic()) < deadline:
            if now >= poll_at:
                found = live.find_installation()
                if found is not None:
                    return found
                poll_at = now + self.poll
            try:
                event = flow.events.get(timeout=max(0.0, min(CHUNK, poll_at - now, deadline - now)))
            except queue.Empty:
                continue
            if event.kind != "installed":
                continue
            if event.setup_action == "request":
                raise Waiting(
                    f"ask an owner of {live.owner} to approve your request to install "
                    f"{live.slug} on {_and(list(live.repo_names))}",
                    f"https://github.com/organizations/{live.owner}/settings/installations",
                )
            if event.installation_id is None:
                poll_at = now
                continue
            found = client.installation(event.installation_id)
            if found is None:
                continue
            if not on_account(found, live.owner):
                account = (found.get("account") or {}).get("login")
                ctx.warn(
                    f"{live.slug} was installed on {account}, not {live.owner}; still waiting "
                    f"for its installation on {live.owner}"
                )
                continue
            return found
        raise AifError(
            f"{live.slug} wasn't installed on {live.owner} within {_duration(self.timeout)}",
            f"install it on {_and(list(live.repo_names))} only, at {live.install_link()}, "
            "then run aif apply again",
        )


def _open(url: str) -> None:
    webbrowser.open(url)


# plan


def _plan_app(ctx: Context, live: AppLive) -> Change:
    resource = Resource(NAME, APP, live.name)
    found = live.app
    if found is None:
        problem = unusable(live) or cannot_create(live)
        if problem is not None:
            raise problem
        detail = "in the browser"
        if live.repos.in_org:
            detail += f", as an owner of {live.owner} or an App manager"
        return Change(resource, "create", detail)
    problem = mismatch(live, found)
    if problem is not None:
        raise problem
    app_id = int(found["id"])
    ctx.state.put(NAME, APP, live.name, {"id": app_id})
    missing = lacking(found.get("permissions"))
    if missing:
        org = (found.get("owner") or {}).get("type") == "Organization"
        give = f"give {live.slug} {_access(missing)}"
        if not live.yours:
            give = f"ask an owner of {live.owner}, or an App manager, to {give}"
        return Change(
            resource,
            "waiting",
            "lacks permissions aif needs (below)",
            request=give,
            link=permissions_link(live.owner, org, live.slug),
        )
    if not live.recorded_app(app_id):
        return Change(resource, "update", "record its id on this machine")
    return Change(resource, "no-op")


def _plan_installation(ctx: Context, live: AppLive) -> Change:
    resource = Resource(NAME, INSTALLATION, live.name)
    factory, monorepo = live.repo_names
    found = live.find_installation()
    if found is None:
        if can_install(live):
            return Change(resource, "create", f"on {_short(factory)} and {_short(monorepo)} only")
        who = f"an owner of {live.owner}, or an admin of both repos"
        return Change(
            resource,
            "waiting",
            f"needs {who} (below)",
            request=f"ask {who}, to install {live.slug} on {factory} and {monorepo} only",
            link=live.install_link(),
        )
    installation_id = int(found["id"])
    ctx.state.put(NAME, INSTALLATION, live.name, {"id": installation_id})
    client = live.require_client()
    problem = installation_problem(client, ctx.clients, found, live.repo_names)
    if problem is not None:
        return Change(
            resource,
            "waiting",
            problem.detail,
            request=problem.request(live.yours),
            link=problem.link,
        )
    if not live.recorded_installation(installation_id):
        return Change(resource, "update", "record its id on this machine")
    return Change(resource, "no-op")


# apply


def _convert(ctx: Context, live: AppLive, code: str) -> int:
    """Trade the flow's code for the App, and keep its key and id. Runs on
    the flow's thread: the state is the main thread's to record."""
    created = ctx.clients.github.convert_manifest(code)
    slug = str(created.get("slug", ""))
    owner = created.get("owner") or {}
    login = str(owner.get("login", ""))
    if not _same(slug, live.slug) or not _same(login, live.owner):
        link = delete_link(login, owner.get("type") == "Organization", slug)
        raise AifError(
            f"GitHub made the App {slug} on {login}, not {live.slug} on {live.owner}",
            f"delete {slug} at {link}, and run aif apply again",
        )
    app_id = int(created["id"])
    paths = ctx.paths
    write_private(paths.app_key, str(created["pem"]), secret=True)
    envfile.update(
        paths.env,
        {APP_ID: str(app_id), APP_KEY: str(paths.app_key), INSTALLATION_ID: None, REPOS: None},
    )
    return app_id


def _record_app(ctx: Context, app_id: int) -> None:
    paths = ctx.paths
    envfile.update(paths.env, {APP_ID: str(app_id), APP_KEY: str(paths.app_key)})
    ctx.state.put(NAME, APP, ctx.spec.identity.github.app, {"id": app_id})


def _record_installation(ctx: Context, live: AppLive, installation_id: int) -> None:
    values = {INSTALLATION_ID: str(installation_id), REPOS: ",".join(live.repo_names)}
    envfile.update(ctx.paths.env, values)
    ctx.state.put(NAME, INSTALLATION, live.name, {"id": installation_id})


# the manifest flow


def manifest(spec: FactorySpec, base: str) -> dict[str, Any]:
    """The App's manifest. Its webhook is off: the Brain polls (M2)."""
    url = f"https://github.com/{spec.repos.factory.name}"
    return {
        "name": spec.identity.github.app,
        "url": url,
        "description": f"The GitHub identity of {gh.called(spec)}, made by aif apply",
        "hook_attributes": {"url": url, "active": False},
        "redirect_url": f"{base}/created",
        "setup_url": f"{base}/installed",
        "setup_on_update": True,
        "public": False,
        "default_events": [],
        "default_permissions": dict(PERMISSIONS),
    }


def form_page(action: str, manifest: Mapping[str, Any]) -> str:
    """The page that posts the manifest to GitHub as soon as it loads."""
    return (
        "<p>Sending the App's manifest to GitHub…</p>"
        f'<form method="post" action="{html.escape(action)}">'
        f'<input type="hidden" name="manifest" value="{html.escape(json.dumps(manifest))}">'
        "<button>Continue to GitHub</button></form>"
        "<script>document.forms[0].submit()</script>"
    )


@dataclass(frozen=True)
class Event:
    """What the flow's pages received, for the main thread."""

    kind: Literal["created", "installed", "failed"]
    app_id: int | None = None
    installation_id: int | None = None
    setup_action: str | None = None
    error: str | None = None
    fix: str | None = None


PAGE = (
    "<!doctype html><meta charset=utf-8><title>aif apply</title>"
    '<body style="font:16px sans-serif;margin:3em;max-width:40em">{body}</body>'
)
MADE = "<p>The App is made. You can close this tab: aif apply carries on in the terminal.</p>"
INSTALLED = "<p>Thank you. aif apply checks the installation now. You can close this tab.</p>"
REQUESTED = (
    "<p>GitHub has sent your request to install the App to the organisation's owners. "
    "aif apply says in the terminal whom to ask. You can close this tab.</p>"
)
REFUSED = "<p>This page isn't from aif apply's request to GitHub. Run aif apply again.</p>"
FAILED = (
    "<p>aif apply couldn't finish making the App: {error}</p><p>The terminal says what to do.</p>"
)


class Flow:
    """The flow's pages on 127.0.0.1: `/` posts the manifest, `/created`
    receives the App and `/installed` its installation. GitHub sends the
    browser to them. What they receive goes to `events`."""

    def __init__(self, port: int) -> None:
        self.state = secrets.token_urlsafe(24)
        self.events: queue.Queue[Event] = queue.Queue()
        self.form: str | None = None
        self.install: str | None = None
        """The install page, where `/created` sends the browser next."""
        self.created: Callable[[str], int] | None = None
        """Trades the code for the App, and returns its id."""
        self.app_id: int | None = None
        self.lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), partial(_Handler, flow=self))
        # Started here: shutting down a server that never served waits forever.
        serve = partial(self._server.serve_forever, poll_interval=SHUTDOWN)
        self._thread = threading.Thread(target=serve, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()


class _Handler(BaseHTTPRequestHandler):
    def __init__(self, *args: Any, flow: Flow, **kwargs: Any) -> None:
        self.flow = flow
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        query = {key: values[0] for key, values in parse_qs(url.query).items()}
        flow = self.flow
        if url.path == "/":
            if flow.form is not None and flow.app_id is None:
                self._send(200, flow.form)
            elif flow.install is not None:
                self._send(302, location=flow.install)
            else:
                self._send(404, "<p>Not found.</p>")
        elif url.path == "/created":
            self._created(query)
        elif url.path == "/installed":
            raw = query.get("installation_id", "")
            action = query.get("setup_action")
            installation_id = int(raw) if raw.isdigit() else None
            flow.events.put(
                Event("installed", installation_id=installation_id, setup_action=action)
            )
            self._send(200, REQUESTED if action == "request" else INSTALLED)
        else:
            self._send(404, "<p>Not found.</p>")

    def _created(self, query: Mapping[str, str]) -> None:
        flow = self.flow
        code = query.get("code")
        if query.get("state") != flow.state or not code or flow.created is None:
            self._send(400, REFUSED)
            return
        with flow.lock:
            if flow.app_id is None:
                try:
                    flow.app_id = flow.created(code)
                except Exception as error:
                    message, fix = _said(error)
                    flow.events.put(Event("failed", error=message, fix=fix))
                    self._send(500, FAILED.format(error=html.escape(message)))
                    return
                flow.events.put(Event("created", app_id=flow.app_id))
        if flow.install is not None:
            self._send(302, location=flow.install)
        else:
            self._send(200, MADE)

    def _send(self, status: int, body: str = "", location: str | None = None) -> None:
        data = PAGE.format(body=body).encode()
        self.send_response(status)
        if location is not None:
            self.send_header("Location", location)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)


def _said(error: Exception) -> tuple[str, str | None]:
    if isinstance(error, AifError):
        return error.message, error.fix
    return f"can't make the App: {error}", "run aif apply again"


# retire


def retire(ctx: Context) -> list[str]:
    """Uninstalls the App with its own key (retiring, step 2), and forgets the
    installation on this machine. The App and its lines in the env file stay:
    it is deleted by hand, at `delete_link` (step 10). An installation gone by
    the time it is deleted is gone already. Returns what it removed."""
    live = AppLive(ctx)
    done = []
    found = live.find_installation()
    if found is not None:
        try:
            live.require_client().delete_installation(int(found["id"]))
            done.append(f"{live.slug}'s installation on {live.owner}")
        except HttpError as error:
            if error.status != 404:
                raise
    envfile.update(ctx.paths.env, {INSTALLATION_ID: None, REPOS: None})
    ctx.state.remove(NAME, INSTALLATION, live.name)
    (ctx.paths.cache / credential.CACHE).unlink(missing_ok=True)
    return done


def recorded(env: Mapping[str, str], state: State, name: str) -> tuple[Any, Any]:
    """The installation's ids that the env file and the state record, if any."""
    return env.get(INSTALLATION_ID), (state.get(NAME, INSTALLATION, name) or {}).get("id")


# helpers


def _admin(found: Json | None) -> bool:
    """Whether you are an admin of a repo; True for one that doesn't exist
    yet, which you would create, or whose rights GitHub doesn't show."""
    if found is None or not isinstance(found.get("permissions"), dict):
        return True
    return found["permissions"].get("admin") is True


def _short(repo: str) -> str:
    return repo.rsplit("/", 1)[-1]


def _same(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


def _and(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _duration(seconds: float) -> str:
    if seconds >= 60:
        minutes = round(seconds / 60)
        return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"
    return f"{seconds:g} seconds"
