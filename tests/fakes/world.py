"""A Brain against the fake Omnigent and GitHub, for the Brain's tests: the
ACME spec unless a test gives its own, the factory host online with the
clone's main worktree, the roles' agents and the factory's projects in
Omnigent, the automations paused, and the GitHub App on both repos."""

import io
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from ai_factory.brain.config import Config
from ai_factory.brain.service import Brain
from ai_factory.brain.work import ToolError
from ai_factory.clients.tokens import installation_token
from ai_factory.provision import host as fh
from ai_factory.provision import registration
from ai_factory.provision.paths import Paths
from ai_factory.provision.registration import Registration
from ai_factory.render.bundle import MCP_TOKEN_ENV
from ai_factory.render.context import agent_name, project_name, roles
from ai_factory.runtime import trailer
from ai_factory.spec import FactorySpec, load, parse
from ai_factory.spec.resolve import automations

from fakes.brain import FakeBrain
from fakes.github import FakeGitHub
from fakes.omnigent import TASK_DEFAULTS, Agent, FakeOmnigent

ROOT = Path(__file__).parent.parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"
MONO = "acme/acme-monorepo"
FACTORY = "acme/acme-factory"
HOST_ID = "0123456789abcdef0123456789abcdef"
BASE = "http://127.0.0.1:6790"
MCP = "the-factory-mcp-token"
"""The env file's `mcp` token, which `/mcp` wants as a bearer token."""
LEAN = {
    "pipeline": {
        "checks": [
            {"key": "review", "kind": "review", "role": "reviewer"},
            {"key": "test", "kind": "test", "role": "tester"},
        ]
    }
}
"""One review check and one test check, as a first factory has."""
SHA = "3f9c2b1" + "0" * 33
NEW = "7d41e09" + "1" * 33
BRANCH = "factory/1-add-a-greeting"
"""The build branch of `World.built`'s item."""


YAML_SAFE = YAML(typ="safe", pure=True)


def acme(*overrides: Mapping[str, Any]) -> FactorySpec:
    """ACME's spec, with each override merged in: a mapping merges key by key,
    anything else replaces."""
    if not overrides:
        spec = load(ACME).spec
        assert spec is not None
        return spec
    raw = YAML_SAFE.load(ACME.read_text(encoding="utf-8"))
    for over in overrides:
        raw = _merge(raw, over)
    out = io.StringIO()
    YAML_SAFE.dump(raw, out)
    parsed = parse(out.getvalue())
    assert parsed.spec is not None, parsed.schema_issues
    return parsed.spec


def _roomy(spec: FactorySpec) -> FactorySpec:
    """The spec with a free disk of 1 GB enough, so the test machine's disk
    never holds the build lane."""
    host = spec.limits.host.model_copy(update={"min_free_disk_gb": 1})
    limits = spec.limits.model_copy(update={"host": host})
    return spec.model_copy(update={"limits": limits})


def _merge(base: Any, over: Any) -> Any:
    if isinstance(base, dict) and isinstance(over, Mapping):
        return {**base, **{k: _merge(base.get(k), v) for k, v in over.items()}}
    return over


@dataclass
class Clock:
    """The Brain's clock: the real time, moved on by `advance`. The store
    stamps its rows with the real time, so the two agree until then."""

    offset: timedelta = field(default_factory=timedelta)

    def __call__(self) -> datetime:
        return datetime.now(UTC) + self.offset

    def advance(self, **by: float) -> None:
        self.offset += timedelta(**by)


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
    projects: dict[str, str]
    """The factory's project ids, by name."""
    clock: Clock

    @property
    def clone(self) -> str:
        return self.brain.viewer.clone()

    def issue(
        self, title: str, state: str | None = None, *, body: str = "", by: str = "alice"
    ) -> int:
        """An item on the tracker, labelled with its state by `by`."""
        labels = [] if state is None else [self.spec.tracker.label_prefix + state]
        return self.github.add_issue(MONO, title, body, labels=labels, by=by)

    def session(
        self, role: str, *, item: int | None = None, running: bool = True, **labels: str
    ) -> str:
        """A session of the role's agent, running unless told otherwise."""
        tags = dict(labels)
        if item is not None:
            tags |= {"aif.factory": self.spec.factory.name, "aif.role": role, "aif.item": str(item)}
        session_id = self.omnigent.add_session(
            f"{role} session", agent_id=self.agents[role], labels=tags
        )
        if running:
            self.omnigent.run_session(session_id)
        return session_id

    def labels(self, n: int) -> list[str]:
        repo = self.github.repos[MONO]
        return sorted(label["name"] for label in repo.issues[n - 1]["labels"])

    def comments(self, n: int) -> list[str]:
        return [str(c["body"]) for c in self.github.repos[MONO].comments.get(n, [])]

    def events(self) -> list[str]:
        """The ledger's events, oldest first."""
        return [str(row["event"]) for row in self.brain.store.ledger()]

    def signed(self, n: int) -> list[str]:
        """The signed comments' events on the item, oldest first."""
        found = [trailer.parse(body) for body in self.comments(n)]
        return [t.event for t in found if t is not None]

    def state(self, n: int) -> list[str]:
        """The item's state labels."""
        prefix = self.spec.tracker.label_prefix
        return [name for name in self.labels(n) if name.startswith(prefix)]

    # the tools

    def call(self, tool: str, session: str, **args: Any) -> dict[str, Any]:
        return self.brain.work.call(tool, session, **args)

    def refused(self, tool: str, session: str, **args: Any) -> str:
        """The error code the call fails with."""
        with pytest.raises(ToolError) as caught:
            self.call(tool, session, **args)
        return caught.value.code

    def action(self, n: int, lane: str, mode: str = "tick") -> dict[str, Any]:
        """A new survey's action for the item in the lane."""
        role = "foreman" if mode == "tick" else mode
        found = self.call("factory_survey", self.session(role), mode=mode)
        return next(a for a in found["actions"] if a["item"] == f"#{n}" and a["lane"] == lane)

    def dispatch(self, n: int, lane: str) -> str:
        """The tick's action for the item in the lane, dispatched: the worker's
        session, running."""
        action = self.action(n, lane)
        out = self.call("factory_dispatch", self.session("foreman"), action_id=action["action_id"])
        self.omnigent.run_session(out["session_id"])
        return str(out["session_id"])

    def open_pr(self, n: int, *, sha: str = SHA, ci: str = "success", body: str = "") -> int:
        """The item's PR from BRANCH, with its CI run."""
        pr = self.github.add_pull(
            MONO, BRANCH, sha=sha, title="Add a greeting", body=body or f"Closes #{n}"
        )
        self.github.add_check_run(MONO, sha, "ci", conclusion=ci)
        return pr

    def built(self) -> tuple[int, int]:
        """An item its builder handed to review: its number and its PR's."""
        n = self.issue("Add a greeting", "ready")
        builder = self.dispatch(n, "build")
        pr = self.open_pr(n)
        self.call("factory_transition", builder, item=f"#{n}", to="in-review", note="Done", pr=pr)
        return n, pr


@contextmanager
def world(tmp_path: Path, spec: FactorySpec | None = None, **brain: Any) -> Iterator[World]:
    spec = _roomy(spec or acme())
    paths = Paths(spec.factory.name, tmp_path / "home", "darwin")
    path = fh.config_path(paths)
    path.parent.mkdir(parents=True)
    path.write_text(fh.config_text(spec, paths, None, HOST_ID))
    omnigent = FakeOmnigent()
    omnigent.connect(spec.omnigent.host, HOST_ID)
    agents: dict[str, str] = {}
    projects: dict[str, str] = {}
    for name, role in roles(spec).items():
        if not role.enabled:
            continue
        agent_id = f"agent_{name}"
        agents[name] = agent_id
        data = {"id": agent_id, "object": "agent", "name": agent_name(spec, name)}
        omnigent.state.agents[agent_id] = Agent(data, "")
        project = project_name(spec, role.meta.project)
        if project not in projects:
            projects[project] = f"proj_{len(projects) + 1}"
            omnigent.state.projects[projects[project]] = {
                "id": projects[project],
                "object": "project",
                "name": project,
                "config": {},
            }
    tasks = {}
    for automation in automations(spec):
        task_id = f"task_{automation.key}"
        tasks[automation.key] = task_id
        omnigent.state.tasks[task_id] = {
            **TASK_DEFAULTS,
            "id": task_id,
            "object": "scheduled_task",
            "name": f"{spec.factory.name}:{automation.key}",
            "agent_id": agents[automation.role],
            "rrule": automation.rrule,
            "state": "paused",
            "next_run_at": None,
            "prompt": "run",
        }
    github = FakeGitHub()
    github.add_user("alice")
    github.add_user("bob")
    github.add_org("acme", owners=("alice",))
    github.add_repo(MONO)
    github.add_repo(FACTORY)
    app_id, key = github.add_app("acme-factory", "acme")
    installation = github.install(app_id, "acme", [MONO, FACTORY])
    token = installation_token(
        app_id, key, installation, [MONO, FACTORY], transport=github.transport
    )
    found = Registration(spec.factory.name, tmp_path / "acme-factory", BASE)
    registration.register(paths, found)
    env = {MCP_TOKEN_ENV: MCP}
    config = Config(paths, spec, env, found, f"sqlite:///{tmp_path / 'brain.db'}")
    transports = {
        "omnigent": omnigent.transport,
        "github": github.transport,
        "brain": FakeBrain(lambda _: None).transport,
    }
    clock = Clock()
    made = Brain(
        config, transports=transports, token=lambda: token.value, **{"now": clock, **brain}
    )
    clone = made.viewer.clone()
    Path(clone).mkdir(parents=True)
    omnigent.add_worktree(HOST_ID, clone, clone, spec.pipeline.base_branch)
    try:
        yield World(spec, paths, omnigent, github, made, tasks, agents, projects, clock)
    finally:
        made.close()
