"""aif plan and aif apply on the command line, against the fakes: the output,
the prompt, the exit codes, --only, --factory, and the errors."""

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from ai_factory.cli import app
from ai_factory.provision.context import Clients, Provider
from ai_factory.provision.paths import Paths
from ai_factory.provision.run import Machine
from ai_factory.spec.model import FactorySpec

from fakes.github import FakeGitHub
from fakes.omnigent import FakeOmnigent
from providers import Listed, Projects, Repos

runner = CliRunner()

VALID = Path(__file__).parent / "fixtures" / "specs" / "valid"
FACTORY = "example-org/mini-factory"
MONOREPO = "example-org/mini-monorepo"


@dataclass
class World:
    """A factory repo, a home, the fake GitHub and Omnigent, and the machine
    that plan and apply run on."""

    root: Path
    home: Path
    github: FakeGitHub
    omnigent: FakeOmnigent
    token: str
    providers: list[Provider] = field(default_factory=list)

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    def clients(self, spec: FactorySpec, profile: str | None) -> Clients:
        return Clients(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=profile,
            transports={"github": self.github.transport, "omnigent": self.omnigent.transport},
            github_token=lambda: self.token,
            sleep=lambda _: None,
        )

    def machine(self) -> Machine:
        return Machine(self.home, "linux", self.providers, self.clients)

    def aif(self, *args: str, input: str | None = None, spec: bool = True) -> Result:
        where = ["--spec", str(self.spec)] if spec else []
        return runner.invoke(app, [*args, *where], input=input, obj=self.machine())


@pytest.fixture
def world(tmp_path: Path) -> World:
    root = tmp_path / "mini-factory"
    root.mkdir()
    shutil.copy(VALID / "minimal.yaml", root / "factory.yaml")
    github = FakeGitHub()
    token = github.add_user("alice")
    github.add_org("example-org", owners=("alice",))
    return World(root, tmp_path / "home", github, FakeOmnigent(), token, [Repos(), Projects()])


def test_plan_and_apply_against_the_fakes(world: World) -> None:
    result = world.aif("plan")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "mini: 2 to create",
        "",
        "github",
        f"  + repos  {FACTORY}  and 1 more; private",
    ]
    assert world.aif("plan", "--detailed-exitcode").exit_code == 2

    result = world.aif("apply", "--yes")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[-5:] == [
        f"github: + repo {FACTORY}",
        f"github: + repo {MONOREPO}",
        "omnigent: + project mini · mini-factory",
        "omnigent: + project mini · mini-monorepo",
        "Applied 4 changes to mini.",
    ]
    assert world.github.repo_data(FACTORY) is not None
    assert sorted(p["name"] for p in world.omnigent.state.projects.values()) == [
        "mini · mini-factory",
        "mini · mini-monorepo",
    ]
    state = json.loads((world.root / ".aif" / "state.json").read_text())
    assert set(state["resources"]) == {"github", "omnigent"}

    result = world.aif("plan", "--detailed-exitcode")
    assert result.exit_code == 0, result.output
    assert result.stdout == "mini: no changes\n"
    result = world.aif("apply")
    assert result.exit_code == 0
    assert result.stdout == "mini: no changes\nNothing to do.\n"


def test_plan_as_json(world: World) -> None:
    result = world.aif("plan", "--json")
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["summary"] == "mini: 2 to create"
    assert data["has_changes"] is True
    assert [(c["kind"], c["name"], c["action"]) for c in data["changes"]] == [
        ("repo", FACTORY, "create"),
        ("repo", MONOREPO, "create"),
    ]


def test_plan_writes_nothing_but_the_state(world: World) -> None:
    world.github.add_repo(FACTORY)
    assert world.aif("plan").exit_code == 0
    assert sorted(p.name for p in world.root.iterdir()) == [".aif", "factory.yaml"]
    assert not world.home.exists()
    assert world.github.calls("POST") == []
    assert world.omnigent.calls("POST") == []


def test_apply_asks_once(world: World) -> None:
    result = world.aif("apply", input="n\n")
    assert result.exit_code == 1
    assert "Apply these changes to mini? [y/N]: n" in result.stdout
    assert result.stdout.endswith("Cancelled: nothing changed.\n")
    assert world.github.repo_data(FACTORY) is None
    assert not Paths("mini", world.home, "linux").registration.exists()

    result = world.aif("apply", input="y\n")
    assert result.exit_code == 0, result.output
    assert result.stdout.count("Apply these changes to mini?") == 1
    assert world.github.repo_data(FACTORY) is not None


def test_apply_stops_waiting_on_someone_else(world: World) -> None:
    world.providers = [
        Listed("github", "repo", [FACTORY]),
        Listed(
            "databricks",
            "principal",
            ["mini-factory"],
            asks={"mini-factory": "ask a workspace admin to create it"},
        ),
    ]
    result = world.aif("plan", "--detailed-exitcode")
    assert result.exit_code == 2
    assert result.stdout.splitlines()[-3:] == [
        "Waiting on someone else:",
        "  principal mini-factory: ask a workspace admin to create it",
        "    https://example.com/mini-factory",
    ]
    result = world.aif("apply", "--yes")
    assert result.exit_code == 3, result.output
    assert "Run aif apply again once they are done." in result.stdout


def test_only(world: World) -> None:
    world.providers = [
        Listed("github", "repo", [FACTORY]),
        Listed("app", "installation", ["mini-factory"], needs=("github",)),
    ]
    result = world.aif("plan", "--only", "app")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "mini: 1 waiting on github",
        "",
        "app",
        "  ! installation  mini-factory  waiting on github",
    ]
    result = world.aif("apply", "--only", "app", "--yes")
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "error: app needs github, which has changes to apply first",
        "  fix: run aif apply --only github, or aif apply",
    ]
    result = world.aif("apply", "--only", "github", "--yes")
    assert result.exit_code == 0, result.output
    assert world.aif("apply", "--only", "app", "--yes").exit_code == 0

    result = world.aif("plan", "--only", "brain")
    assert result.exit_code == 2
    assert "brain" in result.output


def test_factory_by_name(world: World) -> None:
    result = world.aif("plan", "--factory", "mini", spec=False)
    assert result.exit_code == 1
    assert result.stderr.splitlines() == [
        "error: no factory mini is registered on this machine",
        "  fix: pass --spec <path to its factory.yaml>; aif apply registers it",
    ]
    assert world.aif("apply", "--yes").exit_code == 0

    for command in (["plan"], ["validate"], ["render", "--check"]):
        result = world.aif(*command, "--factory", "mini", spec=False)
        assert result.exit_code in (0, 1), result.output
        assert "error:" not in result.stderr
    assert world.aif("validate", "--factory", "mini", spec=False).exit_code == 0

    result = world.aif("plan", "--factory", "mini")
    assert result.exit_code == 1
    assert result.stderr.startswith("error: --spec and --factory both name the spec\n")
    result = world.aif("validate", "--factory", "nope", spec=False)
    assert result.exit_code == 2
    assert result.stderr.startswith("error: no factory nope is registered")
    result = world.aif("validate", "--json", "--factory", "nope", spec=False)
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"]["message"].startswith("no factory nope")


def test_a_name_registered_from_another_repo(world: World, tmp_path: Path) -> None:
    assert world.aif("apply", "--yes").exit_code == 0
    other = tmp_path / "elsewhere"
    shutil.copytree(world.root, other)
    result = runner.invoke(
        app, ["plan", "--spec", str(other / "factory.yaml")], obj=world.machine()
    )
    assert result.exit_code == 1
    assert result.stderr.startswith(f"error: the factory name mini is registered to {world.root}")


def test_errors_exit_1(world: World) -> None:
    world.spec.write_text(world.spec.read_text().replace("name: mini\n", "name: Mini\n"))
    result = world.aif("plan", "--detailed-exitcode")
    assert result.exit_code == 1
    assert result.stdout == ""
    assert "[rule 1]" in result.stderr

    world.spec.write_text("a: [\n")
    assert world.aif("plan", "--detailed-exitcode").exit_code == 1
    world.spec.unlink()
    result = world.aif("apply")
    assert result.exit_code == 1
    assert result.stderr == f"{world.spec} doesn't exist\n"


def test_a_state_it_cant_read(world: World) -> None:
    (world.root / ".aif").mkdir()
    (world.root / ".aif" / "state.json").write_text("{")
    result = world.aif("plan")
    assert result.exit_code == 1
    lines = result.stderr.splitlines()
    assert lines[0].startswith(f"error: {world.root / '.aif' / 'state.json'} isn't valid JSON")
    assert lines[1] == (
        "  fix: delete it: the next plan finds what it can again, and stops on what it can't"
    )


def test_a_failed_call(world: World) -> None:
    world.github.fail("GET", f"/repos/{FACTORY}", status=500, times=10)
    result = world.aif("plan")
    assert result.exit_code == 1
    assert result.stderr == f"error: github: GET /repos/{FACTORY} returned 500\n"
    assert world.token not in result.output
