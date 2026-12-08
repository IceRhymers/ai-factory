"""`factory_survey` and `factory_dispatch` (m2-plan.md, T4): what the survey
applies, the sessions a dispatch makes and how it rolls back, the Brain's
reconcile on start, and chain kicks, against the fake Omnigent and GitHub."""

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ai_factory.brain.dispatch import (
    RESTARTED,
    attempt_of,
    check_branch,
    claimed,
    slug,
    title,
)
from ai_factory.brain.surveys import DELETE_RUNS_ENV
from ai_factory.runtime.survey.model import Dispatch

from fakes.omnigent import ORIGIN_LABEL
from fakes.world import BRANCH, LEAN, MONO, NEW, SHA, World, acme
from fakes.world import world as make_world

ISSUE = f"https://github.com/{MONO}/issues/1"


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    with make_world(tmp_path, acme(LEAN)) as made:
        yield made


def created(world: World) -> list[dict[str, Any]]:
    """The bodies the Brain sent to make sessions, oldest first."""
    return [
        json.loads(request.content)
        for request in world.omnigent.requests
        if request.method == "POST" and request.url.path == "/v1/sessions"
    ]


def rows(world: World, event: str) -> list[dict[str, Any]]:
    return [row for row in world.brain.store.ledger() if row["event"] == event]


def tick(world: World) -> dict[str, Any]:
    return world.call("factory_survey", world.session("foreman"), mode="tick")


def dispatched(world: World, action: dict[str, Any]) -> dict[str, Any]:
    return world.call("factory_dispatch", world.session("foreman"), action_id=action["action_id"])


def start_tick(world: World) -> None:
    world.omnigent.state.tasks[world.tasks["tick"]]["state"] = "active"


# the survey


def test_the_survey_returns_its_actions(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    found = tick(world)
    assert found["go"] is True
    assert found["notices"] == [] and found["applied_defaults"] == []
    assert found["counts"]["ready"] == 1
    [action] = found["actions"]
    assert action == {
        "action_id": action["action_id"],
        "lane": "build",
        "item": f"#{n}",
        "role": "builder",
        "state": "ready",
        "sha": None,
        "check": None,
        "priority": False,
        "items": [],
        "version": None,
    }
    saved = world.brain.store.action(action["action_id"])
    assert saved is not None
    assert (saved["lane"], saved["item"], saved["session"]) == ("build", n, None)
    [survey] = rows(world, "survey")
    assert survey["role"] == "foreman"
    assert survey["detail"]["actions"] == 1
    assert survey["detail"]["applied"] == {"joins": 1}


def test_an_item_joins_when_a_directing_human_labels_it(world: World) -> None:
    ours = world.issue("Add a greeting", "ready", by="alice")
    theirs = world.issue("Do my homework", "ready", by="someone")
    found = tick(world)
    assert [a["item"] for a in found["actions"]] == [f"#{ours}"]
    assert [row["item"] for row in rows(world, "join")] == [ours]
    assert rows(world, "join")[0]["to_state"] == "ready"
    said = world.comments(ours)[-1]
    assert said.startswith("Joined the factory, as `ready`.\n\n— acme factory\n")
    assert world.comments(theirs) == []
    tick(world)
    assert len(rows(world, "join")) == 1


def test_a_stalled_build_is_released_then_resumed(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    tree = world.omnigent.state.sessions[builder]["workspace"]
    world.omnigent.stop_session(builder)
    found = tick(world)
    assert found["actions"] == []
    assert world.brain.store.live_claim(n) is not None
    world.clock.advance(minutes=21)
    found = tick(world)
    assert world.brain.store.live_claim(n) is None
    assert world.state(n) == ["factory:building"]
    assert "role:builder" not in world.labels(n)
    [unclaim] = rows(world, "unclaim")
    assert unclaim["detail"] == {
        "reason": "stalled: its session stopped 21 minutes ago",
        "by": "survey",
    }
    assert "Released the builder's claim: stalled" in world.comments(n)[-1]
    assert world.omnigent.state.sessions[builder]["archived"] is True
    assert rows(world, "archive")[0]["detail"] == {"item": n, "delete_worktree": False}
    assert os.path.isdir(tree)
    [action] = found["actions"]
    assert (action["lane"], action["state"]) == ("resume", "building")
    out = dispatched(world, action)
    assert out["title"] == "acme:builder:#1:r1"
    body = created(world)[-1]
    assert body["git"] == {"branch_name": BRANCH, "existing_worktree": True}
    assert body["workspace"] == tree
    assert world.state(n) == ["factory:building"]
    assert "role:builder" in world.labels(n)
    [(_, message)] = [m for m in world.omnigent.messages if m[0] == out["session_id"]]
    assert message.startswith("Lane: resume\n")
    assert f"Branch: {BRANCH}\n" in message


def test_a_build_with_background_work_keeps_its_claim(world: World) -> None:
    """Listed, an idle session with a background shell shows it as
    `background_work_running`, not `background_task_count`."""
    n = world.issue("Add a greeting", "ready")
    builder = world.dispatch(n, "build")
    world.omnigent.stop_session(builder)
    world.omnigent.state.sessions[builder]["background_task_count"] = 1
    tick(world)
    world.clock.advance(minutes=21)
    found = tick(world)
    assert found["actions"] == []
    assert world.brain.store.live_claim(n) is not None
    assert world.omnigent.state.sessions[builder]["archived"] is False


def test_a_new_head_sends_an_item_back_to_review(world: World) -> None:
    n, pr = world.built()
    reviewer = world.dispatch(n, "review")
    verdict = {"item": n, "check": "review", "sha": SHA, "verdict": "pass", "summary": ""}
    world.call("factory_verdict", reviewer, **verdict)
    assert world.state(n) == ["factory:ready-for-test"]
    world.github.push(MONO, pr, NEW)
    world.github.add_check_run(MONO, NEW, "ci")
    world.clock.advance(minutes=31)
    found = tick(world)
    assert world.state(n) == ["factory:in-review"]
    move = rows(world, "move")[-1]
    assert (move["from_state"], move["to_state"]) == ("ready-for-test", "in-review")
    reason = "new head 7d41e09: the verdicts were for an earlier one"
    assert move["detail"] == {"reason": reason}
    assert f"`ready-for-test` → `in-review`: {reason}." in world.comments(n)[-1]
    assert [(a["lane"], a["sha"]) for a in found["actions"]] == [("review", NEW)]


def test_an_idle_worker_is_archived(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    idle = world.session("reviewer", item=n, running=False)
    busy = world.session("reviewer", item=n)
    tick(world)
    assert world.omnigent.state.sessions[idle]["archived"] is True
    assert world.omnigent.state.sessions[busy]["archived"] is False
    [archive] = rows(world, "archive")
    assert archive["session"] == idle
    assert archive["detail"] == {"item": n, "delete_worktree": True}


def fired(world: World, key: str, status: str) -> str:
    """A run of the automation, fired and moved on to `status`: its session."""
    run_id = str(world.brain.omnigent.run_scheduled_task(world.tasks[key])["run_id"])
    world.omnigent.settle_run(run_id, status)
    [run] = [r for r in world.omnigent.state.runs[world.tasks[key]] if r["id"] == run_id]
    return str(run["conversation_id"])


def test_the_automations_stopped_runs_are_archived(world: World) -> None:
    sessions = world.omnigent.state.sessions
    done = fired(world, "tick", "succeeded")
    release = fired(world, "release", "succeeded")
    current = fired(world, "tick", "running")
    stranger = world.omnigent.add_session(
        "another factory's tick", agent_id=world.agents["foreman"], labels={ORIGIN_LABEL: "task_x"}
    )
    world.call("factory_survey", current, mode="tick")
    assert sessions[done]["archived"] is True
    assert sessions[release]["archived"] is True
    assert sessions[current]["archived"] is False
    assert sessions[stranger]["archived"] is False
    assert done in sessions and release in sessions
    archived = {row["session"]: row["detail"] for row in rows(world, "archive")}
    assert archived == {
        done: {"item": None, "delete_worktree": False, "run_origin": world.tasks["tick"]},
        release: {"item": None, "delete_worktree": True, "run_origin": world.tasks["release"]},
    }


def test_the_janitor_archives_stopped_runs_but_its_own(world: World) -> None:
    sessions = world.omnigent.state.sessions
    done = fired(world, "tick", "failed")
    own = fired(world, "janitor", "running")
    world.call("factory_survey", own, mode="janitor")
    assert sessions[done]["archived"] is True
    assert sessions[own]["archived"] is False


def test_a_stopped_run_is_deleted_with_the_flag(world: World) -> None:
    world.brain.config.env[DELETE_RUNS_ENV] = "1"
    idle = world.session("reviewer", item=world.issue("Add a greeting", "ready"), running=False)
    done = fired(world, "tick", "succeeded")
    tick(world)
    assert done not in world.omnigent.state.sessions
    assert world.omnigent.state.sessions[idle]["archived"] is True
    detail = {row["session"]: row["detail"] for row in rows(world, "archive")}
    assert detail[done]["deleted"] is True
    assert "deleted" not in detail[idle]


def test_the_janitor_repairs_labels(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    tick(world)
    world.github.label(MONO, n, "factory:blocked", by="bob")
    world.github.label(MONO, n, "role:builder", by="bob")
    found = world.call("factory_survey", world.session("janitor"), mode="janitor")
    assert found["go"] is True
    assert world.labels(n) == ["factory:ready"]
    [repair] = rows(world, "repair")
    assert repair["detail"]["remove"] == ["factory:blocked", "role:builder"]
    said = world.comments(n)[-1]
    assert "took off `factory:blocked`, took off `role:builder`" in said
    assert "2 state labels; kept ready; a role: label with no claim" in said


def test_a_survey_that_stops_applies_nothing(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    world.brain.store.set_kill("soft", "spend", "test")
    found = tick(world)
    assert found["go"] is False
    assert found["actions"] == []
    assert rows(world, "join") == []
    assert world.comments(n) == []
    [survey] = rows(world, "survey")
    assert survey["detail"]["go"] is False
    assert survey["detail"]["reason"] == "killed (soft kill): spend"
    assert survey["detail"]["applied"] == {}


# factory_dispatch


def test_dispatching_a_build(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    action = world.action(n, "build")
    foreman = world.session("foreman")
    out = world.call("factory_dispatch", foreman, action_id=action["action_id"])
    claim, session_id = out["claim_id"], out["session_id"]
    assert out["title"] == "acme:builder:#1"
    session = world.omnigent.state.sessions[session_id]
    assert session["title"] == "acme:builder:#1"
    assert session["agent_id"] == world.agents["builder"]
    assert session["project_id"] == world.projects["Acme · Build"]
    assert session["workspace"] == f"{world.clone}-worktrees/factory-1-add-a-greeting"
    assert session["labels"] == {
        "aif.factory": "acme",
        "aif.role": "builder",
        "aif.item": "1",
        "aif.claim": claim,
        "omnigent.client_surface": "cli",
        "omnigent.ui": "terminal",
    }
    assert created(world)[-1]["git"] == {"branch_name": BRANCH, "base_branch": "origin/main"}
    assert world.omnigent.messages[-1] == (
        session_id,
        "\n".join(
            [
                "Lane: build",
                "Item: #1, Add a greeting",
                f"Issue: {ISSUE}",
                f"Claim id: {claim}",
                f"Session id: {session_id}",
                f"Branch: {BRANCH}, new from origin/main",
                "",
                "Start with factory_get for #1. Pass your session id to every factory tool.",
            ]
        ),
    )
    assert world.labels(n) == ["factory:building", "role:builder"]
    live = world.brain.store.live_claim(n)
    assert live is not None and live["session"] == session_id
    saved = world.brain.store.action(action["action_id"])
    assert saved is not None and saved["session"] == session_id
    claim_row, dispatch_row = world.brain.store.ledger(n)[-2:]
    assert (claim_row["event"], claim_row["from_state"], claim_row["to_state"]) == (
        "claim",
        "ready",
        "building",
    )
    assert dispatch_row["event"] == "dispatch"
    assert dispatch_row["session"] == session_id
    assert dispatch_row["detail"] == {
        "lane": "build",
        "action": action["action_id"],
        "title": "acme:builder:#1",
        "branch": BRANCH,
    }
    said = world.comments(n)[-1]
    assert "Dispatched a builder for the build lane: `acme:builder:#1`." in said
    assert "`ready` → `building`." in said
    assert "— acme factory · foreman" in said
    assert world.signed(n) == ["join", "dispatch"]


def test_dispatching_a_review(world: World) -> None:
    n, pr = world.built()
    action = world.action(n, "review")
    assert (action["sha"], action["check"]) == (SHA, "review")
    out = dispatched(world, action)
    assert out["title"] == "acme:reviewer:#1@3f9c2b1"
    session = world.omnigent.state.sessions[out["session_id"]]
    assert session["project_id"] == world.projects["Acme · Review"]
    assert created(world)[-1]["git"] == {"branch_name": "review/1-3f9c2b1", "base_branch": SHA}
    assert world.labels(n) == ["factory:in-review", "role:reviewer"]
    message = world.omnigent.messages[-1][1]
    assert "Branch: review/1-3f9c2b1\n" in message
    assert f"PR: #{pr}, https://github.com/{MONO}/pull/{pr}\n" in message
    assert f"Check: review\nHead SHA: {SHA}\n" in message
    said = world.comments(n)[-1]
    assert "Dispatched a reviewer for the review lane at `3f9c2b1`" in said
    assert "→" not in said


def test_dispatching_a_test_moves_it_to_testing(world: World) -> None:
    n, _ = world.built()
    reviewer = world.dispatch(n, "review")
    verdict = {"item": n, "check": "review", "sha": SHA, "verdict": "pass", "summary": ""}
    world.call("factory_verdict", reviewer, **verdict)
    out = dispatched(world, world.action(n, "test"))
    assert out["title"] == "acme:tester:#1@3f9c2b1"
    assert created(world)[-1]["git"] == {"branch_name": "test/1-3f9c2b1", "base_branch": SHA}
    assert world.labels(n) == ["factory:testing", "role:tester"]


def test_a_stale_action(world: World) -> None:
    foreman = world.session("foreman")
    assert world.refused("factory_dispatch", foreman, action_id="act_nope") == "stale_action"
    n = world.issue("Add a greeting", "ready")
    action = world.action(n, "build")
    dispatched(world, action)
    again = world.refused("factory_dispatch", foreman, action_id=action["action_id"])
    assert again == "stale_action"


def test_an_action_on_an_item_that_moved(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    paused = world.issue("Add a farewell", "ready")
    actions = {a["item"]: a for a in tick(world)["actions"]}
    world.github.unlabel(MONO, n, "factory:ready", by="alice")
    world.github.label(MONO, n, "factory:blocked", by="alice")
    world.github.label(MONO, paused, "factory:paused", by="alice")
    foreman = world.session("foreman")
    for item in (n, paused):
        action_id = actions[f"#{item}"]["action_id"]
        assert world.refused("factory_dispatch", foreman, action_id=action_id) == "stale_action"
    assert rows(world, "claim") == []


def test_an_action_on_a_moved_head(world: World) -> None:
    n, pr = world.built()
    action = world.action(n, "review")
    world.github.push(MONO, pr, NEW)
    foreman = world.session("foreman")
    assert world.refused("factory_dispatch", foreman, action_id=action["action_id"]) == (
        "stale_action"
    )
    assert world.labels(n) == ["factory:in-review"]


@pytest.mark.parametrize("missing", ["agent", "project"])
def test_dispatching_without_the_agent_or_project(world: World, missing: str) -> None:
    n = world.issue("Add a greeting", "ready")
    action = world.action(n, "build")
    if missing == "agent":
        del world.omnigent.state.agents[world.agents["builder"]]
    else:
        del world.omnigent.state.projects[world.projects["Acme · Build"]]
    foreman = world.session("foreman")
    assert world.refused("factory_dispatch", foreman, action_id=action["action_id"]) == (
        "unavailable"
    )
    assert world.labels(n) == ["factory:ready"]
    assert rows(world, "claim") == []


def test_a_dispatch_omnigent_refuses_rolls_back(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    action = world.action(n, "build")
    world.omnigent.fail("POST", "/v1/sessions", status=500)
    foreman = world.session("foreman")
    assert world.refused("factory_dispatch", foreman, action_id=action["action_id"]) == (
        "unavailable"
    )
    assert world.labels(n) == ["factory:ready"]
    assert world.brain.store.live_claim(n) is None
    [unclaim] = rows(world, "unclaim")
    assert unclaim["detail"]["by"] == "dispatch"
    assert unclaim["to_state"] == "ready"
    said = world.comments(n)[-1]
    assert "Released the builder's claim: the dispatch failed: " in said
    assert "Back to `ready`." in said
    saved = world.brain.store.action(action["action_id"])
    assert saved is not None and saved["session"] is None


def test_a_first_message_that_fails_rolls_back(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    action = world.action(n, "build")
    world.omnigent.fail("POST", "/v1/sessions/[^/]+/events", status=500)
    foreman = world.session("foreman")
    assert world.refused("factory_dispatch", foreman, action_id=action["action_id"]) == (
        "unavailable"
    )
    [made] = [s for s in world.omnigent.state.sessions.values() if s["title"] == "acme:builder:#1"]
    assert made["archived"] is True
    assert not os.path.exists(made["workspace"])
    assert world.labels(n) == ["factory:ready"]
    assert world.brain.store.live_claim(n) is None
    out = dispatched(world, action)
    assert out["title"] == "acme:builder:#1"
    assert created(world)[-1]["git"]["branch_name"] == f"{BRANCH}-2"
    assert world.labels(n) == ["factory:building", "role:builder"]


# reconcile


def _orphan_claim(world: World, n: int) -> str:
    claim = world.brain.store.claim(
        item=n,
        lane="build",
        role="builder",
        from_state="ready",
        to_state="building",
        detail={"action": "act_gone"},
    )
    assert claim is not None
    return claim


def test_reconcile_rolls_back_a_dispatch_stopped_midway(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    tick(world)
    claim = _orphan_claim(world, n)
    world.brain.tracker.set_state(n, "building", expect="ready")
    world.brain.tracker.set_role(n, "builder")
    made = world.session("builder", item=n, running=False, **{"aif.claim": claim})
    bound = world.issue("Add a farewell", "ready")
    world.dispatch(bound, "build")
    assert world.brain.dispatcher.reconcile() == 1
    assert world.omnigent.state.sessions[made]["archived"] is True
    assert world.labels(n) == ["factory:ready"]
    assert world.brain.store.live_claim(n) is None
    assert world.brain.store.live_claim(bound) is not None
    unclaim = world.brain.store.ledger(n)[-1]
    assert unclaim["event"] == "unclaim"
    assert unclaim["detail"] == {"reason": RESTARTED, "by": "dispatch"}
    assert f"Released the builder's claim: {RESTARTED}. Back to `ready`." in world.comments(n)[-1]
    assert world.brain.dispatcher.reconcile() == 0


def test_reconcile_before_the_labels_moved(world: World) -> None:
    n = world.issue("Add a greeting", "ready")
    tick(world)
    _orphan_claim(world, n)
    assert world.brain.dispatcher.reconcile() == 1
    assert world.labels(n) == ["factory:ready"]
    assert world.brain.store.live_claim(n) is None
    assert "Back to" not in world.comments(n)[-1]


# chain kicks


def kicks(world: World) -> list[dict[str, Any]]:
    return [row["detail"] for row in rows(world, "kick")]


def test_a_move_kicks_the_tick(world: World) -> None:
    start_tick(world)
    n, _ = world.built()
    [kick] = kicks(world)
    runs = world.omnigent.state.runs[world.tasks["tick"]]
    assert kick == {
        "reason": "#1 moved to in-review",
        "item": n,
        "run": runs[0]["id"],
        "retry": False,
    }
    assert rows(world, "kick")[0]["item"] is None
    world.dispatch(n, "review")
    assert len(kicks(world)) == 1


def test_one_kick_a_minute(world: World) -> None:
    start_tick(world)
    kicker = world.brain.kicker
    assert kicker.kick("#1 moved to in-review", 1) == "kicked"
    [run] = world.omnigent.state.runs[world.tasks["tick"]]
    world.omnigent.settle_run(run["id"], "succeeded")
    held = kicker.kick("#2 moved to in-review", 2)
    assert held == "held: one kick a minute; retrying in 2 minutes"
    assert kicker.kick("#3 moved to in-review", 3) == "held: one kick a minute"
    assert kicker.due() is None
    world.clock.advance(minutes=2)
    assert kicker.due() == "kicked"
    assert kicks(world)[-1]["reason"] == "#2 moved to in-review"
    assert kicks(world)[-1]["retry"] is True
    assert kicker.due() is None


def test_a_running_tick_holds_the_kick(world: World) -> None:
    start_tick(world)
    kicker = world.brain.kicker
    assert kicker.kick("#1 moved to in-review", 1) == "kicked"
    world.clock.advance(minutes=1)
    held = kicker.kick("#2 moved to in-review", 2)
    assert held == "held: the tick is still running; retrying in 2 minutes"
    world.clock.advance(minutes=2)
    assert kicker.due() == "held: the tick is still running"
    assert kicker.due() is None
    assert len(kicks(world)) == 1


def test_no_kick_while_paused_or_killed(world: World) -> None:
    kicker = world.brain.kicker
    assert kicker.kick("#1 moved to in-review", 1) == "paused"
    start_tick(world)
    world.brain.store.set_kill("drain", "a restart", "test")
    assert kicker.kick("#1 moved to in-review", 1) == "killed"
    world.brain.store.clear_kill("test")
    world.omnigent.fail("POST", "/v1/scheduled-tasks/[^/]+/run", status=500)
    assert kicker.kick("#1 moved to in-review", 1).startswith("failed: ")
    assert kicks(world) == []


def test_no_kick_with_chain_kick_off(tmp_path: Path) -> None:
    with make_world(tmp_path, acme(LEAN, {"brain": {"chain_kick": False}})) as world:
        start_tick(world)
        world.built()
        assert world.brain.kicker.kick("#1 moved to in-review", 1) == "off"
        assert kicks(world) == []


# the names


@pytest.mark.parametrize(
    ("text", "slugged"),
    [
        ("Add a greeting", "add-a-greeting"),
        ("Fix: the /api/v2 route (again!)", "fix-the-api-v2-route-again"),
        ("Café menu", "cafe-menu"),
        ("!!!", "item"),
        (
            "A very long title that goes on and on past forty characters",
            "a-very-long-title-that-goes-on-and-on-pa",
        ),
        ("Exactly forty characters long, then more", "exactly-forty-characters-long-then-more"),
    ],
)
def test_slug(text: str, slugged: str) -> None:
    assert slug(text) == slugged


@pytest.mark.parametrize(
    ("role", "lane", "sha", "attempt", "named"),
    [
        ("builder", "build", None, 1, "acme:builder:#42"),
        ("builder", "resume", SHA, 1, "acme:builder:#42:r1"),
        ("builder", "conflict", SHA, 2, "acme:builder:#42:c2"),
        ("builder", "rework", None, 3, "acme:builder:#42:w3"),
        ("reviewer", "review", SHA, 2, "acme:reviewer:#42@3f9c2b1"),
        ("ci_medic", "ci_fix", SHA, 1, "acme:ci_medic:#42@3f9c2b1"),
        ("release", "merge", SHA, 1, "acme:release:#42@3f9c2b1"),
    ],
)
def test_title(role: str, lane: str, sha: str | None, attempt: int, named: str) -> None:
    assert title(acme(), role, 42, lane, sha, attempt) == named


def test_check_branch() -> None:
    assert check_branch("review", 57, SHA, "review", 1) == "review/57-3f9c2b1"
    assert check_branch("review", 57, SHA, "security", 1) == "review/57-3f9c2b1-security"
    assert check_branch("test", 57, SHA, "test", 2) == "test/57-3f9c2b1-2"


def test_attempts() -> None:
    at = datetime(2026, 12, 7, 15, tzinfo=UTC)
    done = [
        Dispatch("review", at, SHA, "review"),
        Dispatch("review", at, NEW, "review"),
        Dispatch("review", at, SHA, "security"),
        Dispatch("build", at, None, None),
    ]
    assert attempt_of(done, "review", SHA, "review") == 2
    assert attempt_of(done, "review", "f" * 40, "review") == 1
    assert attempt_of(done, "build", None, None) == 2
    assert attempt_of(done, "resume", None, None) == 1
    ledger = [
        {"event": "claim", "at": at, "sha": SHA, "detail": {"lane": "review", "check": "review"}},
        {"event": "dispatch", "at": at, "sha": SHA, "detail": {"lane": "review"}},
    ]
    assert claimed(ledger) == [Dispatch("review", at, SHA, "review")]
