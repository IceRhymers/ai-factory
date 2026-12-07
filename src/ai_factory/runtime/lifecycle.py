"""The item lifecycle: states, lanes and intake routing, as data.

This is the code form of the tables in docs/design/protocol.md (Lifecycle,
Intake routing, Lanes); a test keeps the two the same. In M0 only the spec
rules read it. The Brain's survey reads it from M2.
"""

from dataclasses import dataclass
from typing import Literal

BRAIN = "brain"
"""Moves an item without an agent: on verdicts, answers, triage and defaults."""


@dataclass(frozen=True)
class State:
    name: str
    role: str | None
    """The role items need to leave the state, or None when the Brain moves them
    or the role is a check's (the check's own role, rule 4)."""
    to: tuple[str, ...]
    """The states it leads to."""


STATES: tuple[State, ...] = (
    State("proposed", None, ("clarifying",)),
    State("clarifying", "clarifier", ("ready",)),
    State("ready", "builder", ("building",)),
    State("building", "builder", ("in-review",)),
    State("in-review", None, ("ready-for-test", "changes-requested")),
    State("changes-requested", "builder", ("building",)),
    State("ready-for-test", None, ("testing",)),
    State("testing", None, ("ready-to-merge", "changes-requested")),
    State("ready-to-merge", "release", ("integrated",)),
    State("integrated", "release", ("staged",)),
    State("staged", "release", ("released",)),
    State("released", None, ()),
    State("blocked", None, ()),
)

STATE_NAMES: tuple[str, ...] = tuple(state.name for state in STATES)
STATE = {state.name: state for state in STATES}

MODIFIERS: tuple[str, ...] = ("priority", "paused", "halt")
"""Labels that sit alongside the state label, with the same prefix."""

LABEL_MAX_LENGTH = 50
"""GitHub's limit on a label name."""


@dataclass(frozen=True)
class Lane:
    number: int
    name: str
    picks: tuple[str, ...]
    """The states it picks items from; empty when it picks by something else."""
    role: str
    """The catalog role that works it."""
    custom: Literal["check", "daily"] | None
    """Custom roles with this wiring work it too."""
    claims: bool
    """Whether the dispatch claims the item."""
    claim_to: str | None
    """The state the claim moves the item to, if it moves it."""


LANES: tuple[Lane, ...] = (
    Lane(1, "merge", ("ready-to-merge",), "release", None, True, None),
    Lane(2, "test", ("ready-for-test", "testing"), "tester", "check", True, "testing"),
    Lane(3, "review", ("in-review",), "reviewer", "check", True, None),
    Lane(4, "conflict", (), "builder", None, True, "building"),
    Lane(5, "rework", ("changes-requested",), "builder", None, True, "building"),
    Lane(6, "resume", ("building",), "builder", None, True, None),
    Lane(7, "ci_fix", (), "ci_medic", None, True, None),
    Lane(8, "build", ("ready",), "builder", None, True, "building"),
    Lane(9, "groom", (), "product", None, False, None),
    Lane(10, "daily", (), "docs", "daily", False, None),
)

LANE = {lane.name: lane for lane in LANES}

IntakeMode = Literal["issues", "conversation", "scout", "roadmap", "goals", "factory"]


@dataclass(frozen=True)
class Route:
    """Where items from one intake mode start (protocol.md, Intake routing)."""

    mode: IntakeMode
    role: str | None
    """The role that creates the items, if one does."""
    first_states: tuple[str, ...]


ROUTES: tuple[Route, ...] = (
    Route("issues", None, ("clarifying", "proposed")),
    Route("conversation", "intake", ("ready", "clarifying")),
    Route("scout", "scout", ("proposed",)),
    Route("roadmap", "product", ("ready", "clarifying")),
    Route("goals", "product", ("proposed", "clarifying")),
    Route("factory", None, ("ready",)),
)
"""`factory` is factory-found work, such as CI breakage on main; it is always on.
A directing human can also label an issue `ready` themselves."""

ROUTE = {route.mode: route for route in ROUTES}


def edges(*, test_checks: bool, environments: bool) -> dict[str, tuple[str, ...]]:
    """The states each state leads to, in lifecycle order.

    With no test checks, `in-review` goes straight to `ready-to-merge`. With no
    environments, the release train tags `integrated` items as released.
    """
    out = {state.name: state.to for state in STATES}
    if not test_checks:
        out["in-review"] = ("ready-to-merge", "changes-requested")
    if not environments:
        out["integrated"] = ("released",)
    return out


Gate = Literal["merge", "staging", "prod"]


def gates(*, environments: bool) -> dict[Gate, tuple[str, str]]:
    """The edge each autonomy gate guards. With no environments there is no
    staging, and the prod gate guards `integrated` to `released`."""
    if not environments:
        return {"merge": ("ready-to-merge", "integrated"), "prod": ("integrated", "released")}
    return {
        "merge": ("ready-to-merge", "integrated"),
        "staging": ("integrated", "staged"),
        "prod": ("staged", "released"),
    }


def reachable(first_states: set[str], *, test_checks: bool, environments: bool) -> list[str]:
    """The states items can reach from `first_states`, in lifecycle order."""
    leads_to = edges(test_checks=test_checks, environments=environments)
    seen: set[str] = set()
    todo = list(first_states)
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(leads_to[name])
    return [name for name in STATE_NAMES if name in seen]
