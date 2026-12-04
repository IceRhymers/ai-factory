"""The factory's pipeline as a Graphviz graph, `docs/pipeline.dot`, and the SVG
drawn from it when Graphviz is installed.

The graph shows the intake modes that are on, the states items can reach,
the checks in `in-review` and `testing`, the gates with their modes, and the
lanes the tick works, with the roles that are off in grey.
"""

import shutil
import subprocess
from collections.abc import Iterator

from ai_factory.runtime.lifecycle import (
    LANES,
    ROUTE,
    STATE,
    Gate,
    Lane,
    edges,
    gates,
    reachable,
)
from ai_factory.spec.model import Check, FactorySpec
from ai_factory.spec.resolve import intake_modes

OFF_FILL = "#eeeeee"
OFF_TEXT = "#999999"
OWNER_FILL = "#ffd9b3"
"""States and gates where the owner takes part."""
GATE_EDGE = "#d9822b"

INTAKE_LABELS = {
    "issues": "issues",
    "conversation": "conversation\nintake",
    "scout": "scout",
    "roadmap": "roadmap\nproduct",
    "goals": "goals\nproduct",
    "factory": "factory-found work\nCI breakage, regressions",
}


def pipeline_dot(spec: FactorySpec) -> str:
    """The graph, deterministic for a given spec."""
    return "\n".join(_lines(spec)) + "\n"


def _lines(spec: FactorySpec) -> Iterator[str]:
    test_checks = any(check.kind == "test" for check in spec.pipeline.checks)
    environments = bool(spec.release.environments)
    modes = intake_modes(spec)
    first = {state for mode in modes for state in ROUTE[mode].first_states}
    states = reachable(first, test_checks=test_checks, environments=environments)
    leads_to = edges(test_checks=test_checks, environments=environments)
    guarded = {edge: gate for gate, edge in gates(environments=environments).items()}

    title = f"{spec.factory.display_name}: the pipeline"
    yield "digraph pipeline {"
    yield "  rankdir=LR;"
    yield (
        f'  graph [fontname="Helvetica", nodesep=0.35, ranksep=0.5, label={_quote(title)}, '
        "labelloc=t, fontsize=15];"
    )
    yield (
        '  node  [fontname="Helvetica", fontsize=11, shape=box, style="rounded,filled", '
        'fillcolor="#ffffff"];'
    )
    yield '  edge  [fontname="Helvetica", fontsize=9];'
    yield ""
    yield "  subgraph cluster_intake {"
    yield '    label="Intake"; style="rounded,filled"; fillcolor="#fff7e6"; color="#e0a040";'
    for mode in modes:
        label = _intake_label(spec, mode)
        yield f"    {_quote('intake:' + mode)} [label={_quote(label)}, shape=note];"
    yield "  }"
    yield ""
    for name in states:
        yield f"  {_quote(name)} [{_state_attributes(spec, name)}];"
    yield (
        '  "blocked" [label="blocked\\nescalated; back to its state on an answer", '
        'style="rounded,dashed"];'
    )
    yield ""
    for mode in modes:
        for state in ROUTE[mode].first_states:
            yield f"  {_quote('intake:' + mode)} -> {_quote(state)};"
    for name in states:
        for after in leads_to[name]:
            gate = guarded.get((name, after))
            yield f"  {_quote(name)} -> {_quote(after)}{_gate_attributes(spec, gate)};"
    yield ""
    yield from _lanes(spec)
    yield "}"


def _intake_label(spec: FactorySpec, mode: str) -> str:
    if mode == "scout":
        kinds = list(dict.fromkeys(source.kind for source in spec.intake.scout.sources))
        return "scout\n" + ", ".join(kinds) if kinds else "scout"
    if mode == "goals":
        return "goals\n" + ", ".join(goal.key for goal in spec.intake.goals)
    return INTAKE_LABELS[mode]


def _state_attributes(spec: FactorySpec, name: str) -> str:
    lines = [name, *_state_detail(spec, name)]
    attributes = [f"label={_quote(chr(10).join(lines))}"]
    if name in ("proposed", "clarifying"):
        attributes.append(f'fillcolor="{OWNER_FILL}"')
    return ", ".join(attributes)


def _state_detail(spec: FactorySpec, name: str) -> list[str]:
    triage = spec.intake.triage
    stages = {
        stage: [env.name for env in spec.release.environments if env.stage == stage]
        for stage in ("staging", "prod")
    }
    if name == "proposed":
        return [f"owner triage: {triage.default} after {triage.deadline}"]
    if name in ("in-review", "testing"):
        kind = "review" if name == "in-review" else "test"
        return [_check_line(check) for check in spec.pipeline.checks if check.kind == kind]
    if name == "integrated":
        return [f"merged to {spec.pipeline.base_branch}"]
    if name == "staged" and stages["staging"]:
        return ["deployed to " + ", ".join(stages["staging"])]
    if name == "released" and stages["prod"]:
        return ["deployed to " + ", ".join(stages["prod"])]
    if name == "released":
        return ["tagged"]
    role = STATE[name].role
    return [role] if role else []


def _check_line(check: Check) -> str:
    line = f"{check.key}: {check.role}"
    if check.environment:
        line += f" in {check.environment}"
    if check.paths:
        line += " (" + ", ".join(check.paths) + ")"
    return line


def _gate_attributes(spec: FactorySpec, gate: Gate | None) -> str:
    if gate is None:
        return ""
    settings = getattr(spec.autonomy, gate)
    label = f"{gate} gate: {settings.mode}"
    if settings.deadline:
        label += f", {settings.deadline}"
    if settings.mode == "auto":
        return f" [label={_quote(label)}]"
    return f' [label={_quote(label)}, color="{GATE_EDGE}", fontcolor="{GATE_EDGE}", penwidth=2]'


def _lanes(spec: FactorySpec) -> Iterator[str]:
    enabled = spec.roles.enabled()
    yield "  subgraph cluster_lanes {"
    yield (
        '    label="Lanes, in the order each tick works them"; style="rounded,filled"; '
        'fillcolor="#f4f4f4"; color="#aaaaaa";'
    )
    names = []
    for lane in LANES:
        roles = _lane_roles(spec, lane)
        on = [role for role in roles if role in enabled]
        parts = [
            role if role in enabled else f'<FONT COLOR="{OFF_TEXT}">{role} (off)</FONT>'
            for role in roles
        ]
        label = f"<{lane.number} &middot; {lane.name}<BR/>{', '.join(parts)}>"
        name = f"lane:{lane.name}"
        names.append(_quote(name))
        fill = "" if on else f', fillcolor="{OFF_FILL}", fontcolor="{OFF_TEXT}"'
        yield f"    {_quote(name)} [label={label}{fill}];"
    yield "    " + " -> ".join(names) + " [style=invis];"
    yield "  }"


def _lane_roles(spec: FactorySpec, lane: Lane) -> list[str]:
    """The roles that work a lane: its catalog role, and custom roles wired to it."""
    roles = [lane.role]
    if lane.custom == "daily":
        roles += [name for name, role in spec.roles.custom.items() if role.wiring == "daily"]
    elif lane.custom == "check":
        kind = lane.name
        roles = [
            *dict.fromkeys(check.role for check in spec.pipeline.checks if check.kind == kind)
        ] or roles
    return roles


def _quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return f'"{escaped}"'


# The SVG


def graphviz() -> str | None:
    """Graphviz's `dot`, if it is installed."""
    return shutil.which("dot")


def pipeline_svg(dot_text: str, dot: str) -> str:
    """The graph drawn by Graphviz. Raises RuntimeError if `dot` fails."""
    result = subprocess.run(
        [dot, "-Tsvg"], input=dot_text, capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise RuntimeError(f"Graphviz failed: {result.stderr.strip()}")
    return result.stdout
