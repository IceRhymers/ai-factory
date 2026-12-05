"""`aif credential github|git` and the `gh` shim, against the fake GitHub:
tokens minted for the two repos by name, the cache, git's credential
protocol, the command line, and the shim as a real script. And the factory's
env file, which holds the App's lines."""

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from ai_factory.cli import app as cli
from ai_factory.clients.tokens import Token
from ai_factory.errors import AifError
from ai_factory.identity import credential, shim
from ai_factory.identity.credential import APP_ID, APP_KEY, CACHE, INSTALLATION_ID, REPOS
from ai_factory.provision import envfile
from ai_factory.provision.paths import Paths, write_private
from ai_factory.provision.run import Machine

from fakes.github import FakeGitHub

runner = CliRunner()

FACTORY, MONOREPO, ELSEWHERE = "acme/acme-factory", "acme/acme-monorepo", "acme/elsewhere"
GET = "protocol=https\nhost=github.com\npath=acme/acme-monorepo.git\n\n"


@dataclass
class Installed:
    """The App, installed on the two repos and one more, and its lines on
    this machine."""

    github: FakeGitHub
    paths: Paths
    app_id: int
    installation_id: int

    def token(self) -> Token:
        return credential.token(self.paths, transport=self.github.transport, sleep=_no_sleep)

    def git(self, operation: str, request: str) -> str:
        return credential.git(
            operation, request, self.paths, transport=self.github.transport, sleep=_no_sleep
        )

    def minted(self) -> list[list[str] | None]:
        """Each token request's repos."""
        return [
            json.loads(r.content).get("repositories")
            for r in self.github.requests
            if r.method == "POST" and r.url.path.endswith("/access_tokens")
        ]

    def aif(self, *args: str, stdin: str | None = None) -> Result:
        machine = Machine(
            self.paths.home, "linux", [], transports={"github": self.github.transport}
        )
        return runner.invoke(cli, ["credential", *args], obj=machine, input=stdin)


def _no_sleep(seconds: float) -> None:
    pass


@pytest.fixture
def installed(tmp_path: Path) -> Installed:
    github = FakeGitHub()
    github.add_org("acme")
    for repo in (FACTORY, MONOREPO, ELSEWHERE):
        github.add_repo(repo)
    app_id, key = github.add_app("acme-factory", "acme")
    installation_id = github.install(app_id, "acme", [FACTORY, MONOREPO, ELSEWHERE])
    paths = Paths("acme", tmp_path / "home", "linux")
    write_private(paths.app_key, key, secret=True)
    envfile.update(
        paths.env,
        {
            APP_ID: str(app_id),
            APP_KEY: str(paths.app_key),
            INSTALLATION_ID: str(installation_id),
            REPOS: f"{FACTORY},{MONOREPO}",
        },
    )
    return Installed(github, paths, app_id, installation_id)


# tokens


def test_a_token_for_the_two_repos_by_name(installed: Installed) -> None:
    token = installed.token()
    assert token.value.startswith("ghs_")
    assert token.expires_at > datetime.now(UTC) + timedelta(minutes=55)
    assert installed.minted() == [["acme-factory", "acme-monorepo"]]
    installation_id, repos, _ = installed.github.installation_tokens[token.value]
    assert (installation_id, repos) == (installed.installation_id, [FACTORY, MONOREPO])


def test_the_token_is_cached_until_five_minutes_before_it_expires(installed: Installed) -> None:
    first = installed.token()
    assert installed.token() == first
    assert len(installed.minted()) == 1
    cache = installed.paths.cache / CACHE
    assert cache.stat().st_mode & 0o777 == 0o600
    assert cache.parent.stat().st_mode & 0o777 == 0o700
    data = json.loads(cache.read_text())
    assert data["token"] == first.value

    # close to its expiry
    data["expires_at"] = (datetime.now(UTC) + timedelta(minutes=4)).isoformat()
    cache.write_text(json.dumps(data))
    second = installed.token()
    assert second != first and len(installed.minted()) == 2

    # for another installation, or not a cache at all
    envfile.update(installed.paths.env, {INSTALLATION_ID: str(installed.installation_id + 1)})
    installed.github.installations[installed.installation_id + 1] = installed.github.installations[
        installed.installation_id
    ]
    assert installed.token() != second
    cache.write_text("not json")
    installed.token()
    assert len(installed.minted()) == 4


def test_a_token_needs_the_apps_lines(installed: Installed) -> None:
    env = installed.paths.env
    envfile.update(env, {REPOS: None})
    with pytest.raises(AifError) as caught:
        installed.token()
    assert (caught.value.message, caught.value.fix) == (
        f"acme's App isn't installed on this machine: {env} has no {REPOS}",
        "run aif apply",
    )
    envfile.update(env, {REPOS: f"{FACTORY},{MONOREPO}", INSTALLATION_ID: "one"})
    with pytest.raises(AifError, match="isn't a number"):
        installed.token()
    envfile.update(env, {INSTALLATION_ID: str(installed.installation_id)})
    installed.paths.app_key.unlink()
    with pytest.raises(AifError) as caught:
        installed.token()
    assert (caught.value.message, caught.value.fix) == (
        f"the App's private key isn't at {installed.paths.app_key}",
        credential.DOCTOR,
    )
    assert installed.minted() == []


def test_a_token_the_installation_refuses(installed: Installed) -> None:
    installed.github.installations[installed.installation_id].suspended = True
    with pytest.raises(AifError) as caught:
        installed.token()
    assert caught.value.message.startswith("can't mint the App's token: ")
    assert "403" in caught.value.message
    assert caught.value.fix == credential.DOCTOR
    assert not (installed.paths.cache / CACHE).exists()


# git's credential protocol


def test_git_gets_the_token_for_github(installed: Installed) -> None:
    answer = installed.git("get", GET)
    token = installed.token().value
    assert answer == f"username=x-access-token\npassword={token}\n"
    assert installed.git("get", "protocol=https\nhost=GitHub.com\n") == answer


def test_git_gets_nothing_for_anything_else(installed: Installed) -> None:
    for request in (
        "protocol=https\nhost=gitlab.com\n\n",
        "protocol=http\nhost=github.com\n\n",
        "host=github.com\n\n",
        "\nprotocol=https\nhost=github.com\n",
    ):
        assert installed.git("get", request) == "", request
    for operation in ("store", "erase", "capability"):
        assert installed.git(operation, GET) == ""
    assert installed.minted() == []


# the command line


def test_aif_credential_github(installed: Installed) -> None:
    result = installed.aif("github", "--factory", "acme")
    assert result.exit_code == 0, result.output
    token = result.stdout.strip()
    assert result.stdout == f"{token}\n"
    assert installed.github.installation_tokens[token][1] == [FACTORY, MONOREPO]
    assert installed.aif("github", "--factory", "acme").stdout == result.stdout


def test_aif_credential_git(installed: Installed) -> None:
    result = installed.aif("git", "--factory", "acme", "get", stdin=GET)
    assert result.exit_code == 0, result.output
    token = installed.token().value
    assert result.stdout == f"username=x-access-token\npassword={token}\n"
    result = installed.aif("git", "--factory", "acme", "store", stdin=GET)
    assert (result.exit_code, result.stdout) == (0, "")


def test_aif_credentials_errors(installed: Installed) -> None:
    for args, error, fix in (
        (
            ("github", "--factory", "Acme!"),
            "'Acme!' isn't a factory's name",
            "pass its factory.name",
        ),
        (
            ("github", "--factory", "acme", "get"),
            "aif credential github takes no operation",
            "pass none",
        ),
        (
            ("git", "--factory", "acme"),
            "aif credential git needs git's operation",
            "pass get, store or erase",
        ),
        (
            ("github", "--factory", "other"),
            "other's App isn't installed on this machine: "
            f"{Paths('other', installed.paths.home, 'linux').env} has no {APP_ID}",
            "run aif apply",
        ),
    ):
        result = installed.aif(*args)
        assert result.exit_code == 1, args
        assert result.stdout == ""
        assert result.stderr.splitlines() == [f"error: {error}", f"  fix: {fix}"]
    assert installed.aif("gitlab", "--factory", "acme").exit_code == 2
    assert installed.minted() == []


# the gh shim


def test_the_shims_text() -> None:
    text = shim.text("acme", "/opt/my tools/aif")
    assert text.startswith("#!/bin/sh\n")
    assert "factory=acme\n" in text
    assert "aif='/opt/my tools/aif'\n" in text
    assert '"$aif" credential github --factory "$factory"' in text


def test_writing_the_shim(installed: Installed) -> None:
    path = installed.paths.shim
    assert shim.write(path, "acme", "/usr/local/bin/aif") is True
    assert path.read_text() == shim.text("acme", "/usr/local/bin/aif")
    assert path.stat().st_mode & 0o777 == 0o755
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert shim.write(path, "acme", "/usr/local/bin/aif") is False
    path.chmod(0o700)
    assert shim.write(path, "acme", "/usr/local/bin/aif") is True
    assert path.stat().st_mode & 0o777 == 0o755
    assert shim.write(path, "acme", "/opt/aif") is True


@dataclass
class Shim:
    """The shim, a real `gh` that says how it ran, and an `aif` that prints a
    token, each in a directory of its own."""

    path: Path
    real: Path
    tools: Path
    """The commands the shim needs, and nothing else: no `gh` of yours."""

    def run(self, *args: str, path: list[Path] | None = None) -> subprocess.CompletedProcess[str]:
        dirs = path if path is not None else [self.path.parent, self.real]
        env = {"PATH": os.pathsep.join(str(d) for d in [*dirs, self.tools])}
        return subprocess.run(
            [str(self.path), *args], capture_output=True, text=True, env=env, check=False
        )


def _script(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(0o755)


@pytest.fixture
def gh_shim(tmp_path: Path) -> Shim:
    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in ("dirname",):
        found = shutil.which(tool)
        assert found is not None
        (tools / tool).symlink_to(found)
    real = tmp_path / "real"
    _script(real / "gh", 'echo "token=${GH_TOKEN-unset} args=$*"\n')
    aif = tmp_path / "aif bin" / "aif"
    _script(aif, '[ "$*" = "credential github --factory acme" ] || exit 9\necho ghs_minted\n')
    path = tmp_path / "share" / "bin" / "gh"
    shim.write(path, "acme", str(aif))
    return Shim(path, real, tools)


def test_the_shim_runs_gh_as_the_app(gh_shim: Shim) -> None:
    done = gh_shim.run("pr", "list", "--json", "number")
    assert (done.returncode, done.stdout, done.stderr) == (
        0,
        "token=ghs_minted args=pr list --json number\n",
        "",
    )


def test_the_shim_passes_gh_auth_token_through(gh_shim: Shim) -> None:
    done = gh_shim.run("auth", "token")
    assert (done.returncode, done.stdout) == (0, "token=unset args=auth token\n")


def test_the_shim_skips_itself_on_path(gh_shim: Shim, tmp_path: Path) -> None:
    again = tmp_path / "again"
    again.symlink_to(gh_shim.path.parent)
    done = gh_shim.run("issue", "list", path=[again, gh_shim.path.parent, gh_shim.real])
    assert (done.returncode, done.stdout) == (0, "token=ghs_minted args=issue list\n")


def test_the_shim_without_a_real_gh(gh_shim: Shim) -> None:
    done = gh_shim.run("pr", "list", path=[gh_shim.path.parent])
    assert (done.returncode, done.stdout) == (127, "")
    assert done.stderr == "gh: the GitHub CLI isn't installed on this machine\n"


def test_the_shim_when_aif_fails(gh_shim: Shim) -> None:
    text = gh_shim.path.read_text().replace("factory=acme\n", "factory=other\n")
    gh_shim.path.write_text(text)
    done = gh_shim.run("pr", "list")
    assert (done.returncode, done.stdout) == (1, "")


# the env file


def test_the_env_file(tmp_path: Path) -> None:
    path = tmp_path / "config" / "env"
    assert envfile.read(path) == {}
    assert envfile.update(path, {"AIF_A": "one", "AIF_B": "two words", "AIF_C": "it's"}) is True
    assert path.read_text() == "AIF_A=one\nAIF_B='two words'\nAIF_C='it'\"'\"'s'\n"
    assert path.stat().st_mode & 0o777 == 0o600
    assert envfile.read(path) == {"AIF_A": "one", "AIF_B": "two words", "AIF_C": "it's"}

    # each writer keeps the others' keys, in their order
    assert envfile.update(path, {"AIF_A": "1", "AIF_B": None, "AIF_D": ""}) is True
    assert path.read_text() == "AIF_A=1\nAIF_C='it'\"'\"'s'\nAIF_D=''\n"
    assert envfile.update(path, {"AIF_A": "1", "AIF_B": None}) is False
    with pytest.raises(ValueError, match="isn't an environment variable's name"):
        envfile.update(path, {"aif-a": "1"})


def test_an_env_file_written_by_hand(tmp_path: Path) -> None:
    path = tmp_path / "env"
    path.write_text('# the factory\'s\n\nAIF_A="quoted"\nAIF_B=plain\n')
    assert envfile.read(path) == {"AIF_A": "quoted", "AIF_B": "plain"}
    for line in ("AIF_C", "aif_c=1", "AIF_C=two words", "AIF_C='open"):
        path.write_text(f"AIF_A=1\n{line}\n")
        with pytest.raises(AifError) as caught:
            envfile.read(path)
        assert caught.value.message == f"{path}:2 isn't a KEY=value line", line
