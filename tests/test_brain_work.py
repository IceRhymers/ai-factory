"""The Factory MCP tools' work (m2-plan.md, T4): who may call them, the kill
rules, and each worker tool, against the fake Omnigent and GitHub. The spec is
acme's with one review check and one test check, as a first factory has."""

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest

from ai_factory.brain.work import TOOLS

from fakes.omnigent import Agent
from fakes.world import BRANCH, LEAN, MONO, NEW, SHA, World, acme
from fakes.world import world as make_world


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with make_world(tmp_path, acme(LEAN)) as made:
        yield made


# the caller


def test_who_may_call(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.session("builder")
    assert world.call("factory_get", builder, item=f"#{n}")["state"] == "ready"
    assert world.refused("factory_get", "", item=n) == "not_your_role"
    assert world.refused("factory_get", "conv_nobody", item=n) == "not_your_role"
    idle = world.session("builder", running=False)
    assert world.refused("factory_get", idle, item=n) == "not_your_role"
    world.omnigent.state.sessions[builder]["archived"] = True
    assert world.refused("factory_get", builder, item=n) == "not_your_role"
    world.omnigent.state.agents["agent_other"] = Agent({"id": "agent_other", "name": "other"}, "")
    other = world.omnigent.add_session("other", agent_id="agent_other")
    world.omnigent.run_session(other)
    assert world.refused("factory_get", other, item=n) == "not_your_role"
    reviewer = world.session("reviewer")
    assert world.refused("factory_transition", reviewer, item=n, to="x", note="") == (
        "not_your_role"
    )


def test_a_session_without_its_agent_name(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.session("builder")
    world.omnigent.state.sessions[builder]["agent_name"] = None
    assert world.call("factory_get", builder, item=f"#{n}")["item"] == "#1"


def test_the_survey_mode_is_the_callers(world: World) -> None:
    foreman = world.session("foreman")
    assert world.refused("factory_survey", foreman, mode="release") == "not_your_role"
    assert world.call("factory_survey", foreman, mode="tick")["go"] is True
    janitor = world.session("janitor")
    assert world.call("factory_survey", janitor, mode="janitor")["go"] is True
    assert world.refused("factory_survey", janitor, mode="tick") == "not_your_role"


def test_items_by_key(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    plain = world.issue("Not ours")
    builder = world.session("builder")
    for ref in (f"#{n}", str(n), n):
        assert world.call("factory_get", builder, item=ref)["item"] == f"#{n}"
    for ref in ("#99", "one", plain):
        assert world.refused("factory_get", builder, item=ref) == "unknown_item"


def test_every_tool_has_a_role(world: World) -> None:
    from ai_factory.render.context import roles

    called = {tool for role in roles(world.spec).values() for tool in role.meta.tools.factory}
    assert called == set(TOOLS)


# the kill rules


@pytest.mark.parametrize("mode", ["soft", "drain", "hard"])
def test_the_kill_rules(world: World, mode: str) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    world.brain.store.set_kill(mode, "spend", "test")
    foreman = world.session("foreman")
    if mode == "hard":
        assert world.refused("factory_survey", foreman, mode="tick") == "killed"
    else:
        survey = world.call("factory_survey", foreman, mode="tick")
        assert survey["go"] is False
        assert survey["reason"] == (
            "draining: spend" if mode == "drain" else "killed (soft kill): spend"
        )
        assert survey["actions"] == []
    assert world.call("factory_get", builder, item=n)["state"] == "building"
    scout = world.session("scout")
    proposed = {"title": "x", "prd": "y", "source": "scout", "dedup_key": "k"}
    assert world.refused("factory_propose", scout, **proposed) == "killed"
    clarifier = world.session("clarifier")
    assert world.refused("factory_claim", clarifier, item=n, lane="clarify") == "killed"
    claim = world.call("factory_get", builder, item=n)["claim"]["claim_id"]
    if mode == "hard":
        assert world.refused("factory_unclaim", builder, claim_id=claim, reason="x") == "killed"
    else:
        assert world.call("factory_unclaim", builder, claim_id=claim, reason="x") == {
            "state": "ready"
        }


# claim and unclaim


def test_claiming_for_a_lane(world: World) -> None:
    n = world.issue("Make it faster", "clarifying")
    ready = world.issue("Add a greeting", "ready")
    clarifier = world.session("clarifier")
    assert world.refused("factory_claim", clarifier, item=n, lane="build") == "invalid"
    assert world.refused("factory_claim", clarifier, item=n, lane="release") == "not_your_role"
    assert world.refused("factory_claim", clarifier, item=ready, lane="clarify") == "wrong_state"
    claimed = world.call("factory_claim", clarifier, item=f"#{n}", lane="clarify")
    assert claimed["state"] == "clarifying"
    assert "role:clarifier" in world.labels(n)
    other = world.session("clarifier")
    assert world.refused("factory_claim", other, item=n, lane="clarify") == "claim_conflict"
    claim_id = claimed["claim_id"]
    assert world.refused("factory_unclaim", other, claim_id=claim_id, reason="x") == (
        "claim_conflict"
    )
    out = world.call("factory_unclaim", clarifier, claim_id=claim_id, reason="no answer")
    assert out == {"state": "clarifying"}
    assert "role:clarifier" not in world.labels(n)
    assert world.refused("factory_unclaim", clarifier, claim_id=claim_id, reason="x") == (
        "claim_conflict"
    )
    assert world.signed(n) == ["claim", "unclaim"]
    assert world.events() == ["claim", "unclaim"]


def test_unclaiming_a_build_puts_it_back(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    assert world.state(n) == ["factory:building"]
    claim = world.call("factory_get", builder, item=n)["claim"]["claim_id"]
    out = world.call("factory_unclaim", builder, claim_id=claim, reason="the PRD is unclear")
    assert out == {"state": "ready"}
    assert world.state(n) == ["factory:ready"]
    assert "role:builder" not in world.labels(n)
    said = world.comments(n)[-1]
    assert "the PRD is unclear" in said and "Back to `ready`" in said
    assert "— acme factory · builder" in said


# factory_get


def test_getting_an_item(world: World) -> None:
    n, pr = world.built()
    reviewer = world.session("reviewer")
    got = world.call("factory_get", reviewer, item=n)
    assert got["state"] == "in-review"
    assert got["branch"] == BRANCH
    assert got["pr"]["number"] == pr
    assert got["pr"]["head"] == SHA
    assert got["pr"]["ci"] == "green"
    assert got["claim"] is None
    assert got["attempts"] == {"build": 1}
    assert [h["event"] for h in got["history"]] == ["join", "claim", "dispatch", "transition"]
    assert got["history"][-1]["note"] == "Done"


# factory_transition


def test_handing_a_build_to_review(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    to = {"item": n, "to": "in-review", "note": "Done"}
    assert world.refused("factory_transition", builder, item=n, to="released", note="") == (
        "not_your_role"
    )
    assert world.refused("factory_transition", builder, **to) == "invalid"
    unnamed = world.open_pr(n, body="A change")
    assert world.refused("factory_transition", builder, **to, pr=unnamed) == "wrong_state"
    red = world.github.add_pull(MONO, "other", sha=NEW, body=f"Closes #{n}")
    world.github.add_check_run(MONO, NEW, "ci", conclusion="failure")
    assert world.refused("factory_transition", builder, **to, pr=red) == "wrong_state"
    pending = world.github.add_pull(MONO, "third", sha="9" * 40, body=f"Closes #{n}")
    assert world.refused("factory_transition", builder, **to, pr=pending) == "wrong_state"
    other = world.session("builder")
    good = world.github.add_pull(
        MONO, BRANCH, sha="8" * 40, body=f"Fixes the greeting.\n\nCloses #{n}"
    )
    world.github.add_check_run(MONO, "8" * 40, "ci")
    assert world.refused("factory_transition", other, **to, pr=good) == "claim_conflict"
    assert world.call("factory_transition", builder, **to, pr=f"#{good}") == {"state": "in-review"}
    assert world.state(n) == ["factory:in-review"]
    assert "role:builder" not in world.labels(n)
    assert world.brain.store.live_claim(n) is None
    row = world.brain.store.ledger(n)[-1]
    assert row["event"] == "transition"
    assert row["detail"] == {"note": "Done", "pr": good, "branch": BRANCH}
    assert row["sha"] == "8" * 40
    assert f"PR #{good}" in world.comments(n)[-1]
    assert world.refused("factory_transition", builder, **to, pr=good) == "wrong_state"


def test_close_on_release_takes_a_mention(tmp_path: Path) -> None:
    spec = acme(LEAN, {"tracker": {"close_on": "release"}})
    with make_world(tmp_path, spec) as world:
        n = world.issue("Add a greeting", "ready")
        builder = world.dispatch(n, "build")
        pr = world.open_pr(n, body=f"Part of #{n}")
        out = world.call("factory_transition", builder, item=n, to="in-review", note="", pr=pr)
        assert out == {"state": "in-review"}


# factory_verdict


def test_verdicts_move_the_item(world: World) -> None:
    n, _ = world.built()
    reviewer = world.dispatch(n, "review")
    verdict = {"item": n, "sha": SHA[:7], "summary": "Reads well."}
    assert world.refused("factory_verdict", reviewer, **verdict, check="test", verdict="pass") == (
        "not_your_role"
    )
    assert world.refused("factory_verdict", reviewer, **verdict, check="lint", verdict="pass") == (
        "not_your_role"
    )
    assert world.refused("factory_verdict", reviewer, **verdict, check="review", verdict="ok") == (
        "invalid"
    )
    stale = {**verdict, "sha": NEW[:7]}
    assert world.refused("factory_verdict", reviewer, **stale, check="review", verdict="pass") == (
        "stale_sha"
    )
    short = {**verdict, "sha": SHA[:4]}
    assert world.refused("factory_verdict", reviewer, **short, check="review", verdict="pass") == (
        "stale_sha"
    )
    out = world.call("factory_verdict", reviewer, **verdict, check="review", verdict="pass")
    assert out == {"state": "ready-for-test"}
    assert world.state(n) == ["factory:ready-for-test"]
    assert "role:reviewer" not in world.labels(n)
    said = world.comments(n)[-1]
    assert "**review** on `3f9c2b1`: **pass**" in said
    assert "`in-review` → `ready-for-test`" in said
    tester = world.dispatch(n, "test")
    assert world.state(n) == ["factory:testing"]
    out = world.call("factory_verdict", tester, **verdict, check="test", verdict="pass")
    assert out == {"state": "ready-to-merge"}
    got = world.call("factory_get", tester, item=n)["verdicts"]
    assert {check: v["verdict"] for check, v in got.items()} == {"review": "pass", "test": "pass"}
    assert all(v["on_head"] for v in got.values())
    foreman = world.session("foreman")
    actions = world.call("factory_survey", foreman, mode="tick")["actions"]
    assert [(a["lane"], a["item"], a["sha"]) for a in actions] == [("merge", "#1", SHA)]


def test_a_review_asking_for_changes(world: World) -> None:
    n, _ = world.built()
    reviewer = world.dispatch(n, "review")
    out = world.call(
        "factory_verdict",
        reviewer,
        item=n,
        check="review",
        sha=SHA,
        verdict="changes",
        summary="Two things.",
        findings=["Name the function", "Test the empty case"],
    )
    assert out == {"state": "changes-requested"}
    said = world.comments(n)[-1]
    assert "- Name the function\n- Test the empty case" in said


def test_a_verdict_needs_its_state_and_claim(world: World) -> None:
    n, _ = world.built()
    reviewer = world.session("reviewer")
    verdict = {"item": n, "sha": SHA, "summary": "", "check": "review", "verdict": "pass"}
    assert world.refused("factory_verdict", reviewer, **verdict) == "claim_conflict"
    tester = world.session("tester")
    test = {**verdict, "check": "test"}
    assert world.refused("factory_verdict", tester, **test) == "wrong_state"


# factory_escalate and factory_answer

OPTIONS = [
    {"key": "keep", "label": "Keep the old name", "effect": "resume"},
    {"key": "drop", "label": "Drop it", "effect": "drop"},
]


def asked(world: World, options: list[dict[str, str]] = OPTIONS) -> tuple[int, str, str]:
    """A builder's question on its item: the item, the builder, the escalation."""
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    out = world.call(
        "factory_escalate",
        builder,
        item=n,
        question="Rename it?",
        options=options,
        default=options[0]["key"],
    )
    return n, builder, str(out["escalation_id"])


def test_escalating(world: World) -> None:
    n, builder, escalation = asked(world)
    assert world.state(n) == ["factory:blocked"]
    assert world.brain.store.live_claim(n) is not None
    found = world.brain.store.escalation(escalation)
    assert found is not None
    assert found["previous_state"] == "building"
    assert found["deadline"] - world.brain.now() > timedelta(hours=11, minutes=59)
    said = world.comments(n)[-1]
    assert "**Question from the builder:** Rename it?" in said
    assert "- `keep`: Keep the old name (carry on)" in said
    assert "/answer" in said
    got = world.call("factory_get", builder, item=n)
    assert got["escalation"]["escalation_id"] == escalation
    again = {"item": n, "question": "?", "options": OPTIONS, "default": "keep"}
    assert world.refused("factory_escalate", builder, **again) == "wrong_state"


@pytest.mark.parametrize(
    ("options", "default", "deadline"),
    [
        (OPTIONS[:1], "keep", None),
        (OPTIONS * 2, "keep", None),
        (OPTIONS, "other", None),
        ([OPTIONS[0], {**OPTIONS[1], "effect": "blocked"}], "keep", None),
        ([OPTIONS[0], {**OPTIONS[1], "key": "keep"}], "keep", None),
        (OPTIONS, "keep", "30h"),
        (OPTIONS, "keep", "2026-12-07T10:00:00"),
        (OPTIONS, "keep", "soon"),
    ],
)
def test_what_an_escalation_refuses(
    world: World, options: list[dict[str, str]], default: str, deadline: str | None
) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    asking = {"item": n, "question": "?", "options": options, "default": default}
    assert world.refused("factory_escalate", builder, **asking, deadline=deadline) == "invalid"
    assert world.state(n) == ["factory:building"]


def test_an_escalation_on_a_claimed_item(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    world.dispatch(n, "build")
    other = world.session("builder")
    asking = {"item": n, "question": "?", "options": OPTIONS, "default": "keep"}
    assert world.refused("factory_escalate", other, **asking) == "claim_conflict"


def test_answering_resume(world: World) -> None:
    n, builder, escalation = asked(world)
    other = world.session("builder")
    assert world.refused("factory_answer", other, escalation_id=escalation, option="keep") == (
        "not_your_role"
    )
    assert world.refused("factory_answer", builder, escalation_id="esc_x", option="keep") == (
        "invalid"
    )
    assert world.refused("factory_answer", builder, escalation_id=escalation, option="x") == (
        "invalid"
    )
    out = world.call("factory_answer", builder, escalation_id=escalation, option="keep")
    assert out == {"state": "building"}
    assert world.state(n) == ["factory:building"]
    assert "role:builder" in world.labels(n)
    assert world.brain.store.live_claim(n) is not None
    again = world.call("factory_answer", builder, escalation_id=escalation, option="drop")
    assert again == {"state": "building", "applied": "keep"}
    row = world.brain.store.ledger(n)[-1]
    assert row["event"] == "answer"
    assert row["detail"]["by"] == f"ask:{builder}"


def test_answering_drop(world: World) -> None:
    n, builder, escalation = asked(world)
    out = world.call("factory_answer", builder, escalation_id=escalation, option="drop")
    assert out == {"state": "blocked"}
    issue = world.github.repos[MONO].issues[n - 1]
    assert issue["state"] == "closed"
    assert issue["state_reason"] == "not_planned"
    assert world.brain.store.live_claim(n) is None
    assert "role:builder" not in world.labels(n)


def test_answering_with_a_state(world: World) -> None:
    options = [
        {"key": "later", "label": "Do it later", "effect": "ready"},
        {"key": "wait", "label": "Wait for me", "effect": "hold"},
    ]
    n, builder, escalation = asked(world, options)
    out = world.call("factory_answer", builder, escalation_id=escalation, option="later")
    assert out == {"state": "ready"}
    assert world.state(n) == ["factory:ready"]
    assert world.brain.store.live_claim(n) is None


def test_answering_hold(world: World) -> None:
    options = [
        {"key": "later", "label": "Do it later", "effect": "ready"},
        {"key": "wait", "label": "Wait for me", "effect": "hold"},
    ]
    n, builder, escalation = asked(world, options)
    out = world.call("factory_answer", builder, escalation_id=escalation, option="wait")
    assert out == {"state": "blocked"}
    assert world.brain.store.live_claim(n) is None


def test_an_answer_not_the_askers_answers_its_pending_ask(world: World) -> None:
    n, builder, escalation = asked(world)
    world.omnigent.ask(builder, {"Rename it?": ["keep", "Something else"], "And?": ["x"]})
    found = world.brain.store.escalation(escalation)
    assert found is not None
    with world.brain.work.kicks_after():
        out = world.brain.work.settle(found, "keep", by="comment:alice", note="Fine.")
    assert out == {"state": "building"}
    assert world.brain.store.live_claim(n) is not None
    [(session, _, content)] = world.omnigent.answers
    assert (session, content) == (builder, {"Rename it?": "keep", "And?": "x"})
    row = world.brain.store.ledger(n)[-1]
    assert (row["event"], row["session"], row["detail"]["by"]) == ("answer", None, "comment:alice")
    assert "Answered `keep` (Keep the old name) by @alice's comment" in world.comments(n)[-1]
    again = world.call("factory_answer", builder, escalation_id=escalation, option="keep")
    assert again == {"state": "building", "applied": "keep"}


@pytest.mark.parametrize(
    ("labels", "answer"),
    [
        (["Drop it", "Keep the old name"], "Drop it"),
        (["Yes", "No"], "No"),
        (["Only one"], "drop: Drop it"),
    ],
)
def test_the_choice_for_a_pending_ask(world: World, labels: list[str], answer: str) -> None:
    n, builder, escalation = asked(world)
    world.omnigent.ask(builder, {"Rename it?": labels})
    found = world.brain.store.escalation(escalation)
    assert found is not None
    world.brain.work.settle(found, "drop", by="default")
    [(_, _, content)] = world.omnigent.answers
    assert content == {"Rename it?": answer}
    assert world.brain.store.live_claim(n) is None


def test_an_item_moved_by_hand_makes_the_question_moot(world: World) -> None:
    n, _, escalation = asked(world)
    world.brain.tracker.set_state(n, "ready")
    found = world.brain.store.escalation(escalation)
    assert found is not None
    assert world.brain.work.settle(found, "drop", by="inbox") == {"state": "ready", "expired": True}
    assert (world.brain.store.escalation(escalation) or {})["status"] == "expired"
    assert world.brain.store.ledger(n)[-1]["event"] == "expire"
    assert world.state(n) == ["factory:ready"]
    assert world.omnigent.answers == []


# factory_propose


def test_proposing(world: World) -> None:
    scout = world.session("scout")
    proposal = {
        "title": "Flaky test in jobs",
        "prd": "## Summary\nIt flakes.",
        "source": "scout",
        "dedup_key": "flaky: jobs/test_x -- 1",
        "evidence": ["https://example.com/run/1"],
    }
    out = world.call("factory_propose", scout, **proposal)
    assert out == {"item": "#1", "created": True, "state": "proposed"}
    assert world.labels(1) == ["factory:proposed", "source:scout"]
    body = world.github.repos[MONO].issues[0]["body"]
    assert "Evidence:\n- https://example.com/run/1" in body
    assert "<!-- factory-dedup: flaky:-jobs/test_x-1 -->" in body
    assert world.call("factory_propose", scout, **proposal) == {"duplicate_of": "#1"}
    assert world.refused("factory_propose", scout, **{**proposal, "source": "x"}) == "invalid"
    world.github.repos[MONO].issues[0].update(state="closed", state_reason="completed")
    assert world.call("factory_propose", scout, **proposal)["item"] == "#2"


@pytest.mark.parametrize(
    ("role", "confirmed", "labels"),
    [
        ("release", False, ["factory:priority", "factory:ready", "source:factory"]),
        ("ci_medic", False, ["factory:priority", "factory:ready", "source:factory"]),
        ("intake", True, ["factory:ready", "source:factory"]),
        ("intake", False, ["factory:clarifying", "source:factory"]),
        ("product", False, ["factory:clarifying", "source:factory"]),
    ],
)
def test_the_first_state_by_who_proposes(
    world: World, role: str, confirmed: bool, labels: list[str]
) -> None:
    session = world.session(role)
    proposal = {"title": "x", "prd": "y", "source": "factory", "dedup_key": role}
    world.call("factory_propose", session, **proposal, confirmed=confirmed)
    assert world.labels(1) == labels


def test_a_proposal_with_a_parent(world: World) -> None:
    parent = world.issue("The epic", "ready")
    product = world.session("product")
    proposal = {"title": "x", "prd": "y", "source": "roadmap", "dedup_key": "k"}
    out = world.call("factory_propose", product, **proposal, parent=parent, depends_on=["#1"])
    body = world.github.repos[MONO].issues[1]["body"]
    assert out["item"] == "#2"
    assert "Depends on: #1" in body and "Part of #1" in body


# factory_ready


def test_ready(world: World) -> None:
    n = world.issue("Make it faster", "clarifying", body="make it fast pls")
    clarifier = world.session("clarifier")
    prd = "## Summary\nCache the page."
    assert world.refused("factory_ready", clarifier, item=n, prd=prd) == "claim_conflict"
    world.call("factory_claim", clarifier, item=n, lane="clarify")
    assert world.call("factory_ready", clarifier, item=n, prd=prd) == {
        "state": "ready",
        "children": [],
    }
    assert world.state(n) == ["factory:ready"]
    assert world.github.repos[MONO].issues[0]["body"] == prd
    row = world.brain.store.ledger(n)[-1]
    assert row["detail"]["previous_body"] == "make it fast pls"
    assert "<details><summary>Previous body</summary>\n\nmake it fast pls" in world.comments(n)[-1]
    assert world.refused("factory_ready", clarifier, item=n, prd=prd) == "wrong_state"


def test_ready_with_children(world: World) -> None:
    n = world.github.add_issue(
        MONO,
        "Reports",
        "all the reports",
        labels=["factory:clarifying", "source:human"],
        by="alice",
    )
    clarifier = world.session("clarifier")
    world.call("factory_claim", clarifier, item=n, lane="clarify")
    children = [
        {"title": "The table", "prd": "Make the table."},
        {"title": "The page", "prd": "Show it.", "depends_on": ["#2"]},
    ]
    out = world.call("factory_ready", clarifier, item=n, prd="Reports.", children=children)
    assert out == {"state": "epic", "children": ["#2", "#3"]}
    assert world.labels(n) == ["epic", "source:human"]
    assert world.labels(2) == ["factory:ready", "source:human"]
    body = world.github.repos[MONO].issues[2]["body"]
    assert "Depends on: #2" in body and "Part of #1" in body
    assert world.signed(2) == ["propose"]
