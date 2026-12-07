"""aif plan, aif apply and aif retire end to end, every provider in order,
against the fakes, with real git and a browser of the test's own: the golden
plans, the first apply and a second that changes nothing, the waits on
someone else and the re-run, --prune, retire with its plans, its drain and
its re-run, and two factories beside your own things on the same services."""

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
from ai_factory.errors import AifError
from ai_factory.provision import envfile, retire
from ai_factory.provision import host as fh
from ai_factory.provision.app import AppProvider
from ai_factory.provision.brain import BrainProvider
from ai_factory.provision.context import Clients, Provider
from ai_factory.provision.databricks import DatabricksProvider
from ai_factory.provision.github import GitHubProvider
from ai_factory.provision.host import HostProvider
from ai_factory.provision.model import PROVIDERS
from ai_factory.provision.omnigent import OmnigentProvider
from ai_factory.provision.paths import Paths
from ai_factory.provision.run import Machine
from ai_factory.provision.state import FILE
from ai_factory.spec.load import load
from ai_factory.spec.model import FactorySpec

from fakes.brain import FakeBrain, Listener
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
M2_PLAN = ROOT / "docs" / "design" / "m2-plan.md"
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
    """`databricks auth login` on your terminal, as the CLI does it: it copies
    the `DATABRICKS_CONFIG_FILE` it is given to `<file>.bak`, if it has
    anything in it, then writes the profile to it, and keeps the tokens in the
    token cache under `HOME`."""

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
        if path.exists() and path.stat().st_size:
            path.with_name(path.name + ".bak").write_bytes(path.read_bytes())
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
    sleeps: list[float] = field(default_factory=list)
    """What aif slept, in seconds: the clients' sleeps, which return at once."""
    brains: dict[str, Listener] = field(default_factory=dict)
    """The Brains that have answered, by `host:port`."""
    squatters: dict[str, Listener] = field(default_factory=dict)
    """What else listens, by `host:port`."""
    brain: FakeBrain = field(init=False)

    def __post_init__(self) -> None:
        self.brain = FakeBrain(self.brain_listener)
        self.commands.on_start = self._started
        self.commands.on_stop = self._stopped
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

    def brain_listener(self, where: str) -> Listener | None:
        """A factory's Brain answers on its `brain.listen` while its unit runs."""
        for factory in self.factories.values():
            paths = self.paths(factory)
            unit = self.commands.units.get(paths.brain_unit_name)
            if unit is None or not unit.running:
                continue
            listen = load(factory.spec).spec
            if listen is not None and listen.brain.listen == where:
                return self.brains.setdefault(where, Listener(factory.name, paths.venv))
        return self.squatters.get(where)

    def _started(self, label: str) -> None:
        """The host signs in as its config names it."""
        found = [f for f in self.factories.values() if self.paths(f).unit_name == label]
        if not found:
            return
        (factory,) = found
        config = fh.load_config(self.paths(factory))
        host_id = fh.config_host_id(config)
        if config is not None and host_id is not None:
            self.omnigent.connect(config["host"]["name"], host_id)

    def _stopped(self, label: str) -> None:
        """The host goes offline."""
        found = [f for f in self.factories.values() if self.paths(f).unit_name == label]
        if not found:
            return
        (factory,) = found
        config = fh.load_config(self.paths(factory))
        host_id = fh.config_host_id(config)
        if config is not None and host_id is not None:
            self.omnigent.connect(config["host"]["name"], host_id, online=False)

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
                "brain": self.brain.transport,
            },
            github_token=lambda: self.github_token,
            databricks_token=lambda: self.databricks_token,
            run=self.commands,
            sleep=self.sleeps.append,
        )

    def providers(self) -> list[Provider]:
        return [
            GitHubProvider(),
            AppProvider(browser=self.browser, timeout=self.timeout, poll=self.poll, port=self.port),
            DatabricksProvider(),
            HostProvider(login=self.login, which=self.which, timeout=self.timeout, poll=self.poll),
            OmnigentProvider(),
            BrainProvider(timeout=self.timeout, poll=self.poll),
        ]

    def machine(self) -> Machine:
        system = System(self.tmp, "alice", self.commands)
        return Machine(
            self.home,
            self.platform,
            self.providers(),
            self.clients,
            system,
            lambda: None,
            {"brain": self.brain.transport},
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
    owned |= {("unit", paths.unit_name), ("unit", paths.brain_unit_name)}
    mine = (*paths.private_dirs(), paths.unit, paths.brain_unit, factory.root)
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
    paths = world.paths(factory)
    assert set(world.commands.starts[starts:]) <= {paths.unit_name, paths.brain_unit_name}
    return result


def _retired_alone(world: World, factory: Factory) -> set[Thing]:
    """`retire --list --write`, then `--apply` with the default plan, which
    must succeed and touch nothing but the factory's own, but for your
    sessions in its projects, which it unfiles. Returns those."""
    before, starts = _things(world), len(world.commands.starts)
    owned = _owned(world, factory, before)
    _listed(world, factory)
    _retired(world, factory)
    after = _things(world)
    owned |= _owned(world, factory, after)
    touched = _changed(before, after) - owned
    unfiled = {
        thing
        for thing in touched
        if thing[0] == "session"
        and thing in before.keys() & after.keys()
        and before[thing]["project_id"] is not None
        and after[thing] == {**before[thing], "project_id": None}
    }
    assert sorted(touched - unfiled) == []
    assert world.commands.starts[starts:] == []
    return unfiled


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


def test_the_m2_plans_sample(world: World) -> None:
    """The M2 plan's sample is acme's plan on a Mac, from nothing, as a
    workspace user who isn't an admin."""
    found = re.search(
        r"`aif plan` for the acme example, from nothing, as a workspace user who isn't\s+"
        r"an admin:\n\n```\n(.*?)```\n",
        M2_PLAN.read_text(encoding="utf-8"),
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

    # the Brain, on the applied spec, under launchd
    assert paths.brain_unit.name == f"ai-factory-{name}.plist"
    assert world.commands.unit(paths.brain_unit_name) == Unit(loaded=True, running=True)
    assert paths.brain_spec.read_bytes() == factory.spec.read_bytes()
    assert state["brain"]["service"][paths.brain_unit_name]["listen"] == "127.0.0.1:6790"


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
    assert plan.exit_code == 2, plan.output
    first = "acme: 1 to update, 3 to delete with --prune, 7 later (M4)"
    assert plan.stdout.splitlines()[0] == first

    # nothing is deleted without --prune: the Brain reloads the applied spec
    before = _things(world)
    result = world.applied(acme)
    assert _ran(result) == ["brain: ~ service ai-factory-acme"]
    assert world.brain.reloads == ["127.0.0.1:6790"]
    after = _things(world)
    brain = world.paths(acme).brain_spec.parent
    changed = {t for t in before.keys() | after.keys() if before.get(t) != after.get(t)}
    assert changed and all(Path(path).is_relative_to(brain) for _, path in changed)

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


# the Brain


def _brain_rows(result: Result) -> list[str]:
    lines = result.stdout.splitlines()
    return lines[lines.index("brain") + 1 :] if "brain" in lines else []


def test_aif_status_and_list_ask_the_brain(world: World) -> None:
    acme = world.add("acme")
    world.applied(acme)
    status = world.aif(acme, "status")
    assert status.exit_code == 0, status.output
    lines = status.stdout.splitlines()
    assert lines[0] == "acme: idle: no ready items"
    assert "  spend         not measured until M4" in lines
    assert "  brain         http://127.0.0.1:6790" in lines
    said = json.loads(world.aif(acme, "status", "--json").stdout)
    assert (said["factory"], said["status"]) == ("acme", "idle")

    listed = runner.invoke(cli, ["list"], obj=world.machine())
    assert listed.exit_code == 0, listed.output
    (row,) = listed.stdout.splitlines()
    assert row.split() == [
        "acme",
        f"{acme.root}",
        "http://127.0.0.1:6790",
        "idle:",
        "no",
        "ready",
        "items",
    ]

    # a Brain that doesn't answer is down, and status fails
    world.commands.unit(world.paths(acme).brain_unit_name).running = False
    (row,) = json.loads(runner.invoke(cli, ["list", "--json"], obj=world.machine()).stdout)
    assert row["status"] == "down"
    assert row["reason"].startswith("the Brain can't be reached: ")
    failed = world.aif(acme, "status")
    assert failed.exit_code == 1
    assert failed.stderr.startswith(
        "error: acme's Brain at http://127.0.0.1:6790 can't be reached: "
    )
    by_name = runner.invoke(cli, ["status", "--factory", "nope"], obj=world.machine())
    assert by_name.exit_code == 1
    assert by_name.stderr.startswith("error: nope isn't registered on this machine")


def test_a_stopped_brain_is_started_and_a_moved_one_restarted(world: World) -> None:
    acme = world.add("acme")
    world.applied(acme)
    label = world.paths(acme).brain_unit_name
    world.commands.unit(label).running = False
    assert _brain_rows(world.plan(acme))[0].split(None, 3)[3] == "starts the Brain"
    starts = len(world.commands.starts)
    world.applied(acme)
    assert world.commands.starts[starts:] == [label]

    text = acme.spec.read_text()
    acme.spec.write_text(text.replace("listen: 127.0.0.1:6790", "listen: 127.0.0.1:6795"))
    row = _brain_rows(world.plan(acme))[0]
    assert row.split(None, 3)[3] == "the applied spec, brain.listen; restarts the Brain"
    starts = len(world.commands.starts)
    world.applied(acme)
    assert world.commands.starts[starts:] == [label]
    assert world.plan(acme, "--detailed-exitcode").exit_code == 0


def test_the_brains_port_must_be_its_own(world: World) -> None:
    acme, solo = world.add("acme"), world.add("solo")
    world.applied(acme)
    failed = world.plan(solo)
    assert failed.exit_code == 1
    assert "error: acme's Brain has port 6790 already (http://127.0.0.1:6790)" in failed.stderr

    world.squatters["127.0.0.1:6791"] = Listener(None)
    with solo.spec.open("a") as spec:
        spec.write("brain:\n  listen: 127.0.0.1:6791\n")
    failed = world.plan(solo)
    assert failed.exit_code == 1
    assert "error: something else listens on 127.0.0.1:6791, not solo's Brain" in failed.stderr
    world.squatters["127.0.0.1:6791"] = Listener("acme")
    assert world.plan(solo).exit_code == 1
    del world.squatters["127.0.0.1:6791"]
    world.applied(solo)


def test_apply_waits_for_the_brains_health(world: World) -> None:
    acme = world.add("acme")
    world.brains["127.0.0.1:6790"] = Listener("acme", world.paths(acme).venv, healthy=False)
    failed = world.apply(acme)
    assert failed.exit_code == 1
    assert "error: the Brain didn't answer /healthz with 200 within 2 seconds" in failed.stderr
    world.brains["127.0.0.1:6790"].healthy = True
    world.applied(acme)


def test_the_brain_under_systemd(world: World) -> None:
    world.platform = "linux"
    acme = world.add("acme")
    world.applied(acme)
    paths = world.paths(acme)
    assert paths.brain_unit.name == "ai-factory-acme.service"
    unit = paths.brain_unit.read_text()
    assert "Description=ai-factory: acme's Brain\n" in unit
    assert "brain serve --factory acme" in unit
    assert world.commands.unit(paths.brain_unit_name) == Unit(loaded=True, running=True)
    assert world.plan(acme, "--detailed-exitcode").exit_code == 0

    _listed(world, acme)
    done = _carried_out(_retired(world, acme))
    machine = done[done.index("7. machine") + 1 : done.index("8. github")]
    assert machine[:2] == [
        "  the Brain's systemd unit, ~/.config/systemd/user/ai-factory-acme.service",
        "  ~/.config/ai-factory/acme/brain",
    ]
    assert world.commands.unit(paths.brain_unit_name) == Unit(loaded=False, running=False)
    assert not paths.brain_unit.exists() and not paths.brain_spec.exists()


# retire

STEP_HEADS = [f"{retire.NUMBERS[step]}. {step}" for step in retire.STEPS]


def _retire(world: World, factory: Factory, *args: str, typed: str | None = None) -> Result:
    return runner.invoke(
        cli, ["retire", *args, "--spec", str(factory.spec)], obj=world.machine(), input=typed
    )


def _listed(world: World, factory: Factory, *args: str) -> Result:
    """`retire --list --write`, which must succeed."""
    result = _retire(world, factory, "--list", "--write", *args)
    assert result.exit_code == 0, result.output
    return result


def _retired(world: World, factory: Factory) -> Result:
    """`retire --apply`, which must succeed."""
    result = _retire(world, factory, "--apply", "--confirm", factory.name)
    assert result.exit_code == 0, result.output
    return result


def _carried_out(result: Result) -> list[str]:
    """What `retire --apply` printed once it was asked: after the plan."""
    return result.stdout.split("\n1. stop\n", 1)[1].splitlines()


def _heads(lines: list[str]) -> list[str]:
    return [line for line in lines if re.match(r"\d+\. ", line)]


def _edit_plan(factory: Factory, old: str, new: str) -> None:
    path = factory.root / retire.PLAN
    text = path.read_text()
    assert text.count(old) == 1, old
    path.write_text(text.replace(old, new))


def _changed(before: dict[Thing, Any], after: dict[Thing, Any]) -> set[Thing]:
    return {
        thing for thing in before.keys() | after.keys() if before.get(thing) != after.get(thing)
    }


def _files(world: World, factory: Factory, *names: Path) -> set[Thing]:
    return {("file", str(factory.root / name)) for name in names}


def test_the_default_retire_plan_is_m1_plans() -> None:
    section = M1_PLAN.read_text().split("## The retire plan\n", 1)[1]
    block = section.split("```yaml\n", 1)[1].split("```", 1)[0]
    loaded = load(ACME / "factory.yaml").spec
    assert loaded is not None
    assert retire.default_plan(loaded, in_org=True) == block

    # --keep identities: what the paragraph after it says
    kept = retire.parse(retire.default_plan(loaded, in_org=True, identities=True), loaded)
    assert {step: entry.text() for step, entry in kept.steps.items()} == {
        "installation": "keep",
        "principals": "keep",
        "omnigent": "delete",
        "machine": "delete, but keep app_key, databricks_file, host_config and owner_login",
        "github": "delete",
        "repos": "keep",
        "app": "keep",
    }
    assert f"keep: [{', '.join(retire.MACHINE_KEEPS)}]}}" in section


def test_retire_list_writes_only_the_inventory_and_the_plan(world: World) -> None:
    solo = world.add("solo")
    world.applied(solo)
    tracker = world.github.repos["dana/solo-app"]
    for title, labels in (
        ("one", ["factory:building", "bug"]),
        ("two", ["Factory:Building"]),
        ("three", ["factory:in-review"]),
        ("yours", ["bug"]),
        ("unlabelled", []),
    ):
        number = world.github.add_issue("dana/solo-app", title)
        tracker.issues[number - 1]["labels"] = [{"name": name} for name in labels]
    state = solo.state()
    (principal,) = world.databricks.principals.values()

    before = _things(world)
    listed = _retire(world, solo, "--list")
    assert listed.exit_code == 0, listed.output
    assert _changed(before, _things(world)) == _files(world, solo, retire.INVENTORY)
    lines = listed.stdout.splitlines()
    assert lines[0] == "solo: something to remove in 7 of 7 steps; open work: 3 issues and 1 PR"
    assert _heads(lines) == STEP_HEADS
    (agents,) = [line for line in lines if line.startswith("  agents ")]
    assert agents.endswith(" more"), "no open sessions, so nothing to archive"
    assert lines[-6:] == [
        "Open work:",
        "  issues        dana/solo-app                            2 factory:building, "
        "1 factory:in-review",
        "  pulls         dana/solo-app                            #1",
        "  notices, questions and release gates: later (M2)",
        "",
        "Wrote .aif/retire/inventory.json.",
    ]
    inventory = json.loads((solo.root / retire.INVENTORY).read_text())
    assert inventory["ids"] == {
        "host": state["host"]["host"]["solo"]["id"],
        "principal": principal.id,
    }
    assert [step["step"] for step in inventory["steps"]] == list(retire.STEPS)
    assert all(step["rows"] for step in inventory["steps"])
    work = inventory["open_work"]
    assert [(i["title"], i["state"]) for i in work["issues"]] == [
        ("three", "in-review"),
        ("two", "building"),
        ("one", "building"),
    ]
    assert [(p["repo"], p["number"]) for p in work["pulls"]] == [("dana/solo-app", 1)]
    assert work["later"] == retire.LATER

    # --write adds the default plan
    before = _things(world)
    listed = _listed(world, solo)
    assert _changed(before, _things(world)) == _files(world, solo, retire.PLAN)
    assert listed.stdout.splitlines()[-2:] == [
        "Wrote .aif/retire/inventory.json, and .aif/retire.yaml, whose plan is the default.",
        "Edit .aif/retire.yaml if need be, then run aif retire --apply.",
    ]
    loaded = load(solo.spec).spec
    assert loaded is not None
    assert (solo.root / retire.PLAN).read_text() == retire.default_plan(loaded, in_org=True)


@pytest.mark.parametrize("name", SAMPLES)
def test_retire_takes_the_factory_down_to_what_stays(world: World, name: str) -> None:
    factory = world.add(name)
    sample = factory.sample
    world.applied(factory)
    state = factory.state()
    host_id = state["host"]["host"][name]["id"]
    (principal,) = world.databricks.principals.values()
    app = world.github.app_named(f"{name}-factory")
    assert app is not None
    _listed(world, factory)
    owned = _owned(world, factory, _things(world))
    starts = len(world.commands.starts)

    result = _retired(world, factory)
    shown = result.stdout.split("\n\n", 2)[1].splitlines()
    assert _heads(shown) == [
        "1. stop: pause the automations, then wait up to 10 minutes for the sessions",
        "2. installation: delete",
        "3. principals: delete",
        "6. omnigent: delete",
        "7. machine: delete",
        "8. github: delete",
        "9. repos: keep",
        f"10. app: by hand (an owner of the {sample.org} organisation)",
    ]
    done = _carried_out(result)
    assert _heads(done) == [*STEP_HEADS[:-2], "9. repos: kept", "10. app: by hand (below)"]
    assert f"  AIF_MCP_TOKEN and AIF_CONTROL_TOKEN, from ~/.config/ai-factory/{name}/env" in done
    # solo's login left the CLI's copy of its databrickscfg
    backup = f"  ~/.config/ai-factory/{name}/databrickscfg.bak"
    assert (backup in done) == sample.adopts
    factory_repo, monorepo = sample.repos
    assert done[done.index("By hand:") :] == [
        "By hand:",
        f"  10. app: delete the App {name}-factory (an owner of the {sample.org} organisation)",
        f"     https://github.com/organizations/{sample.org}/settings/apps/{name}-factory/advanced",
        "",
        "What stays:",
        f"  - the host {name} on the Omnigent server, offline, id {host_id}: Omnigent 0.24 can't "
        "delete one",
        f"  - the App {name}-factory, until step 10 is done by hand",
        f"  - the principal {name}-factory in the account, where the workspace shares its "
        "identities with it: an account admin deletes it with databricks account "
        f"service-principals delete {principal.id}",
        "  - the issues, PRs, comments and commits the App's bot made, in "
        f"{factory_repo} and {monorepo}",
        "  - the factory's spend record, in system.ai_gateway.usage",
        "  - what the plan keeps: repos (step 9)",
    ]

    # what stays of the factory's: its repos, its App, and its host, offline
    after = _things(world)
    left = {(kind, thing_id) for kind, thing_id in owned & after.keys() if kind != "file"}
    assert {kind for kind, _ in left} == {"repo", "app", "host", "unit"}
    assert after["host", host_id]["status"] == "offline"
    for label in (world.paths(factory).unit_name, world.paths(factory).brain_unit_name):
        assert world.commands.unit(label) == Unit(loaded=False, running=False)
    assert world.commands.starts[starts:] == []
    assert [path for path in world.home.rglob("*") if path.is_file()] == []
    assert not any(i.app_id == app.id for i in world.github.installations.values())
    for full_name in sample.repos:
        repo = world.github.repos[full_name.lower()]
        assert repo.rulesets == {} and repo.pinned == [] and not repo.data.get("archived")
    tracker = world.github.repos[monorepo.lower()]
    assert not any(label.startswith(("factory:", "role:")) for label in tracker.labels)
    assert {issue["state"] for issue in tracker.issues if "control" in issue["title"]} == {"closed"}
    kept = {("github", "repo"), ("app", "github app")}
    if sample.adopts:
        kept.add(("github", "pull request"))
    assert {(p, k) for p, kinds in factory.state().items() for k in kinds} == kept

    # a re-run finds nothing more to do
    again = _carried_out(_retired(world, factory))
    assert again[:2] == ["  nothing running", "2. installation"]
    idle = ("  nothing running", "  nothing to remove")
    assert all(line in idle for line in again[: again.index("9. repos: kept")] if line[0] == " ")


KEEPS: dict[retire.Step, Callable[[World, Factory], bool]] = {
    "installation": lambda world, factory: bool(world.github.installations),
    "principals": lambda world, factory: any(
        p.secrets for p in world.databricks.principals.values()
    ),
    "omnigent": lambda world, factory: bool(
        world.omnigent.state.agents and world.omnigent.state.projects and world.omnigent.state.tasks
    ),
    "machine": lambda world, factory: (
        world.commands.unit(world.paths(factory).unit_name).running
        and world.paths(factory).registration.exists()
    ),
    "github": lambda world, factory: bool(
        world.github.repos["acme/acme-monorepo"].labels
        and world.github.repos["acme/acme-factory"].rulesets
        and world.github.repos["acme/acme-monorepo"].pinned
    ),
}
"""Whether what each step removes is still there."""


@pytest.mark.parametrize("step", KEEPS)
def test_retire_keeps_what_its_plan_keeps(world: World, step: retire.Step) -> None:
    acme = world.add("acme")
    world.applied(acme)
    _listed(world, acme)
    _edit_plan(acme, f"  {step}: delete ", f"  {step}: keep   ")
    done = _carried_out(_retired(world, acme))
    assert f"{retire.NUMBERS[step]}. {step}: kept" in done
    for other, there in KEEPS.items():
        assert there(world, acme) == (other == step), other
    assert any(line.startswith("  - what the plan keeps: ") and step in line for line in done)


@pytest.mark.parametrize("name", SAMPLES)
def test_retire_can_keep_the_identities_so_apply_brings_it_back(world: World, name: str) -> None:
    factory = world.add(name)
    world.applied(factory)
    host_id = factory.state()["host"]["host"][name]["id"]
    (principal,) = world.databricks.principals.values()
    secrets = dict(principal.secrets)
    listed = _listed(world, factory, "--keep", "identities")
    assert listed.stdout.splitlines()[-2].endswith("whose plan keeps the identities.")
    done = _carried_out(_retired(world, factory))
    assert _heads(done) == [
        "2. installation: kept",
        "3. principals: kept",
        "6. omnigent",
        "7. machine",
        "8. github",
        "9. repos: kept",
        "10. app: kept",
    ]
    assert done[-2:] == [
        "  - what the plan keeps: installation (step 2), principals (step 3), repos (step 9) "
        "and app (step 10)",
        "  - on this machine, what the plan keeps: app_key, databricks_file, host_config and "
        "owner_login",
    ]
    assert world.omnigent.state.hosts == [
        {"host_id": host_id, "name": name, "owner": "local", "status": "offline"}
    ]
    paths = world.paths(factory)
    kept = {
        paths.app_key,
        paths.env,
        paths.databricks_file,
        paths.omnigent_config / "config.yaml",
    }
    if factory.sample.adopts:
        # your login's tokens, and the CLI's copy of the file from before it
        kept |= {paths.factory_home / ".databricks" / "token-cache.json", paths.databricks_backup}
    assert {path for path in world.home.rglob("*") if path.is_file()} == kept
    assert set(envfile.read(paths.env)) <= set(retire.APP_LINES)

    # apply brings it back with no admin, org owner or browser step, as the same host
    world.databricks.users["alice"].admin = False
    world.browser.create = world.browser.install = False
    opened, logins = list(world.browser.opened), len(world.login.calls)
    assert logins == (1 if factory.sample.adopts else 0)
    world.applied(factory)
    assert (world.browser.opened, len(world.login.calls)) == (opened, logins)
    assert world.omnigent.state.hosts == [
        {"host_id": host_id, "name": name, "owner": "local", "status": "online"}
    ]
    assert (len(world.github.apps), len(world.github.installations)) == (1, 1)
    assert world.databricks.principals == {principal.id: principal}
    assert principal.secrets == secrets
    assert world.plan(factory, "--detailed-exitcode").exit_code == 0


def test_retire_carries_on_after_a_stop(world: World) -> None:
    acme = world.add("acme")
    world.applied(acme)
    _listed(world, acme)
    _edit_plan(
        acme,
        "    factory: keep\n    monorepo: keep\n",
        "    factory: delete\n    monorepo: archive\n",
    )

    # your gh login can't delete repos
    first = _retire(world, acme, "--apply", "--confirm", "acme")
    assert first.exit_code == 3, first.output
    assert first.stdout.splitlines()[-3:] == [
        "",
        "Stopped at step 9, repos: run gh auth refresh -s delete_repo, so your gh login can "
        "delete repos",
        "Run aif retire --apply again once that is done.",
    ]
    assert _heads(_carried_out(first)) == STEP_HEADS[:-1]
    assert "acme/acme-factory" in world.github.repos
    assert not world.github.repos["acme/acme-monorepo"].data.get("archived")

    # once it can, the re-run carries on from there
    world.github_token = world.github.add_user("alice", scopes=(*SCOPES, "delete_repo"))
    again = _carried_out(_retired(world, acme))
    assert again[: again.index("9. repos")] == [
        "  nothing running",
        *(line for head in STEP_HEADS[:5] for line in (head, "  nothing to remove")),
    ]
    assert again[again.index("9. repos") : again.index("10. app: by hand (below)")] == [
        "9. repos",
        "  acme/acme-factory, deleted",
        "  acme/acme-monorepo, archived",
    ]
    assert sorted(world.github.repos) == ["acme/acme-monorepo"]
    assert world.github.repos["acme/acme-monorepo"].data["archived"] is True
    assert set(acme.state()["github"]["repo"]) == {"acme/acme-monorepo"}
    assert (
        "  - the issues, PRs, comments and commits the App's bot made, in acme/acme-monorepo"
        in again
    )


@pytest.mark.parametrize("forever", [False, True], ids=["finish", "interrupted"])
def test_retire_stops_the_factory_first(world: World, forever: bool) -> None:
    acme = world.add("acme")
    world.applied(acme)
    fake, records = world.omnigent, acme.state()["omnigent"]
    (tick,) = [t for t in fake.state.tasks.values() if t["name"] == "acme:tick"]
    tick["state"] = "active"
    chat = fake.add_session("a chat", agent_id=records["agent"]["acme-intake"]["id"])
    build = fake.add_session("a build", agent_id=records["agent"]["acme-builder"]["id"])
    server = Omnigent(SERVER, transport=fake.transport)
    helper = server.upload_agent(bundle_archive({"config.yaml": "name: helper\n"}))["id"]
    yours = fake.add_session("yours", agent_id=helper)
    for session in (chat, yours):
        fake.run_session(session)
    listed = _listed(world, acme)
    assert listed.stdout.splitlines()[0].endswith("open work: 1 running session")
    assert "  session       a chat" in listed.stdout
    assert "acme-intake, running" in listed.stdout

    # each list of sessions is a look: the inventory's, then the drain's. The
    # build finishes after the drain's first wait, the chat after its second;
    # or both run until they are interrupted
    fake.run_session(chat, None if forever else 3)
    fake.run_session(build, None if forever else 2)
    sleeps = len(world.sleeps)
    done = _carried_out(_retired(world, acme))
    assert done[: done.index("2. installation")] == [
        "  1 automation, paused",
        "  waiting up to 10 minutes for 2 sessions to finish their turns:",
        "    acme-intake: a chat",
        "    acme-builder: a build",
        "  2 sessions still running, interrupted" if forever else "  all finished",
    ]
    assert world.sleeps[sleeps:].count(retire.DRAIN_POLL) == (60 if forever else 2)
    assert fake.interrupts == ([chat, build] if forever else [])
    assert fake.state.sessions[yours]["status"] == "running"
    assert tick["state"] == "paused" or tick["id"] not in fake.state.tasks


def test_retire_asks_for_the_factorys_name(world: World) -> None:
    acme = world.add("acme")
    world.applied(acme)
    _listed(world, acme)
    before = _things(world)
    for args, typed, says in (
        ((), "acne\n", "Cancelled: acne isn't acme, so nothing changed."),
        ((), "\n", "Cancelled: nothing changed."),
        (("--confirm", "acne"), None, "Cancelled: acne isn't acme, so nothing changed."),
    ):
        result = _retire(world, acme, "--apply", *args, typed=typed)
        assert result.exit_code == 1, result.output
        assert result.stdout.splitlines()[-1].endswith(says)
    assert _changed(before, _things(world)) <= _files(world, acme, retire.INVENTORY)
    asked = _retire(world, acme, "--apply", typed="acme\n")
    assert asked.exit_code == 0, asked.output
    assert "Type acme to retire it: " in asked.stdout
    assert world.databricks.principals == {}


REFUSALS = {
    "another factory": (
        ("factory: acme", "factory: solo"),
        ".aif/retire.yaml is for 'solo', not acme",
    ),
    "an unknown key": (
        ("  app:   ", "  brain: delete\n  app:   "),
        ".aif/retire.yaml: steps.brain: is an unknown key: the keys here are installation, "
        "principals, omnigent, machine, github, repos and app",
    ),
    "another version": (
        ("retire_version: 1", "retire_version: 2"),
        ".aif/retire.yaml: retire_version: is 2: this aif reads 1",
    ),
    "an unknown action": (
        ("  github: delete", "  github: remove"),
        ".aif/retire.yaml: steps.github: is 'remove': give delete, keep or by_hand",
    ),
    "deleting the App": (
        ("  app:                      # 10\n    action: by_hand", "  app:\n    action: delete"),
        ".aif/retire.yaml: steps.app.action: GitHub has no API to delete an App: make it "
        "by_hand, with who and link",
    ),
    "a repo's unknown choice": (
        ("    factory: keep", "    factory: remove"),
        ".aif/retire.yaml: steps.repos.factory: is 'remove': give keep, archive or delete",
    ),
    "a by-hand step without its link": (
        ("  installation: delete", "  installation: {action: by_hand, who: you}"),
        ".aif/retire.yaml: steps.installation.link: is missing: by_hand takes who does it, "
        "and the link",
    ),
    "keeping what the machine step can't": (
        ("  machine: delete", "  machine: {action: delete, keep: [clone]}"),
        ".aif/retire.yaml: steps.machine.keep: 'clone' isn't one of app_key, databricks_file, "
        "host_config, owner_login",
    ),
    "keeping on another step": (
        ("  github: delete", "  github: {action: delete, keep: [app_key]}"),
        ".aif/retire.yaml: steps.github.keep: is an unknown key: the keys here are action",
    ),
    "not YAML": (("steps:", "steps: ["), None),
}


@pytest.mark.parametrize("refusal", REFUSALS)
def test_the_retire_plans_refusals(refusal: str) -> None:
    (old, new), message = REFUSALS[refusal]
    loaded = load(ACME / "factory.yaml").spec
    assert loaded is not None
    text = retire.default_plan(loaded, in_org=True)
    assert text.count(old) == 1, old
    with pytest.raises(AifError) as raised:
        retire.parse(text.replace(old, new), loaded)
    if message is None:
        assert raised.value.message.startswith(".aif/retire.yaml isn't valid YAML: ")
    else:
        assert raised.value.message == message
    assert raised.value.fix == (
        "run aif retire --list --write, which writes this factory's plan"
        if refusal == "another factory"
        else retire.FIX
    )


def test_retire_never_deletes_an_adopted_monorepo() -> None:
    loaded = load(VALID / "owner.yaml").spec
    assert loaded is not None
    text = retire.default_plan(loaded, in_org=True).replace("monorepo: keep", "monorepo: delete")
    with pytest.raises(AifError) as raised:
        retire.parse(text, loaded)
    assert raised.value.message == (
        ".aif/retire.yaml: steps.repos.monorepo: was adopted, so aif never deletes it: keep or "
        "archive it"
    )
    archived = retire.parse(text.replace("monorepo: delete", "monorepo: archive"), loaded)
    assert archived.steps["repos"].text() == "keep the factory repo, archive the monorepo"


def test_retire_apply_refuses_before_it_asks(world: World) -> None:
    acme = world.add("acme")
    world.applied(acme)
    plan = acme.root / retire.PLAN

    def refused(*says: str) -> None:
        before = _things(world)
        result = _retire(world, acme, "--apply", "--confirm", "acme")
        assert result.exit_code == 1, result.output
        assert result.stderr.splitlines() == list(says)
        assert _changed(before, _things(world)) <= _files(world, acme, retire.INVENTORY)

    refused(
        "error: there is no retire plan, .aif/retire.yaml",
        "  fix: run aif retire --list --write",
    )
    _listed(world, acme)
    text = plan.read_text()
    plan.write_text(re.sub(r"  github: .*\n", "", text))
    refused(
        "error: .aif/retire.yaml: steps.github is missing, and step 8 has something to remove",
        "  fix: add it: delete, keep, or by_hand with who and link",
    )
    plan.write_text(text.replace("    factory: keep", "    factory: archive"))
    state = json.loads((acme.root / FILE).read_text())
    del state["resources"]["github"]["repo"]["acme/acme-factory"]
    (acme.root / FILE).write_text(json.dumps(state))
    refused(
        "error: the state doesn't record acme/acme-factory, so aif can't tell it is the factory's",
        "  fix: run aif plan, which records it, then aif retire --apply again",
    )


FLAGS = {
    "neither": ((), "aif retire on its own starts the Architect, which comes in M3"),
    "both": (("--list", "--apply"), "--list and --apply are separate steps"),
    "write alone": (("--write",), "--write goes with --list"),
    "keep without write": (
        ("--list", "--keep", "identities"),
        "--keep goes with --write: it chooses the plan --write writes",
    ),
    "confirm without apply": (("--list", "--confirm", "acme"), "--confirm goes with --apply"),
    "keep alone": (
        ("--keep", "identities"),
        "--keep goes with --write: it chooses the plan --write writes",
    ),
    "confirm alone": (("--confirm", "acme"), "--confirm goes with --apply"),
}


@pytest.mark.parametrize("flags", FLAGS.values(), ids=FLAGS)
def test_retire_s_flags(flags: tuple[tuple[str, ...], str]) -> None:
    args, says = flags
    result = runner.invoke(cli, ["retire", *args])
    assert result.exit_code == 1, result.output
    assert result.stderr.splitlines()[0] == f"error: {says}"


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
    """Neither factory's apply, its --prune nor its retire touches the
    other's things, or yours: retire only unfiles your chat from the
    factory's project."""
    acme, solo = world.add("acme"), world.add("solo")
    with solo.spec.open("a") as spec:
        spec.write("brain:\n  listen: 127.0.0.1:6791\n")
    yours = _yours(world)
    _applied_alone(world, acme)

    # a chat of yours in acme's Plan, with an agent of your own
    state = world.omnigent.state
    (plan,) = [p["id"] for p in state.projects.values() if p["name"] == "Acme · Plan"]
    (helper,) = [i for i, a in state.agents.items() if a.data["name"] == "helper"]
    mine = ("session", world.omnigent.add_session("mine", agent_id=helper, project_id=plan))
    yours.add(mine)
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

    assert _retired_alone(world, acme) == {mine}
    assert _retired_alone(world, solo) == set()
    kept[mine] = {**kept[mine], "project_id": None}
    last = _things(world)
    assert {thing: last.get(thing) for thing in yours} == kept
