"""The survey: pure functions of the spec, one tracker snapshot, the store's
view and the time (m2-plan.md, The survey in M2).

`factory_survey` calls `survey()`; the Brain then applies what it returns.
The `intake` and `clarify` modes are M4's (D3).
"""

from datetime import datetime

from ai_factory.runtime.survey.janitor import janitor
from ai_factory.runtime.survey.model import Mode, Survey, View
from ai_factory.runtime.survey.release import release
from ai_factory.runtime.survey.tick import tick
from ai_factory.runtime.tracker.model import Snapshot
from ai_factory.spec.model import FactorySpec

LATER = "later (M4)"


def survey(mode: Mode, spec: FactorySpec, snapshot: Snapshot, view: View, now: datetime) -> Survey:
    if mode == "tick":
        return tick(spec, snapshot, view, now)
    if mode == "release":
        return release(spec, snapshot, view, now)
    if mode == "janitor":
        return janitor(spec, snapshot, view, now)
    return Survey(mode, False, LATER, counts=snapshot.counts())
