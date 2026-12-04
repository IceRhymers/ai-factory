"""runtime/lifecycle.py says what protocol.md's Lifecycle, Intake routing, Lanes
and gate tables say."""

import re
from pathlib import Path

import pytest

from ai_factory.runtime.lifecycle import (
    LANE,
    LANES,
    MODIFIERS,
    ROUTE,
    ROUTES,
    STATE,
    STATE_NAMES,
    edges,
    gates,
    reachable,
)
from ai_factory.spec.model import CATALOG_ROLES

PROTOCOL = Path(__file__).parent.parent / "docs" / "design" / "protocol.md"

Row = dict[str, str]


def _table(first_column: str) -> list[Row]:
    """The rows of the protocol.md table whose header starts with `first_column`."""
    lines = PROTOCOL.read_text(encoding="utf-8").splitlines()
    start = next(
        index for index, line in enumerate(lines) if line.startswith(f"| {first_column} |")
    )
    header = _cells(lines[start])
    rows = []
    for line in lines[start + 2 :]:
        if not line.startswith("|"):
            break
        rows.append(dict(zip(header, _cells(line), strict=True)))
    return rows


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def _ticked(text: str) -> list[str]:
    """The `code` spans in `text` that look like state names."""
    return [
        word for word in re.findall(r"`([^`]+)`", text) if re.fullmatch(r"[a-z]+(-[a-z]+)*", word)
    ]


def _role(text: str) -> str | None:
    """The catalog role a cell names first, if any."""
    words: list[str] = re.findall(r"[a-z_]+", text)
    return next((word for word in words if word in CATALOG_ROLES), None)


def test_states() -> None:
    rows = _table("State")
    assert [_ticked(row["State"])[0] for row in rows] == list(STATE_NAMES)
    for row in rows:
        state = STATE[_ticked(row["State"])[0]]
        assert tuple(name for name in _ticked(row["To"]) if name in STATE) == state.to, state.name


def test_who_moves_each_state() -> None:
    for row in _table("State"):
        state = STATE[_ticked(row["State"])[0]]
        leaves = row["Leaves by"]
        dispatch = re.fullmatch(r"foreman dispatches \(([a-z_]+)\)", leaves)
        if dispatch:
            lane = LANE[dispatch.group(1)]
            assert state.name in lane.picks, state.name
            expected = None if lane.custom == "check" else lane.role
        elif not leaves or leaves.startswith(("Brain", "an answer")):
            expected = None
        else:
            expected = leaves.split()[0].strip(":,")
        assert state.role == expected, state.name


def test_modifiers() -> None:
    labels = [row["Label"] for row in _table("Label")]
    assert [label.strip("`").removeprefix("factory:") for label in labels] == list(MODIFIERS)


def test_lanes() -> None:
    rows = _table("#")
    assert [(int(row["#"]), row["Lane"]) for row in rows] == [
        (lane.number, lane.name) for lane in LANES
    ]
    for row in rows:
        lane = LANE[row["Lane"]]
        assert tuple(_ticked(row["Picks"])) == lane.picks, lane.name
        assert _role(row["Role"]) == lane.role, lane.name
        custom = "custom" in row["Role"]
        assert custom == (lane.custom is not None), lane.name
        claim = row["Claim moves item"]
        assert lane.claims == (claim != "none"), lane.name
        moved = re.match(r"→ `([a-z-]+)`", claim)
        assert (moved.group(1) if moved else None) == lane.claim_to, lane.name
    assert {lane.custom for lane in LANES} == {None, "check", "daily"}


ROUTING_ROWS = {
    "Issue form": ("issues",),
    "Intake agent": ("conversation",),
    "Product, inside an approved roadmap item": ("roadmap",),
    "Product, for a goal": ("goals",),
    "Product, otherwise": ("roadmap", "goals"),
    "Scout": ("scout",),
    "Factory-found work": ("factory",),
}
"""Which intake mode each row of the Intake routing table is about."""


def test_intake_routing() -> None:
    first: dict[str, set[str]] = {route.mode: set() for route in ROUTES}
    makers: dict[str, set[str | None]] = {route.mode: set() for route in ROUTES}
    for row in _table("Source"):
        source = row["Source"]
        modes = next(m for prefix, m in ROUTING_ROWS.items() if source.startswith(prefix))
        for mode in modes:
            first[mode].update(_ticked(row["First state"]))
            makers[mode].add(_role(source.split()[0].lower()))
    for route in ROUTES:
        assert first[route.mode] == set(route.first_states), route.mode
        assert makers[route.mode] == {route.role}, route.mode


FULL = [
    "ready",
    "building",
    "in-review",
    "changes-requested",
    "ready-for-test",
    "testing",
    "ready-to-merge",
    "integrated",
    "staged",
    "released",
]
SHORT = [
    "ready",
    "building",
    "in-review",
    "changes-requested",
    "ready-to-merge",
    "integrated",
    "released",
]


@pytest.mark.parametrize(
    ("first", "test_checks", "environments", "expected"),
    [
        ({"ready"}, True, True, FULL),
        ({"ready"}, False, False, SHORT),
        ({"proposed"}, False, False, ["proposed", "clarifying", *SHORT]),
        ({"ready"}, False, True, [s for s in FULL if s not in ("ready-for-test", "testing")]),
    ],
)
def test_reachable(
    first: set[str], test_checks: bool, environments: bool, expected: list[str]
) -> None:
    assert reachable(first, test_checks=test_checks, environments=environments) == expected


def test_every_route_starts_in_a_state() -> None:
    for route in ROUTES:
        assert set(route.first_states) <= set(STATE_NAMES)
    assert ROUTE["factory"].role is None


def test_gates() -> None:
    table = {row["Gate"].strip("`"): _ticked(row["Guards"]) for row in _table("Gate")}
    assert {gate: list(edge) for gate, edge in gates(environments=True).items()} == table
    leads_to = edges(test_checks=True, environments=True)
    for before, after in gates(environments=True).values():
        assert after in leads_to[before]
    short = gates(environments=False)
    assert short == {"merge": ("ready-to-merge", "integrated"), "prod": ("integrated", "released")}
    assert edges(test_checks=True, environments=False)["integrated"] == ("released",)
