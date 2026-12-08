"""The catalog: role metadata against protocol.md and the lifecycle, and the
templates' structure. test_render.py renders them; the prompts' behaviour is
tested in M2."""

import re
from pathlib import Path

import pytest
from jinja2 import meta

from ai_factory.catalog.load import (
    CATALOG,
    FACTORY_TOOLS,
    RoleMeta,
    catalog_roles,
    custom_role,
    protocol_sections,
    section_slug,
)
from ai_factory.render.jinja import environment
from ai_factory.runtime.lifecycle import LANE, LANES, MODIFIERS, STATE, STATE_NAMES
from ai_factory.spec.model import AUTOMATION_ROLES, CATALOG_ROLES

ROOT = Path(__file__).parent.parent
PROTOCOL_DOC = ROOT / "docs" / "design" / "protocol.md"
TEMPLATES = sorted(p.relative_to(CATALOG).as_posix() for p in CATALOG.rglob("*.j2"))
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
    "projects",
    "targets",
}
OMNIGENT_TOOLS = {"sys_session_get_info", "sys_session_list", "sys_session_get_history"}
"""Omnigent tools every bundle has; `sys_user_inbox_post` needs `user_inbox`."""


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


@pytest.mark.parametrize("template", TEMPLATES)
def test_template_names_only_the_context(template: str) -> None:
    source = (CATALOG / template).read_text(encoding="utf-8")
    assert meta.find_undeclared_variables(environment().parse(source)) <= CONTEXT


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


# The prompts' rules from the field (m2-plan.md, B1)


ACME_BUNDLES = ROOT / "examples" / "acme" / "bundles"


def test_every_bundle_keeps_hosts_and_logs_out_of_comments() -> None:
    for path in sorted(ACME_BUNDLES.glob("*/instructions.md")):
        text = " ".join(path.read_text(encoding="utf-8").split())
        assert "never quote hosts, local paths or logs in them" in text, path


@pytest.mark.parametrize("role", ["builder", "ci_medic"])
def test_the_pushing_roles_read_their_diff(role: str) -> None:
    text = " ".join((ACME_BUNDLES / role / "instructions.md").read_text(encoding="utf-8").split())
    assert "Before each push, read `git diff --stat origin/main...HEAD`" in text
    assert "never push an empty commit to run CI again" in text


def test_a_moves_note_leaves_the_pr_to_the_brain() -> None:
    text = " ".join(
        (ACME_BUNDLES / "builder" / "instructions.md").read_text(encoding="utf-8").split()
    )
    assert "Don't end it with `PR #<n>`: the Brain adds the PR." in text
    assert "Read a failure against your diff before you call it transient" in text
