"""Org-managed Claude Code and Codex config, read only.

Managed config wins over what Omnigent passes a harness (spike S10), so it
decides whose route and login inference uses, and whether bypass mode is on.
This reads it to say what it sets. It never changes it, and keeps no values,
since they may hold secrets or internal URLs: only the keys, and the command
of the token helper it names, which doctor runs but never shows.

| Source | macOS | Linux |
|---|---|---|
| Claude Code's settings | `/Library/Application Support/ClaudeCode/` | `/etc/claude-code/` |
| Claude Code's preferences | `com.anthropic.claudecode` | |
| Codex's config and requirements | `/etc/codex/` | `/etc/codex/` |
| Codex's preferences | `com.openai.codex` | |

Claude Code's directory holds `managed-settings.json`, the drop-ins in
`managed-settings.d/` and `managed-mcp.json`. Codex's holds
`managed_config.toml` and `requirements.toml`; its managed preferences hold
the same two as base64 TOML. Managed preferences are read from
`/Library/Managed Preferences/`, for the machine and for the user. Every
source found counts, though Claude Code may use only the highest one.
Server-managed Claude Code settings follow a Claude login, which a factory
host's own config has none of, so they aren't read.
"""

import base64
import binascii
import json
import plistlib
import re
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_factory.spec.model import Harness

CLAUDE_DIRECTORY = {
    "darwin": Path("Library/Application Support/ClaudeCode"),
    "linux": Path("etc/claude-code"),
}
CODEX_DIRECTORY = Path("etc/codex")
PREFERENCES = Path("Library/Managed Preferences")
CLAUDE_DOMAIN = "com.anthropic.claudecode"
CODEX_DOMAIN = "com.openai.codex"

CLAUDE_ROUTE_SETTINGS = frozenset(
    {
        "apiKeyHelper",
        "awsAuthRefresh",
        "awsCredentialExport",
        "gcpAuthRefresh",
        "forceLoginMethod",
        "forceLoginGatewayUrl",
        "allowedProviders",
        "modelOverrides",
    }
)
"""Claude Code settings that change where requests go, or whose login they use."""
CLAUDE_ROUTE_ENV = re.compile(
    r"ANTHROPIC_(BASE_URL|API_KEY|AUTH_TOKEN|FOUNDRY_RESOURCE|[A-Z_]+_BASE_URL)"
    r"|CLAUDE_CODE_(OAUTH_TOKEN|SKIP_[A-Z_]+_AUTH"
    r"|USE_(BEDROCK|VERTEX|FOUNDRY|MANTLE|GATEWAY|ANTHROPIC_AWS|ANTHROPIC_GOOGLE_CLOUD))"
    r"|AWS_BEARER_TOKEN_BEDROCK"
)
"""Environment variables that do the same."""
CLAUDE_BYPASS = ("permissions", "disableBypassPermissionsMode")
CLAUDE_HELPER = "apiKeyHelper"
CLAUDE_HELPER_SHELL = "/bin/sh"
"""The shell Claude Code runs `apiKeyHelper` in."""

CODEX_ROUTE_CONFIG = frozenset(
    {
        "model_provider",
        "model_providers",
        "openai_base_url",
        "chatgpt_base_url",
        "oss_provider",
        "profile",
    }
)
"""Codex keys that change the model provider, its URL or its login."""
CODEX_ROUTE_REQUIREMENTS = frozenset(
    {"model_provider", "model_providers", "openai_base_url", "chatgpt_base_url"}
)
CODEX_NO_APPROVALS = "never"
CODEX_FULL_ACCESS = "danger-full-access"
_TOML_LINE = re.compile(r"at line (\d+)")


@dataclass(frozen=True)
class Source:
    """One source of managed config, as found."""

    harness: Harness
    where: str
    """Its path, and the plist key for base64 TOML."""
    keys: tuple[str, ...] = ()
    """Every key it sets: top-level keys, and Claude Code's `env.*` and
    `permissions.*` one level down."""
    pins: tuple[str, ...] = ()
    """The keys that pin inference's route or login."""
    bypass_off: tuple[str, ...] = ()
    """The keys that turn bypass mode off."""
    error: str | None = None
    """Why it couldn't be read."""
    helper: tuple[str, ...] = field(default=(), repr=False)
    """The command that gives the pinned route its token: Claude Code's
    `apiKeyHelper`, as its shell runs it, or the `auth` command of Codex's
    `model_provider`. Never shown."""

    @property
    def others(self) -> tuple[str, ...]:
        """The keys that neither pin inference nor turn bypass mode off."""
        shown = {*self.pins, *self.bypass_off}
        return tuple(k for k in self.keys if k not in shown)


def sources(root: Path, platform: str, user: str) -> list[Source]:
    """The managed config on this machine, Claude Code's first."""
    return [*_claude(root, platform, user), *_codex(root, platform, user)]


# Claude Code


def _claude(root: Path, platform: str, user: str) -> Iterator[Source]:
    directory = root / CLAUDE_DIRECTORY[platform]
    main = directory / "managed-settings.json"
    if main.exists():
        yield _claude_file(main)
    drop_ins = directory / "managed-settings.d"
    if drop_ins.is_dir():
        for path in sorted(drop_ins.glob("*.json")):
            if not path.name.startswith("."):
                yield _claude_file(path)
    mcp = directory / "managed-mcp.json"
    if mcp.exists():
        data, error = _json(mcp)
        keys = tuple(data) if data is not None else ()
        yield Source("claude-native", str(mcp), keys=keys, error=error)
    if platform == "darwin":
        for path in _preferences(root, user, CLAUDE_DOMAIN):
            data, error = _plist(path)
            if data is None:
                yield Source("claude-native", str(path), error=error)
            else:
                yield _claude_settings(str(path), data)


def _claude_file(path: Path) -> Source:
    data, error = _json(path)
    if data is None:
        return Source("claude-native", str(path), error=error)
    return _claude_settings(str(path), data)


def _claude_settings(where: str, data: Mapping[str, Any]) -> Source:
    keys: list[str] = []
    pins: list[str] = []
    for key, value in data.items():
        if key in ("env", "permissions") and isinstance(value, Mapping):
            keys += [f"{key}.{sub}" for sub in value]
            if key == "env":
                pins += [f"env.{name}" for name in value if CLAUDE_ROUTE_ENV.fullmatch(name)]
        else:
            keys.append(key)
            if key in CLAUDE_ROUTE_SETTINGS:
                pins.append(key)
    permissions = data.get(CLAUDE_BYPASS[0])
    bypass_off = (
        (".".join(CLAUDE_BYPASS),)
        if isinstance(permissions, Mapping) and permissions.get(CLAUDE_BYPASS[1]) == "disable"
        else ()
    )
    script = data.get(CLAUDE_HELPER)
    helper = (CLAUDE_HELPER_SHELL, "-c", script) if isinstance(script, str) and script else ()
    return Source("claude-native", where, tuple(keys), tuple(pins), bypass_off, helper=helper)


# Codex


def _codex(root: Path, platform: str, user: str) -> Iterator[Source]:
    directory = root / CODEX_DIRECTORY
    for name, requirements in (("managed_config.toml", False), ("requirements.toml", True)):
        path = directory / name
        if path.exists():
            data, error = _toml_file(path)
            yield _codex_source(str(path), data, error, requirements=requirements)
    if platform != "darwin":
        return
    for path in _preferences(root, user, CODEX_DOMAIN):
        plist, error = _plist(path)
        if plist is None:
            yield Source("codex-native", str(path), error=error)
            continue
        for key, requirements in (
            ("config_toml_base64", False),
            ("requirements_toml_base64", True),
        ):
            if key in plist:
                data, error = _base64_toml(plist[key])
                where = f"{path} ({key})"
                yield _codex_source(where, data, error, requirements=requirements)


def _codex_source(
    where: str, data: Mapping[str, Any] | None, error: str | None, *, requirements: bool
) -> Source:
    if data is None:
        return Source("codex-native", where, error=error)
    route = CODEX_ROUTE_REQUIREMENTS if requirements else CODEX_ROUTE_CONFIG
    pins = tuple(k for k in data if k in route)
    if requirements:
        bypass = [
            k
            for k, wanted in (
                ("allowed_approval_policies", CODEX_NO_APPROVALS),
                ("allowed_sandbox_modes", CODEX_FULL_ACCESS),
            )
            if k in data and wanted not in _strings(data[k])
        ]
    else:
        bypass = [
            k
            for k, wanted in (
                ("approval_policy", CODEX_NO_APPROVALS),
                ("sandbox_mode", CODEX_FULL_ACCESS),
            )
            if k in data and data[k] != wanted
        ]
    helper = () if requirements else _codex_helper(data)
    return Source("codex-native", where, tuple(data), pins, tuple(bypass), helper=helper)


def _codex_helper(data: Mapping[str, Any]) -> tuple[str, ...]:
    """The `auth` command and args of the `model_provider` config names."""
    name, providers = data.get("model_provider"), data.get("model_providers")
    if not (isinstance(name, str) and isinstance(providers, Mapping)):
        return ()
    provider = providers.get(name)
    auth = provider.get("auth") if isinstance(provider, Mapping) else None
    if not isinstance(auth, Mapping):
        return ()
    command, args = auth.get("command"), auth.get("args", [])
    if not (isinstance(command, str) and command) or _strings(args) != args:
        return ()
    return (command, *args)


def _strings(value: Any) -> list[str]:
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


# reading


def _preferences(root: Path, user: str, domain: str) -> Iterator[Path]:
    for path in (
        root / PREFERENCES / f"{domain}.plist",
        root / PREFERENCES / user / f"{domain}.plist",
    ):
        if path.exists():
            yield path


def _json(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as error:
        return None, _os_error(error)
    except UnicodeDecodeError:
        return None, "it isn't UTF-8"
    except json.JSONDecodeError as error:
        return None, f"it isn't valid JSON (line {error.lineno})"
    return _object(data, "a JSON object")


def _toml_file(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        return None, _os_error(error)
    except UnicodeDecodeError:
        return None, "it isn't UTF-8"
    return _toml(text)


def _base64_toml(value: Any) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(value, str | bytes):
        return None, "it isn't base64 text"
    try:
        text = base64.b64decode(value, validate=True).decode("utf-8")
    except (binascii.Error, ValueError):
        return None, "it isn't base64 UTF-8 text"
    return _toml(text)


def _toml(text: str) -> tuple[dict[str, Any] | None, str | None]:
    try:
        return tomllib.loads(text), None
    except tomllib.TOMLDecodeError as error:
        line = _TOML_LINE.search(str(error))
        return None, "it isn't valid TOML" + (f" (line {line[1]})" if line else "")


def _plist(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        with path.open("rb") as file:
            data = plistlib.load(file)
    except OSError as error:
        return None, _os_error(error)
    except (plistlib.InvalidFileException, ValueError):
        return None, "it isn't a valid plist"
    return _object(data, "a plist dictionary")


def _object(data: Any, kind: str) -> tuple[dict[str, Any] | None, str | None]:
    if not isinstance(data, dict):
        return None, f"it isn't {kind}"
    return data, None


def _os_error(error: OSError) -> str:
    return error.strerror or type(error).__name__
