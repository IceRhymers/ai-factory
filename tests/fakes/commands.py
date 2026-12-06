"""The commands aif runs, for the tests that push and clone: real git, kept
from your git config and pointed at a fake GitHub's bare repos, and fakes of
`gh`, `uv lock` and `uv sync`, `databricks auth token`, and the service
managers, launchd's `launchctl` and systemd's `systemctl --user`. Any other
command is a test's mistake."""

import configparser
import os
import plistlib
import subprocess
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ai_factory.clients.command import MISSING, Result

NAME = "aif test"
EMAIL = "aif-test@example.com"
MIRROR = "https://mirror.example.com"
FILE = "ab/cd/" + "0123456789abcdef" * 3 + "0123456789ab"
"""A PyPI file path, which a mirror of PyPI keeps."""
NOT_SIGNED_IN = (
    "Error: cache: databricks OAuth is not configured for this host. no cached credentials; "
    "run `databricks auth login` to sign in\n"
)


def databricks_file(env: Mapping[str, str]) -> configparser.ConfigParser:
    """The `DATABRICKS_CONFIG_FILE` in `env`, as the CLI reads it, `[DEFAULT]` a profile too."""
    parser = configparser.ConfigParser(default_section="\x00", interpolation=None)
    parser.read(env.get("DATABRICKS_CONFIG_FILE", ""))
    return parser


def plaintext(env: Mapping[str, str], parser: configparser.ConfigParser) -> bool:
    """Whether the Databricks CLI keeps U2M tokens in `token_cache`, as the
    environment or the file's settings say, not in the OS keyring, which has
    no keychain under a `HOME` of the factory's own."""
    storage = env.get("DATABRICKS_AUTH_STORAGE") or parser.get(
        "__settings__", "auth_storage", fallback=None
    )
    return storage == "plaintext"


def token_cache(env: Mapping[str, str]) -> Path:
    return Path(env["HOME"]) / ".databricks" / "token-cache.json"


@dataclass(frozen=True)
class Call:
    args: list[str]
    cwd: Path | None
    env: Mapping[str, str] | None
    timeout: float | None = None


@dataclass
class Unit:
    """A unit, as its service manager has it: loaded (in launchd) or
    enabled (in systemd), and running."""

    loaded: bool = False
    running: bool = False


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
    databricks_token: str | None = None
    """The token `databricks auth token` prints for a profile in the
    `DATABRICKS_CONFIG_FILE` it is given; None: it prints none."""
    units: dict[str, Unit] = field(default_factory=dict)
    """The service manager's units, by label."""
    on_start: Callable[[str], None] | None = None
    """Called with a unit's label each time it starts."""
    on_stop: Callable[[str], None] | None = None
    """Called with a unit's label when it is stopped and unloaded."""
    starts: list[str] = field(default_factory=list)
    """The labels of the units started, in order."""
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
        timeout: float | None = None,
    ) -> Result:
        args = list(args)
        self.calls.append(Call(args, cwd, env, timeout))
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
        if args == ["uv", "sync", "--locked", "--no-dev"]:
            return self._sync(cwd, env)
        if args[:3] == ["databricks", "auth", "token"] and args[3:4] == ["-p"]:
            return self._token(args[4], env)
        if args[:1] == ["launchctl"]:
            return self._launchctl(args[1:])
        if args[:2] == ["systemctl", "--user"]:
            return self._systemctl(args[2:])
        raise AssertionError(f"a command the test doesn't expect: {args}")

    def unit(self, label: str) -> Unit:
        return self.units.setdefault(label, Unit())

    def _start(self, label: str) -> None:
        unit = self.unit(label)
        unit.running = True
        self.starts.append(label)
        if self.on_start is not None:
            self.on_start(label)

    def _stop(self, label: str) -> None:
        unit = self.unit(label)
        unit.loaded = unit.running = False
        if self.on_stop is not None:
            self.on_stop(label)

    def _sync(self, cwd: Path | None, env: Mapping[str, str] | None) -> Result:
        """A venv with the commands the factory repo's lock gives it."""
        assert cwd is not None and (cwd / "uv.lock").is_file(), "uv sync runs on a uv.lock"
        assert env is not None and "UV_PROJECT_ENVIRONMENT" in env
        bin_dir = Path(env["UV_PROJECT_ENVIRONMENT"]) / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        for name in ("aif", "omnigent", "python"):
            (bin_dir / name).write_text("#!/bin/sh\nexit 0\n")
            (bin_dir / name).chmod(0o755)
        return Result(0, "", "Installed 3 packages\n")

    def _token(self, profile: str, env: Mapping[str, str] | None) -> Result:
        """A U2M profile's tokens are where `databricks auth login` kept
        them, if it could: see `plaintext`."""
        env = env or {}
        parser = databricks_file(env)
        if not parser.has_section(profile):
            return Result(1, "", f"Error: resolve: profile {profile} not found\n")
        u2m = parser[profile].get("auth_type") == "databricks-cli"
        if u2m and not (plaintext(env, parser) and token_cache(env).is_file()):
            return Result(1, "", NOT_SIGNED_IN)
        if self.databricks_token is None:
            return Result(1, "", "Error: a new access token could not be retrieved\n")
        return Result(0, f'{{"access_token": "{self.databricks_token}"}}\n', "")

    def _launchctl(self, args: list[str]) -> Result:
        domain = f"gui/{os.getuid()}"
        verb, rest = args[0], args[1:]
        if verb == "bootstrap" and rest[:1] == [domain]:
            with open(rest[1], "rb") as plist:
                label = plistlib.load(plist)["Label"]
            if self.unit(label).loaded:
                return Result(5, "", "Bootstrap failed: 5: Input/output error\n")
            self.unit(label).loaded = True
            self._start(label)
            return Result(0, "", "")
        target = (args[-1] if args else "").removeprefix(domain + "/")
        unit = self.units.get(target)
        if unit is None or not unit.loaded:
            return Result(113, "", f'Could not find service "{target}" in domain for user gui\n')
        if verb == "print":
            state = "running" if unit.running else "not running"
            return Result(0, f"{domain}/{target} = {{\n\tstate = {state}\n}}\n", "")
        if verb == "bootout":
            self._stop(target)
            return Result(0, "", "")
        if verb == "kickstart" and rest[:1] == ["-k"]:
            self._start(target)
            return Result(0, "", "")
        raise AssertionError(f"a launchctl command the test doesn't expect: {args}")

    def _systemctl(self, args: list[str]) -> Result:
        if args == ["daemon-reload"]:
            return Result(0, "", "")
        label = args[-1].removesuffix(".service")
        unit = self.unit(label)
        match args[:-1]:
            case ["is-enabled"]:
                return Result(0, "enabled\n", "") if unit.loaded else Result(1, "disabled\n", "")
            case ["is-active"]:
                return Result(0, "active\n", "") if unit.running else Result(3, "inactive\n", "")
            case ["enable"]:
                unit.loaded = True
            case ["restart"]:
                self._start(label)
            case ["disable", "--now"]:
                self._stop(label)
            case _:
                raise AssertionError(f"a systemctl command the test doesn't expect: {args}")
        return Result(0, "", "")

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
