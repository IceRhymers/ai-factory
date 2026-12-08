"""The GitHub provider, on the command line, against the fake GitHub and real
git: the plans, the first commits, labels, rulesets, settings and the control
issue, what it waits on, what stops it, --prune, and retiring."""

import shutil
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from ai_factory.cli import app
from ai_factory.provision import github as gh
from ai_factory.provision.context import Clients, Context, Waiting
from ai_factory.provision.git import IDENTITY_FIX
from ai_factory.provision.github import GitHubProvider
from ai_factory.provision.paths import Paths
from ai_factory.provision.pin import PYPI, lock_indexes
from ai_factory.provision.run import Machine
from ai_factory.provision.state import State
from ai_factory.render.files import Tree, check
from ai_factory.render.monorepo import HUMAN, monorepo_files
from ai_factory.runtime.lifecycle import MODIFIERS, STATE_NAMES
from ai_factory.spec.load import load
from ai_factory.spec.model import FactorySpec

from fakes.commands import Commands
from fakes.github import FakeGitHub

runner = CliRunner()

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme"
VALID = Path(__file__).parent / "fixtures" / "specs" / "valid"
SHA = "0123456789abcdef0123456789abcdef01234567"
SOURCE = f"https://github.com/example-org/ai-factory@{SHA}"
SCOPES = ("repo", "read:org", "workflow")
A_FACTORY, A_MONOREPO = "acme/acme-factory", "acme/acme-monorepo"
M_FACTORY, M_MONOREPO = "example-org/mini-factory", "example-org/mini-monorepo"
SVG_WARNING = (
    "warning: the factory repo has no docs/pipeline.svg, since Graphviz isn't installed; "
    "install it, run aif render, and merge the result by PR"
)
WRITES = ("POST", "PATCH", "PUT", "DELETE")


@dataclass
class World:
    """A factory repo, a home, the fake GitHub and its bare repos, the
    commands aif runs, and the machine plan and apply run on."""

    root: Path
    home: Path
    github: FakeGitHub
    commands: Commands
    token: str

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    def edit(self, old: str, new: str) -> None:
        text = self.spec.read_text()
        assert old in text, old
        self.spec.write_text(text.replace(old, new, 1))

    def login(self, login: str) -> None:
        """Act as another user."""
        self.token = self.github.add_user(login, scopes=SCOPES)

    def clients(self, spec: FactorySpec, profile: str | None = None) -> Clients:
        return Clients(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=profile,
            transports={"github": self.github.transport},
            github_token=lambda: self.token,
            run=self.commands,
            sleep=lambda _: None,
        )

    def machine(self) -> Machine:
        return Machine(self.home, "linux", [GitHubProvider()], self.clients, dot=lambda: None)

    def aif(self, *args: str) -> Result:
        return runner.invoke(app, [*args, "--spec", str(self.spec)], obj=self.machine())

    def plan(self, *args: str) -> Result:
        return self.aif("plan", *args)

    def apply(self, *args: str) -> Result:
        return self.aif("apply", "--yes", "--ai-factory-source", SOURCE, *args)

    def applied(self, *args: str) -> Result:
        """`apply`, which must succeed."""
        result = self.apply(*args)
        assert result.exit_code == 0, result.output
        return result

    def lines(self, *args: str) -> list[str]:
        """The plan, which must succeed."""
        result = self.plan(*args)
        assert result.exit_code == 0, result.output
        return result.stdout.splitlines()

    def warnings(self) -> list[str]:
        """The plan's warnings."""
        result = self.plan()
        assert result.exit_code == 0, result.output
        return result.stderr.splitlines()

    def git(self, *args: str) -> str:
        """git's output in the factory repo."""
        result = self.commands(["git", *args], cwd=self.root)
        assert result.ok, result.stderr
        return result.stdout.strip()

    def loaded(self) -> tuple[FactorySpec, Tree]:
        loaded = load(self.spec)
        tree = check(loaded, self.root).tree
        assert loaded.spec is not None and tree is not None
        return loaded.spec, tree

    def context(self) -> Context:
        spec, tree = self.loaded()
        state = State.load(self.root, spec.factory.name)
        paths = Paths(spec.factory.name, self.home, "linux")
        return Context(spec, self.root, tree, state, paths, self.clients(spec), echo=_ignore)

    def labels(self, repo: str) -> dict[str, dict[str, Any]]:
        return {label["name"]: label for label in self.github.repos[repo.lower()].labels.values()}

    def rulesets(self, repo: str) -> dict[str, dict[str, Any]]:
        return {r["name"]: r for r in self.github.repos[repo.lower()].rulesets.values()}

    def writes(self, since: int = 0) -> list[str]:
        """The requests that changed something on GitHub, from request `since`."""
        return [
            f"{r.method} {r.url.path}"
            for r in self.github.requests[since:]
            if r.method in WRITES and (r.url.path != "/graphql" or b"mutation" in r.content)
        ]


def _ignore(line: str) -> None:
    pass


def _world(tmp_path: Path, org: str) -> World:
    root = tmp_path / "factory"
    root.mkdir()
    github = FakeGitHub(git_root=tmp_path / "git")
    token = github.add_user("alice", scopes=SCOPES)
    github.add_org(org, owners=("alice",))
    commands = Commands(tmp_path / "home", tmp_path / "git", token=token)
    return World(root, tmp_path / "home", github, commands, token)


@pytest.fixture
def acme(tmp_path: Path) -> World:
    """acme's factory repo, before its first commit: its spec and overlays.
    It creates its monorepo."""
    world = _world(tmp_path, "acme")
    shutil.copy(ACME / "factory.yaml", world.spec)
    shutil.copytree(ACME / "roles", world.root / "roles")
    return world


@pytest.fixture
def mini(tmp_path: Path) -> World:
    """The minimal spec's factory repo, and the monorepo it adopts."""
    world = _world(tmp_path, "example-org")
    shutil.copy(VALID / "minimal.yaml", world.spec)
    world.github.add_repo(M_MONOREPO, files={"README.md": "# mini\n"})
    return world


# the plan on an empty GitHub, and the first apply


def test_acmes_plan(acme: World) -> None:
    assert acme.lines() == [
        "acme: 7 to create, 2 later (M4)",
        "",
        "github",
        f"  + repo          {A_FACTORY}   private; factory.yaml and the rendered tree",
        f"  + repo          {A_MONOREPO}  from dab-python, databricks-app-fastapi",
        f"  + labels        {A_MONOREPO}  35 labels",
        f"  + issue         {A_MONOREPO}  the control issue, pinned",
        f"  + rulesets      {A_FACTORY}   ai-factory (main)",
        f"  + rulesets      {A_MONOREPO}  ai-factory (main), ai-factory-tags (v*)",
        f"  + settings      {A_MONOREPO}  squash only; delete branches on merge",
        "  · environments  staging, prod       later (M4)",
        "  · workflow      deploy.yml          later (M4)",
    ]
    assert acme.plan("--detailed-exitcode").exit_code == 2
    assert acme.writes() == []
    assert sorted(p.name for p in acme.root.iterdir()) == ["factory.yaml", "roles"]


def test_acmes_first_apply(acme: World) -> None:
    result = acme.applied()
    assert result.stdout.splitlines()[-8:] == [
        f"github: + repo {A_FACTORY}",
        f"github: + repo {A_MONOREPO}",
        f"github: + labels {A_MONOREPO}",
        f"github: + issue {A_MONOREPO}",
        f"github: + rulesets {A_FACTORY}",
        f"github: + rulesets {A_MONOREPO}",
        f"github: + settings {A_MONOREPO}",
        "Applied 7 changes to acme.",
    ]
    assert result.stderr.splitlines() == [SVG_WARNING]
    spec, tree = acme.loaded()

    # the factory repo: your checkout, pushed
    factory = acme.github.repos[A_FACTORY]
    assert factory.data["private"] is True and factory.creator == "alice"
    extra = {"factory.yaml", "pyproject.toml", "uv.lock", ".gitignore"}
    extra |= {"roles/reviewer.md", "roles/security_reviewer.md"}
    assert acme.github.files(A_FACTORY) == sorted({*tree.files, *extra})
    assert acme.git("status", "--porcelain") == ""
    assert acme.git("rev-parse", "HEAD") == acme.github.git(A_FACTORY, "rev-parse", "main").strip()
    assert acme.git("config", "--get", "remote.origin.url") == f"https://github.com/{A_FACTORY}.git"
    assert acme.git("rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"
    assert acme.git("log", "--format=%s") == gh.FACTORY_COMMIT
    pyproject = tomllib.loads(acme.github.read(A_FACTORY, "pyproject.toml"))
    assert pyproject["tool"]["uv"]["sources"]["ai-factory"] == {
        "git": "https://github.com/example-org/ai-factory",
        "rev": SHA,
    }
    assert lock_indexes(acme.github.read(A_FACTORY, "uv.lock")) == [PYPI]
    assert acme.github.read(A_FACTORY, ".gitignore") == ".aif/\n.venv/\n"

    # the monorepo: its first commit, from the stacks
    monorepo = acme.github.repos[A_MONOREPO]
    assert monorepo.data["private"] is True and monorepo.data["default_branch"] == "main"
    files = monorepo_files(spec)
    assert acme.github.files(A_MONOREPO) == sorted(files)
    assert acme.github.read(A_MONOREPO, "AGENTS.md") == files["AGENTS.md"]
    assert acme.github.git(A_MONOREPO, "log", "--format=%s", "main").strip() == (gh.MONOREPO_COMMIT)
    assert {key: monorepo.data[key] for key in gh.settings(spec)} == gh.settings(spec)

    # what is on them
    assert list(acme.labels(A_MONOREPO)) == [label.name for label in gh.labels(spec)]
    assert sorted(acme.rulesets(A_FACTORY)) == ["ai-factory"]
    assert sorted(acme.rulesets(A_MONOREPO)) == ["ai-factory", "ai-factory-tags"]
    for name, ruleset in acme.rulesets(A_MONOREPO).items():
        want = next(r for r in gh.rulesets(spec, "monorepo") if r["name"] == name)
        assert gh.same_ruleset(want, ruleset)
    [issue] = monorepo.issues
    assert issue["title"] == "Acme AI Factory: control"
    assert issue["body"] == gh.control_body(spec)
    assert monorepo.pinned == [issue["number"]]

    # and what the state records
    state = State.load(acme.root, "acme")
    assert state.get("github", "repo", A_FACTORY) == {"id": factory.data["id"]}
    assert state.get("github", "repo", A_MONOREPO) == {"id": monorepo.data["id"]}
    assert state.get("github", "issue", A_MONOREPO) == {"number": issue["number"]}
    assert set(state.get("github", "rulesets", A_MONOREPO)["ids"]) == {  # type: ignore[index]
        "ai-factory",
        "ai-factory-tags",
    }


def test_a_second_run_is_a_no_op(acme: World) -> None:
    acme.applied()
    before = len(acme.github.requests)
    result = acme.plan("--detailed-exitcode")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines() == [
        "acme: 2 later (M4)",
        "",
        "github",
        "  · environments  staging, prod  later (M4)",
        "  · workflow      deploy.yml     later (M4)",
    ]
    assert result.stderr == ""
    result = acme.applied()
    assert result.stdout.endswith("Nothing to do.\n")
    assert result.stderr == ""
    assert acme.writes(before) == []


# the factory repo's first commit

PYPROJECT = f"""\
[project]
name = "acme-factory"
version = "0"
requires-python = ">=3.12"
dependencies = ["ai-factory==0.1.0"]

[tool.uv.sources]
ai-factory = {{ git = "https://github.com/example-org/ai-factory", rev = "{SHA}" }}
"""


def test_a_checkout_you_have_is_kept(acme: World) -> None:
    acme.git("init", "--initial-branch", "main")
    (acme.root / ".gitignore").write_text("*.pyc")
    (acme.root / "pyproject.toml").write_text(PYPROJECT)
    (acme.root / "notes.md").write_text("Not the factory's.\n")
    acme.git("add", "factory.yaml", ".gitignore")
    acme.git("commit", "--quiet", "--message", "Start acme")
    acme.applied()
    assert acme.git("log", "--format=%s").splitlines() == [gh.FACTORY_COMMIT, "Start acme"]
    assert acme.github.read(A_FACTORY, ".gitignore") == "*.pyc\n.aif/\n.venv/\n"
    assert acme.github.read(A_FACTORY, "pyproject.toml") == PYPROJECT
    assert "notes.md" not in acme.github.files(A_FACTORY)
    assert acme.git("status", "--porcelain") == "?? notes.md"


def test_a_checkout_pushed_over_ssh(acme: World) -> None:
    acme.commands.protocol = "ssh"
    acme.applied()
    assert acme.git("config", "--get", "remote.origin.url") == f"git@github.com:{A_FACTORY}.git"
    assert acme.git("rev-parse", "HEAD") == acme.github.git(A_FACTORY, "rev-parse", "main").strip()


def test_a_factory_repo_you_created(acme: World) -> None:
    acme.github.add_repo(A_FACTORY)
    acme.git("init", "--initial-branch", "main")
    acme.git("remote", "add", "origin", f"https://github.com/{A_FACTORY}.git")
    lines = acme.lines()
    assert lines[0] == "acme: 6 to create, 1 to update, 2 later (M4)"
    assert f"  ~ repo          {A_FACTORY}   push the first commit" in lines
    acme.applied()
    assert gh.FACTORY_COMMIT in acme.github.git(A_FACTORY, "log", "--format=%s", "main")
    assert State.load(acme.root, "acme").get("github", "repo", A_FACTORY) == {
        "id": acme.github.repos[A_FACTORY].data["id"]
    }
    assert acme.lines()[0] == "acme: 2 later (M4)"


def test_a_lock_that_uv_cant_make(acme: World) -> None:
    acme.commands.say(("uv", "lock"), code=2, stderr="error: Failed to fetch: no route\n")
    result = acme.apply()
    assert result.exit_code == 1
    assert f"error: uv lock failed in {acme.root}: error: Failed to fetch: no route" in (
        result.stderr
    )
    assert not (acme.root / "uv.lock").exists()
    assert acme.github.repos.keys() == set()


def test_a_commit_without_a_git_identity(acme: World, tmp_path: Path) -> None:
    acme.commands = Commands(tmp_path / "home", tmp_path / "git", token=acme.token, identity=False)
    result = acme.apply()
    assert result.exit_code == 1
    assert "error: git doesn't know who you are, so it can't commit" in result.stderr
    assert IDENTITY_FIX in result.stderr
    assert acme.github.repos.keys() == set()


# adopting a monorepo


def test_minis_plan(mini: World) -> None:
    assert mini.lines() == [
        "mini: 6 to create, 1 to update",
        "",
        "github",
        f"  + repo          {M_FACTORY}   private; factory.yaml and the rendered tree",
        f"  + pull request  {M_MONOREPO}  4 files on ai-factory/files",
        f"  + labels        {M_MONOREPO}  30 labels",
        f"  + issue         {M_MONOREPO}  the control issue, pinned",
        f"  + rulesets      {M_FACTORY}   ai-factory (main)",
        f"  + rulesets      {M_MONOREPO}  ai-factory (main), ai-factory-tags (v*)",
        f"  ~ settings      {M_MONOREPO}  squash only; delete branches on merge",
    ]


def test_adopting_opens_a_pull_request(mini: World) -> None:
    mini.applied()
    spec, _ = mini.loaded()
    files = monorepo_files(spec)
    monorepo = mini.github.repos[M_MONOREPO]
    assert mini.github.files(M_MONOREPO) == ["README.md"]
    assert mini.github.files(M_MONOREPO, gh.FILES_BRANCH) == sorted(["README.md", *files])
    for path, text in files.items():
        assert mini.github.read(M_MONOREPO, path, gh.FILES_BRANCH) == text
    [pull] = monorepo.pulls.values()
    assert pull["title"] == "Add the mini factory's files"
    assert (pull["head"]["ref"], pull["base"]["ref"], pull["state"]) == (
        gh.FILES_BRANCH,
        "main",
        "open",
    )
    assert all(f"- `{path}`" in pull["body"] for path in files)
    assert "`AGENTS.md` tells the factory's agents how to work in this repo." in pull["body"]
    log = mini.github.git(M_MONOREPO, "log", "--format=%s", gh.FILES_BRANCH).splitlines()
    assert log[0] == gh.FILES_COMMIT
    state = State.load(mini.root, "mini")
    assert state.get("github", "pull request", M_MONOREPO) == {"number": pull["number"]}
    assert state.get("github", "repo", M_MONOREPO) == {"id": monorepo.data["id"]}
    assert {key: monorepo.data[key] for key in gh.settings(spec)} == gh.settings(spec)
    assert mini.lines() == ["mini: no changes"]


def test_the_pull_request_is_opened_once(mini: World) -> None:
    mini.applied()
    [pull] = mini.github.repos[M_MONOREPO].pulls.values()
    pull["state"] = "closed"
    assert mini.lines() == ["mini: no changes"]
    mini.applied()
    assert len(mini.github.repos[M_MONOREPO].pulls) == 1


def test_a_monorepo_with_some_of_the_files(mini: World) -> None:
    spec, _ = mini.loaded()
    files = monorepo_files(spec)
    mini.github.seed(M_MONOREPO, {"AGENTS.md": "# Ours\n"})
    assert f"  + pull request  {M_MONOREPO}  {len(files) - 1} files on ai-factory/files" in (
        mini.lines()
    )
    mini.applied()
    branch = mini.github.files(M_MONOREPO, gh.FILES_BRANCH)
    assert branch == sorted(["README.md", *files])
    assert mini.github.read(M_MONOREPO, "AGENTS.md", gh.FILES_BRANCH) == "# Ours\n"
    [pull] = mini.github.repos[M_MONOREPO].pulls.values()
    assert "AGENTS.md" not in pull["body"]


def test_adopting_a_repo_like_this_one(mini: World) -> None:
    """A Python repo with its own CI and this repo's `AGENTS.md`: adopt adds
    only what it lacks, and leaves its files as they were."""
    spec, _ = mini.loaded()
    files = monorepo_files(spec)
    ours = {
        "pyproject.toml": (ROOT / "pyproject.toml").read_text(encoding="utf-8"),
        "src/ai_factory/__init__.py": "",
        ".github/workflows/ci.yml": (ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8"
        ),
        "AGENTS.md": (ROOT / "AGENTS.md").read_text(encoding="utf-8"),
    }
    mini.github.seed(M_MONOREPO, ours)
    missing = [path for path in files if path not in ours]
    assert ".github/pull_request_template.md" in missing and "AGENTS.md" not in missing
    line = f"  + pull request  {M_MONOREPO}  {len(missing)} files on ai-factory/files"
    assert line in mini.lines()
    mini.applied()
    for path in ("AGENTS.md", ".github/workflows/ci.yml"):
        assert mini.github.read(M_MONOREPO, path, gh.FILES_BRANCH) == ours[path], path
    branch = mini.github.files(M_MONOREPO, gh.FILES_BRANCH)
    assert branch == sorted(["README.md", *ours, *missing])
    [pull] = mini.github.repos[M_MONOREPO].pulls.values()
    assert "AGENTS.md" not in pull["body"] and "ci.yml" not in pull["body"]
    assert mini.lines() == ["mini: no changes"]


def test_a_monorepo_with_all_of_the_files(mini: World) -> None:
    spec, _ = mini.loaded()
    mini.github.seed(M_MONOREPO, monorepo_files(spec))
    assert not any("pull request" in line for line in mini.lines())
    mini.applied()
    assert mini.github.repos[M_MONOREPO].pulls == {}
    assert mini.lines() == ["mini: no changes"]


def test_a_tracker_on_the_factory_repo(mini: World) -> None:
    mini.edit("trust:", f"tracker:\n  repo: {M_FACTORY}\n\ntrust:")
    lines = mini.lines()
    assert f"  + labels        {M_FACTORY}   30 labels" in lines
    assert f"  + issue         {M_FACTORY}   the control issue, pinned" in lines
    mini.applied()
    spec, _ = mini.loaded()
    factory = mini.github.repos[M_FACTORY]
    assert len(factory.labels) == 30 and mini.github.repos[M_MONOREPO].labels == {}
    assert [issue["title"] for issue in factory.issues] == ["mini: control"]
    forms = [p for p in mini.github.files(M_FACTORY) if p.startswith(".github/ISSUE_TEMPLATE/")]
    assert forms
    assert all(path not in monorepo_files(spec) for path in forms)
    assert mini.lines() == ["mini: no changes"]


def test_a_lost_state_file(mini: World) -> None:
    mini.applied()
    (mini.root / ".aif" / "state.json").unlink()
    assert mini.lines() == ["mini: no changes"]
    state = State.load(mini.root, "mini")
    assert state.get("github", "repo", M_FACTORY) == {"id": mini.github.repos[M_FACTORY].data["id"]}
    assert state.get("github", "issue", M_MONOREPO) is not None


# what waits on someone else, and what GitHub won't do


def _member(world: World, right: str) -> None:
    """Make alice a member, not an owner, of example-org, with `right` on the monorepo."""
    world.github.accounts["example-org"].members["alice"] = "member"
    world.github.repos[M_MONOREPO].collaborators["alice"] = right


def _ask(right: str, repo: str) -> str:
    what = "make you an admin of it" if right == "admin" else "give you write access to it"
    return f"ask an admin of {repo} to {what}"


def _free(name: str, owner: str = "acme") -> str:
    return (
        f"warning: {name} is private, and GitHub Free has no rulesets for private repos, so "
        f"nothing protects its main branch; upgrade {owner} to GitHub Team, or make {name} "
        "public; then run aif apply again"
    )


def test_rulesets_wait_for_an_admin(mini: World) -> None:
    _member(mini, "push")
    lines = mini.lines()
    assert lines[0] == "mini: 5 to create, 1 waiting on someone else"
    assert f"  ! rulesets      {M_MONOREPO}  needs an admin of {M_MONOREPO} (below)" in lines
    assert not any(line.split()[1:2] == ["settings"] for line in lines)
    assert lines[-3:] == [
        "Waiting on someone else:",
        f"  rulesets {M_MONOREPO}: {_ask('admin', M_MONOREPO)}",
        f"    https://github.com/{M_MONOREPO}/settings/access",
    ]
    result = mini.apply()
    assert result.exit_code == 3, result.output
    assert result.stdout.splitlines()[-9:] == [
        f"github: + repo {M_FACTORY}",
        f"github: + pull request {M_MONOREPO}",
        f"github: + labels {M_MONOREPO}",
        f"github: + issue {M_MONOREPO}",
        f"github: + rulesets {M_FACTORY}",
        "",
        f"Waiting on someone else for rulesets {M_MONOREPO}: {_ask('admin', M_MONOREPO)}",
        f"  https://github.com/{M_MONOREPO}/settings/access",
        "Run aif apply again once they are done.",
    ]
    assert mini.rulesets(M_MONOREPO) == {}
    assert sorted(mini.rulesets(M_FACTORY)) == ["ai-factory"]

    mini.github.repos[M_MONOREPO].collaborators["alice"] = "admin"
    assert mini.lines()[0] == "mini: 1 to create, 1 to update"
    mini.applied()
    assert sorted(mini.rulesets(M_MONOREPO)) == ["ai-factory", "ai-factory-tags"]
    assert mini.lines() == ["mini: no changes"]


def test_a_monorepo_you_can_only_read(mini: World) -> None:
    _member(mini, "pull")
    lines = mini.lines()
    assert lines[0] == "mini: 2 to create, 4 waiting on someone else"
    for kind in ("pull request", "labels", "issue"):
        assert f"  ! {kind:12}  {M_MONOREPO}  needs write access to {M_MONOREPO} (below)" in lines
    result = mini.apply()
    assert result.exit_code == 3, result.output
    assert (
        f"Waiting on someone else for pull request {M_MONOREPO}: {_ask('push', M_MONOREPO)}"
        in result.stdout
    )
    assert M_FACTORY in mini.github.repos
    assert mini.github.repos[M_MONOREPO].pulls == {}


def test_github_free_has_no_rulesets_for_private_repos(acme: World) -> None:
    acme.github.accounts["acme"].plan = "free"
    warnings = [_free(A_FACTORY), _free(A_MONOREPO)]
    result = acme.plan()
    assert result.stdout.splitlines()[0] == "acme: 5 to create, 2 later (M4)"
    assert "rulesets" not in result.stdout
    assert result.stderr.splitlines() == warnings
    result = acme.applied()
    assert result.stderr.splitlines() == [*warnings, SVG_WARNING]
    assert acme.rulesets(A_FACTORY) == acme.rulesets(A_MONOREPO) == {}
    assert acme.warnings() == warnings


def test_rulesets_github_refuses(mini: World) -> None:
    """GitHub shows an org's plan only to its owners: for anyone else, the
    rulesets API says when the plan has none."""
    mini.github.accounts["example-org"].plan = "free"
    _member(mini, "admin")
    result = mini.plan()
    assert f"  + rulesets      {M_FACTORY}   ai-factory (main)" in result.stdout.splitlines()
    assert f"rulesets      {M_MONOREPO}" not in result.stdout
    assert result.stderr.splitlines() == [_free(M_MONOREPO, "example-org")]
    result = mini.applied()
    assert _free(M_FACTORY, "example-org") in result.stderr.splitlines()
    assert mini.rulesets(M_FACTORY) == {}
    assert mini.warnings() == [_free(M_FACTORY, "example-org"), _free(M_MONOREPO, "example-org")]
    assert mini.lines() == ["mini: no changes"]


# what stops the plan


def _refused(world: World) -> str:
    """The plan's error, which must stop it; apply writes nothing either."""
    result = world.plan()
    assert result.exit_code == 1, result.output
    assert world.apply().exit_code == 1
    assert world.writes() == []
    return result.stderr


def test_a_factory_repo_that_isnt_the_factorys(acme: World) -> None:
    acme.github.add_repo(A_FACTORY)
    assert _refused(acme) == (
        f"error: {A_FACTORY} already exists, and isn't this factory's repo\n"
        "  fix: name a new repo in repos.factory.name; or, if this checkout is that repo's, "
        f"run git remote add origin https://github.com/{A_FACTORY}.git\n"
    )


def test_a_monorepo_to_create_that_exists(acme: World) -> None:
    acme.github.add_repo(A_MONOREPO)
    assert _refused(acme) == (
        f"error: {A_MONOREPO} already exists, and isn't this factory's repo\n"
        "  fix: set repos.monorepo.mode: adopt to work in it (as when .aif/state.json was "
        "lost), or name a new repo in repos.monorepo.name\n"
    )


def test_an_origin_that_isnt_the_factory_repo(acme: World) -> None:
    acme.git("init", "--initial-branch", "main")
    acme.git("remote", "add", "origin", "https://alice:secret-value@github.com/acme/other.git")
    assert _refused(acme) == (
        f"error: this factory repo's origin is https://github.com/acme/other.git, not {A_FACTORY}\n"
        f"  fix: run git remote set-url origin https://github.com/{A_FACTORY}.git, or name that "
        "repo in repos.factory.name\n"
    )


def test_repos_you_cant_create(mini: World) -> None:
    mini.github.accounts["example-org"].members.clear()
    assert _refused(mini) == (
        "error: you (alice) aren't a member of example-org, so you can't create its repos\n"
        "  fix: ask an owner of example-org to add you\n"
    )


def test_a_monorepo_to_adopt_that_doesnt_exist(mini: World) -> None:
    del mini.github.repos[M_MONOREPO]
    assert _refused(mini) == (
        f"error: {M_MONOREPO} doesn't exist, so the factory can't adopt it\n"
        "  fix: create it with a main branch, or set repos.monorepo.mode: create\n"
    )


# the checkout after the first commit (D6)


def test_a_checkout_that_differs_from_main(mini: World) -> None:
    mini.applied()
    assert mini.warnings() == []
    with mini.spec.open("a") as spec:
        spec.write("# a note\n")
    assert mini.warnings() == [
        "warning: this checkout has changes not committed: commit them, and merge them by PR"
    ]
    mini.git("commit", "--quiet", "--all", "--message", "A note")
    assert mini.warnings() == [
        f"warning: this checkout isn't at {M_FACTORY}'s main: pull it, or merge your branch by PR"
    ]
    mini.git("reset", "--quiet", "--hard", "HEAD~1")
    assert mini.warnings() == []
    mini.git("remote", "set-url", "origin", "https://github.com/example-org/other.git")
    assert mini.warnings() == [
        f"warning: this checkout's origin is https://github.com/example-org/other.git, "
        f"not {M_FACTORY}"
    ]
    mini.git("remote", "remove", "origin")
    assert mini.warnings() == [
        "warning: this checkout has no origin: run git remote add origin "
        f"https://github.com/{M_FACTORY}.git"
    ]
    shutil.rmtree(mini.root / ".git")
    assert mini.warnings() == [
        f"warning: this factory repo isn't a git checkout of {M_FACTORY}: clone it, and run aif "
        "there"
    ]
    result = mini.applied()
    assert result.stdout.endswith("Nothing to do.\n")


# what changes on GitHub after apply


def test_changes_on_github_are_put_back(acme: World) -> None:
    acme.applied()
    spec, _ = acme.loaded()
    first, second, third = (label.name for label in gh.labels(spec)[:3])
    labels = acme.github.repos[A_MONOREPO].labels
    labels[first.lower()]["color"] = "000000"
    labels[second.lower()]["name"] = second.upper()
    del labels[third.lower()]
    [factory_set] = acme.github.repos[A_FACTORY].rulesets.values()
    factory_set["rules"] = [r for r in factory_set["rules"] if r["type"] != "non_fast_forward"]
    rulesets = acme.github.repos[A_MONOREPO].rulesets
    tags = next(id for id, r in rulesets.items() if r["name"] == gh.TAG_RULESET)
    del rulesets[tags]
    monorepo = acme.github.repos[A_MONOREPO]
    monorepo.data["allow_merge_commit"] = True
    [issue] = monorepo.issues
    issue["state"], issue["title"] = "closed", "Something else"
    monorepo.pinned.clear()
    assert acme.lines()[:9] == [
        "acme: 1 to create, 4 to update, 2 later (M4)",
        "",
        "github",
        f"  ~ labels        {A_MONOREPO}  1 to create, 2 to update",
        f"  ~ issue         {A_MONOREPO}  the control issue: reopen it, set its title and pin it",
        f"  ~ rulesets      {A_FACTORY}   ai-factory (main)",
        f"  + rulesets      {A_MONOREPO}  ai-factory-tags (v*)",
        f"  ~ settings      {A_MONOREPO}  squash only; delete branches on merge",
        "  · environments  staging, prod       later (M4)",
    ]
    acme.applied()
    have = acme.labels(A_MONOREPO)
    assert {(name, label["color"], label["description"]) for name, label in have.items()} == {
        (label.name, label.color, label.description) for label in gh.labels(spec)
    }
    assert sorted(acme.rulesets(A_MONOREPO)) == ["ai-factory", "ai-factory-tags"]
    assert gh.same_ruleset(gh.rulesets(spec, "factory")[0], acme.rulesets(A_FACTORY)["ai-factory"])
    assert monorepo.data["allow_merge_commit"] is False
    assert (issue["state"], issue["title"]) == ("open", "Acme AI Factory: control")
    assert monorepo.pinned == [issue["number"]]
    assert acme.lines()[0] == "acme: 2 later (M4)"


def test_a_tracker_with_its_pins_used_up(mini: World) -> None:
    pins = [mini.github.add_issue(M_MONOREPO, f"Read me {n}", pinned=True) for n in (1, 2, 3)]
    result = mini.apply()
    assert result.exit_code == 1, result.output
    assert result.stderr.splitlines()[-2:] == [
        f"error: {M_MONOREPO} has 3 pinned issues, the most GitHub allows, so aif can't pin the "
        "control issue",
        f"  fix: unpin one at https://github.com/{M_MONOREPO}/issues, then run aif apply again",
    ]
    assert f"  ~ issue     {M_MONOREPO}  the control issue: pin it" in mini.lines()
    mini.github.repos[M_MONOREPO].pinned.remove(pins[0])
    mini.applied()
    [control] = [i for i in mini.github.repos[M_MONOREPO].issues if i["title"] == "mini: control"]
    assert mini.github.repos[M_MONOREPO].pinned == [*pins[1:], control["number"]]


def test_an_issue_titled_as_the_control_issue_is_it(mini: World) -> None:
    number = mini.github.add_issue(M_MONOREPO, "mini: control", "Ours.")
    assert f"  ~ issue         {M_MONOREPO}  the control issue: set its text and pin it" in (
        mini.lines()
    )
    mini.applied()
    issues = mini.github.repos[M_MONOREPO].issues
    assert [i["number"] for i in issues if i.get("pull_request") is None] == [number]
    assert State.load(mini.root, "mini").get("github", "issue", M_MONOREPO) == {"number": number}


# --prune


def test_prune_deletes_the_labels_the_factory_no_longer_wants(acme: World) -> None:
    acme.applied()
    for name in ("factory:old", "bug"):
        acme.github.repos[A_MONOREPO].labels[name] = {"name": name, "color": "ededed"}
    acme.edit("  janitor:   {model: fast}", "  janitor:   {enabled: false}")
    assert acme.lines()[:4] == [
        "acme: 1 to delete with --prune, 2 later (M4)",
        "",
        "github",
        f"  - labels        {A_MONOREPO}  role:janitor, factory:old",
    ]
    assert acme.applied().stdout.endswith("Nothing to do.\n")
    assert "role:janitor" in acme.labels(A_MONOREPO)
    acme.applied("--prune")
    names = acme.labels(A_MONOREPO)
    assert "role:janitor" not in names and "factory:old" not in names and "bug" in names
    assert acme.lines()[0] == "acme: 2 later (M4)"


def test_prune_closes_the_control_issue_once_it_is_off(mini: World) -> None:
    mini.applied()
    mini.edit("trust:", "brain:\n  control_issue: false\n\ntrust:")
    assert mini.lines() == [
        "mini: 1 to delete with --prune",
        "",
        "github",
        f"  - issue  {M_MONOREPO}  the control issue: unpin and close it",
    ]
    mini.applied("--prune")
    monorepo = mini.github.repos[M_MONOREPO]
    [issue] = [i for i in monorepo.issues if i["title"] == "mini: control"]
    assert (issue["state"], issue["state_reason"]) == ("closed", "completed")
    assert monorepo.pinned == []
    assert State.load(mini.root, "mini").get("github", "issue", M_MONOREPO) is None
    assert mini.lines() == ["mini: no changes"]


# retiring


def test_retire_removes_what_the_factory_added(acme: World) -> None:
    acme.applied()
    acme.github.repos[A_MONOREPO].labels["bug"] = {"name": "bug", "color": "ededed"}
    ctx = acme.context()
    assert gh.retire(ctx) == [
        f"the control issue on {A_MONOREPO}",
        f"35 labels on {A_MONOREPO}",
        f"the ai-factory ruleset on {A_FACTORY}",
        f"the ai-factory ruleset on {A_MONOREPO}",
        f"the ai-factory-tags ruleset on {A_MONOREPO}",
    ]
    ctx.state.save()
    monorepo = acme.github.repos[A_MONOREPO]
    assert list(acme.labels(A_MONOREPO)) == ["bug"]
    assert acme.rulesets(A_FACTORY) == acme.rulesets(A_MONOREPO) == {}
    assert (monorepo.issues[0]["state"], monorepo.pinned) == ("closed", [])
    assert A_FACTORY in acme.github.repos and A_MONOREPO in acme.github.repos
    state = State.load(acme.root, "acme")
    for kind, name in [("issue", A_MONOREPO), ("labels", A_MONOREPO), ("rulesets", A_FACTORY)]:
        assert state.get("github", kind, name) is None
    assert gh.retire(acme.context()) == []


def test_retire_waits_for_an_admin(mini: World) -> None:
    mini.applied()
    _member(mini, "push")
    with pytest.raises(Waiting) as caught:
        gh.retire(mini.context())
    assert (caught.value.request, caught.value.link) == (
        _ask("admin", M_MONOREPO),
        f"https://github.com/{M_MONOREPO}/settings/access",
    )
    assert mini.rulesets(M_FACTORY) == {}, "alice created it, so she is its admin"
    assert sorted(mini.rulesets(M_MONOREPO)) == ["ai-factory", "ai-factory-tags"]
    assert mini.github.repos[M_MONOREPO].labels == {}


def test_retire_before_apply(mini: World) -> None:
    assert gh.retire(mini.context()) == []
    assert mini.writes() == []


# the labels


def test_the_labels(acme: World) -> None:
    spec, _ = acme.loaded()
    found = gh.labels(spec)
    names = [label.name for label in found]
    assert len(found) == 35 and len({name.casefold() for name in names}) == 35
    states = len(STATE_NAMES) + len(MODIFIERS)
    assert names[:states] == [f"factory:{name}" for name in (*STATE_NAMES, *MODIFIERS)]
    assert names[states : states + 6] == [
        HUMAN,
        "source:conversation",
        "source:scout",
        "source:roadmap",
        "source:goal",
        "source:factory",
    ]
    assert "role:security_reviewer" in names and "role:docs" not in names
    assert names[-1] == "epic"
    for label in found:
        assert len(label.name) <= 50 and 0 < len(label.description) <= 100
        assert len(label.color) == 6 and set(label.color) <= set("0123456789abcdef")
    by_name = {label.name: label for label in found}
    assert by_name["factory:integrated"].description == "Merged to main"
    assert by_name["role:builder"].description == "Claimed by acme-builder"


def test_a_source_that_isnt_a_commit(acme: World) -> None:
    result = acme.aif("apply", "--yes", "--ai-factory-source", "https://github.com/x/y@main")
    assert result.exit_code == 1
    assert result.stderr == (
        "error: --ai-factory-source https://github.com/x/y@main isn't <git url>@<commit>\n"
        "  fix: give the commit's full 40-character id, as git rev-parse HEAD prints it\n"
    )
    assert acme.github.repos.keys() == set()
    assert not (acme.root / "pyproject.toml").exists()
