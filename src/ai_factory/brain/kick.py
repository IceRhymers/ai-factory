"""Chain kicks (protocol.md, Automations): when a move makes work for a tick
lane, the Brain runs the tick now, rather than at its next scheduled run.

At most one kick a minute. Omnigent skips a run while the last one is still
going, so the Brain doesn't send one then: it retries once, two minutes
later, as it does for a kick the minute held back. No kicks while the factory
is killed or draining, with `brain.chain_kick` off, or while the tick is
paused: a paused tick is the owner's choice.
"""

import logging
import threading
from datetime import datetime, timedelta
from typing import TYPE_CHECKING

from ai_factory.clients.http import HttpError

if TYPE_CHECKING:
    from ai_factory.brain.service import Brain

log = logging.getLogger(__name__)

TICK = "tick"
EVERY = timedelta(minutes=1)
RETRY_AFTER = timedelta(minutes=2)
RETRY_EVERY = 30.0
"""Seconds between the retry loop's looks."""
GOING = frozenset({"scheduled", "running"})
"""A run's statuses while it is still going."""


class Kicker:
    def __init__(self, brain: "Brain") -> None:
        self.brain = brain
        self.last: datetime | None = None
        self.retry: tuple[datetime, str, int | None] | None = None
        """When the one retry is due, and the kick's reason and item."""
        self._lock = threading.Lock()

    def kick(self, reason: str, item: int | None = None, *, retrying: bool = False) -> str:
        """Run the tick now, if it may: `kicked`, or why not."""
        with self._lock:
            outcome = self._kick(reason, item, retrying)
        log.info("chain kick for %s: %s", reason, outcome)
        return outcome

    def _kick(self, reason: str, item: int | None, retrying: bool) -> str:
        brain = self.brain
        if not brain.spec.brain.chain_kick:
            return "off"
        if brain.store.kill() is not None:
            return "killed"
        now = brain.now()
        try:
            task = brain.automations.tasks().get(TICK)
            if task is None or task.get("state") != "active":
                return "paused"
            if self.last is not None and now - self.last < EVERY:
                return self._later(now, reason, item, retrying, "held: one kick a minute")
            runs = brain.omnigent.scheduled_task_runs(str(task["id"]), newest=1)
            if runs and runs[0].get("status") in GOING:
                return self._later(now, reason, item, retrying, "held: the tick is still running")
            run = brain.omnigent.run_scheduled_task(str(task["id"]))
        except HttpError as error:
            log.warning("couldn't kick the tick for %s: %s", reason, error)
            return f"failed: {error}"
        self.last = now
        if self.retry is not None and not retrying:
            self.retry = None
        detail = {"reason": reason, "item": item, "run": run.get("run_id"), "retry": retrying}
        brain.store.record("kick", detail=detail)
        return "kicked"

    def _later(self, now: datetime, reason: str, item: int | None, retrying: bool, why: str) -> str:
        if not retrying and self.retry is None:
            self.retry = (now + RETRY_AFTER, reason, item)
            return f"{why}; retrying in 2 minutes"
        return why

    def due(self) -> str | None:
        """The retry, once it is due: the retry loop's work."""
        with self._lock:
            found = self.retry
            if found is None or self.brain.now() < found[0]:
                return None
            self.retry = None
        return self.kick(found[1], found[2], retrying=True)
