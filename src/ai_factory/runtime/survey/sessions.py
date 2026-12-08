"""Claims and worker sessions, as the tick and the janitor both read them.

A claim whose session has stopped running for `stalls.grace` is a stall: the
survey releases it, and the resume lane picks the item up again if it is
`building` (protocol.md, Claims and worktrees). An idle session with no live
claim is archived; with `delete_worktree` unless its item is `building`, as
then the resume lane reuses the worktree. So is each automation run's session
once it has stopped, but the caller's: a run's runner otherwise lives until the
idle timeout reaps it. Only a release run has a worktree to delete.
"""

from collections.abc import Callable
from datetime import datetime, timedelta

from ai_factory.runtime.survey.model import Archive, Claim, Unclaim, View
from ai_factory.spec.model import FactorySpec, duration


class Claims:
    def __init__(self, spec: FactorySpec, view: View, now: datetime) -> None:
        self.view = view
        self.now = now
        grace = duration(spec.limits.stalls.grace)
        self.stalled = {
            claim.id: claim
            for claim in view.claims
            if claim.stopped_at is not None and now - claim.stopped_at >= grace
        }

    def healthy(self, item: int) -> Claim | None:
        """The item's live claim, unless it has stalled."""
        claim = self.view.claim(item)
        return None if claim is None or claim.id in self.stalled else claim

    def unclaims(self) -> list[Unclaim]:
        out = []
        for claim in self.stalled.values():
            gap = self.now - (claim.stopped_at or self.now)
            reason = f"stalled: its session stopped {span(gap)} ago"
            out.append(Unclaim(claim.id, claim.item, reason))
        return out

    def archives(
        self, state_of: Callable[[int], str | None], released: frozenset[str] = frozenset()
    ) -> list[Archive]:
        """Idle sessions with no live claim: those of stalls, and of the claims
        in `released` too."""
        held = {
            claim.session
            for claim in self.view.claims
            if claim.session is not None and claim.id not in self.stalled.keys() | released
        }
        out = [
            Archive(
                session.id,
                session.item,
                session.item is None or state_of(session.item) != "building",
            )
            for session in self.view.sessions
            if not session.running and session.id not in held and session.id != self.view.caller
        ]
        workers = {archive.session for archive in out}
        out += [
            Archive(run.id, None, run.key == "release", run.task)
            for run in self.view.runs
            if not run.running and run.id != self.view.caller and run.id not in workers
        ]
        return out


def span(gap: timedelta) -> str:
    """`25 minutes`, `7 hours`, `3 days`."""
    minutes = int(gap.total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} minutes"
    hours = minutes // 60
    return f"{hours} hours" if hours < 48 else f"{hours // 24} days"
