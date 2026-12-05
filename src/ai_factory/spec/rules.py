"""Validation rules that need more than the schema: each a function, spec → issues.

Rule numbers are those in docs/design/factory-spec.md. Rule 13 checks the
rendered bundles, so it lives in `render.omnigent_check`. Rules run only on a
spec that passed the schema.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta

from dateutil.rrule import rrulestr

from ai_factory.runtime.lifecycle import (
    LABEL_MAX_LENGTH,
    MODIFIERS,
    ROUTE,
    STATE,
    STATE_NAMES,
    reachable,
)
from ai_factory.spec.issues import Issue, Loc
from ai_factory.spec.model import (
    AUTOMATION_ROLES,
    CATALOG_ROLES,
    DOCTOR_ROLE,
    DatabricksSource,
    FactorySpec,
    GitHubSource,
    duration,
    is_alias,
    percent,
)
from ai_factory.spec.resolve import (
    CUSTOM_ROLE_MODEL,
    INTAKE_MODE_LOCS,
    check_roles,
    intake_modes,
    model_refs,
)

Rule = Callable[[FactorySpec], Iterator[Issue]]

RULES: list[Rule] = []


def rule(check: Rule) -> Rule:
    RULES.append(check)
    return check


def check(spec: FactorySpec) -> list[Issue]:
    """Run every rule on a spec that passed the schema."""
    return [issue for run in RULES for issue in run(spec)]


def _role_loc(spec: FactorySpec, name: str) -> Loc:
    """Where to point an issue about role `name`: its `enabled`, its entry, or `roles`."""
    if name in spec.roles.custom:
        return ("roles", "custom", name)
    role = getattr(spec.roles, name, None)
    if role is None:
        return ("roles",)
    return ("roles", name, "enabled") if not role.enabled else ("roles", name)


def _role_off(spec: FactorySpec, name: str) -> str:
    listed = name in spec.roles.listed()
    return f"`{name}` is off ({'enabled: false' if listed else 'not in roles'})"


def _turn_on(spec: FactorySpec, name: str) -> str:
    if name in spec.roles.listed():
        return f"remove enabled: false from roles.{name}"
    return f"add {name}: {{}} under roles"


def _same_login(a: str, b: str) -> bool:
    return a.casefold() == b.casefold()


# Rule 1: the schema parts pydantic can't express.


@rule
def rule_1_not_supported_yet(spec: FactorySpec) -> Iterator[Issue]:
    if spec.tracker.kind == "jira":
        yield Issue(
            1,
            ("tracker", "kind"),
            "the Jira tracker is not supported yet; it arrives in M5",
            "use kind: github",
        )
    if spec.agents.guardrails:
        yield Issue(
            1,
            ("agents", "guardrails"),
            "guardrail packs are not supported yet",
            "set guardrails: []",
        )


@rule
def rule_1_fields_that_dont_apply(spec: FactorySpec) -> Iterator[Issue]:
    if spec.tracker.kind != "jira":
        for field in ("site", "project", "status_map"):
            if field in spec.tracker.model_fields_set:
                yield Issue(
                    1,
                    ("tracker", field),
                    f"`tracker.{field}` is only for kind: jira",
                    "remove it",
                )
    if spec.repos.monorepo.mode == "adopt" and spec.repos.monorepo.stacks:
        yield Issue(
            1,
            ("repos", "monorepo", "stacks"),
            "stacks are scaffolded only with mode: create",
            "remove stacks, or use mode: create",
        )


@rule
def rule_1_custom_role_names(spec: FactorySpec) -> Iterator[Issue]:
    for name in spec.roles.custom:
        if name in CATALOG_ROLES:
            yield Issue(
                1,
                ("roles", "custom", name),
                f"custom role `{name}` has a catalog role's name",
                f"rename it, or configure the catalog role as roles.{name}",
            )
        elif name == DOCTOR_ROLE:
            yield Issue(
                1,
                ("roles", "custom", name),
                f"custom role `{name}` has the name of aif doctor's own agent, <factory>-{name}",
                "rename it",
            )


# Rule 2: every state, lane and intake mode in use has an enabled role.


@rule
def rule_2_lifecycle(spec: FactorySpec) -> Iterator[Issue]:
    enabled = spec.roles.enabled()
    modes = intake_modes(spec)
    if "foreman" not in enabled:
        yield Issue(
            2,
            _role_loc(spec, "foreman"),
            f"{_role_off(spec, 'foreman')}, but its tick dispatches every lane",
            _turn_on(spec, "foreman"),
        )
    first_states = {state for mode in modes for state in ROUTE[mode].first_states}
    states = reachable(
        first_states,
        test_checks=any(c.kind == "test" for c in spec.pipeline.checks),
        environments=bool(spec.release.environments),
    )
    needed: dict[str, str] = {}
    for name in states:
        role = STATE[name].role
        if role is not None and role not in enabled:
            needed.setdefault(role, name)
    for role, state in needed.items():
        yield Issue(
            2,
            _role_loc(spec, role),
            f"{_role_off(spec, role)}, but items in `{state}` need it to move on",
            _turn_on(spec, role),
        )
    for mode in modes:
        role = ROUTE[mode].role
        if role is not None and role not in enabled:
            yield Issue(
                2,
                INTAKE_MODE_LOCS[mode],
                f"intake.{mode} is on, but {_role_off(spec, role)}",
                f"{_turn_on(spec, role)}, or turn intake.{mode} off",
            )
    if not any(c.kind == "review" for c in spec.pipeline.checks):
        yield Issue(
            2,
            ("pipeline", "checks"),
            "there is no review check; every PR needs one",
            "add {key: review, kind: review, role: reviewer}",
        )


# Rule 3: who may run a check.


@rule
def rule_3_check_roles(spec: FactorySpec) -> Iterator[Issue]:
    keys: dict[str, int] = {}
    roles: dict[str, int] = {}
    for index, item in enumerate(spec.pipeline.checks):
        loc: Loc = ("pipeline", "checks", index)
        if item.key in keys:
            yield Issue(
                3,
                (*loc, "key"),
                f"check key `{item.key}` is already used by checks[{keys[item.key]}]",
                "give each check its own key",
            )
        keys.setdefault(item.key, index)
        catalog = "reviewer" if item.kind == "review" else "tester"
        fix = f"use {catalog} or a custom role with wiring: check"
        if item.role == "builder":
            yield Issue(3, (*loc, "role"), "a check's role can't be builder", fix)
        elif item.role in roles:
            yield Issue(
                3,
                (*loc, "role"),
                f"`{item.role}` already runs checks[{roles[item.role]}]; a role runs one check",
                "give this check its own role",
            )
        elif item.role not in check_roles(spec, item.kind):
            yield Issue(
                3,
                (*loc, "role"),
                f"a {item.kind} check's role is the {catalog} or a custom check role, "
                f"not `{item.role}`",
                fix,
            )
        roles.setdefault(item.role, index)


# Rule 4: what checks and automations reference.


@rule
def rule_4_references(spec: FactorySpec) -> Iterator[Issue]:
    enabled = spec.roles.enabled()
    listed = spec.roles.listed()
    for index, item in enumerate(spec.pipeline.checks):
        valid = item.role in check_roles(spec, item.kind) and item.role != "builder"
        if valid and item.role not in enabled:
            yield Issue(
                4,
                ("pipeline", "checks", index, "role"),
                f"check `{item.key}` runs {_role_off(spec, item.role)}",
                f"{_turn_on(spec, item.role)}, or remove the check",
            )
    for key, role in AUTOMATION_ROLES.items():
        settings = getattr(spec.automations, key)
        if settings is None:
            continue
        if settings.role is not None and settings.role != role:
            yield Issue(
                4,
                ("automations", key, "role"),
                f"the {key} automation always runs `{role}`, not `{settings.role}`",
                f"set role: {role}, or leave role out",
            )
        elif role not in listed:
            yield Issue(
                4,
                ("automations", key),
                f"automations.{key} runs `{role}`, which isn't in roles",
                f"add {role}: {{}} under roles, or remove automations.{key}",
            )
    used = {item.role for item in spec.pipeline.checks}
    for name, custom in spec.roles.custom.items():
        if custom.wiring == "check" and custom.enabled and name not in used:
            yield Issue(
                4,
                ("roles", "custom", name, "wiring"),
                f"`{name}` has wiring: check, but no check runs it",
                f"add a check with role: {name}, or use wiring: daily",
            )


# Rule 5: models resolve. (Harnesses are checked by the schema.)


@rule
def rule_5_models(spec: FactorySpec) -> Iterator[Issue]:
    aliases = spec.inference.models
    known = ", ".join(aliases)
    for loc, ref in model_refs(spec):
        if is_alias(ref) and ref not in aliases:
            yield Issue(
                5,
                loc,
                f"`{ref}` isn't an alias in inference.models",
                f"use {known}, or a model name such as system.ai.claude-opus-4-8",
            )
    # Imported here: the catalog reads the spec model, so it can't load before it.
    from ai_factory.catalog.load import catalog_roles

    catalog = catalog_roles()
    defaults: dict[str, list[str]] = {}
    for name, role in spec.roles.catalog().items():
        if role.model is None:
            defaults.setdefault(catalog[name].defaults.model, []).append(name)
    for name, custom in spec.roles.custom.items():
        if custom.model is None:
            defaults.setdefault(CUSTOM_ROLE_MODEL, []).append(name)
    for alias, names in defaults.items():
        if alias not in aliases:
            yield Issue(
                5,
                ("inference", "models"),
                f"{_and(names)} run{'' if len(names) > 1 else 's'} on `{alias}` by default, "
                f"but inference.models has no `{alias}`",
                f"add {alias}: <model name>, or set model on "
                + ("each of them" if len(names) > 1 else names[0]),
            )


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


# Rule 6: schedules.

MIN_INTERVAL = timedelta(minutes=10)
RRULE_ANCHOR = datetime(2016, 1, 1, tzinfo=UTC)
"""Omnigent's anchor for its interval check, so a schedule always gets the same verdict."""
RRULE_SPAN = timedelta(days=14)
_OMNIGENT_GAP = re.compile(r"fires every (\d+)s")


def rrule_problem(text: str) -> str | None:
    """Why `text` can't be an automation's schedule, or None if it can.

    Omnigent's validator decides first. It checks one day of fires; this also
    checks 14, so a close pair later in a weekly cycle is caught. The time zone
    doesn't change the verdict: Omnigent checks in UTC.
    """
    # Imported here: Omnigent's scheduler package takes a fifth of a second to load.
    from omnigent.server.scheduled.rrule import RRuleValidationError, validate_rrule

    try:
        validate_rrule(text, execution_target="connected_host")
    except RRuleValidationError as exc:
        reason = str(exc)
        gap = _OMNIGENT_GAP.search(reason)
        if gap:
            return _too_close(text, timedelta(seconds=int(gap.group(1))))
        if reason.startswith("Invalid RRULE"):
            detail = reason.partition("': ")[2] or reason
            return f"`{text}` isn't a valid RRULE: {detail[:1].lower()}{detail[1:]}"
        if reason in ("RRULE fires only once", "RRULE never fires"):
            return f"`{text}` {reason.removeprefix('RRULE ')}; a schedule repeats"
        return f"Omnigent refuses `{text}`: {reason}"
    rule = rrulestr(text.strip().upper().removeprefix("RRULE:"), dtstart=RRULE_ANCHOR)
    end = RRULE_ANCHOR + RRULE_SPAN
    previous: datetime | None = None
    for fire in rule:
        if fire > end:
            break
        if previous is not None and fire - previous < MIN_INTERVAL:
            return _too_close(text, fire - previous)
        previous = fire
    return None


def _too_close(text: str, gap: timedelta) -> str:
    seconds = int(gap.total_seconds())
    span = f"{seconds // 60} minutes" if seconds % 60 == 0 else f"{seconds} seconds"
    return f"`{text}` fires {span} apart at its closest; the minimum is 10 minutes"


@rule
def rule_6_schedules(spec: FactorySpec) -> Iterator[Issue]:
    for key in AUTOMATION_ROLES:
        settings = getattr(spec.automations, key)
        if settings is None or settings.rrule is None:
            continue
        problem = rrule_problem(settings.rrule)
        if problem is not None:
            yield Issue(
                6,
                ("automations", key, "rrule"),
                problem,
                "use a recurring RRULE with fires at least 10 minutes apart, such as "
                "FREQ=MINUTELY;INTERVAL=15",
            )


# Rule 7: deadlines.

ESCALATION_MAX = timedelta(hours=23)


@rule
def rule_7_deadlines(spec: FactorySpec) -> Iterator[Issue]:
    for name in ("merge", "staging", "prod"):
        gate = getattr(spec.autonomy, name)
        loc = ("autonomy", name, "deadline")
        if gate.mode in ("veto", "approve") and gate.deadline is None:
            yield Issue(
                7, loc, f"a {gate.mode} gate needs a deadline", "add one, such as deadline: 24h"
            )
        elif gate.mode in ("auto", "human") and gate.deadline is not None:
            yield Issue(7, loc, f"`{gate.mode}` gates have no deadline", "remove it")
    if duration(spec.escalation.deadline) > ESCALATION_MAX:
        yield Issue(
            7,
            ("escalation", "deadline"),
            f"`{spec.escalation.deadline}` is longer than 23h; claude-native stops waiting "
            "for an answer at 24h",
            "use 23h or less",
        )


# Rule 8: environments.


@rule
def rule_8_environments(spec: FactorySpec) -> Iterator[Issue]:
    envs = spec.release.environments
    if envs:
        count = Counter(env.stage for env in envs)
        for stage in ("staging", "prod"):
            if count[stage] == 0:
                yield Issue(
                    8,
                    ("release", "environments"),
                    f"there is no {stage} environment; with environments, there is one "
                    "staging and one prod",
                    f"add one with stage: {stage}, or remove release.environments",
                )
        seen_stage: set[str] = set()
        seen_name: set[str] = set()
        for index, env in enumerate(envs):
            if env.stage != "test" and env.stage in seen_stage:
                yield Issue(
                    8,
                    ("release", "environments", index, "stage"),
                    f"a second {env.stage} environment; there is exactly one",
                    "keep one, or use stage: test",
                )
            if env.name in seen_name:
                yield Issue(
                    8,
                    ("release", "environments", index, "name"),
                    f"environment `{env.name}` is listed twice",
                    "give each environment its own name",
                )
            seen_stage.add(env.stage)
            seen_name.add(env.name)
    by_name = {env.name: env for env in envs}
    tests = [env.name for env in envs if env.stage == "test"]
    for index, item in enumerate(spec.pipeline.checks):
        if item.environment is None:
            continue
        loc = ("pipeline", "checks", index, "environment")
        target = by_name.get(item.environment)
        if item.kind != "test":
            yield Issue(8, loc, "only test checks deploy to an environment", "remove it")
        elif target is None:
            yield Issue(
                8,
                loc,
                f"there is no environment `{item.environment}` in release.environments",
                f"use {', '.join(tests)}" if tests else "add it with stage: test",
            )
        elif target.stage != "test":
            yield Issue(
                8,
                loc,
                f"`{item.environment}` is a {target.stage} environment; test checks deploy only "
                "to stage: test",
                f"use {', '.join(tests)}" if tests else "add an environment with stage: test",
            )


# Rules 9 to 12.


@rule
def rule_9_owner_directs(spec: FactorySpec) -> Iterator[Issue]:
    owner = spec.trust.owner
    if not any(_same_login(owner, human) for human in spec.trust.directing_humans):
        yield Issue(
            9,
            ("trust", "directing_humans"),
            f"the owner `{owner}` isn't a directing human",
            f"add {owner} to directing_humans",
        )


@rule
def rule_10_sources(spec: FactorySpec) -> Iterator[Issue]:
    if spec.intake.scout.enabled and not spec.intake.scout.sources:
        yield Issue(
            10,
            ("intake", "scout", "sources"),
            "the scout is on but has no sources",
            "add a source, or turn the scout off",
        )
    if spec.intake.roadmap.enabled and not spec.intake.roadmap.docs:
        yield Issue(
            10,
            ("intake", "roadmap", "docs"),
            "the roadmap is on but names no documents",
            "add one, such as monorepo:docs/roadmap.md, or turn the roadmap off",
        )


@rule
def rule_11_label_length(spec: FactorySpec) -> Iterator[Issue]:
    prefix = spec.tracker.label_prefix
    longest = max((*STATE_NAMES, *MODIFIERS), key=len)
    if len(prefix) + len(longest) > LABEL_MAX_LENGTH:
        yield Issue(
            11,
            ("tracker", "label_prefix"),
            f"the label `{prefix}{longest}` would have {len(prefix) + len(longest)} characters; "
            f"GitHub allows {LABEL_MAX_LENGTH}",
            f"shorten label_prefix to {LABEL_MAX_LENGTH - len(longest)} characters or fewer",
        )


@rule
def rule_12_repos(spec: FactorySpec) -> Iterator[Issue]:
    factory = spec.repos.factory.name
    monorepo = spec.repos.monorepo.name
    if _same_login(factory, monorepo):
        yield Issue(
            12,
            ("repos", "monorepo", "name"),
            "the monorepo is the factory repo",
            "keep the spec and the generated files in a repo of their own",
        )
    tracker = spec.tracker.repo
    if not _same_login(tracker, factory) and not _same_login(tracker, monorepo):
        yield Issue(
            12,
            ("tracker", "repo"),
            f"`{tracker}` is neither the factory repo nor the monorepo",
            f"use {monorepo} (the default) or {factory}",
        )


# Rules 14 to 19.


@rule
def rule_14_connections(spec: FactorySpec) -> Iterator[Issue]:
    for index, source in enumerate(spec.intake.scout.sources):
        if isinstance(source, DatabricksSource | GitHubSource):
            continue
        name = source.connection or source.kind
        if name not in spec.connections:
            loc: Loc = ("intake", "scout", "sources", index)
            yield Issue(
                14,
                (*loc, "connection") if source.connection else loc,
                f"the {source.kind} source reads through connections.{name}, which isn't set",
                f"add connections.{name}"
                + ("" if source.connection else ", or name another with connection:"),
            )
    from ai_factory.catalog.load import FACTORY_SERVER

    if FACTORY_SERVER in spec.connections:
        yield Issue(
            14,
            ("connections", FACTORY_SERVER),
            f"`{FACTORY_SERVER}` is the name of the Brain's MCP server in every bundle",
            "rename the connection, and the sources that name it",
        )
    humans = spec.trust.directing_humans
    for key, conn in spec.connections.items():
        loc = ("connections", key, "owner")
        if conn.auth == "u2m_shared":
            if conn.owner is None:
                yield Issue(
                    14,
                    loc,
                    "a u2m_shared connection shares one person's login, so it needs an owner",
                    "set owner to a directing human",
                )
            elif not any(_same_login(conn.owner, human) for human in humans):
                yield Issue(
                    14,
                    loc,
                    f"`{conn.owner}` isn't a directing human",
                    f"use one of {', '.join(humans)}, or add {conn.owner} to "
                    "trust.directing_humans",
                )
        elif conn.owner is not None:
            yield Issue(14, loc, "only a u2m_shared connection has an owner", "remove it")


@rule
def rule_15_host_profiles(spec: FactorySpec) -> Iterator[Issue]:
    for index, env in enumerate(spec.release.environments):
        if env.deploy_from == "host" and env.stage != "test" and env.profile is None:
            yield Issue(
                15,
                ("release", "environments", index, "profile"),
                f"a {env.stage} environment deployed from the host needs its own profile",
                "set profile, or use deploy_from: actions",
            )


@rule
def rule_16_goals_and_budget(spec: FactorySpec) -> Iterator[Issue]:
    seen: dict[str, int] = {}
    for index, goal in enumerate(spec.intake.goals):
        if goal.key in seen:
            yield Issue(
                16,
                ("intake", "goals", index, "key"),
                f"goal key `{goal.key}` is already used by goals[{seen[goal.key]}]",
                "give each goal its own key",
            )
        seen.setdefault(goal.key, index)
    if percent(spec.limits.budget.warn_at) >= 100:
        yield Issue(
            16,
            ("limits", "budget", "warn_at"),
            "warn_at must be below 100%; at 100% the budget holds the factory",
            "use a lower percentage, such as 80%",
        )


PROJECT_NAME_MAX_LENGTH = 100
LONGEST_PROJECT_SUFFIX = " · Operations"


@rule
def rule_17_project_names(spec: FactorySpec) -> Iterator[Issue]:
    name = spec.omnigent.project_prefix + LONGEST_PROJECT_SUFFIX
    if len(name) > PROJECT_NAME_MAX_LENGTH:
        loc: Loc = (
            ("omnigent", "project_prefix")
            if "project_prefix" in spec.omnigent.model_fields_set
            else ("factory", "display_name")
        )
        most = PROJECT_NAME_MAX_LENGTH - len(LONGEST_PROJECT_SUFFIX)
        yield Issue(
            17,
            loc,
            f"the project `{name}` would have {len(name)} characters; Omnigent allows "
            f"{PROJECT_NAME_MAX_LENGTH}",
            f"set omnigent.project_prefix to {most} characters or fewer",
        )


@rule
def rule_18_inference_identity(spec: FactorySpec) -> Iterator[Issue]:
    if (
        spec.inference.identity == "owner"
        and spec.limits.budget.gateway_tokens_per_hour is not None
    ):
        yield Issue(
            18,
            ("limits", "budget", "gateway_tokens_per_hour"),
            "the AI Gateway limit is set on the factory's principal; with identity: owner, "
            "inference runs as you",
            "remove it, or use identity: principal",
        )


@rule
def rule_19_one_owner(spec: FactorySpec) -> Iterator[Issue]:
    factory = spec.repos.factory.name.split("/", 1)[0]
    monorepo = spec.repos.monorepo.name.split("/", 1)[0]
    if not _same_login(factory, monorepo):
        yield Issue(
            19,
            ("repos", "monorepo", "name"),
            f"the monorepo's owner `{monorepo}` isn't the factory repo's, `{factory}`; the "
            "factory's GitHub App is private, so it installs only on its own account",
            f"keep both repos under {factory}, or both under {monorepo}",
        )
