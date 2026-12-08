"""Notices and the owner's answers (protocol.md, Asking the owner and Autonomy
gates).

The surveys queue a notice for each question that no session waits on: the
tick's spent caps and orphans, and the merge and prod gates. The tick hands
the queue out as `notices[]`, which the foreman posts to the Inbox as they
are; the topic `<factory>:<notice id>` names each one.

The Inbox poll finds each post by its topic, in the form the Inbox stores it
(`inbox_topic`). Its first sighting starts the
deadline; a press is recorded, then applied unless the factory is killed. The
survey applies the rest before it reads the view: the defaults due, the
presses recorded while killed, and the directing humans' `/answer` comments.
Once a notice is answered another way, the poll closes its Inbox item.
"""

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy import Connection

from ai_factory.brain.work import ToolError, answered_by, effect_text, key, options_text
from ai_factory.clients.http import HttpError
from ai_factory.clients.omnigent import inbox_topic
from ai_factory.errors import AifError
from ai_factory.runtime.survey.model import Ask, DefaultDue, GateNotice
from ai_factory.runtime.tracker.github import Said, StateConflict
from ai_factory.runtime.tracker.model import Item, Snapshot
from ai_factory.spec.model import duration

if TYPE_CHECKING:
    from ai_factory.brain.work import Work

log = logging.getLogger(__name__)

GATE_OPTIONS = (
    {"key": "proceed", "label": "Proceed", "effect": "proceed"},
    {"key": "hold", "label": "Hold", "effect": "hold"},
    {"key": "reject", "label": "Reject", "effect": "reject"},
)
GATE_EFFECTS = {
    "merge": {
        "proceed": "the release agent merges the PR",
        "hold": "it waits; a new head asks again",
        "reject": "the item moves to `blocked`; the PR stays open",
    },
    "prod": {
        "proceed": "the release goes out",
        "hold": "it waits; new items ask again",
        "reject": "it waits; new items ask again",
    },
}
WATCH = timedelta(days=1)
"""How long the poll watches a resolved notice, to close its Inbox item."""
EARLY = timedelta(minutes=2)
"""The poll lists the Inbox from this long before the oldest notice it watches."""
SLACK = timedelta(minutes=10)
"""`/answer` comments are read from this long before the oldest question."""
TITLE, BODY = 200, 8000
ANSWER = re.compile(r"^\s*/answer\s+(?P<word>.+?)\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class _Question:
    """An open question on an item, as `/answer` comments see it."""

    anchors: frozenset[str]
    """The escalation's or notice's ids its signed comment names."""
    at: datetime
    options: Sequence[Mapping[str, str]]
    escalation: Mapping[str, Any] | None = None
    notice: Mapping[str, Any] | None = None


class Notices:
    def __init__(self, work: "Work") -> None:
        self.work = work
        self.brain = work.brain
        self._read: dict[int, datetime] = {}
        """Each item's `updated_at` when its comments were last read."""
        self._handled: set[int] | None = None
        """The `/answer` comments applied or ignored, from the ledger."""

    # the survey's side

    def before(self, snapshot: Snapshot) -> tuple[list[dict[str, Any]], bool]:
        """What a survey applies before it reads the view: the defaults due,
        then, unless the factory is killed, the presses recorded while it was
        and the `/answer` comments. Returns the defaults applied and whether
        anything changed."""
        self.stale(snapshot)
        applied = self.deadlines()
        changed = bool(applied)
        if self.brain.store.kill() is None:
            changed = self.presses() or changed
            changed = self.comments(snapshot) or changed
        return applied, changed

    def stale(self, snapshot: Snapshot) -> None:
        """A merge gate's notice no longer applies once its item has left
        `ready-to-merge`: a new head asks again."""
        for notice in self.brain.store.notices(unresolved=True):
            if notice["gate"] != "merge":
                continue
            item = snapshot.item(int(notice["item"]))
            state = None if item is None else item.state
            if state == "ready-to-merge":
                continue
            with self.brain.store.write() as conn:
                if self.brain.store.resolve_notice(str(notice["id"]), None, conn=conn):
                    self.brain.store.record(
                        "expire",
                        item=notice["item"],
                        sha=notice["sha"],
                        detail={"notice": notice["id"], "state": state},
                        conn=conn,
                    )

    def deadlines(self) -> list[dict[str, Any]]:
        """Apply each open escalation's and gate notice's default past its
        deadline, oldest first."""
        now = self.brain.now()
        applied = []
        due = [e for e in self.brain.store.open_escalations() if _due(e["deadline"], now)]
        for found in sorted(due, key=lambda e: e["deadline"]):
            out = self.default(DefaultDue(str(found["id"]), int(found["item"]), found["default"]))
            if out is not None:
                applied.append(out)
        for notice in self.brain.store.notices(unresolved=True):
            if not notice["gate"] or notice["option"] is not None:
                continue
            if _due(notice["deadline"], now) and self._try(
                self.answer_gate, notice, notice["default"], by="default"
            ):
                applied.append(_applied(notice["item"], "notice", notice["id"], notice))
        return applied

    def default(self, due: DefaultDue) -> dict[str, Any] | None:
        """Apply an escalation's default; what `applied_defaults` lists, or
        None if it wasn't open."""
        found = self.brain.store.escalation(due.escalation)
        if found is None or found["status"] != "open":
            return None
        if not self._try(self.work.settle, found, due.option, by="default"):
            return None
        return {"item": key(due.item), "escalation": due.escalation, "option": due.option}

    def escalate(self, ask: Ask) -> bool:
        """A survey's question on an item no session holds: the item moves to
        `blocked` and a notice is queued."""
        item = self.brain.tracker.item(ask.item)
        if item is None or not item.labels.factory or item.state in (None, "blocked"):
            return False
        if self.brain.store.open_escalations(ask.item):
            return False
        n, state = item.number, item.state
        options = [{"key": o.key, "label": o.label, "effect": o.effect} for o in ask.options]
        wait = self.brain.spec.escalation.deadline
        self.brain.tracker.set_state(n, "blocked", expect=state)
        with self.brain.store.write() as conn:
            escalation_id = self.brain.store.open_escalation(
                item=n,
                question=ask.question,
                options=options,
                default=ask.default,
                deadline=None,
                previous_state=state,
                route="notice",
                session=None,
                conn=conn,
            )
            notice_id = self.brain.store.queue_notice(
                factory=self.brain.factory,
                kind="escalation",
                item=n,
                options=options,
                default=ask.default,
                wait=wait,
                escalation=escalation_id,
                conn=conn,
            )
            self.brain.store.record(
                "escalate",
                item=n,
                from_state=state,
                to_state="blocked",
                detail={
                    "kind": ask.kind,
                    "cap": ask.cap,
                    "lane": ask.lane,
                    "question": ask.question,
                    "options": options,
                    "default": ask.default,
                    "escalation": escalation_id,
                    "notice": notice_id,
                },
                conn=conn,
            )
        self.work.comment(
            n,
            f"**Question for the owner:** {ask.question}\n\n{options_text(options)}\n\n"
            f"Default `{ask.default}` {wait} after it reaches the Inbox.{self._by_comment()}",
            event="escalate",
            role=None,
            fields={
                "escalation": escalation_id,
                "notice": notice_id,
                "from": state,
                "to": "blocked",
                "default": ask.default,
            },
        )
        return True

    def gate(self, gate: GateNotice) -> bool:
        """Queue a gate's notice, unless one for the same head or the same
        candidate is out; one for an older head or candidate no longer
        applies."""
        spec = getattr(self.brain.spec.autonomy, gate.gate)
        default = "proceed" if spec.mode == "veto" else "hold"
        out = [n for n in self.brain.store.notices(unresolved=True) if n["gate"] == gate.gate]
        if gate.gate == "merge":
            out = [n for n in out if n["item"] == gate.item]
            if any(n["sha"] == gate.sha for n in out):
                return False
        elif any(sorted(n["items"] or []) == sorted(gate.items) for n in out):
            return False
        with self.brain.store.write() as conn:
            for old in out:
                self.brain.store.resolve_notice(old["id"], None, conn=conn)
            notice_id = self._queue_gate(gate, default, spec.deadline, None, conn)
        notice = self.brain.store.notice(notice_id) or {}
        question = self.question(notice)
        for n in _targets(notice):
            self.work.comment(
                n,
                f"**{gate.gate.capitalize()} gate:** {question}\n\n"
                f"{_gate_options(gate.gate)}\n\n"
                f"Answer in the Inbox. Default `{default}` {spec.deadline} after it reaches "
                f"the Inbox.{self._by_comment()}",
                event="notice",
                role=None,
                fields={
                    "notice": notice_id,
                    "gate": gate.gate,
                    "sha": gate.sha,
                    "default": default,
                },
            )
        return True

    def _queue_gate(
        self,
        gate: GateNotice,
        default: str,
        wait: str | None,
        reminder_of: str | None,
        conn: Connection,
    ) -> str:
        notice_id = self.brain.store.queue_notice(
            factory=self.brain.factory,
            kind="gate",
            item=gate.item,
            options=GATE_OPTIONS,
            default=default,
            wait=wait,
            gate=gate.gate,
            sha=gate.sha,
            items=gate.items,
            reminder_of=reminder_of,
            conn=conn,
        )
        self.brain.store.record(
            "notice",
            item=gate.item,
            sha=gate.sha,
            detail={
                "notice": notice_id,
                "gate": gate.gate,
                "items": list(gate.items),
                "default": default,
                "wait": wait,
                "reminder_of": reminder_of,
            },
            conn=conn,
        )
        return notice_id

    def answer_gate(
        self,
        notice: Mapping[str, Any],
        option: str,
        *,
        by: str,
        note: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> bool:
        """Apply the answer to a gate's notice: proceed lets the lane go on,
        reject moves a merge's item to `blocked` with its PR left open, and
        hold waits. An `approve` gate's hold at the deadline sends one
        reminder with no deadline."""
        keys = [o["key"] for o in notice["options"]]
        if option not in keys:
            raise ToolError("invalid", f"the options are {', '.join(keys)}")
        fresh = self.brain.store.notice(str(notice["id"]))
        if fresh is None or fresh["resolved_at"] is not None:
            return False
        gate, n = str(notice["gate"]), notice["item"]
        moved = None
        if gate == "merge" and option == "reject":
            try:
                self.brain.tracker.set_state(n, "blocked", expect="ready-to-merge")
                moved = "blocked"
            except StateConflict as error:
                log.info("the merge gate's reject didn't move %s: %s", key(n), error.message)
        with self.brain.store.write() as conn:
            if not self.brain.store.resolve_notice(
                str(notice["id"]), keys.index(option), conn=conn
            ):
                return False
            self.brain.store.record(
                "answer",
                item=n,
                sha=notice["sha"],
                from_state="ready-to-merge" if moved else None,
                to_state=moved,
                detail={
                    "notice": notice["id"],
                    "gate": gate,
                    "items": list(notice["items"] or []),
                    "option": option,
                    "note": note or "",
                    "by": by,
                    **(detail or {}),
                },
                conn=conn,
            )
        said = f" {note}" if note else ""
        if gate == "merge":
            pr = self.work.known(n).pr
            what = f"PR #{pr}" if pr else "the PR"
            text = {
                "proceed": f"the release agent merges {what}.",
                "hold": "it waits; a new head asks again.",
                "reject": f"`ready-to-merge` → `blocked`; {what} stays open."
                if moved
                else f"{what} stays open.",
            }[option]
        else:
            text = {
                "proceed": "the release goes out.",
                "hold": "it waits.",
                "reject": "it waits; new items ask again.",
            }[option]
        for target in _targets(notice):
            self.work.comment(
                target,
                f"{gate.capitalize()} gate: `{option}`{answered_by(by)}: {text}{said}",
                event="answer",
                role=None,
                fields={"notice": notice["id"], "gate": gate, "option": option, "by": by},
            )
        if gate == "merge" and option == "proceed":
            self.work.kick_after(n, "ready-to-merge")
        spec = getattr(self.brain.spec.autonomy, gate)
        if by == "default" and option == "hold" and spec.mode == "approve":
            self._remind(notice)
        return True

    def _remind(self, notice: Mapping[str, Any]) -> None:
        if notice["reminder_of"] is not None:
            return
        if notice["gate"] == "merge":
            item = self.brain.tracker.item(notice["item"])
            if item is None or item.state != "ready-to-merge":
                return
        gate = GateNotice(
            notice["gate"], notice["item"], notice["sha"], tuple(notice["items"] or ())
        )
        with self.brain.store.write() as conn:
            self._queue_gate(gate, str(notice["default"]), None, str(notice["id"]), conn)

    # presses

    def presses(self) -> bool:
        """Apply the presses recorded while the factory was killed."""
        changed = False
        for notice in self.brain.store.notices(unresolved=True):
            if notice["option"] is not None:
                changed = self._try(self.press, notice) or changed
        return changed

    def press(self, notice: Mapping[str, Any]) -> bool:
        """Apply a recorded press; returns whether it changed anything."""
        options, index = notice["options"] or [], int(notice["option"])
        if index >= len(options):
            self.brain.store.resolve_notice(str(notice["id"]), None)
            return False
        option, note = options[index]["key"], notice["note"] or None
        if notice["escalation"] is not None:
            found = self.brain.store.escalation(str(notice["escalation"]))
            if found is None or found["status"] != "open":
                self.brain.store.resolve_notice(str(notice["id"]), index)
                return False
            self.work.settle(found, option, by="inbox", note=note)
            return True
        if notice["gate"]:
            return self.answer_gate(notice, option, by="inbox", note=note)
        self.brain.store.resolve_notice(str(notice["id"]), index)
        return False

    # `/answer` comments

    def comments(self, snapshot: Snapshot) -> bool:
        """Apply the directing humans' `/answer` comments on the items with an
        open question, reading an item's comments only when it changed."""
        if not self.brain.spec.escalation.answer_by_comment:
            return False
        changed = False
        for n, questions in self._questions().items():
            item = snapshot.item(n) or self.brain.tracker.item(n)
            if item is None or self._read.get(n) == item.updated_at:
                continue
            try:
                changed = self._answers(item, questions) or changed
            except (HttpError, AifError, ToolError) as error:
                log.warning("couldn't read the answers on %s: %s", key(n), error)
                continue
            self._read[n] = item.updated_at
        return changed

    def _questions(self) -> dict[int, list[_Question]]:
        out: dict[int, list[_Question]] = {}
        for found in self.brain.store.open_escalations():
            question = _Question(
                frozenset({str(found["id"])}), found["opened_at"], found["options"], found
            )
            out.setdefault(int(found["item"]), []).append(question)
        for notice in self.brain.store.notices(unresolved=True):
            if not notice["gate"]:
                continue
            anchors = frozenset(str(a) for a in (notice["id"], notice["reminder_of"]) if a)
            question = _Question(anchors, notice["queued_at"], notice["options"], notice=notice)
            for n in _targets(notice):
                out.setdefault(n, []).append(question)
        return out

    def _answers(self, item: Item, questions: list[_Question]) -> bool:
        listed = self.brain.tracker.comments(
            item.number, since=min(q.at for q in questions) - SLACK
        )
        anchored: dict[str, datetime] = {}
        for said in listed:
            if said.trailer is not None and said.trailer.factory == self.brain.factory:
                for name in ("escalation", "notice"):
                    if said.trailer.fields.get(name):
                        anchored.setdefault(str(said.trailer.fields[name]), said.created_at)
        humans = {login.casefold() for login in self.brain.spec.trust.directing_humans}
        humans.discard(self.brain.tracker.bot)
        handled = self.handled()
        changed = False
        for said in listed:
            if said.login.casefold() not in humans or said.id in handled:
                continue
            parsed = parse_answer(said.body)
            if parsed is None:
                continue
            handled.add(said.id)
            open_ = sorted(
                (q for q in questions if _asked_at(q, anchored) <= said.created_at),
                key=lambda q: _asked_at(q, anchored),
                reverse=True,
            )
            if self._answer(item.number, said, parsed, open_):
                questions[:] = [q for q in questions if q is not open_[0]]
                changed = True
        return changed

    def _answer(
        self, n: int, said: Said, parsed: tuple[str, str], open_: Sequence[_Question]
    ) -> bool:
        word, note = parsed
        by, detail = f"comment:{said.login}", {"comment": said.id}
        if not open_:
            self._ignore(n, said, word, "no open question")
            return False
        question = open_[0]
        option = match_option(word, question.options)
        if option is None:
            keys = ", ".join(f"`{o['key']}`" for o in question.options)
            self._ignore(n, said, word, "no such option")
            self.work.comment(
                n,
                f"Couldn't apply `/answer {word}`: the options are {keys}.",
                event="ignored",
                role=None,
                fields={"comment": said.id},
            )
            return False
        if question.escalation is not None:
            found = self.brain.store.escalation(str(question.escalation["id"]))
            if found is None or found["status"] != "open":
                self._ignore(n, said, word, "already answered")
                return False
            self.work.settle(found, option, by=by, note=note or None, detail=detail)
            return True
        assert question.notice is not None
        if not self.answer_gate(question.notice, option, by=by, note=note or None, detail=detail):
            self._ignore(n, said, word, "already answered")
            return False
        return True

    def _ignore(self, n: int, said: Said, word: str, reason: str) -> None:
        self.brain.store.record(
            "ignored",
            item=n,
            detail={"comment": said.id, "by": said.login, "answer": word, "reason": reason},
        )

    def handled(self) -> set[int]:
        if self._handled is None:
            self._handled = {
                int(row["detail"]["comment"])
                for row in self.brain.store.ledger()
                if isinstance(row["detail"], Mapping) and row["detail"].get("comment") is not None
            }
        return self._handled

    # the hand-out

    def hand_out(self, snapshot: Snapshot) -> list[dict[str, Any]]:
        """The queued notices to post, as `sys_user_inbox_post` arguments: as
        many as `escalation.max_open` leaves room for, credentials first, then
        priority items', then the oldest. Each is handed out until the poll
        sees it posted."""
        unresolved = self.brain.store.notices(unresolved=True)
        out = sum(1 for n in unresolved if n["inbox_item"] is not None)
        room = max(0, self.brain.spec.escalation.max_open - out)
        waiting = [n for n in unresolved if n["inbox_item"] is None]

        def order(notice: Mapping[str, Any]) -> tuple[bool, bool, datetime]:
            urgent = any(
                (item := snapshot.item(n)) is not None and item.priority for n in _targets(notice)
            )
            return notice["kind"] != "credential", not urgent, notice["queued_at"]

        posts = []
        for notice in sorted(waiting, key=order)[:room]:
            try:
                posts.append(self.post(notice, snapshot))
            except (HttpError, AifError) as error:
                log.warning("couldn't hand out the notice %s: %s", notice["id"], error)
        return posts

    def post(self, notice: Mapping[str, Any], snapshot: Snapshot) -> dict[str, Any]:
        spec = self.brain.spec
        now = self.brain.now()
        question = self.question(notice)
        options = notice["options"] or []
        links = []
        for n in _targets(notice)[:9]:
            item = snapshot.item(n) or self.brain.tracker.item(n)
            if item is not None:
                links.append({"type": "url", "ref": item.url, "label": key(n)})
        pr = self.work.known(notice["item"]).pr if notice["gate"] == "merge" else None
        pull = next((p for p in snapshot.pulls if p.number == pr), None)
        if pull is not None:
            links.append({"type": "url", "ref": pull.url, "label": f"PR #{pr}"})
        if notice["gate"]:
            effects = GATE_EFFECTS[str(notice["gate"])]
            listed = [f"- **{o['label']}**: {effects[o['key']]}" for o in options]
        else:
            listed = [
                f"- **{o['label']}** (`{o['key']}`): {effect_text(o['effect'])}" for o in options
            ]
        wait = notice["wait"]
        default = next((o for o in options if o["key"] == notice["default"]), None)
        if wait and default is not None:
            due = (now + duration(wait)).astimezone(ZoneInfo(spec.factory.timezone))
            deadline = (
                f"If no one answers, **{default['label']}** applies at about "
                f"{due:%Y-%m-%d %H:%M %Z}, {wait} after this reached the Inbox."
            )
        else:
            deadline = "There's no deadline: nothing happens until you answer."
        by_comment = (
            "\n\nOr comment `/answer <option>` on the item."
            if spec.escalation.answer_by_comment
            else ""
        )
        body = f"{question}\n\n" + "\n".join(listed) + f"\n\n{deadline}{by_comment}"
        post: dict[str, Any] = {
            "kind": "followup",
            "title": _cut(f"{spec.factory.display_name}: {question}", TITLE),
            "body_md": _cut(body, BODY),
            "links": links,
            "actions": [
                {
                    "label": o["label"],
                    "prompt": f"Recorded: {o['label']}. The factory applies it: "
                    "nothing needs sending, and you can close this window.",
                }
                for o in options
            ],
            "topic": notice["topic"],
        }
        if wait:
            post["expires_at"] = int((now + duration(wait)).timestamp())
        return post

    def question(self, notice: Mapping[str, Any]) -> str:
        """A notice's question: its escalation's, or the gate's."""
        if notice.get("escalation"):
            found = self.brain.store.escalation(str(notice["escalation"]))
            question = str(found["question"]) if found else "A question"
            ref = key(notice["item"])
            return question if question.startswith(f"{ref} ") else f"{ref}: {question}"
        again = "Reminder: " if notice.get("reminder_of") else ""
        if notice.get("gate") == "merge":
            n = int(notice["item"])
            pr = self.work.known(n).pr
            what = f"PR #{pr}" if pr else "the PR"
            return f"{again}Merge {what} for {key(n)} ({str(notice['sha'])[:7]})?"
        if notice.get("gate") == "prod":
            items = ", ".join(key(n) for n in notice["items"] or [])
            return f"{again}Release {items} to prod?"
        return str(notice.get("kind", "notice"))

    # the Inbox poll

    def poll(self) -> None:
        """Find the posts of the notices out, and those answered in the last
        day; record each first sighting and each press, and close the posts
        answered another way."""
        store = self.brain.store
        now = self.brain.now()
        watched = store.notices(resolved_since=now - WATCH)
        if not watched:
            return
        after = min(n["queued_at"] for n in watched) - EARLY
        listed = self.brain.omnigent.inbox_items(created_after=int(after.timestamp()))
        posts: dict[str, list[Mapping[str, Any]]] = {}
        for post in listed:
            posts.setdefault(inbox_topic(str(post.get("topic"))), []).append(post)
        with self.work.kicks_after(), self.brain.work_lock:
            for notice in watched:
                seen = posts.get(inbox_topic(str(notice["topic"])))
                if seen:
                    self._try(self._sighted, notice, seen)

    def _sighted(self, notice: Mapping[str, Any], posts: Sequence[Mapping[str, Any]]) -> bool:
        """`posts` are the notice's posts, newest first: more than one when a
        post expired before the poll saw it, and a repeat made a new one."""
        if notice["resolved_at"] is not None:
            option = notice["option"]
            for each in posts:
                if each.get("status") in ("done", "dismissed"):
                    continue
                if option is not None and option < len(each.get("actions") or []):
                    self.brain.omnigent.resolve_inbox_item(
                        str(each["id"]), "action_taken", action=option
                    )
                else:
                    self.brain.omnigent.resolve_inbox_item(str(each["id"]), "already_done")
            return False
        post = next((p for p in posts if _pressed(p)), posts[0])
        store, post_id = self.brain.store, str(post["id"])
        if notice["inbox_item"] is None:
            now = self.brain.now()
            wait = notice["wait"]
            deadline = now + duration(wait) if wait else None
            with store.write() as conn:
                if store.posted(str(notice["id"]), post_id, now, deadline, conn=conn):
                    store.record(
                        "posted",
                        item=notice["item"],
                        detail={
                            "notice": notice["id"],
                            "inbox_item": post_id,
                            "deadline": None if deadline is None else deadline.isoformat(),
                        },
                        conn=conn,
                    )
        if not _pressed(post):
            return False
        index = int(post["resolution_action"])
        store.pressed(str(notice["id"]), index, str(post.get("feedback_text") or ""))
        if store.kill() is not None:
            return False
        fresh = store.notice(str(notice["id"]))
        return fresh is not None and fresh["resolved_at"] is None and self.press(fresh)

    # helpers

    def _by_comment(self) -> str:
        if not self.brain.spec.escalation.answer_by_comment:
            return ""
        return " A directing human can answer with `/answer <option>`."

    def _try(self, step: Callable[..., object], *args: Any, **kwargs: Any) -> bool:
        """Run a step that answers or posts, logging a failure; whether it
        returned something."""
        try:
            return bool(step(*args, **kwargs))
        except (HttpError, AifError, ToolError) as error:
            log.warning("couldn't apply an answer: %s", error)
            return False


def parse_answer(body: str) -> tuple[str, str] | None:
    """A comment's last `/answer <option>` line, and the text before it as
    the note; None without one."""
    lines = body.splitlines()
    for i in range(len(lines) - 1, -1, -1):
        found = ANSWER.match(lines[i])
        if found:
            word = found["word"].strip("`'\".!")
            return word, "\n".join(lines[:i]).strip()
    return None


def match_option(word: str, options: Iterable[Mapping[str, str]]) -> str | None:
    """The key of the option a word names: by key, then by label, in any case."""
    listed = list(options)
    for field in ("key", "label"):
        found = next((o for o in listed if o[field].casefold() == word.casefold()), None)
        if found is not None:
            return found["key"]
    return None


def _pressed(post: Mapping[str, Any]) -> bool:
    return post.get("resolution") == "action_taken" and isinstance(
        post.get("resolution_action"), int
    )


def _targets(notice: Mapping[str, Any]) -> list[int]:
    """The items a notice is about: its own, or the prod gate's candidate."""
    if notice.get("item") is not None:
        return [int(notice["item"])]
    return [int(n) for n in notice.get("items") or []]


def _asked_at(question: _Question, anchored: Mapping[str, datetime]) -> datetime:
    return min((anchored[a] for a in question.anchors if a in anchored), default=question.at)


def _due(deadline: datetime | None, now: datetime) -> bool:
    return deadline is not None and deadline <= now


def _applied(item: int | None, kind: str, ident: str, notice: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "item": None if item is None else key(item),
        kind: ident,
        "option": notice["default"],
    }


def _gate_options(gate: str) -> str:
    effects = GATE_EFFECTS[gate]
    return "\n".join(f"- `{o['key']}`: {o['label']} ({effects[o['key']]})" for o in GATE_OPTIONS)


def _cut(text: str, most: int) -> str:
    return text if len(text) <= most else text[: most - 1] + "…"
