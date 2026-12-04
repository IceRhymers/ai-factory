"""Rule 13: every rendered bundle is one Omnigent accepts, and names only the
tools it has. In three parts, each run only when the one before passed:

1. `aif`'s own checks. `config.yaml` and the MCP server files are read back
   through the closed models in `render.bundle`, and checked against the spec:
   the provider, harness, permission mode, model, tool groups, sandbox,
   policies, the Brain's port, the scout's bridges and the size of
   `instructions.md`.
2. Omnigent's loader. The bundle is packed as `aif apply` uploads it and passed
   to `omnigent.server.bundles.validate_agent_bundle`, which `POST /v1/agents`
   runs.
3. Tool names. Omnigent's tool manager lists the tools the bundle registers
   without starting it. Every tool the role's `role.yaml` lists must be
   registered, and every tool name in `instructions.md` must be one the role
   has: a Factory MCP tool from its list, an Omnigent tool from its list, a
   tool of one of its source servers, or its harness's ask tool if it asks.

Parts 2 and 3 use Omnigent internals, not a public API, which is why
ai-factory pins Omnigent to 0.23 and the tests run this on every sample spec.
"""

import io
import json
import re
import tarfile
from collections.abc import Iterator, Mapping
from functools import cache
from typing import Any

from pydantic import ValidationError

from ai_factory.catalog.load import ASK_TOOLS, FACTORY_SERVER, FACTORY_TOOLS
from ai_factory.render.bundle import (
    BRIDGE_ROLE,
    CONFIG,
    INBOX_ROLE,
    INSTRUCTIONS,
    INSTRUCTIONS_LIMITS,
    MCP_DIR,
    MCP_TOKEN,
    PERMISSION_MODES,
    Bundle,
    HttpServer,
    StdioServer,
    factory_url,
    instructions_size,
    read_config,
    read_server,
    server_path,
)
from ai_factory.render.context import agent_name
from ai_factory.render.jinja import MCP_PREFIX
from ai_factory.spec.issues import Issue, Loc
from ai_factory.spec.model import FactorySpec
from ai_factory.spec.resolve import source_connections

RULE = 13

TOOL_NAME = re.compile(rf"\b{MCP_PREFIX}[A-Za-z0-9_]+")
"""A tool of Omnigent's or of a bundle MCP server, as both harnesses name it."""


def check_bundles(spec: FactorySpec, bundles: list[Bundle]) -> list[Issue]:
    return [issue for bundle in bundles for issue in check_bundle(spec, bundle)]


def check_bundle(spec: FactorySpec, bundle: Bundle) -> list[Issue]:
    issues = list(own_checks(spec, bundle))
    if issues:
        return issues
    try:
        agent = load_bundle(bundle.files)
    except Exception as error:  # anything the loader raises is a rejection
        loc = ("agents", "policies") if spec.agents.policies else bundle.role.loc
        return [_issue(bundle, f"Omnigent's loader rejects it: {error}", loc)]
    return list(tool_checks(bundle, registered_tools(agent)))


# Part 1


def own_checks(spec: FactorySpec, bundle: Bundle) -> Iterator[Issue]:
    role, files = bundle.role, bundle.files
    for path in (CONFIG, INSTRUCTIONS):
        if path not in files:
            yield _issue(bundle, f"it has no {path}")
            return
    try:
        config = read_config(files[CONFIG])
    except (ValidationError, ValueError) as error:
        yield _issue(bundle, f"{CONFIG} doesn't read back: {_first_error(error)}")
        return

    policies = spec.agents.policies
    expected: dict[str, Any] = {
        "name": agent_name(spec, role.name),
        "executor.auth.name": spec.factory.name,
        "executor.model": role.model,
        "executor.config.harness": role.harness,
        "executor.config.permission_mode": PERMISSION_MODES[role.harness],
        "tool_groups.user_inbox": role.name == INBOX_ROLE and not role.custom,
        "os_env.sandbox.type": "none" if spec.agents.sandbox == "none" else None,
        "guardrails.policies": policies or None,
    }
    actual: dict[str, Any] = {
        "name": config.name,
        "executor.auth.name": config.executor.auth.name,
        "executor.model": config.executor.model,
        "executor.config.harness": config.executor.config.harness,
        "executor.config.permission_mode": config.executor.config.permission_mode,
        "tool_groups.user_inbox": config.tool_groups.user_inbox,
        "os_env.sandbox.type": config.os_env.sandbox.type if config.os_env else None,
        "guardrails.policies": config.guardrails.policies if config.guardrails else None,
    }
    for key, value in expected.items():
        if actual[key] != value:
            yield _issue(bundle, f"{CONFIG} has {key} {_show(actual[key])}, not {_show(value)}")

    yield from _server_checks(spec, bundle)

    text = files[INSTRUCTIONS]
    size, limit = instructions_size(text, role.harness), INSTRUCTIONS_LIMITS[role.harness]
    if size > limit:
        quoted = " as the shell quotes it" if role.harness == "claude-native" else ""
        yield _issue(
            bundle,
            f"{INSTRUCTIONS} is {size:,} bytes{quoted}; {role.harness} takes at most {limit:,}",
            role.prompt_loc if role.prompt else role.loc,
            f"shorten {role.prompt}" if role.prompt else None,
        )


def _server_checks(spec: FactorySpec, bundle: Bundle) -> Iterator[Issue]:
    role = bundle.role
    bridges = source_connections(spec) if role.name == BRIDGE_ROLE and not role.custom else []
    expected = {server_path(name) for name in (FACTORY_SERVER, *bridges)}
    present = {path for path in bundle.files if path not in (CONFIG, INSTRUCTIONS)}
    for path in sorted(present - expected):
        yield _issue(bundle, f"it has {path}, which it shouldn't")
    for path in sorted(expected - present):
        yield _issue(bundle, f"it has no {path}")
    for path in sorted(present & expected):
        try:
            server = read_server(bundle.files[path])
        except (ValidationError, ValueError) as error:
            yield _issue(bundle, f"{path} doesn't read back: {_first_error(error)}")
            continue
        if server_path(server.name) != path:
            yield _issue(bundle, f"{path} names the server `{server.name}`")
        elif server.name == FACTORY_SERVER:
            factory = HttpServer(
                name=FACTORY_SERVER,
                url=factory_url(spec),
                headers={"Authorization": f"Bearer {MCP_TOKEN}"},
            )
            if server != factory:
                yield _issue(
                    bundle,
                    f"{path} isn't the Brain on port {spec.brain.port} with the token {MCP_TOKEN}",
                )
        elif server != StdioServer(name=server.name, args=["mcp-bridge", server.name]):
            yield _issue(bundle, f"{path} isn't `aif mcp-bridge {server.name}`")


# Part 2


def pack(files: Mapping[str, str]) -> bytes:
    """The bundle as the tar.gz `aif apply` uploads: its files at their paths."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for path in sorted(files):
            data = files[path].encode()
            info = tarfile.TarInfo(path)
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


def load_bundle(files: Mapping[str, str]) -> Any:
    """Omnigent's AgentSpec for the bundle, as `POST /v1/agents` would load it."""
    from omnigent.server.bundles import validate_agent_bundle

    _policy_registry()
    return validate_agent_bundle(pack(files))


@cache
def _policy_registry() -> None:
    """Loads the policy handlers a server has at startup: Omnigent's built-in ones.
    A server can add its own (`policy_modules`), which this check can't see."""
    from omnigent.policies.registry import load_registry

    load_registry()


# Part 3


def registered_tools(agent: Any) -> set[str]:
    """The Omnigent tools the bundle registers, without their prefix. MCP servers'
    tools are the runner's and not listed."""
    from omnigent.tools.manager import ToolManager

    return set(ToolManager(agent, os_env_schema_only=True).get_tool_names())


def tool_checks(bundle: Bundle, registered: set[str]) -> Iterator[Issue]:
    role, meta = bundle.role, bundle.role.meta
    for tool in meta.tools.omnigent:
        if tool not in registered:
            yield _issue(bundle, f"its role has `{tool}`, which the bundle doesn't register")
    for tool in meta.tools.factory:
        if tool not in FACTORY_TOOLS:
            yield _issue(bundle, f"its role has `{tool}`, which isn't a Factory MCP tool")

    text = bundle.files[INSTRUCTIONS]
    servers = {
        path.removeprefix(f"{MCP_DIR}/").removesuffix(".yaml")
        for path in bundle.files
        if path.startswith(f"{MCP_DIR}/")
    }
    for name in dict.fromkeys(TOOL_NAME.findall(text)):
        problem = _tool_problem(name, bundle, registered, servers)
        if problem:
            yield _issue(bundle, problem, *_where(bundle, name))
    for harness, ask in ASK_TOOLS.items():
        if not re.search(rf"\b{ask}\b", text):
            continue
        loc, fix = _where(bundle, ask)
        if not meta.asks:
            message = f"it names `{ask}`, but {role.name} doesn't ask the owner"
            yield _issue(bundle, message, loc, fix)
        elif harness != role.harness:
            yield _issue(
                bundle,
                f"it names `{ask}`, {harness}'s ask tool, on {role.harness}",
                loc,
                'write {{ tool("ask") }} instead',
            )


def _tool_problem(name: str, bundle: Bundle, registered: set[str], servers: set[str]) -> str | None:
    meta = bundle.role.meta
    rest = name.removeprefix(MCP_PREFIX)
    server, nested, tool = rest.partition("__")
    if nested and server == FACTORY_SERVER:
        if tool not in FACTORY_TOOLS:
            return f"it names `{name}`, which isn't a Factory MCP tool"
        if tool not in meta.tools.factory:
            return f"it names `{name}`, but {meta.name} doesn't have `{tool}`"
        return None
    if nested:
        if server in servers:
            return None
        return f"it names `{name}`, but the bundle has no MCP server `{server}`"
    if rest not in registered:
        return f"it names `{name}`, which the bundle doesn't register"
    if rest not in meta.tools.omnigent:
        return f"it names `{name}`, but {meta.name} doesn't have `{rest}`"
    return None


# Issues


def _issue(bundle: Bundle, message: str, loc: Loc | None = None, fix: str | None = None) -> Issue:
    return Issue(RULE, bundle.role.loc if loc is None else loc, f"{bundle.name}: {message}", fix)


def _where(bundle: Bundle, name: str) -> tuple[Loc, str | None]:
    """Where a name in `instructions.md` comes from, and the fix: the overlay or
    custom prompt, if the name is in it; else the role."""
    role = bundle.role
    if role.prompt is not None and bundle.overlay is not None and name in bundle.overlay:
        return role.prompt_loc, f"take it out of {role.prompt}"
    return role.loc, None


def _show(value: Any) -> str:
    return f"`{value}`" if isinstance(value, str) else json.dumps(value)


def _first_error(error: Exception) -> str:
    if isinstance(error, ValidationError):
        first = error.errors()[0]
        where = ".".join(str(part) for part in first["loc"])
        return f"{where}: {first['msg']}" if where else first["msg"]
    return str(error)
