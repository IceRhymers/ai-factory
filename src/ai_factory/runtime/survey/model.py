"""What a survey reads besides the snapshot, and what it returns.

The `View` is the store's and Omnigent's side: the kill, the host, the
credentials' last checks, and what the ledger knows of each item. The Brain
builds it; the survey only reads it, so the fixture tests can write one by hand.

A `Survey` is the answer. The Brain applies its writes (moves, releases,
archives, repairs, escalations) before it hands `actions` to the caller.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

Mode = Literal["tick", "intake", "clarify", "release", "janitor"]
KillMode = Literal["soft", "hard", "drain"]
Verdict = Literal["pass", "changes", "fail"]
Decision = Literal["proceed", "hold", "reject"]

# the view


@dataclass(frozen=True)
class Claim:
    """A live claim: one the ledger hasn't released."""

    id: str
    item: int
    lane: str
    role: str
    session: str | None
    claimed_at: datetime
    stopped_at: datetime | None = None
    """When its session stopped running, or was found gone; None while it runs."""


@dataclass(frozen=True)
class Dispatch:
    """A past dispatch on an item, from the ledger: what attempt caps count."""

    lane: str
    at: datetime
    sha: str | None = None
    check: str | None = None


@dataclass(frozen=True)
class Recorded:
    """A verdict the ledger holds for one check on one head."""

    check: str
    sha: str
    verdict: Verdict


@dataclass(frozen=True)
class GateDecision:
    """The owner's answer to a gate's notice. `decision` is None while the
    notice is out and unanswered."""

    decision: Decision | None
    sha: str | None = None
    """The merge gate: the head it was asked for."""
    items: tuple[int, ...] = ()
    """The prod gate: the release candidate's items."""


@dataclass(frozen=True)
class OpenEscalation:
    id: str
    item: int
    default: str
    deadline: datetime | None
    """None while its notice waits to be posted."""


@dataclass(frozen=True)
class ItemView:
    """What the ledger knows of one item."""

    pr: int | None = None
    """The PR its builder named in `factory_transition` (D10)."""
    branch: str | None = None
    """The item's branch."""
    state: str | None = None
    """The state the ledger last moved it to."""
    touched: datetime | None = None
    """The ledger's last event on it, by any lane or session."""
    dispatches: tuple[Dispatch, ...] = ()
    verdicts: tuple[Recorded, ...] = ()
    same_as: Mapping[str, str] = field(default_factory=dict)
    """Heads that only merged the base in cleanly, each to the head it carries
    the verdicts of."""
    changed_paths: tuple[str, ...] | None = None
    """The files the PR changes; None when not read, so every check applies."""
    merge_gate: GateDecision | None = None
    allowances: Mapping[str, int] = field(default_factory=dict)
    """Attempts the owner granted past a spent cap, by the cap's name."""


@dataclass(frozen=True)
class Session:
    """One of the factory's worker sessions, not yet archived."""

    id: str
    role: str
    item: int | None
    running: bool


@dataclass(frozen=True)
class Run:
    """A session one of the factory's automations ran, not yet archived."""

    id: str
    key: str
    """The automation's key: `tick`, `release`, `janitor`."""
    task: str
    """The scheduled task's id."""
    running: bool


@dataclass(frozen=True)
class Host:
    online: bool = True
    worktrees: int = 0
    free_disk_gb: float | None = None


@dataclass(frozen=True)
class ReleaseView:
    integrated: tuple[int, ...] = ()
    """Items the ledger last moved to `integrated`, open or closed: with
    `close_on: merge` the merge closes them, so the snapshot doesn't have them."""
    titles: Mapping[int, str] = field(default_factory=dict)
    """Each integrated item's merged PR title, for `semver`."""
    tags: tuple[str, ...] = ()
    """The monorepo's tags."""
    prod_gate: GateDecision | None = None


@dataclass(frozen=True)
class View:
    kill: KillMode | None = None
    kill_reason: str = ""
    host: Host = field(default_factory=Host)
    credentials: Mapping[str, bool] = field(default_factory=dict)
    """Whether each credential's last check passed, by kind: `github` and
    `inference`. One not checked yet doesn't stop anything."""
    items: Mapping[int, ItemView] = field(default_factory=dict)
    """The items the ledger knows."""
    joining: frozenset[int] = frozenset()
    """Items the ledger doesn't know whose state label the App or a directing
    human added, by their issue events (D4)."""
    claims: tuple[Claim, ...] = ()
    sessions: tuple[Session, ...] = ()
    runs: tuple[Run, ...] = ()
    """The automations' run sessions, by the task each session's label names."""
    caller: str | None = None
    """The session that asked for the survey: never archived by it."""
    escalations: tuple[OpenEscalation, ...] = ()
    release: ReleaseView = field(default_factory=ReleaseView)

    def item(self, number: int) -> ItemView:
        return self.items.get(number) or ItemView()

    def ours(self, number: int) -> bool:
        return number in self.items or number in self.joining

    def claim(self, item: int) -> Claim | None:
        return next((claim for claim in self.claims if claim.item == item), None)

    def escalation(self, item: int) -> OpenEscalation | None:
        return next((e for e in self.escalations if e.item == item), None)


# the answer


@dataclass(frozen=True)
class Action:
    """Work for the caller to start: one dispatch, or one release step."""

    lane: str
    role: str
    item: int | None
    state: str | None
    """The state the item must still be in when it is dispatched."""
    sha: str | None = None
    """The PR head it is for."""
    check: str | None = None
    """The check it runs, in the test and review lanes."""
    priority: bool = False
    replaces: str | None = None
    """The stalled claim a resume takes over."""
    items: tuple[int, ...] = ()
    """A release step's items."""
    version: str | None = None
    """A release step's version; the tag is `v<version>`."""


@dataclass(frozen=True)
class Option:
    key: str
    label: str
    effect: str
    """`resume`, a target state, `drop` or `hold`."""


@dataclass(frozen=True)
class Ask:
    """An escalation the survey opens: a spent cap or an orphan."""

    item: int
    kind: Literal["cap", "orphan"]
    question: str
    options: tuple[Option, ...]
    default: str
    lane: str | None = None
    cap: str | None = None
    priority: bool = False


@dataclass(frozen=True)
class Move:
    item: int
    from_state: str
    to_state: str
    reason: str


@dataclass(frozen=True)
class Unclaim:
    claim: str
    item: int
    reason: str


@dataclass(frozen=True)
class Archive:
    session: str
    item: int | None
    delete_worktree: bool
    """False when the resume lane reuses the worktree."""
    run_origin: str | None = None
    """An automation run's task id; None for a worker's session."""


@dataclass(frozen=True)
class Repair:
    """Labels to change on an item."""

    item: int
    add: tuple[str, ...]
    remove: tuple[str, ...]
    reason: str


@dataclass(frozen=True)
class GateNotice:
    gate: Literal["merge", "prod"]
    item: int | None = None
    sha: str | None = None
    items: tuple[int, ...] = ()


@dataclass(frozen=True)
class DefaultDue:
    """An open escalation whose deadline has passed: its default applies."""

    escalation: str
    item: int
    option: str


@dataclass(frozen=True)
class Survey:
    mode: Mode
    go: bool
    reason: str = ""
    actions: tuple[Action, ...] = ()
    moves: tuple[Move, ...] = ()
    unclaims: tuple[Unclaim, ...] = ()
    archives: tuple[Archive, ...] = ()
    escalations: tuple[Ask, ...] = ()
    gate_notices: tuple[GateNotice, ...] = ()
    defaults: tuple[DefaultDue, ...] = ()
    repairs: tuple[Repair, ...] = ()
    joins: tuple[int, ...] = ()
    """Items that join the factory with this survey (D4)."""
    held: Mapping[str, str] = field(default_factory=dict)
    """Lanes that picked nothing for a reason of the factory's, with the reason."""
    counts: Mapping[str, int] = field(default_factory=dict)
    """Items per state."""
