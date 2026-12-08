"""Bundles: what each role's bundle holds, its instructions, and rule 13, which
every bundle of every sample spec passes on both harnesses, and which a broken
bundle fails in each of its three parts."""

import io
import re
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest

from ai_factory.catalog.load import ASK_TOOLS
from ai_factory.render.bundle import (
    CONFIG,
    INSTRUCTIONS,
    INSTRUCTIONS_LIMITS,
    Bundle,
    bundle,
    bundles,
    instructions,
    instructions_size,
    read_config,
    read_server,
)
from ai_factory.render.context import Role, roles
from ai_factory.render.jinja import RenderError, full_name
from ai_factory.render.omnigent_check import check_bundle, load_bundle, pack, registered_tools
from ai_factory.render.protocol import role_protocol
from ai_factory.render.tree import normalise
from ai_factory.spec import FactorySpec, Issue, load
from ai_factory.spec.model import Harness
from ai_factory.spec.resolve import source_connections

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"
VALID = ROOT / "tests" / "fixtures" / "specs" / "valid"
SPECS = [ACME, *sorted(VALID.glob("*.yaml"))]
HARNESSES: tuple[Harness, ...] = ("claude-native", "codex-native")
PLAN = ROOT / "docs" / "design" / "m0-plan.md"


def _spec_id(path: Path) -> str:
    return "acme" if path == ACME else path.stem


def _spec(path: Path = ACME) -> FactorySpec:
    spec = load(path).spec
    assert spec is not None
    return spec


def _bundles(path: Path = ACME, harness: Harness | None = None) -> dict[str, Bundle]:
    """The spec's bundles by role, all on `harness` if it's given."""
    spec = _spec(path)
    out = {}
    for name, role in roles(spec).items():
        if harness is not None:
            role = replace(role, harness=harness)
        out[name] = bundle(spec, role, path.parent)
    return out


def _edit(bundle: Bundle, path: str, old: str, new: str) -> Bundle:
    assert old in bundle.files[path]
    return replace(bundle, files={**bundle.files, path: bundle.files[path].replace(old, new)})


def _with_policies(spec: FactorySpec, policies: dict[str, dict[str, str]]) -> FactorySpec:
    return spec.model_copy(update={"agents": spec.agents.model_copy(update={"policies": policies})})


def _messages(issues: list[Issue]) -> list[str]:
    assert all(issue.rule == 13 for issue in issues)
    return [issue.message for issue in issues]


# What each bundle holds


def test_the_builders_config_is_the_plans_example() -> None:
    plan = PLAN.read_text(encoding="utf-8")
    example = re.search(
        r"The builder's `config.yaml` for the example:\n\n```yaml\n(.*?)```", plan, re.S
    )
    assert example is not None
    # The plan is history: it names the strong model of its day.
    then = example.group(1).replace("system.ai.claude-opus-4-8", "system.ai.claude-opus-5-5")
    assert normalise(_bundles()["builder"].files[CONFIG]) == normalise(then)


def test_every_listed_role_gets_a_bundle() -> None:
    spec = _spec()
    rendered = bundles(spec, ACME.parent)
    assert [b.role.name for b in rendered] == list(roles(spec))
    docs = next(b for b in rendered if b.role.name == "docs")
    assert not docs.role.enabled
    assert docs.directory == "bundles/docs"
    assert docs.name == "acme-docs"
    minimal = bundles(_spec(VALID / "minimal.yaml"), VALID)
    assert "scout" not in {b.role.name for b in minimal}


def test_config_and_servers() -> None:
    by_role = _bundles()
    for name, b in by_role.items():
        config = read_config(b.files[CONFIG])
        assert config.name == f"acme-{name}"
        assert config.tool_groups.user_inbox == (name == "foreman")
        assert config.os_env is None and config.guardrails is None
        factory = read_server(b.files["tools/mcp/factory.yaml"])
        assert factory.model_dump() == {
            "name": "factory",
            "transport": "http",
            "url": "http://127.0.0.1:6790/mcp",
            "headers": {"Authorization": "Bearer ${AIF_MCP_TOKEN}"},
        }
    scout = by_role["scout"].files
    assert sorted(scout) == [
        CONFIG,
        INSTRUCTIONS,
        "tools/mcp/factory.yaml",
        "tools/mcp/glean.yaml",
        "tools/mcp/jira.yaml",
        "tools/mcp/slack.yaml",
    ]
    assert scout["tools/mcp/jira.yaml"].endswith(
        "name: jira\ntransport: stdio\ncommand: aif\nargs: [mcp-bridge, jira]\n"
    )
    assert read_config(by_role["security_reviewer"].files[CONFIG]).description == (
        "Reviews changes that touch auth, secrets or Unity Catalog grants"
    )


def test_codex_and_the_container_host() -> None:
    codex = read_config(_bundles(VALID / "codex.yaml")["builder"].files[CONFIG])
    assert codex.executor.config.harness == "codex-native"
    assert codex.executor.config.permission_mode == "full-access"
    container = _bundles(VALID / "container.yaml")["builder"].files
    assert container[CONFIG].endswith("os_env:\n  sandbox:\n    type: none\n")
    # The Brain listens on 0.0.0.0:6791; agents on the host reach it on loopback.
    factory = read_server(container["tools/mcp/factory.yaml"])
    assert factory.model_dump()["url"] == "http://127.0.0.1:6791/mcp"


def test_policies_pass_through() -> None:
    policy = {"type": "function", "handler": "omnigent.policies.builtins.safety.ask_on_os_tools"}
    spec = _with_policies(_spec(), {"ask_os": policy})
    builder = bundle(spec, roles(spec)["builder"], ACME.parent)
    assert builder.files[CONFIG].endswith(
        "guardrails:\n  policies:\n    ask_os:\n      type: function\n"
        "      handler: omnigent.policies.builtins.safety.ask_on_os_tools\n"
    )
    assert check_bundle(spec, builder) == []


# Instructions


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_instructions(path: Path, harness: Harness) -> None:
    spec = _spec(path)
    for name, b in _bundles(path, harness).items():
        text, meta = b.files[INSTRUCTIONS], b.role.meta
        assert text.isascii(), name
        assert "\n\n\n" not in text, name
        size = instructions_size(text, harness)
        assert size <= INSTRUCTIONS_LIMITS[harness], f"{name}: {size} bytes"
        if harness == "claude-native":
            assert text.startswith("Before anything else, load your tools."), name
            select = re.search(r"`select:(\S+)`", text)
            assert select is not None
            assert select.group(1).split(",") == [full_name(t) for t in meta.tool_names]
        else:
            assert "ToolSearch" not in text, name
        assert text.endswith("\n\n" + role_protocol(spec, meta, harness)), name
        if not meta.asks:
            assert ASK_TOOLS[harness] not in text, name


def test_sizes_on_claude_native() -> None:
    """Release is the longest, with about 1 KB to spare; overlays count too."""
    sizes = {
        name: instructions_size(b.files[INSTRUCTIONS], "claude-native")
        for name, b in _bundles().items()
    }
    assert max(sizes, key=sizes.__getitem__) == "release"
    assert sizes["release"] < 9_500


def test_a_tester_with_no_environment_runs_the_tests_in_its_worktree() -> None:
    spec = _spec()
    checks = [
        check.model_copy(update={"environment": None}) if check.kind == "test" else check
        for check in spec.pipeline.checks
    ]
    spec = spec.model_copy(update={"pipeline": spec.pipeline.model_copy(update={"checks": checks})})
    text, _ = instructions(spec, roles(spec)["tester"], ACME.parent)
    prompt = text.split("## Principles")[0]
    assert "You run one PR\nhead's tests in your worktree." in prompt
    assert "nothing to deploy or tear\n   down" in prompt
    assert "Put each command you ran and the end of its output in the\n   findings." in prompt
    assert "databricks bundle" not in prompt and "end-to-end" not in prompt
    assert "\n4. " not in prompt


def test_the_overlay_follows_the_prompt() -> None:
    by_role = _bundles()
    reviewer = by_role["reviewer"]
    overlay = (ACME.parent / "roles" / "reviewer.md").read_text(encoding="utf-8")
    assert reviewer.overlay == overlay
    text = reviewer.files[INSTRUCTIONS]
    assert "the review standards after this prompt, if there are any." in text
    assert f"end\n   your turn.\n\n{overlay}\n## Principles\n" in text
    custom = by_role["security_reviewer"].files[INSTRUCTIONS]
    prompt = (ACME.parent / "roles" / "security_reviewer.md").read_text(encoding="utf-8")
    assert f"Your instructions:\n\n{prompt}\n## Principles\n" in custom
    assert by_role["builder"].overlay is None


def test_an_overlay_can_use_the_template_helpers(tmp_path: Path) -> None:
    spec, role = _spec(), roles(_spec())["reviewer"]
    (tmp_path / "roles").mkdir()
    (tmp_path / "roles" / "reviewer.md").write_text("Ask with {{ tool('ask') }}.\n")
    text, overlay = instructions(spec, replace(role, harness="codex-native"), tmp_path)
    assert overlay == "Ask with request_user_input.\n"
    assert "\nAsk with request_user_input.\n\n## Principles\n" in text


def test_a_missing_overlay_names_its_path(tmp_path: Path) -> None:
    spec = _spec()
    with pytest.raises(RenderError) as caught:
        instructions(spec, roles(spec)["reviewer"], tmp_path)
    assert caught.value.message == "roles/reviewer.md: no such file in the factory repo"
    assert caught.value.loc == ("roles", "reviewer", "overlay")
    with pytest.raises(RenderError) as caught:
        instructions(spec, roles(spec)["security_reviewer"], tmp_path)
    assert caught.value.loc == ("roles", "custom", "security_reviewer", "prompt")


def test_the_scout_loads_its_bridges() -> None:
    spec, by_role = _spec(), _bundles()
    scout = by_role["scout"].files
    queries = re.search(r"its name as the query: (.*)\.\n", scout[INSTRUCTIONS])
    assert queries is not None
    assert re.findall(r"`(\w+)`", queries.group(1)) == source_connections(spec)
    assert {f"tools/mcp/{key}.yaml" for key in source_connections(spec)} == set(scout) - {
        CONFIG,
        INSTRUCTIONS,
        "tools/mcp/factory.yaml",
    }
    assert "source MCP server" not in by_role["builder"].files[INSTRUCTIONS]


# Rule 13 on the sample specs


@pytest.mark.parametrize("harness", HARNESSES)
@pytest.mark.parametrize("path", SPECS, ids=_spec_id)
def test_every_bundle_passes_rule_13(path: Path, harness: Harness) -> None:
    spec = _spec(path)
    for name, b in _bundles(path, harness).items():
        assert check_bundle(spec, b) == [], name


def test_pack_uses_paths_in_the_bundle() -> None:
    scout = _bundles()["scout"]
    with tarfile.open(fileobj=io.BytesIO(pack(scout.files)), mode="r:gz") as tar:
        assert sorted(tar.getnames()) == sorted(scout.files)
    agent = load_bundle(scout.files)
    assert agent.name == "acme-scout"
    assert agent.instructions == scout.files[INSTRUCTIONS]
    assert [s.name for s in agent.mcp_servers] == ["factory", "glean", "jira", "slack"]


def test_no_agent_sets_its_own_timers() -> None:
    for name, b in _bundles().items():
        agent = load_bundle(b.files)
        assert agent.timers is False, name
        assert not [t for t in registered_tools(agent) if t.startswith("sys_timer_")], name


# Rule 13 on broken bundles: part 1, aif's own checks


def test_part_1_reads_config_back() -> None:
    spec, builder = _spec(), _bundles()["builder"]
    spawn = replace(
        builder, files={**builder.files, CONFIG: builder.files[CONFIG] + "spawn: true\n"}
    )
    assert _messages(check_bundle(spec, spawn)) == [
        "acme-builder: config.yaml doesn't read back: spawn: Extra inputs are not permitted"
    ]
    skills = _edit(builder, CONFIG, "skills: none", "skills: all")
    assert "skills" in _messages(check_bundle(spec, skills))[0]
    timers = _edit(builder, CONFIG, "timers: false", "timers: true")
    assert "timers" in _messages(check_bundle(spec, timers))[0]


def test_part_1_checks_the_values() -> None:
    spec, by_role = _spec(), _bundles()
    mode = _edit(by_role["reviewer"], CONFIG, "bypassPermissions", "full-access")
    assert _messages(check_bundle(spec, mode)) == [
        "acme-reviewer: config.yaml has executor.config.permission_mode `full-access`, "
        "not `bypassPermissions`"
    ]
    inbox = _edit(by_role["builder"], CONFIG, "user_inbox: false", "user_inbox: true")
    assert _messages(check_bundle(spec, inbox)) == [
        "acme-builder: config.yaml has tool_groups.user_inbox true, not false"
    ]
    provider = _edit(by_role["builder"], CONFIG, "name: acme}", "name: other}")
    assert "executor.auth.name `other`" in _messages(check_bundle(spec, provider))[0]


def test_part_1_checks_the_servers() -> None:
    spec, by_role = _spec(), _bundles()
    port = _edit(by_role["builder"], "tools/mcp/factory.yaml", ":6790/", ":6791/")
    assert _messages(check_bundle(spec, port)) == [
        "acme-builder: tools/mcp/factory.yaml isn't the Brain on port 6790 with the token "
        "${AIF_MCP_TOKEN}"
    ]
    scout = by_role["scout"]
    extra = replace(
        by_role["builder"],
        files={
            **by_role["builder"].files,
            "tools/mcp/slack.yaml": scout.files["tools/mcp/slack.yaml"],
        },
    )
    assert _messages(check_bundle(spec, extra)) == [
        "acme-builder: it has tools/mcp/slack.yaml, which it shouldn't"
    ]
    bridge = _edit(scout, "tools/mcp/jira.yaml", "[mcp-bridge, jira]", "[mcp-bridge, slack]")
    assert _messages(check_bundle(spec, bridge)) == [
        "acme-scout: tools/mcp/jira.yaml isn't `aif mcp-bridge jira`"
    ]


def test_part_1_caps_the_size(tmp_path: Path) -> None:
    spec, role = _spec(), roles(_spec())["reviewer"]
    (tmp_path / "roles").mkdir()
    (tmp_path / "roles" / "reviewer.md").write_text("- Keep it short.\n" * 150)
    claude = bundle(spec, role, tmp_path)
    [issue] = check_bundle(spec, claude)
    assert re.fullmatch(
        r"acme-reviewer: instructions.md is 10,\d{3} bytes as the shell quotes it; "
        r"claude-native takes at most 10,000",
        issue.message,
    )
    assert issue.loc == ("roles", "reviewer", "overlay")
    assert issue.fix == "shorten roles/reviewer.md"
    assert check_bundle(spec, bundle(spec, replace(role, harness="codex-native"), tmp_path)) == []


# Part 2: Omnigent's loader


def test_part_2_runs_omnigents_loader() -> None:
    spec = _with_policies(_spec(), {"shell": {"type": "function", "handler": "os.system"}})
    [issue] = check_bundle(spec, bundle(spec, roles(spec)["builder"], ACME.parent))
    assert issue.loc == ("agents", "policies")
    assert issue.message.startswith("acme-builder: Omnigent's loader rejects it: ")
    assert "'os.system' is not a registered policy handler" in issue.message


# Part 3: tool names


def test_part_3_checks_tool_names_in_the_overlay(tmp_path: Path) -> None:
    spec, role = _spec(), roles(_spec())["reviewer"]
    (tmp_path / "roles").mkdir()
    (tmp_path / "roles" / "reviewer.md").write_text(
        "Then call mcp__omnigent__factory__factory_dispatch, mcp__omnigent__sys_session_message\n"
        "and mcp__omnigent__slack__search.\n"
    )
    issues = check_bundle(spec, bundle(spec, role, tmp_path))
    assert _messages(issues) == [
        "acme-reviewer: it names `mcp__omnigent__factory__factory_dispatch`, but reviewer "
        "doesn't have `factory_dispatch`",
        "acme-reviewer: it names `mcp__omnigent__sys_session_message`, but reviewer doesn't "
        "have `sys_session_message`",
        "acme-reviewer: it names `mcp__omnigent__slack__search`, but the bundle has no MCP "
        "server `slack`",
    ]
    assert {issue.loc for issue in issues} == {("roles", "reviewer", "overlay")}
    assert {issue.fix for issue in issues} == {"take it out of roles/reviewer.md"}


def test_part_3_checks_ask_tools(tmp_path: Path) -> None:
    spec = _spec()
    (tmp_path / "roles").mkdir()
    (tmp_path / "roles" / "reviewer.md").write_text("Ask with request_user_input.\n")
    reviewer = roles(spec)["reviewer"]
    [issue] = check_bundle(spec, bundle(spec, reviewer, tmp_path))
    assert issue.message == (
        "acme-reviewer: it names `request_user_input`, codex-native's ask tool, on claude-native"
    )
    foreman = _bundles()["foreman"]
    asks = _edit(
        foreman, INSTRUCTIONS, "## Principles\n", "Use AskUserQuestion.\n\n## Principles\n"
    )
    assert _messages(check_bundle(spec, asks)) == [
        "acme-foreman: it names `AskUserQuestion`, but foreman doesn't ask the owner"
    ]


def test_part_3_checks_the_roles_tools_are_registered() -> None:
    spec, reviewer = _spec(), roles(_spec())["reviewer"]
    meta = reviewer.meta
    inbox = meta.model_copy(
        update={"tools": meta.tools.model_copy(update={"omnigent": ("sys_user_inbox_post",)})}
    )
    role: Role = replace(reviewer, meta=inbox)
    b = bundle(spec, role, ACME.parent)
    # The renderer turns user_inbox on for a role with its tools; part 1 refuses that.
    assert _messages(check_bundle(spec, b)) == [
        "acme-reviewer: config.yaml has tool_groups.user_inbox true, not false"
    ]
    b = _edit(b, CONFIG, "user_inbox: true", "user_inbox: false")
    # The preamble loads the tool too, so its name is in the instructions.
    assert _messages(check_bundle(spec, b)) == [
        "acme-reviewer: its role has `sys_user_inbox_post`, which the bundle doesn't register",
        "acme-reviewer: it names `mcp__omnigent__sys_user_inbox_post`, which the bundle doesn't "
        "register",
    ]
    factory = (*meta.tools.factory, "factory_nope")
    unknown = meta.model_copy(update={"tools": meta.tools.model_copy(update={"factory": factory})})
    b = bundle(spec, replace(reviewer, meta=unknown), ACME.parent)
    assert _messages(check_bundle(spec, b)) == [
        "acme-reviewer: its role has `factory_nope`, which isn't a Factory MCP tool",
        "acme-reviewer: it names `mcp__omnigent__factory_nope`, which the bundle doesn't register",
    ]
