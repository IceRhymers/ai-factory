"""The running Brain: its config, its store, its clients, and what it last
saw (brain.md).

`observe()` looks at the kill, Omnigent, the factory host, the factory's
sessions, the tracker and the credentials' checks, decides the status, and
records it when it changed. The status loop calls it every minute; the page
and the API read the last one. `reload()` reads the applied spec again.
"""

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx

from ai_factory.brain import config as brain_config
from ai_factory.brain.automations import Automations
from ai_factory.brain.config import Config
from ai_factory.brain.dispatch import Dispatcher
from ai_factory.brain.kick import Kicker
from ai_factory.brain.status import Facts, decide
from ai_factory.brain.store import Kill, Store
from ai_factory.brain.surveys import Surveyor
from ai_factory.brain.view import Viewer
from ai_factory.brain.work import Work
from ai_factory.clients.github import GitHub
from ai_factory.clients.http import HttpError
from ai_factory.clients.omnigent import Json, Omnigent
from ai_factory.errors import AifError
from ai_factory.identity import credential
from ai_factory.provision import host as fh
from ai_factory.provision.github import control_marker
from ai_factory.provision.paths import Paths
from ai_factory.render.context import agent_name, roles
from ai_factory.runtime.tracker.github import GitHubTracker
from ai_factory.spec.model import FactorySpec

log = logging.getLogger(__name__)

OMNIGENT_RETRIES = 1
"""The Brain looks again within the minute, so a call that fails fails soon."""


@dataclass(frozen=True)
class Observation:
    at: datetime
    status: str
    reason: str
    kill: Kill | None
    counts: dict[str, int] = field(default_factory=dict)
    notices: int = 0
    questions: int = 0
    in_turn: int = 0
    tick_on: bool | None = None
    failures: dict[str, str] = field(default_factory=dict)
    """What couldn't be reached, by part: `store`, `omnigent`, `host`, `tracker`."""


class Brain:
    def __init__(
        self,
        config: Config,
        *,
        transports: Mapping[str, httpx.BaseTransport] | None = None,
        token: Callable[[], str] | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """`token` is the App's installation token; by default, the env file's
        App mints it."""
        self.transports = dict(transports or {})
        self.token = token
        self.now = now
        self.store = Store(config.store)
        self.store.create()
        self._lock = threading.Lock()
        self.work_lock = threading.RLock()
        """Held by every Factory MCP call that changes something."""
        self.last: Observation | None = None
        self._configure(config)
        self.viewer = Viewer(self)
        self.work = Work(self)
        self.surveyor = Surveyor(self.work)
        self.dispatcher = Dispatcher(self.work)
        self.kicker = Kicker(self)

    @classmethod
    def open(cls, paths: Paths, **kwargs: Any) -> "Brain":
        return cls(brain_config.read(paths), **kwargs)

    def _configure(self, config: Config) -> None:
        self.config = config
        spec = config.spec
        self.omnigent = Omnigent(
            spec.omnigent.server,
            transport=self.transports.get("omnigent"),
            retries=OMNIGENT_RETRIES,
        )
        transport = self.transports.get("github")
        paths = config.paths
        token = self.token or (lambda: credential.token(paths, transport=transport).value)
        github = GitHub(token, transport=transport)
        self.tracker = GitHubTracker.of(spec, github, control_marker=control_marker(spec))
        self.automations = Automations(spec, self.omnigent, self.store)

    @property
    def spec(self) -> FactorySpec:
        return self.config.spec

    @property
    def factory(self) -> str:
        return self.config.factory

    def reload(self) -> None:
        """Read the applied spec, the env file and the registration again."""
        fresh = brain_config.read(self.config.paths)
        with self._lock, self.work_lock:
            omnigent, tracker = self.omnigent, self.tracker
            self._configure(fresh)
            omnigent.http.close()
            tracker.github.http.close()
        self.store.record("reload")

    def close(self) -> None:
        self.omnigent.http.close()
        self.tracker.github.http.close()
        self.store.close()

    # what the Brain sees

    def observe(self) -> Observation:
        with self._lock:
            observed = self._observe()
        self.last = observed
        return observed

    def latest(self) -> Observation:
        return self.last or self.observe()

    def _observe(self) -> Observation:
        failures: dict[str, str] = {}
        down: list[str] = []
        try:
            kill = self.store.kill()
            notices = self.store.open_notices()
            failed = [
                f"{row['key']}: {row['error'] or 'failed'}"
                for row in self.store.credentials()
                if row["status"] == "failed"
            ]
        except Exception as error:
            failures["store"] = f"the store: {_said(error)}"
            return Observation(self.now(), "down", failures["store"], None, failures=failures)
        in_turn = questions = 0
        tick_on = None
        try:
            self.omnigent.info()
        except (HttpError, ValueError) as error:
            failures["omnigent"] = f"Omnigent: {_said(error)}"
            down.append(failures["omnigent"])
        if "omnigent" not in failures:
            try:
                host = self._host()
                if host is not None:
                    failures["host"] = host
                    down.append(host)
                in_turn, questions = self._sessions()
                tick = self.automations.tasks().get("tick")
                tick_on = None if tick is None else tick.get("state") == "active"
            except (HttpError, ValueError) as error:
                failures["omnigent"] = f"Omnigent: {_said(error)}"
                down.append(failures["omnigent"])
        counts: dict[str, int] = {}
        try:
            counts = self.tracker.snapshot().counts()
        except (HttpError, AifError, ValueError) as error:
            failures["tracker"] = f"GitHub: {_said(error)}"
            down.append(failures["tracker"])
        facts = Facts(
            kill=None if kill is None else kill.mode,
            kill_reason="" if kill is None else kill.reason,
            in_turn=in_turn,
            down=down,
            degraded=failed,
            notices=notices,
            questions=questions,
            counts=counts,
            tick_on=tick_on is not False,
        )
        status, reason = decide(facts)
        try:
            self.store.set_status(status, reason)
        except Exception as error:
            failures["store"] = f"the store: {_said(error)}"
        return Observation(
            self.now(),
            status,
            reason,
            kill,
            counts,
            notices,
            questions,
            in_turn,
            tick_on,
            failures,
        )

    def _host(self) -> str | None:
        """Why the factory host is down; None when it is online."""
        name = self.spec.omnigent.host
        host_id = fh.config_host_id(fh.load_config(self.config.paths))
        if host_id is None:
            return f"the factory host {name} has no id"
        found = self.omnigent.host(host_id)
        if found is None or found.get("status") != "online":
            return f"Omnigent host {name} offline"
        return None

    def _sessions(self) -> tuple[int, int]:
        """Factory sessions in a turn, and the questions they wait on."""
        in_turn = questions = 0
        for name, role in roles(self.spec).items():
            if not role.enabled:
                continue
            for session in self.omnigent.sessions(
                agent_name=agent_name(self.spec, name), children=True
            ):
                asked = _asked(session)
                questions += asked
                if _in_turn(session, asked):
                    in_turn += 1
        return in_turn, questions

    # what the API returns

    def status_json(self) -> dict[str, Any]:
        seen = self.latest()
        recorded = self.store.status()
        kill = seen.kill
        try:
            listed = [a.json() for a in self.automations.list()]
        except (HttpError, ValueError):
            listed = []
        return {
            "factory": self.factory,
            "status": seen.status,
            "reason": seen.reason,
            "since": None if recorded is None else recorded.at.isoformat(),
            "observed_at": seen.at.isoformat(),
            "killed": None
            if kill is None
            else {
                "mode": kill.mode,
                "reason": kill.reason,
                "source": kill.source,
                "at": kill.at.isoformat(),
            },
            "automations": listed,
            "items": seen.counts,
            "waiting": {"notices": seen.notices, "questions": seen.questions},
            "sessions": {"in_turn": seen.in_turn},
            "credentials": self.credentials_json(),
            "spend": None,
            "surveys": {},
            "recent": [_ledger(row) for row in self.store.recent()],
            "brain": self.config.registration.brain,
            "omnigent": self.spec.omnigent.server,
            "timezone": self.spec.factory.timezone,
        }

    def credentials_json(self) -> list[dict[str, Any]]:
        return [
            {key: _iso(value) for key, value in row.items()} for row in self.store.credentials()
        ]


def _asked(session: Json) -> int:
    count = session.get("pending_elicitations_count")
    if isinstance(count, int):
        return count
    pending = session.get("pending_elicitations")
    return len(pending) if isinstance(pending, list) else 0


def _in_turn(session: Json, asked: int) -> bool:
    """In a turn: running and not waiting on an ask, or running a background
    task (spike-results.md, M2 T0, check 5)."""
    background = session.get("background_task_count")
    if isinstance(background, int) and background > 0:
        return True
    return session.get("status") == "running" and asked == 0


def _ledger(row: Mapping[str, Any]) -> dict[str, Any]:
    keys = ("at", "event", "item", "role", "session", "from_state", "to_state", "detail")
    return {key: _iso(row.get(key)) for key in keys}


def _iso(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def _said(error: BaseException) -> str:
    if isinstance(error, HttpError) and error.status is None:
        return error.detail
    if isinstance(error, AifError):
        return error.message
    return str(error)
