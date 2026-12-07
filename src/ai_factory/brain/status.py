"""The factory's one status and its reason (operations.md, Why did it stop?):
a pure function of what the Brain last saw.

The first that holds wins: killed, draining, down, degraded, held, then
running when work is moving, waiting when the only work left needs the owner,
and idle.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

StatusName = Literal["running", "idle", "waiting", "held", "degraded", "down", "draining", "killed"]
STATUSES: tuple[StatusName, ...] = (
    "running",
    "idle",
    "waiting",
    "held",
    "degraded",
    "down",
    "draining",
    "killed",
)
MOVING = ("building", "in-review", "testing")
"""The states a worker is busy with."""


@dataclass(frozen=True)
class Facts:
    kill: str | None = None
    """The kill's mode, `soft`, `hard` or `drain`; None when there is none."""
    kill_reason: str = ""
    in_turn: int = 0
    """Factory sessions in a turn."""
    down: Sequence[str] = ()
    degraded: Sequence[str] = ()
    held: Sequence[str] = ()
    notices: int = 0
    questions: int = 0
    counts: Mapping[str, int] = field(default_factory=dict)
    tick_on: bool = True


def decide(facts: Facts) -> tuple[StatusName, str]:
    if facts.kill == "drain":
        if facts.in_turn:
            return "draining", f"{_count(facts.in_turn, 'session')} still running"
        return "draining", "safe to restart"
    if facts.kill is not None:
        return "killed", f"{facts.kill} kill: {facts.kill_reason}".rstrip(": ")
    if facts.down:
        return "down", "; ".join(facts.down)
    if facts.degraded:
        return "degraded", "; ".join(facts.degraded)
    if facts.held:
        return "held", "; ".join(facts.held)
    moving = [
        f"{facts.counts[state]} {state.replace('-', ' ')}"
        for state in MOVING
        if facts.counts.get(state)
    ]
    if moving:
        return "running", ", ".join(moving)
    if facts.in_turn:
        return "running", f"{_count(facts.in_turn, 'session')} in a turn"
    if facts.notices or facts.questions:
        parts = [_count(facts.notices, "notice")] if facts.notices else []
        if facts.questions:
            parts.append(_count(facts.questions, "question"))
        return "waiting", " and ".join(parts) + " open"
    ready = facts.counts.get("ready", 0)
    if not ready:
        return "idle", "no ready items"
    if not facts.tick_on:
        return "idle", f"{ready} ready; the tick is off"
    return "idle", f"{ready} ready, for the next tick"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"
