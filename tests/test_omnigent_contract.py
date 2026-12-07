"""The Omnigent client against the fake and against a real Omnigent 0.24 server
(D12): the same tests on both, so the fake answers as the real one does.

The real server's tests run with `pytest --omnigent`, as CI does.
"""

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from ai_factory.clients.http import HttpError
from ai_factory.clients.omnigent import ORIGIN, Omnigent, bundle_archive
from ai_factory.render.bundle import INSTRUCTIONS, PERMISSION_MODES, Bundle, bundles
from ai_factory.spec import load

from fakes.omnigent import FakeOmnigent, agent_id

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
    assert info["server_version"].startswith("0.24.")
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


def test_an_agents_id_comes_from_its_name(omnigent: Omnigent) -> None:
    bundle = _bundle()
    created = omnigent.upload_agent(bundle_archive(bundle.files))
    assert created["id"] == agent_id(bundle.name)
    omnigent.delete_agent(created["id"])
    again = omnigent.upload_agent(bundle_archive(bundle.files))
    assert again["id"] == created["id"]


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


def test_a_project_with_no_config(omnigent: Omnigent) -> None:
    empty = omnigent.create_project("mini Plan", {})
    assert empty["config"] == {}
    none = omnigent.create_project("mini Build")
    found = omnigent.project(none["id"])
    assert found is not None
    assert (none["config"] or {}, found["config"] or {}) == ({}, {})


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


def _task(omnigent: Omnigent) -> dict[str, Any]:
    """A task as aif makes one, but with no host or workspace, which a real
    server checks on a connected host."""
    bundle = _bundle()
    agent = omnigent.upload_agent(bundle_archive(bundle.files))
    project = omnigent.create_project("mini Operations")
    return {
        "name": "mini:sweep",
        "prompt": "Sweep once.\nThen stop.\n",
        "rrule": YEARLY,
        "agent_id": agent["id"],
        "timezone": "Europe/London",
        "model_override": "system.ai.gpt-6-1",
        "permission_mode": PERMISSION_MODES[bundle.role.harness],
        "max_cost_usd": 5.0,
        "session_mode": "new",
        "project_id": project["id"],
    }


def test_a_task_reads_back_as_sent(omnigent: Omnigent) -> None:
    task = _task(omnigent)
    created = omnigent.create_scheduled_task(task)
    assert {key: created[key] for key in task} == task
    for key in ("reasoning_effort", "workspace", "base_branch", "host_id"):
        assert created[key] is None, key
    found = omnigent.scheduled_task(created["id"])
    assert found is not None
    assert {key: found[key] for key in task} == task


def test_a_tasks_patch_clears_what_it_sets_null(omnigent: Omnigent) -> None:
    created = omnigent.create_scheduled_task(_task(omnigent))
    cleared = omnigent.update_scheduled_task(
        created["id"],
        {"model_override": None, "max_cost_usd": None, "reasoning_effort": None},
    )
    assert (cleared["model_override"], cleared["max_cost_usd"]) == (None, None)
    assert cleared["prompt"] == created["prompt"]
    unfiled = omnigent.update_scheduled_task(created["id"], {"project_id": None})
    assert unfiled["project_id"] is None

    for null in ("host_id", "agent_id", "workspace"):
        with pytest.raises(HttpError) as raised:
            omnigent.update_scheduled_task(created["id"], {null: None})
        assert raised.value.status == 422, null
        assert f"{null} cannot be null" in raised.value.detail
    with pytest.raises(HttpError) as raised:
        omnigent.update_scheduled_task(created["id"], {"project_id": "proj_missing"})
    assert (raised.value.status, raised.value.code) == (404, "not_found")
    with pytest.raises(HttpError) as raised:
        omnigent.update_scheduled_task(created["id"], {"base_branch": "main"})
    assert (raised.value.status, raised.value.code) == (400, "invalid_input")
    assert "random worktree requires" in raised.value.detail


def test_a_task_runs_no_saved_workflow_unless_sent_one(omnigent: Omnigent) -> None:
    task = _task(omnigent)
    unprompted = {k: v for k, v in task.items() if k != "prompt"}
    for fields, said in (
        (unprompted, "prompt is required unless workflow_id names a saved workflow"),
        ({**task, "workflow_details": "Only bugs"}, "workflow_details needs a saved workflow"),
    ):
        with pytest.raises(HttpError) as raised:
            omnigent.create_scheduled_task(fields)
        assert (raised.value.status, said in raised.value.detail) == (422, True)
    created = omnigent.create_scheduled_task(task)
    assert (created["workflow_id"], created["workflow_details"]) == (None, None)

    # As aif's update sends it.
    reworded = omnigent.update_scheduled_task(
        created["id"], {"prompt": "Sweep twice.\n", "workflow_id": None}
    )
    assert (reworded["prompt"], reworded["workflow_id"]) == ("Sweep twice.\n", None)
    for fields in (
        {"workflow_details": "Only bugs"},
        {"workflow_id": None, "workflow_details": ""},
    ):
        with pytest.raises(HttpError) as raised:
            omnigent.update_scheduled_task(created["id"], fields)
        assert (raised.value.status, raised.value.code) == (400, "invalid_input")
        assert "workflow_details needs a saved workflow" in raised.value.detail


def test_a_tasks_placement_is_checked(omnigent: Omnigent) -> None:
    task = _task(omnigent)
    with pytest.raises(HttpError) as raised:
        omnigent.create_scheduled_task({**task, "base_branch": "main"})
    assert raised.value.status == 422
    assert "random worktree requires" in raised.value.detail
    with pytest.raises(HttpError) as raised:
        omnigent.create_scheduled_task({**task, "workspace": "/tmp"})
    assert (raised.value.status, raised.value.code) == (400, "invalid_input")
    assert "host_id required when workspace is set" in raised.value.detail
    with pytest.raises(HttpError) as raised:
        omnigent.create_scheduled_task({**task, "host_id": "0" * 32, "workspace": "/tmp"})
    assert raised.value.status == 404
    assert "host not found" in raised.value.detail
    with pytest.raises(HttpError) as raised:
        omnigent.create_scheduled_task({**task, "project_id": "proj_missing"})
    assert (raised.value.status, raised.value.code) == (404, "not_found")
    with pytest.raises(HttpError) as raised:
        omnigent.create_scheduled_task({**task, "permission_mode": "full-auto"})
    assert (raised.value.status, raised.value.code) == (400, "invalid_input")
    other = "full-access" if task["permission_mode"] == "bypassPermissions" else "bypassPermissions"
    with pytest.raises(HttpError) as raised:
        omnigent.create_scheduled_task({**task, "permission_mode": other})
    assert (raised.value.status, raised.value.code) == (400, "invalid_input")
    assert "is not supported for" in raised.value.detail
    assert omnigent.scheduled_tasks() == []


def test_unknown_ids_are_none(omnigent: Omnigent) -> None:
    assert omnigent.agent("agent_missing") is None
    assert omnigent.project("proj_missing") is None
    assert omnigent.scheduled_task("task_missing") is None


def test_interrupting_an_unknown_session(omnigent: Omnigent) -> None:
    with pytest.raises(HttpError) as raised:
        omnigent.interrupt("conv_missing")
    assert (raised.value.status, raised.value.code) == (404, "not_found")


def test_an_unknown_session(omnigent: Omnigent) -> None:
    assert omnigent.session("conv_missing") is None
    calls = (
        lambda: omnigent.child_sessions("conv_missing"),
        lambda: omnigent.send_message("conv_missing", "Go."),
        lambda: omnigent.resolve_elicitation("conv_missing", "elicit_missing", {"Q?": "A"}),
    )
    for call in calls:
        with pytest.raises(HttpError) as raised:
            call()
        assert (raised.value.status, raised.value.code) == (404, "not_found")
    assert omnigent.sessions(agent_name="mini-builder", children=True) == []


def test_a_tasks_runs(omnigent: Omnigent) -> None:
    created = omnigent.create_scheduled_task(_task(omnigent))
    assert omnigent.scheduled_task_runs(created["id"]) == []
    first = omnigent.run_scheduled_task(created["id"])
    assert (first["triggered"], first["id"]) == (True, created["id"])
    omnigent.update_scheduled_task(created["id"], {"state": "paused"})
    second = omnigent.run_scheduled_task(created["id"])
    runs = omnigent.scheduled_task_runs(created["id"])
    # Newest first; two runs made in the same instant may come either way.
    assert sorted(r["id"] for r in runs) == sorted([second["run_id"], first["run_id"]])
    for run in runs:
        assert run["scheduled_task_id"] == created["id"]
        assert run["status"] in ("scheduled", "starting", "running", "failed", "skipped")
        for key in ("conversation_id", "scheduled_at", "finished_at", "error_code"):
            assert key in run, key
    [newest] = omnigent.scheduled_task_runs(created["id"], newest=1)
    assert newest["id"] == runs[0]["id"]
    for call in (omnigent.run_scheduled_task, omnigent.scheduled_task_runs):
        with pytest.raises(HttpError) as raised:
            call("0" * 32)
        assert (raised.value.status, raised.value.code) == (404, "not_found")


def test_an_empty_inbox(omnigent: Omnigent) -> None:
    assert omnigent.inbox_items() == []
    assert omnigent.inbox_items(status=["unread", "done"], created_after=0) == []
    with pytest.raises(HttpError) as raised:
        omnigent.inbox_items(status=["pressed"])
    assert raised.value.status == 422
    with pytest.raises(HttpError) as raised:
        omnigent.resolve_inbox_item("0" * 32, "already_done")
    assert (raised.value.status, raised.value.code) == (404, "not_found")
    with pytest.raises(HttpError) as raised:
        omnigent.resolve_inbox_item("0" * 32, "action_taken")
    assert raised.value.status == 422
    assert "resolution_action goes only with" in raised.value.detail


def test_an_unknown_hosts_worktrees(omnigent: Omnigent) -> None:
    with pytest.raises(HttpError) as raised:
        omnigent.worktrees("0" * 32, "/tmp")
    assert raised.value.status == 404
    assert "host not found" in raised.value.detail


def test_a_workers_session_create_is_checked(omnigent: Omnigent) -> None:
    agent = omnigent.upload_agent(bundle_archive(_bundle().files))
    project = omnigent.create_project("mini Build")
    fields = {
        "agent_id": agent["id"],
        "title": "mini:builder:#7",
        "project_id": project["id"],
        "labels": {"aif.factory": "mini", "aif.item": "7"},
    }
    created = omnigent.create_session(fields)
    assert created["project_id"] == project["id"]
    assert {k: v for k, v in created["labels"].items() if k.startswith("aif.")} == {
        "aif.factory": "mini",
        "aif.item": "7",
    }
    assert any(key.startswith("omnigent.") for key in created["labels"])
    [listed] = omnigent.sessions(agent_id=agent["id"])
    assert (listed["pending_elicitations_count"], listed["background_work_running"]) == (0, False)
    assert {"pending_elicitations", "background_task_count", "kind"}.isdisjoint(listed)
    assert (listed["agent_name"], listed["project_id"]) == (agent["name"], project["id"])
    read = omnigent.session(created["id"])
    assert read is not None and {"pending_elicitations", "background_task_count"} <= set(read)
    build = {"branch_name": "factory/7-x", "base_branch": "origin/main"}
    refusals: dict[str, tuple[dict[str, Any], int, str]] = {
        "a git block with no host": ({"git": build}, 422, "git worktree creation requires host_id"),
        "a base for an existing branch": (
            {"git": {"branch_name": "x", "base_branch": "main", "existing_branch": True}},
            422,
            "base_branch cannot be set when existing_branch is true",
        ),
        "both existing": (
            {"git": {"branch_name": "x", "existing_branch": True, "existing_worktree": True}},
            422,
            "existing_branch and existing_worktree cannot both be true",
        ),
        "a host with no workspace": ({"host_id": "0" * 32}, 400, "workspace required"),
        "a label that isn't a string": ({"labels": {"aif.item": 7}}, 422, "valid string"),
    }
    for case, (extra, status, said) in refusals.items():
        with pytest.raises(HttpError) as raised:
            omnigent.create_session({"agent_id": agent["id"], **extra})
        assert (raised.value.status, said in raised.value.detail) == (status, True), case
    with pytest.raises(HttpError) as raised:
        omnigent.create_session({"agent_id": agent["id"], "project_id": "proj_missing"})
    assert (raised.value.status, raised.value.code) == (404, "not_found")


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


def test_workspaces_on_the_fake(tmp_path: Path) -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    task = _task(client)
    online = fake.add_host("box")
    offline = fake.add_host("away", online=False)
    real = tmp_path / "clone"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    (tmp_path / "file").write_text("")
    placed = {"host_id": online, "workspace": str(link), "base_branch": "main"}

    created = client.create_scheduled_task({**task, **placed})
    assert created["workspace"] == os.path.realpath(real)
    refusals = {
        "relative": ({"host_id": online, "workspace": "clone"}, "must be an absolute path"),
        "offline": (
            {"host_id": offline, "workspace": str(real)},
            "host 'away' is offline; reconnect the host and try again",
        ),
        "missing": (
            {"host_id": online, "workspace": str(tmp_path / "gone")},
            f"workspace path does not exist on host 'box': {tmp_path / 'gone'}",
        ),
        "file": (
            {"host_id": online, "workspace": str(tmp_path / "file")},
            f"workspace path is not a directory on host 'box': {tmp_path / 'file'}",
        ),
    }
    for case, (fields, said) in refusals.items():
        with pytest.raises(HttpError) as raised:
            client.create_scheduled_task({**task, **fields})
        assert (raised.value.status, said in raised.value.detail) == (400, True), case
        with pytest.raises(HttpError) as raised:
            client.update_scheduled_task(created["id"], fields)
        assert (raised.value.status, said in raised.value.detail) == (400, True), case
    assert [t["id"] for t in client.scheduled_tasks()] == [created["id"]]


def test_a_tasks_agent_switch_clears_its_settings_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    created = client.create_scheduled_task(_task(client))
    files = dict(_bundle().files)
    files["config.yaml"] = files["config.yaml"].replace("name: mini-", "name: other-", 1)
    other = client.upload_agent(bundle_archive(files))
    assert other["id"] != created["agent_id"]
    switched = client.update_scheduled_task(created["id"], {"agent_id": other["id"]})
    assert (switched["model_override"], switched["permission_mode"]) == (None, None)
    again = client.update_scheduled_task(
        created["id"], {"agent_id": created["agent_id"], "permission_mode": "default"}
    )
    assert (again["agent_id"], again["permission_mode"]) == (created["agent_id"], "default")


def test_a_tasks_saved_workflow_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    task = _task(client)
    created = client.create_scheduled_task(task)
    triage = fake.save_workflow("Triage")
    prefix = "$" if _bundle().role.harness == "codex-native" else "/"
    run = f'{prefix}workflow Run the saved workflow "Triage" (ID {triage}).'

    attached = client.update_scheduled_task(
        created["id"], {"workflow_id": triage, "workflow_details": " Only bugs\n"}
    )
    assert attached["prompt"] == f"{run}\n\nOnly bugs"
    assert (attached["workflow_id"], attached["workflow_details"]) == (triage, "Only bugs")
    refusals = (
        ({"prompt": "Sweep twice.\n"}, "this automation runs a saved workflow"),
        ({"workflow_id": None}, "workflow_id null stops running the saved workflow"),
        ({"workflow_id": triage, "prompt": "Sweep twice.\n"}, "leave out prompt"),
    )
    for fields, said in refusals:
        with pytest.raises(HttpError) as raised:
            client.update_scheduled_task(created["id"], fields)
        assert (raised.value.status, said in raised.value.detail) == (400, True), fields
    resent = client.update_scheduled_task(
        created["id"], {"prompt": attached["prompt"], "max_cost_usd": 2.0}
    )
    assert (resent["workflow_id"], resent["max_cost_usd"]) == (triage, 2.0)
    detached = client.update_scheduled_task(
        created["id"], {"prompt": "Sweep twice.\n", "workflow_id": None}
    )
    assert (detached["prompt"], detached["workflow_id"], detached["workflow_details"]) == (
        "Sweep twice.\n",
        None,
        None,
    )

    unprompted = {k: v for k, v in task.items() if k != "prompt"}
    made = client.create_scheduled_task(
        {**unprompted, "name": "mini:triage", "workflow_id": triage}
    )
    assert (made["prompt"], made["workflow_details"]) == (run, "")
    with pytest.raises(HttpError) as raised:
        client.create_scheduled_task({**task, "workflow_id": triage})
    assert (raised.value.status, "leave out prompt" in raised.value.detail) == (422, True)
    with pytest.raises(HttpError) as raised:
        client.update_scheduled_task(created["id"], {"workflow_id": "0" * 32})
    assert (raised.value.status, raised.value.code) == (404, "not_found")


def test_a_sessions_project_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    agent = client.upload_agent(bundle_archive(_bundle().files))
    project = client.create_project("mini Plan")
    session = fake.add_session("one", agent_id=agent["id"])
    assert (
        client.update_session(session, {"project_id": project["id"]})["project_id"]
        == (project["id"])
    )
    assert [s["id"] for s in client.sessions(project="mini Plan")] == [session]
    with pytest.raises(HttpError) as raised:
        client.update_session(session, {"project_id": None})
    assert (raised.value.status, raised.value.code) == (400, "invalid_input")
    with pytest.raises(HttpError) as raised:
        client.update_session(session, {"project_id": "proj_missing"})
    assert (raised.value.status, raised.value.code) == (404, "not_found")
    assert client.update_session(session, {"project_id": ""})["project_id"] is None


def test_a_running_session_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    agent = client.upload_agent(bundle_archive(_bundle().files))
    held = fake.add_session("held", agent_id=agent["id"])
    brief = fake.add_session("brief", agent_id=agent["id"])
    fake.run_session(held)
    fake.run_session(brief, polls=2)

    def statuses() -> dict[str, str]:
        return {s["title"]: s["status"] for s in client.sessions()}

    assert statuses() == {"held": "running", "brief": "running"}
    assert statuses() == {"held": "running", "brief": "running"}
    assert statuses() == {"held": "running", "brief": "idle"}
    client.interrupt(held)
    assert statuses() == {"held": "idle", "brief": "idle"}
    assert fake.interrupts == [held]


def test_a_session_tree_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    agent = client.upload_agent(bundle_archive(_bundle().files))
    root = fake.add_session("root", agent_id=agent["id"], labels={"aif.item": "7"})
    child = fake.add_session("child", agent_id=agent["id"], parent=root)
    grandchild = fake.add_session("grandchild", agent_id=agent["id"], parent=child)
    found = client.session(root)
    assert found is not None
    assert (found["labels"], found["pending_elicitations"]) == ({"aif.item": "7"}, [])
    assert [s["id"] for s in client.sessions()] == [root]
    assert len(client.sessions(children=True)) == 3
    assert [s["id"] for s in client.sessions(agent_name=agent["name"])] == [root]
    assert client.sessions(agent_name="someone-else", children=True) == []
    tree = client.child_sessions(root)
    assert [(s["id"], s["parent_session_id"], s["depth"]) for s in tree] == [
        (child, root, 1),
        (grandchild, child, 2),
    ]
    client.update_session(child, {"archived": True})
    assert client.child_sessions(root) == []


def test_an_ask_and_a_message_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    agent = client.upload_agent(bundle_archive(_bundle().files))
    session = fake.add_session("worker", agent_id=agent["id"])
    client.send_message(session, "Build item 7.")
    assert fake.messages == [(session, "Build item 7.")]
    asked = fake.ask(session, {"Which colour?": ["blue", "red"]})
    found = client.session(session)
    assert found is not None
    [pending] = found["pending_elicitations"]
    assert pending["elicitation_id"] == asked
    assert pending["params"]["ask_user_question"]["questions"][0]["question"] == "Which colour?"
    client.resolve_elicitation(session, asked, {"Which colour?": "blue"})
    assert fake.answers == [(session, asked, {"Which colour?": "blue"})]
    again = client.session(session)
    assert again is not None
    assert again["pending_elicitations"] == []


def test_the_inbox_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    agent = client.upload_agent(bundle_archive(_bundle().files))
    foreman = fake.add_session("foreman", agent_id=agent["id"])
    gate = fake.post_inbox(
        foreman, title="Merge #12?", topic="mini:gate:12", actions=["Approve", "Send back"]
    )
    other = fake.post_inbox(foreman, title="A credential", topic="mini:credential:github")
    assert [i["id"] for i in client.inbox_items()] == [other, gate]
    fake.press(gate, 1)
    [pressed] = client.inbox_items(status=["done"])
    assert (pressed["id"], pressed["resolution"], pressed["resolution_action"]) == (
        gate,
        "action_taken",
        1,
    )
    closed = client.resolve_inbox_item(other, "already_done")
    assert (closed["status"], closed["resolution"]) == ("done", "already_done")
    assert client.inbox_items(status=["unread"]) == []
    with pytest.raises(HttpError) as raised:
        client.resolve_inbox_item(gate, "action_taken", action=2)
    assert (raised.value.status, raised.value.code) == (400, "invalid_input")
    for n in range(120):
        fake.post_inbox(foreman, title=f"note {n}", topic=f"mini:note:{n}")
    fake.requests.clear()
    assert len(client.inbox_items()) == 122
    assert fake.calls() == ["GET /v1/inbox/items"] * 2


def test_runs_and_worktrees_on_the_fake() -> None:
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    created = client.create_scheduled_task(_task(client))
    run = client.run_scheduled_task(created["id"])
    fake.settle_run(run["run_id"], "succeeded", conversation_id="conv_1")
    [done] = client.scheduled_task_runs(created["id"])
    assert (done["status"], done["conversation_id"]) == ("succeeded", "conv_1")
    assert done["finished_at"] is not None

    host = fake.add_host("box")
    away = fake.add_host("away", online=False)
    fake.add_worktree(host, "/clone", "/clone", "main")
    fake.add_worktree(host, "/clone", "/clone-worktrees/aif-item-7", "aif/item-7")
    trees = client.worktrees(host, "/clone")
    assert [(t["branch"], t["is_main"]) for t in trees] == [("main", True), ("aif/item-7", False)]
    for host_id, status in ((host, 400), (away, 409)):
        with pytest.raises(HttpError) as raised:
            client.worktrees(host_id, "/elsewhere" if host_id == host else "/clone")
        assert raised.value.status == status


def test_a_workers_worktree_on_the_fake(tmp_path: Path) -> None:
    """As spike T0 found on 0.24: the worktree at `<clone>-worktrees/<branch
    with / as ->` is the session's workspace; an archive with `delete_worktree`
    removes it and keeps the branch, which `existing_branch` takes again."""
    fake = FakeOmnigent()
    client = Omnigent(fake.base_url, transport=fake.transport)
    agent = client.upload_agent(bundle_archive(_bundle().files))
    host = fake.add_host("box")
    clone = tmp_path / "clone"
    clone.mkdir()
    fake.add_worktree(host, str(clone), str(clone), "main")
    place = {"agent_id": agent["id"], "host_id": host, "workspace": str(clone)}
    build = {"branch_name": "factory/7-x", "base_branch": "origin/main"}

    session = client.create_session({**place, "git": build})
    tree = f"{clone}-worktrees/factory-7-x"
    assert session["workspace"] == tree
    assert os.path.isdir(tree)
    [_, made] = client.worktrees(host, str(clone))
    assert (made["path"], made["branch"]) == (tree, "factory/7-x")
    with pytest.raises(HttpError) as raised:
        client.create_session({**place, "git": build})
    assert raised.value.status == 400
    assert "a branch named 'factory/7-x' already exists" in raised.value.detail
    bound = client.create_session(
        {
            **place,
            "workspace": tree,
            "git": {"branch_name": "factory/7-x", "existing_worktree": True},
        }
    )
    assert bound["workspace"] == tree

    client.update_session(session["id"], {"archived": True, "delete_worktree": True})
    assert not os.path.exists(tree)
    assert [t["branch"] for t in client.worktrees(host, str(clone))] == ["main"]
    again = client.create_session(
        {**place, "git": {"branch_name": "factory/7-x", "existing_branch": True}}
    )
    assert again["workspace"] == tree
    with pytest.raises(HttpError) as raised:
        client.create_session({**place, "git": {"branch_name": "nope", "existing_branch": True}})
    assert raised.value.status == 400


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
