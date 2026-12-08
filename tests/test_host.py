"""The host provider, on the command line, against the fakes, real git and a
service manager of the test's own: the clone, the factory `HOME`, `host.env`,
the Omnigent config and the unit, your login in owner mode, restarts, the
host's id, retiring, and doctor's checks of the host, its sandbox and its
unit, and of the managed token helpers it runs with `host.env`."""

import functools
import os
import plistlib
import pwd
import shutil
import stat
import tempfile
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML
from typer.testing import CliRunner, Result

from ai_factory.cli import app as cli
from ai_factory.clients.command import MISSING, TIMED_OUT
from ai_factory.clients.http import REDACTED, redact
from ai_factory.doctor import checks
from ai_factory.doctor.checks import Doctor
from ai_factory.doctor.system import System
from ai_factory.errors import AifError
from ai_factory.identity import shim
from ai_factory.provision import host as fh
from ai_factory.provision.context import Clients, Context
from ai_factory.provision.host import HostProvider
from ai_factory.provision.paths import Paths, user_home
from ai_factory.provision.run import Machine
from ai_factory.provision.state import State
from ai_factory.render import omnigent_check
from ai_factory.render.bundle import doctor_bundle
from ai_factory.render.context import roles
from ai_factory.render.files import Tree, check
from ai_factory.spec.load import load
from ai_factory.spec.model import FactorySpec

from fakes.commands import Commands, Unit, databricks_file, plaintext, token_cache
from fakes.databricks import FakeDatabricks
from fakes.github import FakeGitHub
from fakes.omnigent import FakeOmnigent, Json, Shell, run_shell

runner = CliRunner()

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme"
VALID = ROOT / "tests" / "fixtures" / "specs" / "valid"
GOLDEN = ROOT / "tests" / "golden" / "host"
SCOPES = ("repo", "read:org", "workflow")
TOOLS = ("tmux", "git", "gh", "databricks", "claude", "codex")
HOST_ID = "0123456789abcdef0123456789abcdef"
HOME = Path("/home/alice")
"""A home for the golden files, on either platform."""
HOST_CHECKS = ("host", "sandbox", "services")
Found = list[tuple[str, str, str | None]]


@dataclass(frozen=True)
class Sample:
    """A sample spec, and what the fakes need for it."""

    spec: Path
    factory: str
    org: str
    monorepo: str
    workspace: str


SAMPLES = {
    "acme": Sample(
        ACME / "factory.yaml",
        "acme",
        "acme",
        "acme/acme-monorepo",
        "https://acme.cloud.databricks.com",
    ),
    "solo": Sample(
        VALID / "owner.yaml",
        "solo",
        "dana",
        "dana/solo-app",
        "https://example.cloud.databricks.com",
    ),
}
"""acme mints from its principal, on claude-native; solo, from your own
login, with a reviewer on codex-native."""


@dataclass
class Login:
    """`databricks auth login` on your terminal, as the CLI does it, unless it
    fails: it writes the profile, and an empty `[DEFAULT]`, to the
    `DATABRICKS_CONFIG_FILE` it is given, then keeps the tokens in the token
    cache under `HOME`. Without the setting for that, it fails to keep them
    in the OS keyring, but leaves the profile."""

    code: int = 0
    calls: list[tuple[list[str], dict[str, str]]] = field(default_factory=list)

    def __call__(self, args: Sequence[str], env: Mapping[str, str]) -> int:
        self.calls.append((list(args), dict(env)))
        if self.code != 0:
            return self.code
        profile = args[list(args).index("--profile") + 1]
        host = args[list(args).index("--host") + 1]
        path = Path(env["DATABRICKS_CONFIG_FILE"])
        parser = databricks_file(env)
        if not parser.has_section("DEFAULT"):
            parser.add_section("DEFAULT")
        parser[profile] = {"host": host, "auth_type": "databricks-cli"}
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w") as out:
            parser.write(out)
        if not plaintext(env, parser):
            return 1
        token_cache(env).parent.mkdir(parents=True, exist_ok=True)
        token_cache(env).write_text('{"version": 1, "tokens": {}}\n')
        return 0


@dataclass
class World:
    """A factory repo with its `uv.lock`, a home, the tools on your PATH, the
    fakes, the commands aif runs, with a service manager whose units connect
    the host to the fake Omnigent as they start, and your terminal's login."""

    sample: Sample
    root: Path
    home: Path
    tools: Path
    platform: str
    github: FakeGitHub
    databricks: FakeDatabricks
    omnigent: FakeOmnigent
    commands: Commands
    login: Login
    github_token: str
    databricks_token: str
    online: bool = True
    """Whether the host connects as its unit starts."""
    timeout: float = 1.0
    poll: float = 0.1
    sleeps: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.commands.on_start = self._started

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    @property
    def factory(self) -> str:
        return self.sample.factory

    @property
    def paths(self) -> Paths:
        return Paths(self.factory, self.home, self.platform)

    @property
    def clone(self) -> Path:
        return self.paths.share / "monorepo"

    def edit(self, old: str, new: str) -> None:
        text = self.spec.read_text()
        assert old in text, old
        self.spec.write_text(text.replace(old, new, 1))

    def _started(self, label: str) -> None:
        """The host signs in as its config names it, if it can."""
        assert label == self.paths.unit_name
        config = fh.load_config(self.paths)
        host_id = fh.config_host_id(config)
        if self.online and config is not None and host_id is not None:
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
            sleep=self.sleeps.append,
        )

    def provider(self) -> HostProvider:
        return HostProvider(
            login=self.login, which=self.which, timeout=self.timeout, poll=self.poll
        )

    def system(self) -> System:
        return System(self.root, "alice", self.commands)

    def machine(self) -> Machine:
        return Machine(
            self.home, self.platform, [self.provider()], self.clients, self.system(), lambda: None
        )

    def aif(self, *args: str) -> Result:
        return runner.invoke(cli, [*args, "--spec", str(self.spec)], obj=self.machine())

    def plan(self) -> list[str]:
        """The plan's host rows; none when the host is a no-op."""
        result = self.aif("plan", "--only", "host")
        assert result.exit_code == 0, result.output
        lines = result.stdout.splitlines()
        return lines[lines.index("host") + 1 :] if "host" in lines else []

    def apply(self) -> Result:
        return self.aif("apply", "--yes", "--only", "host")

    def applied(self) -> Result:
        """`apply`, which must succeed."""
        result = self.apply()
        assert result.exit_code == 0, result.output
        return result

    def loaded(self) -> tuple[FactorySpec, Tree]:
        loaded = load(self.spec)
        tree = check(loaded, self.root).tree
        assert loaded.spec is not None and tree is not None
        return loaded.spec, tree

    def context(self) -> Context:
        spec, tree = self.loaded()
        state = State.load(self.root, spec.factory.name)
        return Context(spec, self.root, tree, state, self.paths, self.clients(spec), echo=_ignore)

    def doctor(
        self,
        *,
        omnigent: bool = True,
        databricks: bool = True,
        keys: Sequence[str] = HOST_CHECKS,
    ) -> dict[str, Found]:
        """doctor's checks of the host, its sandbox and its unit, or of `keys`:
        each finding's result, message and fix, by check."""
        spec, tree = self.loaded()
        state = State.load(self.root, spec.factory.name)
        d = Doctor(
            spec,
            self.root,
            tree,
            state,
            self.paths,
            self.clients(spec),
            self.system(),
            omnigent_read=omnigent,
            databricks_read=databricks,
        )
        found: dict[str, Found] = {}
        for key, _, run in checks.SETUP:
            if key not in keys:
                continue
            try:
                found[key] = [(f.status, f.message, f.fix) for f in run(d)]
            except AifError as error:
                found[key] = [("fail", error.message, error.fix)]
        return found

    def config(self) -> dict[str, Any]:
        config = fh.load_config(self.paths)
        assert config is not None
        return config

    def host_id(self) -> str:
        host_id = fh.config_host_id(self.config())
        assert host_id is not None
        return host_id

    def unit(self) -> Unit:
        return self.commands.unit(self.paths.unit_name)

    def recorded(self) -> dict[str, Any]:
        return State.load(self.root, self.factory).resources.get("host", {}).get("host", {})

    def git_config(self, key: str) -> list[str]:
        result = self.commands(["git", "config", "--local", "--get-all", key], cwd=self.clone)
        return result.stdout.splitlines()

    def mints(self, token: str) -> None:
        """The provider's auth_command prints `token`."""
        spec, _ = self.loaded()
        self.commands.say(("/bin/sh", "-c", fh.auth_command(spec, self.paths)), token + "\n")

    def principal(self) -> str:
        """acme's principal, its profile, and a token for it."""
        principal = self.databricks.add_principal("acme-factory")
        self.paths.databricks_file.write_text(
            f"[acme-factory]\nhost = {self.sample.workspace}\n"
            f"client_id = {principal.application_id}\nclient_secret = s3cret\n"
        )
        token = "dapi-principal"
        self.databricks.tokens[token] = principal.application_id
        return token


def _ignore(line: str) -> None:
    pass


def _settings(world: World) -> dict[str, str]:
    """The Databricks CLI's settings in the factory's Databricks file."""
    parser = databricks_file({"DATABRICKS_CONFIG_FILE": str(world.paths.databricks_file)})
    return dict(parser["__settings__"]) if parser.has_section("__settings__") else {}


def _world(tmp_path: Path, name: str, platform: str) -> World:
    sample = SAMPLES[name]
    root = tmp_path / "factory"
    root.mkdir()
    shutil.copy(sample.spec, root / "factory.yaml")
    if name == "acme":
        shutil.copytree(ACME / "roles", root / "roles")
    (root / "uv.lock").write_text("version = 1\n")
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in TOOLS:
        (tools / tool).write_text("#!/bin/sh\nexit 0\n")
        (tools / tool).chmod(0o755)
    github = FakeGitHub(git_root=tmp_path / "git")
    github_token = github.add_user("alice", scopes=SCOPES)
    github.add_org(sample.org, owners=("alice",))
    github.add_repo(sample.monorepo, files={"README.md": "# the monorepo\n"})
    github.add_app(f"{sample.factory}-factory", sample.org)
    databricks = FakeDatabricks(sample.workspace)
    databricks_token = databricks.add_user("alice")
    commands = Commands(tmp_path / "git-home", tmp_path / "git", databricks_token=databricks_token)
    return World(
        sample,
        root,
        tmp_path / "home",
        tools,
        platform,
        github,
        databricks,
        FakeOmnigent(),
        commands,
        Login(),
        github_token,
        databricks_token,
    )


@pytest.fixture
def acme(tmp_path: Path) -> World:
    """acme's factory repo, on Linux, before the host."""
    return _world(tmp_path, "acme", "linux")


@pytest.fixture
def mac(tmp_path: Path) -> World:
    """acme's factory repo, on a Mac, before the host."""
    return _world(tmp_path, "acme", "darwin")


@pytest.fixture
def solo(tmp_path: Path) -> World:
    """solo's factory repo, in owner mode, on a Mac, before the host."""
    return _world(tmp_path, "solo", "darwin")


@pytest.fixture
def short_home() -> Iterator[Path]:
    """A home short enough for the factory host's own TMPDIR: pytest's own
    directories can be too long for a tmux socket."""
    home = Path(tempfile.mkdtemp(prefix="aif-", dir="/tmp"))
    try:
        yield home
    finally:
        shutil.rmtree(home, ignore_errors=True)


@pytest.fixture
def applied(acme: World) -> World:
    """acme's factory host, made and connected."""
    acme.applied()
    return acme


# what the host is given


def _spec(name: str) -> FactorySpec:
    spec = load(SAMPLES[name].spec).spec
    assert spec is not None
    return spec


def _files(name: str) -> dict[str, str]:
    """The host's files, as they'd be for alice, with her tools in two directories."""
    spec = _spec(name)
    linux, darwin = Paths(name, HOME, "linux"), Paths(name, HOME, "darwin")
    dirs = [Path("/usr/local/bin"), HOME / ".local" / "bin"]
    return {
        "host.env": fh.host_env_text(fh.host_env(linux, dirs)),
        "config.yaml": fh.config_text(spec, linux, None, HOST_ID),
        "launchd.plist": fh.unit_text(spec, darwin),
        "systemd.service": fh.unit_text(spec, linux),
    }


@pytest.mark.parametrize("name", SAMPLES)
def test_the_golden_files(name: str, update_golden: bool) -> None:
    golden = GOLDEN / name
    files = _files(name)
    if update_golden:
        shutil.rmtree(golden, ignore_errors=True)
        golden.mkdir(parents=True)
        for path, text in files.items():
            (golden / path).write_text(text, encoding="utf-8", newline="\n")
    have = {p.name: p.read_text(encoding="utf-8") for p in sorted(golden.iterdir())}
    stale = sorted(p for p in {*files, *have} if files.get(p) != have.get(p))
    assert stale == [], f"{golden} is stale; run pytest --update-golden"


def test_host_env_is_the_same_on_both_platforms() -> None:
    dirs = [Path("/usr/local/bin")]
    for name in SAMPLES:
        linux, darwin = Paths(name, HOME, "linux"), Paths(name, HOME, "darwin")
        assert fh.host_env(linux, dirs) == fh.host_env(darwin, dirs)


def test_omnigent_reads_the_config_as_aif_writes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The contract: Omnigent's own readers of `config.yaml` find the gateway
    provider, its routes and models, and the host's name and id, and leave the
    file as it is."""
    from omnigent.host import identity
    from omnigent.onboarding.provider_config import load_providers

    monkeypatch.delenv(identity.HOST_ID_ENV_VAR, raising=False)
    monkeypatch.delenv(identity.HOST_NAME_ENV_VAR, raising=False)
    spec = _spec("acme")
    paths = Paths("acme", HOME, "linux")
    text = fh.config_text(spec, paths, None, HOST_ID)
    path = tmp_path / "config.yaml"
    path.write_text(text)
    entry = load_providers(YAML(typ="safe").load(text))["acme"]
    assert entry.kind == "gateway"
    anthropic, openai = entry.families["anthropic"], entry.families["openai"]
    mint = fh.auth_command(spec, paths)
    assert anthropic.base_url == "https://acme.cloud.databricks.com/ai-gateway/anthropic"
    assert anthropic.auth_command == mint
    assert anthropic.models == {
        "opus": "system.ai.claude-opus-5-5",
        "sonnet": "system.ai.claude-sonnet-4-6",
    }
    assert openai.base_url == "https://acme.cloud.databricks.com/ai-gateway/codex/v1"
    assert openai.wire_api == "responses"
    assert openai.auth_command == mint
    found = identity.load_or_create_host_identity(path)
    assert (found.host_id, found.name) == (HOST_ID, "acme")
    assert path.read_text() == text


def test_the_config_keeps_what_else_it_has() -> None:
    spec = _spec("acme")
    paths = Paths("acme", HOME, "linux")
    existing = (
        "# my own notes\n"
        "host:\n  name: old-name\n  host_id: ffffffffffffffffffffffffffffffff\n  labels: [a]\n"
        "providers:\n  mine:\n    kind: key\n"
        "server: http://example.com\n"
    )
    text = fh.config_text(spec, paths, existing, HOST_ID)
    data = YAML(typ="safe").load(text)
    assert text.startswith("# my own notes\n")
    assert data["host"] == {"name": "acme", "host_id": HOST_ID, "labels": ["a"]}
    assert data["providers"]["mine"] == {"kind": "key"}
    assert data["providers"]["acme"] == fh.provider(spec, paths)
    assert data["server"] == "http://example.com"


def test_the_tiers_pin_the_models_the_spec_names(acme: World) -> None:
    spec = _spec("acme")
    assert fh.tier_models(spec) == {
        "opus": "system.ai.claude-opus-5-5",
        "sonnet": "system.ai.claude-sonnet-4-6",
    }
    acme.edit("  janitor:   {model: fast}", "  janitor:   {model: system.ai.claude-haiku-4-5}")
    spec, _ = acme.loaded()
    assert fh.tier_models(spec)["haiku"] == "system.ai.claude-haiku-4-5"
    assert "fable" not in fh.tier_models(spec)


def test_codex_keeps_its_config_but_never_a_login_shell() -> None:
    assert fh.with_login_shell_off(None) == "allow_login_shell = false\n"
    text = 'model = "x"\nallow_login_shell = true\n[profiles.a]\nallow_login_shell = true\n'
    fixed = fh.with_login_shell_off(text)
    data = tomllib.loads(fixed)
    assert data["allow_login_shell"] is False
    assert data["model"] == "x"
    assert data["profiles"]["a"]["allow_login_shell"] is True


def test_host_env_reads_as_the_shell_reads_it() -> None:
    env = fh.host_env(Paths("acme", Path("/home/al ice's"), "linux"), [Path("/opt/my tools")])
    assert fh.parse_host_env(fh.host_env_text(env)) == env
    for line in ("export HOME=/x", "HOME=/x PATH=/y", "1X=y", "HOME"):
        with pytest.raises(ValueError):
            fh.parse_host_env(line)


def test_the_systemd_unit_escapes_what_systemd_expands() -> None:
    spec = _spec("acme")
    unit = fh.unit_text(spec, Paths("acme", Path("/home/a%b$c"), "linux"))
    (start,) = [line for line in unit.splitlines() if line.startswith("ExecStart=")]
    assert start.startswith('ExecStart="/bin/sh" "-c" ')
    assert "/home/a%%b$$c/.config/ai-factory/acme/host.env" in start
    assert "StandardOutput=append:/home/a%%b$c/.local/state/ai-factory/acme/host.log" in unit


def test_launchd_runs_the_host_entry_and_leaves_it_stopped_when_it_exits_0() -> None:
    spec = _spec("acme")
    paths = Paths("acme", HOME, "darwin")
    unit = plistlib.loads(fh.unit_text(spec, paths).encode())
    assert unit["Label"] == "ai-factory-acme-host"
    assert unit["KeepAlive"] == {"SuccessfulExit": False}
    program = unit["ProgramArguments"]
    assert program[:2] == ["/bin/sh", "-c"]
    assert program[2].endswith(
        f"exec {paths.venv}/bin/omnigent host-service-entry --server http://127.0.0.1:6767"
    )


@pytest.mark.parametrize(("platform", "limit"), [("darwin", 104), ("linux", 108)])
def test_tmpdir_is_the_factorys_own_unless_too_long_for_a_tmux_socket(
    platform: str, limit: int
) -> None:
    assert Paths("acme", HOME, platform).tmp == HOME / ".local/state/ai-factory/acme/tmp"
    rest = len("/.local/state/ai-factory/acme/tmp") + len("/omnigent-terminal-XXXXXXXX/tmux.sock")
    fits = Path("/" + "h" * (limit - rest - 2))
    assert Paths("acme", fits, platform).tmp == fits / ".local/state/ai-factory/acme/tmp"
    too_long = Path("/" + "h" * (limit - rest - 1))
    assert Paths("acme", too_long, platform).tmp == Path("/tmp")


def test_the_home_is_the_users_not_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The factory host runs `aif credential` with a `HOME` of its own: aif
    finds the factory's files under your home all the same."""
    monkeypatch.setenv("HOME", str(tmp_path))
    mine = Path(pwd.getpwuid(os.getuid()).pw_dir)
    assert user_home() == mine
    assert Machine().home == mine


@pytest.mark.parametrize("sandbox", ["default", "none"])
def test_doctors_agent(acme: World, sandbox: str) -> None:
    if sandbox == "none":
        acme.edit("  sandbox: default ", "  sandbox: none    ")
    spec, _ = acme.loaded()
    role = roles(spec)["foreman"]
    files = doctor_bundle(spec, role)
    agent = omnigent_check.load_bundle(files)
    config = YAML(typ="safe").load(files["config.yaml"])
    assert config["name"] == "acme-doctor"
    assert "guardrails" not in config
    assert config["executor"]["auth"] == {"type": "provider", "name": "acme"}
    assert not any(on for on in config["tool_groups"].values())
    assert config["os_env"] == {"sandbox": {"type": "none"}}
    assert agent.name == "acme-doctor"


# the plan, and the first apply

CREATE = "clone, HOME, host.env, Omnigent config"


def test_the_first_plan(acme: World) -> None:
    assert acme.plan() == [f"  + host  acme  {CREATE}, systemd unit"]
    assert not acme.paths.share.exists()
    assert not acme.paths.config.exists()
    assert acme.commands.starts == []


def test_the_first_apply(acme: World) -> None:
    result = acme.applied()
    assert result.stdout.splitlines()[-2:] == ["host: + host acme", "Applied 1 change to acme."]
    paths = acme.paths
    host_id = acme.host_id()
    assert len(host_id) == 32
    assert acme.omnigent.state.hosts == [
        {"host_id": host_id, "name": "acme", "owner": "local", "status": "online"}
    ]
    assert acme.recorded() == {"acme": {"id": host_id}}
    assert acme.commands.starts == ["ai-factory-acme-host"]
    assert acme.unit() == Unit(loaded=True, running=True)
    assert [c.args for c in acme.commands.calls if c.args[0] == "systemctl"][-3:] == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "ai-factory-acme-host.service"],
        ["systemctl", "--user", "restart", "ai-factory-acme-host.service"],
    ]
    spec, _ = acme.loaded()
    assert paths.unit.read_text() == fh.unit_text(spec, paths)
    assert acme.config()["providers"]["acme"] == fh.provider(spec, paths)
    env = fh.parse_host_env(paths.host_env.read_text())
    assert env == fh.host_env(paths, [acme.tools])
    assert env["PATH"].split(":")[:2] == [str(paths.shim.parent), str(acme.tools)]
    assert stat.S_IMODE(paths.host_env.stat().st_mode) == 0o600
    assert shim.current(paths.shim, "acme", str(paths.venv / "bin" / "aif"))
    home = paths.factory_home
    assert fh.home_dirs(paths) == (
        home,
        home / ".claude",
        home / ".codex",
        home / ".config",
        home / ".config" / "gh",
    )
    for directory in fh.home_dirs(paths):
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    fh.gh_dir(paths).parent.chmod(0o755)
    assert acme.plan() == ["  ~ host  acme  HOME"]
    acme.applied()
    assert stat.S_IMODE(fh.gh_dir(paths).parent.stat().st_mode) == 0o700
    assert fh.git_config(paths).read_text() == fh.GITCONFIG
    assert fh.codex_config(paths).read_text() == "allow_login_shell = false\n"
    if paths.tmp.is_relative_to(paths.state):
        assert paths.tmp.is_dir()


def test_the_venv_is_synced_from_the_factory_repos_lock(
    acme: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VIRTUAL_ENV", "/somewhere/.venv")
    acme.applied()
    (sync,) = [c for c in acme.commands.calls if c.args[:2] == ["uv", "sync"]]
    assert sync.args == ["uv", "sync", "--locked", "--no-dev"]
    assert sync.cwd == acme.root
    assert sync.env is not None
    assert sync.env["UV_PROJECT_ENVIRONMENT"] == str(acme.paths.venv)
    assert "VIRTUAL_ENV" not in sync.env
    marker = (acme.paths.venv / fh.MARKER).read_text().strip()
    assert len(marker) == 64
    (acme.root / "uv.lock").write_text("version = 1\n# a new pin\n")
    assert acme.plan() == ["  ~ host  acme  venv; restarts the host"]
    acme.applied()
    assert len([c for c in acme.commands.calls if c.args[:2] == ["uv", "sync"]]) == 2
    assert acme.commands.starts == ["ai-factory-acme-host"] * 2


def test_the_clone_is_the_apps(applied: World) -> None:
    clone = applied.clone
    assert (clone / "README.md").read_text() == "# the monorepo\n"
    assert applied.git_config("remote.origin.url") == ["https://github.com/acme/acme-monorepo.git"]
    aif = applied.paths.venv / "bin" / "aif"
    assert applied.git_config("credential.helper") == [
        "",
        f"!{aif} credential git --factory acme",
    ]
    bot = applied.github.accounts["acme-factory[bot]"]
    assert applied.git_config("user.name") == ["acme-factory[bot]"]
    assert applied.git_config("user.email") == [
        f"{bot.id}+acme-factory[bot]@users.noreply.github.com"
    ]
    assert applied.git_config("aif.factory") == ["acme"]
    (clone_call,) = applied.commands.git_calls("clone")
    assert clone_call.args[1:5] == [
        "-c",
        "credential.helper=",
        "-c",
        f"credential.helper=!{aif} credential git --factory acme",
    ]
    assert clone_call.env is not None
    assert clone_call.env["HOME"] == str(applied.paths.factory_home)
    assert clone_call.env["GIT_TERMINAL_PROMPT"] == "0"


def test_the_second_apply_fetches_and_changes_nothing(applied: World) -> None:
    sha = applied.github.seed("acme/acme-monorepo", {"NEW.md": "new\n"})
    assert applied.plan() == []
    result = applied.applied()
    assert result.stdout.splitlines()[-1] == "Nothing to do."
    assert applied.commands.starts == ["ai-factory-acme-host"]
    assert applied.commands.git_calls("fetch") == []
    applied.edit("  janitor:   {model: fast}", "  janitor:   {model: system.ai.claude-haiku-4-5}")
    applied.applied()
    assert len(applied.commands.git_calls("fetch")) == 1
    fetched = applied.commands(["git", "rev-parse", "origin/main"], cwd=applied.clone)
    assert fetched.stdout.strip() == sha


HAIKU = ("  janitor:   {model: fast}", "  janitor:   {model: system.ai.claude-haiku-4-5}")
"""A role's model, which pins a new tier in the Omnigent config."""


def test_a_config_change_restarts_the_host_as_itself(applied: World) -> None:
    host_id = applied.host_id()
    applied.edit(*HAIKU)
    assert applied.plan() == ["  ~ host  acme  Omnigent config; restarts the host"]
    result = applied.applied()
    assert result.stdout.splitlines()[-2:] == ["host: ~ host acme", "Applied 1 change to acme."]
    assert applied.host_id() == host_id
    assert applied.config()["providers"]["acme"]["anthropic"]["models"]["haiku"] == (
        "system.ai.claude-haiku-4-5"
    )
    assert applied.commands.starts == ["ai-factory-acme-host"] * 2
    assert [h["host_id"] for h in applied.omnigent.state.hosts] == [host_id]
    assert applied.recorded() == {"acme": {"id": host_id}}
    assert applied.plan() == []


def test_a_stopped_host_is_started(applied: World) -> None:
    applied.unit().running = False
    applied.omnigent.connect("acme", applied.host_id(), online=False)
    assert applied.plan() == ["  ~ host  acme  starts the host"]
    applied.applied()
    assert applied.unit() == Unit(loaded=True, running=True)
    assert applied.omnigent.state.hosts[0]["status"] == "online"
    restarts = [c.args for c in applied.commands.calls if "restart" in c.args]
    assert len(restarts) == 2


def test_a_disabled_unit_is_enabled(applied: World) -> None:
    applied.commands.units[applied.paths.unit_name] = Unit()
    assert applied.plan() == ["  ~ host  acme  starts the host"]
    applied.applied()
    assert applied.unit() == Unit(loaded=True, running=True)
    enables = [c.args for c in applied.commands.calls if "enable" in c.args]
    assert len(enables) == 2


def test_a_host_that_never_comes_online(acme: World) -> None:
    acme.online = False
    result = acme.apply()
    assert result.exit_code == 1
    assert (
        "error: the factory host acme didn't come online on http://127.0.0.1:6767 within 1 seconds"
    ) in result.output
    assert f"  fix: see its log, {acme.paths.host_log}" in result.output
    assert acme.sleeps == [0.1] * 10
    assert len(acme.omnigent.requests) == 10
    assert acme.recorded() == {"acme": {"id": acme.host_id()}}


def test_the_host_id_in_an_existing_config_is_kept(acme: World) -> None:
    path = fh.config_path(acme.paths)
    path.parent.mkdir(parents=True)
    path.write_text(
        "# mine\nhost:\n  host_id: 01234567-89AB-cdef-0123-456789abcdef\nserver_url: x\n"
    )
    assert acme.plan() == [
        "  ~ host  acme  venv, clone, git config, gh shim, HOME, host.env, Omnigent config, "
        "systemd unit; starts the host"
    ]
    acme.applied()
    assert acme.host_id() == HOST_ID
    assert acme.config()["host"] == {"host_id": HOST_ID, "name": "acme"}
    assert acme.config()["server_url"] == "x"
    assert path.read_text().startswith("# mine\n")
    assert acme.recorded() == {"acme": {"id": HOST_ID}}


def test_a_new_host_name_keeps_the_host_id(applied: World) -> None:
    host_id = applied.host_id()
    applied.edit("  host: acme ", "  host: acme2")
    assert applied.plan() == ["  ~ host  acme2  Omnigent config; restarts the host"]
    assert applied.recorded() == {"acme2": {"id": host_id}}
    applied.applied()
    assert applied.config()["host"] == {"name": "acme2", "host_id": host_id}
    assert applied.omnigent.state.hosts[0]["name"] == "acme2"


def test_what_stops_the_venv(acme: World) -> None:
    (acme.root / "uv.lock").unlink()
    result = acme.apply()
    assert result.exit_code == 1
    assert f"error: there is no uv.lock in {acme.root}" in result.output
    assert "  fix: run aif apply --only github" in result.output
    (acme.root / "uv.lock").write_text("version = 1\n")
    stale = "error: the lockfile at uv.lock needs to be updated\n"
    acme.commands.say(("uv", "sync", "--locked", "--no-dev"), code=2, stderr=stale)
    result = acme.apply()
    assert result.exit_code == 1
    assert f"error: uv sync failed in {acme.root}: {stale.strip()}" in result.output
    acme.commands.say(("uv", "sync", "--locked", "--no-dev"))
    result = acme.apply()
    assert result.exit_code == 1
    assert f"error: uv sync made no aif in {acme.paths.venv / 'bin'}" in result.output
    assert not acme.paths.unit.exists()
    assert acme.commands.starts == []


def test_a_clone_of_another_repo_stops_the_plan(acme: World) -> None:
    acme.clone.mkdir(parents=True)
    (acme.clone / "notes.txt").write_text("mine\n")
    result = acme.aif("plan", "--only", "host")
    assert result.exit_code == 1
    assert f"error: {acme.clone} is there, but isn't a clone of acme/acme-monorepo" in (
        result.output
    )
    assert "  fix: move it away, or set workspace.clone" in result.output
    (acme.clone / "notes.txt").unlink()
    acme.commands(["git", "init", "--quiet"], cwd=acme.clone)
    other = "https://github.com/acme/other.git"
    acme.commands(["git", "remote", "add", "origin", other], cwd=acme.clone)
    assert acme.aif("plan", "--only", "host").exit_code == 1
    acme.commands(
        ["git", "remote", "set-url", "origin", "git@github.com:Acme/Acme-Monorepo"], cwd=acme.clone
    )
    assert acme.plan() == ["  + host  acme  HOME, host.env, Omnigent config, systemd unit"]
    acme.applied()
    assert acme.git_config("aif.factory") == ["acme"]


def test_an_empty_directory_is_cloned_into(acme: World) -> None:
    acme.clone.mkdir(parents=True)
    acme.applied()
    assert (acme.clone / "README.md").is_file()


def test_a_tool_missing_from_your_path_is_a_warning(acme: World) -> None:
    (acme.tools / "tmux").unlink()
    result = acme.applied()
    assert result.stderr.splitlines() == [
        "warning: tmux isn't on your PATH, so the factory host can't run it"
    ]
    path = fh.parse_host_env(acme.paths.host_env.read_text())["PATH"]
    assert path.split(":")[:2] == [str(acme.paths.shim.parent), str(acme.tools)]


def test_the_shim_isnt_a_tool(acme: World) -> None:
    """A `gh` found in the shim's directory is the shim, not the tool."""
    shim_dir = acme.paths.shim.parent
    acme.which = lambda name: str(shim_dir / name) if name == "gh" else str(acme.tools / name)  # type: ignore[method-assign]
    result = acme.applied()
    assert "warning: gh isn't on your PATH, so the factory host can't run it" in result.stderr


def test_the_clones_author_needs_the_apps_bot(acme: World) -> None:
    del acme.github.accounts["acme-factory[bot]"]
    result = acme.apply()
    assert result.exit_code == 1
    assert "error: GitHub has no account acme-factory[bot], the App's bot" in result.output
    assert "  fix: run aif apply --only app" in result.output
    assert acme.git_config("user.email") == []
    acme.github.add_app("acme-factory", "acme")
    acme.applied()
    assert acme.git_config("user.name") == ["acme-factory[bot]"]


def test_the_clones_author_is_kept(applied: World) -> None:
    applied.commands(["git", "config", "--local", "user.name", "me"], cwd=applied.clone)
    assert applied.plan() == ["  ~ host  acme  git config"]
    del applied.github.accounts["acme-factory[bot]"]
    applied.applied()
    assert applied.git_config("user.name") == ["acme-factory[bot]"]
    assert applied.commands.starts == ["ai-factory-acme-host"]


@pytest.mark.parametrize(
    ("path", "text", "error"),
    [
        ("config", "host: [\n", "isn't valid YAML"),
        ("config", "- a\n", "isn't a mapping"),
        ("codex", "model = \n", "isn't valid TOML"),
    ],
)
def test_a_config_that_cant_be_read_stops_the_plan(
    acme: World, path: str, text: str, error: str
) -> None:
    target = fh.config_path(acme.paths) if path == "config" else fh.codex_config(acme.paths)
    target.parent.mkdir(parents=True)
    target.write_text(text)
    result = acme.aif("plan", "--only", "host")
    assert result.exit_code == 1
    assert f"error: {target} {error}" in result.output
    assert "  fix: fix it, or delete it" in result.output


def test_codex_keeps_its_own_config(acme: World) -> None:
    path = fh.codex_config(acme.paths)
    path.parent.mkdir(parents=True)
    path.write_text('allow_login_shell = true\nmodel = "x"\n')
    acme.applied()
    assert tomllib.loads(path.read_text()) == {"allow_login_shell": False, "model": "x"}


def test_launchd_loads_the_unit_then_restarts_it(mac: World) -> None:
    def launchctl() -> list[list[str]]:
        calls = [c.args for c in mac.commands.calls if c.args[0] == "launchctl"]
        return [args for args in calls if args[1] != "print"]

    paths = mac.paths
    domain = f"gui/{os.getuid()}"
    target = f"{domain}/ai-factory-acme-host"
    assert mac.plan() == [f"  + host  acme  {CREATE}, launchd unit"]
    mac.applied()
    assert paths.unit == mac.home / "Library" / "LaunchAgents" / "ai-factory-acme-host.plist"
    assert launchctl() == [["launchctl", "bootstrap", domain, str(paths.unit)]]
    assert mac.unit() == Unit(loaded=True, running=True)
    mac.edit(*HAIKU)
    mac.applied()
    assert launchctl()[1:] == [["launchctl", "kickstart", "-k", target]]
    paths.unit.write_text("<plist/>\n")
    assert mac.plan() == ["  ~ host  acme  launchd unit; restarts the host"]
    mac.applied()
    assert launchctl()[2:] == [
        ["launchctl", "bootout", target],
        ["launchctl", "bootstrap", domain, str(paths.unit)],
    ]
    assert mac.commands.starts == ["ai-factory-acme-host"] * 3
    mac.unit().running = False
    mac.applied()
    assert launchctl()[4:] == [["launchctl", "kickstart", "-k", target]]
    assert mac.plan() == []


def test_launchd_that_wont_unload_the_unit(mac: World) -> None:
    mac.applied()
    target = f"gui/{os.getuid()}/ai-factory-acme-host"
    mac.commands.say(("launchctl", "bootout", target), code=5, stderr="Boot-out failed: 5\n")
    mac.paths.unit.write_text("<plist/>\n")
    result = mac.apply()
    assert result.exit_code == 1
    assert (
        "error: launchd didn't stop ai-factory-acme-host within 1 seconds: Boot-out failed: 5"
    ) in result.output


def test_a_service_manager_that_fails(acme: World) -> None:
    unit = "ai-factory-acme-host.service"
    acme.commands.say(
        ("systemctl", "--user", "enable", unit), code=1, stderr="Failed to connect to bus\n"
    )
    result = acme.apply()
    assert result.exit_code == 1
    assert "error: systemctl --user enable failed: Failed to connect to bus" in result.output
    assert "  fix: run aif apply again" in result.output


# owner mode


def test_owner_mode_signs_you_in_for_the_host(solo: World, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABRICKS_HOST", "https://other.cloud.databricks.com")
    monkeypatch.setenv("DATABRICKS_CONFIG_PROFILE", "DEFAULT")
    paths = solo.paths
    assert solo.plan() == [
        f"  + host  solo  {CREATE}, your login, launchd unit",
    ]
    result = solo.applied()
    assert (
        "Sign in to https://example.cloud.databricks.com in your browser, for the factory host "
        "to mint with."
    ) in result.stdout
    ((args, env),) = solo.login.calls
    assert args == [
        "databricks",
        "auth",
        "login",
        "--profile",
        "solo-owner",
        "--host",
        "https://example.cloud.databricks.com",
    ]
    assert env["HOME"] == str(paths.factory_home)
    assert env["DATABRICKS_CONFIG_FILE"] == str(paths.databricks_file)
    assert not any(k.startswith("DATABRICKS_") for k in env if k != "DATABRICKS_CONFIG_FILE")
    assert stat.S_IMODE(paths.databricks_file.stat().st_mode) == 0o600
    assert _settings(solo) == {"auth_storage": "plaintext"}
    assert token_cache(env) == paths.factory_home / ".databricks" / "token-cache.json"
    assert token_cache(env).is_file()
    (token,) = [c for c in solo.commands.calls if c.args[:3] == ["databricks", "auth", "token"]]
    assert token.env is not None and token.env["HOME"] == str(paths.factory_home)
    spec, _ = solo.loaded()
    assert "--profile solo-owner" in fh.auth_command(spec, paths)
    assert solo.plan() == []
    solo.applied()
    assert len(solo.login.calls) == 1


def test_owner_mode_signs_you_in_again_when_the_login_mints_nothing(solo: World) -> None:
    solo.applied()
    solo.commands.databricks_token = None
    assert solo.plan() == ["  ~ host  solo  your login"]
    solo.login.code = 1
    result = solo.apply()
    assert result.exit_code == 1
    assert "error: databricks auth login failed, for the profile solo-owner" in result.output
    solo.login.code = 0
    result = solo.apply()
    assert result.exit_code == 1
    assert (
        f"error: the profile solo-owner in {solo.paths.databricks_file} mints no token after "
        "databricks auth login"
    ) in result.output
    solo.commands.databricks_token = solo.databricks_token
    solo.applied()
    assert len(solo.login.calls) == 3
    assert solo.commands.starts == ["ai-factory-solo-host"]


def test_owner_mode_needs_the_databricks_cli(solo: World) -> None:
    solo.login.code = 127
    result = solo.apply()
    assert result.exit_code == 1
    assert "error: the Databricks CLI isn't installed" in result.output
    assert not solo.paths.unit.exists()


def test_owner_mode_signs_in_to_the_specs_workspace(solo: World) -> None:
    solo.applied()
    path = solo.paths.databricks_file
    path.write_text(path.read_text().replace("example.cloud", "other.cloud"))
    assert solo.plan() == ["  ~ host  solo  your login"]
    solo.applied()
    assert "host = https://example.cloud.databricks.com" in path.read_text()


def test_owner_mode_signs_in_again_after_a_login_the_keyring_failed(solo: World) -> None:
    """The OS keyring has no keychain under the factory `HOME`: a login that
    kept its tokens there failed, and left its profile."""
    paths = solo.paths
    env = {"HOME": str(paths.factory_home), "DATABRICKS_CONFIG_FILE": str(paths.databricks_file)}
    workspace = solo.sample.workspace
    assert (
        solo.login(
            ["databricks", "auth", "login", "--profile", "solo-owner", "--host", workspace], env
        )
        == 1
    )
    assert "[solo-owner]" in paths.databricks_file.read_text()
    assert solo.plan() == [f"  + host  solo  {CREATE}, your login, launchd unit"]
    result = solo.applied()
    assert "Sign in to" in result.stdout
    assert len(solo.login.calls) == 2
    assert _settings(solo) == {"auth_storage": "plaintext"}
    assert token_cache(env).is_file()
    assert solo.plan() == []


def test_owner_mode_restores_the_setting_without_the_browser(solo: World) -> None:
    """Tokens in the token cache, but a file with no setting that says so,
    need only the setting."""
    solo.applied()
    path = solo.paths.databricks_file
    path.write_text(path.read_text().replace("auth_storage = plaintext", ""))
    assert solo.plan() == ["  ~ host  solo  your login"]
    result = solo.applied()
    assert "Sign in to" not in result.stdout
    assert len(solo.login.calls) == 1
    assert _settings(solo) == {"auth_storage": "plaintext"}
    assert solo.plan() == []


def test_owner_mode_keeps_your_login_out_of_the_principals_profile(solo: World) -> None:
    solo.edit(
        "    workspace: https://example.cloud.databricks.com\n",
        "    workspace: https://example.cloud.databricks.com\n    profile: solo-owner\n",
    )
    result = solo.aif("plan", "--only", "host")
    assert result.exit_code == 1
    assert (
        "error: identity.databricks.profile is solo-owner, the profile aif keeps your own "
        "login in, in owner mode"
    ) in result.output


# retiring


def test_retiring_on_linux(applied: World) -> None:
    paths = applied.paths
    worktrees = paths.worktrees(applied.loaded()[0].workspace.clone)
    (worktrees / "w1").mkdir(parents=True)
    ctx = applied.context()
    done = fh.retire(ctx)
    assert done == [
        f"the factory host's systemd unit, {paths.unit}",
        str(paths.host_env),
        str(paths.omnigent_config),
        str(paths.factory_home),
        str(paths.shim),
        str(paths.venv),
        str(applied.clone),
        str(worktrees),
        str(paths.state),
    ]
    assert applied.unit() == Unit()
    calls = [c.args for c in applied.commands.calls if c.args[0] == "systemctl"]
    assert calls[-2:] == [
        ["systemctl", "--user", "disable", "--now", "ai-factory-acme-host.service"],
        ["systemctl", "--user", "daemon-reload"],
    ]
    assert ctx.state.resources.get("host", {}).get("host", {}) == {}
    assert fh.retire(applied.context()) == []


def test_retiring_on_a_mac_keeps_the_host_id(mac: World) -> None:
    mac.applied()
    host_id = mac.host_id()
    done = fh.retire(mac.context(), keep={"host_config"})
    assert str(mac.paths.omnigent_config) not in done
    assert done[0] == f"the factory host's launchd unit, {mac.paths.unit}"
    assert mac.unit() == Unit()
    mac.applied()
    assert mac.host_id() == host_id
    assert [h["host_id"] for h in mac.omnigent.state.hosts] == [host_id]


def test_retiring_leaves_a_clone_that_isnt_the_factorys(applied: World) -> None:
    applied.commands(
        ["git", "remote", "set-url", "origin", "https://github.com/acme/other.git"],
        cwd=applied.clone,
    )
    done = fh.retire(applied.context())
    assert str(applied.clone) not in done
    assert applied.clone.is_dir()


@pytest.mark.parametrize("keep", [(), ("owner_login",)])
def test_retiring_in_owner_mode(solo: World, keep: tuple[str, ...]) -> None:
    solo.applied()
    paths = solo.paths
    cache = paths.factory_home / ".databricks" / "token-cache.json"
    assert cache.is_file()
    assert "[DEFAULT]" in paths.databricks_file.read_text()
    done = fh.retire(solo.context(), keep=keep)
    profile = f"the profile solo-owner in {paths.databricks_file}"
    if keep:
        assert profile not in done
        assert f"{paths.factory_home}, but for your login's token cache" in done
        assert cache.is_file()
        assert [p.name for p in paths.factory_home.iterdir()] == [".databricks"]
        assert "[solo-owner]" in paths.databricks_file.read_text()
    else:
        assert profile in done
        assert str(paths.factory_home) in done
        assert not paths.factory_home.exists()
        assert not paths.databricks_file.exists()


# doctor

WRITABLE = pytest.mark.skipif(os.geteuid() == 0, reason="root can write to any directory")
"""A sandbox's stand-in is a directory its user can't write to."""
SHELL = "/v1/sessions/[^/]+/resources/environments/default/shell"
NO_SANDBOX = (
    "warn",
    "the factory's sessions run in the clone with no Omnigent sandbox, so they can reach "
    "whatever your user can",
    checks.BOUNDARY,
)


@pytest.fixture
def ready(applied: World) -> World:
    """acme's factory host, made and connected, minting for its principal."""
    applied.mints(applied.principal())
    return applied


def kept(sessions: list[Json]) -> Shell:
    """A session's shell, as the fake runs it, that keeps the sessions it ran in."""

    def shell(session: Json, command: str, timeout: int) -> Json:
        sessions.append(dict(session))
        return run_shell(session, command, timeout)

    return shell


def confined(paths: Paths, sh: str = "/bin/sh") -> Shell:
    """A session's shell in a sandbox, as far as the probe can tell: the
    factory's state directory can't be written to."""

    def shell(session: Json, command: str, timeout: int) -> Json:
        mode = stat.S_IMODE(paths.state.stat().st_mode)
        paths.state.chmod(0o500)
        try:
            return run_shell(session, command, timeout, sh)
        finally:
            paths.state.chmod(mode)

    return shell


def answers(
    stdout: str = "", exit_code: int = 0, *, stderr: str = "", timed_out: bool = False
) -> Shell:
    def shell(session: Json, command: str, timeout: int) -> Json:
        out = stdout.format(clone=session["workspace"])
        return {"stdout": out, "stderr": stderr, "exit_code": exit_code, "timed_out": timed_out}

    return shell


def statuses(found: Found) -> list[str]:
    return [status for status, _, _ in found]


def failures(found: Found) -> list[tuple[str, str | None]]:
    return [(message, fix) for status, message, fix in found if status == "fail"]


def test_doctor_checks_nothing_before_apply(acme: World) -> None:
    assert acme.doctor() == {"host": [], "sandbox": [], "services": []}


def test_doctor_passes_the_factory_host(ready: World) -> None:
    paths = ready.paths
    sessions: list[Json] = []
    ready.omnigent.shell = kept(sessions)
    found = ready.doctor()
    assert found["host"] == [
        ("pass", "the factory host acme is connected to http://127.0.0.1:6767", None),
        (
            "pass",
            f"{paths.host_env} gives the factory host its own HOME and config, and a PATH "
            "with the gh shim first, then tmux, git, gh, databricks and claude",
            None,
        ),
        (
            "pass",
            "no per-user gateway setup state for acme.cloud.databricks.com in the factory HOME",
            None,
        ),
        (
            "pass",
            "the factory host's auth_command mints tokens for acme-factory, from the profile "
            f"acme-factory in {paths.databricks_file}",
            None,
        ),
        ("pass", "no plugins, hooks, MCP servers or skills in the factory HOME", None),
    ]
    assert found["sandbox"] == [NO_SANDBOX]
    assert found["services"] == [
        ("pass", "systemd runs the factory host, as ai-factory-acme-host", None)
    ]
    (session,) = sessions
    assert session["host_id"] == ready.host_id()
    assert session["workspace"] == str(ready.clone)
    assert session["title"] == "aif doctor: acme"
    (command,) = ready.omnigent.commands
    assert command.startswith("pwd && ")
    assert ready.omnigent.state.sessions == {}
    assert ready.omnigent.state.agents == {}
    assert not (paths.state / "doctor-probe").exists()
    (upload,) = [
        r for r in ready.omnigent.requests if r.method == "POST" and r.url.path == "/v1/agents"
    ]
    assert upload is not None


def test_doctor_on_a_host_that_isnt_connected(ready: World) -> None:
    log = f"see its log, {ready.paths.host_log}"
    ready.omnigent.connect("acme", ready.host_id(), online=False)
    found = ready.doctor()
    assert found["host"][0] == (
        "fail",
        "the factory host acme isn't connected to http://127.0.0.1:6767",
        log,
    )
    assert statuses(found["host"])[1:] == ["pass"] * 4
    assert found["sandbox"] == [("skip", "not checked: needs the factory host connected", None)]
    ready.omnigent.state.hosts.clear()
    found = ready.doctor()
    assert found["host"][0] == (
        "fail",
        "the factory host acme has never connected to http://127.0.0.1:6767",
        log,
    )
    found = ready.doctor(omnigent=False)
    assert found["host"][0] == (
        "skip",
        "whether the factory host is connected: not checked, since the Omnigent server can't "
        "be read",
        None,
    )
    assert statuses(found["sandbox"]) == ["skip"]


def test_doctor_on_the_hosts_omnigent_config(ready: World) -> None:
    path = fh.config_path(ready.paths)
    text = path.read_text()
    path.write_text(text.replace("name: acme", "name: other"))
    assert ready.doctor()["host"][0] == (
        "fail",
        f"{path} doesn't name the host acme, with its id",
        "run aif apply",
    )
    path.write_text(text.replace("kind: gateway", "kind: key"))
    assert ready.doctor()["host"][0] == (
        "fail",
        f"{path} lacks the provider acme, as aif writes it",
        "run aif apply",
    )
    path.unlink()
    assert ready.doctor()["host"][0] == (
        "fail",
        f"the factory host has no Omnigent config, {path}",
        "run aif apply",
    )
    path.write_text("host: [\n")
    assert statuses(ready.doctor()["host"]) == ["fail"]


def test_doctor_on_host_env(ready: World) -> None:
    paths = ready.paths
    path = paths.host_env
    text = path.read_text()
    path.write_text(text.replace(f"HOME={paths.factory_home}\n", "HOME=/elsewhere\n"))
    assert failures(ready.doctor()["host"]) == [
        (f"{path} doesn't set HOME as aif does", "run aif apply")
    ]
    path.write_text(text.replace(f"PATH={paths.shim.parent}:", "PATH="))
    assert failures(ready.doctor()["host"]) == [
        (f"the PATH in {path} doesn't start with the gh shim's directory", "run aif apply")
    ]
    system = ":" + ":".join(fh.SYSTEM_PATH)
    assert system in text
    path.write_text(text.replace(system, ""))
    (ready.tools / "tmux").unlink()
    (ready.tools / "claude").unlink()
    assert failures(ready.doctor()["host"]) == [
        (
            f"the factory host can't find tmux and claude on the PATH in {path}",
            "install them on your PATH, then run aif apply",
        )
    ]
    path.write_text("export HOME=/x\n")
    assert ready.doctor()["host"][1] == (
        "fail",
        f"{path} can't be read as the shell reads it",
        "delete it, and run aif apply",
    )
    path.unlink()
    assert ready.doctor()["host"][1] == ("fail", f"the factory host has no {path}", "run aif apply")


def test_doctor_on_the_factory_home(ready: World) -> None:
    paths = ready.paths
    paths.shim.write_text('#!/bin/sh\nexec gh "$@"\n')
    fh.codex_config(paths).write_text("allow_login_shell = true\n")
    assert failures(ready.doctor()["host"]) == [
        (f"{paths.shim} isn't acme's gh shim", "run aif apply"),
        (f"{fh.codex_config(paths)} doesn't set allow_login_shell = false", "run aif apply"),
    ]
    ready.applied()
    assert failures(ready.doctor()["host"]) == []


def test_doctor_on_the_hosts_own_tmpdir(acme: World, short_home: Path) -> None:
    acme.home = short_home
    acme.applied()
    acme.mints(acme.principal())
    tmp = acme.paths.tmp
    assert tmp == acme.paths.state / "tmp"
    assert tmp.is_dir()
    tmp.rmdir()
    assert failures(acme.doctor()["host"]) == [
        (f"the factory host's TMPDIR, {tmp}, isn't there", "run aif apply")
    ]
    assert acme.plan() == ["  ~ host  acme  host.env; restarts the host"]
    acme.applied()
    assert tmp.is_dir()


def test_doctor_finds_per_user_gateway_setup_state(ready: World) -> None:
    home = ready.paths.factory_home
    state = '{{"workspace": "https://{}/", "user": "alice"}}\n'
    for name, host in (
        (".gw", "ACME.cloud.databricks.com"),
        (".claude", "acme.cloud.databricks.com"),
        (".other", "other.cloud.databricks.com"),
        ("plain", "acme.cloud.databricks.com"),
    ):
        (home / name).mkdir(exist_ok=True)
        (home / name / "state.json").write_text(state.format(host))
    assert failures(ready.doctor()["host"]) == [
        (
            f"{home / '.gw'} holds per-user gateway setup state for acme.cloud.databricks.com, "
            "whose login Omnigent would use instead of the factory's provider",
            f"remove {home / '.gw'}",
        )
    ]
    shutil.rmtree(home)
    assert (
        "fail",
        f"the factory HOME, {home}, isn't there",
        "run aif apply",
    ) in ready.doctor()["host"]


def test_doctor_on_whom_the_principals_profile_mints_for(ready: World) -> None:
    where = f"the profile acme-factory in {ready.paths.databricks_file}"
    ready.mints(ready.databricks_token)
    assert failures(ready.doctor()["host"]) == [
        (
            f"the factory host's auth_command mints tokens for alice, from {where}, not for "
            "acme-factory",
            "run aif apply",
        )
    ]
    ready.mints("dapi-nobody")
    ((message, fix),) = failures(ready.doctor()["host"])
    assert fix == "run aif apply"
    assert message.startswith(
        f"https://acme.cloud.databricks.com refuses the token the factory host mints from {where}: "
    )
    assert "dapi-nobody" not in message
    ready.mints("")
    assert failures(ready.doctor()["host"]) == [
        (f"the factory host's auth_command mints no token from {where}", "run aif apply")
    ]


def test_doctor_in_owner_mode(solo: World) -> None:
    solo.applied()
    paths = solo.paths
    where = f"the profile solo-owner in {paths.databricks_file}"
    solo.mints(solo.databricks_token)
    found = solo.doctor()
    assert found["host"][1][1].endswith("then tmux, git, gh, databricks, claude and codex")
    assert found["host"][3] == (
        "pass",
        f"the factory host's auth_command mints tokens for you, alice, from {where}",
        None,
    )
    assert found["sandbox"] == [NO_SANDBOX]
    assert found["services"] == [
        ("pass", "launchd runs the factory host, as ai-factory-solo-host", None)
    ]
    solo.mints(solo.databricks.add_user("bob"))
    assert failures(solo.doctor()["host"]) == [
        (
            f"the factory host's auth_command mints tokens for bob, from {where}, not for you, "
            "though inference.identity is owner",
            "run aif apply",
        )
    ]
    assert solo.doctor(databricks=False)["host"][3] == (
        "skip",
        f"whose tokens {where} mints: not checked, since your Databricks login failed",
        None,
    )


CLAUDE_HELPER = ("/bin/sh", "-c", "org-token --for claude")
CODEX_HELPER = ("org-token", "--for", "codex")
MANAGED = (*HOST_CHECKS, "managed")


def _ran(world: World, *helpers: tuple[str, ...]) -> list[tuple[tuple[str, ...], Any, Any]]:
    """The helpers' runs: each one's command, environment and timeout."""
    calls = world.commands.calls
    return [(tuple(c.args), c.env, c.timeout) for c in calls if tuple(c.args) in helpers]


def test_doctor_runs_managed_token_helpers_in_owner_mode(solo: World) -> None:
    claude = solo.root / "Library/Application Support/ClaudeCode/managed-settings.json"
    codex = solo.root / "etc/codex/managed_config.toml"
    claude.parent.mkdir(parents=True)
    claude.write_text('{"apiKeyHelper": "org-token --for claude"}')
    codex.parent.mkdir(parents=True)
    codex.write_text(
        'model_provider = "org"\n[model_providers.org.auth]\n'
        'command = "org-token"\nargs = ["--for", "codex"]\n'
    )
    pinned = [
        (
            "warn",
            f"Claude Code: {claude} pins inference with apiKeyHelper: claude-native agents use "
            "its route and login, not the factory's workspace",
            None,
        ),
        (
            "warn",
            f"Codex: {codex} pins inference with model_provider and model_providers: "
            "codex-native agents use its route and login, not the factory's workspace",
            None,
        ),
    ]
    assert solo.doctor(keys=MANAGED)["managed"] == pinned
    assert _ran(solo, CLAUDE_HELPER, CODEX_HELPER) == []
    solo.applied()
    solo.mints(solo.databricks_token)
    solo.commands.say(CLAUDE_HELPER, "managed-claude-token\n")
    solo.commands.say(CODEX_HELPER, "managed-codex-token\n")
    assert solo.doctor(keys=MANAGED)["managed"] == pinned
    env = fh.parse_host_env(solo.paths.host_env.read_text())
    timeout = checks.HELPER_TIMEOUT
    assert _ran(solo, CLAUDE_HELPER, CODEX_HELPER) == [
        (CLAUDE_HELPER, env, timeout),
        (CODEX_HELPER, env, timeout),
    ]
    assert redact("managed-claude-token, managed-codex-token") == f"{REDACTED}, {REDACTED}"
    gives_none = (
        f"Claude Code: {claude} pins inference with apiKeyHelper, and its token helper gives "
        "no token on the factory host ({}): claude-native agents' turns would fail"
    )
    for code, stdout, why in [
        (1, "half-a-token\n", "it exits 1"),
        (0, "\n", "it prints nothing"),
        (MISSING, "", "its command isn't found"),
        (TIMED_OUT, "", "it didn't finish within 30 seconds"),
    ]:
        solo.commands.say(CLAUDE_HELPER, stdout, code, stderr="no profile for you\n")
        assert solo.doctor(keys=MANAGED)["managed"] == [
            ("fail", gives_none.format(why), checks.UNMANAGED),
            pinned[1],
        ]
    solo.paths.host_env.unlink()
    solo.commands.calls.clear()
    assert solo.doctor(keys=MANAGED)["managed"] == pinned
    assert _ran(solo, CLAUDE_HELPER, CODEX_HELPER) == []


def test_doctor_runs_no_managed_token_helper_in_principal_mode(ready: World) -> None:
    settings = ready.root / "etc/claude-code/managed-settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text('{"apiKeyHelper": "org-token --for claude"}')
    ((status, message, fix),) = ready.doctor(keys=MANAGED)["managed"]
    assert (status, fix) == ("fail", checks.ELSEWHERE)
    assert message.endswith("would run on its route and login, not as the factory's principal")
    assert _ran(ready, CLAUDE_HELPER) == []


def test_doctor_warns_of_what_the_factory_home_gives_every_agent(ready: World) -> None:
    paths = ready.paths
    claude, codex = fh.claude_dir(paths), fh.codex_dir(paths)
    (claude / "settings.json").write_text(
        '{"hooks": {"Stop": []}, "enabledPlugins": {"a@b": true}, "mcpServers": {"x": {}}}\n'
    )
    (claude / ".claude.json").write_text('{"projects": {"/p": {"mcpServers": {"y": {}}}}}\n')
    for directory in (
        claude / "skills" / "s",
        codex / "skills" / ".system",
        paths.factory_home / ".agents" / "skills" / "t",
    ):
        directory.mkdir(parents=True)
    with fh.codex_config(paths).open("a") as config:
        config.write('[mcp_servers.z]\ncommand = "z"\n')
    warned = [(m, f) for s, m, f in ready.doctor()["host"] if s == "warn"]
    fix = "remove them, unless every agent of the factory should have them"
    where = [
        ("hooks", claude / "settings.json"),
        ("plugins", claude / "settings.json"),
        ("MCP servers", claude / "settings.json"),
        ("MCP servers", claude / ".claude.json"),
        ("skills", claude / "skills"),
        ("skills", paths.factory_home / ".agents" / "skills"),
        ("MCP servers", fh.codex_config(paths)),
    ]
    assert warned == [
        (f"the factory HOME has {kind}, in {path}, which the factory's agents load", fix)
        for kind, path in where
    ]
    assert statuses(ready.doctor()["host"])[:4] == ["pass"] * 4


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_doctor_warns_of_sessions_with_no_sandbox(tmp_path: Path, platform: str) -> None:
    world = _world(tmp_path, "acme", platform)
    world.applied()
    world.mints(world.principal())
    assert world.doctor()["sandbox"] == [NO_SANDBOX]
    assert world.omnigent.state.agents == {}


@WRITABLE
def test_doctor_on_a_host_with_no_sandbox(ready: World) -> None:
    ready.edit("  sandbox: default ", "  sandbox: none    ")
    assert ready.doctor()["sandbox"] == [
        ("pass", "a session on the factory host runs in the clone, with no sandbox", None)
    ]
    ready.omnigent.shell = confined(ready.paths)
    confined_too = [
        (
            f"a session on the factory host can't write to {ready.paths.state}, though "
            "aif doctor's agent declares no sandbox",
            f"see the factory host's log, {ready.paths.host_log}",
        )
    ]
    assert failures(ready.doctor()["sandbox"]) == confined_too
    ready.edit("  sandbox: none    ", "  sandbox: default ")
    assert failures(ready.doctor()["sandbox"]) == confined_too


def test_doctor_waits_for_the_sessions_runner(ready: World) -> None:
    ready.sleeps.clear()
    ready.omnigent.fail("POST", SHELL, status=409, times=2)
    assert ready.doctor()["sandbox"] == [NO_SANDBOX]
    assert ready.sleeps == [2.0, 2.0]
    ready.sleeps.clear()
    ready.omnigent.fail("POST", SHELL, status=409, times=3)
    ((message, fix),) = failures(ready.doctor()["sandbox"])
    assert message.startswith(
        "can't run a command in a session of acme-doctor on the factory host: "
    )
    assert fix == f"see the factory host's log, {ready.paths.host_log}"
    assert ready.sleeps == [2.0, 2.0]
    assert ready.omnigent.state.sessions == {}
    assert ready.omnigent.state.agents == {}


def test_doctor_on_what_the_sandbox_probe_prints(ready: World) -> None:
    log = f"see the factory host's log, {ready.paths.host_log}"
    cases = [
        (
            answers("/elsewhere\non\n"),
            f"a session on the factory host runs in /elsewhere, not the clone, {ready.clone}",
            log,
        ),
        (answers("{clone}\nmaybe\n"), "the sandbox probe printed 'maybe', not on or off", log),
        (
            answers(timed_out=True, exit_code=-1),
            "a command didn't finish within 30 seconds in a session on the factory host",
            log,
        ),
        (
            answers(exit_code=1, stderr="sh: 1: no such file\n"),
            "a command fails in a session on the factory host: sh: 1: no such file",
            log,
        ),
    ]
    for shell, message, fix in cases:
        ready.omnigent.shell = shell
        assert ready.doctor()["sandbox"] == [("fail", message, fix)]
    ready.omnigent.shell = answers("{clone}\noff\n")
    assert ready.doctor()["sandbox"] == [NO_SANDBOX]


@WRITABLE
@pytest.mark.parametrize(
    "sh", [s for s in ("/bin/sh", "/bin/dash", "/bin/bash") if os.access(s, os.X_OK)]
)
def test_the_sandbox_probe_in_each_shell(ready: World, sh: str) -> None:
    ready.omnigent.shell = functools.partial(run_shell, sh=sh)
    assert ready.doctor()["sandbox"] == [NO_SANDBOX]
    assert not (ready.paths.state / checks.PROBE).exists()
    ready.omnigent.shell = confined(ready.paths, sh=sh)
    ((message, _),) = failures(ready.doctor()["sandbox"])
    assert message.startswith(f"a session on the factory host can't write to {ready.paths.state}")


def test_doctor_on_a_missing_state_directory(ready: World) -> None:
    shutil.rmtree(ready.paths.state)
    assert ready.doctor()["sandbox"] == [
        (
            "fail",
            f"the factory's state directory, {ready.paths.state}, isn't there",
            "run aif apply",
        )
    ]
    assert ready.omnigent.state.agents == {}


def test_doctor_warns_of_what_it_cant_delete(ready: World) -> None:
    ready.omnigent.shell = answers("{clone}\noff\n")
    ready.omnigent.fail("DELETE", "/v1/sessions/[^/]+", status=404)
    ready.omnigent.fail("DELETE", "/v1/agents/[^/]+", status=409)
    found = ready.doctor()["sandbox"]
    assert found[0] == NO_SANDBOX
    assert statuses(found) == ["warn", "warn"]
    assert found[1] == (
        "warn",
        "can't delete the agent acme-doctor on the Omnigent server",
        "delete it in Omnigent",
    )


def test_doctor_on_the_services(ready: World) -> None:
    label = ready.paths.unit_name
    ready.commands.units[label] = Unit(loaded=True)
    assert ready.doctor()["services"] == [
        (
            "fail",
            f"systemd has the factory host's unit, {label}, but the host isn't running",
            f"see its log, {ready.paths.host_log}, then run aif apply",
        )
    ]
    ready.commands.units[label] = Unit()
    assert failures(ready.doctor()["services"]) == [
        (f"systemd doesn't enable the factory host's unit, {label}", "run aif apply")
    ]
    ready.paths.unit.unlink()
    assert failures(ready.doctor()["services"]) == [
        (f"the factory host has no systemd unit, {ready.paths.unit}", "run aif apply")
    ]


def test_doctor_on_launchds_unit(mac: World) -> None:
    mac.applied()
    mac.mints(mac.principal())
    label = mac.paths.unit_name
    mac.commands.units[label] = Unit()
    assert failures(mac.doctor()["services"]) == [
        (f"launchd hasn't loaded the factory host's unit, {label}", "run aif apply")
    ]
