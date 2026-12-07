"""`factory_survey`: the survey of the caller's mode, and the Brain applying
what it returns (m2-plan.md, The survey in M2).

The Brain reads the tracker and builds the view, runs the pure survey, then
applies, in order: the items that join, the stalled and dead claims it
releases, the moves that settle an item on its head's verdicts, the idle
worker sessions it archives and the label repairs. A step that fails is logged
and left for the next survey. Last it records the survey and its actions,
which `factory_dispatch` takes by id.

The escalations for spent caps and orphans, the gate notices, the defaults
due and `/answer` comments come with T5, so `notices` and `applied_defaults`
are empty for now.
"""

import logging
from collections import Counter
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any, TypeVar, cast

from ai_factory.brain.view import with_pulls
from ai_factory.brain.work import Caller, key
from ai_factory.clients.http import HttpError
from ai_factory.errors import AifError
from ai_factory.runtime.survey import survey
from ai_factory.runtime.survey.model import (
    Action,
    Archive,
    Mode,
    Move,
    Repair,
    Survey,
    Unclaim,
)
from ai_factory.runtime.tracker.github import StateConflict
from ai_factory.runtime.tracker.model import Snapshot

if TYPE_CHECKING:
    from ai_factory.brain.work import Work

log = logging.getLogger(__name__)
T = TypeVar("T")


class Surveyor:
    def __init__(self, work: "Work") -> None:
        self.work = work
        self.brain = work.brain

    def survey(self, caller: Caller, mode: str) -> dict[str, Any]:
        self.work.mode_of(caller, mode)
        brain = self.brain
        snapshot = brain.tracker.snapshot()
        view = brain.viewer.view(snapshot, cast(Mode, mode))
        snapshot = with_pulls(snapshot, view, brain.tracker.pull)
        found = survey(cast(Mode, mode), brain.spec, snapshot, view, brain.now())
        applied: dict[str, int] = {}
        if found.go:
            applied = self.apply(found, snapshot)
        survey_id = brain.store.record(
            "survey",
            role=caller.role,
            session=caller.session,
            detail={
                "mode": mode,
                "go": found.go,
                "reason": found.reason,
                "actions": len(found.actions),
                "applied": applied,
                "held": dict(found.held),
            },
        )
        ids = brain.store.save_actions(survey_id, [_row(a) for a in found.actions])
        return {
            "go": found.go,
            "reason": found.reason,
            "notices": [],
            "actions": [_action(i, a) for i, a in zip(ids, found.actions, strict=True)],
            "counts": dict(found.counts),
            "applied_defaults": [],
        }

    def apply(self, found: Survey, snapshot: Snapshot) -> dict[str, int]:
        """Apply the survey's joins, unclaims, moves, archives and repairs;
        returns how many of each it applied."""
        counts: Counter[str] = Counter()
        mode = found.mode
        self._each(mode, counts, "joins", found.joins, lambda n: self._join(n, snapshot))
        self._each(mode, counts, "unclaims", found.unclaims, self._unclaim)
        self._each(mode, counts, "moves", found.moves, self._move)
        self._each(mode, counts, "archives", found.archives, self._archive)
        self._each(mode, counts, "repairs", found.repairs, self._repair)
        return dict(counts)

    def _each(
        self,
        mode: str,
        counts: Counter[str],
        name: str,
        entries: Iterable[T],
        step: Callable[[T], bool],
    ) -> None:
        for entry in entries:
            try:
                if step(entry):
                    counts[name] += 1
            except (HttpError, AifError) as error:
                log.warning("the %s survey couldn't apply %s: %s", mode, entry, error)

    def _join(self, n: int, snapshot: Snapshot) -> bool:
        item = snapshot.item(n)
        if item is None or item.state is None:
            return False
        self.brain.store.record("join", item=n, to_state=item.state)
        self.work.comment(
            n,
            f"Joined the factory, as `{item.state}`.",
            event="join",
            role=None,
            fields={"to": item.state},
        )
        return True

    def _unclaim(self, unclaim: Unclaim) -> bool:
        """A dead claim: released, its `role:` label off. The item keeps its
        state, so the resume lane can pick a stalled build up again."""
        claim = self.brain.store.get_claim(unclaim.claim)
        if claim is None or claim["released_at"] is not None:
            return False
        self.brain.tracker.set_role(unclaim.item, None)
        with self.brain.store.write() as conn:
            if not self.brain.store.release(unclaim.claim, unclaim.reason, conn=conn):
                return False
            self.brain.store.record(
                "unclaim",
                item=unclaim.item,
                role=claim["role"],
                session=claim["session"],
                claim=unclaim.claim,
                detail={"reason": unclaim.reason, "by": "survey"},
                conn=conn,
            )
        self.work.comment(
            unclaim.item,
            f"Released the {claim['role']}'s claim: {unclaim.reason}.",
            event="unclaim",
            role=None,
            fields={"claim": unclaim.claim, "reason": unclaim.reason},
        )
        return True

    def _move(self, move: Move) -> bool:
        try:
            self.brain.tracker.set_state(move.item, move.to_state, expect=move.from_state)
        except StateConflict as error:
            log.info("skipped a move of %s: %s", key(move.item), error.message)
            return False
        self.brain.store.record(
            "move",
            item=move.item,
            from_state=move.from_state,
            to_state=move.to_state,
            detail={"reason": move.reason},
        )
        self.work.comment(
            move.item,
            f"`{move.from_state}` → `{move.to_state}`: {move.reason}.",
            event="move",
            role=None,
            fields={"from": move.from_state, "to": move.to_state},
        )
        return True

    def _archive(self, archive: Archive) -> bool:
        fields = {"archived": True, "delete_worktree": archive.delete_worktree}
        self.brain.omnigent.update_session(archive.session, fields)
        self.brain.store.record(
            "archive",
            session=archive.session,
            detail={"item": archive.item, "delete_worktree": archive.delete_worktree},
        )
        return True

    def _repair(self, repair: Repair) -> bool:
        self.brain.tracker.relabel(repair.item, add=repair.add, remove=repair.remove)
        detail = {"add": list(repair.add), "remove": list(repair.remove), "reason": repair.reason}
        self.brain.store.record("repair", item=repair.item, detail=detail)
        changes = [f"added `{name}`" for name in repair.add]
        changes += [f"took off `{name}`" for name in repair.remove]
        self.work.comment(
            repair.item,
            f"Repaired the labels ({', '.join(changes)}): {repair.reason}.",
            event="repair",
            role=None,
            fields=detail,
        )
        return True


def _row(action: Action) -> dict[str, Any]:
    return {
        "lane": action.lane,
        "item": action.item,
        "role": action.role,
        "state": action.state,
        "sha": action.sha,
        "check": action.check,
    }


def _action(action_id: str, action: Action) -> dict[str, Any]:
    return {
        "action_id": action_id,
        "lane": action.lane,
        "item": None if action.item is None else key(action.item),
        "role": action.role,
        "state": action.state,
        "sha": action.sha,
        "check": action.check,
        "priority": action.priority,
        "items": [key(n) for n in action.items],
        "version": action.version,
    }
