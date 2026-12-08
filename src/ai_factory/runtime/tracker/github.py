"""The tracker on GitHub, as the App: a snapshot in a few paged calls, label
swaps, signed comments, and the PR, merge, tag and release calls the release
train makes.

The `GitHub` client it is given acts as the App, with an installation token,
so the labels, comments and merges are the App's bot's, `<slug>[bot]`. The
survey's reads are conditional, so a snapshot of a quiet factory costs little
of the rate limit (m2-plan.md, D9).
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ai_factory.clients.github import GitHub, Json
from ai_factory.errors import AifError
from ai_factory.runtime import trailer
from ai_factory.runtime.lifecycle import MODIFIERS, STATE_NAMES
from ai_factory.runtime.tracker.model import (
    ROLE_PREFIX,
    Check,
    Item,
    Labels,
    PullRequest,
    Snapshot,
    closing_refs,
)
from ai_factory.spec.model import FactorySpec


class StateConflict(AifError):
    """The item wasn't in the state the caller expected."""

    def __init__(self, number: int, expected: str, found: str | None) -> None:
        super().__init__(f"#{number} is {found or 'in no state'}, not {expected}")
        self.number = number
        self.expected = expected
        self.found = found


@dataclass(frozen=True)
class Signed:
    """A comment the App posted, with its trailer if it has one."""

    id: int
    body: str
    trailer: trailer.Trailer | None
    created_at: datetime
    url: str


@dataclass(frozen=True)
class Said:
    """A comment by anyone; `trailer` only on the App's own."""

    id: int
    login: str
    body: str
    trailer: trailer.Trailer | None
    created_at: datetime


class GitHubTracker:
    def __init__(
        self,
        github: GitHub,
        *,
        factory: str,
        tracker: str,
        monorepo: str,
        prefix: str,
        slug: str,
        control_marker: str | None = None,
        merge_method: str = "squash",
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self.github = github
        self.factory = factory
        self.tracker = tracker
        """The repo items live in."""
        self.monorepo = monorepo
        """The repo PRs are on."""
        self.prefix = prefix
        self.bot = f"{slug.lower()}[bot]"
        """The App's bot's login: whose labels and comments are the factory's."""
        self.control_marker = control_marker
        self.merge_method = merge_method
        self._now = now

    @classmethod
    def of(
        cls,
        spec: FactorySpec,
        github: GitHub,
        *,
        control_marker: str | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> "GitHubTracker":
        return cls(
            github,
            factory=spec.factory.name,
            tracker=spec.tracker.repo,
            monorepo=spec.repos.monorepo.name,
            prefix=spec.tracker.label_prefix,
            slug=spec.identity.github.app,
            control_marker=control_marker,
            merge_method=spec.pipeline.pr.merge_method,
            now=now,
        )

    # the snapshot

    def snapshot(self) -> Snapshot:
        """The open issues with a factory label, the open PRs on the monorepo,
        and each PR head's check runs and statuses."""
        taken_at = self._now()
        items, control = [], None
        for issue in self.github.open_issues(self.tracker):
            if "pull_request" in issue:
                continue
            if self._is_control(issue):
                control = self._item(issue)
                continue
            item = self._item(issue)
            if item.labels.factory:
                items.append(item)
        pulls = [self._pull(pull) for pull in self.github.open_pulls(self.monorepo)]
        return Snapshot(taken_at, tuple(items), tuple(pulls), control)

    def item(self, number: int) -> Item | None:
        """An issue, read fresh; None for a PR or one that doesn't exist."""
        issue = self.github.issue(self.tracker, number)
        if issue is None or "pull_request" in issue:
            return None
        return self._item(issue)

    def pull(self, number: int) -> PullRequest | None:
        """A PR on the monorepo, read fresh, with its head's checks."""
        pull = self.github.pull(self.monorepo, number)
        return None if pull is None else self._pull(pull)

    # who labelled it (D4)

    def state_added_by(self, number: int, state: str) -> str | None:
        """Who last added the item's `state` label, by its issue events."""
        name = (self.prefix + state).casefold()
        actor = None
        for event in self.github.issue_events(self.tracker, number):
            label = event.get("label") or {}
            if event.get("event") == "labeled" and str(label.get("name", "")).casefold() == name:
                actor = str((event.get("actor") or {}).get("login", "")) or None
        return actor

    def joins(self, item: Item, directing_humans: Iterable[str]) -> bool:
        """An item the ledger doesn't know joins the factory only when its state
        label was added by the App or a directing human."""
        if item.state is None:
            return False
        trusted = {self.bot, *(login.casefold() for login in directing_humans)}
        added_by = self.state_added_by(item.number, item.state)
        return added_by is not None and added_by.casefold() in trusted

    # labels

    def set_state(self, number: int, to: str, *, expect: str | None = None) -> Item:
        """Swap the item's state label for `to` in one call, so it never has
        two. With `expect`, only from that state: otherwise StateConflict."""
        if to not in STATE_NAMES:
            raise ValueError(f"no state {to}")
        current = self._fresh(number)
        if expect is not None and current.state != expect:
            raise StateConflict(number, expect, current.state)
        states = {(self.prefix + name).casefold() for name in STATE_NAMES}
        kept = [name for name in current.labels.names if name.casefold() not in states]
        return self._relabel(number, [*kept, self.prefix + to], current)

    def set_role(self, number: int, role: str | None) -> Item:
        """`role:<role>` for who holds the claim, in place of any other; None
        takes it off."""
        current = self._fresh(number)
        kept = [n for n in current.labels.names if not n.casefold().startswith(ROLE_PREFIX)]
        return self._relabel(number, kept + ([ROLE_PREFIX + role] if role else []), current)

    def relabel(self, number: int, add: Sequence[str] = (), remove: Sequence[str] = ()) -> Item:
        """Add and take off labels in one call; the others stay."""
        current = self._fresh(number)
        gone = {name.casefold() for name in [*remove, *add]}
        kept = [name for name in current.labels.names if name.casefold() not in gone]
        return self._relabel(number, [*kept, *add], current)

    def set_modifier(self, number: int, modifier: str, on: bool) -> None:
        if modifier not in MODIFIERS:
            raise ValueError(f"no modifier {modifier}")
        if on:
            self.github.add_labels(self.tracker, number, [self.prefix + modifier])
        else:
            self.github.remove_label(self.tracker, number, self.prefix + modifier)

    # issues

    def create(self, title: str, body: str, labels: Sequence[str]) -> Item:
        """A new issue, as the App, with its labels."""
        return self._item(
            self.github.create_issue(self.tracker, title=title, body=body, labels=labels)
        )

    def edit(self, number: int, *, body: str) -> Item:
        return self._item(self.github.update_issue(self.tracker, number, {"body": body}))

    def close(self, number: int, reason: str = "completed") -> Item:
        """Close the issue, `completed` or `not_planned`."""
        fields = {"state": "closed", "state_reason": reason}
        return self._item(self.github.update_issue(self.tracker, number, fields))

    def issues(self) -> list[Item]:
        """Every issue, open or closed, but PRs and the control issue. The
        state of each is in `closed` and `reason`."""
        return [
            self._item(issue)
            for issue in self.github.issues(self.tracker, state="all")
            if not self._is_control(issue)
        ]

    # signed comments

    def comment(
        self,
        number: int,
        text: str,
        *,
        event: str,
        signature: str | None = None,
        fields: Mapping[str, Any] | None = None,
    ) -> Signed:
        """Post a signed comment, with its trailer, on an item."""
        body = trailer.render(
            text,
            signature=signature or f"{self.factory} factory",
            factory=self.factory,
            event=event,
            fields=fields,
        )
        return self._signed(self.github.create_comment(self.tracker, number, body))

    def signed_comments(self, number: int) -> list[Signed]:
        """The App's comments on an item, oldest first: only its bot's, so no
        one else's trailer counts."""
        return [
            self._signed(comment)
            for comment in self.github.comments(self.tracker, number)
            if str((comment.get("user") or {}).get("login", "")).casefold() == self.bot
        ]

    def comments(self, number: int, since: datetime | None = None) -> list[Said]:
        """An item's comments by anyone, oldest first: all, or those updated
        since a time. Only the bot's carry a trailer, so no one else's counts."""
        out = []
        for comment in self.github.comments(self.tracker, number, since=since):
            login = str((comment.get("user") or {}).get("login", ""))
            signed = self._signed(comment)
            said = signed.trailer if login.casefold() == self.bot else None
            out.append(Said(signed.id, login, signed.body, said, signed.created_at))
        return out

    # the release train

    def merge(self, number: int, *, sha: str, title: str | None = None) -> str:
        """Merge the PR if its head is still `sha`; returns the merge commit."""
        merged = self.github.merge_pull(
            self.monorepo, number, sha=sha, method=self.merge_method, title=title
        )
        return str(merged["sha"])

    def tag(self, name: str, sha: str) -> None:
        """Tag a commit on the monorepo; one already there on it is fine."""
        found = self.github.tag(self.monorepo, name)
        if found is None:
            self.github.create_tag(self.monorepo, name, sha)
        elif found.get("object", {}).get("sha") != sha:
            raise AifError(f"tag {name} is already on another commit", "check the release train")

    def release(self, tag: str, *, name: str, body: str) -> str:
        """A release of the tag, made once; returns its URL."""
        found = self.github.release(self.monorepo, tag)
        if found is None:
            found = self.github.create_release(self.monorepo, tag, name=name, body=body)
        return str(found.get("html_url", ""))

    # reading

    def _fresh(self, number: int) -> Item:
        item = self.item(number)
        if item is None:
            raise AifError(f"#{number} isn't an issue in {self.tracker}")
        return item

    def _relabel(self, number: int, names: Sequence[str], current: Item) -> Item:
        """Set the labels, unless they are already the item's."""
        if sorted(n.casefold() for n in names) == sorted(
            n.casefold() for n in current.labels.names
        ):
            return current
        issue = self.github.update_issue(self.tracker, number, {"labels": list(names)})
        return self._item(issue)

    def _is_control(self, issue: Json) -> bool:
        return bool(self.control_marker) and str(self.control_marker) in str(
            issue.get("body") or ""
        )

    def _item(self, issue: Json) -> Item:
        return Item(
            number=int(issue["number"]),
            title=str(issue.get("title") or ""),
            body=str(issue.get("body") or ""),
            labels=Labels.read(_names(issue), self.prefix),
            author=_login(issue),
            created_at=_time(issue.get("created_at")),
            updated_at=_time(issue.get("updated_at")),
            url=str(issue.get("html_url") or ""),
            closed=issue.get("state") == "closed",
            reason=str(issue.get("state_reason") or ""),
        )

    def _pull(self, pull: Json) -> PullRequest:
        head = pull.get("head") or {}
        sha = str(head.get("sha") or "")
        checks: list[Check] = []
        if sha:
            checks += [Check.of_run(run) for run in self.github.check_runs(self.monorepo, sha)]
            checks += [Check.of_status(s) for s in self.github.statuses(self.monorepo, sha)]
        body = str(pull.get("body") or "")
        return PullRequest(
            number=int(pull["number"]),
            title=str(pull.get("title") or ""),
            branch=str(head.get("ref") or ""),
            head_sha=sha,
            base=str((pull.get("base") or {}).get("ref") or ""),
            author=_login(pull),
            draft=bool(pull.get("draft")),
            body=body,
            closes=closing_refs(body, repo=self.monorepo, tracker=self.tracker),
            labels=tuple(_names(pull)),
            checks=tuple(checks),
            created_at=_time(pull.get("created_at")),
            updated_at=_time(pull.get("updated_at")),
            url=str(pull.get("html_url") or ""),
            mergeable=mergeable if isinstance(mergeable := pull.get("mergeable"), bool) else None,
            open=pull.get("state", "open") == "open",
        )

    def _signed(self, comment: Json) -> Signed:
        body = str(comment.get("body") or "")
        return Signed(
            int(comment["id"]),
            body,
            trailer.parse(body),
            _time(comment.get("created_at")),
            str(comment.get("html_url") or ""),
        )


def _names(issue: Json) -> list[str]:
    return [str(label.get("name", "")) for label in issue.get("labels") or []]


def _login(issue: Json) -> str:
    return str((issue.get("user") or {}).get("login", ""))


def _time(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        return datetime.fromtimestamp(0, UTC)
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
