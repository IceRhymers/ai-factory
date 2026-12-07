"""aif doctor's setup checks on the command line, against the fakes and a
machine of the test's own: each check's passes, warnings, failures and skips,
the output, --json and the exit codes."""

import json
import plistlib
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner, Result

from ai_factory.catalog import FACTORY_TOOLS
from ai_factory.cli import app
from ai_factory.clients import command
from ai_factory.clients.command import MISSING
from ai_factory.doctor.system import System
from ai_factory.provision import envfile, registration
from ai_factory.provision.context import Clients
from ai_factory.provision.paths import Paths
from ai_factory.provision.registration import Registration
from ai_factory.provision.run import Machine
from ai_factory.provision.state import State
from ai_factory.render.bundle import MCP_TOKEN_ENV
from ai_factory.spec.load import load
from ai_factory.spec.model import FactorySpec

from fakes.brain import MCP, FakeBrain, Listener
from fakes.databricks import WORKSPACE, FakeDatabricks
from fakes.github import FakeGitHub
from fakes.omnigent import Agent, FakeOmnigent

runner = CliRunner()

VALID = Path(__file__).parent / "fixtures" / "specs" / "valid"
GB = 2**30
SCOPES = ("repo", "read:org", "workflow")
VERSIONS = {
    ("claude", "--version"): "2.1.325 (Claude Code)",
    ("codex", "--version"): "codex-cli 0.172.0",
    ("git", "--version"): "git version 2.50.1",
    (
        "gh",
        "--version",
    ): "gh version 2.91.0 (2026-04-22)\nhttps://github.com/cli/cli/releases/tag/v2.91.0",
    ("databricks", "--version"): "Databricks CLI v1.21.0",
    ("tmux", "-V"): "tmux 3.6b",
    ("bwrap", "--version"): "bubblewrap 0.8.0",
    ("launchctl", "version"): "Darwin Bootstrapper Version 7.0.0",
    ("systemctl", "--user", "show-environment"): "LANG=C.UTF-8",
    ("loginctl", "show-user", "alice", "--property=Linger"): "Linger=yes",
}
"""What each command the checks run prints on a ready machine."""
CLAUDE_SETTINGS = Path("etc/claude-code/managed-settings.json")
"""Claude Code's managed settings on Linux, under the system's root."""
SECRET_VALUES = ("/opt/org/key-helper", "https://gateway.example.com", "org-only-value")
"""The managed config's values, which doctor never prints."""
FACTORY = "example-org/mini-factory"
MONOREPO = "example-org/mini-monorepo"
"""The monorepo the minimal spec adopts."""
MONOREPO_FILES = {"README.md": "# mini\n"}
MONOREPO_CREATE = f"    name: {MONOREPO}\n    mode: create\n"
PUBLIC_FACTORY = f"    name: {FACTORY}\n    visibility: public\n"


@dataclass
class World:
    """A factory repo, a home, a system root, the fakes, and the machine
    doctor runs on: its platform, user, memory, ports and commands."""

    root: Path
    home: Path
    system: Path
    github: FakeGitHub
    databricks: FakeDatabricks
    omnigent: FakeOmnigent
    platform: str = "linux"
    memory: int | None = 64 * GB
    listening: set[int] = field(default_factory=set)
    commands: dict[tuple[str, ...], command.Result] = field(default_factory=dict)
    real_omnigent: bool = False
    """Whether to call the spec's Omnigent server, not the fake."""
    brains: dict[str, Listener] = field(default_factory=dict)
    """What answers on each `host:port` as the Brain fake has it."""
    brain_calls: list[httpx.Request] = field(default_factory=list)
    """The requests the Brain fake took, oldest first."""

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    def use(self, name: str) -> None:
        """Make the factory repo's spec the fixture `name`."""
        shutil.copy(VALID / f"{name}.yaml", self.spec)

    def edit(self, old: str, new: str) -> None:
        text = self.spec.read_text()
        assert old in text
        self.spec.write_text(text.replace(old, new, 1))

    def say(self, args: tuple[str, ...], stdout: str = "", code: int = 0, stderr: str = "") -> None:
        """What a command prints and exits with."""
        self.commands[args] = command.Result(code, stdout, stderr)

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> command.Result:
        return self.commands.get(tuple(args), command.Result(MISSING, "", ""))

    def clients(self, spec: FactorySpec, profile: str | None) -> Clients:
        return Clients(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=profile,
            transports={
                "github": self.github.transport,
                "databricks": self.databricks.transport,
                **({} if self.real_omnigent else {"omnigent": self.omnigent.transport}),
                "brain": FakeBrain(self.brains.get, self.brain_calls).transport,
            },
            run=self.run,
            databricks_config=self.home / ".databrickscfg",
            sleep=lambda _: None,
        )

    def machine(self) -> Machine:
        system = System(
            self.system,
            "alice",
            self.run,
            lambda: self.memory,
            lambda host, port: port in self.listening,
        )
        return Machine(self.home, self.platform, [], self.clients, system)

    def aif(self, *args: str) -> Result:
        return runner.invoke(app, ["doctor", *args, "--spec", str(self.spec)], obj=self.machine())

    def found(self, check: str) -> list[tuple[str, str]]:
        """One check's results and messages, from --json."""
        return [(c["result"], c["message"]) for c in self.checks() if c["check"] == check]

    def checks(self) -> list[dict[str, Any]]:
        result = self.aif("--json")
        assert result.exit_code in (0, 1), result.output
        checks: list[dict[str, Any]] = json.loads(result.stdout)["checks"]
        return checks

    def fix(self, check: str) -> list[str | None]:
        return [c["fix"] for c in self.checks() if c["check"] == check]

    def file(self, path: Path | str, text: str | bytes) -> Path:
        """A file under the system's root."""
        full = self.system / path
        full.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            full.write_bytes(text)
        else:
            full.write_text(text)
        return full

    def profiles(self, text: str) -> None:
        (self.home / ".databrickscfg").write_text(text)

    def register(self, name: str, spec: str, extra: str = "", *, owner: str = "") -> Path:
        """Another factory, registered on this machine from its own repo: the
        fixture `spec` named `name`, with `extra` top-level YAML."""
        repo = self.root.parent / name
        repo.mkdir()
        text = (VALID / f"{spec}.yaml").read_text()
        text = re.sub(r"^  name: \S+$", f"  name: {name}", text, count=1, flags=re.M)
        if owner:
            text = re.sub(r"^  owner: \S+$", f"  owner: {owner}", text, count=1, flags=re.M)
        (repo / "factory.yaml").write_text(text + extra)
        paths = Paths(name, self.home, self.platform)
        listen = re.search(r"^  listen: (\S+)$", extra, re.M)
        brain = f"http://{listen[1] if listen else '127.0.0.1:6790'}"
        registration.register(paths, Registration(name, repo, brain))
        return repo


@pytest.fixture
def world(tmp_path: Path) -> World:
    root = tmp_path / "mini"
    root.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    system = tmp_path / "system"
    system.mkdir()
    shutil.copy(VALID / "minimal.yaml", root / "factory.yaml")
    github = FakeGitHub(git_root=tmp_path / "git")
    databricks = FakeDatabricks()
    w = World(root, home, system, github, databricks, FakeOmnigent())
    for args, stdout in VERSIONS.items():
        w.say(args, stdout + "\n")
    w.say(("gh", "auth", "token"), github.add_user("alice", scopes=SCOPES) + "\n")
    github.add_org("example-org", owners=("alice",))
    github.add_repo(MONOREPO, files=MONOREPO_FILES)
    w.profiles(f"[mini]\nhost = {WORKSPACE}\ntoken = {databricks.add_user('alice')}\n")
    return w


def _results(found: list[tuple[str, str]]) -> list[str]:
    return [result for result, _ in found]


# the whole run


def test_a_ready_machine_passes(world: World) -> None:
    result = world.aif()
    assert result.exit_code == 0, result.output
    assert result.stdout == "\n".join(
        [
            "Omnigent",
            "  pass  Omnigent 0.24.0 at http://127.0.0.1:6767, with login off and the "
            "features aif needs",
            "",
            "Your logins",
            "  pass  GitHub: logged in to gh as alice, with the scopes aif apply needs",
            "  pass  Databricks: alice at https://example.cloud.databricks.com, "
            "through the profile mini",
            "",
            "Names",
            "  pass  no other factory on this machine uses mini's project prefix, host or "
            "port, and nothing listens on port 6790",
            "  pass  nothing on the Omnigent server but mini's own uses its agent, "
            "automation, project or host names",
            "",
            "GitHub",
            f"  pass  the factory's repos: {FACTORY} to create; {MONOREPO} to adopt",
            "",
            "Managed config",
            "  pass  no org-managed Claude Code config",
            "",
            "Models",
            "  pass  the AI Gateway serves system.ai.claude-opus-4-8 and "
            "system.ai.claude-sonnet-4-6",
            "",
            "Tools",
            "  pass  Claude Code 2.1.325",
            "  pass  git 2.50.1",
            "  pass  gh 2.91.0",
            "  pass  the Databricks CLI 1.21.0",
            "  pass  tmux 3.6b",
            "  pass  bubblewrap 0.8.0",
            "  pass  systemd --user, with lingering on, to run the factory's services",
            "",
            "The machine",
            "  pass  mini: 13 sessions at once (max_concurrent, and the automations) and 20 "
            "worktrees (max_worktrees), needing about 7.0 GB of memory, of this machine's 64.0 GB",
            "",
            "mini: 16 passed.",
            "",
        ]
    )
    assert not (world.root / ".aif").exists()


def test_json(world: World) -> None:
    world.say(("tmux", "-V"), "tmux 3.2a\n")
    world.memory = 4 * GB
    result = world.aif("--json")
    assert result.exit_code == 1, result.output
    data = json.loads(result.stdout)
    assert data["factory"] == "mini"
    assert data["passed"] is False
    assert [c["check"] for c in data["checks"]][:3] == ["omnigent", "logins", "logins"]
    assert {c["check"] for c in data["checks"]} == {
        "omnigent",
        "logins",
        "names",
        "github",
        "managed",
        "models",
        "tools",
        "machine",
    }
    assert all(set(c) == {"check", "result", "message", "fix"} for c in data["checks"])
    tmux = next(c for c in data["checks"] if "tmux" in c["message"])
    assert tmux == {
        "check": "tools",
        "result": "fail",
        "message": "tmux is 3.2a; aif needs 3.3 or newer",
        "fix": "upgrade tmux to 3.3 or newer",
    }
    machine = next(c for c in data["checks"] if c["check"] == "machine")
    assert machine["result"] == "warn"


def test_the_summary_counts_each_result(world: World) -> None:
    world.omnigent.info["accounts_enabled"] = True
    world.memory = None
    result = world.aif()
    assert result.exit_code == 1
    assert result.stdout.splitlines()[-1] == (
        "mini: 1 failed, 1 warning, 13 passed, 1 not checked."
    )
    assert "        fix: use an Omnigent server with login off" in result.stdout


def test_an_invalid_spec_exits_2(world: World) -> None:
    world.edit("  owner: alice\n", "")
    result = world.aif()
    assert result.exit_code == 2
    assert "trust" in result.stderr
    assert not world.github.requests and not world.omnigent.requests


def test_a_spec_that_cant_be_read_exits_2(world: World) -> None:
    world.spec.unlink()
    assert world.aif().exit_code == 2
    result = runner.invoke(
        app, ["doctor", "--spec", "factory.yaml", "--factory", "mini"], obj=world.machine()
    )
    assert result.exit_code == 2
    assert "--spec and --factory both name the spec" in result.stderr


def test_a_broken_state_file_exits_1(world: World) -> None:
    (world.root / ".aif").mkdir()
    (world.root / ".aif" / "state.json").write_text("{")
    result = world.aif()
    assert result.exit_code == 1
    assert "state.json isn't valid JSON" in result.stderr
    assert "fix: delete it" in result.stderr


def test_doctor_by_factory_name(world: World) -> None:
    paths = Paths("mini", world.home, world.platform)
    registration.register(paths, Registration.of(_spec(world), world.root))
    result = runner.invoke(app, ["doctor", "--factory", "mini"], obj=world.machine())
    assert result.exit_code == 0, result.output


def _spec(world: World) -> FactorySpec:
    spec = load(world.spec).spec
    assert spec is not None
    return spec


# Omnigent


def test_omnigent_unreachable(world: World) -> None:
    world.omnigent.fail("GET", "/v1/info", status=None, times=100)
    found = world.found("omnigent")
    assert _results(found) == ["fail"]
    assert found[0][1].startswith("can't read the Omnigent server at http://127.0.0.1:6767: ")
    assert world.fix("omnigent") == ["start the server, or set omnigent.server to its URL"]
    names = world.found("names")
    assert names[-1] == (
        "skip",
        "the names on the Omnigent server: not checked, since it can't be read",
    )


def test_omnigent_answers_with_something_else(world: World) -> None:
    world.omnigent.fail("GET", "/v1/info", status=200, body=["not", "info"])
    assert world.found("omnigent") == [
        (
            "fail",
            "http://127.0.0.1:6767 answered /v1/info with something other than Omnigent's info",
        )
    ]


def test_omnigent_too_old(world: World) -> None:
    world.omnigent.info["server_version"] = "0.23.0"
    assert world.found("omnigent") == [
        (
            "fail",
            "the Omnigent server at http://127.0.0.1:6767 is 0.23.0; aif needs 0.24 or newer",
        )
    ]
    del world.omnigent.info["server_version"]
    assert world.found("omnigent")[0][1].endswith(
        "doesn't say its version; aif needs 0.24 or newer"
    )


def test_omnigent_newer_passes(world: World) -> None:
    world.omnigent.info["server_version"] = "1.2.0"
    assert _results(world.found("omnigent")) == ["pass"]


def test_omnigent_lacks_features(world: World) -> None:
    info = world.omnigent.info
    info["features"] = {"automations_v2": True}
    info["archive_worktree_cleanup"] = False
    assert world.found("omnigent") == [
        (
            "fail",
            "the Omnigent server at http://127.0.0.1:6767 lacks session_orchestration and "
            "archive_worktree_cleanup in /v1/info",
        )
    ]
    assert _results(world.found("names"))[-1] == "pass"


def test_omnigent_features_under_features(world: World) -> None:
    info = world.omnigent.info
    moved = ("automations_enabled", "inbox_items_available", "archive_worktree_cleanup")
    info["features"] = {"session_orchestration": True, **{key: info.pop(key) for key in moved}}
    assert _results(world.found("omnigent")) == ["pass"]


def test_omnigent_with_login_on(world: World) -> None:
    world.omnigent.info["accounts_enabled"] = True
    assert world.found("omnigent") == [
        (
            "fail",
            "the Omnigent server at http://127.0.0.1:6767 has login on (accounts_enabled); "
            "M1 supports login off only",
        )
    ]
    assert _results(world.found("names"))[-1] == "skip"
    assert world.omnigent.calls() == ["GET /v1/info"] * 2


@pytest.mark.omnigent_server
def test_omnigent_and_names_against_a_real_server(world: World, omnigent_server: str) -> None:
    world.edit("trust:\n", f"omnigent:\n  server: {omnigent_server}\n\ntrust:\n")
    world.real_omnigent = True
    (omnigent,) = world.found("omnigent")
    assert omnigent[0] == "pass", omnigent
    assert omnigent[1].startswith("Omnigent 0.24.")
    assert _results(world.found("names")) == ["pass", "pass"]


# your logins


def test_github_lacking_scopes(world: World) -> None:
    world.say(("gh", "auth", "token"), world.github.add_user("alice", scopes=("gist", "repo")))
    assert world.found("logins")[0] == (
        "fail",
        "GitHub: your gh login, alice, lacks the read:org and workflow scopes that aif apply needs",
    )
    assert world.fix("logins")[0] == "run gh auth refresh --scopes read:org,workflow"


def test_github_scopes_that_include_another(world: World) -> None:
    token = world.github.add_user("alice", scopes=("repo", "admin:org", "workflow"))
    world.say(("gh", "auth", "token"), token)
    assert _results(world.found("logins")) == ["pass", "pass"]


def test_github_token_with_no_scopes_listed(world: World) -> None:
    world.say(("gh", "auth", "token"), world.github.add_user("alice", fine_grained=True))
    assert world.found("logins")[0] == (
        "warn",
        "GitHub: logged in to gh as alice, with a token whose scopes GitHub doesn't list",
    )


def test_github_without_gh(world: World) -> None:
    del world.commands[("gh", "auth", "token")]
    assert world.found("logins")[0] == ("fail", "GitHub: the GitHub CLI (gh) isn't installed")
    world.say(("gh", "auth", "token"), code=1, stderr="not logged in")
    assert world.found("logins")[0] == ("fail", "GitHub: gh has no login")
    assert world.fix("logins")[0] == "run gh auth login"


def test_github_refuses_the_token(world: World) -> None:
    world.say(("gh", "auth", "token"), "gho_unknown")
    assert world.found("logins")[0] == ("fail", "GitHub: GitHub refused your gh login's token")


def test_databricks_without_a_profile(world: World) -> None:
    (world.home / ".databrickscfg").unlink()
    found = world.found("logins")
    assert found[1][0] == "fail"
    assert found[1][1].startswith("Databricks: there is no Databricks config file at ")
    assert world.found("models") == [("skip", "not checked: needs your Databricks login")]


def test_databricks_refuses_the_token(world: World) -> None:
    world.profiles(f"[work]\nhost = {WORKSPACE}\ntoken = dapi-revoked\n")
    assert world.found("logins")[1] == (
        "fail",
        "Databricks: https://example.cloud.databricks.com refused the token of your profile work",
    )
    assert world.fix("logins")[1] == "run databricks auth login --profile work"
    assert _results(world.found("models")) == ["skip"]


def test_databricks_unreachable(world: World) -> None:
    world.databricks.fail("GET", ".*/Me", status=None, times=100)
    found = world.found("logins")
    assert found[1][1].startswith("Databricks: can't reach https://example.cloud.databricks.com: ")


def test_databricks_profile_option(world: World) -> None:
    mine = world.databricks.add_user("alice")
    world.profiles(
        f"[one]\nhost = {WORKSPACE}\ntoken = {mine}\n\n[two]\nhost = {WORKSPACE}\ntoken = {mine}\n"
    )
    assert world.found("logins")[1] == (
        "fail",
        "Databricks: 2 Databricks profiles point at https://example.cloud.databricks.com: one, two",
    )
    result = world.aif("--json", "--databricks-profile", "two")
    data = json.loads(result.stdout)
    assert data["checks"][2]["message"].endswith("through the profile two")


# names


def test_another_factory_with_the_same_names(world: World) -> None:
    world.register("other", "minimal", "omnigent:\n  project_prefix: mini\n  host: mini\n")
    assert world.found("names")[:3] == [
        ("fail", "other, on the same Omnigent server, uses the project prefix 'mini' too"),
        ("fail", "other, on the same Omnigent server, uses the host name mini too"),
        ("fail", "other's Brain uses port 6790 too"),
    ]
    assert world.fix("names")[2] == "set brain.listen to another port, such as 127.0.0.1:6791"


def test_another_factory_on_another_server(world: World) -> None:
    world.register(
        "other",
        "minimal",
        "omnigent:\n  server: http://omnigent.example.com:6767\n  project_prefix: mini\n"
        "  host: mini\nbrain:\n  listen: 127.0.0.1:6791\n",
    )
    assert _results(world.found("names")) == ["pass", "pass"]


def test_the_same_server_written_differently(world: World) -> None:
    world.register(
        "other",
        "minimal",
        "omnigent:\n  server: http://127.0.0.1:6767/\n  project_prefix: mini\n"
        "brain:\n  listen: 127.0.0.1:6791\n",
    )
    assert world.found("names")[0] == (
        "fail",
        "other, on the same Omnigent server, uses the project prefix 'mini' too",
    )


def test_another_factory_that_cant_be_read(world: World) -> None:
    repo = world.register("other", "minimal")
    (repo / "factory.yaml").write_text("spec_version: 1\n")
    found = world.found("names")
    assert found[0][0] == "warn"
    assert found[0][1].startswith("can't compare names with other, registered on this machine: ")
    assert found[0][1].endswith("isn't a valid spec")
    gone = Paths("other", world.home, world.platform).registration
    assert world.fix("names")[0] == f"fix its spec; if that factory is gone, delete {gone}"


def test_a_registration_whose_spec_was_renamed(world: World) -> None:
    repo = world.register("other", "minimal")
    spec = repo / "factory.yaml"
    spec.write_text(spec.read_text().replace("  name: other\n", "  name: renamed\n", 1))
    found = world.found("names")
    assert found[0][0] == "warn"
    assert found[0][1].endswith("now names the factory renamed")


def test_the_name_registered_to_another_repo(world: World) -> None:
    elsewhere = world.root.parent / "elsewhere"
    elsewhere.mkdir()
    paths = Paths("mini", world.home, world.platform)
    registration.register(paths, Registration("mini", elsewhere, "http://127.0.0.1:6790"))
    found = world.found("names")
    assert found[0] == ("fail", f"the factory name mini is registered to {elsewhere}")


def test_something_on_the_brains_port(world: World) -> None:
    world.listening = {6790, 6791}
    world.register("other", "minimal", "brain:\n  listen: 127.0.0.1:6792\n")
    assert world.found("names")[0] == (
        "fail",
        "something already listens on 127.0.0.1:6790, the Brain's address",
    )
    assert world.fix("names")[0] == "set brain.listen to a free port, such as 127.0.0.1:6793"


def test_names_taken_on_the_server(world: World) -> None:
    state = world.omnigent.state
    state.agents["agent_1"] = Agent(
        {"id": "agent_1", "object": "agent", "name": "mini-builder"}, ""
    )
    state.agents["agent_2"] = Agent(
        {"id": "agent_2", "object": "agent", "name": "mini-foreman"}, ""
    )
    state.agents["agent_3"] = Agent({"id": "agent_3", "object": "agent", "name": "minibuilder"}, "")
    state.tasks["task_1"] = {"id": "task_1", "object": "scheduled_task", "name": "mini:tick"}
    state.tasks["task_2"] = {"id": "task_2", "object": "scheduled_task", "name": "minix:tick"}
    state.projects["proj_1"] = {"id": "proj_1", "object": "project", "name": "mini · Build"}
    world.omnigent.add_host("mini")
    assert world.found("names")[1:] == [
        (
            "fail",
            "the Omnigent server already has 2 agents named mini-builder and mini-foreman, "
            "not made by mini's apply, which would replace them",
        ),
        (
            "fail",
            "the Omnigent server already has 1 automation named mini:tick, "
            "not made by mini's apply",
        ),
        (
            "fail",
            "the Omnigent server already has 1 project named 'mini · Build', "
            "not made by mini's apply",
        ),
        (
            "fail",
            "a host named mini that isn't mini's own is connected to the Omnigent server",
        ),
    ]


def test_names_on_the_server_that_are_the_factorys_own(world: World) -> None:
    state = world.omnigent.state
    state.agents["agent_1"] = Agent(
        {"id": "agent_1", "object": "agent", "name": "mini-builder"}, ""
    )
    state.tasks["task_1"] = {"id": "task_1", "object": "scheduled_task", "name": "mini:tick"}
    state.projects["proj_1"] = {"id": "proj_1", "object": "project", "name": "mini · Build"}
    host = world.omnigent.add_host("mini")
    mine = State.load(world.root, "mini")
    mine.put("omnigent", "agent", "mini-builder", {"id": "agent_1"})
    mine.put("omnigent", "automation", "mini:tick", {"id": "task_1"})
    mine.put("omnigent", "project", "mini · Build", {"id": "proj_1"})
    mine.put("host", "host", "mini", {"id": host})
    mine.save()
    assert _results(world.found("names")) == ["pass", "pass"]
    mine.put("omnigent", "agent", "mini-builder", {"id": "agent_9"})
    mine.save()
    assert _results(world.found("names")) == ["pass", "fail"]


def test_an_offline_host_with_the_name(world: World) -> None:
    world.omnigent.add_host("mini", online=False)
    world.omnigent.add_host("other")
    assert world.found("names")[1] == (
        "warn",
        "the Omnigent server lists an offline host named mini that isn't mini's own. "
        "A retired factory's host stays listed, so this may be harmless",
    )


# GitHub


def test_github_skips_without_a_gh_login(world: World) -> None:
    del world.commands[("gh", "auth", "token")]
    assert world.found("github") == [
        ("skip", "the factory's repos: not checked, since your gh login failed")
    ]


def test_github_outside_the_org(world: World) -> None:
    world.github.accounts["example-org"].members.clear()
    assert world.found("github") == [
        ("fail", "you (alice) aren't a member of example-org, so you can't create its repos"),
        ("fail", f"{MONOREPO} doesn't exist, so the factory can't adopt it"),
    ]
    assert world.fix("github") == [
        "ask an owner of example-org to add you",
        "create it with a main branch, or set repos.monorepo.mode: create",
    ]
    assert world.aif().exit_code == 1


def test_github_with_a_pending_invitation(world: World) -> None:
    org = world.github.accounts["example-org"]
    org.members.clear()
    org.invited.add("alice")
    world.github.add_repo(MONOREPO.replace("mini-", "public-"), private=False)
    world.edit(MONOREPO, MONOREPO.replace("mini-", "public-"))
    assert world.found("github") == [
        ("fail", "you (alice) are invited to example-org, but aren't a member yet"),
        ("fail", "example-org/public-monorepo has no main branch, so the factory can't adopt it"),
    ]
    assert world.fix("github")[0] == (
        "accept the invitation at https://github.com/orgs/example-org/invitation"
    )


def test_github_owner_that_cant_own_the_repos(world: World) -> None:
    world.edit("example-org/mini-factory", "bob/mini-factory")
    world.edit("example-org/mini-monorepo", "bob/mini-monorepo")
    assert world.found("github")[0] == (
        "fail",
        "there is no GitHub account bob to own the factory's repos",
    )
    world.github.add_user("bob")
    assert world.found("github")[0] == (
        "fail",
        "bob is another user's account, where you can't create repos",
    )


def test_github_a_factory_repo_that_isnt_the_factorys(world: World) -> None:
    world.github.add_repo(FACTORY)
    assert world.found("github") == [
        ("fail", f"{FACTORY} already exists, and isn't this factory's repo")
    ]
    assert world.fix("github") == [
        "name a new repo in repos.factory.name; or, if this checkout is that repo's, run "
        f"git remote add origin https://github.com/{FACTORY}.git"
    ]
    _origin(world, f"git@github.com:{FACTORY}.git")
    assert world.found("github") == [
        ("pass", f"the factory's repos: {FACTORY} the factory's own; {MONOREPO} to adopt")
    ]


def test_github_the_factorys_own_repos(world: World) -> None:
    factory = world.github.add_repo(FACTORY)
    state = State.load(world.root, "mini")
    state.put("github", "repo", FACTORY, {"id": factory["id"]})
    state.put("github", "repo", MONOREPO, {"id": world.github.repos[MONOREPO].data["id"]})
    state.save()
    assert world.found("github") == [
        ("pass", f"the factory's repos: {FACTORY} the factory's own; {MONOREPO} the factory's own")
    ]


def test_github_an_origin_that_isnt_the_factory_repo(world: World) -> None:
    _origin(world, "https://someone:secret-value@github.com/example-org/other.git")
    assert world.found("github") == [
        (
            "fail",
            "this factory repo's origin is https://github.com/example-org/other.git, "
            f"not {FACTORY}",
        )
    ]
    assert "secret-value" not in world.aif().output


def test_github_a_monorepo_to_create_that_exists(world: World) -> None:
    world.edit(f"    name: {MONOREPO}\n", MONOREPO_CREATE)
    assert world.found("github") == [
        ("fail", f"{MONOREPO} already exists, and isn't this factory's repo")
    ]


def test_github_a_monorepo_without_its_base_branch(world: World) -> None:
    world.github.seed(MONOREPO, MONOREPO_FILES, branch="trunk")
    world.github.git(MONOREPO, "symbolic-ref", "HEAD", "refs/heads/trunk")
    world.github.git(MONOREPO, "update-ref", "-d", "refs/heads/main")
    world.github.repos[MONOREPO].data["default_branch"] = "trunk"
    assert world.found("github") == [
        ("fail", f"{MONOREPO} has no main branch, so the factory can't adopt it")
    ]
    assert world.fix("github") == [
        "push a main branch, or set pipeline.base_branch to its default branch, trunk"
    ]


def test_github_free_has_no_rulesets_for_private_repos(world: World) -> None:
    world.github.accounts["example-org"].plan = "free"
    assert world.found("github") == [
        (
            "warn",
            f"{name} is private, and GitHub Free has no rulesets for private repos, so nothing "
            "protects its main branch",
        )
        for name in (FACTORY, MONOREPO)
    ]
    assert world.fix("github")[0] == (
        f"upgrade example-org to GitHub Team, or make {FACTORY} public; then run aif apply again"
    )
    world.edit(f"    name: {FACTORY}\n", PUBLIC_FACTORY)
    assert _results(world.found("github")) == ["warn"]
    assert world.aif().exit_code == 0


def test_github_a_monorepo_you_cant_administer(world: World) -> None:
    world.github.accounts["example-org"].members["alice"] = "member"
    world.github.repos[MONOREPO].collaborators["alice"] = "push"
    assert world.found("github") == [
        (
            "warn",
            f"you aren't an admin of {MONOREPO}, so aif apply waits for one to set its "
            "rulesets or settings",
        )
    ]
    assert world.fix("github") == [
        f"ask an admin of {MONOREPO} to make you an admin of it: "
        f"https://github.com/{MONOREPO}/settings/access"
    ]


def _origin(world: World, url: str) -> None:
    """Make the factory repo a checkout whose origin is `url`."""
    world.say(("git", "rev-parse", "--show-toplevel"), f"{world.root}\n")
    world.say(("git", "config", "--get", "remote.origin.url"), url + "\n")


# managed config


def _claude_settings() -> str:
    return json.dumps(
        {
            "apiKeyHelper": SECRET_VALUES[0],
            "env": {
                "ANTHROPIC_BASE_URL": SECRET_VALUES[1],
                "CLAUDE_CODE_USE_BEDROCK": "1",
                "DISABLE_AUTOUPDATER": "1",
                "OTEL_EXPORTER_OTLP_ENDPOINT": SECRET_VALUES[2],
            },
            "permissions": {"disableBypassPermissionsMode": "disable", "deny": ["Bash(curl:*)"]},
            "hooks": {"PreToolUse": []},
        }
    )


def test_managed_config_in_principal_mode(world: World) -> None:
    world.file(CLAUDE_SETTINGS, _claude_settings())
    result = world.aif()
    assert result.exit_code == 1
    where = f"Claude Code: {world.system / CLAUDE_SETTINGS}"
    assert world.found("managed") == [
        (
            "fail",
            f"{where} pins inference with apiKeyHelper, env.ANTHROPIC_BASE_URL and "
            "env.CLAUDE_CODE_USE_BEDROCK: claude-native agents would run on its route and "
            "login, not as the factory's principal",
        ),
        (
            "fail",
            f"{where} turns bypass mode off with permissions.disableBypassPermissionsMode: "
            "claude-native agents run in auto, not bypassPermissions",
        ),
        (
            "warn",
            f"{where} also sets permissions.deny, hooks and 2 env variables for every "
            "claude-native agent",
        ),
    ]
    fix = world.fix("managed")[0]
    assert fix is not None and "inference.identity: owner" in fix
    for value in SECRET_VALUES:
        assert value not in result.output


def test_managed_config_in_owner_mode(world: World) -> None:
    world.use("owner")
    world.say(("gh", "auth", "token"), world.github.add_user("dana", scopes=SCOPES))
    world.github.add_repo("dana/solo-app", files=MONOREPO_FILES)
    world.file(CLAUDE_SETTINGS, _claude_settings())
    world.file(
        "etc/codex/managed_config.toml",
        f'model_provider = "org"\napproval_policy = "on-request"\nmodel = "{SECRET_VALUES[2]}"\n'
        f'[model_providers.org]\nbase_url = "{SECRET_VALUES[1]}"\n',
    )
    world.file("etc/codex/requirements.toml", 'allowed_sandbox_modes = ["read-only"]\n')
    result = world.aif()
    assert result.exit_code == 0, result.output
    found = world.found("managed")
    assert _results(found) == ["warn"] * 7
    codex = f"Codex: {world.system / 'etc/codex/managed_config.toml'}"
    assert found[3:6] == [
        (
            "warn",
            f"{codex} pins inference with model_provider and model_providers: codex-native "
            "agents use its route and login, not the factory's workspace",
        ),
        (
            "warn",
            f"{codex} turns bypass mode off with approval_policy: codex-native agents run "
            "with the approvals and sandbox it allows",
        ),
        ("warn", f"{codex} also sets model for every codex-native agent"),
    ]
    requirements = f"Codex: {world.system / 'etc/codex/requirements.toml'}"
    assert found[6][1].startswith(
        f"{requirements} turns bypass mode off with allowed_sandbox_modes"
    )
    for value in SECRET_VALUES:
        assert value not in result.output


def test_managed_config_of_an_unused_harness(world: World) -> None:
    world.file("etc/codex/managed_config.toml", 'model_provider = "org"\n')
    assert world.found("managed") == [("pass", "no org-managed Claude Code config")]


def test_managed_config_that_cant_be_read(world: World) -> None:
    world.file(CLAUDE_SETTINGS, "{")
    where = f"Claude Code: {world.system / CLAUDE_SETTINGS}"
    assert world.found("managed") == [
        ("fail", f"{where} can't be read (it isn't valid JSON (line 1)), so it may pin inference")
    ]
    world.edit("inference:\n", "inference:\n  identity: owner\n")
    assert world.found("managed") == [
        ("warn", f"{where} can't be read (it isn't valid JSON (line 1))")
    ]


def test_managed_config_that_sets_nothing(world: World) -> None:
    world.file(CLAUDE_SETTINGS, "{}")
    where = f"Claude Code: {world.system / CLAUDE_SETTINGS}"
    assert world.found("managed") == [("pass", f"{where} sets nothing")]


def test_managed_preferences_on_a_mac(world: World) -> None:
    world.platform = "darwin"
    prefs = world.file(
        "Library/Managed Preferences/alice/com.anthropic.claudecode.plist",
        plistlib.dumps({"forceLoginMethod": "console", "env": {"DISABLE_AUTOUPDATER": "1"}}),
    )
    world.file(CLAUDE_SETTINGS, _claude_settings())
    assert world.found("managed") == [
        (
            "fail",
            f"Claude Code: {prefs} pins inference with forceLoginMethod: claude-native agents "
            "would run on its route and login, not as the factory's principal",
        ),
        (
            "warn",
            f"Claude Code: {prefs} also sets 1 env variable for every claude-native agent",
        ),
    ]
    assert _results(world.found("tools"))[-1] == "pass"
    assert world.found("tools")[-1][1] == "launchd, to run the factory's services"


# models


def test_a_model_the_gateway_doesnt_serve(world: World) -> None:
    world.edit("strong: system.ai.claude-opus-4-8", "strong: system.ai.claude-opus-4-9")
    assert world.found("models") == [
        (
            "fail",
            "the AI Gateway doesn't serve system.ai.claude-opus-4-9 (inference.models.strong)",
        )
    ]
    assert world.fix("models") == [
        "set it to a model the AI Gateway serves, such as system.ai.claude-opus-4-8"
    ]


def test_a_model_an_automation_names(world: World) -> None:
    world.edit(
        "trust:\n", "automations:\n  janitor: {model: system.ai.nothing-like-it}\n\ntrust:\n"
    )
    assert world.found("models") == [
        (
            "fail",
            "the AI Gateway doesn't serve system.ai.nothing-like-it (automations.janitor.model)",
        )
    ]
    assert world.fix("models") == ["set it to a model the AI Gateway serves"]


def test_a_model_without_the_harness_route(world: World) -> None:
    world.databricks.models[1]["api_types"] = ["openai/v1/chat/completions"]
    assert world.found("models") == [
        (
            "warn",
            "system.ai.claude-sonnet-4-6 doesn't list anthropic/v1/messages, the route "
            "claude-native uses, in its api_types (roles.foreman, roles.release and "
            "roles.janitor)",
        )
    ]


def test_an_automation_model_on_the_role_harness(world: World) -> None:
    world.use("codex")
    world.say(("gh", "auth", "token"), world.github.add_user("carol", scopes=SCOPES))
    world.databricks.models.append(
        {"query_name": "system.ai.gpt-6-1-mini", "api_types": ["codex/v1/responses"]}
    )
    world.databricks.models[2]["api_types"] = []
    found = world.found("models")
    assert found == [
        (
            "warn",
            "system.ai.gpt-6-1 doesn't list codex/v1/responses, the route codex-native uses, "
            "in its api_types (roles.builder, roles.reviewer, roles.tester, roles.ci_medic, "
            "roles.clarifier, roles.intake, roles.product and automations.release)",
        )
    ]


# tools


def test_a_missing_tool(world: World) -> None:
    del world.commands[("tmux", "-V")]
    assert ("fail", "tmux isn't installed, or isn't on PATH") in world.found("tools")


def test_a_tool_that_fails(world: World) -> None:
    world.say(("git", "--version"), code=1, stderr="xcrun: error: invalid active developer path\n")
    assert (
        "fail",
        "git --version failed: xcrun: error: invalid active developer path",
    ) in world.found("tools")


def test_codex_too_old(world: World) -> None:
    world.use("codex")
    world.say(("gh", "auth", "token"), world.github.add_user("carol", scopes=SCOPES))
    world.say(("codex", "--version"), "codex-cli 0.145.2\n")
    found = world.found("tools")
    assert found[0] == ("fail", "Codex is 0.145.2; aif needs 0.146 or newer")
    assert "claude" not in json.dumps(found).lower()


def test_tmux_versions(world: World) -> None:
    world.say(("tmux", "-V"), "tmux next-3.9\n")
    assert ("pass", "tmux 3.9") in world.found("tools")
    world.say(("tmux", "-V"), "tmux master\n")
    assert ("fail", "tmux is of an unknown version; aif needs 3.3 or newer") in world.found("tools")


def test_bubblewrap_on_linux(world: World) -> None:
    del world.commands[("bwrap", "--version")]
    assert (
        "fail",
        "bubblewrap isn't installed, or isn't on PATH, so with agents.sandbox: default no "
        "session on this host starts its terminal",
    ) in world.found("tools")
    assert (
        "install bubblewrap, or set agents.sandbox: none where a container or VM is the boundary"
        in world.fix("tools")
    )
    world.edit("trust:\n", "agents:\n  sandbox: none\n\ntrust:\n")
    assert all("bubblewrap" not in message for _, message in world.found("tools"))
    assert world.aif().exit_code == 0


def test_bubblewrap_that_fails(world: World) -> None:
    world.say(("bwrap", "--version"), code=1, stderr="bwrap: error while loading libcap.so.2\n")
    assert (
        "fail",
        "bwrap --version failed: bwrap: error while loading libcap.so.2, so with "
        "agents.sandbox: default no session on this host starts its terminal",
    ) in world.found("tools")


def test_no_bubblewrap_on_a_mac(world: World) -> None:
    world.platform = "darwin"
    del world.commands[("bwrap", "--version")]
    assert all("bubblewrap" not in message for _, message in world.found("tools"))


def test_systemd(world: World) -> None:
    world.say(("loginctl", "show-user", "alice", "--property=Linger"), "Linger=no\n")
    assert world.found("tools")[-1] == (
        "fail",
        "lingering is off for alice, so its services stop when it logs out",
    )
    assert world.fix("tools")[-1] == "run loginctl enable-linger alice"
    world.say(("systemctl", "--user", "show-environment"), code=1, stderr="Failed to connect")
    assert world.found("tools")[-1] == ("fail", "systemd --user isn't running for alice")
    del world.commands[("systemctl", "--user", "show-environment")]
    assert world.found("tools")[-1] == ("fail", "there is no systemd to run the factory's services")


def test_launchd(world: World) -> None:
    world.platform = "darwin"
    assert world.found("tools")[-1] == ("pass", "launchd, to run the factory's services")
    del world.commands[("launchctl", "version")]
    assert world.found("tools")[-1][0] == "fail"


# the machine


def test_not_enough_memory(world: World) -> None:
    world.memory = 6 * GB
    assert world.found("machine") == [
        (
            "warn",
            "mini: 13 sessions at once (max_concurrent, and the automations) and 20 worktrees "
            "(max_worktrees), needing about 7.0 GB of memory, more than this machine's 6.0 GB",
        )
    ]
    assert world.aif().exit_code == 0


def test_memory_that_cant_be_read(world: World) -> None:
    world.memory = None
    assert world.found("machine")[0][1].endswith("; how much this machine has can't be read")


def test_a_containers_memory_limit(world: World) -> None:
    world.file("sys/fs/cgroup/memory.max", f"{4 * GB}\n")
    assert world.found("machine")[0][1].endswith("more than this machine's 4.0 GB")


def test_every_factory_here_counts(world: World) -> None:
    world.register("other", "owner", "brain:\n  listen: 127.0.0.1:6791\n")
    found = world.found("machine")
    assert found == [
        (
            "pass",
            "the 2 factories here: 24 sessions at once (max_concurrent, and the automations) "
            "and 40 worktrees (max_worktrees), needing about 13.0 GB of memory, of this "
            "machine's 64.0 GB",
        ),
        (
            "warn",
            "mini (alice) and other (dana) share this Unix user but have different owners, and "
            "each factory's agents could read the others' credentials",
        ),
    ]


def test_owners_compare_without_case(world: World) -> None:
    world.register("other", "minimal", "brain:\n  listen: 127.0.0.1:6791\n", owner="Alice")
    assert _results(world.found("machine")) == ["pass"]


# the system


def test_system_memory(tmp_path: Path) -> None:
    system = System(tmp_path, "alice", physical_memory=lambda: 8 * GB)
    assert system.memory() == 8 * GB
    limit = tmp_path / "sys" / "fs" / "cgroup" / "memory.max"
    limit.parent.mkdir(parents=True)
    limit.write_text("max\n")
    assert system.memory() == 8 * GB
    limit.write_text(f"{2 * GB}\n")
    assert system.memory() == 2 * GB
    assert System(tmp_path, "alice", physical_memory=lambda: None).memory() == 2 * GB


# the Brain


def _brain_up(world: World) -> Paths:
    """The Brain's unit, enabled and active, and the Brain answering."""
    paths = Paths("mini", world.home, world.platform)
    paths.brain_unit.parent.mkdir(parents=True, exist_ok=True)
    paths.brain_unit.write_text("[Unit]\n")
    unit = "ai-factory-mini.service"
    world.say(("systemctl", "--user", "is-enabled", unit), "enabled\n")
    world.say(("systemctl", "--user", "is-active", unit), "active\n")
    world.brains["127.0.0.1:6790"] = Listener("mini", paths.venv)
    world.listening = {6790}
    envfile.update(paths.env, {MCP_TOKEN_ENV: MCP})
    return paths


def test_no_brain_until_apply_makes_it(world: World) -> None:
    assert world.found("brain") == []


def test_a_running_brain(world: World) -> None:
    _brain_up(world)
    assert world.found("brain") == [
        ("pass", "the Brain answers on http://127.0.0.1:6790: idle: no ready items"),
        ("pass", "the Brain serves the Factory MCP tools on http://127.0.0.1:6790/mcp"),
    ]
    [call] = [r for r in world.brain_calls if r.url.path == "/mcp"]
    assert call.headers["Authorization"] == f"Bearer {MCP}"
    assert json.loads(call.content)["method"] == "tools/list"
    assert world.found("names")[0] == (
        "pass",
        "no other factory on this machine uses mini's project prefix, host or port, "
        "and only its own Brain listens on port 6790",
    )


def test_a_killed_or_draining_brain_warns(world: World) -> None:
    _brain_up(world)
    listener = world.brains["127.0.0.1:6790"]
    listener.killed = {"mode": "soft", "reason": "spend", "source": "aif"}
    assert world.found("brain")[0] == ("warn", "the factory is killed (soft): spend")
    listener.killed = None
    listener.status, listener.reason = "draining", "1 session still running"
    assert world.found("brain")[0] == ("warn", "the factory is draining: 1 session still running")


def test_a_brain_that_isnt_running(world: World) -> None:
    paths = _brain_up(world)
    world.say(("systemctl", "--user", "is-active", "ai-factory-mini.service"), "inactive\n", 3)
    assert world.found("brain") == [
        ("fail", "systemd has the Brain's unit, ai-factory-mini, but the Brain isn't running")
    ]
    world.say(("systemctl", "--user", "is-enabled", "ai-factory-mini.service"), "disabled\n", 1)
    assert world.found("brain") == [
        ("fail", "systemd doesn't enable the Brain's unit, ai-factory-mini")
    ]
    paths.brain_unit.unlink()
    paths.brain_spec.parent.mkdir(parents=True)
    paths.brain_spec.write_text("")
    assert world.found("brain") == [("fail", f"the Brain has no systemd unit, {paths.brain_unit}")]


def test_a_brain_that_doesnt_answer_as_its_own(world: World) -> None:
    paths = _brain_up(world)
    del world.brains["127.0.0.1:6790"]
    (found,) = world.found("brain")
    assert found[0] == "fail"
    assert found[1].startswith("the Brain doesn't answer on http://127.0.0.1:6790: ")
    world.brains["127.0.0.1:6790"] = Listener("other", paths.venv)
    assert world.found("brain") == [
        ("fail", "the Brain on http://127.0.0.1:6790 is 'other''s, not mini's")
    ]
    assert world.found("names")[0][0] == "fail"


def test_an_unhealthy_brain_from_another_venv(world: World) -> None:
    _brain_up(world)
    listener = world.brains["127.0.0.1:6790"]
    listener.healthy, listener.prefix = False, world.home / "elsewhere"
    assert world.found("brain") == [
        ("fail", "the Brain's /healthz answers 503: Omnigent: connection refused"),
        (
            "fail",
            f"the Brain runs from {world.home / 'elsewhere'}, not the factory host's venv, "
            f"{Paths('mini', world.home, world.platform).venv}",
        ),
        ("pass", "the Brain serves the Factory MCP tools on http://127.0.0.1:6790/mcp"),
    ]


def test_a_brain_whose_mcp_refuses_the_token(world: World) -> None:
    paths = _brain_up(world)
    world.brains["127.0.0.1:6790"].token = "an-older-token"
    assert world.found("brain")[-1] == (
        "fail",
        f"the Brain's /mcp refuses the AIF_MCP_TOKEN in {paths.env}",
    )
    assert world.fix("brain")[-1] == (
        "restart the Brain, ai-factory-mini, so it reads the env file again"
    )
    envfile.update(paths.env, {MCP_TOKEN_ENV: None})
    assert world.found("brain")[-1] == (
        "fail",
        f"{paths.env} has no AIF_MCP_TOKEN, which the agents call /mcp with",
    )


def test_a_brain_without_the_tools(world: World) -> None:
    _brain_up(world)
    listener = world.brains["127.0.0.1:6790"]
    listener.tools = tuple(
        t for t in FACTORY_TOOLS if t not in {"factory_survey", "factory_dispatch"}
    )
    assert world.found("brain")[-1] == (
        "fail",
        "the Brain's /mcp lacks factory_survey and factory_dispatch, which the agents call",
    )
    listener.tools = None
    assert world.found("brain")[-1] == (
        "fail",
        "the Brain's /mcp doesn't list its tools: it returned 404: Not Found",
    )


def test_another_registration_on_the_brains_port(world: World) -> None:
    repo = world.register("other", "minimal", "omnigent:\n  project_prefix: x\n  host: x\n")
    (repo / "factory.yaml").write_text("spec_version: 1\n")
    found = world.found("names")
    assert found[1] == ("fail", "other's Brain uses port 6790 too")
