"""The host provider: the factory's clone of the monorepo, and its factory host
(docs/design/m1-plan.md, Resources, row 11).

The factory host is an `omnigent host` of the factory's own, which launchd or
systemd runs. It runs from a venv synced from the factory repo's `uv.lock`,
with a `HOME` of its own, and the environment in `host.env`, which its unit
sources first. Its Omnigent config names it `omnigent.host`, keeps its host
id, and has a `gateway` provider named after the factory. The provider's
`auth_command` mints from the principal's profile, or in `owner` mode from
your own login, which `apply` makes with `databricks auth login`. Its tokens
are in a plaintext file under the factory `HOME`, since the OS keyring has no
keychain there.

The host is one resource, made of parts, each checked on this machine alone,
so the plan works before the providers it needs have applied. A change to the
venv, `host.env`, the Omnigent config or the unit restarts the host at once:
M1 has no drain yet. Then `apply` waits for the host to come online.
"""

import hashlib
import io
import json
import math
import os
import plistlib
import re
import shlex
import shutil
import tomllib
import uuid
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML
from ruamel.yaml.comments import CommentedMap
from ruamel.yaml.error import YAMLError

from ai_factory.clients import command
from ai_factory.clients.command import MISSING, Result, Runner
from ai_factory.clients.databricks import read_config, workspace_host
from ai_factory.clients.http import SECRETS, redact
from ai_factory.errors import AifError
from ai_factory.identity import shim
from ai_factory.provision.context import Context
from ai_factory.provision.databricks import SETTINGS, remove_profile, write_setting
from ai_factory.provision.git import Git
from ai_factory.provision.model import Change, Resource
from ai_factory.provision.paths import SECRET_FILE, Paths, private_dir, write_private
from ai_factory.provision.pin import ssh_to_https
from ai_factory.provision.state import atomic_write
from ai_factory.render.context import roles
from ai_factory.spec.model import FactorySpec, Harness, is_alias
from ai_factory.spec.resolve import model_refs

NAME = "host"
HOST = "host"
TIMEOUT = 90.0
"""Seconds to wait for the host to come online, or for launchd to stop it."""
POLL = 2.0
"""Seconds between looks, while waiting."""
ENTRY = "host-service-entry"
"""The command `omnigent host enable` puts in its own unit. It runs the host
non-interactively, exits 0 instead of 78 when the host can't sign in, so the
unit leaves it stopped, and waits while another daemon serves the same host."""
SYSTEM_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
TOOLS = ("tmux", "git", "gh", "databricks")
"""The commands the host runs, besides the harnesses: their directories go on its `PATH`."""
HARNESS_COMMANDS: dict[Harness, str] = {"claude-native": "claude", "codex-native": "codex"}
TIERS = ("fable", "opus", "sonnet", "haiku")
"""Claude Code's model tiers, which the provider pins to the spec's models."""
MARKER = ".aif-uv-lock"
"""In the venv: the sha256 of the `uv.lock` it was synced from."""
CONFIG = "config.yaml"
OWNER = "-owner"
"""What your login's profile adds to the factory's name, in `owner` mode."""
AUTH_STORAGE = "auth_storage"
PLAINTEXT = "plaintext"
"""Where the Databricks CLI keeps your login's tokens, in `owner` mode: in
`.databricks/token-cache.json` under the factory `HOME`, a `0600` file. Its
default, the OS keyring, has no keychain to use under a `HOME` of its own."""
GITCONFIG = "# The factory host's own git config. The clone's names the App's bot.\n"
HOST_ENV_HEADER = (
    "# The factory host's environment, which its unit sources. Written by aif apply.\n"
)
LOGIN_SHELL = "allow_login_shell = false\n"

VENV = "venv"
CLONE = "clone"
GIT_CONFIG = "git config"
SHIM = "gh shim"
HOME = "HOME"
HOST_ENV = "host.env"
OMNIGENT_CONFIG = "Omnigent config"
LOGIN = "your login"
RESTARTS = {VENV, HOST_ENV, OMNIGENT_CONFIG, "launchd unit", "systemd unit"}
"""The parts the running host reads only as it starts."""

_RUNNING = re.compile(r"^\s*state = running\s*$", re.MULTILINE)
_TABLE = re.compile(r"\s*\[")
_LOGIN_SHELL = re.compile(r"\s*allow_login_shell\s*=")

Which = Callable[[str], str | None]
Login = Callable[[Sequence[str], Mapping[str, str]], int]
"""Runs a command on your terminal, uncaptured, and gives its exit code."""


# the factory HOME


def claude_dir(paths: Paths) -> Path:
    return paths.factory_home / ".claude"


def codex_dir(paths: Paths) -> Path:
    return paths.factory_home / ".codex"


def codex_config(paths: Paths) -> Path:
    return codex_dir(paths) / "config.toml"


def gh_dir(paths: Paths) -> Path:
    return paths.factory_home / ".config" / "gh"


def home_dirs(paths: Paths) -> tuple[Path, ...]:
    """The factory `HOME`'s directories, each `0700`."""
    home = paths.factory_home
    return (home, claude_dir(paths), codex_dir(paths), gh_dir(paths).parent, gh_dir(paths))


def git_config(paths: Paths) -> Path:
    return paths.factory_home / ".gitconfig"


def config_path(paths: Paths) -> Path:
    """The host's Omnigent `config.yaml`."""
    return paths.omnigent_config / CONFIG


def unit_part(paths: Paths) -> str:
    return "launchd unit" if paths.platform == "darwin" else "systemd unit"


def owner_profile(spec: FactorySpec) -> str:
    """Your login's profile in the factory's Databricks file, in `owner` mode."""
    return spec.factory.name + OWNER


def auth_profile(spec: FactorySpec) -> str:
    """The profile the provider mints from: the principal's, or your login's."""
    if spec.inference.identity == "owner":
        return owner_profile(spec)
    return spec.identity.databricks.profile


def bot_name(spec: FactorySpec) -> str:
    """The App's bot, as git names it."""
    return f"{spec.identity.github.app.lower()}[bot]"


def bot_email(spec: FactorySpec, bot_id: int | str) -> str:
    return f"{bot_id}+{bot_name(spec)}@users.noreply.github.com"


def credential_helper(spec: FactorySpec, paths: Paths) -> str:
    aif = shlex.quote(str(paths.venv / "bin" / "aif"))
    return f"!{aif} credential git --factory {spec.factory.name}"


def monorepo_url(spec: FactorySpec) -> str:
    return f"https://github.com/{spec.repos.monorepo.name}.git"


# what the host is given


def host_path(paths: Paths, dirs: Sequence[Path]) -> str:
    """The host's `PATH`: the shim, then the tools' directories, then the system's."""
    ordered = [str(paths.shim.parent), *(str(d) for d in dirs), *SYSTEM_PATH]
    return ":".join(dict.fromkeys(ordered))


def host_env(paths: Paths, dirs: Sequence[Path]) -> dict[str, str]:
    """`host.env`'s settings: the factory `HOME` and the config under it, the
    factory's Databricks file, Omnigent's config and data, `TMPDIR` and `PATH`."""
    return {
        "HOME": str(paths.factory_home),
        "CLAUDE_CONFIG_DIR": str(claude_dir(paths)),
        "CODEX_HOME": str(codex_dir(paths)),
        "GH_CONFIG_DIR": str(gh_dir(paths)),
        "GIT_CONFIG_GLOBAL": str(git_config(paths)),
        "DATABRICKS_CONFIG_FILE": str(paths.databricks_file),
        "OMNIGENT_RUNNER_ENV_PASSTHROUGH": "DATABRICKS_CONFIG_FILE",
        "OMNIGENT_CONFIG_HOME": str(paths.omnigent_config),
        "OMNIGENT_DATA_DIR": str(paths.omnigent_data),
        "TMPDIR": str(paths.tmp),
        "PATH": host_path(paths, dirs),
    }


def host_env_text(env: Mapping[str, str]) -> str:
    lines = [f"{key}={shlex.quote(value)}\n" for key, value in env.items()]
    return HOST_ENV_HEADER + "".join(lines)


def auth_command(spec: FactorySpec, paths: Paths) -> str:
    """The provider's `auth_command`: Omnigent's token helper, in the venv,
    minting from the factory's Databricks file."""
    workspace = workspace_host(spec.identity.databricks.workspace)
    python = paths.venv / "bin" / "python"
    return (
        f"DATABRICKS_CONFIG_FILE={shlex.quote(str(paths.databricks_file))} "
        f"{shlex.quote(str(python))} -m omnigent.inner.databricks_token "
        f"--profile {shlex.quote(auth_profile(spec))} --host {shlex.quote(workspace)}"
    )


def tier_models(spec: FactorySpec) -> dict[str, str]:
    """Each of Claude Code's tiers, pinned to the first model the spec names
    that has the tier in its name: `inference.models`, then the roles' and
    automations' own model names. A tier none names stays unpinned."""
    named = [*spec.inference.models.values()]
    named += [ref for _, ref in model_refs(spec) if not is_alias(ref)]
    candidates = list(dict.fromkeys(named))
    pins = {}
    for tier in TIERS:
        found = next((m for m in candidates if tier in re.split(r"[-.]", m)), None)
        if found is not None:
            pins[tier] = found
    return pins


def provider(spec: FactorySpec, paths: Paths) -> dict[str, Any]:
    """The `gateway` provider, named after the factory: AI Gateway's Anthropic
    and OpenAI routes, both minting with the same `auth_command`."""
    workspace = workspace_host(spec.identity.databricks.workspace)
    mint = auth_command(spec, paths)
    anthropic: dict[str, Any] = {
        "base_url": f"{workspace}/ai-gateway/anthropic",
        "auth_command": mint,
    }
    models = tier_models(spec)
    if models:
        anthropic["models"] = models
    openai = {
        "base_url": f"{workspace}/ai-gateway/codex/v1",
        "wire_api": "responses",
        "auth_command": mint,
    }
    return {"kind": "gateway", "anthropic": anthropic, "openai": openai}


def config_text(spec: FactorySpec, paths: Paths, existing: str | None, host_id: str) -> str:
    """The host's `config.yaml`: the existing one, with aif's keys set, its
    comments and other keys kept. aif owns `host.name`, `host.host_id` and the
    factory's provider."""
    yaml = YAML(typ="rt")
    yaml.width = 4096
    data = yaml.load(existing) if existing else None
    if not isinstance(data, dict):
        data = CommentedMap()
    host = data.get("host")
    if not isinstance(host, dict):
        host = data["host"] = CommentedMap()
    host["name"] = spec.omnigent.host
    host["host_id"] = host_id
    providers = data.get("providers")
    if not isinstance(providers, dict):
        providers = data["providers"] = CommentedMap()
    providers[spec.factory.name] = provider(spec, paths)
    out = io.StringIO()
    yaml.dump(data, out)
    return out.getvalue()


def parse_config(path: Path, text: str | None) -> dict[str, Any] | None:
    """The host's Omnigent config, from its text; None when there is none.
    One that isn't a YAML mapping is an AifError."""
    if text is None:
        return None
    try:
        data = YAML(typ="safe").load(text)
    except YAMLError as error:
        first = str(error).strip().splitlines()[0] if str(error).strip() else "it can't be read"
        raise AifError(f"{path} isn't valid YAML: {first}", "fix it, or delete it") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise AifError(f"{path} isn't a mapping", "fix it, or delete it")
    return data


def load_config(paths: Paths) -> dict[str, Any] | None:
    path = config_path(paths)
    return parse_config(path, _read(path))


def config_host_id(config: Mapping[str, Any] | None) -> str | None:
    """The config's host id, if it is one."""
    host = (config or {}).get("host")
    return valid_host_id(host.get("host_id")) if isinstance(host, dict) else None


def parse_host_env(text: str) -> dict[str, str]:
    """`host.env`'s settings, as the shell reads them. A line that isn't one
    `KEY=value` word is a ValueError."""
    env = {}
    for line in text.splitlines():
        words = shlex.split(line, comments=True)
        if not words:
            continue
        key, equals, value = words[0].partition("=")
        if len(words) != 1 or not equals or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ValueError(f"not a setting: {line}")
        env[key] = value
    return env


def valid_host_id(value: Any) -> str | None:
    """A host id as Omnigent keeps it, 32 bare hex digits; None if it isn't one."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return uuid.UUID(str(value)).hex
    except ValueError:
        return None


def unit_command(spec: FactorySpec, paths: Paths) -> list[str]:
    """`/bin/sh`, sourcing `host.env` and then running the host: launchd's own
    `PATH` has no tmux."""
    omnigent = shlex.quote(str(paths.venv / "bin" / "omnigent"))
    script = (
        f"set -a; . {shlex.quote(str(paths.host_env))}; set +a; "
        f"exec {omnigent} {ENTRY} --server {shlex.quote(spec.omnigent.server)}"
    )
    return ["/bin/sh", "-c", script]


def plist(spec: FactorySpec, paths: Paths) -> str:
    """The launchd agent. It restarts the host when it fails, not when
    `host-service-entry` exits 0, and logs to the factory's state directory."""
    return launchd_plist(paths.unit_name, unit_command(spec, paths), paths.host_log)


def launchd_plist(label: str, program: Sequence[str], log: Path) -> str:
    """A launchd agent that runs `program` at load, restarts it when it fails,
    and logs to `log`."""
    payload = {
        "Label": label,
        "ProgramArguments": list(program),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 10,
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
    }
    return plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True).decode()


def systemd_unit(spec: FactorySpec, paths: Paths) -> str:
    """The systemd user service, as `omnigent host enable` writes its own."""
    description = f"ai-factory: {spec.factory.name}'s factory host"
    return systemd_service(description, unit_command(spec, paths), paths.host_log)


def systemd_service(description: str, program: Sequence[str], log: Path) -> str:
    """A systemd user service that runs `program`, restarts it when it fails,
    and appends to `log`."""
    start = " ".join(_systemd_quote(part, dollar=index > 0) for index, part in enumerate(program))
    logged = str(log).replace("%", "%%")
    lines = [
        "[Unit]",
        f"Description={description}",
        "Wants=network-online.target",
        "After=network-online.target",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={start}",
        "Restart=on-failure",
        "RestartPreventExitStatus=78 143",
        "RestartSec=10s",
        f"StandardOutput=append:{logged}",
        f"StandardError=append:{logged}",
        "",
        "[Install]",
        "WantedBy=default.target",
        "",
    ]
    return "\n".join(lines)


def _systemd_quote(value: str, *, dollar: bool) -> str:
    """One quoted word of a unit's command. systemd expands `$` in its
    arguments, but not in its first word."""
    escaped = (
        value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("%", "%%")
    )
    if dollar:
        escaped = escaped.replace("$", "$$")
    return f'"{escaped}"'


def unit_text(spec: FactorySpec, paths: Paths) -> str:
    return plist(spec, paths) if paths.platform == "darwin" else systemd_unit(spec, paths)


def with_login_shell_off(text: str | None) -> str:
    """Codex's `config.toml` with `allow_login_shell = false` at its top, in
    place of any it had: a login shell would source your profile."""
    if text is None:
        return LOGIN_SHELL
    kept, top = [], True
    for line in text.splitlines(keepends=True):
        if top and _TABLE.match(line):
            top = False
        if top and _LOGIN_SHELL.match(line):
            continue
        kept.append(line)
    return LOGIN_SHELL + "".join(kept)


# what this machine holds


@dataclass(frozen=True)
class Service:
    """The host's unit: `loaded` in launchd, or enabled in systemd; and running."""

    loaded: bool
    running: bool


def launchd_domain() -> str:
    return f"gui/{os.getuid()}"


def launchd_target(paths: Paths, label: str | None = None) -> str:
    return f"{launchd_domain()}/{label or paths.unit_name}"


def systemctl(paths: Paths, *args: str, label: str | None = None) -> list[str]:
    """A `systemctl --user` command on the host's service, or on `label`'s."""
    return ["systemctl", "--user", *args, f"{label or paths.unit_name}.service"]


def service_status(
    paths: Paths, run: Callable[[list[str]], Result], label: str | None = None
) -> Service:
    """The host's unit, or `label`'s, as launchd or systemd has it."""
    if paths.platform == "darwin":
        result = run(["launchctl", "print", launchd_target(paths, label)])
        if not result.ok:
            return Service(False, False)
        return Service(True, _RUNNING.search(result.stdout) is not None)
    enabled = run(systemctl(paths, "is-enabled", label=label)).stdout.strip() == "enabled"
    active = run(systemctl(paths, "is-active", label=label)).stdout.strip() == "active"
    return Service(enabled, active)


class HostLive:
    """What this machine holds for the factory host, each read once."""

    def __init__(self, ctx: Context, which: Which) -> None:
        self.ctx = ctx
        self.spec = ctx.spec
        self.paths = ctx.paths
        self.which = which
        self.factory = ctx.spec.factory.name
        self.host = ctx.spec.omnigent.host
        self.workspace = workspace_host(ctx.spec.identity.databricks.workspace)
        self.clone = ctx.paths.clone(ctx.spec.workspace.clone)
        self.aif = ctx.paths.venv / "bin" / "aif"
        self.unit = unit_part(ctx.paths)

    @property
    def run(self) -> Runner:
        return self.ctx.clients.run or command.run

    @property
    def owner(self) -> bool:
        return self.spec.inference.identity == "owner"

    def check(self) -> None:
        """What stops the plan: a profile name that clashes, a clone of
        another repo, or a config file that can't be read."""
        if self.owner and owner_profile(self.spec) == self.spec.identity.databricks.profile:
            raise AifError(
                f"identity.databricks.profile is {owner_profile(self.spec)}, the profile aif "
                "keeps your own login in, in owner mode",
                "set identity.databricks.profile to another name",
            )
        _ = self.cloned, self.config, self.codex

    # the parts

    def todo(self) -> list[str]:
        """The parts to make or change, in the order `apply` does them."""
        checks: list[tuple[str, Callable[[], bool]]] = [
            (VENV, self.venv_ok),
            (CLONE, lambda: self.cloned),
            (GIT_CONFIG, self.git_config_ok),
            (SHIM, self.shim_ok),
            (HOME, self.home_ok),
            (HOST_ENV, self.host_env_ok),
            (OMNIGENT_CONFIG, self.config_ok),
        ]
        if self.owner:
            checks.append((LOGIN, self.login_ok))
        checks.append((self.unit, self.unit_ok))
        return [name for name, ok in checks if not ok()]

    @cached_property
    def lock(self) -> str | None:
        """The sha256 of the factory repo's `uv.lock`; None when it has none."""
        try:
            return hashlib.sha256((self.ctx.root / "uv.lock").read_bytes()).hexdigest()
        except FileNotFoundError:
            return None

    def venv_ok(self) -> bool:
        venv = self.paths.venv
        try:
            synced = (venv / MARKER).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return False
        bins = all((venv / "bin" / name).is_file() for name in ("aif", "omnigent"))
        return self.lock is not None and synced == self.lock and bins

    @cached_property
    def cloned(self) -> bool:
        """Whether the clone is there. Anything else at its path is an AifError."""
        path = self.clone
        if not path.exists():
            return False
        if path.is_dir() and not any(path.iterdir()):
            return False
        origin = Git(path, self.run).origin() if path.is_dir() else None
        if origin is None or not _same_repo(origin, self.spec.repos.monorepo.name):
            raise AifError(
                f"{path} is there, but isn't a clone of {self.spec.repos.monorepo.name}",
                "move it away, or set workspace.clone",
            )
        return True

    def git_config_ok(self) -> bool:
        if not self.cloned:
            return False
        helpers = self.git_config("--get-all", "credential.helper")
        email = self.git_config("--get", "user.email")
        return (
            helpers == ["", credential_helper(self.spec, self.paths)]
            and self.git_config("--get", "user.name") == [bot_name(self.spec)]
            and len(email) == 1
            and _bot_email(self.spec).fullmatch(email[0]) is not None
            and self.git_config("--get", "aif.factory") == [self.factory]
        )

    def git_config(self, *args: str) -> list[str]:
        """The clone's own values of a key."""
        result = self.run(["git", "config", "--local", *args], cwd=self.clone)
        return result.stdout.splitlines() if result.ok else []

    def shim_ok(self) -> bool:
        return shim.current(self.paths.shim, self.factory, str(self.aif))

    def home_ok(self) -> bool:
        paths = self.paths
        if not all(d.is_dir() and d.stat().st_mode & 0o777 == 0o700 for d in home_dirs(paths)):
            return False
        codex = self.codex or {}
        return git_config(paths).is_file() and codex.get("allow_login_shell") is False

    @cached_property
    def codex(self) -> dict[str, Any] | None:
        """Codex's `config.toml` under the factory `HOME`; None when there is none."""
        path = codex_config(self.paths)
        text = _read(path)
        if text is None:
            return None
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError as error:
            raise AifError(f"{path} isn't valid TOML: {error}", "fix it, or delete it") from None

    @cached_property
    def dirs(self) -> tuple[list[Path], list[str]]:
        """The tools' directories, for `PATH`, and the tools not found."""
        harnesses = sorted({r.harness for r in roles(self.spec).values() if r.enabled})
        found, missing = [], []
        for tool in [*TOOLS, *(HARNESS_COMMANDS[h] for h in harnesses)]:
            where = self.which(tool)
            parent = Path(where).parent if where else None
            if parent is None or parent == self.paths.shim.parent:
                missing.append(tool)
            else:
                found.append(parent)
        return found, missing

    @property
    def env(self) -> dict[str, str]:
        return host_env(self.paths, self.dirs[0])

    def host_env_ok(self) -> bool:
        path = self.paths.host_env
        try:
            text = path.read_text(encoding="utf-8")
            mode = path.stat().st_mode & 0o777
        except (OSError, UnicodeDecodeError):
            return False
        tmp = self.paths.tmp
        own_tmp = not tmp.is_relative_to(self.paths.state) or tmp.is_dir()
        return text == host_env_text(self.env) and mode == SECRET_FILE and own_tmp

    @cached_property
    def config_file(self) -> str | None:
        return _read(config_path(self.paths))

    @cached_property
    def config(self) -> dict[str, Any] | None:
        """The host's Omnigent config; None when there is none."""
        return parse_config(config_path(self.paths), self.config_file)

    @property
    def host_id(self) -> str | None:
        return config_host_id(self.config)

    def config_ok(self) -> bool:
        data = self.config
        if data is None:
            return False
        host = data.get("host")
        providers = data.get("providers")
        return (
            isinstance(host, dict)
            and host.get("name") == self.host
            and self.host_id is not None
            and host.get("host_id") == self.host_id
            and isinstance(providers, dict)
            and providers.get(self.factory) == provider(self.spec, self.paths)
        )

    @property
    def login_env(self) -> dict[str, str]:
        """Your environment, without its Databricks settings, with the factory
        `HOME`, where the CLI keeps its token cache, and the factory's
        Databricks file."""
        kept = {k: v for k, v in os.environ.items() if not k.startswith("DATABRICKS_")}
        return {
            **kept,
            "HOME": str(self.paths.factory_home),
            "DATABRICKS_CONFIG_FILE": str(self.paths.databricks_file),
        }

    def login_ok(self) -> bool:
        """Whether your login's profile is there, for the workspace, the CLI
        keeps its tokens in a file, and it mints a token."""
        name = owner_profile(self.spec)
        parser = read_config(self.paths.databricks_file)
        if parser is None or not parser.has_section(name):
            return False
        if workspace_host(parser[name].get("host") or "") != self.workspace:
            return False
        if not parser.has_section(SETTINGS) or parser[SETTINGS].get(AUTH_STORAGE) != PLAINTEXT:
            return False
        result = self.run(["databricks", "auth", "token", "-p", name], env=self.login_env)
        if not result.ok:
            return False
        try:
            token = json.loads(result.stdout).get("access_token")
        except (ValueError, AttributeError):
            return False
        if not isinstance(token, str) or not token:
            return False
        SECRETS.add(token)
        return True

    def unit_ok(self) -> bool:
        return _read(self.paths.unit) == unit_text(self.spec, self.paths)

    # the service

    @property
    def domain(self) -> str:
        return launchd_domain()

    @property
    def target(self) -> str:
        return launchd_target(self.paths)

    def status(self) -> Service:
        return service_status(self.paths, self.run)

    def systemctl(self, *args: str) -> list[str]:
        return systemctl(self.paths, *args)

    def must(self, args: list[str]) -> None:
        """Run a service manager's command that has to work."""
        result = self.run(args)
        if result.ok:
            return
        shown = " ".join(args[:3] if args[0] == "systemctl" else args[:2])
        if result.returncode == MISSING:
            raise AifError(f"{args[0]} isn't on PATH", "run aif doctor, which checks the tools")
        said = _last_line(result.stderr or result.stdout)
        raise AifError(f"{shown} failed" + (f": {said}" if said else ""), "run aif apply again")

    def wait_unloaded(self, timeout: float, poll: float, said: Result | None = None) -> None:
        """Wait for launchd to stop the host and unload its unit."""
        for _ in range(_tries(timeout, poll)):
            if not self.status().loaded:
                return
            self.ctx.clients.sleep(poll)
        stopped = _last_line(said.stderr or said.stdout) if said is not None else ""
        raise AifError(
            f"launchd didn't stop {self.paths.unit_name} within {_seconds(timeout)}"
            + (f": {stopped}" if stopped else ""),
            "run aif apply again",
        )


# the provider


class HostProvider:
    """Plans the factory host as one resource. `login` runs `databricks auth
    login` on your terminal; `which` finds the tools for the host's `PATH`."""

    name = NAME
    needs: tuple[str, ...] = ("github", "app", "databricks")

    def __init__(
        self,
        *,
        login: Login | None = None,
        which: Which | None = None,
        timeout: float = TIMEOUT,
        poll: float = POLL,
    ) -> None:
        self.login = login
        self.which = which or shutil.which
        self.timeout = timeout
        self.poll = poll

    def plan(self, ctx: Context) -> list[Change]:
        live = HostLive(ctx, self.which)
        live.check()
        resource = Resource(NAME, HOST, live.host)
        _record(ctx, live.host_id)
        if live.config_file is None:
            return [Change(resource, "create", _create_detail(live))]
        todo = live.todo()
        service = live.status()
        running = service.loaded and service.running
        if not todo:
            return [Change(resource, "no-op" if running else "update", "" if running else STARTS)]
        detail = ", ".join(todo)
        if not running:
            detail += f"; {STARTS}"
        elif RESTARTS & set(todo):
            detail += "; restarts the host"
        return [Change(resource, "update", detail)]

    def apply(self, ctx: Context, change: Change) -> None:
        if change.resource.kind != HOST or change.action not in ("create", "update"):
            raise ValueError(f"host can't {change.action} {change.resource}")
        live = HostLive(ctx, self.which)
        live.check()
        paths = ctx.paths
        private_dir(paths.share)
        private_dir(paths.state)
        changed = []
        if not live.venv_ok():
            _sync(ctx, live)
            changed.append(VENV)
        if live.cloned:
            _fetch(ctx, live)
        else:
            _clone(live)
            changed.append(CLONE)
        if not live.git_config_ok():
            _configure(ctx, live)
        if shim.write(paths.shim, live.factory, str(live.aif)):
            changed.append(SHIM)
        if not live.home_ok():
            _make_home(live)
        if not live.host_env_ok():
            _write_env(ctx, live)
            changed.append(HOST_ENV)
        host_id = live.host_id or uuid.uuid4().hex
        if not live.config_ok():
            text = config_text(ctx.spec, paths, live.config_file, host_id)
            write_private(config_path(paths), text)
            changed.append(OMNIGENT_CONFIG)
        _record(ctx, host_id)
        if live.owner and not live.login_ok():
            _login(ctx, live, self.login or command.interactive)
        if not live.unit_ok():
            paths.unit.parent.mkdir(parents=True, exist_ok=True)
            atomic_write(paths.unit, unit_text(ctx.spec, paths))
            changed.append(live.unit)
        if self._start(ctx, live, changed):
            self._wait_online(ctx, live, host_id)

    def _start(self, ctx: Context, live: HostLive, changed: list[str]) -> bool:
        """Start the host, or restart it if what it reads as it starts
        changed. Returns whether it did."""
        service = live.status()
        restart = bool(RESTARTS & set(changed))
        if ctx.paths.platform == "darwin":
            if service.loaded and live.unit in changed:
                said = live.run(["launchctl", "bootout", live.target])
                live.wait_unloaded(self.timeout, self.poll, said)
                service = Service(False, False)
            if not service.loaded:
                live.must(["launchctl", "bootstrap", live.domain, str(ctx.paths.unit)])
            elif restart or not service.running:
                live.must(["launchctl", "kickstart", "-k", live.target])
            else:
                return False
            return True
        if live.unit in changed:
            live.must(["systemctl", "--user", "daemon-reload"])
        if not service.loaded:
            live.must(live.systemctl("enable"))
        if restart or not service.running:
            live.must(live.systemctl("restart"))
            return True
        return False

    def _wait_online(self, ctx: Context, live: HostLive, host_id: str) -> None:
        """Wait for the host to connect to the Omnigent server, as itself."""
        client = ctx.clients.omnigent
        tries = _tries(self.timeout, self.poll)
        ctx.clients.sleep(self.poll)
        for attempt in range(tries):
            if any(_online(h, host_id) for h in client.hosts()):
                return
            if attempt < tries - 1:
                ctx.clients.sleep(self.poll)
        raise AifError(
            f"the factory host {live.host} didn't come online on {ctx.spec.omnigent.server} "
            f"within {_seconds(self.timeout)}",
            f"see its log, {ctx.paths.host_log}",
        )


STARTS = "starts the host"


def _create_detail(live: HostLive) -> str:
    """The parts a new host is made of, but a clone that is there already."""
    parts = [*([] if live.cloned else [CLONE]), HOME, HOST_ENV, OMNIGENT_CONFIG]
    return ", ".join([*parts, *([LOGIN] if live.owner else []), live.unit])


def _record(ctx: Context, host_id: str | None) -> None:
    """Record the host's id under its name, and drop any under another name."""
    if host_id is None:
        return
    host = ctx.spec.omnigent.host
    for name in list(ctx.state.resources.get(NAME, {}).get(HOST, {})):
        if name != host:
            ctx.state.remove(NAME, HOST, name)
    ctx.state.put(NAME, HOST, host, {"id": host_id})


def _online(host: Mapping[str, Any], host_id: str) -> bool:
    return host.get("host_id") == host_id and host.get("status") == "online"


# apply's parts


def _sync(ctx: Context, live: HostLive) -> None:
    """Sync the venv from the factory repo's `uv.lock`, exactly."""
    venv = ctx.paths.venv
    if live.lock is None:
        raise AifError(f"there is no uv.lock in {ctx.root}", "run aif apply --only github")
    env = {k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"}
    env["UV_PROJECT_ENVIRONMENT"] = str(venv)
    result = live.run(["uv", "sync", "--locked", "--no-dev"], cwd=ctx.root, env=env)
    if result.returncode == MISSING:
        raise AifError("uv isn't installed", "install uv: https://docs.astral.sh/uv/")
    if not result.ok:
        said = _last_line(result.stderr)
        raise AifError(f"uv sync failed in {ctx.root}" + (f": {said}" if said else ""))
    for name in ("aif", "omnigent"):
        if not (venv / "bin" / name).is_file():
            raise AifError(
                f"uv sync made no {name} in {venv / 'bin'}",
                "check that the factory repo's pyproject.toml pins ai-factory",
            )
    atomic_write(venv / MARKER, live.lock + "\n")


def _git_env(live: HostLive) -> dict[str, str]:
    """Your environment, as the factory host's git: its `HOME` and git config,
    and never a prompt."""
    return {
        **os.environ,
        "HOME": str(live.paths.factory_home),
        "GIT_CONFIG_GLOBAL": str(git_config(live.paths)),
        "GIT_TERMINAL_PROMPT": "0",
    }


def _credentials(live: HostLive) -> list[str]:
    """The App's installation token, and no other credential helper."""
    helper = credential_helper(live.spec, live.paths)
    return ["-c", "credential.helper=", "-c", f"credential.helper={helper}"]


def _clone(live: HostLive) -> None:
    """A full clone of the monorepo, as the App."""
    path = live.clone
    path.parent.mkdir(parents=True, exist_ok=True)
    url = monorepo_url(live.spec)
    args = ["git", *_credentials(live), "clone", "--quiet", url, str(path)]
    result = live.run(args, cwd=path.parent, env=_git_env(live))
    if result.returncode == MISSING:
        raise AifError("git isn't installed", "install git")
    if not result.ok:
        said = _last_line(result.stderr)
        raise AifError(
            f"can't clone {live.spec.repos.monorepo.name} into {path}"
            + (f": {said}" if said else ""),
            "run aif doctor, which checks the App",
        )


def _fetch(ctx: Context, live: HostLive) -> None:
    """Bring the clone up to date. It works as it is if this fails."""
    args = ["git", *_credentials(live), "fetch", "--quiet", "origin"]
    result = live.run(args, cwd=live.clone, env=_git_env(live))
    if not result.ok:
        said = _last_line(result.stderr)
        ctx.warn(f"can't fetch the clone at {live.clone}" + (f": {said}" if said else ""))


def _configure(ctx: Context, live: HostLive) -> None:
    """The clone's own git config: the App's credential helper only, the App's
    bot as author, and the factory."""
    spec = ctx.spec
    helper = credential_helper(spec, ctx.paths)
    sets = [
        ("--replace-all", "credential.helper", ""),
        ("--add", "credential.helper", helper),
        ("user.name", bot_name(spec)),
        ("aif.factory", live.factory),
    ]
    email = live.git_config("--get", "user.email")
    if len(email) != 1 or _bot_email(spec).fullmatch(email[0]) is None:
        slug = spec.identity.github.app.lower()
        bot = ctx.clients.github.bot(slug)
        if bot is None or not isinstance(bot.get("id"), int):
            raise AifError(
                f"GitHub has no account {bot_name(spec)}, the App's bot",
                "run aif apply --only app",
            )
        sets.append(("user.email", bot_email(spec, bot["id"])))
    for args in sets:
        result = live.run(["git", "config", "--local", *args], cwd=live.clone)
        if not result.ok:
            said = _last_line(result.stderr)
            raise AifError(
                f"git config failed in {live.clone}" + (f": {said}" if said else ""),
            )


def _make_home(live: HostLive) -> None:
    paths = live.paths
    for directory in home_dirs(paths):
        private_dir(directory)
    if not git_config(paths).exists():
        write_private(git_config(paths), GITCONFIG)
    codex = live.codex
    if codex is None or codex.get("allow_login_shell") is not False:
        path = codex_config(paths)
        text = with_login_shell_off(_read(path))
        try:
            fixed = tomllib.loads(text).get("allow_login_shell") is False
        except tomllib.TOMLDecodeError:
            fixed = False
        if not fixed:
            raise AifError(
                f"can't set allow_login_shell in {path}",
                "set allow_login_shell = false at its top, before any table",
            )
        write_private(path, text)


def _write_env(ctx: Context, live: HostLive) -> None:
    for tool in live.dirs[1]:
        ctx.warn(f"{tool} isn't on your PATH, so the factory host can't run it")
    write_private(ctx.paths.host_env, host_env_text(live.env), secret=True)
    tmp = ctx.paths.tmp
    if tmp.is_relative_to(ctx.paths.state):
        private_dir(tmp)


def _login(ctx: Context, live: HostLive, login: Login) -> None:
    """Your own login, for the host to mint with in `owner` mode: its profile
    in the factory's Databricks file, and its tokens in a plaintext file in
    the factory `HOME`, which the file's settings name. A login that is
    there, but whose tokens the CLI looked for elsewhere, needs no browser."""
    name = owner_profile(ctx.spec)
    path = ctx.paths.databricks_file
    write_setting(path, AUTH_STORAGE, PLAINTEXT)
    if live.login_ok():
        return
    ctx.echo(f"Sign in to {live.workspace} in your browser, for the factory host to mint with.")
    args = ["databricks", "auth", "login", "--profile", name, "--host", live.workspace]
    code = login(args, live.login_env)
    if code == MISSING:
        raise AifError("the Databricks CLI isn't installed", "install the Databricks CLI")
    if code != 0:
        raise AifError(
            f"databricks auth login failed, for the profile {name}", "run aif apply again"
        )
    if path.exists():
        path.chmod(SECRET_FILE)
    if not live.login_ok():
        raise AifError(
            f"the profile {name} in {path} mints no token after databricks auth login",
            "run aif apply again",
        )


# retire


def retire(ctx: Context, keep: Collection[str] = ()) -> list[str]:
    """Stops the factory host and removes its unit, then its files (retiring,
    step 7): `host.env`, the Omnigent config, your login's profile, the
    factory `HOME`, the shim, the venv, Omnigent's data, the clone and its
    worktrees, and the log. `keep` may name `host_config`, so the host
    reconnects as itself; `owner_login`, your login's profile and its token
    cache; and `databricks_file`, the whole file. Returns what it removed."""
    live = HostLive(ctx, shutil.which)
    paths = ctx.paths
    done = []
    unit = paths.unit
    service = live.status()
    if paths.platform == "darwin":
        if service.loaded:
            said = live.run(["launchctl", "bootout", live.target])
            live.wait_unloaded(TIMEOUT, POLL, said)
    elif service.loaded or service.running:
        live.must(live.systemctl("disable", "--now"))
    if unit.exists():
        unit.unlink()
        if paths.platform != "darwin":
            live.must(["systemctl", "--user", "daemon-reload"])
        done.append(f"the factory host's {live.unit}, {unit}")
    if paths.host_env.exists():
        paths.host_env.unlink()
        done.append(str(paths.host_env))
    if "host_config" not in keep and remove_path(paths.omnigent_config):
        done.append(str(paths.omnigent_config))
    kept_login = "owner_login" in keep or "databricks_file" in keep
    if not kept_login and remove_profile(paths.databricks_file, owner_profile(ctx.spec)):
        done.append(f"the profile {owner_profile(ctx.spec)} in {paths.databricks_file}")
    home = paths.factory_home
    if "owner_login" in keep and home.is_dir():
        removed = [remove_path(entry) for entry in home.iterdir() if entry.name != ".databricks"]
        if any(removed):
            done.append(f"{home}, but for your login's token cache")
    elif remove_path(home):
        done.append(str(home))
    for path in (paths.shim, paths.venv, paths.omnigent_data):
        if remove_path(path):
            done.append(str(path))
    try:
        ours = live.cloned
    except AifError:
        ours = False
    worktrees = paths.worktrees(ctx.spec.workspace.clone)
    if ours and remove_path(live.clone):
        done.append(str(live.clone))
    if ours and remove_path(worktrees):
        done.append(str(worktrees))
    if remove_path(paths.state):
        done.append(str(paths.state))
    ctx.state.remove(NAME, HOST, live.host)
    return done


def remove_path(path: Path) -> bool:
    """Remove a file or a directory tree. Returns whether there was one."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
        return True
    if path.exists() or path.is_symlink():
        path.unlink()
        return True
    return False


# helpers


def _bot_email(spec: FactorySpec) -> re.Pattern[str]:
    return re.compile(rf"\d+\+{re.escape(bot_name(spec))}@users\.noreply\.github\.com")


def _same_repo(origin: str, repo: str) -> bool:
    try:
        url = ssh_to_https(origin)
    except AifError:
        return False
    return url.lower() == f"https://github.com/{repo}".lower()


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise AifError(f"can't read {path}: {error}", "fix it, or delete it") from None


def _tries(timeout: float, poll: float) -> int:
    return max(1, math.ceil(timeout / poll)) if poll > 0 else 1


def _last_line(text: str) -> str:
    lines = text.strip().splitlines()
    return redact(lines[-1]) if lines else ""


def _seconds(seconds: float) -> str:
    return f"{seconds:g} seconds"
