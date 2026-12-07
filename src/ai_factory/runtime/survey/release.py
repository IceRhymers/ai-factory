"""The release survey: the train with no `release.environments`
(m2-plan.md, The survey in M2).

With no environments there is no staging, and the prod gate guards
`integrated` to `released` (lifecycle.gates). Once items are integrated and the
gate is open, the survey returns one step, lane `prod`, which tags `v<version>`
and moves them to `released`. Staging and prod deploys are M4's.
"""

import re
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

from ai_factory.runtime.survey.checks import defaults_due, stopped
from ai_factory.runtime.survey.model import Action, GateNotice, Survey, View
from ai_factory.runtime.survey.sessions import Claims
from ai_factory.runtime.tracker.model import Snapshot
from ai_factory.spec.model import FactorySpec

SEMVER_TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
BREAKING = re.compile(r"^\w+(\([^)]*\))?!:|BREAKING CHANGE")
FEATURE = re.compile(r"^feat(\([^)]*\))?:")


def release(spec: FactorySpec, snapshot: Snapshot, view: View, now: datetime) -> Survey:
    counts = snapshot.counts()
    defaults = defaults_due(view, now)
    reason = stopped(spec, "release", snapshot, view)
    if reason is None and spec.release.environments:
        reason = "the release train with release.environments: later (M4)"
    if reason is not None:
        return Survey("release", False, reason, defaults=defaults, counts=counts)

    base = Survey("release", True, defaults=defaults, counts=counts)
    claims = Claims(spec, view, now)
    open_ = {item.number: item for item in snapshot.items if view.ours(item.number)}
    closed = [n for n in view.release.integrated if snapshot.item(n) is None]
    integrated = sorted(
        {n for n, item in open_.items() if item.state == "integrated" and not item.paused}
        | set(closed)
    )
    if not integrated:
        return replace(base, reason="nothing is integrated")
    if any(claims.healthy(n) is not None for n in integrated):
        return replace(base, reason="a release is under way")
    gate = spec.autonomy.prod
    items = tuple(integrated)
    if gate.mode == "human":
        return replace(base, reason="the prod gate is human: a person tags the release")
    if gate.mode != "auto":
        decided = view.release.prod_gate
        approved = tuple(n for n in decided.items if n in integrated) if decided else ()
        if decided is None or not approved:
            notice = GateNotice("prod", items=items)
            return replace(base, reason="waiting on the prod gate", gate_notices=(notice,))
        if decided.decision is None:
            return replace(base, reason="waiting on the prod gate")
        if decided.decision != "proceed":
            return replace(base, reason=f"the prod gate is on {decided.decision}")
        items = approved
    version = next_version(spec, view, items, now)
    step = Action(
        "prod",
        "release",
        None,
        "integrated",
        priority=any(open_[n].priority for n in items if n in open_),
        items=items,
        version=version,
    )
    return replace(base, actions=(step,))


def next_version(spec: FactorySpec, view: View, items: tuple[int, ...], now: datetime) -> str:
    """`calver`: the date in `factory.timezone` and the day's next number,
    `2026.12.07.1`. `semver`: the last tag bumped by the PR titles'
    conventional commits, from `0.1.0`."""
    tags = view.release.tags
    if spec.release.versioning == "calver":
        day = now.astimezone(ZoneInfo(spec.factory.timezone)).strftime("%Y.%m.%d")
        taken = [int(t.rsplit(".", 1)[1]) for t in tags if re.fullmatch(rf"v{day}\.\d+", t)]
        return f"{day}.{max(taken, default=0) + 1}"
    found = [tuple(int(part) for part in m.groups()) for t in tags if (m := SEMVER_TAG.match(t))]
    if not found:
        return "0.1.0"
    major, minor, patch = max(found)
    titles = [view.release.titles.get(n, "") for n in items]
    if any(BREAKING.search(title) for title in titles):
        return f"{major + 1}.0.0"
    if any(FEATURE.match(title) for title in titles):
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"
