"""What a survey reads from the tracker: the items, the PRs and their checks.

A `Snapshot` is one read, as the App, of the open issues with a factory label,
the open PRs on the monorepo, and each PR head's check runs and statuses
(m2-plan.md, D9). The survey is pure functions of it, so nothing here calls
GitHub.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from ai_factory.runtime.lifecycle import MODIFIERS, STATE_NAMES

CheckKind = Literal["run", "status"]
CheckState = Literal["pending", "success", "neutral", "failure"]
"""`neutral` passes, as a skipped or neutral check run does on GitHub."""

ROLE_PREFIX = "role:"

PASSING = frozenset({"success", "neutral"})
RUN_CONCLUSIONS: dict[str, CheckState] = {
    "success": "success",
    "neutral": "neutral",
    "skipped": "neutral",
}
STATUS_STATES: dict[str, CheckState] = {"pending": "pending", "success": "success"}

_REF = (
    r"(?:(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)/(?P<name>[A-Za-z0-9._-]+))?#(?P<number>\d+)"
    r"|https://github\.com/(?P<url_owner>[A-Za-z0-9-]+)/(?P<url_name>[A-Za-z0-9._-]+)"
    r"/issues/(?P<url_number>\d+)"
)
CLOSING = re.compile(
    rf"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s*:?\s+(?:{_REF})", re.IGNORECASE
)
"""GitHub's closing keywords and the references they take."""


@dataclass(frozen=True)
class Check:
    """A check run or a commit status on a PR's head."""

    name: str
    kind: CheckKind
    state: CheckState

    @property
    def passed(self) -> bool:
        return self.state in PASSING

    @classmethod
    def of_run(cls, run: dict[str, object]) -> "Check":
        """`pending` until it completes; then its conclusion: success, or
        neutral and skipped, which pass; anything else fails."""
        state: CheckState = "pending"
        if run.get("status") == "completed":
            state = RUN_CONCLUSIONS.get(str(run.get("conclusion")), "failure")
        return cls(str(run.get("name", "")), "run", state)

    @classmethod
    def of_status(cls, status: dict[str, object]) -> "Check":
        """`pending` or `success`; `failure` and `error` fail."""
        state = STATUS_STATES.get(str(status.get("state")), "failure")
        return cls(str(status.get("context", "")), "status", state)


@dataclass(frozen=True)
class Labels:
    """An issue's labels, read with the tracker's prefix."""

    names: tuple[str, ...]
    states: tuple[str, ...]
    """Every state label it has, without the prefix, in lifecycle order. More
    than one is drift, which the janitor repairs."""
    modifiers: frozenset[str]
    roles: tuple[str, ...]
    """The roles of its `role:<role>` labels: who holds the claim."""

    @classmethod
    def read(cls, names: Iterable[str], prefix: str) -> "Labels":
        names = tuple(names)
        lowered = prefix.casefold()
        ours = {
            name.casefold()[len(lowered) :] for name in names if name.casefold().startswith(lowered)
        }
        roles = tuple(
            name[len(ROLE_PREFIX) :] for name in names if name.casefold().startswith(ROLE_PREFIX)
        )
        return cls(
            names,
            tuple(state for state in STATE_NAMES if state in ours),
            frozenset(modifier for modifier in MODIFIERS if modifier in ours),
            roles,
        )

    @property
    def factory(self) -> bool:
        """It has a state label or a modifier."""
        return bool(self.states or self.modifiers)


@dataclass(frozen=True)
class Item:
    """An open issue with a factory label."""

    number: int
    title: str
    body: str
    labels: Labels
    author: str
    created_at: datetime
    updated_at: datetime
    url: str
    closed: bool = False
    reason: str = ""
    """Why it was closed: `completed` or `not_planned`."""

    @property
    def key(self) -> str:
        """The tracker's own key: `#42` on GitHub."""
        return f"#{self.number}"

    @property
    def state(self) -> str | None:
        """Its state, if it has exactly one state label."""
        return self.labels.states[0] if len(self.labels.states) == 1 else None

    @property
    def modifiers(self) -> frozenset[str]:
        return self.labels.modifiers

    @property
    def priority(self) -> bool:
        return "priority" in self.labels.modifiers

    @property
    def paused(self) -> bool:
        return "paused" in self.labels.modifiers


@dataclass(frozen=True)
class PullRequest:
    """An open PR on the monorepo, with its head's checks."""

    number: int
    title: str
    branch: str
    head_sha: str
    base: str
    author: str
    draft: bool
    body: str
    closes: tuple[int, ...]
    """The tracker's items its body closes."""
    labels: tuple[str, ...]
    checks: tuple[Check, ...]
    created_at: datetime
    updated_at: datetime
    url: str
    mergeable: bool | None = None
    """False when it conflicts with the base. None until read: GitHub lists PRs
    without it, and computes it in the background."""
    open: bool = True
    """False for a closed or merged PR, which only a read of one PR finds."""

    def check(self, name: str) -> Check | None:
        """The check of that name; a check run before a status of the same name."""
        return next((c for c in self.checks if c.name == name), None)

    def green(self, required: Iterable[str]) -> bool:
        """Every required check is on the head and has passed."""
        return all((c := self.check(name)) is not None and c.passed for name in required)


@dataclass(frozen=True)
class Snapshot:
    """One read of the tracker."""

    taken_at: datetime
    items: tuple[Item, ...]
    pulls: tuple[PullRequest, ...]
    control: Item | None = None
    """The control issue, if it is open; never one of `items`."""
    _items: dict[int, Item] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_items", {item.number: item for item in self.items})

    def item(self, number: int) -> Item | None:
        return self._items.get(number)

    def in_state(self, state: str) -> list[Item]:
        return [item for item in self.items if item.state == state]

    def counts(self) -> dict[str, int]:
        """Items per state, in lifecycle order, with every state."""
        counts = dict.fromkeys(STATE_NAMES, 0)
        for item in self.items:
            if item.state is not None:
                counts[item.state] += 1
        return counts

    def pull_for(self, item: int, number: int, branch: str) -> PullRequest | None:
        """The item's PR (D10): the open PR the ledger names, if it is still on
        the item's branch and its body closes the item."""
        for pull in self.pulls:
            if pull.number == number:
                return pull if pull.branch == branch and item in pull.closes else None
        return None

    def pulls_closing(self, item: int) -> list[PullRequest]:
        """The open PRs whose bodies close the item."""
        return [pull for pull in self.pulls if item in pull.closes]


def closing_refs(body: str, *, repo: str, tracker: str) -> tuple[int, ...]:
    """The items in `tracker` that a PR body in `repo` closes: `Closes #n` when
    they are one repo, `Closes owner/name#n` or the issue's URL either way."""
    found: list[int] = []
    for match in CLOSING.finditer(body or ""):
        if match["url_number"]:
            owner, name, number = match["url_owner"], match["url_name"], match["url_number"]
            target = f"{owner}/{name}"
        elif match["owner"]:
            target, number = f"{match['owner']}/{match['name']}", match["number"]
        else:
            target, number = repo, match["number"]
        if target.casefold() == tracker.casefold() and int(number) not in found:
            found.append(int(number))
    return tuple(found)
