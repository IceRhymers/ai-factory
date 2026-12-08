"""The Omnigent provider, on the command line, against the fake server: the
factory's agents and its tokens, its four projects and Plan's "+", its paused
automations, what stops the plan, pruning, retiring, and doctor's names check
after an apply."""

import hashlib
import os
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from ai_factory.cli import app as cli
from ai_factory.clients.omnigent import Omnigent, bundle_archive
from ai_factory.doctor import checks
from ai_factory.doctor.checks import Doctor
from ai_factory.doctor.system import System
from ai_factory.provision import envfile
from ai_factory.provision import omnigent as fo
from ai_factory.provision.context import Clients, Context
from ai_factory.provision.omnigent import OmnigentProvider
from ai_factory.provision.paths import Paths
from ai_factory.provision.run import Machine
from ai_factory.provision.state import FILE, State
from ai_factory.render.bundle import MCP_TOKEN, Bundle
from ai_factory.render.files import Tree, check
from ai_factory.spec.load import load
from ai_factory.spec.model import FactorySpec

from fakes.omnigent import FakeOmnigent, Json, agent_id

runner = CliRunner()

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme"
HOST_ID = "0123456789abcdef0123456789abcdef"
SERVER = "http://127.0.0.1:6767"
MCP = "AIF_MCP_TOKEN"
CONTROL = "AIF_CONTROL_TOKEN"
PROJECTS = ("Acme · Plan", "Acme · Build", "Acme · Review", "Acme · Operations")
IN_PLAN = ("acme:intake", "acme:clarify")
STARTS = '"+" in Plan starts acme-intake in the clone'
FIRST = [
    "  + agents       acme-foreman  and 12 more",
    f"  + projects     Acme · Plan   and 3 more; {STARTS}",
    "  + automations  acme:tick     and 4 more; paused",
]
REFUSED = {"error": {"code": "invalid_input", "message": "refused"}}
CONVERSATION = "conversation: {enabled: true}"
NO_CONVERSATION = "conversation: {enabled: false}"


@dataclass
class World:
    """acme's factory repo, a home with the factory's clone, and the fake
    server with the factory host online, whose id the state records, as the
    host provider leaves them."""

    root: Path
    home: Path
    fake: FakeOmnigent

    @property
    def spec(self) -> Path:
        return self.root / "factory.yaml"

    @property
    def paths(self) -> Paths:
        return Paths("acme", self.home, "linux")

    @property
    def clone(self) -> Path:
        return self.paths.share / "monorepo"

    @property
    def workspace(self) -> str:
        return os.path.realpath(self.clone)

    def edit(self, old: str, new: str) -> None:
        text = self.spec.read_text()
        assert old in text, old
        self.spec.write_text(text.replace(old, new, 1))

    def clients(self, spec: FactorySpec, profile: str | None = None) -> Clients:
        return Clients(
            spec.identity.databricks.workspace,
            spec.omnigent.server,
            databricks_profile=profile,
            transports={"omnigent": self.fake.transport},
            sleep=lambda _: None,
        )

    def machine(self) -> Machine:
        return Machine(self.home, "linux", [OmnigentProvider()], self.clients, dot=lambda: None)

    def aif(self, *args: str) -> Result:
        return runner.invoke(cli, [*args, "--spec", str(self.spec)], obj=self.machine())

    def rows(self, *args: str) -> list[str]:
        """The plan's rows; none when nothing changes."""
        result = self.aif("plan", *args)
        assert result.exit_code == 0, result.output
        lines = result.stdout.splitlines()
        return lines[lines.index("omnigent") + 1 :] if "omnigent" in lines else []

    def apply(self, *args: str) -> Result:
        return self.aif("apply", "--yes", *args)

    def applied(self, *args: str) -> Result:
        """`apply`, which must succeed."""
        result = self.apply(*args)
        assert result.exit_code == 0, result.output
        return result

    def loaded(self) -> tuple[FactorySpec, Tree]:
        loaded = load(self.spec)
        tree = check(loaded, self.root).tree
        assert loaded.spec is not None and tree is not None
        return loaded.spec, tree

    def bundle(self, name: str) -> Bundle:
        _, tree = self.loaded()
        (found,) = [b for b in tree.bundles if b.name == name]
        return found

    def state(self) -> State:
        return State.load(self.root, "acme")

    def context(self) -> Context:
        spec, tree = self.loaded()
        return Context(spec, self.root, tree, self.state(), self.paths, self.clients(spec))

    def recorded(self, kind: str) -> dict[str, Any]:
        return self.state().resources.get("omnigent", {}).get(kind, {})

    def tokens(self) -> dict[str, str]:
        return envfile.read(self.paths.env)

    def client(self) -> Omnigent:
        """Someone else's client for the server."""
        return Omnigent(SERVER, transport=self.fake.transport)

    def agents(self) -> dict[str, Json]:
        return {a.data["name"]: a.data for a in self.fake.state.agents.values()}

    def projects(self) -> dict[str, Json]:
        return {p["name"]: p for p in self.fake.state.projects.values()}

    def tasks(self) -> dict[str, Json]:
        return {t["name"]: t for t in self.fake.state.tasks.values()}

    def uploaded(self, name: str, token: str) -> bool:
        """Whether the server has the agent's bundle with this `mcp` token."""
        files = self.bundle(name).files
        archive = bundle_archive({p: t.replace(MCP_TOKEN, token) for p, t in files.items()})
        digest = hashlib.sha256(archive).hexdigest()
        return self.fake.state.agents[agent_id(name)].digest == digest

    def writes(self) -> list[str]:
        """The requests that changed something on the server."""
        return [f"{r.method} {r.url.path}" for r in self.fake.requests if r.method != "GET"]

    def names(self) -> list[tuple[str, str, str | None]]:
        """doctor's names check: each finding's result, message and fix."""
        spec, tree = self.loaded()
        system = System(self.root, "alice", listening=lambda host, port: False)
        d = Doctor(
            spec,
            self.root,
            tree,
            self.state(),
            self.paths,
            self.clients(spec),
            system,
            omnigent_read=True,
        )
        return [(f.status, f.message, f.fix) for f in checks.names(d)]


def _host(root: Path) -> None:
    """The state's record of the factory host, as the host provider writes it."""
    state = State.load(root, "acme")
    state.put("host", "host", "acme", {"id": HOST_ID})
    state.save()


@pytest.fixture
def acme(tmp_path: Path) -> World:
    """acme's factory repo, with its factory host connected, before the agents."""
    root = tmp_path / "factory"
    root.mkdir()
    shutil.copy(ACME / "factory.yaml", root / "factory.yaml")
    shutil.copytree(ACME / "roles", root / "roles")
    fake = FakeOmnigent()
    fake.add_host("acme", host_id=HOST_ID)
    world = World(root, tmp_path / "home", fake)
    world.clone.mkdir(parents=True)
    _host(root)
    return world


@pytest.fixture
def applied(acme: World) -> World:
    """acme's agents, projects and automations, made."""
    acme.applied()
    return acme


# the first apply


def test_the_first_plan(acme: World) -> None:
    assert acme.rows() == FIRST
    assert acme.aif("plan").stdout.splitlines()[0] == "acme: 22 to create"
    assert acme.fake.state.agents == {}
    assert acme.writes() == []
    assert not acme.paths.env.exists()


def test_apply_makes_the_agents_projects_and_automations(acme: World) -> None:
    result = acme.applied()
    assert "Applied 22 changes to acme." in result.stdout
    _, tree = acme.loaded()
    names = [b.name for b in tree.bundles]
    assert len(names) == 13
    assert sorted(acme.agents()) == sorted(names)
    assert "acme-docs" in names, "a disabled role's agent is uploaded too"
    tokens = acme.tokens()
    assert sorted(tokens) == sorted([MCP, CONTROL])
    assert len(set(tokens.values())) == 2
    assert all(len(token) >= 40 for token in tokens.values())
    assert all(acme.uploaded(name, tokens[MCP]) for name in names)

    projects = acme.projects()
    assert list(projects) == list(PROJECTS)
    assert projects["Acme · Plan"]["config"] == {
        "agent_id": agent_id("acme-intake"),
        "host_id": HOST_ID,
        "workspace": acme.workspace,
        "use_worktree": False,
    }
    assert [projects[name]["config"] for name in PROJECTS[1:]] == [{}, {}, {}]

    tasks = acme.tasks()
    assert sorted(tasks) == sorted(
        ["acme:tick", "acme:intake", "acme:clarify", "acme:release", "acme:janitor"]
    )
    assert {t["state"] for t in tasks.values()} == {"paused"}
    assert {(t["host_id"], t["workspace"]) for t in tasks.values()} == {(HOST_ID, acme.workspace)}
    in_plan = {n for n, t in tasks.items() if t["project_id"] == projects["Acme · Plan"]["id"]}
    assert in_plan == set(IN_PLAN)
    release = tasks["acme:release"]
    assert {k: release[k] for k in ("agent_id", "project_id", "rrule", "timezone")} == {
        "agent_id": agent_id("acme-release"),
        "project_id": projects["Acme · Operations"]["id"],
        "rrule": "FREQ=DAILY;BYHOUR=10;BYMINUTE=0",
        "timezone": "America/Chicago",
    }
    assert release["prompt"] == "Move the release train one step.\n"
    assert (release["base_branch"], release["session_mode"]) == ("origin/main", "new")
    assert release["permission_mode"] == "bypassPermissions"
    assert (release["model_override"], release["max_cost_usd"]) == (None, None)
    assert tasks["acme:tick"]["base_branch"] is None
    assert not any("order" in write for write in acme.writes())


def test_the_state_records_ids_and_hashes_and_never_a_token(applied: World) -> None:
    agents = applied.recorded("agent")
    assert sorted(agents["acme-builder"]) == ["hash", "id", "version"]
    assert agents["acme-builder"]["id"] == agent_id("acme-builder")
    assert agents["acme-builder"]["version"] == 1
    projects = applied.recorded("project")
    assert sorted(projects) == sorted(PROJECTS)
    assert projects["Acme · Review"] == {
        "id": applied.projects()["Acme · Review"]["id"],
        "project": "review",
    }
    assert applied.recorded("automation")["acme:tick"] == {"id": applied.tasks()["acme:tick"]["id"]}
    text = (applied.root / FILE).read_text()
    assert all(token not in text for token in applied.tokens().values())


def test_the_tokens_are_kept_private(acme: World) -> None:
    acme.paths.config.mkdir(parents=True)
    acme.paths.env.write_text("AIF_GITHUB_APP_ID=123\n")
    result = acme.applied()
    assert stat.S_IMODE(acme.paths.env.stat().st_mode) == 0o600
    tokens = acme.tokens()
    assert tokens["AIF_GITHUB_APP_ID"] == "123"
    assert all(token not in result.output for token in (tokens[MCP], tokens[CONTROL]))
    assert all(token not in acme.rows() for token in tokens.values())


def test_a_second_apply_changes_nothing(applied: World) -> None:
    writes = applied.writes()
    assert applied.rows() == []
    result = applied.aif("plan", "--detailed-exitcode")
    assert result.exit_code == 0, result.output
    assert result.stdout.splitlines()[0] == "acme: no changes"
    assert "Nothing to do." in applied.applied().stdout
    assert applied.writes() == writes


def test_doctor_finds_only_its_own_names(applied: World) -> None:
    found = applied.names()
    assert [status for status, _, _ in found] == ["pass", "pass"]
    assert found[-1][1] == (
        "nothing on the Omnigent server but acme's own uses its agent, automation, "
        "project or host names"
    )


def test_without_a_conversation_plan_has_no_config(acme: World) -> None:
    acme.edit(CONVERSATION, NO_CONVERSATION)
    assert acme.rows()[1] == "  + projects     Acme · Plan   and 3 more"
    acme.applied()
    assert [p["config"] for p in acme.projects().values()] == [{}, {}, {}, {}]
    assert acme.rows() == []


# agents and the tokens


def test_a_changed_bundle_is_uploaded_again(applied: World) -> None:
    applied.edit("foreman:   {model: fast}", "foreman:   {model: strong}")
    assert applied.rows() == ["  ~ agent  acme-foreman"]
    applied.applied()
    assert applied.agents()["acme-foreman"]["version"] == 2
    assert applied.recorded("agent")["acme-foreman"]["version"] == 2
    assert applied.uploaded("acme-foreman", applied.tokens()[MCP])
    assert applied.agents()["acme-builder"]["version"] == 1
    assert applied.rows() == []


def test_an_agent_replaced_on_the_server_is_uploaded_again(applied: World) -> None:
    agent = applied.fake.state.agents[agent_id("acme-builder")]
    agent.digest = "someone else's"
    agent.data["version"] += 1
    assert applied.rows() == ["  ~ agent  acme-builder"]
    applied.applied()
    assert applied.uploaded("acme-builder", applied.tokens()[MCP])
    assert applied.recorded("agent")["acme-builder"]["version"] == 3
    assert applied.rows() == []


def test_a_new_mcp_token_uploads_every_agent_again(applied: World) -> None:
    before = applied.tokens()
    envfile.update(applied.paths.env, {MCP: None})
    assert applied.rows() == ["  ~ agents  acme-foreman  and 12 more"]
    applied.applied()
    after = applied.tokens()
    assert after[CONTROL] == before[CONTROL]
    assert after[MCP] != before[MCP]
    assert all(applied.uploaded(name, after[MCP]) for name in applied.agents())
    assert {a["version"] for a in applied.agents().values()} == {2}
    assert applied.rows() == []


def test_a_missing_control_token_is_made(applied: World) -> None:
    before = applied.tokens()
    envfile.update(applied.paths.env, {CONTROL: None})
    assert applied.rows() == ["  ~ agents  acme-foreman  and 12 more"]
    applied.applied()
    after = applied.tokens()
    assert after[MCP] == before[MCP]
    assert after[CONTROL] and after[CONTROL] != before[CONTROL]
    assert {a["version"] for a in applied.agents().values()} == {1}
    assert applied.rows() == []


def test_an_agent_deleted_on_the_server_is_made_again(applied: World) -> None:
    del applied.fake.state.agents[agent_id("acme-janitor")]
    assert applied.rows() == [
        "  + agent       acme-janitor",
        "  ~ automation  acme:janitor  agent",
    ]
    applied.applied()
    assert applied.uploaded("acme-janitor", applied.tokens()[MCP])
    assert applied.tasks()["acme:janitor"]["agent_id"] == agent_id("acme-janitor")
    assert applied.rows() == []


# projects


def test_a_new_prefix_renames_the_projects(applied: World) -> None:
    ids = [p["id"] for p in applied.projects().values()]
    applied.edit("project_prefix: Acme", "project_prefix: Works")
    assert applied.rows() == [
        "  ~ project  Works · Plan        renamed from Acme · Plan",
        "  ~ project  Works · Build       renamed from Acme · Build",
        "  ~ project  Works · Review      renamed from Acme · Review",
        "  ~ project  Works · Operations  renamed from Acme · Operations",
    ]
    applied.applied()
    projects = applied.projects()
    assert list(projects) == [
        "Works · Plan",
        "Works · Build",
        "Works · Review",
        "Works · Operations",
    ]
    assert [p["id"] for p in projects.values()] == ids
    assert sorted(applied.recorded("project")) == sorted(projects)
    assert applied.rows() == []


def test_a_deleted_project_is_made_again_and_its_work_moved_in(applied: World) -> None:
    old = applied.projects()["Acme · Plan"]["id"]
    fake = applied.fake
    open_one = fake.add_session("an idea", agent_id=agent_id("acme-intake"), project_id=old)
    done = fake.add_session("an old idea", agent_id=agent_id("acme-intake"), project_id=old)
    fake.state.sessions[done]["archived"] = True
    del fake.state.projects[old]
    assert applied.rows() == [
        "  + project      Acme · Plan  again, with its sessions and automations",
        "  ~ automations  acme:intake  and 1 more; project",
    ]
    applied.applied()
    new = applied.projects()["Acme · Plan"]
    assert new["id"] != old
    assert new["config"]["agent_id"] == agent_id("acme-intake")
    assert fake.state.sessions[open_one]["project_id"] == new["id"]
    assert fake.state.sessions[done]["project_id"] == old, "an archived session stays"
    assert [applied.tasks()[name]["project_id"] for name in IN_PLAN] == [new["id"]] * 2
    assert applied.recorded("project")["Acme · Plan"] == {"id": new["id"], "project": "plan"}
    assert applied.rows() == []


def test_a_move_cut_short_goes_on(applied: World) -> None:
    old = applied.projects()["Acme · Plan"]["id"]
    fake = applied.fake
    session = fake.add_session("an idea", agent_id=agent_id("acme-intake"), project_id=old)
    del fake.state.projects[old]
    fake.fail("PATCH", f"/v1/sessions/{session}", status=400, body=REFUSED)
    result = applied.apply()
    assert result.exit_code == 1
    assert f"omnigent: PATCH /v1/sessions/{session} returned 400: refused" in result.output
    new = applied.projects()["Acme · Plan"]["id"]
    assert applied.recorded("project")["Acme · Plan"] == {
        "id": new,
        "project": "plan",
        "moving": old,
    }
    assert applied.rows() == [
        "  ~ project      Acme · Plan  moves in the old one's sessions and automations",
        "  ~ automations  acme:intake  and 1 more; project",
    ]
    applied.applied()
    assert fake.state.sessions[session]["project_id"] == new
    assert [applied.tasks()[name]["project_id"] for name in IN_PLAN] == [new] * 2
    assert "moving" not in applied.recorded("project")["Acme · Plan"]
    assert applied.rows() == []


def test_plans_config_is_aifs_only_in_part(applied: World) -> None:
    projects = applied.projects()
    plan, build = projects["Acme · Plan"], projects["Acme · Build"]
    plan["config"]["icon"] = "🏭"
    build["config"] = {"icon": "🔨", "model": "system.ai.claude-opus-5-5"}
    assert applied.rows() == []

    applied.edit(CONVERSATION, NO_CONVERSATION)
    assert applied.rows() == ["  ~ project  Acme · Plan  its config"]
    applied.applied()
    assert plan["config"] == {"icon": "🏭"}
    assert build["config"] == {"icon": "🔨", "model": "system.ai.claude-opus-5-5"}
    assert applied.rows() == []

    applied.edit(NO_CONVERSATION, CONVERSATION)
    assert applied.rows() == [f"  ~ project  Acme · Plan  {STARTS}"]
    applied.applied()
    assert plan["config"]["icon"] == "🏭"
    assert plan["config"]["agent_id"] == agent_id("acme-intake")
    assert applied.rows() == []


def test_plans_config_is_set_again(applied: World) -> None:
    plan = applied.projects()["Acme · Plan"]
    plan["config"] = {"agent_id": "someone-elses", "use_worktree": True}
    assert applied.rows() == [f"  ~ project  Acme · Plan  {STARTS}"]
    applied.applied()
    assert plan["config"]["agent_id"] == agent_id("acme-intake")
    assert plan["config"]["use_worktree"] is False


# automations


def test_an_automation_changed_on_the_server_is_set_again(applied: World) -> None:
    tick = applied.tasks()["acme:tick"]
    tick.update(prompt="Do something else.", model_override="system.ai.other", workspace="/")
    assert applied.rows() == ["  ~ automation  acme:tick  prompt, model, workspace"]
    applied.applied()
    tick = applied.tasks()["acme:tick"]
    assert (tick["prompt"], tick["model_override"]) == ("Run one tick.\n", None)
    assert tick["workspace"] == applied.workspace
    assert tick["state"] == "paused"
    assert applied.rows() == []


def test_a_saved_workflow_attached_on_the_server_is_taken_off(applied: World) -> None:
    tick = applied.tasks()["acme:tick"]
    triage = applied.fake.save_workflow("Triage")
    applied.client().update_scheduled_task(tick["id"], {"workflow_id": triage})
    assert applied.tasks()["acme:tick"]["prompt"] != "Run one tick.\n"
    assert applied.rows() == ["  ~ automation  acme:tick  prompt, workflow"]
    applied.applied()
    tick = applied.tasks()["acme:tick"]
    assert (tick["prompt"], tick["workflow_id"], tick["workflow_details"]) == (
        "Run one tick.\n",
        None,
        None,
    )
    assert applied.rows() == []


def test_an_automation_left_paused_or_switched_on_stays_so(applied: World) -> None:
    tick = applied.tasks()["acme:tick"]
    tick["state"] = "active"
    tick["prompt"] = "Do something else."
    applied.applied()
    assert applied.tasks()["acme:tick"]["state"] == "active"


def test_a_task_that_cant_be_paused_is_deleted(acme: World) -> None:
    acme.fake.fail("PATCH", "/v1/scheduled-tasks/[^/]+", status=400, body=REFUSED)
    result = acme.apply()
    assert result.exit_code == 1
    assert "returned 400: refused" in result.output
    assert acme.fake.state.tasks == {}
    assert acme.recorded("automation") == {}
    acme.applied()
    assert {t["state"] for t in acme.tasks().values()} == {"paused"}
    assert len(acme.tasks()) == 5


def test_an_offline_host_stops_the_automations(acme: World) -> None:
    acme.fake.connect("acme", HOST_ID, online=False)
    assert acme.rows() == FIRST
    result = acme.apply()
    assert result.exit_code == 1
    assert (
        f"the factory host acme isn't online on {SERVER}, so its automations can't be checked there"
    ) in result.output
    assert f"run aif apply --only host, and see its log, {acme.paths.host_log}" in result.output
    assert len(acme.agents()) == 13
    assert len(acme.projects()) == 4
    assert acme.fake.state.tasks == {}


def test_no_host_stops_the_apply(acme: World) -> None:
    (acme.root / FILE).unlink()
    result = acme.apply()
    assert result.exit_code == 1
    assert "the state records no id for the factory host acme" in result.output
    assert "run aif apply --only host" in result.output


# what stops the plan


def test_an_agent_by_one_of_its_names_stops_the_plan(acme: World) -> None:
    acme.client().upload_agent(bundle_archive(acme.bundle("acme-foreman").files))
    result = acme.aif("plan")
    assert result.exit_code == 1
    assert (
        "the Omnigent server already has 1 agent named acme-foreman, not made by acme's "
        "apply, which would replace them"
    ) in result.output
    assert (
        "set factory.name to another name. If acme made it before its .aif/state.json was "
        "lost, delete it on the server first"
    ) in result.output


def test_a_project_by_one_of_its_names_stops_the_plan(acme: World) -> None:
    acme.client().create_project("Acme · Review")
    acme.client().create_project("Acme · Build")
    result = acme.aif("plan")
    assert result.exit_code == 1
    assert (
        "the Omnigent server already has 2 projects named 'Acme · Build' and "
        "'Acme · Review', not made by acme's apply"
    ) in result.output
    assert (
        "set omnigent.project_prefix to another name. If acme made them before its "
        ".aif/state.json was lost, delete them on the server first"
    ) in result.output


def test_an_automation_by_one_of_its_names_stops_the_plan(acme: World) -> None:
    client = acme.client()
    files = dict(acme.bundle("acme-foreman").files)
    files["config.yaml"] = files["config.yaml"].replace("name: acme-", "name: other-", 1)
    other = client.upload_agent(bundle_archive(files))
    client.create_scheduled_task(
        {"name": "acme:tick", "prompt": "Tick.", "rrule": "FREQ=HOURLY", "agent_id": other["id"]}
    )
    result = acme.aif("plan")
    assert result.exit_code == 1
    assert (
        "the Omnigent server already has 1 automation named acme:tick, not made by acme's apply"
    ) in result.output


def test_a_lost_state_stops_the_plan_as_doctor_does(applied: World) -> None:
    (applied.root / FILE).unlink()
    _host(applied.root)
    result = applied.aif("plan")
    assert result.exit_code == 1
    (failed,) = [f for f in applied.names() if f[0] == "fail" and "agent" in f[1]]
    assert failed[1].startswith("the Omnigent server already has 13 agents named acme-builder, ")
    assert failed[1] in result.output
    assert (
        "If acme made them before its .aif/state.json was lost, delete them on the server first"
    ) in result.output


def test_someone_elses_things_are_left_alone(applied: World) -> None:
    client = applied.client()
    mine = client.create_project("Mine")
    files = dict(applied.bundle("acme-foreman").files)
    files["config.yaml"] = files["config.yaml"].replace("name: acme-", "name: mine-", 1)
    agent = client.upload_agent(bundle_archive(files))
    task = client.create_scheduled_task(
        {"name": "acme-ish", "prompt": "Mine.", "rrule": "FREQ=HOURLY", "agent_id": agent["id"]}
    )
    assert applied.rows() == []
    applied.applied("--prune")
    assert applied.projects()["Mine"] == mine
    assert applied.agents()["mine-foreman"]["id"] == agent["id"]
    assert applied.tasks()["acme-ish"]["id"] == task["id"]
    fo.retire(applied.context())
    assert list(applied.projects()) == ["Mine"]
    assert list(applied.agents()) == ["mine-foreman"]
    assert list(applied.tasks()) == ["acme-ish"]


# prune


def test_prune_deletes_an_agent_and_an_automation(applied: World) -> None:
    fake = applied.fake
    session = fake.add_session("docs", agent_id=agent_id("acme-docs"))
    applied.edit("  docs:      {enabled: false}\n", "")
    applied.edit("janitor:   {model: fast}", "janitor:   {model: fast, enabled: false}")
    assert applied.rows() == [
        "  - automation  acme:janitor",
        "  - agent       acme-docs     archives its sessions first",
    ]
    assert applied.aif("plan").stdout.splitlines()[0] == "acme: 2 to delete with --prune"

    assert "Nothing to do." in applied.applied().stdout
    assert "acme-docs" in applied.agents()
    assert "acme:janitor" in applied.tasks()

    applied.applied("--prune")
    assert "acme-docs" not in applied.agents()
    assert "acme:janitor" not in applied.tasks()
    assert fake.state.sessions[session]["archived"] is True
    assert "acme-docs" not in applied.recorded("agent")
    assert "acme:janitor" not in applied.recorded("automation")
    assert applied.rows() == []


def test_what_is_gone_already_is_forgotten(applied: World) -> None:
    applied.edit("janitor:   {model: fast}", "janitor:   {model: fast, enabled: false}")
    del applied.fake.state.tasks[applied.tasks()["acme:janitor"]["id"]]
    assert "acme:janitor" not in "\n".join(applied.rows())
    assert "acme:janitor" not in applied.recorded("automation")


# retire


def test_retire_removes_what_the_state_records(applied: World) -> None:
    fake = applied.fake
    builder = agent_id("acme-builder")
    fake.add_session("one", agent_id=builder)
    fake.add_session("two", agent_id=agent_id("acme-tester"))
    done = fake.add_session("done", agent_id=builder)
    fake.state.sessions[done]["archived"] = True
    del fake.state.tasks[applied.tasks()["acme:tick"]["id"]]
    envfile.update(applied.paths.env, {"AIF_GITHUB_APP_ID": "123"})
    ctx = applied.context()

    assert fo.retire(ctx) == [
        "4 automations",
        "13 agents, and 2 open sessions archived",
        "4 projects",
        f"AIF_MCP_TOKEN and AIF_CONTROL_TOKEN, from {applied.paths.env}",
    ]
    ctx.state.save()
    assert (fake.state.agents, fake.state.projects, fake.state.tasks) == ({}, {}, {})
    assert all(s["archived"] for s in fake.state.sessions.values())
    assert applied.tokens() == {"AIF_GITHUB_APP_ID": "123"}
    assert applied.state().resources == {"host": {"host": {"acme": {"id": HOST_ID}}}}
    assert fo.retire(applied.context()) == []


def test_retire_unfiles_yours_from_its_projects(applied: World) -> None:
    """A deleted project's sessions show nowhere (S13): yours in its projects
    are unfiled first, archived ones too. Yours elsewhere stay as they are."""
    fake, client = applied.fake, applied.client()
    mine = client.upload_agent(bundle_archive({"config.yaml": "name: helper\n"}))["id"]
    plan = applied.projects()["Acme · Plan"]["id"]
    notes = client.create_project("Notes")["id"]
    chat = fake.add_session("chat", agent_id=mine, project_id=plan)
    old = fake.add_session("old", agent_id=mine, project_id=plan)
    fake.state.sessions[old]["archived"] = True
    elsewhere = fake.add_session("elsewhere", agent_id=mine, project_id=notes)
    intake = fake.add_session("intake", agent_id=agent_id("acme-intake"), project_id=plan)
    task = client.create_scheduled_task(
        {"name": "tidy", "prompt": "Tidy.", "rrule": "FREQ=DAILY", "agent_id": mine}
    )["id"]
    client.update_scheduled_task(task, {"project_id": plan})

    assert fo.retire(applied.context())[0] == (
        "2 sessions and 1 automation of yours, unfiled from its projects"
    )
    sessions = fake.state.sessions
    assert [sessions[s]["project_id"] for s in (chat, old, elsewhere)] == [None, None, notes]
    assert (sessions[intake]["project_id"], sessions[intake]["archived"]) == (plan, True)
    assert fake.state.tasks[task]["project_id"] is None
    assert list(applied.projects()) == ["Notes"]
    assert mine in fake.state.agents
