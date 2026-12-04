"""The Omnigent client against the fake and against a real Omnigent 0.23 server
(D12): the same tests on both, so the fake answers as the real one does.

The real server's tests run with `pytest --omnigent`, as CI does.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest

from ai_factory.clients.http import HttpError
from ai_factory.clients.omnigent import ORIGIN, Omnigent, bundle_archive
from ai_factory.render.bundle import INSTRUCTIONS, Bundle, bundles
from ai_factory.spec import load

from fakes.omnigent import FakeOmnigent

MINIMAL = Path(__file__).parent / "fixtures" / "specs" / "valid" / "minimal.yaml"
YEARLY = "FREQ=YEARLY;BYMONTH=2;BYMONTHDAY=29;BYHOUR=3;BYMINUTE=0"
"""29 February, 03:00: the next run is years away."""


def _bundle() -> Bundle:
    spec = load(MINIMAL).spec
    assert spec is not None
    return bundles(spec, MINIMAL.parent)[0]


def _wipe(client: Omnigent) -> None:
    """Everything the tests made on the shared server, tasks first."""
    for task in client.scheduled_tasks():
        client.delete_scheduled_task(task["id"])
    for agent in client.agents():
        client.delete_agent(agent["id"], force=True)
    for project in client.projects():
        client.delete_project(project["id"])


@pytest.fixture(params=["fake", pytest.param("real", marks=pytest.mark.omnigent_server)])
def omnigent(request: pytest.FixtureRequest) -> Iterator[Omnigent]:
    if request.param == "fake":
        fake = FakeOmnigent()
        yield Omnigent(fake.base_url, transport=fake.transport)
        return
    client = Omnigent(request.getfixturevalue("omnigent_server"))
    _wipe(client)
    try:
        yield client
    finally:
        _wipe(client)


def test_info(omnigent: Omnigent) -> None:
    info = omnigent.info()
    assert info["server_version"].startswith("0.23.")
    for key in (
        "single_user",
        "automations_enabled",
        "inbox_items_available",
        "archive_worktree_cleanup",
        "scheduled_task_projects",
        "scripted_sessions",
        "session_message_max_chars",
    ):
        assert key in info, key
    assert (info["accounts_enabled"], info["login_url"]) == (False, None)
    assert info["features"]["session_orchestration"] is True
    assert omnigent.http.http.headers["origin"] == ORIGIN


def test_a_fresh_server_has_no_hosts_or_sessions(omnigent: Omnigent) -> None:
    assert omnigent.hosts() == []
    assert omnigent.sessions() == []
    assert omnigent.sessions(project="nothing", include_archived=True) == []


def test_agents(omnigent: Omnigent) -> None:
    bundle = _bundle()
    archive = bundle_archive(bundle.files)
    created = omnigent.upload_agent(archive)
    assert created["name"] == bundle.name
    again = omnigent.upload_agent(archive)
    assert (again["id"], again["version"]) == (created["id"], created["version"])
    assert [a["id"] for a in omnigent.agents()] == [created["id"]]
    found = omnigent.agent(created["id"])
    assert found is not None
    assert found["name"] == bundle.name

    changed = dict(bundle.files)
    changed[INSTRUCTIONS] += "\nOne more line.\n"
    updated = omnigent.upload_agent(bundle_archive(changed))
    assert updated["id"] == created["id"]
    assert updated["version"] == created["version"] + 1

    omnigent.delete_agent(created["id"])
    assert omnigent.agent(created["id"]) is None
    assert omnigent.agents() == []
    with pytest.raises(HttpError) as raised:
        omnigent.delete_agent(created["id"])
    assert (raised.value.status, raised.value.code) == (404, "not_found")


def test_projects(omnigent: Omnigent) -> None:
    config = {"use_worktree": False, "base_branch": "main"}
    created = omnigent.create_project("mini Build", config)
    assert (created["object"], created["name"], created["config"]) == (
        "project",
        "mini Build",
        config,
    )
    with pytest.raises(HttpError) as raised:
        omnigent.create_project("mini Build")
    assert (raised.value.status, raised.value.code) == (409, "already_exists")
    assert [p["id"] for p in omnigent.projects()] == [created["id"]]

    replaced = omnigent.update_project(created["id"], config={"use_worktree": True})
    assert replaced["config"] == {"use_worktree": True}
    renamed = omnigent.update_project(created["id"], name="mini Building")
    assert (renamed["name"], renamed["config"]) == ("mini Building", {"use_worktree": True})

    omnigent.delete_project(created["id"])
    assert omnigent.project(created["id"]) is None
    assert omnigent.projects() == []


def test_scheduled_tasks(omnigent: Omnigent) -> None:
    agent = omnigent.upload_agent(bundle_archive(_bundle().files))
    project = omnigent.create_project("mini Operations")
    task = {
        "name": "mini sweep",
        "prompt": "noop",
        "rrule": YEARLY,
        "agent_id": agent["id"],
        "project_id": project["id"],
    }
    with pytest.raises(HttpError) as raised:
        omnigent.create_scheduled_task({**task, "state": "paused"})
    assert raised.value.status == 422
    assert "extra_forbidden" in raised.value.detail

    created = omnigent.create_scheduled_task(task)
    assert created["state"] == "active"
    assert created["next_run_at"] is not None
    assert (created["agent_id"], created["project_id"]) == (agent["id"], project["id"])
    paused = omnigent.update_scheduled_task(created["id"], {"state": "paused"})
    assert (paused["state"], paused["next_run_at"]) == ("paused", None)
    assert [t["id"] for t in omnigent.scheduled_tasks()] == [created["id"]]

    omnigent.delete_scheduled_task(created["id"])
    assert omnigent.scheduled_task(created["id"]) is None
    assert omnigent.scheduled_tasks() == []


def test_unknown_ids_are_none(omnigent: Omnigent) -> None:
    assert omnigent.agent("agent_missing") is None
    assert omnigent.project("proj_missing") is None
    assert omnigent.scheduled_task("task_missing") is None


# what only the fake can show: a real server's sessions need a host


def test_sessions_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    agent = client.upload_agent(bundle_archive(_bundle().files))
    project = client.create_project("mini Build")
    first = fake.add_session("one", agent_id=agent["id"], project_id=project["id"])
    fake.add_session("two", agent_id=agent["id"])
    assert len(client.sessions(agent_id=agent["id"])) == 2
    assert [s["id"] for s in client.sessions(project="mini Build")] == [first]
    client.update_session(first, {"archived": True, "delete_worktree": True})
    assert [s["title"] for s in client.sessions()] == ["two"]
    assert len(client.sessions(include_archived=True)) == 2

    with pytest.raises(HttpError) as raised:
        client.delete_agent(agent["id"])
    assert (raised.value.status, raised.value.code) == (409, "agent_in_use")
    client.delete_agent(agent["id"], force=True)
    client.delete_session(first)
    assert len(client.sessions(include_archived=True)) == 1
    assert set(fake.origins) == {ORIGIN}


def test_lists_are_read_page_by_page() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    for n in range(250):
        client.create_project(f"project {n:03}")
    fake.requests.clear()
    assert len(client.projects()) == 250
    assert fake.calls() == ["GET /v1/projects"] * 3


def test_bundle_archives_are_the_same_bytes_every_time() -> None:
    files = _bundle().files
    assert bundle_archive(files) == bundle_archive(dict(reversed(list(files.items()))))
