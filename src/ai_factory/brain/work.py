"""The Factory MCP tools' work (protocol.md, Factory MCP tools): who the caller
is, the kill rules, and the worker tools. `factory_dispatch` is dispatch.py's,
and `factory_survey` surveys.py's.

Every call names its session. The Brain looks it up in Omnigent, requires it to
be running, and maps its agent to one of the factory's roles, which must list
the tool. The calls that change something run one at a time, behind the
Brain's `work_lock`, and in this order: the labels, then the ledger, then the
signed comment. A comment that fails is only logged, since the ledger has the
event. A chain kick, if the call makes one, starts once the lock is released.

A refusal is a `ToolError`, which the server returns as `{error, message}`. A
call that fails on GitHub or Omnigent is `unavailable`, and its holder may try
again.
"""

import json
import logging
import re
import threading
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from ai_factory.brain.view import item_views, running
from ai_factory.catalog.load import FACTORY_TOOLS, RoleMeta
from ai_factory.clients.http import HttpError
from ai_factory.clients.omnigent import Json
from ai_factory.errors import AifError
from ai_factory.render.context import agent_name, roles
from ai_factory.runtime.lifecycle import STATE_NAMES, edges
from ai_factory.runtime.survey.model import ItemView
from ai_factory.runtime.survey.tick import OWNED, ci, settle
from ai_factory.runtime.tracker.github import StateConflict
from ai_factory.runtime.tracker.model import Item, PullRequest
from ai_factory.spec.model import DURATION_PATTERN, FactorySpec, duration
from ai_factory.spec.resolve import automations

if TYPE_CHECKING:
    from ai_factory.brain.service import Brain

log = logging.getLogger(__name__)

CODES = (
    "killed",
    "halted",
    "not_your_role",
    "wrong_state",
    "claim_conflict",
    "stale_action",
    "stale_sha",
    "unknown_item",
    "cap_reached",
    "unavailable",
    "invalid",
)
"""protocol.md's error codes. `unavailable`: GitHub or Omnigent failed, and
nothing changed that the call can't make again. `invalid`: an argument the
tool's schema can't check, such as a default that isn't one of the options."""

TOOLS = FACTORY_TOOLS
READ_ONLY = frozenset({"factory_get"})
SOFT_STOPS = frozenset({"factory_dispatch", "factory_claim", "factory_propose"})
"""What a soft kill or a drain refuses; the survey returns `go: false` itself."""

KICKS = OWNED - {"building"}
"""The states a tick lane picks up from a move: a chain kick starts the tick."""

CLAIM_LANES: dict[str, tuple[str, tuple[str, ...]]] = {
    "clarify": ("clarifier", ("clarifying",)),
    "release": ("release", ("integrated", "staged")),
}
"""`factory_claim`'s lanes: each one's role, and the states it claims from."""

EFFECTS = ("resume", "drop", "hold")
MOST_OPTIONS, FEWEST_OPTIONS = 3, 2
LONGEST_DEADLINE = timedelta(hours=23)
"""claude-native stops waiting on an ask after 24 hours."""
SOURCES = ("human", "conversation", "scout", "roadmap", "goal", "factory")
SOURCE_PREFIX = "source:"
EPIC = "epic"
DEDUP = "<!-- factory-dedup: {} -->"
FACTORY_FOUND = frozenset({"release", "ci_medic"})
"""Roles whose proposals are factory-found breakage: `ready`, with priority."""
HISTORY = 15
"""The ledger rows `factory_get` returns, newest last."""


class ToolError(Exception):
    def __init__(self, code: str, message: str) -> None:
        assert code in CODES, code
        super().__init__(message)
        self.code = code
        self.message = message

    def json(self) -> dict[str, str]:
        return {"error": self.code, "message": self.message}


@dataclass(frozen=True)
class Caller:
    session: str
    role: str
    meta: RoleMeta


def number(ref: str | int) -> int:
    """An item's number from its key: `#42`, `42` or 42."""
    text = str(ref).strip().removeprefix("#")
    if not text.isdigit():
        raise ToolError("unknown_item", f"{ref!r} isn't an item: write its key, such as #42")
    return int(text)


def key(n: int) -> str:
    return f"#{n}"


class Work:
    """The tools, for the Brain that serves them."""

    def __init__(self, brain: "Brain") -> None:
        self.brain = brain
        self._local = threading.local()

    @property
    def spec(self) -> FactorySpec:
        return self.brain.spec

    # a call

    def call(self, tool: str, session_id: str, **args: Any) -> dict[str, Any]:
        """Run one tool for the session that called it; a ToolError if refused."""
        with self.kicks_after():
            try:
                caller = self.caller(session_id, tool)
                self._kill_rules(tool)
                handler = self._handler(tool)
                if tool in READ_ONLY:
                    out = handler(caller, **args)
                else:
                    with self.brain.work_lock:
                        out = handler(caller, **args)
            except ToolError:
                raise
            except StateConflict as error:
                raise ToolError("wrong_state", error.message) from error
            except HttpError as error:
                raise ToolError("unavailable", str(error)) from error
            except AifError as error:
                raise ToolError("unavailable", error.message) from error
        return out

    @contextmanager
    def kicks_after(self) -> Iterator[None]:
        """Start the chain kicks the block asks for once it is done, unless it
        fails: what a call does, for the loops that change items too. Inside
        another, the outer one starts them."""
        if getattr(self._local, "kicks", None) is not None:
            yield
            return
        self._local.kicks = []
        try:
            yield
            kicks, self._local.kicks = self._local.kicks, None
            for item, state in kicks:
                self.brain.kicker.kick(f"{key(item)} moved to {state}", item)
        finally:
            self._local.kicks = None

    def kick_after(self, item: int, state: str) -> None:
        """Start the tick once the call is done, if the move made work for it."""
        kicks = getattr(self._local, "kicks", None)
        if state in KICKS and kicks is not None:
            kicks.append((item, state))

    def _handler(self, tool: str) -> Callable[..., dict[str, Any]]:
        if tool == "factory_survey":
            return self.brain.surveyor.survey
        if tool == "factory_dispatch":
            return self.brain.dispatcher.dispatch
        found: Callable[..., dict[str, Any]] = getattr(self, tool.removeprefix("factory_"))
        return found

    def caller(self, session_id: str, tool: str) -> Caller:
        """The session's role, if it runs one of the factory's agents, is running,
        and may call the tool."""
        if not session_id:
            raise ToolError("not_your_role", "pass your session_id")
        session = self.brain.omnigent.session(session_id)
        if session is None or session.get("archived"):
            raise ToolError("not_your_role", f"there is no session {session_id}")
        role = self.role_of(session)
        if role is None:
            raise ToolError(
                "not_your_role", f"session {session_id} doesn't run one of this factory's agents"
            )
        if not running(session):
            raise ToolError("not_your_role", f"session {session_id} isn't running")
        meta = roles(self.spec)[role].meta
        if tool not in meta.tools.factory:
            raise ToolError("not_your_role", f"the {role} role doesn't call {tool}")
        return Caller(session_id, role, meta)

    def role_of(self, session: Json) -> str | None:
        name = session.get("agent_name")
        if not name:
            agents = {a.get("id"): a.get("name") for a in self.brain.omnigent.agents()}
            name = agents.get(session.get("agent_id"))
        for role_name, role in roles(self.spec).items():
            if role.enabled and agent_name(self.spec, role_name) == name:
                return role_name
        return None

    def _kill_rules(self, tool: str) -> None:
        kill = self.brain.store.kill()
        if kill is None:
            return
        if kill.mode == "hard" and tool not in READ_ONLY:
            raise ToolError("killed", f"the factory is killed (hard): {kill.reason}")
        if tool in SOFT_STOPS:
            mode = "draining" if kill.mode == "drain" else f"killed ({kill.mode})"
            raise ToolError("killed", f"the factory is {mode}: {kill.reason}")

    # what the tools share

    def item(self, ref: str | int) -> Item:
        """The item, read fresh: an issue with a factory label."""
        n = number(ref)
        found = self.brain.tracker.item(n)
        if found is None or not found.labels.factory:
            raise ToolError("unknown_item", f"{key(n)} isn't one of the factory's items")
        return found

    def known(self, n: int, extra: Sequence[Mapping[str, Any]] = ()) -> ItemView:
        """What the ledger knows of the item, with rows not yet written."""
        return item_views([*self.brain.store.ledger(n), *extra]).get(n) or ItemView()

    def pull(self, n: int, known: ItemView | None = None) -> PullRequest | None:
        """The item's PR, as its builder named it, if it is still open."""
        known = known or self.known(n)
        if known.pr is None:
            return None
        pull = self.brain.tracker.pull(known.pr)
        return pull if pull is not None and pull.open else None

    def held_claim(self, caller: Caller, n: int) -> dict[str, Any]:
        """The item's live claim, which must be the caller's."""
        claim = self.brain.store.live_claim(n)
        if claim is None:
            raise ToolError("claim_conflict", f"{key(n)} has no live claim")
        if claim["session"] != caller.session:
            raise ToolError(
                "claim_conflict", f"{key(n)}'s claim is held by another session ({claim['role']})"
            )
        return claim

    def signature(self, role: str | None) -> str:
        name = self.brain.factory
        return f"{name} factory · {role}" if role else f"{name} factory"

    def comment(
        self,
        n: int,
        text: str,
        *,
        event: str,
        role: str | None,
        fields: Mapping[str, Any] | None = None,
    ) -> None:
        """The signed comment for a ledger event; one that fails is logged."""
        trailer = {"item": key(n), **({"role": role} if role else {}), **(fields or {})}
        try:
            self.brain.tracker.comment(
                n, text, event=event, signature=self.signature(role), fields=trailer
            )
        except (HttpError, AifError) as error:
            log.warning("couldn't comment on %s for %s: %s", key(n), event, error)

    # factory_claim and factory_unclaim

    def claim(self, caller: Caller, item: str | int, lane: str) -> dict[str, Any]:
        if lane not in CLAIM_LANES:
            raise ToolError("invalid", f"factory_claim's lanes are {', '.join(CLAIM_LANES)}")
        role, states = CLAIM_LANES[lane]
        if caller.role != role:
            raise ToolError("not_your_role", f"the {lane} lane is the {role}'s")
        found = self.item(item)
        n, state = found.number, found.state
        if state not in states:
            raise ToolError("wrong_state", f"{key(n)} is {state or 'in no state'}, not {states[0]}")
        claim_id = self.brain.store.claim(
            item=n,
            lane=lane,
            role=caller.role,
            from_state=state,
            to_state=state,
            session=caller.session,
        )
        if claim_id is None:
            raise ToolError("claim_conflict", f"{key(n)} already has a live claim")
        self.brain.tracker.set_role(n, caller.role)
        self.comment(
            n,
            f"Claimed by the {caller.role} for the {lane} lane.",
            event="claim",
            role=caller.role,
            fields={"session": caller.session, "claim": claim_id, "lane": lane},
        )
        return {"claim_id": claim_id, "state": state}

    def unclaim(self, caller: Caller, claim_id: str, reason: str) -> dict[str, Any]:
        claim = self.brain.store.get_claim(claim_id)
        if claim is None:
            raise ToolError("claim_conflict", f"there is no claim {claim_id}")
        if claim["session"] != caller.session:
            raise ToolError("claim_conflict", f"claim {claim_id} isn't your session's")
        if claim["released_at"] is not None:
            raise ToolError("claim_conflict", f"claim {claim_id} was already released")
        n = int(claim["item"])
        state = self.item(n).state
        before, claimed = claim["from_state"], claim["to_state"]
        restored = state
        if before and claimed and before != claimed and state == claimed:
            try:
                restored = self.brain.tracker.set_state(n, before, expect=claimed).state
            except StateConflict as error:
                restored = error.found
        self.brain.tracker.set_role(n, None)
        with self.brain.store.write() as conn:
            self.brain.store.release(claim_id, reason, conn=conn)
            self.brain.store.record(
                "unclaim",
                item=n,
                role=caller.role,
                session=caller.session,
                claim=claim_id,
                from_state=state,
                to_state=restored if restored != state else None,
                detail={"reason": reason},
                conn=conn,
            )
        back = f" Back to `{restored}`." if restored != state else ""
        self.comment(
            n,
            f"The {caller.role} let go of {key(n)}: {reason}.{back}",
            event="unclaim",
            role=caller.role,
            fields={"session": caller.session, "claim": claim_id, "reason": reason},
        )
        return {"state": restored}

    # factory_get

    def get(self, caller: Caller, item: str | int) -> dict[str, Any]:
        found = self.item(item)
        n = found.number
        rows = self.brain.store.ledger(n)
        known = item_views(rows).get(n) or ItemView()
        pull = self.pull(n, known)
        verdicts: dict[str, dict[str, Any]] = {}
        for row in rows:
            if row["event"] == "verdict":
                detail = row["detail"] or {}
                verdicts[str(detail.get("check"))] = {
                    "sha": row["sha"],
                    "verdict": detail.get("verdict"),
                    "on_head": pull is not None and row["sha"] == pull.head_sha,
                    "summary": detail.get("summary", ""),
                    "findings": detail.get("findings", []),
                    "role": row["role"],
                    "at": _iso(row["at"]),
                }
        claim = self.brain.store.live_claim(n)
        escalation = next(iter(self.brain.store.open_escalations(n)), None)
        return {
            "item": key(n),
            "title": found.title,
            "url": found.url,
            "state": found.state,
            "states": list(found.labels.states),
            "modifiers": sorted(found.modifiers),
            "open": not found.closed,
            "prd": found.body,
            "branch": known.branch,
            "pr": None
            if pull is None
            else {
                "number": pull.number,
                "url": pull.url,
                "title": pull.title,
                "branch": pull.branch,
                "head": pull.head_sha,
                "ci": ci(self.spec, pull),
                "mergeable": pull.mergeable,
            },
            "verdicts": verdicts,
            "escalation": None
            if escalation is None
            else {
                "escalation_id": escalation["id"],
                "question": escalation["question"],
                "options": escalation["options"],
                "default": escalation["default"],
                "deadline": _iso(escalation["deadline"]),
                "previous_state": escalation["previous_state"],
            },
            "claim": None
            if claim is None
            else {
                "claim_id": claim["id"],
                "lane": claim["lane"],
                "role": claim["role"],
                "session": claim["session"],
                "claimed_at": _iso(claim["claimed_at"]),
            },
            "attempts": dict(Counter(d.lane for d in known.dispatches)),
            "history": [_history(row) for row in rows[-HISTORY:]],
        }

    # factory_transition

    def transition(
        self, caller: Caller, item: str | int, to: str, note: str, pr: int | str | None = None
    ) -> dict[str, Any]:
        mine = {(t.from_, t.to) for t in caller.meta.transitions}
        if to not in {target for _, target in mine}:
            raise ToolError("not_your_role", f"the {caller.role} doesn't move items to {to}")
        found = self.item(item)
        n, state = found.number, found.state
        allowed = edges(
            test_checks=any(c.kind == "test" for c in self.spec.pipeline.checks),
            environments=bool(self.spec.release.environments),
        )
        if (state, to) not in mine or to not in allowed.get(state or "", ()):
            raise ToolError(
                "wrong_state", f"{key(n)} is {state or 'in no state'}: it can't go to {to}"
            )
        claim = self.held_claim(caller, n)
        known = self.known(n)
        detail: dict[str, Any] = {"note": note}
        sha = None
        if state == "building" and to == "in-review":
            pull = self._review_ready(found, pr if pr is not None else known.pr)
            detail |= {"pr": pull.number, "branch": pull.branch}
            sha = pull.head_sha
        elif known.pr is not None:
            pull_now = self.brain.tracker.pull(known.pr)
            if pull_now is not None:
                detail |= {"pr": pull_now.number, "title": pull_now.title}
                sha = pull_now.head_sha
        self.brain.tracker.set_state(n, to, expect=state)
        self.brain.tracker.set_role(n, None)
        if to == "released" and self.spec.tracker.close_on == "release" and not found.closed:
            self.brain.tracker.close(n)
        with self.brain.store.write() as conn:
            self.brain.store.release(claim["id"], f"moved to {to}", conn=conn)
            self.brain.store.record(
                "transition",
                item=n,
                role=caller.role,
                session=caller.session,
                claim=claim["id"],
                sha=sha,
                from_state=state,
                to_state=to,
                detail=detail,
                conn=conn,
            )
        pr = detail.get("pr")
        link = f" PR #{pr}." if pr and not re.search(rf"#{pr}\b", note) else ""
        self.comment(
            n,
            f"`{state}` → `{to}`: {note}{link}",
            event="transition",
            role=caller.role,
            fields={
                "session": caller.session,
                "claim": claim["id"],
                "sha": sha,
                "from": state,
                "to": to,
                **({"pr": detail["pr"]} if detail.get("pr") else {}),
            },
        )
        self.kick_after(n, to)
        return {"state": to}

    def _review_ready(self, item: Item, pr: int | str | None) -> PullRequest:
        """The PR a builder hands to review: open, naming the item, CI green."""
        n = item.number
        if pr is None:
            raise ToolError("invalid", "name the PR: pass `pr`")
        pull = self.brain.tracker.pull(number(pr))
        if pull is None or not pull.open:
            raise ToolError("wrong_state", f"PR #{pr} isn't open on the monorepo")
        refs = n in pull.closes
        if not refs and self.spec.tracker.close_on == "release":
            refs = re.search(rf"(?<![\w/]){re.escape(item.key)}\b", pull.body) is not None
        if not refs:
            word = "Closes" if self.spec.tracker.close_on == "merge" else "Refs"
            raise ToolError("wrong_state", f"PR #{pull.number}'s body must say `{word} {item.key}`")
        state = ci(self.spec, pull)
        if state != "green":
            raise ToolError("wrong_state", f"PR #{pull.number}'s required CI is {state}, not green")
        return pull

    # factory_verdict

    def verdict(
        self,
        caller: Caller,
        item: str | int,
        check: str,
        sha: str,
        verdict: str,
        summary: str,
        findings: Sequence[str] = (),
    ) -> dict[str, Any]:
        found_check = next((c for c in self.spec.pipeline.checks if c.key == check), None)
        if found_check is None:
            raise ToolError("not_your_role", f"there is no check {check}")
        if found_check.role != caller.role:
            raise ToolError("not_your_role", f"the {check} check is the {found_check.role}'s")
        if verdict not in ("pass", "changes", "fail"):
            raise ToolError("invalid", "a verdict is pass, changes or fail")
        found = self.item(item)
        n, state = found.number, found.state
        if self.brain.store.held(n, caller.session, "builder"):
            raise ToolError("not_your_role", f"your session built {key(n)}: it can't judge it")
        states = ("in-review",) if found_check.kind == "review" else ("testing", "ready-for-test")
        if state not in states:
            raise ToolError("wrong_state", f"{key(n)} is {state or 'in no state'}, not {states[0]}")
        claim = self.held_claim(caller, n)
        assert state is not None
        known = self.known(n)
        pull = self.pull(n, known)
        if pull is None:
            raise ToolError("wrong_state", f"{key(n)} has no open PR")
        head = pull.head_sha
        if len(sha) < 7 or not head.startswith(sha):
            raise ToolError("stale_sha", f"PR #{pull.number}'s head is {head[:7]}, not {sha[:7]}")
        detail = {
            "check": check,
            "verdict": verdict,
            "summary": summary,
            "findings": list(findings),
        }
        row = {"event": "verdict", "item": n, "at": self.brain.now(), "sha": head}
        moves = settle(
            self.spec, n, state, head, self.known(n, [{**row, "to_state": None, "detail": detail}])
        )
        if moves:
            try:
                self.brain.tracker.set_state(n, moves[-1].to_state, expect=state)
            except StateConflict as error:
                log.warning("%s moved under a verdict: %s", key(n), error.message)
                moves = []
        self.brain.tracker.set_role(n, None)
        with self.brain.store.write() as conn:
            self.brain.store.release(claim["id"], f"verdict {verdict}", conn=conn)
            self.brain.store.record(
                "verdict",
                item=n,
                role=caller.role,
                session=caller.session,
                claim=claim["id"],
                sha=head,
                detail=detail,
                conn=conn,
            )
            for move in moves:
                self.brain.store.record(
                    "move",
                    item=n,
                    sha=head,
                    from_state=move.from_state,
                    to_state=move.to_state,
                    detail={"reason": move.reason},
                    conn=conn,
                )
        lines = [f"**{check}** on `{head[:7]}`: **{verdict}**. {summary}".rstrip()]
        if findings:
            lines.append("\n".join(f"- {finding}" for finding in findings))
        lines += [f"`{m.from_state}` → `{m.to_state}`: {m.reason}." for m in moves]
        final = moves[-1].to_state if moves else state
        self.comment(
            n,
            "\n\n".join(lines),
            event="verdict",
            role=caller.role,
            fields={
                "session": caller.session,
                "claim": claim["id"],
                "sha": head,
                "check": check,
                "verdict": verdict,
                "from": state,
                "to": final,
            },
        )
        if moves:
            self.kick_after(n, final)
        return {"state": final}

    # factory_escalate and factory_answer

    def escalate(
        self,
        caller: Caller,
        item: str | int,
        question: str,
        options: Sequence[Mapping[str, str]],
        default: str,
        deadline: str | None = None,
    ) -> dict[str, Any]:
        chosen = _options(options, default)
        found = self.item(item)
        n, state = found.number, found.state
        if state is None or state == "blocked":
            raise ToolError("wrong_state", f"{key(n)} is {state or 'in no state'}: it can't block")
        claim = self.brain.store.live_claim(n)
        if claim is not None and claim["session"] != caller.session:
            raise ToolError("claim_conflict", f"{key(n)}'s claim is held by another session")
        now = self.brain.now()
        due = _deadline(deadline or self.spec.escalation.deadline, now)
        self.brain.tracker.set_state(n, "blocked", expect=state)
        with self.brain.store.write() as conn:
            escalation_id = self.brain.store.open_escalation(
                item=n,
                question=question,
                options=chosen,
                default=default,
                deadline=due,
                previous_state=state,
                route="ask",
                session=caller.session,
                conn=conn,
            )
            self.brain.store.record(
                "escalate",
                item=n,
                role=caller.role,
                session=caller.session,
                claim=None if claim is None else claim["id"],
                from_state=state,
                to_state="blocked",
                detail={
                    "escalation": escalation_id,
                    "question": question,
                    "options": chosen,
                    "default": default,
                    "deadline": due.isoformat(),
                },
                conn=conn,
            )
        listed = options_text(chosen)
        by_comment = (
            " A directing human can answer with `/answer <option>`."
            if self.spec.escalation.answer_by_comment
            else ""
        )
        self.comment(
            n,
            f"**Question from the {caller.role}:** {question}\n\n{listed}\n\n"
            f"Default `{default}` at {due:%Y-%m-%d %H:%M} UTC.{by_comment}",
            event="escalate",
            role=caller.role,
            fields={
                "session": caller.session,
                "escalation": escalation_id,
                "from": state,
                "to": "blocked",
                "default": default,
                "deadline": due.isoformat(),
            },
        )
        return {"escalation_id": escalation_id, "deadline": due.isoformat()}

    def answer(
        self, caller: Caller, escalation_id: str, option: str, note: str | None = None
    ) -> dict[str, Any]:
        found = self.brain.store.escalation(escalation_id)
        if found is None:
            raise ToolError("invalid", f"there is no escalation {escalation_id}")
        if found["session"] != caller.session:
            raise ToolError("not_your_role", "only the session that asked answers its question")
        return self.settle(found, option, by=f"ask:{caller.session}", note=note, role=caller.role)

    def settle(
        self,
        found: Mapping[str, Any],
        option: str,
        *,
        by: str,
        note: str | None = None,
        role: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Apply an answer to an escalation: the asking session's, a press, a
        comment's or the default's (`by` is `ask:<session>`, `inbox`,
        `comment:<login>` or `default`). The claim stays only with the session
        that asked. An answer that isn't the session's own also answers its
        pending ask, so the session carries on; and one routed to a notice
        resolves the notice. An item moved out of `blocked` by hand makes the
        question moot: the escalation expires."""
        escalation_id, n = str(found["id"]), int(found["item"])
        asker = found["session"]
        if found["status"] != "open":
            return {"state": self.item(n).state, "applied": found["answer"]}
        chosen = next((o for o in found["options"] if o["key"] == option), None)
        if chosen is None:
            keys = ", ".join(o["key"] for o in found["options"])
            raise ToolError("invalid", f"the options are {keys}")
        own = by == f"ask:{asker}"
        try:
            item = self.item(n)
        except ToolError:
            if own:
                raise
            return self._moot(found, None)
        if item.state != "blocked" and not own:
            return self._moot(found, item.state)
        effect, previous = chosen["effect"], found["previous_state"]
        to = {"resume": previous, "drop": "blocked", "hold": "blocked"}.get(effect, effect)
        keeps = to == previous and effect != "drop"
        claim = self.brain.store.live_claim(n)
        if claim is not None and (asker is None or claim["session"] != asker):
            claim = None
        if to != item.state and to is not None:
            self.brain.tracker.set_state(n, to, expect="blocked")
        if not keeps and claim is not None:
            self.brain.tracker.set_role(n, None)
        if effect == "drop" and not item.closed:
            self.brain.tracker.close(n, "not_planned")
        index = [o["key"] for o in found["options"]].index(option)
        with self.brain.store.write() as conn:
            if not self.brain.store.answer(escalation_id, option, by, conn=conn):
                return {"state": item.state}
            if not keeps and claim is not None:
                self.brain.store.release(claim["id"], f"answered {option}", conn=conn)
            for notice in self.brain.store.notices(unresolved=True):
                if notice["escalation"] == escalation_id:
                    self.brain.store.resolve_notice(notice["id"], index, conn=conn)
            self.brain.store.record(
                "answer",
                item=n,
                role=role,
                session=asker if own else None,
                claim=None if claim is None else claim["id"],
                from_state="blocked",
                to_state=to,
                detail={
                    "escalation": escalation_id,
                    "option": option,
                    "effect": effect,
                    "note": note or "",
                    "by": by,
                    **(detail or {}),
                },
                conn=conn,
            )
        dropped = " Closed as not planned." if effect == "drop" else ""
        said = f" {note}" if note else ""
        self.comment(
            n,
            f"Answered `{option}` ({chosen['label']}){answered_by(by)}: `blocked` → `{to}`."
            f"{dropped}{said}",
            event="answer",
            role=role,
            fields={
                **({"session": asker} if own else {}),
                "escalation": escalation_id,
                "option": option,
                "by": by,
                "from": "blocked",
                "to": to,
            },
        )
        if found["route"] == "ask" and asker and not own:
            self._answer_ask(asker, found["options"], chosen)
        if to is not None and not (keeps and claim is not None):
            self.kick_after(n, to)
        return {"state": to}

    def _moot(self, found: Mapping[str, Any], state: str | None) -> dict[str, Any]:
        """The item left `blocked` by hand, or isn't the factory's now: the
        escalation expires, with its notices."""
        n = int(found["item"])
        with self.brain.store.write() as conn:
            if not self.brain.store.expire(str(found["id"]), conn=conn):
                return {"state": state}
            for notice in self.brain.store.notices(unresolved=True):
                if notice["escalation"] == found["id"]:
                    self.brain.store.resolve_notice(notice["id"], None, conn=conn)
            self.brain.store.record(
                "expire",
                item=n,
                from_state="blocked",
                to_state=state,
                detail={"escalation": found["id"], "state": state},
                conn=conn,
            )
        return {"state": state, "expired": True}

    def _answer_ask(
        self, session_id: str, options: Sequence[Mapping[str, str]], chosen: Mapping[str, str]
    ) -> None:
        """Answer the session's pending ask with the option chosen (D1): the
        choice by its label, then its key, then its place; or else the option
        as free text. A session gone leaves the item to its lane."""
        try:
            session = self.brain.omnigent.session(session_id)
            if session is None or session.get("archived"):
                return
            asks = [
                e
                for e in session.get("pending_elicitations") or []
                if (e.get("params") or {}).get("ask_user_question")
            ]
            if not asks:
                return
            pending = asks[-1]
            questions = pending["params"]["ask_user_question"].get("questions") or []
            place = [o["key"] for o in options].index(chosen["key"])
            content = {
                str(q.get("question", "")): _choice(q, chosen, place)
                for q in questions
                if isinstance(q, Mapping)
            }
            self.brain.omnigent.resolve_elicitation(
                session_id, str(pending["elicitation_id"]), content
            )
        except (HttpError, AifError) as error:
            log.warning("couldn't answer %s's pending ask: %s", session_id, error)

    # factory_propose and factory_ready

    def propose(
        self,
        caller: Caller,
        title: str,
        prd: str,
        source: str,
        dedup_key: str,
        evidence: Sequence[str] = (),
        parent: str | int | None = None,
        confirmed: bool = False,
        depends_on: Sequence[str | int] = (),
    ) -> dict[str, Any]:
        if source not in SOURCES:
            raise ToolError("invalid", f"a source is one of {', '.join(SOURCES)}")
        marker = DEDUP.format(_dedup(dedup_key))
        for issue in self.brain.tracker.issues():
            if marker in issue.body and (not issue.closed or issue.reason == "not_planned"):
                return {"duplicate_of": issue.key}
        up = None if parent is None else self.item(parent).number
        state, priority = _first_state(caller.role, confirmed)
        body = _body(prd, evidence, [number(d) for d in depends_on], up, marker)
        prefix = self.spec.tracker.label_prefix
        labels = [prefix + state, SOURCE_PREFIX + source]
        if priority:
            labels.append(prefix + "priority")
        made = self.brain.tracker.create(title, body, labels)
        n = made.number
        self.brain.store.record(
            "propose",
            item=n,
            role=caller.role,
            session=caller.session,
            to_state=state,
            detail={"source": source, "dedup_key": dedup_key, "parent": up, "priority": priority},
        )
        self.comment(
            n,
            f"Proposed by the {caller.role} (source `{source}`), as `{state}`.",
            event="propose",
            role=caller.role,
            fields={"session": caller.session, "to": state, "source": source},
        )
        return {"item": key(n), "created": True, "state": state}

    def ready(
        self,
        caller: Caller,
        item: str | int,
        prd: str,
        children: Sequence[Mapping[str, Any]] = (),
    ) -> dict[str, Any]:
        found = self.item(item)
        n, state = found.number, found.state
        if state != "clarifying":
            raise ToolError("wrong_state", f"{key(n)} is {state or 'in no state'}, not clarifying")
        claim = self.held_claim(caller, n)
        prefix = self.spec.tracker.label_prefix
        sources = [name for name in found.labels.names if name.startswith(SOURCE_PREFIX)]
        made: list[Item] = []
        for child in children:
            depends = [number(d) for d in child.get("depends_on") or ()]
            body = _body(str(child.get("prd", "")), (), depends, n, None)
            made.append(
                self.brain.tracker.create(str(child["title"]), body, [prefix + "ready", *sources])
            )
        self.brain.tracker.edit(n, body=prd)
        if made:
            self.brain.tracker.relabel(n, add=[EPIC], remove=[prefix + state])
        else:
            self.brain.tracker.set_state(n, "ready", expect=state)
        self.brain.tracker.set_role(n, None)
        to = None if made else "ready"
        with self.brain.store.write() as conn:
            self.brain.store.release(claim["id"], "ready", conn=conn)
            self.brain.store.record(
                "ready",
                item=n,
                role=caller.role,
                session=caller.session,
                claim=claim["id"],
                from_state=state,
                to_state=to,
                detail={"previous_body": found.body, "children": [c.number for c in made]},
                conn=conn,
            )
            for kid in made:
                self.brain.store.record(
                    "propose",
                    item=kid.number,
                    role=caller.role,
                    session=caller.session,
                    to_state="ready",
                    detail={"parent": n},
                    conn=conn,
                )
        moved = (
            f"Split into {', '.join(c.key for c in made)}, each `ready`; this is now an `epic`."
            if made
            else "`clarifying` → `ready`."
        )
        old = found.body.strip() or "(empty)"
        self.comment(
            n,
            f"{moved} The PRD replaced the issue's body. The body before:\n\n"
            f"<details><summary>Previous body</summary>\n\n{old}\n\n</details>",
            event="ready",
            role=caller.role,
            fields={
                "session": caller.session,
                "claim": claim["id"],
                "from": state,
                "to": to or EPIC,
                "children": [c.key for c in made],
            },
        )
        for kid in made:
            self.comment(
                kid.number,
                f"Split from {key(n)} by the {caller.role}, as `ready`.",
                event="propose",
                role=caller.role,
                fields={"session": caller.session, "to": "ready", "parent": key(n)},
            )
            self.kick_after(kid.number, "ready")
        if not made:
            self.kick_after(n, "ready")
        return {"state": to or EPIC, "children": [c.key for c in made]}

    # the survey's mode, for surveys.py

    def mode_of(self, caller: Caller, mode: str) -> None:
        """The survey's mode must be the caller's automation's."""
        mine = {a.key for a in automations(self.spec) if a.role == caller.role}
        if mode not in mine:
            raise ToolError("not_your_role", f"the {caller.role} doesn't survey in {mode} mode")


def _options(options: Sequence[Mapping[str, str]], default: str) -> list[dict[str, str]]:
    if not FEWEST_OPTIONS <= len(options) <= MOST_OPTIONS:
        raise ToolError("invalid", "give two or three options")
    out = []
    for option in options:
        found = {k: str(option.get(k, "")).strip() for k in ("key", "label", "effect")}
        if not found["key"] or not found["label"]:
            raise ToolError("invalid", "each option has a key and a label")
        effect = found["effect"]
        if effect not in EFFECTS and (effect not in STATE_NAMES or effect == "blocked"):
            raise ToolError(
                "invalid", f"option {found['key']}'s effect is resume, drop, hold or a state"
            )
        out.append(found)
    keys = [o["key"] for o in out]
    if len(set(keys)) != len(keys):
        raise ToolError("invalid", "the options' keys must differ")
    if default not in keys:
        raise ToolError("invalid", f"the default must be one of {', '.join(keys)}")
    return out


def _deadline(value: str, now: datetime) -> datetime:
    """A duration (`4h`) from now, or a time with its zone."""
    if re.fullmatch(DURATION_PATTERN, value):
        due = now + duration(value)
    else:
        try:
            due = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ToolError("invalid", "a deadline is a duration, such as 4h, or a time") from None
        if due.tzinfo is None:
            raise ToolError("invalid", "give the deadline's time zone")
    if due <= now:
        raise ToolError("invalid", "the deadline has passed")
    if due - now > LONGEST_DEADLINE:
        raise ToolError("invalid", "a deadline is at most 23h away")
    return due


def answered_by(by: str) -> str:
    if by == "inbox":
        return " in the Inbox"
    if by == "default":
        return " by default, at the deadline"
    if by.startswith("comment:"):
        return f" by @{by.removeprefix('comment:')}'s comment"
    return ""


def _choice(question: Mapping[str, Any], chosen: Mapping[str, str], place: int) -> str:
    """The pending ask's choice for an option: by label, then key, then place."""
    labels = [
        str(o.get("label", "")) for o in question.get("options") or [] if isinstance(o, Mapping)
    ]
    for wanted in (chosen["label"], chosen["key"]):
        found = next((label for label in labels if label.casefold() == wanted.casefold()), None)
        if found is not None:
            return found
    if place < len(labels):
        return labels[place]
    return f"{chosen['key']}: {chosen['label']}"


def options_text(options: Sequence[Mapping[str, str]]) -> str:
    """An escalation's options as a comment's list, each with its effect."""
    return "\n".join(f"- `{o['key']}`: {o['label']} ({effect_text(o['effect'])})" for o in options)


def effect_text(effect: str) -> str:
    return {
        "resume": "carry on",
        "drop": "close it as not planned",
        "hold": "keep it blocked",
    }.get(effect, f"move it to `{effect}`")


def _first_state(role: str, confirmed: bool) -> tuple[str, bool]:
    """Intake routing (protocol.md) by who proposes: the state, and priority."""
    if role in FACTORY_FOUND:
        return "ready", True
    if role == "scout":
        return "proposed", False
    if role == "intake":
        return ("ready" if confirmed else "clarifying"), False
    if role == "product":
        return "clarifying", False
    return "ready", False


def _dedup(value: str) -> str:
    """A dedup key that can't end its HTML comment."""
    cleaned = re.sub(r"[^A-Za-z0-9._:/]+", "-", value.strip()).strip("-")
    return re.sub(r"-{2,}", "-", cleaned)[:120] or "none"


def _body(
    prd: str,
    evidence: Sequence[str],
    depends: Sequence[int],
    parent: int | None,
    marker: str | None,
) -> str:
    parts = [prd.strip()]
    if evidence:
        parts.append("Evidence:\n" + "\n".join(f"- {link}" for link in evidence))
    if depends:
        parts.append("Depends on: " + ", ".join(key(n) for n in depends))
    if parent is not None:
        parts.append(f"Part of {key(parent)}")
    if marker:
        parts.append(marker)
    return "\n\n".join(part for part in parts if part)


def _history(row: Mapping[str, Any]) -> dict[str, Any]:
    detail = row["detail"] or {}
    said = detail.get("note") or detail.get("reason") or detail.get("summary") or ""
    out = {
        "at": _iso(row["at"]),
        "event": row["event"],
        "role": row["role"],
        "from": row["from_state"],
        "to": row["to_state"],
        "sha": row["sha"],
    }
    if said:
        out["note"] = str(said)
    for name in ("lane", "check", "verdict", "option", "pr"):
        if name in detail:
            out[name] = detail[name]
    return {k: v for k, v in out.items() if v is not None}


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=_iso)
