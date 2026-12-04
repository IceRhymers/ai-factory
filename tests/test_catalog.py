"""The catalog: role metadata against protocol.md and the lifecycle, and the
templates' structure. The prompts' behaviour is tested in M2."""

import re
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from jinja2 import FileSystemLoader, StrictUndefined, meta
from jinja2.sandbox import SandboxedEnvironment

from ai_factory.catalog.load import (
    ASK,
    ASK_TOOLS,
    CATALOG,
    FACTORY_TOOLS,
    PREAMBLE_TEMPLATE,
    PROTOCOL_TEMPLATE,
    RoleMeta,
    automation_template,
    catalog_roles,
    custom_role,
    protocol_sections,
    section_slug,
)
from ai_factory.runtime.lifecycle import LANE, LANES, MODIFIERS, STATE, STATE_NAMES
from ai_factory.spec import FactorySpec, load
from ai_factory.spec.model import AUTOMATION_ROLES, CATALOG_ROLES

ROOT = Path(__file__).parent.parent
SPECS = [
    ROOT / "examples" / "acme" / "factory.yaml",
    *sorted(ROOT.glob("tests/fixtures/specs/valid/*.yaml")),
]
PROTOCOL_DOC = ROOT / "docs" / "design" / "protocol.md"
TEMPLATES = sorted(p.relative_to(CATALOG).as_posix() for p in CATALOG.rglob("*.j2"))
HARNESSES = ("claude-native", "codex-native")
CONTEXT = {
    "spec",
    "role",
    "harness",
    "tool",
    "has_tool",
    "label",
    "for_role",
    "automation",
    "version",
}
OMNIGENT_TOOLS = {"sys_session_get_info", "sys_session_list", "sys_session_get_history"}
"""Omnigent tools every bundle has; `sys_user_inbox_post` needs `user_inbox`."""
INSTRUCTIONS_LIMIT = 10_000
MISSING = "<<missing:"


def _spec_id(path: Path) -> str:
    return "acme" if path.parent.name == "acme" else path.stem


# Role metadata


def test_role_directories() -> None:
    dirs = {p.name for p in (CATALOG / "roles").iterdir() if p.is_dir()}
    assert dirs == set(CATALOG_ROLES)
    for name, role in catalog_roles().items():
        assert role.name == name
        assert (CATALOG / role.template).is_file()
    assert list(catalog_roles()) == list(CATALOG_ROLES)


def test_lanes_and_automations() -> None:
    roles = catalog_roles()
    for name, role in roles.items():
        for lane_name in role.lanes:
            assert LANE[lane_name].role == name, f"{name} lists lane {lane_name}"
        if role.automation is not None:
            assert AUTOMATION_ROLES[role.automation] == name
    for lane in LANES:
        assert lane.name in roles[lane.role].lanes
    for key, name in AUTOMATION_ROLES.items():
        assert roles[name].automation == key


def test_transitions_are_lifecycle_edges() -> None:
    integrated_released = ("integrated", "released")  # with no environments
    for name, role in catalog_roles().items():
        for edge in role.transitions:
            pair = (edge.from_, edge.to)
            assert edge.to in STATE[edge.from_].to or pair == integrated_released, (name, pair)
            assert STATE[edge.from_].role == name, (name, pair)


def _callers() -> dict[str, str]:
    text = PROTOCOL_DOC.read_text(encoding="utf-8")
    section = text.split("## Factory MCP tools", 1)[1]
    rows = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) == 5 and cells[0].startswith("`factory_"):
            rows[cells[0].strip("`")] = cells[1]
    return rows


def _roles_in(callers: str, rows: dict[str, str]) -> set[str]:
    """The roles a Callers cell names; `check` and `daily` stand for custom roles."""
    if same := re.search(r"the same roles as `(\w+)`", callers):
        return _roles_in(rows[same.group(1)], rows)
    if callers == "any role":
        return {*CATALOG_ROLES, "check", "daily"}
    names = {name for name in CATALOG_ROLES if re.search(rf"\b{name}\b", callers)}
    if "custom check roles" in callers:
        names.add("check")
    if "custom daily roles" in callers:
        names.add("daily")
    if "custom roles" in callers:
        names |= {"check", "daily"}
    return names


def _custom(wiring: str) -> RoleMeta:
    lanes = ("review",) if wiring == "check" else ("daily",)
    return custom_role("custom", "A custom role", "check" if wiring == "check" else "daily", lanes)


def test_factory_tools_match_the_protocol_callers() -> None:
    rows = _callers()
    assert tuple(rows) == FACTORY_TOOLS
    roles = {**catalog_roles(), "check": _custom("check"), "daily": _custom("daily")}
    for tool, callers in rows.items():
        expected = _roles_in(callers, rows)
        actual = {name for name, role in roles.items() if tool in role.tools.factory}
        assert actual == expected, f"{tool}: Callers say {sorted(expected)}"


def test_omnigent_tools_and_asks() -> None:
    for name, role in catalog_roles().items():
        allowed = OMNIGENT_TOOLS | ({"sys_user_inbox_post"} if name == "foreman" else set())
        assert set(role.tools.omnigent) <= allowed, name
        if "factory_escalate" in role.tools.factory:
            assert role.asks, f"{name} escalates, so it must ask"
        assert set(role.tools.factory) <= set(FACTORY_TOOLS)


def test_protocol_sections() -> None:
    sections = protocol_sections()
    assert len(set(sections)) == len(sections)
    assert section_slug("Factory MCP tools") == "factory-mcp-tools"
    assert section_slug("Asking the owner") == "asking-the-owner"
    for name, role in catalog_roles().items():
        assert set(role.protocol) <= set(sections), name
        assert list(role.protocol) == sorted(role.protocol, key=sections.index), name
        assert "principles" in role.protocol and "factory-mcp-tools" in role.protocol


def test_custom_roles_copy_a_catalog_role() -> None:
    check, daily = _custom("check"), _custom("daily")
    assert check.tools == catalog_roles()["reviewer"].tools
    assert check.project == "review"
    assert daily.tools == catalog_roles()["docs"].tools
    assert daily.project == "build"
    for role in (check, daily):
        assert role.defaults.model == "strong"
        assert role.automation is None
        assert role.transitions == ()


# Templates


def _env() -> SandboxedEnvironment:
    return SandboxedEnvironment(
        loader=FileSystemLoader(CATALOG),
        undefined=StrictUndefined,
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
    )


def _full_name(tool: str) -> str:
    return f"mcp__omnigent__factory__{tool}" if tool in FACTORY_TOOLS else f"mcp__omnigent__{tool}"


def _context(spec: FactorySpec, role: RoleMeta | None, harness: str | None) -> dict[str, Any]:
    """A stand-in for render/context.py: a tool the role lacks renders as a marker,
    which must not reach the role's instructions."""

    def tool(name: str) -> str:
        if role is None or harness is None:
            return name
        if name == ASK:
            return ASK_TOOLS[harness] if role.asks else f"{MISSING}{name}>>"
        if name not in role.tool_names:
            return f"{MISSING}{name}>>"
        return _full_name(name)

    def has_tool(name: str) -> bool:
        if role is None:
            return True
        return role.asks if name == ASK else name in role.tool_names

    def for_role(*names: str) -> bool:
        if role is None:
            return True
        return (
            role.name in names
            or ("check" in names and "factory_verdict" in role.tools.factory)
            or ("daily" in names and "daily" in role.lanes)
        )

    label: Callable[[str], str] = lambda state: spec.tracker.label_prefix + state  # noqa: E731
    return {
        "spec": spec,
        "role": role,
        "harness": harness,
        "tool": tool,
        "has_tool": has_tool,
        "for_role": for_role,
        "label": label,
    }


def _sections(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    current = None
    for line in text.splitlines(keepends=True):
        if line.startswith("## "):
            current = section_slug(line.removeprefix("## "))
            out[current] = ""
        if current is not None:
            out[current] += line
    return out


def _roles(spec: FactorySpec) -> dict[str, RoleMeta]:
    roles = {name: catalog_roles()[name] for name in spec.roles.catalog()}
    kinds = {check.role: check.kind for check in spec.pipeline.checks}
    for name, custom in spec.roles.custom.items():
        lanes = ("daily",) if custom.wiring == "daily" else (kinds.get(name, "review"),)
        roles[name] = custom_role(name, custom.description, custom.wiring, lanes)
    return roles


def _instructions(spec: FactorySpec, role: RoleMeta, harness: str) -> str:
    env = _env()
    context = _context(spec, role, harness)
    parts = []
    if harness == "claude-native":
        parts.append(env.get_template(PREAMBLE_TEMPLATE).render(context))
    parts.append(env.get_template(role.template).render(context))
    protocol = _sections(env.get_template(PROTOCOL_TEMPLATE).render(context))
    parts += [protocol[slug] for slug in role.protocol]
    return "\n".join(parts)


@pytest.mark.parametrize("template", TEMPLATES)
def test_template_names_only_the_context(template: str) -> None:
    env = _env()
    source = (CATALOG / template).read_text(encoding="utf-8")
    assert meta.find_undeclared_variables(env.parse(source)) <= CONTEXT


def _prose(source: str) -> str:
    """A template's text outside Jinja tags."""
    return re.sub(r"\{\{.*?\}\}|\{%.*?%\}|\{#.*?#\}", "", source, flags=re.S)


@pytest.mark.parametrize("template", TEMPLATES)
def test_template_lints(template: str) -> None:
    source = (CATALOG / template).read_text(encoding="utf-8")
    assert source.isascii(), "templates are ASCII only"
    assert "--add-label" not in source and "--remove-label" not in source
    prose = _prose(source)
    label = rf"factory:(?:{'|'.join(map(re.escape, (*STATE_NAMES, *MODIFIERS)))})\b"
    for pattern in (r"mcp__", r"\bfactory_[a-z]", r"\bsys_[a-z]", label):
        assert not re.search(pattern, prose), f"{pattern} outside tool() or label()"
    assert "AskUserQuestion" not in source and "request_user_input" not in source


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_instructions_render(path: Path, harness: str) -> None:
    spec = load(path).spec
    assert spec is not None
    for name, role in _roles(spec).items():
        text = _instructions(spec, role, harness)
        assert MISSING not in text, (name, [line for line in text.splitlines() if MISSING in line])
        assert text.isascii(), name
        size = len(shlex.quote(text).encode())
        if harness == "claude-native":
            assert size < INSTRUCTIONS_LIMIT, f"{name}: {size} bytes"
            assert text.startswith("Before anything else, load your tools.")
            select = re.search(r"`select:(\S+)`", text)
            assert select is not None
            assert select.group(1).split(",") == [_full_name(t) for t in role.tool_names]
        for used in re.findall(r"mcp__omnigent__(?:factory__)?(\w+)", text):
            assert used in role.tool_names, (name, used)
        if not role.asks:
            assert ASK_TOOLS[harness] not in text, name


@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_people_protocol_renders(path: Path) -> None:
    spec = load(path).spec
    assert spec is not None
    text = _env().get_template(PROTOCOL_TEMPLATE).render(_context(spec, None, None))
    assert list(_sections(text)) == list(protocol_sections())
    assert "mcp__" not in text
    assert text.isascii()


@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_automations_and_workflow_render(path: Path) -> None:
    spec = load(path).spec
    assert spec is not None
    env = _env()
    for key, name in AUTOMATION_ROLES.items():
        context = {**_context(spec, catalog_roles()[name], "claude-native"), "automation": key}
        assert env.get_template(automation_template(key)).render(context).strip()
    workflow = env.get_template("workflows/check.yml.j2").render(version="0.1.0")
    assert "uvx --from 'ai-factory==0.1.0' aif validate" in workflow
    assert "aif render --check" in workflow


def test_strict_undefined_catches_a_misspelt_name() -> None:
    spec = load(SPECS[0]).spec
    assert spec is not None
    template = _env().from_string("{{ spec.factory.nmae }}")
    with pytest.raises(Exception, match="nmae"):
        template.render(_context(spec, None, None))
