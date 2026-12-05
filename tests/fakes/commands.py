"""The commands aif runs, for the tests that push and clone: real git, kept
from your git config and pointed at a fake GitHub's bare repos, and fakes of
`gh` and `uv lock`. Any other command is a test's mistake."""

import os
import subprocess
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ai_factory.clients.command import MISSING, Result

NAME = "aif test"
EMAIL = "aif-test@example.com"
MIRROR = "https://mirror.example.com"
FILE = "ab/cd/" + "0123456789abcdef" * 3 + "0123456789ab"
"""A PyPI file path, which a mirror of PyPI keeps."""


@dataclass(frozen=True)
class Call:
    args: list[str]
    cwd: Path | None
    env: Mapping[str, str] | None


@dataclass
class Commands:
    """A runner, as `aif` takes one. `git` runs for real, with a global config
    of its own under `home`: the test identity (unless `identity` is False),
    and GitHub's URLs, https and ssh, rewritten to `git_root`'s bare repos."""

    home: Path
    git_root: Path
    token: str | None = None
    """What `gh auth token` prints; None: gh has no login."""
    protocol: str = "https"
    """What `gh config get git_protocol` prints."""
    identity: bool = True
    calls: list[Call] = field(default_factory=list)
    replies: dict[tuple[str, ...], Result] = field(default_factory=dict)
    """Replies that replace a command's, by its exact arguments."""

    def __post_init__(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.config = self.home / ".gitconfig-aif-test"
        user = f"\tname = {NAME}\n\temail = {EMAIL}\n" if self.identity else ""
        self.config.write_text(
            f"[user]\n{user}\tuseConfigOnly = true\n"
            f'[url "file://{self.git_root}/"]\n'
            "\tinsteadOf = https://github.com/\n"
            "\tinsteadOf = git@github.com:\n"
            '[protocol "file"]\n\tallow = always\n'
            "[init]\n\tdefaultBranch = main\n"
        )

    def say(self, args: tuple[str, ...], stdout: str = "", code: int = 0, stderr: str = "") -> None:
        self.replies[args] = Result(code, stdout, stderr)

    def git_calls(self, name: str) -> list[Call]:
        """The git calls of one subcommand, as `push`."""
        return [c for c in self.calls if c.args[0] == "git" and _subcommand(c.args) == name]

    def __call__(
        self,
        args: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> Result:
        args = list(args)
        self.calls.append(Call(args, cwd, env))
        if tuple(args) in self.replies:
            return self.replies[tuple(args)]
        if args[:1] == ["git"]:
            return self._git(args, cwd, env)
        if args == ["gh", "auth", "token"]:
            if self.token is None:
                return Result(1, "", "no oauth token found for github.com\n")
            return Result(0, self.token + "\n", "")
        if args == ["gh", "config", "get", "git_protocol", "-h", "github.com"]:
            return Result(0, self.protocol + "\n", "")
        if args == ["uv", "lock"]:
            assert cwd is not None, "uv lock runs in the factory repo"
            (cwd / "uv.lock").write_text(mirrored_lock(cwd / "pyproject.toml"))
            return Result(0, "", "Resolved 3 packages\n")
        raise AssertionError(f"a command the test doesn't expect: {args}")

    def _git(self, args: list[str], cwd: Path | None, env: Mapping[str, str] | None) -> Result:
        base = os.environ if env is None else env
        kept = {k: v for k, v in base.items() if not k.startswith("GIT_") and k != "EMAIL"}
        isolated = {
            **kept,
            "HOME": str(self.home),
            "GIT_CONFIG_GLOBAL": str(self.config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_TERMINAL_PROMPT": "0",
        }
        try:
            done = subprocess.run(
                args, cwd=cwd, env=isolated, capture_output=True, text=True, check=False
            )
        except FileNotFoundError:
            return Result(MISSING, "", "")
        return Result(done.returncode, done.stdout, done.stderr)


def _subcommand(args: Sequence[str]) -> str:
    """git's subcommand, after its `-c` options."""
    rest = list(args[1:])
    while rest and rest[0] == "-c":
        rest = rest[2:]
    return rest[0] if rest else ""


def mirrored_lock(pyproject: Path) -> str:
    """The `uv.lock` uv writes for the factory repo's `pyproject.toml`,
    resolved from a mirror of PyPI."""
    project = tomllib.loads(pyproject.read_text())
    source = project["tool"]["uv"]["sources"]["ai-factory"]
    git, rev = source["git"], source["rev"]
    version = project["project"]["dependencies"][0].partition("==")[2]
    at = f"{MIRROR}/packages/{FILE}"
    return f"""\
version = 1
requires-python = ">=3.12"

[[package]]
name = "ai-factory"
version = "{version}"
source = {{ git = "{git}?rev={rev}#{rev}" }}
dependencies = [
    {{ name = "httpx" }},
]

[[package]]
name = "httpx"
version = "0.29.0"
source = {{ registry = "{MIRROR}/simple/" }}
sdist = {{ url = "{at}/httpx-0.29.0.tar.gz", hash = "sha256:00" }}
wheels = [
    {{ url = "{at}/httpx-0.29.0-py3-none-any.whl", hash = "sha256:11" }},
]

[[package]]
name = "{project["project"]["name"]}"
version = "0"
source = {{ virtual = "." }}
dependencies = [
    {{ name = "ai-factory" }},
]
"""
