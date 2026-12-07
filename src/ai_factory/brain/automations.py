"""The factory's automations, as the page and the REST API show and switch
them (brain.md, Kill switch and REST API).

An automation is the scheduled task named `<factory>:<key>` that runs the
factory's agent for its role. The Brain switches one only when asked: it
never turns one on by itself. M4's modes, `intake` and `clarify`, show as
"later (M4)" and can't be switched on or run (m2-plan.md, D3). While the
factory is killed, a switch changes the kill's snapshot, not the task, and
"run now" is refused.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from ai_factory.brain.store import Store
from ai_factory.clients.omnigent import Json, Omnigent
from ai_factory.errors import AifError
from ai_factory.render.context import agent_name
from ai_factory.runtime.survey import LATER
from ai_factory.spec.model import FactorySpec
from ai_factory.spec.resolve import automations

M4_KEYS = frozenset({"intake", "clarify"})
STATES = ("active", "paused")
State = Literal["active", "paused"]
_DAYS = {"MO": "Mon", "TU": "Tue", "WE": "Wed", "TH": "Thu", "FR": "Fri", "SA": "Sat", "SU": "Sun"}


class Refused(AifError):
    """A switch or a run the Brain won't make; the API answers 409."""


class Missing(AifError):
    """No such automation; the API answers 404."""


@dataclass(frozen=True)
class Automation:
    key: str
    role: str
    task_id: str | None
    """None when `apply` hasn't made the task."""
    schedule: str
    state: str
    """`active` or `paused`; with a kill, the snapshot's; `missing` with no task."""
    live_state: str | None
    later: str | None
    """"later (M4)" for M4's modes."""
    last_run: Json | None
    next_run_at: Any

    def json(self) -> dict[str, Any]:
        last = self.last_run
        return {
            "key": self.key,
            "role": self.role,
            "task_id": self.task_id,
            "schedule": self.schedule,
            "state": self.state,
            "live_state": self.live_state,
            "later": self.later,
            "last_run": None
            if last is None
            else {
                "status": last.get("status"),
                "at": last.get("finished_at") or last.get("fired_at") or last.get("scheduled_at"),
            },
            "next_run_at": self.next_run_at,
        }


class Automations:
    def __init__(self, spec: FactorySpec, omnigent: Omnigent, store: Store) -> None:
        self.spec = spec
        self.omnigent = omnigent
        self.store = store

    def tasks(self) -> dict[str, Json]:
        """The factory's tasks, by key: named `<factory>:<key>`, and running
        the factory's agent for the key's role."""
        factory = self.spec.factory.name
        agents = {a.get("id"): a.get("name") for a in self.omnigent.agents()}
        tasks = self.omnigent.scheduled_tasks()
        out = {}
        for automation in automations(self.spec):
            want = agent_name(self.spec, automation.role)
            for task in tasks:
                named = task.get("name") == f"{factory}:{automation.key}"
                if named and agents.get(task.get("agent_id")) == want:
                    out[automation.key] = task
                    break
        return out

    def list(self) -> list[Automation]:
        tasks = self.tasks()
        snapshot = self.store.snapshot() if self.store.kill() else {}
        out = []
        for automation in automations(self.spec):
            task = tasks.get(automation.key)
            live = None if task is None else str(task.get("state"))
            state = snapshot.get(automation.key, live) if snapshot else live
            last = None
            if task is not None:
                runs = self.omnigent.scheduled_task_runs(task["id"], newest=1)
                last = runs[0] if runs else None
            out.append(
                Automation(
                    automation.key,
                    automation.role,
                    None if task is None else str(task["id"]),
                    schedule_text(automation.rrule),
                    state or "missing",
                    live,
                    LATER if automation.key in M4_KEYS else None,
                    last,
                    None if task is None else task.get("next_run_at"),
                )
            )
        return out

    def get(self, key: str) -> Automation:
        for automation in self.list():
            if automation.key == key:
                return automation
        raise Missing(
            f"{self.spec.factory.name} has no automation {key}", "see GET /api/automations"
        )

    def switch(self, key: str, state: str) -> Automation:
        if state not in STATES:
            raise Refused(f"an automation's state is active or paused, not {state!r}", "")
        found = self._task(key)
        if key in M4_KEYS and state == "active":
            raise Refused(f"{key} is {LATER}", "leave it paused until M4")
        task_id = str(found["id"])
        if self.store.kill() is not None:
            self.store.set_snapshot(key, task_id, state)
            self.store.record("automation", detail={"key": key, "state": state, "snapshot": True})
        else:
            self.omnigent.update_scheduled_task(task_id, {"state": state})
            self.store.record("automation", detail={"key": key, "state": state})
        return self.get(key)

    def run(self, key: str) -> Mapping[str, Any]:
        found = self._task(key)
        if key in M4_KEYS:
            raise Refused(f"{key} is {LATER}", "")
        kill = self.store.kill()
        if kill is not None:
            raise Refused(f"the factory is killed ({kill.mode}): {kill.reason}", "resume it first")
        ran = self.omnigent.run_scheduled_task(str(found["id"]))
        self.store.record("automation_run", detail={"key": key, "run": ran.get("run_id")})
        return ran

    def _task(self, key: str) -> Json:
        if key not in {a.key for a in automations(self.spec)}:
            raise Missing(
                f"{self.spec.factory.name} has no automation {key}", "see GET /api/automations"
            )
        task = self.tasks().get(key)
        if task is None:
            raise Missing(f"there is no scheduled task for {key}", "run aif apply")
        return task


def schedule_text(rrule: str) -> str:
    """An RRULE as the page shows it: "every 15 min", "hourly", "daily 10:00"."""
    parts = dict(p.split("=", 1) for p in rrule.removeprefix("RRULE:").split(";") if "=" in p)
    freq = parts.get("FREQ", "")
    try:
        interval = int(parts.get("INTERVAL", "1"))
    except ValueError:
        return rrule
    at = ""
    if "BYHOUR" in parts and "," not in parts["BYHOUR"]:
        minute = parts.get("BYMINUTE", "0")
        if minute.isdigit() and parts["BYHOUR"].isdigit():
            at = f" {int(parts['BYHOUR']):02d}:{int(minute):02d}"
    if freq == "MINUTELY":
        return "every minute" if interval == 1 else f"every {interval} min"
    if freq == "HOURLY":
        return "hourly" if interval == 1 else f"every {interval} h"
    if freq == "DAILY":
        return ("daily" if interval == 1 else f"every {interval} days") + at
    if freq == "WEEKLY":
        days = [_DAYS.get(d, d) for d in parts.get("BYDAY", "").split(",") if d]
        return "weekly" + (f" {', '.join(days)}" if days else "") + at
    return rrule
