"""The tick survey: lanes 1 to 8, their caps and cooldowns, stalls and orphans
(protocol.md, Lanes).

It first binds verdicts to each PR's head: a new head sends an item in
`ready-for-test`, `testing` or `ready-to-merge` back to `in-review`, and a stage
whose checks have all passed moves on. Then each lane picks, priority items
first across every lane, then the rest; within a lane, oldest first. An item
gets at most one action per tick.
"""

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from fnmatch import fnmatchcase
from typing import Literal

from ai_factory.render.context import roles
from ai_factory.runtime.lifecycle import LANES, Lane
from ai_factory.runtime.survey.checks import defaults_due, host_limits, stopped
from ai_factory.runtime.survey.model import (
    Action,
    Ask,
    DefaultDue,
    GateNotice,
    ItemView,
    Move,
    Option,
    Survey,
    Verdict,
    View,
)
from ai_factory.runtime.survey.sessions import Claims, span
from ai_factory.runtime.tracker.model import Item, PullRequest, Snapshot
from ai_factory.spec.model import Check, FactorySpec, duration

TICK_LANES: tuple[Lane, ...] = LANES[:8]
"""merge, test, review, conflict, rework, resume, ci_fix, build (D3)."""

WITH_PR = ("in-review", "ready-for-test", "testing", "ready-to-merge")
"""The states an item has a PR in that a check or CI can hold up."""

OWNED = frozenset(
    {"ready", "building", "in-review", "changes-requested", "ready-for-test", "testing"}
    | {"ready-to-merge"}
)
"""The states a tick lane owns: an item untouched in one for
`stalls.orphan_after` is an orphan."""

DONE = frozenset({"integrated", "staged", "released"})

DEPENDS = re.compile(r"^\W*depends on\b:?(?P<refs>.*)$", re.IGNORECASE | re.MULTILINE)
REF = re.compile(r"#(\d+)\b")

CAPS: dict[str, tuple[str, bool]] = {
    "review_rounds": ("review rounds", False),
    "reviews_per_head": ("reviews of one head", True),
    "tests_per_head": ("test runs on one head", True),
    "ci_fixes_per_head": ("CI fixes on one head", True),
    "ci_fixes_per_item": ("CI fixes", False),
    "merges_per_head": ("merge attempts on one head", True),
    "conflict_fixes": ("conflict fixes", False),
    "resumes": ("resumes", False),
}
"""Each attempt cap: what it counts, and whether it counts per head."""

CAP_LANE = {
    "review_rounds": "rework",
    "reviews_per_head": "review",
    "tests_per_head": "test",
    "ci_fixes_per_head": "ci_fix",
    "ci_fixes_per_item": "ci_fix",
    "merges_per_head": "merge",
    "conflict_fixes": "conflict",
    "resumes": "resume",
}
"""The lane whose dispatches each cap counts."""

CAP_OPTIONS = (
    Option("retry", "Try once more", "resume"),
    Option("hold", "Hold it", "hold"),
    Option("drop", "Drop it", "drop"),
)
ORPHAN_OPTIONS = (
    Option("ready", "Back to ready", "ready"),
    Option("hold", "Hold it", "hold"),
    Option("drop", "Drop it", "drop"),
)

Slots = Literal["role", "builder"]
CiState = Literal["green", "pending", "failing"]
Stage = Literal["passed", "open", "changes"]


def tick(spec: FactorySpec, snapshot: Snapshot, view: View, now: datetime) -> Survey:
    counts = snapshot.counts()
    defaults = defaults_due(view, now)
    reason = stopped(spec, "tick", snapshot, view)
    if reason is not None:
        return Survey("tick", False, reason, defaults=defaults, counts=counts)
    return _Tick(spec, snapshot, view, now).survey(defaults, counts)


def depends_on(body: str) -> tuple[int, ...]:
    """The items a PRD's "Depends on" lines name."""
    found: list[int] = []
    for line in DEPENDS.finditer(body or ""):
        for number in map(int, REF.findall(line["refs"])):
            if number not in found:
                found.append(number)
    return tuple(found)


def applies(check: Check, changed: tuple[str, ...] | None) -> bool:
    """Whether a check applies to a PR: always, unless it has `paths` and the
    PR touches none of them. `**/` also matches at the top."""
    if not check.paths or changed is None:
        return True
    return any(_matches(path, glob) for path in changed for glob in check.paths)


def _matches(path: str, glob: str) -> bool:
    return fnmatchcase(path, glob) or (glob.startswith("**/") and _matches(path, glob[3:]))


def ci(spec: FactorySpec, pull: PullRequest) -> CiState:
    """The PR head's `pipeline.pr.required_ci`: green, pending, or failing."""
    found = [pull.check(name) for name in spec.pipeline.pr.required_ci]
    if any(check is not None and check.state == "failure" for check in found):
        return "failing"
    return "green" if all(c is not None and c.passed for c in found) else "pending"


def verdicts_on(known: ItemView, head: str) -> dict[str, Verdict]:
    """The verdicts on `head`, with those it carries over from the heads it
    only merged the base into."""
    heads = [head]
    while (earlier := known.same_as.get(heads[-1])) is not None and earlier not in heads:
        heads.append(earlier)
    out: dict[str, Verdict] = {}
    for sha in reversed(heads):
        out |= {v.check: v.verdict for v in known.verdicts if v.sha == sha}
    return out


def stage(known: ItemView, head: str, checks: Sequence[Check]) -> tuple[Stage, Check | None]:
    """A stage's checks on the head: one asked for changes, one lacks a
    verdict (the first such), or every check that applies has passed."""
    verdicts = verdicts_on(known, head)
    due = [check for check in checks if applies(check, known.changed_paths)]
    if any(verdicts.get(check.key) in ("changes", "fail") for check in due):
        return "changes", None
    lacking = next((check for check in due if check.key not in verdicts), None)
    return ("open", lacking) if lacking else ("passed", None)


def settle(spec: FactorySpec, number: int, state: str, head: str, known: ItemView) -> list[Move]:
    """The moves that bring an item in a PR state in line with its head's
    verdicts: what the survey does to an unclaimed item, and a verdict does to
    its own."""
    review_checks = [c for c in spec.pipeline.checks if c.kind == "review"]
    test_checks = [c for c in spec.pipeline.checks if c.kind == "test"]
    review, _ = stage(known, head, review_checks)
    test, _ = stage(known, head, test_checks)
    after_review = "ready-for-test" if test_checks else "ready-to-merge"
    stale = f"new head {head[:7]}: the verdicts were for an earlier one"
    moves: list[Move] = []
    while state in WITH_PR:
        to, why = None, ""
        if state == "in-review" and review == "changes":
            to, why = "changes-requested", "a review check asked for changes"
        elif state == "in-review" and review == "passed":
            to, why = after_review, f"the review checks passed on {head[:7]}"
        elif state != "in-review" and review != "passed":
            to, why = "in-review", stale
        elif state == "testing" and test == "changes":
            to, why = "changes-requested", "a test check asked for changes"
        elif state == "testing" and test == "passed":
            to, why = "ready-to-merge", f"the test checks passed on {head[:7]}"
        elif state == "ready-to-merge" and test != "passed":
            to, why = "in-review", stale
        if to is None:
            break
        moves.append(Move(number, state, to, why))
        state = to
    return moves


@dataclass(frozen=True)
class _Want:
    """A lane wants the item: an action, unless a cap, a slot or a wait stops it."""

    role: str
    sha: str | None = None
    check: str | None = None
    caps: tuple[str, ...] = ()
    cooldown: str | None = None
    """The `limits.cooldowns` field for the lane."""
    slots: Slots | None = None
    waits: bool = False
    """It can't go yet: CI pending, a gate unanswered, a dependency open."""
    notice: GateNotice | None = None
    replaces: str | None = None


class _Tick:
    def __init__(self, spec: FactorySpec, snapshot: Snapshot, view: View, now: datetime) -> None:
        self.spec = spec
        self.snapshot = snapshot
        self.view = view
        self.now = now
        self.claims = Claims(spec, view, now)
        self.roles = {name: role for name, role in roles(spec).items() if role.enabled}
        self.review_checks = [c for c in spec.pipeline.checks if c.kind == "review"]
        self.test_checks = [c for c in spec.pipeline.checks if c.kind == "test"]
        self.ours: list[Item] = sorted(
            (i for i in snapshot.items if i.state is not None and view.ours(i.number)),
            key=lambda i: (i.created_at, i.number),
        )
        self.state: dict[int, str] = {i.number: i.state for i in self.ours if i.state}
        self.pulls = {i.number: self._pull(i.number) for i in self.ours}
        self.actions: list[Action] = []
        self.asks: list[Ask] = []
        self.notices: list[GateNotice] = []
        self.moves: list[Move] = []
        self.taken: set[int] = set()
        self.wanted: set[int] = set()
        self.per_tick = 0
        self.merges = 0
        self.builds = 0
        self.running = Counter(
            claim.role for claim in view.claims if claim.id not in self.claims.stalled
        )
        self.held: dict[str, str] = {}
        if (limit := host_limits(spec, view)) is not None:
            self.held["build"] = limit

    def survey(self, defaults: tuple[DefaultDue, ...], counts: dict[str, int]) -> Survey:
        unclaims = self.claims.unclaims()
        for item in self.ours:
            self._bind(item)
        for priority in (True, False):
            for lane in TICK_LANES:
                for item in self.ours:
                    if item.priority == priority:
                        self._try(lane, item)
        self._orphans()
        return Survey(
            "tick",
            True,
            actions=tuple(self.actions),
            moves=tuple(self.moves),
            unclaims=tuple(unclaims),
            archives=tuple(self.claims.archives(self.state.get)),
            escalations=tuple(self.asks),
            gate_notices=tuple(self.notices),
            defaults=defaults,
            joins=tuple(
                sorted(n for n in self.view.joining if n in self.state and n not in self.view.items)
            ),
            held=self.held,
            counts=counts,
        )

    # verdicts and heads

    def _pull(self, number: int) -> PullRequest | None:
        known = self.view.item(number)
        if known.pr is None or known.branch is None:
            return None
        return self.snapshot.pull_for(number, known.pr, known.branch)

    def _stage(self, number: int, head: str, checks: list[Check]) -> tuple[Stage, Check | None]:
        return stage(self.view.item(number), head, checks)

    def _bind(self, item: Item) -> None:
        """Move the item until its state matches its head's verdicts."""
        n, pull = item.number, self.pulls[item.number]
        if pull is None or self.claims.healthy(n) is not None:
            return
        moves = settle(self.spec, n, self.state[n], pull.head_sha, self.view.item(n))
        self.moves.extend(moves)
        if moves:
            self.state[n] = moves[-1].to_state

    # the lanes

    def _try(self, lane: Lane, item: Item) -> None:
        n = item.number
        if n in self.taken or item.paused:
            return
        if self.claims.healthy(n) is not None:
            self.wanted.add(n)
            return
        want = getattr(self, f"_{lane.name}")(item)
        if want is None or want.role not in self.roles:
            return
        self.wanted.add(n)
        if want.notice is not None:
            self.notices.append(want.notice)
            return
        if want.waits:
            return
        for cap in want.caps:
            if self._spent(n, cap, want):
                self.taken.add(n)
                self._ask_cap(item, cap, want)
                return
        if lane.name in self.held:
            return
        if not item.priority and (self._cooling(n, lane, want) or self._full(want)):
            return
        if lane.name == "merge":
            if self.merges >= self.spec.limits.dispatch.max_merges_per_tick:
                return
            self.merges += 1
        else:
            if self.per_tick >= self.spec.limits.dispatch.max_per_tick:
                return
            self.per_tick += 1
        if want.slots == "builder":
            self.builds += 1
        self.running[want.role] += 1
        self.taken.add(n)
        self.actions.append(
            Action(
                lane.name,
                want.role,
                n,
                self.state[n],
                sha=want.sha,
                check=want.check,
                priority=item.priority,
                replaces=want.replaces,
            )
        )

    def _merge(self, item: Item) -> _Want | None:
        pull = self.pulls[item.number]
        if self.state[item.number] != "ready-to-merge" or pull is None or pull.mergeable is False:
            return None
        ci = self._ci(pull)
        if ci != "green":
            return _Want("release", waits=True) if ci == "pending" else None
        gate = self.spec.autonomy.merge
        if gate.mode == "human":
            return _Want("release", waits=True)
        if gate.mode != "auto":
            decided = self.view.item(item.number).merge_gate
            if decided is None or decided.sha != pull.head_sha:
                notice = GateNotice("merge", item.number, pull.head_sha)
                return _Want("release", notice=notice)
            if decided.decision != "proceed":
                return _Want("release", waits=True)
        return _Want("release", pull.head_sha, caps=("merges_per_head",))

    def _test(self, item: Item) -> _Want | None:
        pull = self.pulls[item.number]
        if self.state[item.number] not in ("ready-for-test", "testing") or pull is None:
            return None
        if pull.mergeable is False:
            return None
        stage, check = self._stage(item.number, pull.head_sha, self.test_checks)
        if stage != "open" or check is None:
            return None
        return _Want(
            check.role,
            pull.head_sha,
            check.key,
            caps=("tests_per_head",),
            cooldown="tester",
            slots="role",
        )

    def _review(self, item: Item) -> _Want | None:
        pull = self.pulls[item.number]
        if self.state[item.number] != "in-review" or pull is None or pull.mergeable is False:
            return None
        stage, check = self._stage(item.number, pull.head_sha, self.review_checks)
        if stage != "open" or check is None:
            return None
        ci = self._ci(pull)
        if ci != "green":
            return _Want(check.role, waits=True) if ci == "pending" else None
        return _Want(
            check.role,
            pull.head_sha,
            check.key,
            caps=("reviews_per_head",),
            cooldown="reviewer",
            slots="role",
        )

    def _conflict(self, item: Item) -> _Want | None:
        pull = self.pulls[item.number]
        if self.state[item.number] not in WITH_PR or pull is None or pull.mergeable is not False:
            return None
        return _Want("builder", pull.head_sha, caps=("conflict_fixes",), slots="builder")

    def _rework(self, item: Item) -> _Want | None:
        if self.state[item.number] != "changes-requested":
            return None
        pull = self.pulls[item.number]
        sha = pull.head_sha if pull else None
        return _Want("builder", sha, caps=("review_rounds",), slots="builder")

    def _resume(self, item: Item) -> _Want | None:
        if self.state[item.number] != "building":
            return None
        pull = self.pulls[item.number]
        claim = self.view.claim(item.number)
        return _Want(
            "builder",
            pull.head_sha if pull else None,
            caps=("resumes",),
            replaces=claim.id if claim else None,
        )

    def _ci_fix(self, item: Item) -> _Want | None:
        pull = self.pulls[item.number]
        if self.state[item.number] not in WITH_PR or pull is None or self._ci(pull) != "failing":
            return None
        return _Want(
            "ci_medic",
            pull.head_sha,
            caps=("ci_fixes_per_head", "ci_fixes_per_item"),
            cooldown="ci_medic",
            slots="role",
        )

    def _build(self, item: Item) -> _Want | None:
        if self.state[item.number] != "ready":
            return None
        waiting = [n for n in depends_on(item.body) if not self._done(n)]
        return _Want("builder", waits=True) if waiting else _Want("builder", slots="builder")

    # what holds a lane back

    def _ci(self, pull: PullRequest) -> CiState:
        return ci(self.spec, pull)

    def _done(self, number: int) -> bool:
        """A dependency is done once merged, or when it isn't open with a factory label."""
        item = self.snapshot.item(number)
        return item is None or self.state.get(number, item.state or "") in DONE

    def _used(self, number: int, cap: str, want: _Want) -> int:
        _, per_head = CAPS[cap]
        lane = CAP_LANE[cap]
        return sum(
            1
            for d in self.view.item(number).dispatches
            if d.lane == lane
            and (not per_head or d.sha == want.sha)
            and (want.check is None or d.check == want.check)
        )

    def _limit(self, number: int, cap: str) -> int:
        allowed: int = getattr(self.spec.limits.attempts, cap)
        return allowed + self.view.item(number).allowances.get(cap, 0)

    def _spent(self, number: int, cap: str, want: _Want) -> bool:
        return self._used(number, cap, want) >= self._limit(number, cap)

    def _cooling(self, number: int, lane: Lane, want: _Want) -> bool:
        if want.cooldown is None:
            return False
        last = max(
            (d.at for d in self.view.item(number).dispatches if d.lane == lane.name),
            default=None,
        )
        wait = duration(getattr(self.spec.limits.cooldowns, want.cooldown))
        return last is not None and self.now - last < wait

    def _full(self, want: _Want) -> bool:
        if want.slots == "builder":
            building = sum(1 for state in self.state.values() if state == "building")
            return self.roles["builder"].max_concurrent - building - self.builds <= 0
        if want.slots == "role":
            return self.running[want.role] >= self.roles[want.role].max_concurrent
        return False

    # escalations

    def _ask_cap(self, item: Item, cap: str, want: _Want) -> None:
        if self.view.escalation(item.number) is not None:
            return
        label, per_head = CAPS[cap]
        limit = self._limit(item.number, cap)
        on = f" ({want.sha[:7]})" if per_head and want.sha else ""
        question = (
            f"{item.key} has had {limit} {label}{on}, the most `limits.attempts.{cap}` "
            "allows. Try once more, hold it, or drop it?"
        )
        ask = Ask(item.number, "cap", question, CAP_OPTIONS, "hold", CAP_LANE[cap], cap)
        self.asks.append(replace(ask, priority=item.priority))

    def _orphans(self) -> None:
        after = duration(self.spec.limits.stalls.orphan_after)
        for item in self.ours:
            n, state = item.number, self.state[item.number]
            if state not in OWNED or item.paused or n in self.wanted or n in self.taken:
                continue
            if self.view.escalation(n) is not None:
                continue
            touched = self.view.item(n).touched
            if touched is None or self.now - touched < after:
                continue
            question = (
                f"{item.key} has been `{state}` for {span(self.now - touched)} with no lane "
                "picking it up. Send it back to ready, hold it, or drop it?"
            )
            self.asks.append(
                Ask(n, "orphan", question, ORPHAN_OPTIONS, "hold", priority=item.priority)
            )
