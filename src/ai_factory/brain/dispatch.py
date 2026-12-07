"""`factory_dispatch`: a tick's action becomes a worker session
(protocol.md, Claims and worktrees).

The Brain checks the action still matches the tracker, then in order: writes
the claim to the ledger, swaps the state label and sets `role:`, creates the
session in its worktree, filed in its role's project and labelled with the
`aif.*` labels, sends the first message, and binds the claim to the session.
The signed comment comes last. A failure after the claim rolls it all back,
so a claim never outlives a session that wasn't made. Archiving the session
deletes its new worktree but not its branch, so a new branch's attempt suffix
counts the lane's claims, the rolled-back ones too.

A claim the ledger holds with no session is a dispatch the Brain stopped in
the middle of. On start, `reconcile()` rolls each one back, finding the
session it may have made by its `aif.claim` label.
"""

import logging
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ai_factory.brain.view import (
    CLAIM_LABEL,
    FACTORY_LABEL,
    ITEM_LABEL,
    ROLE_LABEL,
    item_views,
    labels,
)
from ai_factory.brain.work import Caller, ToolError, key
from ai_factory.clients.http import HttpError
from ai_factory.errors import AifError
from ai_factory.render.context import agent_name, project_name, roles
from ai_factory.runtime.lifecycle import LANE, Lane
from ai_factory.runtime.survey.model import Dispatch, ItemView
from ai_factory.runtime.tracker.github import StateConflict
from ai_factory.runtime.tracker.model import Item, PullRequest
from ai_factory.spec.model import FactorySpec

if TYPE_CHECKING:
    from ai_factory.brain.service import Brain
    from ai_factory.brain.work import Work

log = logging.getLogger(__name__)

NEW_BRANCH = frozenset({"build", "review", "test"})
"""The lanes whose worktree is new: a rollback deletes it."""
ITEM_BRANCH = frozenset({"conflict", "rework", "resume", "ci_fix"})
"""The lanes that work on the item's own branch."""
SUFFIX = {"resume": "r", "conflict": "c", "rework": "w"}
"""Title suffixes, with the lane's attempt number: `acme:builder:#42:r1`."""
AT_HEAD = frozenset({"review", "test", "ci_fix", "merge"})
"""Lanes whose title names the head: `acme:reviewer:#57@abc1234`."""
SLUG_LENGTH = 40
RESTARTED = "the Brain restarted mid-dispatch"


@dataclass(frozen=True)
class Placement:
    """Where the session starts: its workspace and `git` block."""

    workspace: str
    git: dict[str, Any] | None
    branch: str | None


def slug(title: str) -> str:
    """A branch-safe slug of an item's title, its accents dropped."""
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    words = re.sub(r"[^a-z0-9]+", "-", plain.casefold()).strip("-")
    return words[:SLUG_LENGTH].rstrip("-") or "item"


def title(spec: FactorySpec, role: str, n: int, lane: str, sha: str | None, attempt: int) -> str:
    """`<factory>:<role>:<item>`, with the head or the attempt."""
    base = f"{spec.factory.name}:{role}:{key(n)}"
    if lane in SUFFIX:
        return f"{base}:{SUFFIX[lane]}{attempt}"
    if lane in AT_HEAD and sha:
        return f"{base}@{sha[:7]}"
    return base


def check_branch(lane: str, n: int, sha: str, check: str | None, attempt: int) -> str:
    """`review/<item>-<sha7>`, or `test/…`, with the check's key when it isn't
    the lane's, and the attempt from the second on, so no two are alike."""
    name = f"{lane}/{n}-{sha[:7]}"
    if check and check != lane:
        name += f"-{check}"
    return name if attempt <= 1 else f"{name}-{attempt}"


def attempt_of(
    dispatches: Iterable[Dispatch], lane: str, sha: str | None, check: str | None
) -> int:
    """This dispatch's attempt in its lane: in the review and test lanes, on
    the same head for the same check."""
    same = [d for d in dispatches if d.lane == lane]
    if lane in ("review", "test"):
        same = [d for d in same if d.sha == sha and d.check == check]
    return len(same) + 1


def claimed(rows: Iterable[Mapping[str, Any]]) -> list[Dispatch]:
    """The ledger's claims, as dispatches: a rolled-back one's too, whose
    worktree went but whose branch stays."""
    out = []
    for row in rows:
        if row["event"] == "claim":
            detail = row["detail"] or {}
            lane = str(detail.get("lane"))
            out.append(Dispatch(lane, row["at"], row["sha"], detail.get("check")))
    return out


def build_branch(item: Item, attempt: int) -> str:
    name = f"factory/{item.number}-{slug(item.title)}"
    return name if attempt <= 1 else f"{name}-{attempt}"


def first_message(
    *,
    lane: str,
    item: Item,
    claim_id: str,
    session_id: str,
    branch: str | None,
    pull: PullRequest | None,
    check: str | None,
    sha: str | None,
    base: str,
    attempt: int,
) -> str:
    """What the worker is told: its lane, the item, its claim and its own
    session id, then its branch, and the PR, check and head it judges."""
    lines = [
        f"Lane: {lane}" + (f" (attempt {attempt})" if attempt > 1 else ""),
        f"Item: {item.key}, {item.title}",
        f"Issue: {item.url}",
        f"Claim id: {claim_id}",
        f"Session id: {session_id}",
    ]
    if branch:
        how = f", new from origin/{base}" if lane == "build" else ""
        lines.append(f"Branch: {branch}{how}")
    if pull is not None:
        lines.append(f"PR: #{pull.number}, {pull.url}")
    if check:
        lines.append(f"Check: {check}")
    if sha:
        lines.append(f"Head SHA: {sha}")
    lines.append("")
    lines.append(
        f"Start with factory_get for {item.key}. Pass your session id to every factory tool."
    )
    return "\n".join(lines)


class Dispatcher:
    def __init__(self, work: "Work") -> None:
        self.work = work
        self.brain = work.brain

    @property
    def spec(self) -> FactorySpec:
        return self.brain.spec

    def dispatch(self, caller: Caller, action_id: str) -> dict[str, Any]:
        brain, work = self.brain, self.work
        action = brain.store.action(action_id)
        if action is None:
            raise ToolError("stale_action", f"there is no action {action_id}: survey again")
        if action["session"] is not None:
            raise ToolError("stale_action", f"action {action_id} was already dispatched")
        lane = LANE.get(action["lane"])
        if lane is None or not lane.claims or action["item"] is None:
            raise ToolError(
                "invalid", f"the {action['lane']} lane doesn't dispatch in this version"
            )
        n, role, sha, check = action["item"], action["role"], action["sha"], action["check"]
        item = work.item(n)
        if item.state != action["state"]:
            raise ToolError(
                "stale_action",
                f"{key(n)} is {item.state or 'in no state'} now, not {action['state']}",
            )
        if item.paused:
            raise ToolError("stale_action", f"{key(n)} is paused")
        rows = brain.store.ledger(n)
        known = item_views(rows).get(n) or ItemView()
        pull = work.pull(n, known)
        if sha is not None and (pull is None or pull.head_sha != sha):
            now = "gone" if pull is None else pull.head_sha[:7]
            raise ToolError("stale_action", f"{key(n)}'s head moved from {sha[:7]} to {now}")
        if brain.store.live_claim(n) is not None:
            raise ToolError("claim_conflict", f"{key(n)} already has a live claim")
        attempt = attempt_of(known.dispatches, lane.name, sha, check)
        tries = max(attempt, attempt_of(claimed(rows), lane.name, sha, check))
        placement = self.placement(lane, item, known.branch, sha, check, tries)
        fields = self.fields(role, n, placement)
        session_title = title(self.spec, role, n, lane.name, sha, attempt)
        before = item.state
        to = lane.claim_to or before
        claim_id = brain.store.claim(
            item=n,
            lane=lane.name,
            role=role,
            from_state=before,
            to_state=to,
            sha=sha,
            detail={"action": action_id, **({"check": check} if check else {})},
        )
        if claim_id is None:
            raise ToolError("claim_conflict", f"{key(n)} already has a live claim")
        session_id = None
        try:
            if lane.claim_to is not None and lane.claim_to != before:
                brain.tracker.set_state(n, lane.claim_to, expect=before)
            brain.tracker.set_role(n, role)
            labelled = {**fields["labels"], CLAIM_LABEL: claim_id}
            made = brain.omnigent.create_session(
                {**fields, "title": session_title, "labels": labelled}
            )
            session_id = str(made["id"])
            message = first_message(
                lane=lane.name,
                item=item,
                claim_id=claim_id,
                session_id=session_id,
                branch=placement.branch,
                pull=pull,
                check=check,
                sha=sha,
                base=self.spec.pipeline.base_branch,
                attempt=attempt,
            )
            brain.omnigent.send_message(session_id, message)
        except (HttpError, AifError) as error:
            said = error.message if isinstance(error, AifError) else str(error)
            self.rollback(
                n,
                claim_id,
                role,
                before=before,
                to=to,
                session_id=session_id,
                delete_worktree=lane.name in NEW_BRANCH,
                reason=f"the dispatch failed: {said}",
            )
            if isinstance(error, StateConflict):
                raise ToolError("stale_action", error.message) from error
            raise
        detail: dict[str, Any] = {"lane": lane.name, "action": action_id, "title": session_title}
        if check:
            detail["check"] = check
        if placement.branch:
            detail["branch"] = placement.branch
        if attempt > 1:
            detail["attempt"] = attempt
        with brain.store.write() as conn:
            brain.store.bind(claim_id, session_id, conn=conn)
            brain.store.dispatched(action_id, session_id, conn=conn)
            brain.store.record(
                "dispatch",
                item=n,
                role=role,
                session=session_id,
                claim=claim_id,
                sha=sha,
                from_state=before,
                to_state=to if to != before else None,
                detail=detail,
                conn=conn,
            )
        moved = f" `{before}` → `{to}`." if to != before else ""
        at = f" at `{sha[:7]}`" if sha else ""
        work.comment(
            n,
            f"Dispatched a {role} for the {lane.name} lane{at}: `{session_title}`.{moved}",
            event="dispatch",
            role=caller.role,
            fields={
                "session": session_id,
                "claim": claim_id,
                "lane": lane.name,
                "worker": role,
                "sha": sha,
                **({"from": before, "to": to} if to != before else {}),
            },
        )
        return {"claim_id": claim_id, "session_id": session_id, "title": session_title}

    # the session

    def placement(
        self,
        lane: Lane,
        item: Item,
        branch: str | None,
        sha: str | None,
        check: str | None,
        attempt: int,
    ) -> Placement:
        clone = self.brain.viewer.clone()
        base = self.spec.pipeline.base_branch
        if lane.name == "build":
            name = build_branch(item, attempt)
            return Placement(clone, {"branch_name": name, "base_branch": f"origin/{base}"}, name)
        if lane.name in ("review", "test"):
            if sha is None:
                raise ToolError("stale_action", f"the {lane.name} action names no head")
            name = check_branch(lane.name, item.number, sha, check, attempt)
            return Placement(clone, {"branch_name": name, "base_branch": sha}, name)
        if lane.name in ITEM_BRANCH:
            if branch is None:
                raise ToolError("wrong_state", f"the ledger names no branch for {item.key}")
            host_id = self._host_id()
            tree = next(
                (t for t in self.brain.viewer.worktrees(host_id) if t.get("branch") == branch),
                None,
            )
            if tree is not None:
                git = {"branch_name": branch, "existing_worktree": True}
                return Placement(str(tree["path"]), git, branch)
            return Placement(clone, {"branch_name": branch, "existing_branch": True}, branch)
        return Placement(clone, None, None)

    def fields(self, role: str, n: int, placement: Placement) -> dict[str, Any]:
        """The session's fields but its title and claim label; `unavailable`
        when the factory's agent, project or host is missing."""
        spec, omnigent = self.spec, self.brain.omnigent
        found = roles(spec).get(role)
        if found is None or not found.enabled:
            raise ToolError("invalid", f"the {role} role isn't enabled")
        name = agent_name(spec, role)
        agent = next((a for a in omnigent.agents() if a.get("name") == name), None)
        if agent is None:
            raise ToolError("unavailable", f"Omnigent has no agent {name}: run aif apply")
        project = project_name(spec, found.meta.project)
        listed = next((p for p in omnigent.projects() if p.get("name") == project), None)
        if listed is None:
            raise ToolError("unavailable", f"Omnigent has no project {project!r}: run aif apply")
        fields: dict[str, Any] = {
            "agent_id": agent["id"],
            "host_id": self._host_id(),
            "workspace": placement.workspace,
            "project_id": listed["id"],
            "labels": {
                FACTORY_LABEL: self.brain.factory,
                ROLE_LABEL: role,
                ITEM_LABEL: str(n),
            },
        }
        if placement.git is not None:
            fields["git"] = placement.git
        return fields

    def _host_id(self) -> str:
        host_id = self.brain.viewer.host_id()
        if host_id is None:
            name = self.spec.omnigent.host
            raise ToolError("unavailable", f"the factory host {name} has no id: run aif apply")
        return host_id

    # rolling back

    def rollback(
        self,
        n: int,
        claim_id: str,
        role: str,
        *,
        before: str | None,
        to: str | None,
        session_id: str | None,
        delete_worktree: bool,
        reason: str,
    ) -> None:
        """Undo a dispatch that failed after its claim, each step as far as it
        goes: archive its session, put the state back, take `role:` off and
        release the claim."""
        brain = self.brain
        for session in [session_id] if session_id else self.sessions_of(role, claim_id):
            try:
                brain.omnigent.update_session(
                    str(session), {"archived": True, "delete_worktree": delete_worktree}
                )
            except HttpError as error:
                log.warning("couldn't archive %s for claim %s: %s", session, claim_id, error)
        restored = None
        if to != before and before is not None:
            try:
                restored = brain.tracker.set_state(n, before, expect=to).state
            except StateConflict as error:
                log.warning("%s moved during its dispatch: %s", key(n), error.message)
            except (HttpError, AifError) as error:
                log.warning("couldn't put %s back to %s: %s", key(n), before, error)
        try:
            brain.tracker.set_role(n, None)
        except (HttpError, AifError) as error:
            log.warning("couldn't take role:%s off %s: %s", role, key(n), error)
        with brain.store.write() as conn:
            brain.store.release(claim_id, reason, conn=conn)
            brain.store.record(
                "unclaim",
                item=n,
                role=role,
                session=session_id,
                claim=claim_id,
                from_state=to if restored else None,
                to_state=restored,
                detail={"reason": reason, "by": "dispatch"},
                conn=conn,
            )
        back = f" Back to `{restored}`." if restored else ""
        self.work.comment(
            n,
            f"Released the {role}'s claim: {reason}.{back}",
            event="unclaim",
            role=None,
            fields={"claim": claim_id, "reason": reason},
        )

    def sessions_of(self, role: str, claim_id: str) -> list[str]:
        """The sessions a dispatch made for the claim, by their label."""
        try:
            listed = self.brain.omnigent.sessions(agent_name=agent_name(self.spec, role))
        except HttpError as error:
            log.warning("couldn't list the %s's sessions: %s", role, error)
            return []
        return [str(s["id"]) for s in listed if labels(s).get(CLAIM_LABEL) == claim_id]

    def reconcile(self) -> int:
        """Roll back each claim a dispatch left with no session; returns how
        many."""
        brain = self.brain
        done = 0
        with brain.work_lock:
            for claim in brain.store.live_claims():
                if claim["session"] is not None:
                    continue
                found = brain.store.get_claim(claim["id"]) or claim
                n = int(claim["item"])
                before, to = found.get("from_state"), found.get("to_state")
                swapped = to != before and _state(brain, n) == to
                self.rollback(
                    n,
                    claim["id"],
                    claim["role"],
                    before=before,
                    to=to if swapped else before,
                    session_id=None,
                    delete_worktree=claim["lane"] in NEW_BRANCH,
                    reason=RESTARTED,
                )
                done += 1
        return done


def _state(brain: "Brain", n: int) -> str | None:
    try:
        item = brain.tracker.item(n)
    except (HttpError, AifError):
        return None
    return None if item is None else item.state
