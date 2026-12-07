"""The tracker model, and the GitHub adapter against the fake GitHub, as the
App: the snapshot and its calls, label swaps, signed comments and their
trailers, who added a state label (D4), merges, tags and releases."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ai_factory.clients.github import GitHub
from ai_factory.clients.http import HttpError
from ai_factory.clients.tokens import installation_token
from ai_factory.errors import AifError
from ai_factory.provision.github import control_marker
from ai_factory.runtime.tracker.github import GitHubTracker, StateConflict
from ai_factory.runtime.tracker.model import Check, Labels, closing_refs
from ai_factory.spec import FactorySpec, load

from fakes.github import FakeGitHub

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"
MONO = "acme/acme-monorepo"
FACTORY = "acme/acme-factory"
BOT = "acme-factory[bot]"
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def _spec() -> FactorySpec:
    spec = load(ACME).spec
    assert spec is not None
    return spec


@pytest.fixture
def fake() -> FakeGitHub:
    fake = FakeGitHub()
    for login in ("alice", "bob", "mallory"):
        fake.add_user(login)
    fake.add_org("acme", owners=("alice",))
    fake.add_repo(MONO)
    fake.add_repo(FACTORY)
    return fake


@pytest.fixture
def tracker(fake: FakeGitHub) -> GitHubTracker:
    app_id, key = fake.add_app("acme-factory", "acme")
    installation_id = fake.install(app_id, "acme", [MONO, FACTORY])
    token = installation_token(
        app_id, key, installation_id, [MONO, FACTORY], transport=fake.transport
    )
    github = GitHub(lambda: token.value, transport=fake.transport)
    spec = _spec()
    return GitHubTracker.of(spec, github, control_marker=control_marker(spec), now=lambda: NOW)


# the model


def test_labels_are_read_with_the_prefix() -> None:
    labels = Labels.read(
        [
            "bug",
            "Factory:Ready",
            "factory:building",
            "factory:priority",
            "role:builder",
            "other:ready",
        ],
        "factory:",
    )
    assert labels.states == ("ready", "building")
    assert labels.modifiers == {"priority"}
    assert labels.roles == ("builder",)
    assert labels.factory
    assert not Labels.read(["bug", "factory:unknown"], "factory:").factory


def test_checks_are_normalised() -> None:
    run = Check.of_run
    assert run({"name": "t", "status": "queued", "conclusion": None}).state == "pending"
    assert run({"name": "t", "status": "completed", "conclusion": "success"}).passed
    assert run({"name": "t", "status": "completed", "conclusion": "skipped"}).passed
    for failed in ("failure", "cancelled", "timed_out", "action_required", "stale"):
        assert run({"name": "t", "status": "completed", "conclusion": failed}).state == "failure"
    assert Check.of_status({"context": "d", "state": "error"}).state == "failure"
    assert Check.of_status({"context": "d", "state": "pending"}).state == "pending"


def test_closing_references() -> None:
    body = (
        "Fixes #3, closes acme/acme-monorepo#4.\n"
        "resolved: https://github.com/acme/acme-monorepo/issues/5\n"
        "Closes other/repo#6 and refs #7"
    )
    assert closing_refs(body, repo=MONO, tracker=MONO) == (3, 4, 5)
    assert closing_refs(body, repo=MONO, tracker="acme/tracker") == ()
    assert closing_refs("Closes acme/tracker#8 and #9", repo=MONO, tracker="acme/tracker") == (8,)
    assert closing_refs("Closes #2 and closes #2", repo=MONO, tracker=MONO) == (2,)


# the snapshot


def test_the_snapshot(fake: FakeGitHub, tracker: GitHubTracker) -> None:
    ready = fake.add_issue(
        MONO, "Add /healthz", labels=["factory:ready", "factory:priority"], by="alice"
    )
    fake.add_issue(MONO, "Not the factory's", labels=["bug"], by="mallory")
    drifted = fake.add_issue(
        MONO, "Two states", labels=["factory:ready", "factory:building"], by="bob"
    )
    control = fake.add_issue(MONO, "Acme: control", control_marker(_spec()) + "\n", by=BOT)
    head = "a" * 40
    pull = fake.add_pull(
        MONO, f"factory/{ready}-healthz", sha=head, body=f"Closes #{ready}", by=BOT
    )
    fake.add_check_run(MONO, head, "test")
    fake.add_status(MONO, head, "lint", "pending")

    snapshot = tracker.snapshot()
    assert snapshot.taken_at == NOW
    assert [item.number for item in snapshot.items] == [ready, drifted]
    item = snapshot.item(ready)
    assert item is not None
    assert (item.key, item.state, item.priority, item.author) == (
        f"#{ready}",
        "ready",
        True,
        "alice",
    )
    drift = snapshot.item(drifted)
    assert drift is not None
    assert (drift.state, drift.labels.states) == (None, ("ready", "building"))
    assert snapshot.control is not None
    assert snapshot.control.number == control
    assert snapshot.counts()["ready"] == 1

    [found] = snapshot.pulls
    assert (found.number, found.branch, found.head_sha, found.closes) == (
        pull,
        f"factory/{ready}-healthz",
        head,
        (ready,),
    )
    assert [(c.name, c.kind, c.state) for c in found.checks] == [
        ("test", "run", "success"),
        ("lint", "status", "pending"),
    ]
    assert found.green(["test"])
    assert not found.green(["test", "lint"])
    assert not found.green(["deploy"])
    assert snapshot.pull_for(ready, pull, f"factory/{ready}-healthz") == found
    assert snapshot.pull_for(ready, pull, "factory/other") is None
    assert snapshot.pull_for(drifted, pull, f"factory/{ready}-healthz") is None
    assert snapshot.pulls_closing(ready) == [found]


def test_a_quiet_snapshot_is_read_from_the_cache(fake: FakeGitHub, tracker: GitHubTracker) -> None:
    number = fake.add_issue(MONO, "item", labels=["factory:ready"], by="alice")
    fake.add_pull(MONO, "factory/1-item", sha="b" * 40, body=f"Closes #{number}")
    first = tracker.snapshot()
    fresh = tracker.github.cache.fresh
    assert fresh == 4  # issues, pulls, the head's check runs and statuses
    assert tracker.snapshot() == first
    assert (tracker.github.cache.fresh, tracker.github.cache.unchanged) == (fresh, 4)


# who labelled it (D4)


def test_an_item_joins_when_the_app_or_a_directing_human_labelled_it(
    fake: FakeGitHub, tracker: GitHubTracker
) -> None:
    humans = _spec().trust.directing_humans
    by_bob = fake.add_issue(MONO, "by bob", labels=["factory:ready"], by="bob")
    by_mallory = fake.add_issue(MONO, "by mallory", labels=["factory:ready"], by="mallory")
    relabelled = fake.add_issue(MONO, "relabelled", by="mallory")
    fake.label(MONO, relabelled, "factory:ready", by="mallory")
    fake.unlabel(MONO, relabelled, "factory:ready", by="alice")
    fake.label(MONO, relabelled, "factory:ready", by="alice")
    unlabelled = fake.add_issue(MONO, "only a modifier", labels=["factory:priority"], by="alice")
    by_app = fake.add_issue(MONO, "by the App", by="mallory")
    tracker.set_state(by_app, "ready")

    snapshot = tracker.snapshot()

    def joins(number: int) -> bool:
        item = snapshot.item(number)
        assert item is not None
        return tracker.joins(item, humans)

    assert joins(by_bob)
    assert not joins(by_mallory)
    assert joins(relabelled)
    assert not joins(unlabelled)
    assert joins(by_app)
    assert tracker.state_added_by(by_app, "ready") == BOT
    assert tracker.state_added_by(by_app, "building") is None


# labels


def test_set_state_swaps_the_label_in_one_call(fake: FakeGitHub, tracker: GitHubTracker) -> None:
    number = fake.add_issue(
        MONO, "item", labels=["bug", "factory:ready", "factory:priority"], by="alice"
    )
    before = len(fake.calls("PATCH"))
    item = tracker.set_state(number, "building", expect="ready")
    assert len(fake.calls("PATCH")) == before + 1
    assert item.state == "building"
    assert item.labels.names == ("bug", "factory:priority", "factory:building")
    events = fake.repos[MONO].events[number]
    assert [(e["event"], e["label"]["name"]) for e in events[-2:]] == [
        ("unlabeled", "factory:ready"),
        ("labeled", "factory:building"),
    ]
    with pytest.raises(StateConflict) as raised:
        tracker.set_state(number, "in-review", expect="ready")
    assert raised.value.found == "building"
    with pytest.raises(ValueError):
        tracker.set_state(number, "nowhere")
    drifted = fake.add_issue(MONO, "two", labels=["factory:ready", "factory:blocked"], by="alice")
    assert tracker.set_state(drifted, "ready").labels.states == ("ready",)


def test_roles_and_modifiers(fake: FakeGitHub, tracker: GitHubTracker) -> None:
    number = fake.add_issue(MONO, "item", labels=["factory:ready"], by="alice")
    assert tracker.set_role(number, "builder").labels.roles == ("builder",)
    assert tracker.set_role(number, "reviewer").labels.roles == ("reviewer",)
    assert tracker.set_role(number, None).labels.roles == ()
    tracker.set_modifier(number, "paused", True)
    item = tracker.item(number)
    assert item is not None
    assert item.paused
    tracker.set_modifier(number, "paused", False)
    tracker.set_modifier(number, "paused", False)
    item = tracker.item(number)
    assert item is not None
    assert not item.paused
    assert item.state == "ready"
    with pytest.raises(ValueError):
        tracker.set_modifier(number, "ready", True)


def test_items_that_are_not_issues(fake: FakeGitHub, tracker: GitHubTracker) -> None:
    pull = fake.add_pull(MONO, "factory/1-x", sha="c" * 40)
    assert tracker.item(pull) is None
    assert tracker.item(99) is None
    with pytest.raises(AifError):
        tracker.set_state(99, "ready")


# signed comments


def test_signed_comments_carry_a_trailer(fake: FakeGitHub, tracker: GitHubTracker) -> None:
    number = fake.add_issue(MONO, "item", labels=["factory:ready"], by="alice")
    fake.comment(
        MONO,
        number,
        '<!-- factory: {"v": 1, "factory": "acme", "event": "claim"} -->',
        by="mallory",
    )
    signed = tracker.comment(
        number,
        "Claimed for a build.",
        event="claim",
        signature="acme factory, foreman",
        fields={"item": number, "claim": "c1", "note": "a -- b -->"},
    )
    assert signed.trailer is not None
    assert signed.trailer.fields == {"item": number, "claim": "c1", "note": "a -- b -->"}
    assert "a -- b" not in signed.body.split("<!--")[1]
    [only] = tracker.signed_comments(number)
    assert only.id == signed.id
    assert only.trailer == signed.trailer
    assert only.body.startswith("Claimed for a build.\n\n— acme factory, foreman\n")


# the release train


def test_merge_tag_and_release(fake: FakeGitHub, tracker: GitHubTracker) -> None:
    item = fake.add_issue(MONO, "item", labels=["factory:ready-to-merge"], by="alice")
    head = "d" * 40
    pull = fake.add_pull(MONO, f"factory/{item}-x", sha=head, body=f"Closes #{item}", by=BOT)
    with pytest.raises(HttpError) as raised:
        tracker.merge(pull, sha="e" * 40)
    assert raised.value.status == 409
    sha = tracker.merge(pull, sha=head, title=f"Merge #{pull}")
    found = tracker.pull(pull)
    assert found is not None
    assert found.head_sha == head
    assert tracker.snapshot().pulls == ()
    closed = fake.repos[MONO].issues[item - 1]
    assert closed["state"] == "closed"

    tracker.tag("v0.1.0", sha)
    tracker.tag("v0.1.0", sha)
    with pytest.raises(AifError):
        tracker.tag("v0.1.0", "f" * 40)
    url = tracker.release("v0.1.0", name="v0.1.0", body=f"- #{item}")
    assert url.endswith("/releases/tag/v0.1.0")
    assert tracker.release("v0.1.0", name="again", body="") == url
