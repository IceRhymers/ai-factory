"""Rendering: the resolved roles, the Jinja environment and its helpers, and
PROTOCOL.md, whose people's copy for each sample spec is a golden file."""

import re
import shlex
from dataclasses import replace
from pathlib import Path

import pytest

from ai_factory.catalog.load import (
    ASK_TOOLS,
    PREAMBLE_TEMPLATE,
    RoleMeta,
    automation_template,
    catalog_roles,
    protocol_sections,
)
from ai_factory.render.context import Role, agent_name, project_name, roles
from ai_factory.render.jinja import (
    MISSING,
    Helpers,
    RenderError,
    full_name,
    missing,
    render,
    render_text,
)
from ai_factory.render.protocol import people_protocol, role_protocol, split_sections
from ai_factory.render.tree import header, normalise, with_header
from ai_factory.spec import FactorySpec, load
from ai_factory.spec.model import AUTOMATION_ROLES, Harness

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"
SPECS = [ACME, *sorted((ROOT / "tests" / "fixtures" / "specs" / "valid").glob("*.yaml"))]
HARNESSES: tuple[Harness, ...] = ("claude-native", "codex-native")
INSTRUCTIONS_LIMITS = {"claude-native": 10_000, "codex-native": 32_000}
"""Bytes, as the shell quotes the text (rule 13)."""


def _spec_id(path: Path) -> str:
    return "acme" if path == ACME else path.stem


def _spec(path: Path = ACME) -> FactorySpec:
    spec = load(path).spec
    assert spec is not None
    return spec


def _golden(path: Path) -> Path:
    """Where a sample spec's rendered tree is: next to acme, else under tests/golden."""
    return path.parent if path == ACME else ROOT / "tests" / "golden" / path.stem


# Resolved roles


def test_roles_resolve_the_defaults() -> None:
    spec = _spec()
    resolved = roles(spec)
    assert list(resolved) == [*spec.roles.catalog(), "security_reviewer"]
    assert resolved["builder"].model == spec.inference.models["strong"]
    assert resolved["foreman"].model == spec.inference.models["fast"]
    assert resolved["builder"].max_concurrent == 2
    assert resolved["release"].max_concurrent == 1
    assert {role.harness for role in resolved.values()} == {"claude-native"}
    assert not resolved["docs"].enabled
    reviewer = resolved["reviewer"]
    assert (reviewer.prompt, reviewer.prompt_loc) == (
        "roles/reviewer.md",
        ("roles", "reviewer", "overlay"),
    )
    assert not reviewer.custom and reviewer.meta == catalog_roles()["reviewer"]
    custom = resolved["security_reviewer"]
    assert custom.custom and custom.meta.lanes == ("review",)
    assert custom.prompt_loc == ("roles", "custom", "security_reviewer", "prompt")


def test_roles_take_harness_and_model_from_the_spec() -> None:
    owner = roles(_spec(ROOT / "tests" / "fixtures" / "specs" / "valid" / "owner.yaml"))
    assert owner["reviewer"].harness == "codex-native"
    assert owner["reviewer"].model == "system.ai.gpt-6-1"
    assert owner["builder"].harness == "claude-native"
    assert owner["builder"].max_concurrent == 1
    no_tests = roles(_spec(ROOT / "tests" / "fixtures" / "specs" / "valid" / "no-tests.yaml"))
    assert no_tests["changelog"].meta.lanes == ("daily",)
    assert no_tests["changelog"].model == "system.ai.claude-sonnet-4-6"
    assert no_tests["perf_reviewer"].model == "system.ai.claude-opus-4-8"
    minimal = roles(_spec(ROOT / "tests" / "fixtures" / "specs" / "valid" / "minimal.yaml"))
    assert minimal["janitor"].model == "system.ai.claude-sonnet-4-6"


def test_names() -> None:
    spec = _spec()
    assert agent_name(spec, "ci_medic") == "acme-ci_medic"
    assert project_name(spec, "plan") == "Acme · Plan"


# Helpers


def test_tool_names_on_each_harness() -> None:
    spec, reviewer = _spec(), catalog_roles()["reviewer"]
    claude = Helpers(spec, reviewer, "claude-native")
    assert claude.tool("factory_verdict") == "mcp__omnigent__factory__factory_verdict"
    assert claude.tool("ask") == "AskUserQuestion"
    assert Helpers(spec, reviewer, "codex-native").tool("ask") == "request_user_input"
    foreman = Helpers(spec, catalog_roles()["foreman"], "codex-native")
    assert foreman.tool("sys_user_inbox_post") == "mcp__omnigent__sys_user_inbox_post"
    assert full_name("sys_session_list") == "mcp__omnigent__sys_session_list"


def test_tool_fails_for_a_tool_the_role_lacks() -> None:
    spec, foreman = _spec(), catalog_roles()["foreman"]
    with pytest.raises(RenderError, match="foreman doesn't have that tool"):
        Helpers(spec, foreman, "claude-native").tool("factory_verdict")
    with pytest.raises(RenderError, match="doesn't ask"):
        Helpers(spec, foreman, "claude-native").tool("ask")
    lenient = Helpers(spec, foreman, "claude-native", lenient=True)
    assert lenient.tool("factory_verdict") == missing("factory_verdict")
    assert lenient.tool("ask") == missing("ask")


def test_people_see_every_tool_by_its_short_name() -> None:
    people = Helpers(_spec())
    assert people.tool("factory_verdict") == "factory_verdict"
    assert people.has_tool("factory_dispatch") and people.has_tool("ask")
    assert people.for_role("release")


def test_has_tool_and_for_role() -> None:
    spec, reviewer, docs = _spec(), catalog_roles()["reviewer"], catalog_roles()["docs"]
    helpers = Helpers(spec, reviewer, "claude-native")
    assert helpers.has_tool("ask") and helpers.has_tool("factory_verdict")
    assert not helpers.has_tool("factory_survey")
    assert helpers.for_role("check") and helpers.for_role("reviewer")
    assert not helpers.for_role("daily") and not helpers.for_role("builder")
    assert Helpers(spec, docs, "claude-native").for_role("daily")


def test_label() -> None:
    helpers = Helpers(_spec())
    assert helpers.label("in-review") == "factory:in-review"
    assert helpers.label("priority") == "factory:priority"
    with pytest.raises(RenderError, match="not a state"):
        helpers.label("in_review")


def test_a_role_needs_a_harness() -> None:
    with pytest.raises(ValueError):
        Helpers(_spec(), catalog_roles()["builder"])


# The environment


def _overlay_error(source: str, spec: FactorySpec | None = None) -> RenderError:
    spec, role = spec or _spec(), "reviewer"
    context = Helpers(spec, catalog_roles()[role], "claude-native").context()
    loc = ("roles", role, "overlay")
    with pytest.raises(RenderError) as caught:
        render_text(source, "roles/reviewer.md", context, loc)
    assert caught.value.loc == loc
    return caught.value


def test_strict_undefined_catches_a_misspelt_name() -> None:
    error = _overlay_error("Review standards.\n\n{{ spec.factory.nmae }}\n")
    assert error.message.startswith("roles/reviewer.md, line 3:")
    assert "nmae" in error.message


def test_errors_name_the_line() -> None:
    syntax = _overlay_error("one\n{% if %}\n")
    assert syntax.message.startswith("roles/reviewer.md, line 2:")
    tool = _overlay_error("one\ntwo\nCall {{ tool('factory_dispatch') }}.\n")
    assert tool.message == (
        "roles/reviewer.md, line 3: tool('factory_dispatch'): reviewer doesn't have that tool"
    )


def test_templates_cant_change_the_spec() -> None:
    spec = _spec()
    _overlay_error("{{ spec.trust.directing_humans.append('mallory') }}", spec)
    _overlay_error("{{ spec.__class__ }}", spec)
    assert spec.trust.directing_humans == ["alice", "bob"]


def test_overlays_can_call_tool() -> None:
    spec = _spec()
    context = Helpers(spec, catalog_roles()["reviewer"], "codex-native").context()
    text = render_text("Ask with {{ tool('ask') }}.\n", "roles/reviewer.md", context)
    assert text == "Ask with request_user_input.\n"


# PROTOCOL.md


def test_split_sections() -> None:
    intro, sections = split_sections("# T\n\nintro\n\n## One\n\na\n\n## Two words\n\nb\n")
    assert intro == "# T\n\nintro\n\n"
    assert sections == {"one": "## One\n\na\n\n", "two-words": "## Two words\n\nb\n"}


@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_people_protocol(path: Path) -> None:
    text = people_protocol(_spec(path))
    intro, sections = split_sections(text)
    assert tuple(sections) == protocol_sections()
    assert intro.startswith("# ")
    assert "mcp__" not in text and MISSING not in text
    assert text.isascii()


@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_people_protocol_matches_its_golden_file(path: Path, update_golden: bool) -> None:
    golden = _golden(path) / "PROTOCOL.md"
    rendered = with_header("PROTOCOL.md", people_protocol(_spec(path)))
    if update_golden:
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(rendered, encoding="utf-8", newline="\n")
    assert golden.is_file(), f"no {golden}; run pytest --update-golden"
    assert normalise(golden.read_text(encoding="utf-8")) == normalise(rendered), (
        f"{golden} is stale; run pytest --update-golden"
    )


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_role_protocol_keeps_only_the_roles_sections(path: Path, harness: Harness) -> None:
    spec = _spec(path)
    for name, role in roles(spec).items():
        text = role_protocol(spec, role.meta, harness)
        _, sections = split_sections(text)
        assert tuple(sections) == role.meta.protocol, name
        assert text.startswith("## Principles\n"), name
        assert MISSING not in text, name


def test_role_protocol_fails_when_a_kept_section_lacks_a_tool() -> None:
    foreman = catalog_roles()["foreman"]
    assert "factory_unclaim" not in foreman.tool_names
    sessions = foreman.model_copy(update={"protocol": ("principles", "sessions")})
    with pytest.raises(RenderError, match=r"`sessions` section .*<<missing:factory_unclaim>>"):
        role_protocol(_spec(), sessions, "claude-native")


# Instructions, as T6's bundles will assemble them


def _instructions(spec: FactorySpec, role: Role) -> str:
    context = Helpers(spec, role.meta, role.harness).context()
    parts = [render(role.meta.template, context), role_protocol(spec, role.meta, role.harness)]
    if role.harness == "claude-native":
        parts.insert(0, render(PREAMBLE_TEMPLATE, context))
    return "\n".join(parts)


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_instructions_render(path: Path, harness: Harness) -> None:
    spec = _spec(path)
    for name, resolved in roles(spec).items():
        role = replace(resolved, harness=harness)
        text = _instructions(spec, role)
        assert text.isascii(), name
        size = len(shlex.quote(text).encode())
        assert size < INSTRUCTIONS_LIMITS[harness], f"{name}: {size} bytes"
        if harness == "claude-native":
            assert text.startswith("Before anything else, load your tools."), name
            select = re.search(r"`select:(\S+)`", text)
            assert select is not None
            assert select.group(1).split(",") == [full_name(t) for t in role.meta.tool_names]
        for used in re.findall(r"mcp__omnigent__(?:factory__)?(\w+)", text):
            assert used in role.meta.tool_names, (name, used)
        if not role.meta.asks:
            assert ASK_TOOLS[harness] not in text, name


def test_only_the_scout_loads_source_servers() -> None:
    spec = _spec()
    resolved = roles(spec)
    scout = _instructions(spec, resolved["scout"])
    assert "one `ToolSearch` call\neach, its name as the query: `slack`" in scout
    assert "source MCP server" not in _instructions(spec, resolved["builder"])


@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_automations_and_workflow_render(path: Path) -> None:
    spec = _spec(path)
    for key, name in AUTOMATION_ROLES.items():
        meta: RoleMeta = catalog_roles()[name]
        context = Helpers(spec, meta, "claude-native").context(automation=key)
        assert render(automation_template(key), context).strip()
    workflow = render("workflows/check.yml.j2", Helpers(spec).context(version="0.1.0"))
    assert "uvx --from 'ai-factory==0.1.0' aif validate" in workflow
    assert "aif render --check" in workflow


# The generated header


def test_header() -> None:
    assert header("PROTOCOL.md", "1.2.3") == (
        "<!-- generated by ai-factory 1.2.3 from factory.yaml; don't edit -->\n"
    )
    assert header("bundles/acme-builder/config.yaml", "1.2.3").startswith("# generated")
    assert header("docs/pipeline.dot", "1.2.3").startswith("// generated")
    assert with_header("PROTOCOL.md", "# P\n", "1.2.3").endswith(" -->\n\n# P\n")
    assert with_header("a.yaml", "x: 1\n", "1.2.3").endswith("edit\nx: 1\n")
    assert normalise(with_header("a.yaml", "x: 1\n", "1.2.3")) == normalise(
        with_header("a.yaml", "x: 1\n", "9.9.9")
    )
