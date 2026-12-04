"""The catalog's role metadata, read from each role's `role.yaml`, and where its
templates are.

Every template is rendered with the same names (render/jinja.py builds them):

- `spec`: the FactorySpec.
- `role`: the RoleMeta being rendered; None for the people's copy of PROTOCOL.md.
- `harness`: the role's harness; None for the people's copy.
- `tool(name)`: a tool's name as the harness shows it; for people, its short
  name. `tool("ask")` is the harness's ask tool (for people, the default
  harness's). Fails for a tool the role lacks, except in PROTOCOL.md, where it
  writes a marker that must not reach the sections the role keeps.
- `has_tool(name)`: whether the role has the tool (always, for people).
- `label(state)`: the tracker label, `<label_prefix><state>`.
- `for_role(*names)`: whether `role` is one of `names` (always, for people).
  `check` stands for every role with `factory_verdict`, `daily` for every role
  in the daily lane.

Automation prompts also get `automation`, and the workflow gets `version`.
Templates are rendered with `trim_blocks` and `lstrip_blocks`, and use ASCII
only.
"""

import re
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from ruamel.yaml import YAML

from ai_factory.spec.model import CATALOG_ROLES
from ai_factory.spec.resolve import CUSTOM_ROLE_MODEL

CATALOG = Path(__file__).parent
"""The catalog's directory; templates are named relative to it."""

PROTOCOL_TEMPLATE = "protocol.md.j2"
PREAMBLE_TEMPLATE = "preamble.md.j2"
CHECK_WORKFLOW_TEMPLATE = "workflows/check.yml.j2"

Project = Literal["plan", "build", "review", "operations"]
PROJECT_NAMES: dict[Project, str] = {
    "plan": "Plan",
    "build": "Build",
    "review": "Review",
    "operations": "Operations",
}
"""Each project and the phase name after `<project_prefix> · `."""

FACTORY_TOOLS: tuple[str, ...] = (
    "factory_survey",
    "factory_dispatch",
    "factory_claim",
    "factory_unclaim",
    "factory_get",
    "factory_transition",
    "factory_verdict",
    "factory_escalate",
    "factory_answer",
    "factory_propose",
    "factory_ready",
)
"""The Brain's tools, served to every bundle as its `factory` MCP server."""

FACTORY_SERVER = "factory"
"""The bundle's MCP server name for the Brain."""

ASK = "ask"
"""What prompts call the harness's ask tool: `tool("ask")`."""

ASK_TOOLS = {"claude-native": "AskUserQuestion", "codex-native": "request_user_input"}
"""The ask tool's name on each harness."""

CHECK_WIRING_LIKE = "reviewer"
DAILY_WIRING_LIKE = "docs"
"""The catalog roles whose metadata custom check and daily roles copy."""


class _Meta(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, populate_by_name=True)


class Transition(_Meta):
    from_: str = Field(alias="from")
    to: str


class Tools(_Meta):
    factory: tuple[str, ...] = ()
    """Factory MCP tools, by their names in protocol.md."""
    omnigent: tuple[str, ...] = ()
    """Omnigent's own tools (`sys_*`)."""


class Defaults(_Meta):
    model: str
    """A model alias; rule 5 checks the spec defines it."""
    max_concurrent: int = Field(1, ge=1)


class RoleMeta(_Meta):
    """What the catalog says about a role, beyond its prompt."""

    name: str
    description: str
    project: Project
    """The Omnigent project its sessions are filed in."""
    lanes: tuple[str, ...] = ()
    """The tick lanes that dispatch it."""
    automation: str | None = None
    """The automation key that runs it."""
    transitions: tuple[Transition, ...] = ()
    """The edges it moves items along. The Brain enforces them from M2."""
    asks: bool = False
    """Whether it may ask the owner with the harness's ask tool."""
    tools: Tools
    protocol: tuple[str, ...]
    """The PROTOCOL.md sections, by slug, that end its instructions."""
    defaults: Defaults
    template: str
    """Its prompt template, relative to the catalog."""

    @property
    def tool_names(self) -> tuple[str, ...]:
        """Every MCP tool it calls: Factory MCP tools, then Omnigent's."""
        return (*self.tools.factory, *self.tools.omnigent)


@cache
def catalog_roles() -> dict[str, RoleMeta]:
    """Every catalog role's metadata, in catalog order."""
    yaml = YAML(typ="safe")
    roles = {}
    for name in CATALOG_ROLES:
        data = yaml.load((CATALOG / "roles" / name / "role.yaml").read_text(encoding="utf-8"))
        roles[name] = RoleMeta.model_validate({**data, "template": f"roles/{name}/prompt.md.j2"})
    return roles


def custom_role(
    name: str, description: str, wiring: Literal["check", "daily"], lanes: tuple[str, ...]
) -> RoleMeta:
    """A custom role's metadata: a check role's is the reviewer's, a daily role's
    the docs role's, with its own name, lanes and prompt header."""
    like = catalog_roles()[CHECK_WIRING_LIKE if wiring == "check" else DAILY_WIRING_LIKE]
    return like.model_copy(
        update={
            "name": name,
            "description": description,
            "lanes": lanes,
            "defaults": Defaults(model=CUSTOM_ROLE_MODEL, max_concurrent=1),
            "template": f"custom/{wiring}.md.j2",
        }
    )


def automation_template(key: str) -> str:
    return f"automations/{key}.md.j2"


def section_slug(heading: str) -> str:
    """A heading's anchor, as GitHub makes it: `Factory MCP tools` → `factory-mcp-tools`."""
    text = re.sub(r"[^\w\- ]", "", heading.strip().lower())
    return text.replace(" ", "-")


def protocol_sections() -> tuple[str, ...]:
    """The slugs of PROTOCOL.md's sections (its `## ` headings), in order."""
    text = (CATALOG / PROTOCOL_TEMPLATE).read_text(encoding="utf-8")
    return tuple(
        section_slug(line.removeprefix("## "))
        for line in text.splitlines()
        if line.startswith("## ")
    )
