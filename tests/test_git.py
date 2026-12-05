"""The git aif runs, against real git and a fake GitHub's bare repos: what it
reads of a checkout, its commits, pushes and clones, and their errors."""

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest

from ai_factory.clients.command import MISSING, Result
from ai_factory.errors import AifError
from ai_factory.provision.git import CREDENTIALS, IDENTITY_FIX, Git, protocol, remote_url

from fakes.commands import EMAIL, NAME, Commands
from fakes.github import FakeGitHub

REPO = "example-org/things"


@pytest.fixture
def github(tmp_path: Path) -> FakeGitHub:
    fake = FakeGitHub(git_root=tmp_path / "git")
    fake.add_user("alice")
    fake.add_org("example-org", owners=("alice",))
    return fake


@pytest.fixture
def commands(tmp_path: Path, github: FakeGitHub) -> Commands:
    return Commands(tmp_path / "home", tmp_path / "git", token="gho_test")


def _checkout(tmp_path: Path, commands: Commands, name: str = "work") -> Git:
    directory = tmp_path / name
    directory.mkdir()
    git = Git(directory, commands)
    git.init("main")
    (directory / "README.md").write_text("# things\n")
    return git


def test_reads_of_a_directory_that_isnt_a_checkout(tmp_path: Path, commands: Commands) -> None:
    git = Git(tmp_path, commands)
    assert not git.is_repo()
    assert git.origin() is None
    assert git.head() is None


def test_reads_of_a_checkout(tmp_path: Path, commands: Commands) -> None:
    git = _checkout(tmp_path, commands)
    assert git.is_repo()
    (tmp_path / "work" / "sub").mkdir()
    assert not Git(tmp_path / "work" / "sub", commands).is_repo()
    assert git.head() is None
    assert git.dirty()
    assert not git.staged()
    git.add(["README.md"])
    assert git.staged()
    git.commit("First")
    head = git.head()
    assert head is not None and len(head) == 40
    assert not git.dirty() and not git.staged()
    assert git.origin() is None
    git.add_remote("origin", f"https://github.com/{REPO}.git")
    assert git.origin() == f"https://github.com/{REPO}.git"


def test_add_of_nothing_runs_no_git(tmp_path: Path, commands: Commands) -> None:
    git = _checkout(tmp_path, commands)
    before = len(commands.calls)
    git.add([])
    assert len(commands.calls) == before


def test_the_commit_is_the_test_identitys(tmp_path: Path, commands: Commands) -> None:
    git = _checkout(tmp_path, commands)
    git.add_all()
    git.commit("First")
    log = commands(["git", "log", "-1", "--format=%an <%ae>"], cwd=git.directory)
    assert log.stdout.strip() == f"{NAME} <{EMAIL}>"


def test_a_commit_without_an_identity(tmp_path: Path, github: FakeGitHub) -> None:
    commands = Commands(tmp_path / "home", tmp_path / "git", identity=False)
    git = _checkout(tmp_path, commands)
    git.add_all()
    with pytest.raises(AifError) as caught:
        git.commit("First")
    assert caught.value.message == "git doesn't know who you are, so it can't commit"
    assert caught.value.fix == IDENTITY_FIX


@pytest.mark.parametrize("url", [f"https://github.com/{REPO}.git", f"git@github.com:{REPO}.git"])
def test_push_and_clone(tmp_path: Path, commands: Commands, github: FakeGitHub, url: str) -> None:
    github.add_repo(REPO)
    git = _checkout(tmp_path, commands)
    git.add_all()
    git.commit("First")
    git.add_remote("origin", url)
    git.push("origin", "HEAD:refs/heads/main", upstream=True)
    assert github.files(REPO) == ["README.md"]
    assert github.read(REPO, "README.md") == "# things\n"
    push = commands.git_calls("push")[0]
    assert push.args[1:5] == list(CREDENTIALS)
    assert push.env is not None and push.env["GIT_TERMINAL_PROMPT"] == "0"

    clone = Git(tmp_path / "clone", commands)
    clone.clone(url, "main")
    assert (tmp_path / "clone" / "README.md").read_text() == "# things\n"
    assert clone.head() == git.head()
    clone.new_branch("topic")
    (clone.directory / "more.md").write_text("more\n")
    clone.add(["more.md"])
    clone.commit("More")
    clone.push("origin", "HEAD:refs/heads/topic", force=True)
    assert github.files(REPO, "topic") == ["README.md", "more.md"]


def test_a_push_that_fails(tmp_path: Path, commands: Commands) -> None:
    git = _checkout(tmp_path, commands)
    git.add_all()
    git.commit("First")
    with pytest.raises(AifError) as caught:
        git.push(f"https://github.com/{REPO}.git", "HEAD:refs/heads/main")
    assert caught.value.message.startswith(f"git push failed in {git.directory}: ")
    with pytest.raises(AifError) as caught:
        Git(tmp_path / "clone", commands).clone(f"https://github.com/{REPO}.git", "main")
    assert caught.value.message.startswith("git clone failed in ")


def test_a_failure_is_redacted(tmp_path: Path) -> None:
    def git(
        args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Result:
        url = "https://x-access-token:ghs_secretsecretsecret@github.com/example-org/things.git"
        return Result(128, "", f"fatal: unable to access '{url}': denied\n")

    with pytest.raises(AifError) as caught:
        Git(tmp_path, git).push("origin", "HEAD:refs/heads/main")
    assert "ghs_secretsecretsecret" not in caught.value.message
    assert caught.value.message.startswith(f"git push failed in {tmp_path}: fatal: ")


def test_without_git(tmp_path: Path) -> None:
    def missing(
        args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None
    ) -> Result:
        return Result(MISSING, "", "")

    git = Git(tmp_path, missing)
    assert not git.is_repo() and git.origin() is None and git.head() is None
    with pytest.raises(AifError) as caught:
        git.init("main")
    assert (caught.value.message, caught.value.fix) == ("git isn't installed", "install git")


def test_protocol_and_remote_url(tmp_path: Path, github: FakeGitHub) -> None:
    data = github.add_repo(REPO)
    https = Commands(tmp_path / "home", tmp_path / "git")
    assert protocol(https) == "https"
    assert remote_url(data, https) == f"https://github.com/{REPO}.git"
    ssh = Commands(tmp_path / "home", tmp_path / "git", protocol="ssh")
    assert protocol(ssh) == "ssh"
    assert remote_url(data, ssh) == f"git@github.com:{REPO}.git"
    ssh.say(("gh", "config", "get", "git_protocol", "-h", "github.com"), code=1)
    assert protocol(ssh) == "https"
