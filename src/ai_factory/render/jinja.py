"""The Jinja environment every template renders in, and the helpers it gets.

The names a template sees are listed in `ai_factory.catalog.load`. Overlays and
custom prompts render in the same environment, so they can call `tool()` too.
"""

import traceback
from collections.abc import Mapping
from functools import cache
from typing import Any

from jinja2 import FileSystemLoader, StrictUndefined, Template, TemplateError
from jinja2.sandbox import ImmutableSandboxedEnvironment

from ai_factory.catalog.load import ASK, ASK_TOOLS, CATALOG, FACTORY_SERVER, FACTORY_TOOLS, RoleMeta
from ai_factory.runtime.lifecycle import MODIFIERS, STATE_NAMES
from ai_factory.spec.issues import Loc
from ai_factory.spec.model import FactorySpec, Harness

MCP_PREFIX = "mcp__omnigent__"
"""How both harnesses prefix the tools of Omnigent and of a bundle's MCP servers."""


class RenderError(Exception):
    """A template that can't render: a catalog bug, or a mistake in an overlay or
    a custom prompt, which `loc` then names."""

    def __init__(self, message: str, loc: Loc = ()) -> None:
        super().__init__(message)
        self.message = message
        self.loc = loc


MISSING = "<<missing:"


def missing(tool: str) -> str:
    """What `tool()` writes, while PROTOCOL.md renders for a role, for a tool the
    role lacks. It must not reach a section the role's instructions keep."""
    return f"{MISSING}{tool}>>"


def full_name(tool: str) -> str:
    """A Factory MCP or Omnigent tool's name as the harness shows it."""
    if tool in FACTORY_TOOLS:
        return f"{MCP_PREFIX}{FACTORY_SERVER}__{tool}"
    return f"{MCP_PREFIX}{tool}"


class Helpers:
    """The names every template gets, for one viewer: a role on its harness, or
    people (role None), who see tools by their short names, and the default
    harness's ask tool."""

    def __init__(
        self,
        spec: FactorySpec,
        role: RoleMeta | None = None,
        harness: Harness | None = None,
        *,
        lenient: bool = False,
    ) -> None:
        if (role is None) != (harness is None):
            raise ValueError("a role needs a harness, and people have neither")
        self.spec = spec
        self.role = role
        self.harness = harness
        self.lenient = lenient
        """Write `missing()` for a tool the role lacks, instead of failing."""

    def tool(self, name: str) -> str:
        if self.role is None or self.harness is None:
            return ASK_TOOLS[self.spec.inference.harness] if name == ASK else name
        if self.has_tool(name):
            return ASK_TOOLS[self.harness] if name == ASK else full_name(name)
        if self.lenient:
            return missing(name)
        if name == ASK:
            raise RenderError(f"tool('ask'): {self.role.name} doesn't ask the owner")
        raise RenderError(f"tool({name!r}): {self.role.name} doesn't have that tool")

    def has_tool(self, name: str) -> bool:
        if self.role is None:
            return True
        return self.role.asks if name == ASK else name in self.role.tool_names

    def label(self, state: str) -> str:
        if state not in STATE_NAMES and state not in MODIFIERS:
            raise RenderError(f"label({state!r}): not a state or a modifier")
        return self.spec.tracker.label_prefix + state

    def for_role(self, *names: str) -> bool:
        role = self.role
        if role is None:
            return True
        return (
            role.name in names
            or ("check" in names and "factory_verdict" in role.tools.factory)
            or ("daily" in names and "daily" in role.lanes)
        )

    def context(self, **extra: Any) -> dict[str, Any]:
        return {
            "spec": self.spec,
            "role": self.role,
            "harness": self.harness,
            "tool": self.tool,
            "has_tool": self.has_tool,
            "label": self.label,
            "for_role": self.for_role,
            **extra,
        }


@cache
def environment() -> ImmutableSandboxedEnvironment:
    """Sandboxed and immutable, so a template can't change the spec, and strict, so
    a misspelt name fails the render."""
    return ImmutableSandboxedEnvironment(
        loader=FileSystemLoader(CATALOG),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        autoescape=False,
    )


def render(template: str, context: Mapping[str, Any], loc: Loc = ()) -> str:
    """Renders a catalog template, by its path in the catalog."""
    try:
        compiled = environment().get_template(template)
    except TemplateError as error:
        raise _error(template, error, loc) from None
    return _render(compiled, template, context, loc)


def render_text(source: str, name: str, context: Mapping[str, Any], loc: Loc = ()) -> str:
    """Renders a template that isn't in the catalog, such as an overlay; `name`
    names it in errors."""
    try:
        compiled = environment().from_string(source)
    except TemplateError as error:
        raise _error(name, error, loc) from None
    return _render(compiled, name, context, loc)


def _render(compiled: Template, name: str, context: Mapping[str, Any], loc: Loc) -> str:
    try:
        return compiled.render(context)
    except (RenderError, TemplateError) as error:
        raise _error(name, error, loc) from None


def _error(name: str, error: Exception, loc: Loc) -> RenderError:
    message = error.message if isinstance(error, RenderError) else str(error)
    line = getattr(error, "lineno", None) or _template_line(error)
    where = f"{name}, line {line}" if line else name
    return RenderError(f"{where}: {message}", loc)


def _template_line(error: Exception) -> int | None:
    """The template line an error was raised from: Jinja maps template frames in the
    traceback to their template's lines."""
    frames = [
        frame
        for frame in traceback.extract_tb(error.__traceback__)
        if frame.filename.endswith(".j2") or frame.filename == "<template>"
    ]
    return frames[-1].lineno if frames else None
