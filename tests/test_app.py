"""The App provider, on the command line, against the fake GitHub and a
browser of the test's own: the manifest flow, the installation and what it
waits on, what stops it, retiring, and doctor's check of the App."""

import html
import http.client
import json
import re
import secrets
import shutil
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import pytest
from typer.testing import CliRunner, Result

from ai_factory.cli import app as cli
from ai_factory.doctor import checks
from ai_factory.doctor.checks import Doctor
from ai_factory.doctor.system import System
from ai_factory.errors import AifError
from ai_factory.identity.credential import APP_ID, APP_KEY, CACHE, INSTALLATION_ID, REPOS
from ai_factory.provision import app as gh_app
from ai_factory.provision import envfile
from ai_factory.provision.app import PERMISSIONS, AppProvider
from ai_factory.provision.context import Clients, Context, Provider
from ai_factory.provision.github import GitHubProvider
from ai_factory.provision.paths import Paths
from ai_factory.provision.run import Machine
from ai_factory.provision.state import State
from ai_factory.render.files import Tree, check
from ai_factory.spec.load import load
from ai_factory.spec.model import FactorySpec

from fakes.commands import Commands
from fakes.github import App, FakeGitHub, Installation, private_key
from omnigent_server import free_port

runner = CliRunner()

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme"
SHA = "0123456789abcdef0123456789abcdef01234567"
SOURCE = f"https://github.com/example-org/ai-factory@{SHA}"
SCOPES = ("repo", "read:org", "workflow")
A_FACTORY, A_MONOREPO = "acme/acme-factory", "acme/acme-monorepo"
BOTH = f"{A_FACTORY} and {A_MONOREPO}"
NAME = "acme-factory"
SETTINGS = f"https://github.com/organizations/acme/settings/apps/{NAME}"
APP_ROWS = [
    "app",
    f"  + github app    {NAME}        in the browser, as an owner of acme or an App manager",
    f"  + installation  {NAME}        on acme-factory and acme-monorepo only",
]


@dataclass
class Browser:
    """Your browser on the fake GitHub, as `login`. It follows aif's pages,
    and clicks Create on GitHub's page for the App, and Install on its
    install page, unless told not to."""

    github: FakeGitHub
    login: str = "alice"
    create: bool = True
    name: str | None = None
    """The App's name, if you change the manifest's on GitHub's page."""
    install: bool = True
    account: str | None = None
    """Where you install the App, if not where the page suggests."""
    selection: str = "selected"
    request: bool = False
    """Whether the organisation's owners must approve your installs."""
    later: float | None = None
    """Seconds after the install page opens that you click Install."""
    opened: list[str] = field(default_factory=list)
    """What aif opened."""
    pages: list[tuple[str, int]] = field(default_factory=list)
    """The flow's pages that loaded, by path, with their status."""
    clicks: list[threading.Timer] = field(default_factory=list)

    def __call__(self, url: str) -> None:
        self.opened.append(url)
        self._visit(url)

    def wait(self) -> None:
        for click in self.clicks:
            click.join()

    def _visit(self, url: str) -> None:
        if url.startswith("http://127.0.0.1:"):
            self._flow(url)
        elif url.startswith("https://github.com/apps/"):
            self._install_page(url)
        else:
            raise AssertionError(f"the browser can't show {url}")

    def _flow(self, url: str) -> None:
        body, location = self._get(url)
        if location is not None:
            self._visit(location)
            return
        form = re.search(r'<form method="post" action="([^"]*)">', body)
        value = re.search(r'name="manifest" value="([^"]*)"', body)
        if form is None or value is None:
            return
        action = urlsplit(html.unescape(form[1]))
        manifest = json.loads(html.unescape(value[1]))
        org = re.fullmatch(r"/organizations/([^/]+)/settings/apps/new", action.path)
        assert org is not None or action.path == "/settings/apps/new", action
        if not self.create:
            return
        code = secrets.token_hex(8)
        self.github.manifests[code] = (org[1] if org else self.login, self.name or manifest["name"])
        self.github.posted[code] = manifest
        state = parse_qs(action.query)["state"][0]
        self._flow(f"{manifest['redirect_url']}?{urlencode({'code': code, 'state': state})}")

    def _install_page(self, url: str) -> None:
        parts = urlsplit(url)
        slug = re.fullmatch(r"/apps/([^/]+)/installations/new/permissions", parts.path)
        assert slug is not None, url
        app = self.github.app_named(slug[1])
        assert app is not None
        query = parse_qs(parts.query)
        target = int(query["suggested_target_id"][0])
        suggested = next(a.login for a in self.github.accounts.values() if a.id == target)
        account = self.account or suggested
        ids = {int(i) for i in query.get("repository_ids[]", [])}
        repos = [r.data["full_name"] for r in self.github.repos.values() if r.data["id"] in ids]
        state = query.get("state", [""])[0]

        def click() -> None:
            params: dict[str, Any] = {"setup_action": "request", "state": state}
            if not self.request:
                installed = self.github.install(app.id, account, repos, selection=self.selection)
                params = {"installation_id": installed, "setup_action": "install", "state": state}
            if app.setup_url is not None:
                self._get(f"{app.setup_url}?{urlencode(params)}")

        if not self.install:
            return
        if self.later is None:
            click()
            return
        timer = threading.Timer(self.later, click)
        timer.daemon = True
        self.clicks.append(timer)
        timer.start()

    def _get(self, url: str) -> tuple[str, str | None]:
        """The page's body and where it redirects to."""
        parts = urlsplit(url)
        connection = http.client.HTTPConnection(parts.hostname or "", parts.port, timeout=10)
        try:
            target = parts.path or "/"
            connection.request("GET", f"{target}?{parts.query}" if parts.query else target)
            response = connection.getresponse()
            body = response.read().decode()
        except ConnectionRefusedError:
            self.pages.append((parts.path, 0))
            return "", None
        finally:
            connection.close()
        self.pages.append((parts.path, response.status))
        return body, response.getheader("Location")


@dataclass
class World:
    """acme's factory repo, a home, the fake GitHub and its bare repos, the
    commands aif runs, your browser, and the machine plan and apply run on."""

    root: Path
    home: Path
    github: FakeGitHub
    commands: Commands
    token: str
    browser: Browser
    port: int
    timeout: float = 2.0
    poll: float = 0.05
    hooks: list[Callable[[httpx.Request], httpx.Response | None]] = field(default_factory=list)
    """Run before the fake GitHub answers each request; one may answer it instead."""

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    @property
    def paths(self) -> Paths:
        return Paths("acme", self.home, "linux")

    def edit(self, old: str, new: str) -> None:
        text = self.spec.read_text()
        assert old in text, old
        self.spec.write_text(text.replace(old, new, 1))

    def login(self, login: str) -> None:
        """Act as another user, in aif and in the browser."""
        self.token = self.github.add_user(login, scopes=SCOPES)
        self.browser.login = login

    def handle(self, request: httpx.Request) -> httpx.Response:
        for hook in self.hooks:
            answer = hook(request)
            if answer is not None:
                return answer
        return self.github.handle(request)

    def clients(self, spec: FactorySpec, profile: str | None = None) -> Clients:
        return Clients(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=profile,
            transports={"github": httpx.MockTransport(self.handle)},
            github_token=lambda: self.token,
            run=self.commands,
            sleep=lambda _: None,
        )

    def machine(self) -> Machine:
        provider = AppProvider(
            browser=self.browser, timeout=self.timeout, poll=self.poll, port=self.port
        )
        providers: list[Provider] = [GitHubProvider(), provider]
        return Machine(self.home, "linux", providers, self.clients, dot=lambda: None)

    def aif(self, *args: str) -> Result:
        return runner.invoke(cli, [*args, "--spec", str(self.spec)], obj=self.machine())

    def plan(self, *args: str) -> Result:
        return self.aif("plan", *args)

    def apply(self, *args: str) -> Result:
        return self.aif("apply", "--yes", "--ai-factory-source", SOURCE, *args)

    def applied(self, *args: str) -> Result:
        """`apply`, which must succeed."""
        result = self.apply(*args)
        assert result.exit_code == 0, result.output
        return result

    def app_lines(self) -> list[str]:
        """The plan's App rows, and what they wait on; none when they are
        no-ops. The plan must succeed."""
        result = self.plan()
        assert result.exit_code == 0, result.output
        lines = result.stdout.splitlines()
        return lines[lines.index("app") :] if "app" in lines else []

    def loaded(self) -> tuple[FactorySpec, Tree]:
        loaded = load(self.spec)
        tree = check(loaded, self.root).tree
        assert loaded.spec is not None and tree is not None
        return loaded.spec, tree

    def context(self) -> Context:
        spec, tree = self.loaded()
        state = State.load(self.root, spec.factory.name)
        return Context(spec, self.root, tree, state, self.paths, self.clients(spec), echo=_ignore)

    def doctor(self) -> list[tuple[str, str, str | None]]:
        """doctor's App check: each finding's result, message and fix."""
        spec, tree = self.loaded()
        state = State.load(self.root, spec.factory.name)
        system = System(self.root, "alice", self.commands, lambda: None, lambda h, p: False)
        d = Doctor(spec, self.root, tree, state, self.paths, self.clients(spec), system)
        try:
            return [(f.status, f.message, f.fix) for f in checks.github_app(d)]
        except AifError as error:
            return [("fail", error.message, error.fix)]

    def env(self) -> dict[str, str]:
        return envfile.read(self.paths.env)

    def app(self) -> App:
        found = self.github.app_named(NAME)
        assert found is not None
        return found

    def installation(self) -> Installation:
        (found,) = [i for i in self.github.installations.values() if i.app_id == self.app().id]
        return found

    def recorded(self, kind: str) -> Any:
        state = State.load(self.root, "acme")
        return (state.get("app", kind, NAME) or {}).get("id")


def _ignore(line: str) -> None:
    pass


@pytest.fixture
def acme(tmp_path: Path) -> World:
    """acme's factory repo, before its first commit; alice owns acme."""
    root = tmp_path / "factory"
    root.mkdir()
    shutil.copy(ACME / "factory.yaml", root / "factory.yaml")
    shutil.copytree(ACME / "roles", root / "roles")
    github = FakeGitHub(git_root=tmp_path / "git")
    token = github.add_user("alice", scopes=SCOPES)
    github.add_org("acme", owners=("alice",))
    commands = Commands(tmp_path / "home", tmp_path / "git", token=token)
    return World(root, tmp_path / "home", github, commands, token, Browser(github), free_port())


@pytest.fixture
def repos(acme: World) -> World:
    """acme's repos, made, without the App."""
    result = acme.applied("--only", "github")
    assert "app:" not in result.stdout
    return acme


@pytest.fixture
def installed(acme: World) -> World:
    """acme's repos and its App, installed on them."""
    acme.applied()
    return acme


# the plan, and the first apply


def test_acmes_plan_has_the_app(acme: World) -> None:
    result = acme.plan()
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert lines[0] == "acme: 9 to create, 2 later (M4)"
    assert lines[lines.index("app") :] == APP_ROWS
    assert acme.browser.opened == []
    assert not acme.paths.config.exists()


def test_the_first_apply_makes_the_app_and_installs_it(acme: World) -> None:
    result = acme.applied()
    flow = f"http://127.0.0.1:{acme.port}"
    assert result.stdout.splitlines()[-5:] == [
        f"app: + github app {NAME}",
        f"Opening {flow} in your browser, to create {NAME} on GitHub. If it doesn't open, "
        "open it yourself.",
        f"app: + installation {NAME}",
        f"Waiting for {NAME}'s installation on {A_FACTORY} and {A_MONOREPO}.",
        "Applied 9 changes to acme.",
    ]

    # one page opened: the flow's, which went on to the install page
    assert acme.browser.opened == [flow]
    assert [status for _, status in acme.browser.pages] == [200, 302, 200]

    # the App, as the manifest made it
    app = acme.app()
    assert (app.owner, app.permissions, app.public) == ("acme", PERMISSIONS, False)
    assert app.setup_url == f"{flow}/installed"

    # its installation, on the two repos only
    installation = acme.installation()
    assert installation.account == "acme"
    assert installation.selection == "selected"
    assert sorted(installation.repos) == [A_FACTORY, A_MONOREPO]

    # this machine's lines, its key and the state
    paths = acme.paths
    assert acme.env() == {
        APP_ID: str(app.id),
        APP_KEY: str(paths.app_key),
        INSTALLATION_ID: str(installation.id),
        REPOS: f"{A_FACTORY},{A_MONOREPO}",
    }
    assert paths.env.stat().st_mode & 0o777 == 0o600
    assert paths.app_key.read_text() == app.key
    assert paths.app_key.stat().st_mode & 0o777 == 0o600
    assert paths.config.stat().st_mode & 0o777 == 0o700
    assert (acme.recorded("github app"), acme.recorded("installation")) == (
        app.id,
        installation.id,
    )
    assert acme.app_lines() == []
    assert acme.plan("--detailed-exitcode").exit_code == 0
    assert acme.browser.opened == [flow]


def test_the_manifest(acme: World) -> None:
    spec, _ = acme.loaded()
    manifest = gh_app.manifest(spec, "http://127.0.0.1:6912")
    assert manifest == {
        "name": NAME,
        "url": f"https://github.com/{A_FACTORY}",
        "description": "The GitHub identity of Acme AI Factory, made by aif apply",
        "hook_attributes": {"url": f"https://github.com/{A_FACTORY}", "active": False},
        "redirect_url": "http://127.0.0.1:6912/created",
        "setup_url": "http://127.0.0.1:6912/installed",
        "setup_on_update": True,
        "public": False,
        "default_events": [],
        "default_permissions": PERMISSIONS,
    }
    assert "administration" not in PERMISSIONS and "members" not in PERMISSIONS
    port = gh_app.flow_port("acme")
    assert port == gh_app.flow_port("acme") and 6900 <= port < 7000


def test_the_app_on_your_own_account(tmp_path: Path, acme: World) -> None:
    acme.edit("name: acme/acme-factory", "name: alice/acme-factory")
    acme.edit("name: acme/acme-monorepo", "name: alice/acme-monorepo")
    acme.edit("repo: acme/acme-monorepo", "repo: alice/acme-monorepo")
    lines = acme.app_lines()
    assert lines[1].endswith("in the browser")
    acme.applied()
    app = acme.app()
    assert app.owner == "alice"
    assert acme.installation().account == "alice"
    assert acme.app_lines() == []


# what stops the flow


def test_the_app_not_created_in_time(repos: World) -> None:
    repos.browser.create = False
    repos.timeout = 0.3
    result = repos.apply()
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"error: {NAME} wasn't created on GitHub within 0.3 seconds",
        "  fix: run aif apply again, and create the App on the GitHub page it opens; if GitHub "
        "says the name is taken, name another in identity.github.app",
    ]
    assert repos.github.apps == {}
    assert not repos.paths.env.exists()
    assert repos.recorded("github app") is None

    # the flow's server is gone; the next apply serves it on the same port
    repos.browser.create = True
    repos.applied()
    assert repos.installation().selection == "selected"


def test_the_flows_pages() -> None:
    browser = Browser(FakeGitHub())
    flow = gh_app.Flow(0)
    codes: list[str] = []

    def created(code: str) -> int:
        codes.append(code)
        return 7

    try:
        get = browser._get
        assert get(f"{flow.url}/") == (gh_app.PAGE.format(body="<p>Not found.</p>"), None)
        flow.form = "<form></form>"
        assert get(f"{flow.url}/")[0] == gh_app.PAGE.format(body="<form></form>")

        # a code needs the flow's state
        flow.created = created
        assert "isn't from aif apply" in get(f"{flow.url}/created?code=abc&state=other")[0]
        assert get(f"{flow.url}/created?state={flow.state}")[0] == get(f"{flow.url}/created")[0]
        assert codes == [] and flow.events.empty()

        # it is traded once, however often the page loads
        made = f"{flow.url}/created?code=abc&state={flow.state}"
        assert "The App is made" in get(made)[0]
        flow.install = "https://github.com/apps/acme-factory/installations/new"
        assert get(made)[1] == flow.install
        assert codes == ["abc"]
        assert flow.events.get_nowait() == gh_app.Event("created", app_id=7)
        assert flow.events.empty()

        # once made, its first page goes on to the install page
        assert get(f"{flow.url}/")[1] == flow.install
        get(f"{flow.url}/installed?installation_id=12&setup_action=install")
        assert flow.events.get_nowait() == gh_app.Event(
            "installed", installation_id=12, setup_action="install"
        )
        get(f"{flow.url}/elsewhere")
        statuses = [status for _, status in browser.pages]
        assert statuses == [404, 200, 400, 400, 400, 200, 302, 302, 200, 404]
    finally:
        flow.close()


def test_github_makes_an_app_by_another_name(repos: World) -> None:
    """GitHub's page lets you change the App's name, as when its own is taken."""
    repos.browser.name = "acme-factory-2"
    result = repos.apply()
    assert result.exit_code == 1
    advanced = "https://github.com/organizations/acme/settings/apps/acme-factory-2/advanced"
    assert result.stderr.splitlines() == [
        f"error: GitHub made the App acme-factory-2 on acme, not {NAME} on acme",
        f"  fix: delete acme-factory-2 at {advanced}, and run aif apply again",
    ]
    assert not repos.paths.env.exists() and not repos.paths.app_key.exists()
    assert ("/created", 500) in repos.browser.pages


def test_an_app_by_the_name_elsewhere(repos: World) -> None:
    repos.github.add_org("other", owners=("carol",))
    app_id, _ = repos.github.add_app(NAME, "other")
    repos.github.apps[app_id].public = True
    result = repos.plan()
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"error: there is already a GitHub App named {NAME}, owned by other",
        "  fix: name another in identity.github.app",
    ]


def test_an_app_this_machine_has_no_key_for(installed: World) -> None:
    key = installed.paths.app_key
    key.unlink()
    result = installed.plan()
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        f"error: {NAME} exists, but its private key isn't on this machine, at {key}",
        f"  fix: generate a private key at {SETTINGS} and save it as {key}, or delete {NAME} "
        f"at {SETTINGS}/advanced so that aif apply makes it again",
    ]

    # another machine's, or an old key
    key.write_text(private_key())
    result = installed.plan()
    assert result.exit_code == 1
    assert result.stderr.splitlines()[0] == f"error: GitHub refused {NAME}'s private key at {key}"

    # with the env file gone too, the state's id is tried
    key.write_text(installed.app().key)
    installed.paths.env.unlink()
    assert installed.app_lines() == [
        "app",
        f"  ~ github app    {NAME}   record its id on this machine",
        f"  ~ installation  {NAME}   record its id on this machine",
    ]
    installed.applied()
    assert installed.env()[INSTALLATION_ID] == str(installed.installation().id)


def test_this_machines_app_isnt_the_specs(installed: World) -> None:
    installed.edit("app: acme-factory", "app: acme-bot")
    result = installed.plan()
    assert result.exit_code == 1
    assert result.stderr.splitlines()[-2:] == [
        f"error: this machine's App for acme is {NAME}, not acme-bot",
        f"  fix: set identity.github.app back to {NAME}, or delete {NAME} at "
        f"{SETTINGS}/advanced so that aif apply makes acme-bot",
    ]


def test_an_owner_you_cant_create_the_app_on(acme: World) -> None:
    """The GitHub provider stops first, when you can't create the repos
    either; but the repos may be there already."""
    acme.github.add_org("someone", owners=("dave",))
    acme.github.add_user("erin")
    for owner, message in (
        ("someone", "you (alice) aren't a member of someone, so you can't create its App"),
        ("erin", "erin is another user's account: only they can create the factory's App there"),
        ("nobody", "there is no GitHub account nobody to own the factory's App"),
    ):
        acme.spec.write_text((ACME / "factory.yaml").read_text().replace("acme/", f"{owner}/"))
        found = gh_app.cannot_create(gh_app.AppLive(acme.context()))
        assert found is not None and found.message == message


# the installation


def test_installed_on_all_the_repos(repos: World) -> None:
    repos.browser.selection = "all"
    result = repos.apply()
    assert result.exit_code == 3, result.output
    installation = repos.installation()
    link = f"https://github.com/organizations/acme/settings/installations/{installation.id}"
    assert result.stdout.splitlines()[-4:] == [
        "",
        f"Waiting on someone else for installation {NAME}: set {NAME}'s repository access to "
        f"only {BOTH}",
        f"  {link}",
        "Run aif apply again once they are done.",
    ]
    assert repos.recorded("installation") == installation.id
    assert INSTALLATION_ID not in repos.env()
    assert repos.app_lines() == [
        "app",
        f"  ! installation  {NAME}   on all of acme's repos (below)",
        "",
        "Waiting on someone else:",
        f"  installation {NAME}: set {NAME}'s repository access to only {BOTH}",
        f"    {link}",
    ]
    assert repos.doctor() == [
        (
            "fail",
            f"{NAME} is installed on all of acme's repos, not only {BOTH}",
            f"ask an owner of acme to set {NAME}'s repository access to only {BOTH}: {link}",
        ),
    ]

    # you set it to the two repos, in the browser
    installation.selection = "selected"
    installation.repos = [A_FACTORY, A_MONOREPO]
    assert repos.app_lines() == ["app", f"  ~ installation  {NAME}   record its id on this machine"]
    repos.applied()
    assert repos.env()[INSTALLATION_ID] == str(installation.id)


def test_installed_on_another_repo_too(installed: World) -> None:
    installed.github.add_repo("acme/elsewhere")
    installation = installed.installation()
    installation.repos.append("acme/elsewhere")
    lines = installed.app_lines()
    assert lines[1] == f"  ! installation  {NAME}   not on only the two repos (below)"
    ((status, message, _),) = installed.doctor()
    assert (status, message) == (
        "fail",
        f"{NAME} is installed on {A_FACTORY}, {A_MONOREPO} and acme/elsewhere, not only {BOTH}",
    )


def test_a_suspended_installation(installed: World) -> None:
    installed.installation().suspended = True
    link = "https://github.com/organizations/acme/settings/installations/"
    lines = installed.app_lines()
    assert lines[1] == f"  ! installation  {NAME}   suspended (below)"
    assert lines[-2:] == [
        f"  installation {NAME}: unsuspend {NAME}'s installation",
        f"    {link}{installed.installation().id}",
    ]
    result = installed.apply()
    assert result.exit_code == 3


def test_permissions_the_app_lacks(installed: World) -> None:
    app = installed.app()
    app.permissions["contents"] = "read"
    del app.permissions["workflows"]
    del app.permissions["actions"]
    lines = installed.app_lines()
    assert lines[1] == f"  ! github app    {NAME}   lacks permissions aif needs (below)"
    assert lines[-2:] == [
        f"  github app {NAME}: give {NAME} write access to contents and workflows, and read "
        "access to actions",
        f"    {SETTINGS}/permissions",
    ]

    # given them, each installation has to accept them
    app.permissions = dict(PERMISSIONS)
    installed.installation().permissions["workflows"] = "read"
    lines = installed.app_lines()
    assert lines[1] == f"  ! installation  {NAME}   new permissions to accept (below)"
    assert lines[-2] == f"  installation {NAME}: accept {NAME}'s new permissions"


def test_the_app_made_but_not_installed(repos: World) -> None:
    repos.browser.install = False
    repos.timeout = 0.3
    result = repos.apply()
    assert result.exit_code == 1
    error = result.stderr.splitlines()
    assert error[0] == f"error: {NAME} wasn't installed on acme within 0.3 seconds"
    assert error[1].startswith(f"  fix: install it on {BOTH} only, at https://github.com/apps/")
    assert repos.env().keys() == {APP_ID, APP_KEY}
    assert repos.recorded("github app") == repos.app().id
    assert repos.app_lines() == [
        "app",
        f"  + installation  {NAME}   on acme-factory and acme-monorepo only",
    ]

    # the next apply opens the install page itself, and hears from it
    repos.browser.install = True
    repos.browser.later = 0.2
    repos.timeout, repos.poll = 5, 60
    result = repos.applied()
    repos.browser.wait()
    link = repos.browser.opened[-1]
    assert link.startswith(f"https://github.com/apps/{NAME}/installations/new/permissions?")
    query = parse_qs(urlsplit(link).query)
    factory, monorepo = (repos.github.repos[r].data["id"] for r in (A_FACTORY, A_MONOREPO))
    assert query["repository_ids[]"] == [str(factory), str(monorepo)]
    assert query["suggested_target_id"] == [str(repos.github.accounts["acme"].id)]
    opening = (
        f"Opening {NAME}'s install page in your browser, with {A_FACTORY} and {A_MONOREPO} "
        f"picked. If it doesn't open, open it yourself: {link}"
    )
    assert opening in result.stdout.splitlines()
    assert ("/installed", 200) in repos.browser.pages
    assert repos.env()[INSTALLATION_ID] == str(repos.installation().id)


def test_someone_else_installs_the_app(repos: World) -> None:
    """Found by polling with the App's key: their browser isn't yours."""
    repos.browser.install = False
    polls: list[httpx.Request] = []

    def theirs(request: httpx.Request) -> None:
        if request.url.path == "/app/installations":
            polls.append(request)
            if len(polls) == 3:
                repos.github.install(repos.app().id, "acme", [A_FACTORY, A_MONOREPO])
        return None

    repos.hooks.append(theirs)
    repos.applied()
    assert len(polls) >= 3
    assert repos.env()[INSTALLATION_ID] == str(repos.installation().id)


def test_installed_on_another_account(repos: World) -> None:
    repos.browser.account = "alice"
    repos.timeout = 0.5
    result = repos.apply()
    assert result.exit_code == 1
    assert result.stderr.splitlines()[0] == (
        f"warning: {NAME} was installed on alice, not acme; still waiting for its installation "
        "on acme"
    )


def test_a_request_to_install(repos: World) -> None:
    """An organisation may let only its owners install Apps: then GitHub
    sends your install to them, as a request."""
    repos.github.accounts["acme"].members["bob"] = "member"
    for repo in (A_FACTORY, A_MONOREPO):
        repos.github.repos[repo].collaborators["bob"] = "admin"
    repos.login("bob")
    repos.browser.request = True
    result = repos.apply()
    assert result.exit_code == 3, result.output
    assert result.stdout.splitlines()[-3:-1] == [
        f"Waiting on someone else for installation {NAME}: ask an owner of acme to approve your "
        f"request to install {NAME} on {BOTH}",
        "  https://github.com/organizations/acme/settings/installations",
    ]
    assert ("/installed", 200) in repos.browser.pages


def test_a_member_who_cant_install(repos: World) -> None:
    repos.github.accounts["acme"].members["bob"] = "member"
    repos.login("bob")
    lines = repos.app_lines()
    assert lines[2] == (
        f"  ! installation  {NAME}   needs an owner of acme, or an admin of both repos (below)"
    )
    result = repos.apply()
    assert result.exit_code == 3, result.output
    out = result.stdout.splitlines()
    assert out[-3] == (
        f"Waiting on someone else for installation {NAME}: ask an owner of acme, or an admin of "
        f"both repos, to install {NAME} on {BOTH} only"
    )
    assert out[-2].startswith(f"  https://github.com/apps/{NAME}/installations/new/permissions?")
    assert ("/created", 200) in repos.browser.pages
    assert len(repos.browser.opened) == 1

    # an owner installs it from the link
    repos.github.install(repos.app().id, "acme", [A_FACTORY, A_MONOREPO])
    repos.applied()
    assert repos.env()[INSTALLATION_ID] == str(repos.installation().id)


# doctor


def test_doctor_checks_the_app_once_applied(acme: World) -> None:
    assert acme.doctor() == []
    acme.applied()
    assert acme.doctor() == [
        ("pass", f"{NAME} is installed on {BOTH} only, and mints their tokens", None),
    ]


def test_doctor_without_the_apps_key(installed: World) -> None:
    key = installed.paths.app_key
    key.unlink()
    assert installed.doctor() == [
        (
            "fail",
            f"{NAME}'s private key isn't on this machine, at {key}",
            f"generate a private key in {NAME}'s settings on GitHub, and save it as {key}",
        )
    ]
    key.write_text(private_key())
    assert installed.doctor() == [
        (
            "fail",
            f"GitHub refused {NAME}'s private key at {key}, or the App is gone",
            "run aif plan, which says what to do",
        )
    ]


def test_doctor_on_an_app_gone_wrong(installed: World) -> None:
    env = installed.paths.env
    envfile.update(env, {INSTALLATION_ID: "1"})
    assert installed.doctor() == [
        ("fail", f"this machine doesn't record {NAME}'s installation on {BOTH}", "run aif apply"),
    ]
    envfile.update(env, {INSTALLATION_ID: str(installed.installation().id)})
    installed.installation().suspended = True
    ((status, message, fix),) = installed.doctor()
    assert (status, message) == ("fail", f"{NAME}'s installation on acme is suspended")
    assert fix is not None and fix.startswith(
        f"ask an owner of acme to unsuspend {NAME}'s installation: https://github.com/"
    )
    del installed.github.installations[installed.installation().id]
    assert installed.doctor() == [("fail", f"{NAME} isn't installed on acme", "run aif apply")]
    envfile.update(env, {APP_ID: "x"})
    assert installed.doctor() == [
        (
            "fail",
            f"{env} has an App id that isn't a number",
            f"delete {APP_ID} from it, and run aif apply",
        )
    ]


def test_doctor_when_minting_by_name_fails(installed: World) -> None:
    def refuse(request: httpx.Request) -> httpx.Response | None:
        if request.url.path.endswith("/access_tokens") and b"repositories" in request.content:
            return httpx.Response(422, json={"message": "There is at least one repository"})
        return None

    installed.hooks.append(refuse)
    ((status, message, fix),) = installed.doctor()
    assert status == "fail"
    assert message.startswith(f"{NAME} can't mint a token for {BOTH}: it returned 422")
    assert fix == "run aif plan, which says what to do"


# retiring


def test_retire_uninstalls_the_app(installed: World) -> None:
    app = installed.app()
    installed.paths.cache.mkdir(parents=True, exist_ok=True)
    (installed.paths.cache / CACHE).write_text("{}")
    ctx = installed.context()
    assert gh_app.retire(ctx) == [f"{NAME}'s installation on acme"]
    ctx.state.save()
    assert installed.github.installations == {}
    assert installed.env() == {APP_ID: str(app.id), APP_KEY: str(installed.paths.app_key)}
    assert installed.recorded("installation") is None
    assert not (installed.paths.cache / CACHE).exists()
    assert gh_app.retire(installed.context()) == []
    assert installed.app_lines()[1] == (
        f"  + installation  {NAME}   on acme-factory and acme-monorepo only"
    )
