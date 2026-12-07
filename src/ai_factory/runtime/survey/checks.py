"""What every survey checks first (m2-plan.md, The survey in M2).

In order: the defaults now due, then the kill switch, the control issue's
`factory:halt`, whether the factory host is online, the last check of each
credential the mode needs, and the host limits. The first four stop the whole
survey with `go: false`; the host limits only hold the build lane. There is no
budget check in M2 (D5).
"""

from datetime import datetime

from ai_factory.runtime.survey.model import DefaultDue, Mode, View
from ai_factory.runtime.tracker.model import Snapshot
from ai_factory.spec.model import FactorySpec

NEEDS: dict[Mode, tuple[str, ...]] = {
    "tick": ("github", "inference"),
    "release": ("github", "inference"),
    "janitor": ("github", "inference"),
    "intake": ("github", "inference"),
    "clarify": ("github", "inference"),
}
"""The credentials each mode needs: every lane reads GitHub, and every agent
runs on inference (operations.md, Credential health)."""

CREDENTIALS = {"github": "the GitHub App", "inference": "the identity that runs inference"}


def defaults_due(view: View, now: datetime) -> tuple[DefaultDue, ...]:
    """Open escalations past their deadline, oldest first: their defaults apply
    before anything else."""
    due = sorted(
        ((e.deadline, e) for e in view.escalations if e.deadline is not None and e.deadline <= now),
        key=lambda pair: pair[0],
    )
    return tuple(DefaultDue(e.id, e.item, e.default) for _, e in due)


def stopped(spec: FactorySpec, mode: Mode, snapshot: Snapshot, view: View) -> str | None:
    """Why the survey returns `go: false`, or None."""
    if view.kill == "drain":
        return f"draining: {view.kill_reason}" if view.kill_reason else "draining"
    if view.kill is not None:
        killed = f"killed ({view.kill} kill)"
        return f"{killed}: {view.kill_reason}" if view.kill_reason else killed
    if snapshot.control is not None and "halt" in snapshot.control.modifiers:
        return f"halted: {spec.tracker.label_prefix}halt is on the control issue"
    if not view.host.online:
        return f"the factory host {spec.omnigent.host} is offline"
    for kind in NEEDS[mode]:
        if view.credentials.get(kind) is False:
            return f"{CREDENTIALS[kind]} failed its last credential check"
    return None


def host_limits(spec: FactorySpec, view: View) -> str | None:
    """Why the host can't take a new build, or None."""
    limits = spec.limits.host
    if view.host.worktrees > limits.max_worktrees:
        return f"the host has {view.host.worktrees} worktrees, more than {limits.max_worktrees}"
    free = view.host.free_disk_gb
    if free is not None and free < limits.min_free_disk_gb:
        return f"the host has {free:g} GB free, less than {limits.min_free_disk_gb} GB"
    return None
