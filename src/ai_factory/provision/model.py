"""What a plan is made of: resources, the changes to them, and the plan.

A provider plans one `Change` per resource it owns, `no-op` included, in the
order it applies them. The plan shows them grouped, and counts them for its
summary and for `--detailed-exitcode`.
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal, get_args

ProviderName = Literal["github", "app", "databricks", "host", "omnigent", "brain"]
PROVIDERS: tuple[ProviderName, ...] = get_args(ProviderName)
"""Every provider, in the order `apply` runs them."""

Action = Literal["create", "update", "delete", "no-op", "later", "waiting"]

SYMBOLS: dict[Action, str] = {
    "create": "+",
    "update": "~",
    "delete": "-",
    "waiting": "!",
    "later": "·",
    "no-op": " ",
}


@dataclass(frozen=True)
class Resource:
    """A resource by its deterministic name: `github`, `repo`, `acme/acme-factory`."""

    provider: str
    kind: str
    name: str

    def __str__(self) -> str:
        return f"{self.kind} {self.name}"


@dataclass(frozen=True)
class Change:
    """One resource's change.

    A `waiting` change waits on a person, with the `request` to make of them
    and its `link`, or on another provider, named by `after`. A `later` change
    names the milestone that brings it. `data` is the provider's own, for its
    `apply`; it is never shown.
    """

    resource: Resource
    action: Action
    detail: str = ""
    request: str | None = None
    link: str | None = None
    after: str | None = None
    later: str | None = None
    data: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.action == "waiting" and (self.request is None) == (self.after is None):
            raise ValueError(f"{self.resource}: a wait needs a request or a provider, not both")
        if self.action != "waiting" and (self.request or self.link or self.after):
            raise ValueError(f"{self.resource}: only a wait has a request or a provider")
        if (self.action == "later") != (self.later is not None):
            raise ValueError(f"{self.resource}: a later change, and only one, names its milestone")

    @property
    def provider(self) -> str:
        return self.resource.provider

    @property
    def on_person(self) -> bool:
        """Waits on someone else."""
        return self.action == "waiting" and self.request is not None

    def acts(self, prune: bool) -> bool:
        """Whether `apply` makes this change: a create or update, or a delete
        with `--prune`."""
        return self.action in ("create", "update") or (self.action == "delete" and prune)

    def shown_detail(self) -> str:
        """The detail as the plan shows it, with why it waits or is later."""
        if self.action == "later":
            why = f"later ({self.later})"
        elif self.after is not None:
            why = f"waiting on {self.after}"
        else:
            return self.detail
        return f"{self.detail}; {why}" if self.detail else why

    def as_dict(self) -> dict[str, Any]:
        return {
            "provider": self.resource.provider,
            "kind": self.resource.kind,
            "name": self.resource.name,
            "action": self.action,
            "detail": self.detail,
            "request": self.request,
            "link": self.link,
            "after": self.after,
            "later": self.later,
        }


@dataclass(frozen=True)
class Plan:
    """A factory's changes, in apply order. Deletes are carried out only with `prune`."""

    factory: str
    changes: list[Change]
    prune: bool = False

    def actionable(self) -> list[Change]:
        """What `apply` would change: creates, updates, and deletes with `prune`."""
        return [c for c in self.changes if c.acts(self.prune)]

    @property
    def has_changes(self) -> bool:
        """For `--detailed-exitcode`: something to apply, or something waiting.
        Deletes without `prune` and later changes don't count."""
        return any(c.acts(self.prune) or c.action == "waiting" for c in self.changes)

    def summary(self) -> str:
        counts: Counter[str] = Counter()
        for change in self.changes:
            counts[_counted(change, self.prune)] += 1
        parts = [f"{counts[key]} {key}" for key in _summary_order(counts) if counts[key]]
        return f"{self.factory}: " + (", ".join(parts) if parts else "no changes")

    def lines(self) -> list[str]:
        """The summary, then each provider's changes, grouped."""
        rows = _rows(self.changes)
        out = [self.summary()]
        if not rows:
            return out
        kind_width = max(len(row.kind) for row in rows)
        name_width = max(len(row.name) for row in rows)
        out.append("")
        provider = None
        for row in rows:
            if row.provider != provider:
                provider = row.provider
                out.append(provider)
            line = (
                f"  {row.symbol} {row.kind:<{kind_width}}  {row.name:<{name_width}}  {row.detail}"
            )
            out.append(line.rstrip())
        return out

    def requests(self) -> list[Change]:
        """The changes that wait on someone else, in order."""
        return [c for c in self.changes if c.on_person]

    def as_dict(self) -> dict[str, Any]:
        return {
            "factory": self.factory,
            "summary": self.summary(),
            "has_changes": self.has_changes,
            "changes": [c.as_dict() for c in self.changes],
        }


@dataclass(frozen=True)
class _Row:
    provider: str
    symbol: str
    kind: str
    name: str
    detail: str


def _counted(change: Change, prune: bool) -> str:
    match change.action:
        case "create":
            return "to create"
        case "update":
            return "to update"
        case "delete":
            return "to delete" if prune else "to delete with --prune"
        case "waiting" if change.after is not None:
            return f"waiting on {change.after}"
        case "waiting":
            return "waiting on someone else"
        case "later":
            return f"later ({change.later})"
        case _:
            return ""


def _summary_order(counts: Counter[str]) -> list[str]:
    fixed = ["to create", "to update", "to delete", "to delete with --prune"]
    person = "waiting on someone else"
    waits = sorted(
        (key for key in counts if key.startswith("waiting on ") and key != person),
        key=lambda key: _order(key.removeprefix("waiting on ")),
    )
    later = sorted(key for key in counts if key.startswith("later ("))
    return [*fixed, person, *waits, *later]


def _order(provider: str) -> int:
    return PROVIDERS.index(provider) if provider in PROVIDERS else len(PROVIDERS)


def _rows(changes: list[Change]) -> list[_Row]:
    """The changes shown, no-ops left out. A run of the same provider, kind and
    action, waiting on the same, with no more than one detail among them, is
    one row: the first name, "and N more", and that detail."""
    runs: list[list[Change]] = []
    for change in changes:
        if change.action == "no-op":
            continue
        last = runs[-1] if runs else None
        if last and _key(last[0]) == _key(change) and len(_details([*last, change])) <= 1:
            last.append(change)
        else:
            runs.append([change])
    return [_row(run) for run in runs]


def _row(run: list[Change]) -> _Row:
    first = run[0]
    kind, detail = first.resource.kind, first.shown_detail()
    if len(run) > 1:
        details = _details(run)
        more = f"and {len(run) - 1} more"
        kind, detail = _plural(kind), f"{more}; {details[0]}" if details else more
    return _Row(first.provider, SYMBOLS[first.action], kind, first.resource.name, detail)


def _details(run: list[Change]) -> list[str]:
    return list(dict.fromkeys(detail for c in run if (detail := c.shown_detail())))


def _key(change: Change) -> tuple[str, str, str, str | None, str | None]:
    return (
        change.provider,
        change.resource.kind,
        change.action,
        change.after or change.request,
        change.later,
    )


def _plural(kind: str) -> str:
    return kind if kind.endswith("s") else f"{kind}s"
