"""aif plan and aif apply end to end, every provider in order, against the
fakes, with real git and a browser of the test's own: the golden plans, the
first apply and a second that changes nothing, the waits on someone else and
the re-run, --prune, and two factories beside your own things on the same
services."""

import copy
import dataclasses
import json
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from ai_factory.cli import app as cli
from ai_factory.clients.omnigent import Omnigent, bundle_archive
from ai_factory.doctor.system import System
from ai_factory.provision import host as fh
from ai_factory.provision.app import AppProvider
from ai_factory.provision.context import Clients, Provider
from ai_factory.provision.databricks import DatabricksProvider
from ai_factory.provision.github import GitHubProvider
from ai_factory.provision.host import HostProvider
from ai_factory.provision.model import PROVIDERS
from ai_factory.provision.omnigent import OmnigentProvider
from ai_factory.provision.paths import Paths
from ai_factory.provision.run import Machine
from ai_factory.provision.state import FILE
from ai_factory.spec.model import FactorySpec

from fakes.browser import Browser
from fakes.commands import Commands, Unit, databricks_file, plaintext, token_cache
from fakes.databricks import FakeDatabricks, rule_set_name
from fakes.github import FakeGitHub
from fakes.omnigent import SERVER, FakeOmnigent
from omnigent_server import free_port

runner = CliRunner()

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme"
VALID = ROOT / "tests" / "fixtures" / "specs" / "valid"
GOLDEN = ROOT / "tests" / "golden" / "plans"
M1_PLAN = ROOT / "docs" / "design" / "m1-plan.md"
SHA = "0123456789abcdef0123456789abcdef01234567"
SOURCE = f"https://github.com/example-org/ai-factory@{SHA}"
SCOPES = ("repo", "read:org", "workflow")
TOOLS = ("tmux", "git", "gh", "databricks", "claude", "codex")
PHASES = ("Plan", "Build", "Review", "Operations")
PLANS = ((), *(("--only", name) for name in PROVIDERS), ("--json",))
"""The plans in each golden transcript, from nothing and once applied."""
APPLIED = re.compile(rf"^({'|'.join(PROVIDERS)}): [+~-] ")
"""A line of `apply`'s as it makes a change."""

Thing = tuple[str, str]
"""Something on the fakes or this machine, by its kind and id."""


@dataclass(frozen=True)
class Sample:
    """A sample spec, and what the fakes need for it."""

    spec: Path
    factory: str
    repos: tuple[str, str]
    """The factory repo and the monorepo."""
    prefix: str
    """The projects' prefix."""
    adopts: bool = False
    """Whether it adopts its monorepo, which GitHub has before the first apply."""
    roles: Path | None = None
    """Its overlays and custom prompts."""

    @property
    def org(self) -> str:
        return self.repos[0].split("/")[0]


SAMPLES = {
    "acme": Sample(
        ACME / "factory.yaml",
        "acme",
        ("acme/acme-factory", "acme/acme-monorepo"),
        "Acme",
        roles=ACME / "roles",
    ),
    "solo": Sample(
        VALID / "owner.yaml", "solo", ("dana/solo-factory", "dana/solo-app"), "solo", adopts=True
    ),
}
"""acme creates its monorepo and mints as its principal; solo adopts one, and
mints as you."""


@dataclass
class Login:
    """`databricks auth login` on your terminal, as the CLI does it: it writes
    the profile to the `DATABRICKS_CONFIG_FILE` it is given, and keeps the
    tokens in the token cache under `HOME`."""

    calls: list[list[str]] = field(default_factory=list)

    def __call__(self, args: Sequence[str], env: Mapping[str, str]) -> int:
        self.calls.append(list(args))
        profile = args[list(args).index("--profile") + 1]
        host = args[list(args).index("--host") + 1]
        parser = databricks_file(env)
        if not parser.has_section("DEFAULT"):
            parser.add_section("DEFAULT")
        parser[profile] = {"host": host, "auth_type": "databricks-cli"}
        path = Path(env["DATABRICKS_CONFIG_FILE"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w") as out:
            parser.write(out)
        if not plaintext(env, parser):
            return 1
        token_cache(env).parent.mkdir(parents=True, exist_ok=True)
        token_cache(env).write_text('{"version": 1, "tokens": {}}\n')
        return 0


@dataclass
class Factory:
    """A sample's factory repo, before its first commit."""

    sample: Sample
    root: Path

    @property
    def name(self) -> str:
        return self.sample.factory

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    def drop(self, role: str) -> None:
        """Take a role out of the spec, with its automations."""
        lines = self.spec.read_text().splitlines(keepends=True)
        kept = [line for line in lines if not re.match(rf"  {role}:\s+\{{", line)]
        assert len(kept) < len(lines), role
        self.spec.write_text("".join(kept))

    def state(self) -> dict[str, Any]:
        path = self.root / FILE
        return json.loads(path.read_text())["resources"] if path.exists() else {}


@dataclass
class World:
    """One Mac with your tools on its PATH and your logins, the fake GitHub
    with its bare repos, one fake workspace and Omnigent server, the commands
    aif runs, whose service manager connects a factory's host as its unit
    starts, and your browser."""

    tmp: Path
    github: FakeGitHub
    databricks: FakeDatabricks
    omnigent: FakeOmnigent
    commands: Commands
    browser: Browser
    github_token: str
    databricks_token: str
    port: int
    factories: dict[str, Factory] = field(default_factory=dict)
    login: Login = field(default_factory=Login)
    platform: str = "darwin"
    timeout: float = 2.0
    poll: float = 0.05

    def __post_init__(self) -> None:
        self.commands.on_start = self._started
        self.tools.mkdir(exist_ok=True)
        for tool in TOOLS:
            (self.tools / tool).write_text("#!/bin/sh\nexit 0\n")
            (self.tools / tool).chmod(0o755)

    @property
    def home(self) -> Path:
        return self.tmp / "home"

    @property
    def tools(self) -> Path:
        return self.tmp / "tools"

    def add(self, name: str) -> Factory:
        """A sample's factory repo, and its account on GitHub, an org you own.
        The workspace is the sample's: the fake answers for any host."""
        sample = SAMPLES[name]
        root = self.tmp / f"{name}-factory"
        root.mkdir()
        shutil.copy(sample.spec, root / "factory.yaml")
        if sample.roles is not None:
            shutil.copytree(sample.roles, root / "roles")
        if sample.org not in self.github.accounts:
            self.github.add_org(sample.org, owners=("alice",))
        if sample.adopts:
            self.github.add_repo(sample.repos[1], files={"README.md": "# the monorepo\n"})
        factory = Factory(sample, root)
        self.factories[name] = factory
        return factory

    def as_github_user(self, login: str) -> None:
        """Be another user on GitHub, in `gh` and in the browser."""
        self.github_token = self.github.add_user(login, scopes=SCOPES)
        self.commands.token = self.github_token
        self.browser.login = login

    def paths(self, factory: Factory) -> Paths:
        return self.paths_of(factory.name)

    def paths_of(self, name: str) -> Paths:
        return Paths(name, self.home, self.platform)

    def _started(self, label: str) -> None:
        """The host signs in as its config names it."""
        (factory,) = [f for f in self.factories.values() if self.paths(f).unit_name == label]
        config = fh.load_config(self.paths(factory))
        host_id = fh.config_host_id(config)
        if config is not None and host_id is not None:
            self.omnigent.connect(config["host"]["name"], host_id)

    def which(self, name: str) -> str | None:
        return shutil.which(name, path=str(self.tools))

    def clients(self, spec: FactorySpec, profile: str | None = None) -> Clients:
        return Clients(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=profile,
            transports={
                "github": self.github.transport,
                "databricks": self.databricks.transport,
                "omnigent": self.omnigent.transport,
            },
            github_token=lambda: self.github_token,
            databricks_token=lambda: self.databricks_token,
            run=self.commands,
            sleep=lambda _: None,
        )

    def providers(self) -> list[Provider]:
        return [
            GitHubProvider(),
            AppProvider(browser=self.browser, timeout=self.timeout, poll=self.poll, port=self.port),
            DatabricksProvider(),
            HostProvider(login=self.login, which=self.which, timeout=self.timeout, poll=self.poll),
            OmnigentProvider(),
        ]

    def machine(self) -> Machine:
        system = System(self.tmp, "alice", self.commands)
        return Machine(
            self.home, self.platform, self.providers(), self.clients, system, lambda: None
        )

    def aif(self, factory: Factory, *args: str) -> Result:
        return runner.invoke(cli, [*args, "--spec", str(factory.spec)], obj=self.machine())

    def plan(self, factory: Factory, *args: str) -> Result:
        return self.aif(factory, "plan", *args)

    def apply(self, factory: Factory, *args: str) -> Result:
        return self.aif(factory, "apply", "--yes", "--ai-factory-source", SOURCE, *args)

    def applied(self, factory: Factory, *args: str) -> Result:
        """`apply`, which must succeed."""
        result = self.apply(factory, *args)
        assert result.exit_code == 0, result.output
        return result


@pytest.fixture
def world(tmp_path: Path) -> World:
    """An empty GitHub, workspace and Omnigent server. On GitHub you are
    alice, who owns the orgs; in the workspace too, as an admin."""
    github = FakeGitHub(git_root=tmp_path / "git")
    github_token = github.add_user("alice", scopes=SCOPES)
    databricks = FakeDatabricks()
    databricks_token = databricks.add_user("alice", admin=True)
    commands = Commands(
        tmp_path / "git-home",
        tmp_path / "git",
        token=github_token,
        databricks_token=databricks_token,
    )
    return World(
        tmp_path,
        github,
        databricks,
        FakeOmnigent(),
        commands,
        Browser(github),
        github_token,
        databricks_token,
        free_port(),
    )


def _ran(result: Result) -> list[str]:
    """The changes `apply` made, in order."""
    return [line for line in result.stdout.splitlines() if APPLIED.match(line)]


def _things(world: World) -> dict[Thing, Any]:
    """Everything on the fakes and on this machine that a factory might
    touch, by kind and id: copies, to compare later."""
    found: dict[Thing, Any] = {}
    github = world.github
    for key, repo in github.repos.items():
        found["repo", key] = (dataclasses.asdict(repo), github.git(key, "show-ref"))
    for app in github.apps.values():
        found["app", str(app.id)] = dataclasses.asdict(app)
    for installation in github.installations.values():
        found["installation", str(installation.id)] = dataclasses.asdict(installation)
    databricks = world.databricks
    for principal in databricks.principals.values():
        rules = databricks.rule_sets.get(rule_set_name(principal.application_id))
        found["principal", principal.id] = (dataclasses.asdict(principal), rules)
    state = world.omnigent.state
    for host in state.hosts:
        found["host", host["host_id"]] = host
    for agent_id, agent in state.agents.items():
        found["agent", agent_id] = dataclasses.asdict(agent)
    for kind, items in (("project", state.projects), ("task", state.tasks)):
        for item_id, item in items.items():
            found[kind, item_id] = item
    for session_id, session in state.sessions.items():
        found["session", session_id] = session
    for label, unit in world.commands.units.items():
        found["unit", label] = dataclasses.asdict(unit)
    for top in (world.home, *(f.root for f in world.factories.values())):
        for path in top.rglob("*"):
            if path.is_file():
                found["file", str(path)] = path.read_bytes()
    return copy.deepcopy(found)


def _owned(world: World, factory: Factory, *snapshots: dict[Thing, Any]) -> set[Thing]:
    """The factory's own things, by its state: its repos, App and
    installation, principal, host, agents, projects and automations, the
    sessions of its agents, its unit, and its files."""
    state = factory.state()
    owned: set[Thing] = set()
    records = {
        ("github", "repo"): "repo",
        ("app", "github app"): "app",
        ("app", "installation"): "installation",
        ("databricks", "principal"): "principal",
        ("host", "host"): "host",
        ("omnigent", "agent"): "agent",
        ("omnigent", "project"): "project",
        ("omnigent", "automation"): "task",
    }
    for (provider, kind), thing in records.items():
        for name, record in state.get(provider, {}).get(kind, {}).items():
            owned.add((thing, name.lower() if thing == "repo" else str(record["id"])))
    agents = {thing_id for kind, thing_id in owned if kind == "agent"}
    for snapshot in snapshots:
        for (kind, thing_id), value in snapshot.items():
            if kind == "session" and value["agent_id"] in agents:
                owned.add((kind, thing_id))
    paths = world.paths(factory)
    owned.add(("unit", paths.unit_name))
    mine = (*paths.private_dirs(), paths.unit, factory.root)
    for snapshot in snapshots:
        for kind, path in snapshot:
            if kind == "file" and any(Path(path).is_relative_to(top) for top in mine):
                owned.add((kind, path))
    return owned


def _applied_alone(world: World, factory: Factory, *args: str) -> Result:
    """`apply`, which must succeed and touch nothing but the factory's own."""
    before, starts = _things(world), len(world.commands.starts)
    owned_before = _owned(world, factory, before)
    result = world.applied(factory, *args)
    after = _things(world)
    owned = owned_before | _owned(world, factory, before, after)
    others = (before.keys() | after.keys()) - owned
    touched = sorted(thing for thing in others if before.get(thing) != after.get(thing))
    assert touched == []
    assert set(world.commands.starts[starts:]) <= {world.paths(factory).unit_name}
    return result


def _transcript(world: World, factory: Factory) -> str:
    """The plans from nothing, `apply`, then the plans once applied: what
    each prints."""
    out: list[str] = []

    def run(command: str, result: Result) -> None:
        assert result.exit_code == 0, result.output
        out.append(f"$ aif {command}\n{result.stdout}")

    def plans() -> None:
        for args in PLANS:
            run(" ".join(("plan", *args)), world.plan(factory, *args))

    plans()
    run("apply --yes", world.apply(factory))
    plans()
    return "\n".join(out).replace(f"127.0.0.1:{world.port}", "127.0.0.1:<port>")


# the plans


@pytest.mark.parametrize("name", SAMPLES)
def test_the_golden_plans(world: World, name: str, update_golden: bool) -> None:
    text = _transcript(world, world.add(name))
    golden = GOLDEN / f"{name}.txt"
    if update_golden:
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(text, encoding="utf-8", newline="\n")
    assert golden.read_text(encoding="utf-8") == text, (
        f"{golden} is stale; run pytest --update-golden"
    )


def test_the_m1_plans_sample(world: World) -> None:
    """The M1 plan's sample is acme's plan on a Mac, from nothing, as a
    workspace user who isn't an admin."""
    found = re.search(
        r"`aif plan` for the acme example, from nothing, as a workspace user who isn't\s+"
        r"an admin:\n\n```\n(.*?)```\n",
        M1_PLAN.read_text(encoding="utf-8"),
        re.DOTALL,
    )
    assert found is not None
    world.databricks.users["alice"].admin = False
    result = world.plan(world.add("acme"))
    assert result.exit_code == 0, result.output
    assert result.stdout == found[1]


# the first apply, and the second


@pytest.mark.parametrize("name", SAMPLES)
def test_the_first_apply_makes_everything(world: World, name: str) -> None:
    factory = world.add(name)
    sample = factory.sample
    result = world.applied(factory)
    ran = _ran(result)
    assert list(dict.fromkeys(line.split(":")[0] for line in ran)) == list(PROVIDERS)
    assert result.stdout.splitlines()[-1] == f"Applied {len(ran)} changes to {name}."
    state = factory.state()

    # the App, installed on exactly the two repos
    app = world.github.app_named(f"{name}-factory")
    assert app is not None
    (installation,) = [i for i in world.github.installations.values() if i.app_id == app.id]
    assert (installation.selection, installation.suspended) == ("selected", False)
    assert sorted(installation.repos) == sorted(repo.lower() for repo in sample.repos)

    # the principal, with its secret
    (principal,) = world.databricks.principals.values()
    assert (principal.display_name, principal.entitlements) == (
        f"{name}-factory",
        ["workspace-consume"],
    )
    assert list(principal.secrets) == [state["databricks"]["secret"][f"{name}-factory"]["id"]]

    # the factory host, connected under launchd
    paths = world.paths(factory)
    host_id = state["host"]["host"][name]["id"]
    assert world.omnigent.state.hosts == [
        {"host_id": host_id, "name": name, "owner": "local", "status": "online"}
    ]
    assert paths.unit.name == f"ai-factory-{name}-host.plist"
    assert world.commands.unit(paths.unit_name) == Unit(loaded=True, running=True)

    # the agents, the four projects, and every automation, paused
    omnigent = world.omnigent.state
    assert sorted(a.data["name"] for a in omnigent.agents.values()) == sorted(
        state["omnigent"]["agent"]
    )
    assert sorted(p["name"] for p in omnigent.projects.values()) == sorted(
        f"{sample.prefix} · {phase}" for phase in PHASES
    )
    assert omnigent.tasks and {t["state"] for t in omnigent.tasks.values()} == {"paused"}


@pytest.mark.parametrize("name", SAMPLES)
def test_a_second_apply_changes_nothing(world: World, name: str) -> None:
    factory = world.add(name)
    world.applied(factory)
    assert world.plan(factory, "--detailed-exitcode").exit_code == 0
    before, starts = _things(world), list(world.commands.starts)
    result = world.applied(factory)
    assert result.stdout.splitlines()[-1] == "Nothing to do."
    assert world.commands.starts == starts
    after = _things(world)
    assert sorted(t for t in before.keys() | after.keys() if before.get(t) != after.get(t)) == []


# what waits on someone else


@dataclass(frozen=True)
class Wait:
    """A step of acme's first apply that stops for someone else: what stops
    it, what they then do, and what `apply` says."""

    stop: Callable[[World], None]
    done: Callable[[World], None]
    code: int
    says: list[str]
    """The end of what it says: stdout's when it waits, stderr's when it fails."""
    resumes: str
    """The re-run's first change."""


def _bob(world: World) -> None:
    """You are bob on GitHub, a member of acme. You make the repos, so you
    are an admin of both."""
    world.github.accounts["acme"].members["bob"] = "member"
    world.as_github_user("bob")


def _not_an_app_manager(world: World) -> None:
    """GitHub's page doesn't let you create the App, and the flow's wait runs out."""
    _bob(world)
    world.browser.create = False
    world.timeout = 0.3


def _made_an_app_manager(world: World) -> None:
    world.browser.create = True
    world.timeout = 2.0


def _a_request_to_install(world: World) -> None:
    """acme lets only its owners install Apps, so GitHub sends your install
    to them, as a request."""
    _bob(world)
    world.browser.request = True


def _approved(world: World) -> None:
    app = world.github.app_named("acme-factory")
    assert app is not None
    world.github.install(app.id, "acme", list(SAMPLES["acme"].repos))


def _not_an_admin(world: World) -> None:
    world.databricks.users["alice"].admin = False


def _made_for_you(world: World) -> None:
    world.databricks.manage(world.databricks.add_principal("acme-factory"), "alice")


def _made_for_someone_else(world: World) -> None:
    _not_an_admin(world)
    world.databricks.add_principal("acme-factory")


def _made_its_manager(world: World) -> None:
    (principal,) = world.databricks.principals.values()
    world.databricks.manage(principal, "alice")


SERVICE_PRINCIPALS = (
    "https://acme.cloud.databricks.com/settings/workspace/identity-and-access/service-principals"
)
WAITS = {
    "app": Wait(
        _not_an_app_manager,
        _made_an_app_manager,
        1,
        [
            "error: acme-factory wasn't created on GitHub within 0.3 seconds",
            "  fix: run aif apply again, and create the App on the GitHub page it opens; if GitHub "
            "says the name is taken, name another in identity.github.app; if GitHub doesn't let "
            "you create it, ask an owner of acme to make you an App manager at "
            "https://github.com/organizations/acme/settings/apps",
        ],
        "app: + github app acme-factory",
    ),
    "installation": Wait(
        _a_request_to_install,
        _approved,
        3,
        [
            "Waiting on someone else for installation acme-factory: ask an owner of acme to "
            "approve your request to install acme-factory on acme/acme-factory and "
            "acme/acme-monorepo",
            "  https://github.com/organizations/acme/settings/installations",
            "Run aif apply again once they are done.",
        ],
        "app: ~ installation acme-factory",
    ),
    "principal": Wait(
        _not_an_admin,
        _made_for_you,
        3,
        [
            "Waiting on someone else for principal acme-factory: ask a workspace admin to create "
            "the service principal acme-factory, with the workspace-consume entitlement, and to "
            "make you its manager",
            f"  {SERVICE_PRINCIPALS}",
            "Run aif apply again once they are done.",
        ],
        "databricks: + secret acme-factory",
    ),
    "secret": Wait(
        _made_for_someone_else,
        _made_its_manager,
        3,
        [
            "Waiting on someone else for secret acme-factory: ask a workspace admin, or a manager "
            "of the service principal acme-factory, to make you its manager",
            f"  {SERVICE_PRINCIPALS}",
            "Run aif apply again once they are done.",
        ],
        "databricks: + secret acme-factory",
    ),
}


@pytest.mark.parametrize("wait", WAITS.values(), ids=WAITS)
def test_a_step_that_waits_on_someone_else(world: World, wait: Wait) -> None:
    acme = world.add("acme")
    wait.stop(world)
    first = world.apply(acme)
    assert first.exit_code == wait.code, first.output
    said = (first.stdout if wait.code == 3 else first.stderr).splitlines()
    assert said[-len(wait.says) :] == wait.says

    # once they are done, the re-run carries on from there
    wait.done(world)
    again = world.applied(acme)
    assert _ran(again)[0] == wait.resumes
    assert set(_ran(first)) & set(_ran(again)) <= {wait.resumes}
    assert not any(line.startswith("github:") for line in _ran(again))
    assert (len(world.github.apps), len(world.databricks.principals)) == (1, 1)
    assert world.plan(acme, "--detailed-exitcode").exit_code == 0


# --prune


def test_prune_deletes_only_what_the_spec_dropped(world: World) -> None:
    acme = world.add("acme")
    world.applied(acme)
    janitor = {
        ("agent", acme.state()["omnigent"]["agent"]["acme-janitor"]["id"]),
        ("task", acme.state()["omnigent"]["automation"]["acme:janitor"]["id"]),
    }
    acme.drop("janitor")
    plan = world.plan(acme, "--detailed-exitcode")
    assert plan.exit_code == 0, plan.output
    assert plan.stdout.splitlines()[0] == "acme: 3 to delete with --prune, 6 later (M4)"

    # nothing is deleted without --prune
    before = _things(world)
    result = world.applied(acme)
    assert result.stdout.splitlines()[-1] == "Nothing to do."
    after = _things(world)
    assert sorted(t for t in before.keys() | after.keys() if before.get(t) != after.get(t)) == []

    result = world.applied(acme, "--prune")
    assert _ran(result) == [
        "github: - labels acme/acme-monorepo",
        "omnigent: - automation acme:janitor",
        "omnigent: - agent acme-janitor",
    ]
    after = _things(world)
    assert before.keys() - after.keys() == janitor
    changed = {t for t in after if t[0] != "file" and before.get(t) != after.get(t)}
    assert changed == {("repo", "acme/acme-monorepo")}
    labels = world.github.repos["acme/acme-monorepo"].labels
    assert len(labels) == 34 and "role:janitor" not in {label["name"] for label in labels.values()}
    assert world.plan(acme, "--detailed-exitcode").exit_code == 0


# two factories, and your own things


def _yours(world: World) -> set[Thing]:
    """Your own things on the same services, some named like acme's: a repo
    and an App in acme's org, a principal, a host, agents, a project, an
    automation and sessions; and on this machine, your Databricks profiles
    and another factory's registration."""
    files = {
        world.home / ".databrickscfg": "[DEFAULT]\nhost = https://acme.cloud.databricks.com\n",
        world.paths_of("acme-notes").registration: "{}\n",
    }
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    github = world.github
    github.add_repo("acme/website", files={"index.html": "<h1>Acme</h1>\n"})
    app_id, _ = github.add_app("acme-ci", "acme")
    installation = github.install(app_id, "acme", ["acme/website"])
    principal = world.databricks.add_principal("acme-etl")
    world.databricks.manage(principal, "alice")
    server = Omnigent(SERVER, transport=world.omnigent.transport)
    laptop = world.omnigent.add_host("laptop")
    notes = server.upload_agent(bundle_archive({"config.yaml": "name: acme-notes\n"}))["id"]
    helper = server.upload_agent(bundle_archive({"config.yaml": "name: helper\n"}))["id"]
    project = server.create_project("Acme · Notes")["id"]
    task = server.create_scheduled_task(
        {
            "name": "acme:nightly",
            "prompt": "Tidy my notes.",
            "rrule": "FREQ=DAILY",
            "agent_id": notes,
        }
    )["id"]
    sessions = (
        world.omnigent.add_session("notes", agent_id=notes, project_id=project, host_id=laptop),
        world.omnigent.add_session("help", agent_id=helper),
    )
    return {
        ("repo", "acme/website"),
        ("app", str(app_id)),
        ("installation", str(installation)),
        ("principal", principal.id),
        ("host", laptop),
        ("agent", notes),
        ("agent", helper),
        ("project", project),
        ("task", task),
        *(("session", session) for session in sessions),
        *(("file", str(path)) for path in files),
    }


def test_two_factories_and_your_own_things(world: World) -> None:
    """Neither factory's apply, nor its --prune, touches the other's things,
    or yours."""
    acme, solo = world.add("acme"), world.add("solo")
    yours = _yours(world)
    _applied_alone(world, acme)

    # a chat of yours in acme's Plan, with an agent of your own
    state = world.omnigent.state
    (plan,) = [p["id"] for p in state.projects.values() if p["name"] == "Acme · Plan"]
    (helper,) = [i for i, a in state.agents.items() if a.data["name"] == "helper"]
    yours.add(("session", world.omnigent.add_session("mine", agent_id=helper, project_id=plan)))
    kept = {thing: value for thing, value in _things(world).items() if thing in yours}
    assert kept.keys() == yours

    _applied_alone(world, solo)
    for factory in (acme, solo):
        factory.drop("janitor")
        _applied_alone(world, factory, "--prune")
    for factory in (acme, solo):
        assert world.plan(factory, "--detailed-exitcode").exit_code == 0
    last = _things(world)
    assert {thing: last.get(thing) for thing in yours} == kept
