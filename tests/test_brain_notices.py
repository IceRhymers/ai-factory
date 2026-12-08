"""Notices and the owner's answers (m2-plan.md, T5): the survey's questions
and gates handed out as `notices[]`, the Inbox poll's sightings and presses,
the defaults at their deadlines and `/answer` comments, against the fake
Omnigent and GitHub. The foreman posts each notice as it is handed out."""

import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from ai_factory.brain.notices import match_option, parse_answer
from ai_factory.brain.view import prod_gate
from ai_factory.clients.omnigent import inbox_topic
from ai_factory.runtime.survey.model import GateDecision, GateNotice

from fakes.world import LEAN, MONO, NEW, SHA, World, acme
from fakes.world import world as make_world

APPROVE = {"autonomy": {"merge": {"mode": "approve", "deadline": "4h"}}}
VETO = {"autonomy": {"merge": {"mode": "veto", "deadline": "1h"}}}
PROD = {
    "release": {"environments": []},
    "autonomy": {"prod": {"mode": "approve", "deadline": "12h"}},
}


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with make_world(tmp_path, acme(LEAN)) as made:
        yield made


@pytest.fixture
def approve(tmp_path: Path) -> Iterator[World]:
    with make_world(tmp_path, acme(LEAN, APPROVE)) as made:
        yield made


def rows(world: World, event: str) -> list[dict[str, Any]]:
    return [row for row in world.brain.store.ledger() if row["event"] == event]


def tick(world: World) -> dict[str, Any]:
    return world.call("factory_survey", world.session("foreman"), mode="tick")


def post(world: World, found: Mapping[str, Any]) -> list[str]:
    """The foreman posts the notices the tick handed out; the poll sees them."""
    foreman = world.session("foreman")
    posted = [world.omnigent.post_inbox(foreman, **notice) for notice in found["notices"]]
    world.brain.notices.poll()
    return posted


def press(world: World, item_id: str, action: int, feedback: str | None = None) -> None:
    world.omnigent.press(item_id, action, feedback)
    world.brain.notices.poll()


def inbox(world: World, item_id: str) -> dict[str, Any]:
    return next(i for i in world.omnigent.state.inbox if i["id"] == item_id)


def orphaned(world: World, *titles: str) -> tuple[list[int], dict[str, Any]]:
    """Items `ready-for-test` with no PR, which no lane picks up: the tick
    after `stalls.orphan_after` asks about each."""
    numbers = [world.issue(title, "ready-for-test") for title in titles or ("Add a greeting",)]
    tick(world)
    world.clock.advance(hours=7)
    return numbers, tick(world)


def ready_to_merge(world: World) -> tuple[int, int]:
    """An item past its review and test, its PR green: its number and the PR's."""
    n, pr = world.built()
    verdict = {"item": n, "sha": SHA[:7], "summary": "Fine.", "verdict": "pass"}
    world.call("factory_verdict", world.dispatch(n, "review"), **verdict, check="review")
    world.call("factory_verdict", world.dispatch(n, "test"), **verdict, check="test")
    assert world.state(n) == ["factory:ready-to-merge"]
    return n, pr


def lanes(found: Mapping[str, Any]) -> list[tuple[str, str, str | None]]:
    return [(a["lane"], a["item"], a["sha"]) for a in found["actions"]]


# escalations by notice


def test_an_orphan_is_asked_about_in_the_inbox(world: World) -> None:
    [n], found = orphaned(world)
    assert world.state(n) == ["factory:blocked"]
    [escalation] = world.brain.store.open_escalations(n)
    assert (escalation["route"], escalation["deadline"]) == ("notice", None)
    said = world.comments(n)[-1]
    assert "**Question for the owner:** #1 has been `ready-for-test` for 7 hours" in said
    assert "Default `hold` 12h after it reaches the Inbox." in said
    [notice] = found["notices"]
    display = world.spec.factory.display_name
    assert notice["title"].startswith(f"{display}: #1 has been `ready-for-test` for 7 hours")
    assert notice["kind"] == "followup"
    assert notice["topic"].startswith("acme:ntc")
    assert notice["links"] == [
        {"type": "url", "ref": f"https://github.com/{MONO}/issues/1", "label": "#1"}
    ]
    assert [a["label"] for a in notice["actions"]] == ["Back to ready", "Hold it", "Drop it"]
    assert notice["actions"][0]["prompt"] == (
        "Recorded: Back to ready. The factory applies it: "
        "nothing needs sending, and you can close this window."
    )
    assert "- **Back to ready** (`ready`): move it to `ready`" in notice["body_md"]
    assert "If no one answers, **Hold it** applies at about" in notice["body_md"]
    assert "`/answer <option>`" in notice["body_md"]
    assert "expires_at" in notice
    survey = rows(world, "survey")[-1]
    assert survey["detail"]["applied"]["escalations"] == 1
    assert survey["detail"]["notices"] == [notice["topic"]]

    [item_id] = post(world, found)
    [posted] = rows(world, "posted")
    assert posted["detail"]["inbox_item"] == item_id
    [escalation] = world.brain.store.open_escalations(n)
    assert escalation["deadline"] is not None
    assert tick(world)["notices"] == []
    press(world, item_id, 0, "It has a PR now.")
    assert world.state(n) == ["factory:ready"]
    answer = rows(world, "answer")[-1]
    assert answer["detail"]["by"] == "inbox"
    assert answer["detail"]["note"] == "It has a PR now."
    assert "Answered `ready` (Back to ready) in the Inbox" in world.comments(n)[-1]
    assert world.brain.store.open_escalations(n) == []
    world.brain.notices.poll()
    assert len(rows(world, "answer")) == 1


def test_a_repeat_after_its_post_expired_is_the_one_read(world: World) -> None:
    [n], found = orphaned(world)
    [notice] = found["notices"]
    foreman = world.session("foreman")
    old = world.omnigent.post_inbox(foreman, **{**notice, "expires_at": int(time.time()) - 1})
    new = world.omnigent.post_inbox(foreman, **notice)
    assert new != old
    assert inbox(world, new)["topic"] == notice["topic"].replace("_", "-")
    world.brain.notices.poll()
    [posted] = rows(world, "posted")
    assert posted["detail"]["inbox_item"] == new
    press(world, new, 0)
    assert world.state(n) == ["factory:ready"]
    world.brain.notices.poll()
    closed = inbox(world, old)
    assert (closed["resolution"], closed["resolution_action"]) == ("action_taken", 0)


def test_the_default_applies_at_the_deadline(world: World) -> None:
    [n], found = orphaned(world)
    [item_id] = post(world, found)
    [escalation] = world.brain.store.open_escalations(n)
    world.clock.advance(hours=11)
    assert tick(world)["applied_defaults"] == []
    world.clock.advance(hours=2)
    found = tick(world)
    assert found["applied_defaults"] == [
        {"item": "#1", "escalation": escalation["id"], "option": "hold"}
    ]
    assert (world.brain.store.escalation(escalation["id"]) or {})["status"] == "answered"
    assert world.state(n) == ["factory:blocked"]
    assert "by default, at the deadline" in world.comments(n)[-1]
    assert rows(world, "survey")[-1]["detail"]["applied_defaults"] == found["applied_defaults"]
    world.brain.notices.poll()
    closed = inbox(world, item_id)
    assert (closed["resolution"], closed["resolution_action"]) == ("action_taken", 1)


def test_a_notice_waits_for_the_poll_to_start_its_deadline(world: World) -> None:
    [n], found = orphaned(world)
    world.clock.advance(hours=13)
    again = tick(world)
    assert again["applied_defaults"] == []
    assert [p["topic"] for p in again["notices"]] == [p["topic"] for p in found["notices"]]
    assert world.state(n) == ["factory:blocked"]


def test_answering_by_comment(world: World) -> None:
    [n], found = orphaned(world)
    [item_id] = post(world, found)
    world.github.comment(MONO, n, "/answer drop", by="carol")
    tick(world)
    assert rows(world, "ignored") == []
    assert world.state(n) == ["factory:blocked"]
    world.github.comment(MONO, n, "/answer maybe", by="alice")
    tick(world)
    [ignored] = rows(world, "ignored")
    assert ignored["detail"]["reason"] == "no such option"
    said = world.comments(n)[-1]
    assert "Couldn't apply `/answer maybe`: the options are `ready`, `hold`, `drop`." in said
    world.github.comment(MONO, n, "It has a PR now.\n/answer `Back to ready`.", by="Alice")
    tick(world)
    assert world.state(n) == ["factory:ready"]
    answer = rows(world, "answer")[-1]
    assert answer["detail"]["by"] == "comment:Alice"
    assert answer["detail"]["note"] == "It has a PR now."
    assert isinstance(answer["detail"]["comment"], int)
    assert "by @Alice's comment" in world.comments(n)[-1]
    world.brain.notices.poll()
    closed = inbox(world, item_id)
    assert (closed["resolution"], closed["resolution_action"]) == ("action_taken", 0)
    tick(world)
    assert len(rows(world, "answer")) == 1 and len(rows(world, "ignored")) == 1


def test_comments_count_only_while_answer_by_comment_is_on(tmp_path: Path) -> None:
    with make_world(tmp_path, acme(LEAN, {"escalation": {"answer_by_comment": False}})) as world:
        [n], found = orphaned(world)
        assert "/answer" not in world.comments(n)[-1]
        assert "/answer" not in found["notices"][0]["body_md"]
        world.github.comment(MONO, n, "/answer ready", by="alice")
        tick(world)
        assert world.state(n) == ["factory:blocked"]


def test_a_press_while_killed_waits_for_the_unkill(world: World) -> None:
    [n], found = orphaned(world)
    [item_id] = post(world, found)
    world.brain.store.set_kill("soft", "a look", "cli")
    press(world, item_id, 0)
    assert world.state(n) == ["factory:blocked"]
    assert tick(world)["go"] is False
    assert world.state(n) == ["factory:blocked"]
    world.brain.store.clear_kill("cli")
    tick(world)
    assert world.state(n) == ["factory:ready"]
    assert rows(world, "answer")[-1]["detail"]["by"] == "inbox"


def test_notices_wait_their_turn(tmp_path: Path) -> None:
    with make_world(tmp_path, acme(LEAN, {"escalation": {"max_open": 1}})) as world:
        [a, b], found = orphaned(world, "One", "Two")
        assert world.state(a) == world.state(b) == ["factory:blocked"]
        [first] = found["notices"]
        assert f": #{a} has been" in first["title"]
        assert [n["topic"] for n in tick(world)["notices"]] == [first["topic"]]
        [item_id] = post(world, {"notices": [first]})
        assert tick(world)["notices"] == []
        press(world, item_id, 1)
        [second] = tick(world)["notices"]
        assert f": #{b} has been" in second["title"]


def test_a_comment_answers_a_workers_pending_ask(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    options = [
        {"key": "keep", "label": "Keep the old name", "effect": "resume"},
        {"key": "drop", "label": "Drop it", "effect": "drop"},
    ]
    world.call(
        "factory_escalate", builder, item=n, question="Rename it?", options=options, default="keep"
    )
    world.omnigent.ask(builder, {"Rename it?": ["Keep the old name", "Drop it"]})
    world.github.comment(MONO, n, "/answer keep", by="bob")
    found = tick(world)
    assert found["notices"] == []
    assert world.state(n) == ["factory:building"]
    [(session, _, content)] = world.omnigent.answers
    assert (session, content) == (builder, {"Rename it?": "Keep the old name"})
    assert world.brain.store.live_claim(n) is not None


def test_an_answer_before_the_question_is_ignored(world: World) -> None:
    n = world.issue("Add a greeting", "ready-for-test")
    tick(world)
    world.github.comment(MONO, n, "/answer ready", by="alice")
    world.clock.advance(hours=7)
    tick(world)
    tick(world)
    assert world.state(n) == ["factory:blocked"]
    [ignored] = rows(world, "ignored")
    assert ignored["detail"]["reason"] == "no open question"


def test_a_retry_grants_one_attempt_more(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    tick(world)
    store = world.brain.store
    store.record("escalate", item=n, detail={"cap": "resumes", "escalation": "esc_1"})
    store.record("answer", item=n, detail={"escalation": "esc_1", "option": "retry"})
    store.record("answer", item=n, detail={"escalation": "esc_1", "option": "retry"})
    store.record("escalate", item=n, detail={"cap": "review_rounds", "escalation": "esc_2"})
    store.record("answer", item=n, detail={"escalation": "esc_2", "option": "hold"})
    assert world.brain.work.known(n).allowances == {"resumes": 2}


# the merge gate


def test_the_merge_gate_asks_and_proceed_merges(approve: World) -> None:
    world = approve
    n, pr = ready_to_merge(world)
    found = tick(world)
    assert lanes(found) == []
    [notice] = found["notices"]
    display = world.spec.factory.display_name
    assert notice["title"] == f"{display}: Merge PR #{pr} for #{n} (3f9c2b1)?"
    assert [link["label"] for link in notice["links"]] == [f"#{n}", f"PR #{pr}"]
    assert [a["label"] for a in notice["actions"]] == ["Proceed", "Hold", "Reject"]
    assert "- **Proceed**: the release agent merges the PR" in notice["body_md"]
    assert "**Hold** applies at about" in notice["body_md"]
    said = world.comments(n)[-1]
    assert f"**Merge gate:** Merge PR #{pr} for #{n} (3f9c2b1)?" in said
    assert "Default `hold` 4h after it reaches the Inbox." in said
    [row] = rows(world, "notice")
    assert (row["sha"], row["detail"]["gate"], row["detail"]["default"]) == (SHA, "merge", "hold")
    assert tick(world)["notices"][0]["topic"] == notice["topic"]
    assert len(rows(world, "notice")) == 1

    [item_id] = post(world, found)
    assert lanes(tick(world)) == []
    press(world, item_id, 0)
    answer = rows(world, "answer")[-1]
    assert (answer["detail"]["option"], answer["detail"]["by"]) == ("proceed", "inbox")
    said = world.comments(n)[-1]
    assert f"Merge gate: `proceed` in the Inbox: the release agent merges PR #{pr}." in said
    assert lanes(tick(world)) == [("merge", f"#{n}", SHA)]


def test_a_merge_gate_held_by_default_reminds_once(approve: World) -> None:
    world = approve
    n, pr = ready_to_merge(world)
    [first] = post(world, tick(world))
    world.clock.advance(hours=5)
    found = tick(world)
    gate = rows(world, "notice")[0]["detail"]["notice"]
    assert found["applied_defaults"] == [{"item": f"#{n}", "notice": gate, "option": "hold"}]
    assert lanes(found) == []
    [reminder] = found["notices"]
    assert reminder["title"].endswith(f"Reminder: Merge PR #{pr} for #{n} (3f9c2b1)?")
    assert "expires_at" not in reminder
    assert "There's no deadline" in reminder["body_md"]
    [item_id] = post(world, found)
    world.brain.notices.poll()
    closed = inbox(world, first)
    assert (closed["resolution"], closed["resolution_action"]) == ("action_taken", 1)
    world.clock.advance(hours=18)
    assert tick(world)["applied_defaults"] == []
    assert len(rows(world, "notice")) == 2
    world.github.comment(MONO, n, "/answer proceed", by="alice")
    assert lanes(tick(world)) == [("merge", f"#{n}", SHA)]
    world.brain.notices.poll()
    assert inbox(world, item_id)["resolution_action"] == 0


def test_rejecting_a_merge_blocks_the_item(approve: World) -> None:
    world = approve
    n, pr = ready_to_merge(world)
    [item_id] = post(world, tick(world))
    press(world, item_id, 2, "Not this week.")
    assert world.state(n) == ["factory:blocked"]
    assert world.github.repos[MONO].pulls[pr]["state"] == "open"
    said = world.comments(n)[-1]
    assert f"`ready-to-merge` → `blocked`; PR #{pr} stays open. Not this week." in said
    answer = rows(world, "answer")[-1]
    assert (answer["from_state"], answer["to_state"]) == ("ready-to-merge", "blocked")
    assert lanes(tick(world)) == []


def test_a_held_merge_stays_held_on_its_head(approve: World) -> None:
    world = approve
    n, _ = ready_to_merge(world)
    [item_id] = post(world, tick(world))
    press(world, item_id, 1)
    world.clock.advance(hours=30)
    found = tick(world)
    assert lanes(found) == [] and found["notices"] == []
    assert len(rows(world, "notice")) == 1
    assert world.state(n) == ["factory:ready-to-merge"]


def test_veto_proceeds_at_the_deadline(tmp_path: Path) -> None:
    with make_world(tmp_path, acme(LEAN, VETO)) as world:
        n, _ = ready_to_merge(world)
        found = tick(world)
        assert lanes(found) == []
        assert "**Proceed** applies at about" in found["notices"][0]["body_md"]
        [item_id] = post(world, found)
        world.clock.advance(hours=2)
        found = tick(world)
        assert [d["option"] for d in found["applied_defaults"]] == ["proceed"]
        assert lanes(found) == [("merge", f"#{n}", SHA)]
        world.brain.notices.poll()
        assert inbox(world, item_id)["resolution_action"] == 0


def test_a_new_head_ends_the_merge_notice(approve: World) -> None:
    world = approve
    n, pr = ready_to_merge(world)
    [item_id] = post(world, tick(world))
    world.github.push(MONO, pr, NEW)
    world.github.add_check_run(MONO, NEW, "ci")
    world.clock.advance(minutes=31)
    tick(world)
    assert world.state(n) == ["factory:in-review"]
    tick(world)
    [expired] = rows(world, "expire")
    assert expired["detail"]["state"] == "in-review"
    world.brain.notices.poll()
    assert inbox(world, item_id)["resolution"] == "already_done"
    assert world.brain.work.known(n).merge_gate is None


def test_a_gate_on_a_new_head_replaces_the_old(approve: World) -> None:
    world = approve
    n, _ = ready_to_merge(world)
    tick(world)
    [old] = world.brain.store.notices(unresolved=True)
    assert world.brain.notices.gate(GateNotice("merge", n, NEW)) is True
    assert world.brain.notices.gate(GateNotice("merge", n, NEW)) is False
    [new] = world.brain.store.notices(unresolved=True)
    assert (new["sha"], new["id"] != old["id"]) == (NEW, True)
    assert (world.brain.store.notice(old["id"]) or {})["resolved_at"] is not None


# the prod gate


def test_the_prod_gate(tmp_path: Path) -> None:
    with make_world(tmp_path, acme(LEAN, PROD)) as world:
        n = world.issue("Ship the greeting", "integrated")
        tick(world)
        release = world.session("release")
        found = world.call("factory_survey", release, mode="release")
        assert (found["reason"], found["notices"], found["actions"]) == (
            "waiting on the prod gate",
            [],
            [],
        )
        assert f"**Prod gate:** Release #{n} to prod?" in world.comments(n)[-1]
        [notice] = tick(world)["notices"]
        assert notice["title"].endswith(f"Release #{n} to prod?")
        assert [link["label"] for link in notice["links"]] == [f"#{n}"]
        [item_id] = post(world, {"notices": [notice]})
        press(world, item_id, 1)
        found = world.call("factory_survey", release, mode="release")
        assert found["reason"] == "the prod gate is on hold"
        m = world.issue("Ship the farewell", "integrated")
        tick(world)
        found = world.call("factory_survey", release, mode="release")
        assert found["reason"] == "waiting on the prod gate"
        [again] = tick(world)["notices"]
        assert again["title"].endswith(f"Release #{n}, #{m} to prod?")
        [item_id] = post(world, {"notices": [again]})
        press(world, item_id, 0)
        found = world.call("factory_survey", release, mode="release")
        [action] = found["actions"]
        assert (action["lane"], action["items"]) == ("prod", [f"#{n}", f"#{m}"])


def test_the_prod_gate_view() -> None:
    def row(event: str, **detail: Any) -> dict[str, Any]:
        return {"event": event, "detail": detail}

    asked = [row("notice", gate="prod", notice="ntc_1", items=[1])]
    assert prod_gate(asked, (1,)) == GateDecision(None, items=(1,))
    held = [*asked, row("answer", notice="ntc_1", option="hold")]
    assert prod_gate(held, (1,)) == GateDecision("hold", items=(1,))
    assert prod_gate(held, (1, 2)) is None
    proceed = [*asked, row("answer", notice="ntc_1", option="proceed")]
    assert prod_gate(proceed, (1, 2)) == GateDecision("proceed", items=(1,))
    assert prod_gate([], (1,)) is None


# reading an answer


@pytest.mark.parametrize(
    ("body", "parsed"),
    [
        ("/answer hold", ("hold", "")),
        ("  /ANSWER drop  ", ("drop", "")),
        ("Looks fine.\n\n/answer `Back to ready`.", ("Back to ready", "Looks fine.")),
        ("/answer hold\nNo, wait.\n/answer drop", ("drop", "/answer hold\nNo, wait.")),
        ("I'd /answer drop", None),
        ("/answer", None),
    ],
)
def test_parse_answer(body: str, parsed: tuple[str, str] | None) -> None:
    assert parse_answer(body) == parsed


def test_match_option() -> None:
    options = [{"key": "ready", "label": "Back to ready"}, {"key": "hold", "label": "Hold it"}]
    assert match_option("READY", options) == "ready"
    assert match_option("hold it", options) == "hold"
    assert match_option("drop", options) is None


def test_the_inbox_stores_a_topic_with_hyphens() -> None:
    assert inbox_topic("m2dev:ntc_4f24") == "m2dev:ntc-4f24"
    assert inbox_topic(" Acme:ntc__1 a_ ") == "acme:ntc-1-a"
    assert inbox_topic("m2dev:ntc-4f24") == "m2dev:ntc-4f24"
