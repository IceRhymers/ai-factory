"""The FactorySpec: pydantic models for `factory.yaml`.

Every model is closed (`extra="forbid"`), so an unknown key is a rule 1 issue
with its path. Defaults live here, not in the templates. A default that
depends on another field (`display_name` on `name`, `omnigent.host` on
`factory.name`, and so on) is filled in by `FactorySpec` after validation,
unless the spec sets the field itself.
"""

import re
from datetime import timedelta
from pathlib import PurePosixPath
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    StringConstraints,
    model_validator,
)

# Patterns. Each has a message in PATTERN_MESSAGES, used instead of the regex
# when a value doesn't match.
DURATION_PATTERN = r"^[1-9][0-9]*[mhd]$"
PERCENT_PATTERN = r"^(100|[1-9]?[0-9])%$"
SLUG_PATTERN = r"^[a-z][a-z0-9-]*$"
NAME_PATTERN = r"^[a-z][a-z0-9_]*$"
REPO_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+$"
LOGIN_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$"
HOST_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
APP_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9-]*$"
PROFILE_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
ENV_VAR_PATTERN = r"^[A-Z_][A-Z0-9_]*$"
UC_SERVICE_PATTERN = r"^[A-Za-z0-9_]+\.[A-Za-z0-9_]+\.[A-Za-z0-9_]+$"
DOC_REF_PATTERN = r"^(monorepo|factory):[^\s:]\S*$"
URL_PATTERN = r"^https?://[^\s/]+(/\S*)?$"
WORKSPACE_PATTERN = r"^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?$"
HOST_PATH_PATTERN = r"^(~|/)\S*$"
LISTEN_PATTERN = r"^[A-Za-z0-9.-]+:[0-9]{1,5}$"
BRANCH_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._/-]*$"
RRULE_PATTERN = r"^(RRULE:)?[A-Za-z]+=[^;\s]+(;[A-Za-z]+=[^;\s]+)*$"

PATTERN_MESSAGES = {
    DURATION_PATTERN: "a duration is a whole number and a unit (m, h or d), such as 30m, 12h or 3d",
    PERCENT_PATTERN: "a percentage is a whole number from 0 to 100 and a % sign, such as 80%",
    SLUG_PATTERN: "use lowercase letters, digits and dashes, starting with a letter",
    NAME_PATTERN: "use lowercase letters, digits and underscores, starting with a letter",
    REPO_PATTERN: "a repo is written owner/name, as on GitHub",
    LOGIN_PATTERN: "a GitHub login: letters, digits and dashes",
    HOST_NAME_PATTERN: "use letters, digits, dots, dashes and underscores",
    APP_PATTERN: "a GitHub App name: letters, digits and dashes",
    PROFILE_PATTERN: "use letters, digits, dots, dashes and underscores",
    ENV_VAR_PATTERN: "an environment variable name: capitals, digits and underscores",
    UC_SERVICE_PATTERN: "a Unity Catalog service is written <catalog>.<schema>.<service>",
    DOC_REF_PATTERN: "name the repo and the path, such as monorepo:docs/roadmap.md",
    URL_PATTERN: "an http:// or https:// URL",
    WORKSPACE_PATTERN: "the workspace's https:// URL, such as https://acme.cloud.databricks.com",
    HOST_PATH_PATTERN: "an absolute path on the host, or one starting with ~",
    LISTEN_PATTERN: "an address and a port, such as 127.0.0.1:6790",
    BRANCH_PATTERN: "a git branch name",
    RRULE_PATTERN: "one RFC 5545 RRULE line, such as FREQ=MINUTELY;INTERVAL=15",
}

CATALOG_ROLES: tuple[str, ...] = (
    "foreman",
    "builder",
    "reviewer",
    "tester",
    "ci_medic",
    "release",
    "clarifier",
    "intake",
    "scout",
    "product",
    "janitor",
    "docs",
)
"""The catalog's roles, in the order the spec and the docs list them."""
DOCTOR_ROLE = "doctor"
"""No role may have this name: `aif doctor` uploads an agent of its own,
`<factory>-doctor`, to try a session on the factory host."""

CORE_ROLES: tuple[str, ...] = (
    "foreman",
    "builder",
    "reviewer",
    "ci_medic",
    "release",
    "clarifier",
    "janitor",
)
"""The roles a spec without a `roles` section gets."""

AUTOMATION_ROLES: dict[str, str] = {
    "tick": "foreman",
    "intake": "scout",
    "clarify": "clarifier",
    "release": "release",
    "janitor": "janitor",
}
"""Each automation key and the role it runs (fixed in v1)."""

DEFAULT_RRULES: dict[str, str] = {
    "tick": "FREQ=MINUTELY;INTERVAL=15",
    "intake": "FREQ=HOURLY;INTERVAL=4",
    "clarify": "FREQ=HOURLY",
    "release": "FREQ=DAILY;BYHOUR=10;BYMINUTE=0",
    "janitor": "FREQ=DAILY;BYHOUR=3;BYMINUTE=0",
}
"""Each automation's schedule when the spec sets no `rrule` (protocol.md)."""

HARNESSES: tuple[str, ...] = ("claude-native", "codex-native")

STACKS: tuple[str, ...] = ("dab-python", "databricks-app-fastapi")
"""The catalog's stacks, which a created monorepo is scaffolded from."""

_DURATION_UNITS = {"m": "minutes", "h": "hours", "d": "days"}
_ALIAS_RE = re.compile(NAME_PATTERN)


def duration(value: str) -> timedelta:
    """Return a `Duration` string (`30m`, `12h`, `3d`) as a timedelta."""
    return timedelta(**{_DURATION_UNITS[value[-1]]: int(value[:-1])})


def percent(value: str) -> int:
    """Return a `Percent` string (`80%`) as an int."""
    return int(value[:-1])


def is_alias(model: str) -> bool:
    """Whether a role's `model` is written as an alias rather than a model name.

    Aliases are bare words (`strong`, `fast`). Model names have a dot or a
    dash (`system.ai.claude-opus-5-5`, `databricks-claude-sonnet-4`).
    """
    return _ALIAS_RE.fullmatch(model) is not None


def _check_timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(
            f"unknown time zone {value!r}; use an IANA name such as America/Chicago or UTC"
        ) from None
    return value


def _check_repo_path(value: str) -> str:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or value.startswith("~") or ".." in path.parts:
        raise ValueError(f"{value!r} must be a path inside the factory repo, such as roles/x.md")
    return value


def _check_listen(value: str) -> str:
    port = int(value.rsplit(":", 1)[1])
    if not 1 <= port <= 65535:
        raise ValueError(f"port {port} is out of range; use 1 to 65535")
    return value


def _no_default(schema: dict[str, Any]) -> None:
    schema.pop("default", None)


def _empty_means_defaults(data: Any) -> Any:
    """`builder:` with no value lists the role with its defaults, as `builder: {}` does."""
    if isinstance(data, dict):
        return {key: {} if value is None else value for key, value in data.items()}
    return data


def derived() -> Any:
    """A field whose default `FactorySpec` derives from other fields.

    The placeholder is never seen: `FactorySpec` replaces it after validation.
    The JSON Schema shows no default, and the field's description says what
    it defaults to.
    """
    return Field(default="", json_schema_extra=_no_default)


def _pattern(pattern: str, **kwargs: Any) -> Any:
    return StringConstraints(pattern=pattern, **kwargs)


Duration = Annotated[str, _pattern(DURATION_PATTERN)]
Percent = Annotated[str, _pattern(PERCENT_PATTERN)]
Slug = Annotated[str, _pattern(SLUG_PATTERN)]
Name = Annotated[str, _pattern(NAME_PATTERN, max_length=30)]
Repo = Annotated[str, _pattern(REPO_PATTERN)]
Login = Annotated[str, _pattern(LOGIN_PATTERN)]
RRule = Annotated[str, _pattern(RRULE_PATTERN)]
Text = Annotated[str, StringConstraints(min_length=1)]
Timezone = Annotated[str, AfterValidator(_check_timezone)]
RepoPath = Annotated[str, AfterValidator(_check_repo_path)]
Harness = Literal["claude-native", "codex-native"]
Stack = Literal["dab-python", "databricks-app-fastapi"]
ModelRef = Text
"""A model alias from `inference.models`, or a literal model name."""


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)


# factory, repos, workspace


class FactoryInfo(Model):
    """Who the factory is."""

    name: Annotated[str, _pattern(SLUG_PATTERN, max_length=20)]
    """Lowercase slug, at most 20 characters, unique on the Omnigent server. Prefixes
    agents (`acme-builder`) and automations (`acme:tick`)."""
    display_name: Text = derived()
    """The name people see. Defaults to `name`."""
    timezone: Timezone = "UTC"
    """IANA time zone for schedules, deadlines and the dates in release versions."""


class FactoryRepo(Model):
    """The factory repo: the spec, overlays and the generated files."""

    name: Repo
    """`owner/name` on GitHub."""
    visibility: Literal["private", "internal", "public"] = "private"


class Monorepo(Model):
    """The repo the factory works on."""

    name: Repo
    """`owner/name` on GitHub."""
    mode: Literal["create", "adopt"] = "adopt"
    """`adopt` an existing repo with a default branch, or `create` one."""
    stacks: list[Stack] = []
    """Catalog stacks scaffolded on `create`: `dab-python`, `databricks-app-fastapi`."""


class Repos(Model):
    """The factory repo and the monorepo; they must differ."""

    factory: FactoryRepo
    monorepo: Monorepo


class Workspace(Model):
    """Where the factory works on the Omnigent host."""

    clone: Annotated[str, _pattern(HOST_PATH_PATTERN)] = derived()
    """The factory's clone of the monorepo, outside every human checkout. Omnigent puts
    worker worktrees in `<clone>-worktrees/`. Defaults to
    `~/.local/share/ai-factory/<factory.name>/monorepo`."""


# tracker, omnigent, identity, inference, connections


class Tracker(Model):
    """Where items live."""

    kind: Literal["github", "jira"] = "github"
    """`github`; `jira` parses, but isn't supported until M5."""
    repo: Repo = derived()
    """The repo items live in. Defaults to the monorepo."""
    label_prefix: Text = "factory:"
    """Prefix of the state and modifier labels."""
    close_on: Literal["merge", "release"] = "merge"
    """`merge`: the PR closes the item. `release`: the release train closes it."""
    site: Text | None = None
    """Jira only: the site."""
    project: Text | None = None
    """Jira only: the project key."""
    status_map: dict[str, Text] = {}
    """Jira only: lifecycle state to Jira status."""


class Omnigent(Model):
    """The Omnigent server the factory runs on."""

    server: Annotated[str, _pattern(URL_PATTERN)] = "http://127.0.0.1:6767"
    host: Annotated[str, _pattern(HOST_NAME_PATTERN, max_length=64)] = derived()
    """The factory's own host, set up by `aif apply`. Defaults to `factory.name`."""
    project_prefix: Text = derived()
    """Names the factory's four projects (`<prefix> · Plan`, …). Defaults to
    `factory.display_name`."""
    token_env: Annotated[str, _pattern(ENV_VAR_PATTERN)] | None = None
    """The environment variable holding the owner's Omnigent token, when login is on."""


class GitHubIdentity(Model):
    app: Annotated[str, _pattern(APP_PATTERN, max_length=34)] = derived()
    """The factory's GitHub App, on both repos. Defaults to `<factory.name>-factory`."""


class DatabricksIdentity(Model):
    workspace: Annotated[str, _pattern(WORKSPACE_PATTERN)]
    """The `https://` URL of the workspace the factory lives in. `aif apply` finds your own
    profile by it."""
    service_principal: Annotated[str, _pattern(PROFILE_PATTERN)] = derived()
    """The factory's service principal. Defaults to `<factory.name>-factory`."""
    profile: Annotated[str, _pattern(PROFILE_PATTERN)] = derived()
    """The OAuth M2M CLI profile on the host. Defaults to `<factory.name>-factory`."""


class Identity(Model):
    """What the running factory acts as; only setup runs as you."""

    github: GitHubIdentity = Field(default_factory=GitHubIdentity)
    databricks: DatabricksIdentity
    warn_before: Duration = "14d"
    """Notice ahead of any credential's known expiry."""


class Inference(Model):
    """Which harness and model each role runs on, and whose login pays."""

    provider: Literal["databricks"] = "databricks"
    identity: Literal["principal", "owner"] = "principal"
    """`principal`: as `identity.databricks`. `owner`: your own login on the factory host."""
    harness: Harness = "claude-native"
    """The default harness for every role."""
    models: Annotated[dict[Name, Text], Field(min_length=1)]
    """Aliases (`strong`, `fast`) to AI Gateway model names."""


class Connection(Model):
    """A source MCP server: a Unity Catalog external MCP service."""

    service: Annotated[str, _pattern(UC_SERVICE_PATTERN)]
    """`<catalog>.<schema>.<service>`."""
    auth: Literal["m2m", "u2m_shared"]
    """`m2m`: a machine credential held by the connection. `u2m_shared`: one person's
    login, shared."""
    owner: Login | None = None
    """For `u2m_shared`: whose login it is. Must be a directing human."""
    expires_after: Duration | None = None
    """The provider's refresh-token lifetime, if it has one."""


# roles


class CatalogRole(Model):
    """A catalog role. Left out of `roles`, it is off and gets no bundle."""

    enabled: bool = True
    """`false` keeps the role's bundle but gives it no work."""
    model: ModelRef | None = None
    """An alias from `inference.models` or a model name. Defaults to the catalog's."""
    harness: Harness | None = None
    """Defaults to `inference.harness`."""
    max_concurrent: PositiveInt | None = None
    """Sessions of this role at once. Defaults to the catalog's."""
    overlay: RepoPath | None = None
    """A file appended to the catalog prompt."""


class CustomRole(Model):
    """A role the catalog doesn't have."""

    description: Text
    prompt: RepoPath
    """The role's prompt, a file in the factory repo."""
    wiring: Literal["check", "daily"]
    """`check`: used by `pipeline.checks`. `daily`: runs in the daily lane."""
    enabled: bool = True
    model: ModelRef | None = None
    """An alias from `inference.models` or a model name. Defaults to `strong`."""
    harness: Harness | None = None
    """Defaults to `inference.harness`."""
    max_concurrent: PositiveInt | None = None
    """Defaults to 1."""


class Roles(Model):
    """The factory's roles. Without this section, the core roles are on: foreman,
    builder, reviewer, ci_medic, release, clarifier and janitor."""

    foreman: CatalogRole | None = None
    builder: CatalogRole | None = None
    reviewer: CatalogRole | None = None
    tester: CatalogRole | None = None
    ci_medic: CatalogRole | None = None
    release: CatalogRole | None = None
    clarifier: CatalogRole | None = None
    intake: CatalogRole | None = None
    scout: CatalogRole | None = None
    product: CatalogRole | None = None
    janitor: CatalogRole | None = None
    docs: CatalogRole | None = None
    custom: dict[Name, CustomRole] = {}
    """Custom roles by name. A name can't be a catalog role's."""

    @model_validator(mode="before")
    @classmethod
    def _listed_without_value(cls, data: Any) -> Any:
        return _empty_means_defaults(data)

    @classmethod
    def core(cls) -> Self:
        return cls(**{name: CatalogRole() for name in CORE_ROLES})

    def catalog(self) -> dict[str, CatalogRole]:
        """The catalog roles the spec lists, enabled or not, in catalog order."""
        listed = {name: getattr(self, name) for name in CATALOG_ROLES}
        return {name: role for name, role in listed.items() if role is not None}

    def listed(self) -> dict[str, CatalogRole | CustomRole]:
        """Every role the spec lists: catalog roles first, then custom ones."""
        return {**self.catalog(), **self.custom}

    def enabled(self) -> set[str]:
        return {name for name, role in self.listed().items() if role.enabled}


# pipeline


class Check(Model):
    """A verdict every PR head needs."""

    key: Slug
    kind: Literal["review", "test"]
    """`review` checks run in `in-review`, `test` checks in `testing`."""
    role: Name
    """The reviewer, the tester, or a custom role with `wiring: check`. Never the builder."""
    paths: list[Text] = []
    """Limits the check to PRs touching these globs."""
    environment: Slug | None = None
    """For a test check: the `release.environments` entry it deploys to."""


class PullRequests(Model):
    required_ci: list[Text] = []
    """GitHub checks that must be green; mirrored into the ruleset."""
    merge_method: Literal["squash", "merge", "rebase"] = "squash"
    max_changed_lines: PositiveInt = 600
    """Builders split bigger work."""


class Pipeline(Model):
    """How a PR gets from `building` to `ready-to-merge`."""

    base_branch: Annotated[str, _pattern(BRANCH_PATTERN)] = "main"
    checks: list[Check] = [Check(key="review", kind="review", role="reviewer")]
    """In order: review kinds, then test kinds."""
    pr: PullRequests = Field(default_factory=PullRequests)


# intake


class Prd(Model):
    location: Literal["issue_body"] = "issue_body"
    sections: list[Text] = [
        "Summary",
        "Context",
        "Scope",
        "Out of scope",
        "Acceptance criteria",
        "Test plan",
    ]


class Issues(Model):
    enabled: bool = True
    """Issue forms; a directing human's issue starts in `clarifying`."""


class Conversation(Model):
    enabled: bool = False
    """The owner chats with the intake agent from the Plan project."""


class SlackSource(Model):
    kind: Literal["slack"]
    channels: Annotated[list[Text], Field(min_length=1)]
    connection: Name | None = None
    """The connection to read through. Defaults to `connections.slack`."""


class JiraSource(Model):
    kind: Literal["jira"]
    jql: Text
    connection: Name | None = None
    """The connection to read through. Defaults to `connections.jira`."""


class GleanSource(Model):
    kind: Literal["glean"]
    queries: Annotated[list[Text], Field(min_length=1)]
    connection: Name | None = None
    """The connection to read through. Defaults to `connections.glean`."""


class DatabricksSource(Model):
    kind: Literal["databricks"]
    signals: Annotated[list[Literal["job_failures"]], Field(min_length=1)]


class GitHubSource(Model):
    kind: Literal["github"]
    signals: Annotated[list[Literal["flaky_tests"]], Field(min_length=1)]


Source = Annotated[
    SlackSource | JiraSource | GleanSource | DatabricksSource | GitHubSource,
    Field(discriminator="kind"),
]


class Scout(Model):
    enabled: bool = False
    max_proposals_per_run: PositiveInt = 5
    sources: list[Source] = []


class Roadmap(Model):
    enabled: bool = False
    docs: list[Annotated[str, _pattern(DOC_REF_PATTERN)]] = []
    """Roadmap documents, each `monorepo:<path>` or `factory:<path>`."""


class Goal(Model):
    """A standing goal; the product role turns it into work when the backlog runs low."""

    key: Slug
    goal: Text
    per_project: bool = False
    """One workstream epic per monorepo project."""
    max_open: PositiveInt = 3
    """Open items per workstream."""
    triage: bool = True
    """Items start `proposed`; `false` starts them in `clarifying`."""


class Triage(Model):
    """The owner keeps or drops agent-sourced items, one Inbox notice each."""

    max_open: PositiveInt = 5
    deadline: Duration = "3d"
    default: Literal["keep", "drop"] = "drop"
    """What an ignored proposal gets at the deadline."""


class Clarify(Model):
    max_open: PositiveInt = 1
    """Clarifications in front of the owner at once."""


class Intake(Model):
    """Where work comes from."""

    prd: Prd = Field(default_factory=Prd)
    issues: Issues = Field(default_factory=Issues)
    conversation: Conversation = Field(default_factory=Conversation)
    scout: Scout = Field(default_factory=Scout)
    roadmap: Roadmap = Field(default_factory=Roadmap)
    goals: list[Goal] = []
    triage: Triage = Field(default_factory=Triage)
    clarify: Clarify = Field(default_factory=Clarify)


# autonomy, release, automations


class Gate(Model):
    mode: Literal["auto", "veto", "approve", "human"]
    deadline: Duration | None = None
    """Required for `veto` and `approve`."""


class Autonomy(Model):
    """Gates on the release path."""

    merge: Gate = Gate(mode="auto")
    staging: Gate = Gate(mode="auto")
    prod: Gate = Gate(mode="approve", deadline="24h")


class Environment(Model):
    """A Databricks Asset Bundle target, deployed as its own principal."""

    name: Slug
    stage: Literal["test", "staging", "prod"]
    bundle_target: Text = derived()
    """Defaults to `name`."""
    deploy_from: Literal["host", "actions"] = derived()
    """`host`: from the factory host with `profile`. `actions`: the monorepo's deploy
    workflow, in the GitHub environment of the same name. Defaults to `host` for
    `stage: test`, else `actions`."""
    profile: Annotated[str, _pattern(PROFILE_PATTERN)] | None = None
    """For `deploy_from: host`. Defaults to `identity.databricks.profile` on test stages."""
    service_principal: Annotated[str, _pattern(PROFILE_PATTERN)] | None = None
    """Defaults to `<factory.name>-<name>` for staging and prod, and to
    `identity.databricks.service_principal` on test stages."""

    @model_validator(mode="after")
    def _defaults(self) -> Self:
        if "bundle_target" not in self.model_fields_set:
            self.bundle_target = self.name
        if "deploy_from" not in self.model_fields_set:
            self.deploy_from = "host" if self.stage == "test" else "actions"
        return self


class Release(Model):
    versioning: Literal["calver", "semver"] = "calver"
    """`calver` (2026.12.01.1) or `semver` (from conventional commits)."""
    environments: list[Environment] = []
    """Without environments, the release train only merges and tags."""


class Automation(Model):
    """An Omnigent automation, created paused."""

    role: Name | None = None
    """The role it runs; fixed by its key."""
    rrule: RRule | None = None
    """Its schedule. Defaults to the protocol's."""
    prompt: RepoPath | None = None
    """A prompt file replacing the catalog's."""
    max_cost_usd: PositiveFloat | None = None
    model: ModelRef | None = None
    """Overrides the role's model for this automation's runs."""


class Automations(Model):
    """One automation per key, each running a fixed role. An automation exists when its
    role is enabled."""

    tick: Automation | None = None
    intake: Automation | None = None
    clarify: Automation | None = None
    release: Automation | None = None
    janitor: Automation | None = None

    @model_validator(mode="before")
    @classmethod
    def _listed_without_value(cls, data: Any) -> Any:
        return _empty_means_defaults(data)


# limits, escalation, trust, agents, brain


class DispatchLimits(Model):
    max_per_tick: PositiveInt = 4
    max_merges_per_tick: PositiveInt = 2


class Cooldowns(Model):
    reviewer: Duration = "30m"
    tester: Duration = "30m"
    ci_medic: Duration = "60m"
    product: Duration = "6h"
    daily: Duration = "24h"


class Attempts(Model):
    review_rounds: PositiveInt = 3
    """Changes-requested cycles per item."""
    reviews_per_head: PositiveInt = 2
    tests_per_head: PositiveInt = 2
    ci_fixes_per_head: PositiveInt = 2
    ci_fixes_per_item: PositiveInt = 5
    merges_per_head: PositiveInt = 3
    conflict_fixes: PositiveInt = 3
    resumes: PositiveInt = 2


class Stalls(Model):
    grace: Duration = "20m"
    orphan_after: Duration = "6h"


class Backlog(Model):
    min_ready: NonNegativeInt = 3
    """Product grooms when fewer items are ready."""


class Budget(Model):
    """Spend by the factory's agents, all roles."""

    usd_per_day: PositiveFloat = 150
    warn_at: Percent = "80%"
    """One notice: raise today's budget or keep it."""
    on_exceeded: Literal["hold"] = "hold"
    gateway_tokens_per_hour: PositiveInt | None = None
    """AI Gateway limit on the principal (principal mode only)."""


class HostLimits(Model):
    max_worktrees: PositiveInt = 20
    min_free_disk_gb: PositiveInt = 20


class Limits(Model):
    """Read by the survey on every call."""

    dispatch: DispatchLimits = Field(default_factory=DispatchLimits)
    cooldowns: Cooldowns = Field(default_factory=Cooldowns)
    attempts: Attempts = Field(default_factory=Attempts)
    stalls: Stalls = Field(default_factory=Stalls)
    backlog: Backlog = Field(default_factory=Backlog)
    budget: Budget = Field(default_factory=Budget)
    host: HostLimits = Field(default_factory=HostLimits)


class Escalation(Model):
    channel: Literal["inbox"] = "inbox"
    deadline: Duration = "12h"
    """When the caller sets none; at most 23h (claude-native waits 24h)."""
    max_open: PositiveInt = 5
    """Inbox notices open at once."""
    answer_by_comment: bool = True
    """Directing humans may answer with `/answer <option>` on the item."""


class Trust(Model):
    owner: Login
    """Answers escalations."""
    directing_humans: list[Login] = Field(default_factory=list, json_schema_extra=_no_default)
    """Only their words are instructions; everything else is data. Defaults to the owner."""


class Agents(Model):
    """Defaults for every rendered bundle."""

    permission: Literal["full"] = "full"
    """Each harness's full-access mode."""
    policies: dict[Text, dict[str, Any]] = {}
    """Omnigent policies by name, passed through as the bundle's `guardrails.policies`.
    Omnigent's loader checks them (rule 13)."""
    guardrails: list[Literal["blast-radius", "spawn-bounds", "cost-cap"]] = []
    """Opt-in catalog packs; not supported yet."""
    sandbox: Literal["default", "none"] = "default"
    """`none` renders `os_env.sandbox.type: none` into each bundle, for a factory
    host whose container or VM is its boundary. With `default` the bundles have
    no `os_env`, and Omnigent sandboxes only an agent that declares a sandbox, so
    their sessions are unconfined too, and `aif doctor` warns."""


class Brain(Model):
    listen: Annotated[str, _pattern(LISTEN_PATTERN), AfterValidator(_check_listen)] = (
        "127.0.0.1:6790"
    )
    """One port per factory on the host."""
    store: Text = derived()
    """A SQLAlchemy URL. Defaults to `sqlite:///~/.local/state/ai-factory/<factory.name>/brain.db`."""
    control_issue: bool = True
    """A pinned issue; `factory:halt` on it is a remote soft kill."""
    chain_kick: bool = True
    """Run the tick right away when a transition creates work."""

    @property
    def port(self) -> int:
        return int(self.listen.rsplit(":", 1)[1])


class FactorySpec(Model):
    """factory.yaml: the contract between the Architect and the code."""

    model_config = ConfigDict(title="FactorySpec")

    spec_version: Literal[1]
    factory: FactoryInfo
    repos: Repos
    workspace: Workspace = Field(default_factory=Workspace)
    tracker: Tracker = Field(default_factory=Tracker)
    omnigent: Omnigent = Field(default_factory=Omnigent)
    identity: Identity
    inference: Inference
    connections: dict[Name, Connection] = {}
    """Sources as Unity Catalog external MCP services, called as `identity.databricks`."""
    roles: Roles = Field(default_factory=Roles.core)
    pipeline: Pipeline = Field(default_factory=Pipeline)
    intake: Intake = Field(default_factory=Intake)
    autonomy: Autonomy = Field(default_factory=Autonomy)
    release: Release = Field(default_factory=Release)
    automations: Automations = Field(default_factory=Automations)
    limits: Limits = Field(default_factory=Limits)
    escalation: Escalation = Field(default_factory=Escalation)
    trust: Trust
    agents: Agents = Field(default_factory=Agents)
    brain: Brain = Field(default_factory=Brain)

    @model_validator(mode="after")
    def _derive_defaults(self) -> Self:
        name = self.factory.name

        def fill(model: BaseModel, field: str, value: Any) -> None:
            if field not in model.model_fields_set:
                setattr(model, field, value)
                # setattr marks the field as set; it stays "set by the spec" only.
                model.model_fields_set.discard(field)

        fill(self.factory, "display_name", name)
        fill(self.workspace, "clone", f"~/.local/share/ai-factory/{name}/monorepo")
        fill(self.tracker, "repo", self.repos.monorepo.name)
        fill(self.omnigent, "host", name)
        fill(self.omnigent, "project_prefix", self.factory.display_name)
        fill(self.identity.github, "app", f"{name}-factory")
        fill(self.identity.databricks, "service_principal", f"{name}-factory")
        fill(self.identity.databricks, "profile", f"{name}-factory")
        fill(self.brain, "store", f"sqlite:///~/.local/state/ai-factory/{name}/brain.db")
        fill(self.trust, "directing_humans", [self.trust.owner])
        for env in self.release.environments:
            if env.stage == "test":
                fill(env, "profile", self.identity.databricks.profile)
                fill(env, "service_principal", self.identity.databricks.service_principal)
            else:
                fill(env, "service_principal", f"{name}-{env.name}")
        return self
