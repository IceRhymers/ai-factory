"""`aif plan` and `aif apply`: the providers' order, the prompt and the exit codes.

`apply` plans and shows the plan, asks once, then applies it one provider at
a time, in `PROVIDERS` order. A provider is planned again if anything was
applied since its plan, since it may depend on what was. `apply` stops at the
first change that waits on someone else, prints what to ask for, and exits 3;
the re-run carries on from there. The state is saved after each change.

With `--only`, the selected provider's dependencies are planned too, but not
shown. If one of them has changes to apply, the selected provider's changes
wait on it, and `apply` refuses them.
"""

import dataclasses
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from ai_factory.doctor.system import System
from ai_factory.errors import AifError
from ai_factory.provision import registration
from ai_factory.provision.app import AppProvider
from ai_factory.provision.brain import BrainProvider
from ai_factory.provision.context import Clients, Context, Provider, Waiting
from ai_factory.provision.databricks import DatabricksProvider
from ai_factory.provision.github import GitHubProvider
from ai_factory.provision.host import HostProvider
from ai_factory.provision.model import PROVIDERS, SYMBOLS, Change, Plan
from ai_factory.provision.omnigent import OmnigentProvider
from ai_factory.provision.paths import user_home
from ai_factory.provision.registration import Registration
from ai_factory.render.pipeline import graphviz
from ai_factory.spec.model import FactorySpec

DONE = 0
FAILED = 1
CHANGES = 2
"""`aif plan --detailed-exitcode`: there are changes."""
WAITING = 3
"""`aif apply` stopped: waiting on someone else."""


def providers() -> list[Provider]:
    """The providers this aif has, in apply order."""
    return [
        GitHubProvider(),
        AppProvider(),
        DatabricksProvider(),
        HostProvider(),
        OmnigentProvider(),
        BrainProvider(),
    ]


@dataclass
class Machine:
    """What `doctor`, `plan` and `apply` run against: this machine's home and
    platform, the providers, the clients, for `doctor` the rest of the system,
    and Graphviz's `dot`, which `apply` draws the pipeline with. `transports`
    are for `aif credential`, which needs no spec. Tests give a machine of
    their own."""

    home: Path = field(default_factory=user_home)
    platform: str = sys.platform
    providers: Sequence[Provider] = field(default_factory=providers)
    clients: Callable[[FactorySpec, str | None], Clients] = Clients.of
    system: System = field(default_factory=System)
    dot: Callable[[], str | None] = graphviz
    transports: Mapping[str, httpx.BaseTransport] = field(default_factory=dict)


def ordered(available: Sequence[Provider], only: str | None = None) -> list[Provider]:
    """The providers in apply order; with `only`, that one and what it needs."""
    by_name = {p.name: p for p in available}
    if len(by_name) != len(available) or not set(by_name) <= set(PROVIDERS):
        raise ValueError(f"providers must be distinct and among {PROVIDERS}")
    for p in available:
        if any(PROVIDERS.index(n) >= PROVIDERS.index(p.name) for n in p.needs):
            raise ValueError(f"{p.name} can need only the providers before it")
    if only is None:
        chosen = set(by_name)
    else:
        chosen, todo = set(), [only]
        while todo:
            name = todo.pop()
            if name in by_name and name not in chosen:
                chosen.add(name)
                todo.extend(by_name[name].needs)
    return [by_name[name] for name in PROVIDERS if name in chosen]


def plan(ctx: Context, available: Sequence[Provider], only: str | None = None) -> Plan:
    """Plan every provider, or `only` one. Writes nothing but the state."""
    _check_name(ctx)
    planned = _plan(ctx, available, only)
    ctx.state.save()
    return Plan(ctx.spec.factory.name, [c for rows in planned.values() for c in rows], ctx.prune)


def show(plan: Plan, echo: Callable[[str], None]) -> None:
    """The plan, then what each wait on someone else asks for."""
    for line in plan.lines():
        echo(line)
    requests = plan.requests()
    if requests:
        echo("")
        echo("Waiting on someone else:")
        for change in requests:
            echo(f"  {change.resource}: {change.request}")
            if change.link:
                echo(f"    {change.link}")


def apply(
    ctx: Context,
    available: Sequence[Provider],
    only: str | None = None,
    *,
    confirm: Callable[[str], bool],
) -> int:
    """Plan, show the plan, ask once, then apply. Returns the exit code."""
    _check_name(ctx)
    factory = ctx.spec.factory.name
    planned = _plan(ctx, available, only)
    ctx.state.save()
    whole = Plan(factory, [c for rows in planned.values() for c in rows], ctx.prune)
    show(whole, ctx.echo)
    blocked = next((c for c in whole.changes if c.after is not None), None)
    if blocked is not None:
        raise AifError(
            f"{blocked.provider} needs {blocked.after}, which has changes to apply first",
            f"run aif apply --only {blocked.after}, or aif apply",
        )
    wait = next((c for c in whole.changes if c.on_person), None)
    first = whole.changes.index(wait) if wait else len(whole.changes)
    if not any(c.acts(ctx.prune) for c in whole.changes[:first]):
        registration.register(ctx.paths, Registration.of(ctx.spec, ctx.root))
        if wait is None:
            ctx.echo("Nothing to do.")
            return DONE
        _stopped(ctx, str(wait.resource), wait.request or "", wait.link)
        return WAITING
    if not confirm(f"Apply these changes to {factory}?"):
        ctx.echo("Cancelled: nothing changed.")
        return FAILED
    registration.register(ctx.paths, Registration.of(ctx.spec, ctx.root))
    by_name = {p.name: p for p in available}
    applied = 0
    try:
        for name, rows in planned.items():
            provider = by_name[name]
            if applied:
                rows = _checked(provider, provider.plan(ctx))
            for change in rows:
                if change.on_person:
                    _stopped(ctx, str(change.resource), change.request or "", change.link)
                    return WAITING
                if change.after is not None:
                    raise AifError(f"{change.resource} still waits on {change.after}")
                if not change.acts(ctx.prune):
                    continue
                ctx.echo(f"{name}: {SYMBOLS[change.action]} {change.resource}")
                try:
                    provider.apply(ctx, change)
                except Waiting as waiting:
                    _stopped(ctx, str(change.resource), waiting.request, waiting.link)
                    return WAITING
                finally:
                    ctx.state.save()
                applied += 1
    finally:
        ctx.state.save()
    ctx.echo(f"Applied {_count(applied, 'change')} to {factory}.")
    return DONE


def _plan(ctx: Context, available: Sequence[Provider], only: str | None) -> dict[str, list[Change]]:
    """Each shown provider's changes. With `only`, its dependencies are planned
    first, and its changes wait on the first of them with changes to apply."""
    shown: dict[str, list[Change]] = {}
    unapplied: list[str] = []
    for provider in ordered(available, only):
        rows = _checked(provider, provider.plan(ctx))
        if only is None or provider.name == only:
            if only is not None and unapplied:
                rows = [_after(c, unapplied[0], ctx.prune) for c in rows]
            shown[provider.name] = rows
        if any(_unapplied(c, ctx.prune) for c in rows):
            unapplied.append(provider.name)
    return shown


def _checked(provider: Provider, rows: list[Change]) -> list[Change]:
    for change in rows:
        if change.provider != provider.name:
            raise ValueError(f"{provider.name} planned {change.provider}'s {change.resource}")
    return rows


def _unapplied(change: Change, prune: bool) -> bool:
    return change.acts(prune) or change.action == "waiting"


def _after(change: Change, provider: str, prune: bool) -> Change:
    if change.acts(prune):
        return dataclasses.replace(change, action="waiting", after=provider)
    return change


def _check_name(ctx: Context) -> None:
    registration.check(ctx.paths, Registration.of(ctx.spec, ctx.root))


def _stopped(ctx: Context, what: str, request: str, link: str | None) -> None:
    ctx.echo("")
    ctx.echo(f"Waiting on someone else for {what}: {request}")
    if link:
        ctx.echo(f"  {link}")
    ctx.echo("Run aif apply again once they are done.")


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"
