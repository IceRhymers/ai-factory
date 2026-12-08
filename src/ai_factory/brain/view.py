"""The survey's view, as the Brain builds it for each call (m2-plan.md, The
survey in M2): what the ledger knows of each item, the live claims and the
factory's worker and automation run sessions in Omnigent, the factory host, the open escalations
and the credentials' last checks.

A claim's session counts as stopped from the first time the Brain finds it not
running, or gone. That time is kept in memory, so after a restart the grace
starts again. A session is running while it is in a turn, runs a background
task, or waits on an ask.
"""

import os
import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ai_factory.clients.http import HttpError
from ai_factory.clients.omnigent import BUSY, Json, asks, background
from ai_factory.provision import host as fh
from ai_factory.render.context import agent_name, roles
from ai_factory.runtime.survey.model import (
    Claim,
    Decision,
    Dispatch,
    GateDecision,
    Host,
    ItemView,
    KillMode,
    Mode,
    OpenEscalation,
    Recorded,
    ReleaseView,
    Run,
    Session,
    View,
)
from ai_factory.runtime.survey.tick import WITH_PR
from ai_factory.runtime.tracker.model import Item, PullRequest, Snapshot

if TYPE_CHECKING:
    from ai_factory.brain.service import Brain

FACTORY_LABEL = "aif.factory"
ROLE_LABEL = "aif.role"
ITEM_LABEL = "aif.item"
CLAIM_LABEL = "aif.claim"
ORIGIN_LABEL = "omnigent.scheduled_task_origin"
GB = 1e9
KILLS: dict[str, KillMode] = {"soft": "soft", "hard": "hard", "drain": "drain"}


@dataclass
class _Known:
    pr: int | None = None
    branch: str | None = None
    state: str | None = None
    touched: datetime | None = None
    dispatches: list[Dispatch] = field(default_factory=list)
    verdicts: list[Recorded] = field(default_factory=list)
    gate: tuple[str, str | None] | None = None
    """The latest merge gate notice and its head."""
    decision: Decision | None = None
    caps: dict[str, str] = field(default_factory=dict)
    """The spent caps asked about, by escalation."""
    allowances: dict[str, int] = field(default_factory=dict)


def item_views(rows: Iterable[Mapping[str, Any]]) -> dict[int, ItemView]:
    """What the ledger knows of each item, from its rows, oldest first. The PR
    and branch come from the builder's transition, and the branch from a build
    dispatch too: a review or test worktree's branch is never the item's. The
    merge gate is its latest notice, with its answer; each "Try once more" on
    a spent cap grants one attempt more."""
    found: dict[int, _Known] = {}
    for row in rows:
        number = row["item"]
        if number is None:
            continue
        known = found.setdefault(number, _Known())
        known.touched = row["at"]
        if row["to_state"] is not None:
            known.state = row["to_state"]
        detail = row["detail"] or {}
        if row["event"] == "notice" and detail.get("gate") == "merge":
            known.gate, known.decision = (str(detail["notice"]), row["sha"]), None
        elif row["event"] == "expire" and known.gate and detail.get("notice") == known.gate[0]:
            known.gate = None
        elif row["event"] == "escalate" and detail.get("cap"):
            known.caps[str(detail["escalation"])] = str(detail["cap"])
        elif row["event"] == "answer":
            if known.gate is not None and detail.get("notice") == known.gate[0]:
                known.decision = detail.get("option")
            cap = known.caps.get(str(detail.get("escalation")))
            if cap is not None and detail.get("option") == "retry":
                known.allowances[cap] = known.allowances.get(cap, 0) + 1
        elif row["event"] == "transition":
            if detail.get("pr") is not None:
                known.pr = int(detail["pr"])
            if detail.get("branch"):
                known.branch = str(detail["branch"])
        elif row["event"] == "dispatch":
            lane = str(detail.get("lane"))
            known.dispatches.append(Dispatch(lane, row["at"], row["sha"], detail.get("check")))
            if lane == "build" and detail.get("branch"):
                known.branch = str(detail["branch"])
        elif row["event"] == "verdict":
            known.verdicts.append(Recorded(str(detail["check"]), row["sha"], detail["verdict"]))
    return {
        number: ItemView(
            pr=known.pr,
            branch=known.branch,
            state=known.state,
            touched=known.touched,
            dispatches=tuple(known.dispatches),
            verdicts=tuple(known.verdicts),
            merge_gate=None if known.gate is None else GateDecision(known.decision, known.gate[1]),
            allowances=dict(known.allowances),
        )
        for number, known in found.items()
    }


def prod_gate(rows: Iterable[Mapping[str, Any]], integrated: Sequence[int]) -> GateDecision | None:
    """The prod gate's latest notice, with its answer. Once held or rejected,
    newly integrated items make a new candidate, which asks again."""
    latest: tuple[str, tuple[int, ...]] | None = None
    decision: Decision | None = None
    for row in rows:
        detail = row["detail"] or {}
        if row["event"] == "notice" and detail.get("gate") == "prod":
            latest = (str(detail["notice"]), tuple(int(n) for n in detail.get("items") or ()))
            decision = None
        elif row["event"] == "answer" and latest is not None and detail.get("notice") == latest[0]:
            decision = detail.get("option")
    if latest is None:
        return None
    if decision in ("hold", "reject") and set(integrated) - set(latest[1]):
        return None
    return GateDecision(decision, items=latest[1])


def running(session: Json) -> bool:
    """In a turn, running background work, or waiting on an ask; listed or
    read alone."""
    return session.get("status") in BUSY or background(session) or asks(session) > 0


def labels(session: Json) -> dict[str, str]:
    found = session.get("labels")
    return {str(k): str(v) for k, v in found.items()} if isinstance(found, dict) else {}


def label_item(session: Json) -> int | None:
    item = labels(session).get(ITEM_LABEL, "")
    return int(item) if item.isdigit() else None


class Viewer:
    """Builds the View for the Brain, and remembers when it first saw each
    claim's session stopped."""

    def __init__(self, brain: "Brain") -> None:
        self.brain = brain
        self.stopped: dict[str, datetime] = {}
        self._joins: dict[tuple[int, datetime, str], bool] = {}

    # Omnigent

    def role_sessions(self) -> list[Json]:
        """The sessions of the factory's enabled roles' agents, not archived:
        workers and automation runs alike."""
        brain = self.brain
        out = []
        for name, role in roles(brain.spec).items():
            if role.enabled:
                out += brain.omnigent.sessions(agent_name=agent_name(brain.spec, name))
        return out

    def workers(self, listed: Iterable[Json]) -> list[Json]:
        """The sessions the Brain made: those with the factory's label."""
        factory = self.brain.factory
        return [s for s in listed if labels(s).get(FACTORY_LABEL) == factory]

    def runs(self, listed: Iterable[Json]) -> list[Run]:
        """The automations' run sessions: those whose origin label names one of
        the factory's scheduled tasks. The task decides, not the factory's
        label or the project."""
        keys = {str(task["id"]): key for key, task in self.brain.automations.tasks().items()}
        out = []
        for s in listed:
            task = labels(s).get(ORIGIN_LABEL)
            if task in keys:
                out.append(Run(str(s["id"]), keys[task], task, running(s)))
        return out

    def host_id(self) -> str | None:
        return fh.config_host_id(fh.load_config(self.brain.config.paths))

    def clone(self) -> str:
        """The clone's real path, as Omnigent and git see it."""
        clone = self.brain.config.paths.clone(self.brain.spec.workspace.clone)
        return os.path.realpath(clone)

    def worktrees(self, host_id: str) -> list[Json]:
        """The clone's worktrees on the host, but the main one; none when the
        host can't list them."""
        try:
            trees = self.brain.omnigent.worktrees(host_id, self.clone())
        except HttpError:
            return []
        return [tree for tree in trees if not tree.get("is_main")]

    # the view

    def view(
        self, snapshot: Snapshot, mode: Mode | None = None, *, caller: str | None = None
    ) -> View:
        brain = self.brain
        now = brain.now()
        rows = brain.store.ledger()
        items = item_views(rows)
        kill = brain.store.kill()
        listed = self.role_sessions()
        by_id = {str(s["id"]): s for s in listed}
        claims = tuple(self._claim(row, by_id, now) for row in brain.store.live_claims())
        live = {claim.id for claim in claims}
        self.stopped = {k: v for k, v in self.stopped.items() if k in live}
        sessions = tuple(
            Session(
                str(s["id"]),
                labels(s).get(ROLE_LABEL, ""),
                label_item(s),
                running(s),
            )
            for s in self.workers(listed)
        )
        escalations = tuple(
            OpenEscalation(e["id"], e["item"], e["default"], e["deadline"])
            for e in brain.store.open_escalations()
        )
        return View(
            kill=None if kill is None else KILLS.get(kill.mode, "soft"),
            kill_reason="" if kill is None else kill.reason,
            host=self._host(),
            credentials=self._credentials(),
            items=items,
            joining=frozenset(
                item.number
                for item in snapshot.items
                if item.number not in items and self._joins_now(item)
            ),
            claims=claims,
            sessions=sessions,
            runs=tuple(self.runs(listed)),
            caller=caller,
            escalations=escalations,
            release=self._release(rows, items) if mode == "release" else ReleaseView(),
        )

    def _claim(self, row: Mapping[str, Any], by_id: Mapping[str, Json], now: datetime) -> Claim:
        session_id = row["session"]
        found = None
        if session_id is not None:
            found = by_id.get(session_id) or self.brain.omnigent.session(session_id)
        if found is not None and not found.get("archived") and running(found):
            self.stopped.pop(row["id"], None)
            stopped_at = None
        else:
            stopped_at = self.stopped.setdefault(row["id"], now)
        return Claim(
            row["id"],
            row["item"],
            row["lane"],
            row["role"],
            session_id,
            row["claimed_at"],
            stopped_at,
        )

    def _host(self) -> Host:
        host_id = self.host_id()
        found = None if host_id is None else self.brain.omnigent.host(host_id)
        online = found is not None and found.get("status") == "online"
        trees = self.worktrees(host_id) if online and host_id is not None else []
        try:
            free: float | None = round(shutil.disk_usage(Path(self.clone())).free / GB, 1)
        except OSError:
            free = None
        return Host(online, len(trees), free)

    def _credentials(self) -> dict[str, bool]:
        out: dict[str, bool] = {}
        for row in self.brain.store.credentials():
            kind = str(row["kind"])
            out[kind] = out.get(kind, True) and row["status"] != "failed"
        return out

    def _joins_now(self, item: Item) -> bool:
        """Whether an item the ledger doesn't know joins, by its issue events;
        read again only when the issue changes."""
        if item.state is None:
            return False
        key = (item.number, item.updated_at, item.state)
        if key not in self._joins:
            humans = self.brain.spec.trust.directing_humans
            self._joins[key] = self.brain.tracker.joins(item, humans)
        return self._joins[key]

    def _release(
        self, rows: Iterable[Mapping[str, Any]], items: Mapping[int, ItemView]
    ) -> ReleaseView:
        titles: dict[int, str] = {}
        for row in rows:
            if row["event"] == "transition" and row["to_state"] == "integrated":
                title = (row["detail"] or {}).get("title")
                if row["item"] is not None and title:
                    titles[row["item"]] = str(title)
        integrated = tuple(sorted(n for n, known in items.items() if known.state == "integrated"))
        monorepo = self.brain.spec.repos.monorepo.name
        return ReleaseView(
            integrated=integrated,
            titles={n: titles[n] for n in integrated if n in titles},
            tags=tuple(self.brain.tracker.github.tags(monorepo)),
            prod_gate=prod_gate(rows, integrated),
        )


def with_pulls(
    snapshot: Snapshot, view: View, read: Callable[[int], PullRequest | None]
) -> Snapshot:
    """The snapshot with each PR the ledger names for an item in a PR state read
    on its own: only that read has `mergeable`, which the conflict and merge
    lanes need."""
    wanted = {
        known.pr
        for number, known in view.items.items()
        if known.pr is not None
        and (item := snapshot.item(number)) is not None
        and item.state in WITH_PR
    }
    listed = {pull.number for pull in snapshot.pulls}
    fresh: dict[int, PullRequest] = {}
    for number in sorted(wanted & listed):
        pull = read(number)
        if pull is not None and pull.open:
            fresh[number] = pull
    if not fresh:
        return snapshot
    pulls = tuple(fresh.get(pull.number, pull) for pull in snapshot.pulls)
    return replace(snapshot, pulls=pulls)
