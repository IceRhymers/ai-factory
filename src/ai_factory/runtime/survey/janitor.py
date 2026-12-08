"""The janitor survey: protocol.md's repairs, in code (Caps and housekeeping).

It repairs label drift (two state labels, a `role:` label with no claim),
releases dead claims (stalled, or on a closed item), archives the idle worker
sessions left behind and the automations' stopped runs, and takes
`factory:priority` off released items. The janitor agent then deletes stale
`review/` and `test/` branches and reports.
"""

from datetime import datetime

from ai_factory.runtime.survey.checks import defaults_due, stopped
from ai_factory.runtime.survey.model import Repair, Survey, Unclaim, View
from ai_factory.runtime.survey.sessions import Claims
from ai_factory.runtime.tracker.model import ROLE_PREFIX, Item, Snapshot
from ai_factory.spec.model import FactorySpec


def janitor(spec: FactorySpec, snapshot: Snapshot, view: View, now: datetime) -> Survey:
    counts = snapshot.counts()
    defaults = defaults_due(view, now)
    reason = stopped(spec, "janitor", snapshot, view)
    if reason is not None:
        return Survey("janitor", False, reason, defaults=defaults, counts=counts)
    claims = Claims(spec, view, now)
    unclaims = claims.unclaims()
    for claim in view.claims:
        if claim.id not in claims.stalled and snapshot.item(claim.item) is None:
            unclaims.append(Unclaim(claim.id, claim.item, "its item is closed"))
    released = frozenset(u.claim for u in unclaims)
    repairs: list[Repair] = []
    states: dict[int, str | None] = {}
    for item in snapshot.items:
        if view.ours(item.number):
            repair, states[item.number] = _repair(spec, view, item, released)
            if repair is not None:
                repairs.append(repair)
    return Survey(
        "janitor",
        True,
        unclaims=tuple(unclaims),
        archives=tuple(claims.archives(states.get, released)),
        repairs=tuple(repairs),
        defaults=defaults,
        counts=counts,
    )


def _repair(
    spec: FactorySpec, view: View, item: Item, released: frozenset[str]
) -> tuple[Repair | None, str | None]:
    """The item's repair, if it needs one, and the state it keeps."""
    prefix = spec.tracker.label_prefix.casefold()
    names = item.labels.names
    add: list[str] = []
    remove: list[str] = []
    why: list[str] = []
    keep = item.state
    if len(item.labels.states) > 1:
        known = view.item(item.number).state
        keep = known if known in item.labels.states else item.labels.states[-1]
        others = {prefix + state for state in item.labels.states if state != keep}
        remove += [name for name in names if name.casefold() in others]
        why.append(f"{len(item.labels.states)} state labels; kept {keep}")
    claim = view.claim(item.number)
    role = claim.role if claim is not None and claim.id not in released else None
    stray = [
        name
        for name in names
        if name.casefold().startswith(ROLE_PREFIX)
        and name[len(ROLE_PREFIX) :].casefold() != (role or "").casefold()
    ]
    if stray:
        remove += stray
        why.append("a role: label with no claim")
    if role is not None and role.casefold() not in {r.casefold() for r in item.labels.roles}:
        add.append(ROLE_PREFIX + role)
        why.append(f"a claim by {role} with no role: label")
    if keep == "released" and item.priority:
        remove += [name for name in names if name.casefold() == prefix + "priority"]
        why.append("priority on a released item")
    if not (add or remove):
        return None, keep
    return Repair(item.number, tuple(add), tuple(remove), "; ".join(why)), keep
