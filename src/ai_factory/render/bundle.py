"""Each role's Omnigent bundle: `config.yaml`, `instructions.md` and an MCP server
file per server, under `bundles/<role>/` in the factory repo.

`config.yaml` and the server files come from closed models, so a field the
models lack, such as `spawn`, can't be rendered, and rule 13
(`render.omnigent_check`) reads them back through the same models.
"""

import shlex
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError

from ai_factory.catalog.load import FACTORY_SERVER, PREAMBLE_TEMPLATE
from ai_factory.render.context import Role, agent_name, roles
from ai_factory.render.jinja import Helpers, RenderError, render, render_text
from ai_factory.render.protocol import role_protocol
from ai_factory.render.tree import OWNED_DIRS, with_header, yaml_text
from ai_factory.spec.issues import Loc
from ai_factory.spec.model import DOCTOR_ROLE, FactorySpec, Harness
from ai_factory.spec.resolve import source_connections

CONFIG = "config.yaml"
INSTRUCTIONS = "instructions.md"
MCP_DIR = "tools/mcp"

PermissionMode = Literal["bypassPermissions", "full-access"]
PERMISSION_MODES: dict[Harness, PermissionMode] = {
    "claude-native": "bypassPermissions",
    "codex-native": "full-access",
}
"""`agents.permission: full` on each harness."""

INSTRUCTIONS_LIMITS: dict[Harness, int] = {"claude-native": 10_000, "codex-native": 32_000}
"""Bytes of `instructions.md`: on claude-native as the shell quotes it, since it
goes on a tmux command line; on codex-native as UTF-8 (spike T0)."""

MCP_TOKEN_ENV = "AIF_MCP_TOKEN"
MCP_TOKEN = f"${{{MCP_TOKEN_ENV}}}"
"""The Factory MCP bearer token. `aif apply` fills it in before the upload."""

INBOX_ROLE = "foreman"
"""The only role with Omnigent's `user_inbox` tools."""

BRIDGE_ROLE = "scout"
"""The only role with source MCP servers."""

DOCTOR_INSTRUCTIONS = "aif doctor runs commands in this agent's sessions, with no model turn.\n"

_FLOW = frozenset({"auth", "args"})


class _Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Auth(_Closed):
    type: Literal["provider"] = "provider"
    name: str
    """The factory host's provider, named after the factory (spike S10d)."""


class ExecutorConfig(_Closed):
    harness: Harness
    permission_mode: PermissionMode


class Executor(_Closed):
    type: Literal["omnigent"] = "omnigent"
    auth: Auth
    model: str
    config: ExecutorConfig


class ToolGroups(_Closed):
    """Omnigent's tool groups that are on by default and that a factory agent
    mustn't have; `comments`, `agent_discovery` and `journal` stay on."""

    scheduled_tasks: Literal[False] = False
    memory: Literal[False] = False
    policies: Literal[False] = False
    projects: Literal[False] = False
    browser: Literal[False] = False
    user_inbox: bool


class Sandbox(_Closed):
    type: Literal["none"] = "none"


class OsEnv(_Closed):
    sandbox: Sandbox


class Guardrails(_Closed):
    policies: dict[str, dict[str, Any]]


class BundleConfig(_Closed):
    """A bundle's `config.yaml`."""

    spec_version: Literal[1] = 1
    name: str
    description: str
    executor: Executor
    instructions: Literal["instructions.md"] = "instructions.md"
    skills: Literal["none"] = "none"
    tool_groups: ToolGroups
    timers: Literal[False] = False
    """Omnigent 0.24 gives agents `sys_timer_set` unless this is off, and saves a
    timer of two minutes or more on the server as a scheduled task."""
    os_env: OsEnv | None = None
    """Only with `agents.sandbox: none`."""
    guardrails: Guardrails | None = None
    """Only with `agents.policies`."""


class HttpServer(_Closed):
    name: str
    transport: Literal["http"] = "http"
    url: str
    headers: dict[str, str]


class StdioServer(_Closed):
    name: str
    transport: Literal["stdio"] = "stdio"
    command: Literal["aif"] = "aif"
    args: list[str]


McpServer = Annotated[HttpServer | StdioServer, Field(discriminator="transport")]
_SERVER: TypeAdapter[HttpServer | StdioServer] = TypeAdapter(McpServer)


@dataclass(frozen=True)
class Bundle:
    role: Role
    name: str
    """The agent's name, `<factory>-<role>`."""
    files: dict[str, str]
    """Each file's text, by its path in the bundle."""
    overlay: str | None
    """The overlay or custom prompt as `instructions.md` holds it."""

    @property
    def directory(self) -> str:
        """Where the factory repo holds it."""
        return f"bundles/{self.role.name}"


def bundles(spec: FactorySpec, root: Path) -> list[Bundle]:
    """A bundle for every role the spec lists, enabled or not. `root` is the
    factory repo, which holds the overlays and custom prompts."""
    return [bundle(spec, role, root) for role in roles(spec).values()]


def bundle(spec: FactorySpec, role: Role, root: Path) -> Bundle:
    text, overlay = instructions(spec, role, root)
    settings = config(spec, role)
    files = {CONFIG: with_header(CONFIG, yaml_text(_dump(settings), _FLOW))}
    files[INSTRUCTIONS] = text
    for server in servers(spec, role):
        path = server_path(server.name)
        files[path] = with_header(path, yaml_text(_dump(server), _FLOW))
    return Bundle(role, settings.name, files, overlay)


def config(spec: FactorySpec, role: Role) -> BundleConfig:
    policies = spec.agents.policies
    return BundleConfig(
        name=agent_name(spec, role.name),
        description=role.meta.description,
        executor=Executor(
            auth=Auth(name=spec.factory.name),
            model=role.model,
            config=ExecutorConfig(
                harness=role.harness, permission_mode=PERMISSION_MODES[role.harness]
            ),
        ),
        tool_groups=ToolGroups(
            user_inbox=any(tool.startswith("sys_user_inbox_") for tool in role.meta.tools.omnigent)
        ),
        os_env=OsEnv(sandbox=Sandbox()) if spec.agents.sandbox == "none" else None,
        guardrails=Guardrails(policies=policies) if policies else None,
    )


def doctor_bundle(spec: FactorySpec, role: Role) -> dict[str, str]:
    """The files of `<factory>-doctor`, the agent `aif doctor` runs a command
    in on the factory host: `role`'s harness and model, no tools, and an
    `os_env`, which a session's shell route needs, with no sandbox. The
    factory's agents get none either: Omnigent sandboxes only an agent that
    declares a sandbox, and theirs declare none, or with `agents.sandbox`
    default no `os_env` at all."""
    settings = _dump(config(spec, role))
    settings.pop("guardrails", None)
    settings["name"] = agent_name(spec, DOCTOR_ROLE)
    settings["description"] = "aif doctor's check of the factory host's sandbox"
    settings["tool_groups"] = _dump(ToolGroups(user_inbox=False))
    settings["os_env"] = {"sandbox": _dump(Sandbox())}
    return {CONFIG: yaml_text(settings, _FLOW), INSTRUCTIONS: DOCTOR_INSTRUCTIONS}


def servers(spec: FactorySpec, role: Role) -> list[HttpServer | StdioServer]:
    """The Brain's Factory MCP server, and for the scout a bridge per source
    connection."""
    out: list[HttpServer | StdioServer] = [
        HttpServer(
            name=FACTORY_SERVER,
            url=factory_url(spec),
            headers={"Authorization": f"Bearer {MCP_TOKEN}"},
        )
    ]
    if role.name == BRIDGE_ROLE and not role.custom:
        out += [StdioServer(name=key, args=["mcp-bridge", key]) for key in source_connections(spec)]
    return out


def factory_url(spec: FactorySpec) -> str:
    return f"http://127.0.0.1:{spec.brain.port}/mcp"


def server_path(name: str) -> str:
    return f"{MCP_DIR}/{name}.yaml"


def instructions(spec: FactorySpec, role: Role, root: Path) -> tuple[str, str | None]:
    """`instructions.md`: the harness preamble, the role prompt, its overlay or
    custom prompt, then the role's sections of PROTOCOL.md. Also returns the
    overlay as rendered."""
    context = Helpers(spec, role.meta, role.harness).context()
    parts = []
    if role.harness == "claude-native":
        parts.append(render(PREAMBLE_TEMPLATE, context))
    parts.append(render(role.meta.template, context))
    overlay = None
    if role.prompt is not None:
        source = read_prompt(root, role.prompt, role.prompt_loc)
        overlay = _paragraphs(render_text(source, role.prompt, context, role.prompt_loc))
        parts.append(overlay)
    parts.append(role_protocol(spec, role.meta, role.harness))
    return "\n".join(_paragraphs(part) for part in parts), overlay


def instructions_size(text: str, harness: Harness) -> int:
    """`text`'s size as INSTRUCTIONS_LIMITS counts it."""
    if harness == "claude-native":
        text = shlex.quote(text)
    return len(text.encode())


def read_config(text: str) -> BundleConfig:
    return BundleConfig.model_validate(_load(text))


def read_server(text: str) -> HttpServer | StdioServer:
    return _SERVER.validate_python(_load(text))


def read_prompt(root: Path, path: str, loc: Loc) -> str:
    """A prompt file the spec names at `loc`, from the factory repo at `root`."""
    top = PurePosixPath(path).parts[0]
    if top in OWNED_DIRS:
        raise RenderError(
            f"{path} is in {top}/, which aif render rewrites; keep prompts in roles/", loc
        )
    try:
        return (root / path).read_text(encoding="utf-8")
    except FileNotFoundError:
        raise RenderError(f"{path}: no such file in the factory repo", loc) from None
    except (OSError, UnicodeDecodeError) as error:
        raise RenderError(f"{path}: {error}", loc) from None


def _paragraphs(text: str) -> str:
    """`text` ending in exactly one newline, so the parts join with a blank line."""
    return text.rstrip("\n") + "\n"


def _dump(model: BaseModel) -> dict[str, Any]:
    return model.model_dump(exclude_none=True)


def _load(text: str) -> Any:
    try:
        return YAML(typ="safe", pure=True).load(text)
    except YAMLError as error:
        raise ValueError(f"not YAML: {error}") from None
