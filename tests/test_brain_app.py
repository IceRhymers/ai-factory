"""The Brain v1 (m2-plan.md, T3): its status and reason, its automations, and
its server, against the fake Omnigent and GitHub."""

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ai_factory.brain.app import create_app
from ai_factory.brain.automations import M4_KEYS, schedule_text
from ai_factory.brain.config import Config
from ai_factory.brain.service import Brain
from ai_factory.brain.status import Facts, decide
from ai_factory.cli.status import status_lines
from ai_factory.clients.tokens import installation_token
from ai_factory.provision import host as fh
from ai_factory.provision import registration
from ai_factory.provision.paths import Paths
from ai_factory.provision.registration import Registration
from ai_factory.render.context import agent_name, roles
from ai_factory.spec import FactorySpec, load
from ai_factory.spec.resolve import automations

from fakes.brain import FakeBrain, Listener
from fakes.github import FakeGitHub
from fakes.omnigent import TASK_DEFAULTS, Agent, FakeOmnigent

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"
MONO = "acme/acme-monorepo"
FACTORY = "acme/acme-factory"
HOST_ID = "0123456789abcdef0123456789abcdef"
BASE = "http://127.0.0.1:6790"
CHANGE = {"X-AIF-Request": "1"}


# the status


@pytest.mark.parametrize(
    ("facts", "status", "reason"),
    [
        (Facts(kill="drain", in_turn=2), "draining", "2 sessions still running"),
        (Facts(kill="drain"), "draining", "safe to restart"),
        (Facts(kill="soft", kill_reason="spend", down=["x"]), "killed", "soft kill: spend"),
        (Facts(kill="hard"), "killed", "hard kill"),
        (Facts(down=["Omnigent: refused"], degraded=["app: 401"]), "down", "Omnigent: refused"),
        (Facts(degraded=["app: 401", "principal: 400"]), "degraded", "app: 401; principal: 400"),
        (Facts(held=["the control issue says halt"]), "held", "the control issue says halt"),
        (
            Facts(counts={"building": 1, "in-review": 1, "ready": 3}, notices=1),
            "running",
            "1 building, 1 in review",
        ),
        (Facts(in_turn=1), "running", "1 session in a turn"),
        (Facts(notices=1, questions=2), "waiting", "1 notice and 2 questions open"),
        (Facts(questions=1), "waiting", "1 question open"),
        (Facts(), "idle", "no ready items"),
        (Facts(counts={"ready": 2}, tick_on=False), "idle", "2 ready; the tick is off"),
        (Facts(counts={"ready": 1}), "idle", "1 ready, for the next tick"),
    ],
)
def test_the_status_and_its_reason(facts: Facts, status: str, reason: str) -> None:
    assert decide(facts) == (status, reason)


@pytest.mark.parametrize(
    ("rrule", "text"),
    [
        ("FREQ=MINUTELY;INTERVAL=15", "every 15 min"),
        ("RRULE:FREQ=MINUTELY", "every minute"),
        ("FREQ=HOURLY", "hourly"),
        ("FREQ=HOURLY;INTERVAL=4", "every 4 h"),
        ("FREQ=DAILY;BYHOUR=3;BYMINUTE=0", "daily 03:00"),
        ("FREQ=DAILY;INTERVAL=2", "every 2 days"),
        ("FREQ=WEEKLY;BYDAY=MO,TH;BYHOUR=10;BYMINUTE=30", "weekly Mon, Thu 10:30"),
        ("FREQ=YEARLY", "FREQ=YEARLY"),
        ("FREQ=HOURLY;INTERVAL=x", "FREQ=HOURLY;INTERVAL=x"),
    ],
)
def test_schedules_as_the_page_shows_them(rrule: str, text: str) -> None:
    assert schedule_text(rrule) == text


# a Brain against the fakes


@dataclass
class World:
    spec: FactorySpec
    paths: Paths
    omnigent: FakeOmnigent
    github: FakeGitHub
    brain: Brain
    tasks: dict[str, str]
    """The automations' task ids, by key."""
    agents: dict[str, str]
    """The roles' agent ids, by role."""


def _spec() -> FactorySpec:
    spec = load(ACME).spec
    assert spec is not None
    return spec


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    spec = _spec()
    paths = Paths("acme", tmp_path / "home", "darwin")
    path = fh.config_path(paths)
    path.parent.mkdir(parents=True)
    path.write_text(fh.config_text(spec, paths, None, HOST_ID))
    omnigent = FakeOmnigent()
    omnigent.connect(spec.omnigent.host, HOST_ID)
    agents = {}
    for name, role in roles(spec).items():
        if role.enabled:
            agent_id = f"agent_{name}"
            agents[name] = agent_id
            data = {"id": agent_id, "object": "agent", "name": agent_name(spec, name)}
            omnigent.state.agents[agent_id] = Agent(data, "")
    tasks = {}
    for automation in automations(spec):
        task_id = f"task_{automation.key}"
        tasks[automation.key] = task_id
        omnigent.state.tasks[task_id] = {
            **TASK_DEFAULTS,
            "id": task_id,
            "object": "scheduled_task",
            "name": f"acme:{automation.key}",
            "agent_id": agents[automation.role],
            "rrule": automation.rrule,
            "state": "paused",
            "next_run_at": None,
            "prompt": "run",
        }
    github = FakeGitHub()
    github.add_user("alice")
    github.add_org("acme", owners=("alice",))
    github.add_repo(MONO)
    github.add_repo(FACTORY)
    app_id, key = github.add_app("acme-factory", "acme")
    installation = github.install(app_id, "acme", [MONO, FACTORY])
    token = installation_token(
        app_id, key, installation, [MONO, FACTORY], transport=github.transport
    )
    found = Registration("acme", tmp_path / "acme-factory", BASE)
    registration.register(paths, found)
    config = Config(paths, spec, {}, found, f"sqlite:///{tmp_path / 'brain.db'}")
    transports = {
        "omnigent": omnigent.transport,
        "github": github.transport,
        "brain": FakeBrain(lambda _: None).transport,
    }
    brain = Brain(config, transports=transports, token=lambda: token.value)
    yield World(spec, paths, omnigent, github, brain, tasks, agents)
    brain.close()


@pytest.fixture
def client(world: World) -> Iterator[TestClient]:
    with TestClient(create_app(world.brain, loops=False), base_url=BASE) as client:
        yield client


def test_an_idle_factory(world: World, client: TestClient) -> None:
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["factory"] == "acme"
    status = client.get("/api/status").json()
    assert (status["status"], status["reason"]) == ("idle", "no ready items")
    assert status["spend"] is None
    assert status["killed"] is None
    assert [a["key"] for a in status["automations"]] == [a.key for a in automations(world.spec)]
    tick = next(a for a in status["automations"] if a["key"] == "tick")
    assert (tick["state"], tick["schedule"], tick["later"]) == ("paused", "every 15 min", None)
    for automation in status["automations"]:
        assert (automation["later"] is not None) == (automation["key"] in M4_KEYS)
    history = client.get("/api/status/history").json()
    assert [(h["status"], h["reason"]) for h in history] == [("idle", "no ready items")]


def test_ready_items_wait_for_the_tick(world: World, client: TestClient) -> None:
    world.github.add_issue(MONO, "one", labels=["factory:ready"], by="alice")
    world.github.add_issue(MONO, "two", labels=["factory:ready"], by="alice")
    world.brain.observe()
    status = client.get("/api/status").json()
    assert (status["status"], status["reason"]) == ("idle", "2 ready; the tick is off")
    assert status["items"]["ready"] == 2
    assert client.put(
        "/api/automations/tick/state", json={"state": "active"}, headers=CHANGE
    ).is_success
    assert world.omnigent.state.tasks[world.tasks["tick"]]["state"] == "active"
    status = client.get("/api/status").json()
    assert status["reason"] == "2 ready, for the next tick"


def test_sessions_in_a_turn_and_questions(world: World, client: TestClient) -> None:
    builder = world.agents["builder"]
    busy = world.omnigent.add_session("busy", agent_id=builder)
    world.omnigent.state.sessions[busy]["status"] = "running"
    asking = world.omnigent.add_session("asking", agent_id=builder)
    world.omnigent.state.sessions[asking].update(
        status="running", pending_elicitations=[{"id": "e1"}]
    )
    seen = world.brain.observe()
    assert (seen.status, seen.reason) == ("running", "1 session in a turn")
    assert (seen.in_turn, seen.questions) == (1, 1)
    world.omnigent.state.sessions[busy]["status"] = "idle"
    seen = world.brain.observe()
    assert (seen.status, seen.reason) == ("waiting", "1 question open")


def test_an_offline_host_is_down_but_healthy(world: World, client: TestClient) -> None:
    world.omnigent.connect(world.spec.omnigent.host, HOST_ID, online=False)
    world.brain.observe()
    assert client.get("/healthz").status_code == 200
    status = client.get("/api/status").json()
    assert (status["status"], status["reason"]) == ("down", "Omnigent host acme offline")


def test_omnigent_down_fails_the_health_check(world: World, client: TestClient) -> None:
    world.omnigent.fail("GET", "/v1/info", times=10, status=None)
    seen = world.brain.observe()
    assert seen.status == "down"
    assert seen.reason.startswith("Omnigent: ")
    health = client.get("/healthz")
    assert health.status_code == 503
    assert set(health.json()["failures"]) == {"omnigent"}
    assert client.get("/").status_code == 200


def test_switching_and_running_an_automation(world: World, client: TestClient) -> None:
    said = client.put("/api/automations/janitor/state", json={"state": "active"}, headers=CHANGE)
    assert said.status_code == 200
    assert said.json()["state"] == "active"
    ran = client.post("/api/automations/janitor/run", headers=CHANGE)
    assert ran.status_code == 202
    assert ran.json()["triggered"] is True
    assert [r["event"] for r in world.brain.store.recent()] == ["automation_run", "automation"]
    off = client.put("/api/automations/janitor/state", json={"state": "paused"}, headers=CHANGE)
    assert off.json()["state"] == "paused"


def test_what_the_api_refuses(world: World, client: TestClient) -> None:
    intake = client.put("/api/automations/intake/state", json={"state": "active"}, headers=CHANGE)
    assert intake.status_code == 409
    assert "later (M4)" in intake.json()["detail"]
    assert client.post("/api/automations/clarify/run", headers=CHANGE).status_code == 409
    assert client.post("/api/automations/nope/run", headers=CHANGE).status_code == 404
    bad = client.put("/api/automations/tick/state", json={"state": "on"}, headers=CHANGE)
    assert bad.status_code == 409
    assert client.put("/api/automations/tick/state", json={}, headers=CHANGE).status_code == 422
    assert client.get("/api/status/history?since=yesterday").status_code == 422
    del world.omnigent.state.tasks[world.tasks["release"]]
    assert client.post("/api/automations/release/run", headers=CHANGE).status_code == 404
    assert all(t["state"] == "paused" for t in world.omnigent.state.tasks.values())


def test_while_killed_a_switch_changes_the_snapshot(world: World, client: TestClient) -> None:
    world.brain.store.set_kill("soft", "spend", "aif")
    on = client.put("/api/automations/tick/state", json={"state": "active"}, headers=CHANGE)
    assert on.json()["state"] == "active"
    assert world.omnigent.state.tasks[world.tasks["tick"]]["state"] == "paused"
    assert world.brain.store.snapshot() == {"tick": "active"}
    ran = client.post("/api/automations/tick/run", headers=CHANGE)
    assert ran.status_code == 409
    status = client.get("/api/status").json()
    assert (status["status"], status["reason"]) == ("killed", "soft kill: spend")
    assert "disabled" in client.get("/").text


def test_the_guards(world: World) -> None:
    app = create_app(world.brain, loops=False)
    with TestClient(app, base_url="http://evil.example.com") as rebound:
        assert rebound.get("/api/status").status_code == 400
    with TestClient(app, base_url="http://localhost:6790") as local:
        assert local.get("/healthz").status_code == 200
        bare = local.put("/api/automations/tick/state", json={"state": "active"})
        assert bare.status_code == 403
        assert local.post("/api/reload").status_code == 403
    assert world.omnigent.state.tasks[world.tasks["tick"]]["state"] == "paused"


def test_reload_reads_the_applied_spec(world: World, client: TestClient) -> None:
    applied = world.paths.brain_spec
    applied.parent.mkdir(parents=True)
    applied.write_text(ACME.read_text())
    said = client.post("/api/reload", headers=CHANGE)
    assert said.status_code == 200
    assert said.json()["factory"] == "acme"
    assert [r["event"] for r in world.brain.store.recent()] == ["reload"]
    applied.write_text("spec_version: 1\n")
    failed = client.post("/api/reload", headers=CHANGE)
    assert failed.status_code == 500
    assert "isn't valid" in failed.json()["detail"]


def test_the_page(world: World, client: TestClient) -> None:
    world.github.add_issue(MONO, "one", labels=["factory:ready"], by="alice")
    world.brain.observe()
    page = client.get("/")
    assert page.status_code == 200
    text = page.text
    assert "<title>Acme AI Factory: idle</title>" in text
    assert "1 ready; the tick is off" in text
    assert "ready 1" in text
    assert "later (M4)" in text
    assert "not measured until M4" in text
    assert 'data-key="tick"' in text
    assert 'data-key="intake"' not in text
    assert "Other factories" not in text


def test_the_page_lists_the_other_factories(world: World, tmp_path: Path) -> None:
    other = Paths("other", world.paths.home, "darwin")
    registration.register(other, Registration("other", tmp_path / "other", "http://127.0.0.1:6791"))
    gone = Paths("gone", world.paths.home, "darwin")
    registration.register(gone, Registration("gone", tmp_path / "gone", "http://127.0.0.1:6792"))
    listeners = {"127.0.0.1:6791": Listener("other", status="running")}
    world.brain.transports["brain"] = FakeBrain(listeners.get).transport
    with TestClient(create_app(world.brain, loops=False), base_url=BASE) as client:
        text = client.get("/").text
    assert '<a href="http://127.0.0.1:6791">other</a> running' in text
    assert '<a href="http://127.0.0.1:6792">gone</a> down' in text


def test_the_status_loop_runs_at_startup(world: World) -> None:
    with TestClient(create_app(world.brain), base_url=BASE) as client:
        assert client.get("/healthz").status_code == 200
    assert world.brain.last is not None
    assert world.brain.store.status() is not None


def test_a_brain_without_a_login_is_down(world: World, tmp_path: Path) -> None:
    brain = Brain(
        world.brain.config,
        transports={"omnigent": world.omnigent.transport, "github": world.github.transport},
    )
    try:
        seen = brain.observe()
    finally:
        brain.close()
    assert seen.status == "down"
    assert set(seen.failures) == {"tracker"}
    assert seen.reason.startswith("GitHub: ")


def test_a_github_failure_is_down(world: World) -> None:
    world.github.fail("GET", f"/repos/{MONO}/issues", times=10, status=None)
    seen = world.brain.observe()
    assert seen.status == "down"
    assert set(seen.failures) == {"tracker"}


# aif status's text


def test_aif_status_text() -> None:
    status = {
        "factory": "acme",
        "status": "killed",
        "reason": "soft kill: spend",
        "timezone": "America/Chicago",
        "killed": {
            "mode": "soft",
            "reason": "spend",
            "source": "aif",
            "at": "2026-12-07T16:45:00Z",
        },
        "automations": [
            {
                "key": "tick",
                "task_id": "t1",
                "state": "active",
                "schedule": "every 15 min",
                "last_run": {"status": "succeeded", "at": 1796661900},
                "later": None,
            },
            {"key": "intake", "task_id": "t2", "state": "paused", "later": "later (M4)"},
            {"key": "release", "task_id": "t3", "state": "paused", "later": None},
            {"key": "janitor", "task_id": None, "state": "missing", "later": None},
        ],
        "items": {"blocked": 1, "ready": 4, "building": 2},
        "waiting": {"notices": 1, "questions": 2},
        "credentials": [{"key": "app", "status": "ok", "expires_at": None, "owner": None}],
        "brain": BASE,
    }
    assert status_lines(status) == [
        "acme: killed: soft kill: spend",
        "  killed        soft: spend (aif, 10:45)",
        "  automations   tick on (every 15 min, 10:45 ok) · intake later (M4) · release off "
        "· janitor not applied",
        "  items         ready 4 · building 2 · blocked 1",
        "  waiting       1 notice · 2 questions",
        "  credentials   app ok",
        "  spend         not measured until M4",
        f"  brain         {BASE}",
    ]
