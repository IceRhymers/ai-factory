# Factory spec: `factory.yaml`

`factory.yaml` (the FactorySpec) is the contract between the Architect and the
code ([ADR 0001](../adr/0001-ai-factory-initializer.md) decision 5). The
Architect writes it, a human can edit it, and `aif` validates, renders and
applies it. It lives at the root of the factory repo.

Unknown keys are errors. Omnigent's own loader ignores some unknown keys, so
`aif` checks its bundles itself
([m0-plan.md](m0-plan.md#rule-13-bundles-omnigent-accepts)). Durations are
written `30m`, `12h`, `3d`. Every change takes effect through `aif apply`;
changes to [runtime fields](#runtime-and-structural-fields) only reload the
Brain.

## Annotated example

```yaml
spec_version: 1

factory:
  name: acme                      # slug: prefixes agents (acme-builder) and automations (acme:tick)
  display_name: Acme AI Factory
  timezone: America/Chicago       # schedules, deadlines and the dates in release versions

repos:
  factory:
    name: acme/acme-factory
    visibility: private
  monorepo:
    name: acme/acme-monorepo
    mode: create                  # create | adopt
    stacks: [dab-python, databricks-app-fastapi]   # catalog stacks scaffolded on create

workspace:                        # on the Omnigent host; agents never work in a human's checkout
  clone: ~/.local/share/ai-factory/acme/monorepo   # Omnigent puts worker worktrees in <clone>-worktrees/

tracker:
  kind: github                    # github | jira (M5)
  repo: acme/acme-monorepo        # where items live; defaults to the monorepo
  label_prefix: "factory:"
  close_on: merge                 # merge ("Closes #n" in the PR) | release

omnigent:
  server: http://127.0.0.1:6767
  host: acme                      # the factory's own host, set up by `aif apply`; defaults to factory.name
  project_prefix: Acme            # projects "Acme · Plan", "Acme · Build", …; defaults to display_name
  token_env: AIF_OMNIGENT_TOKEN   # the owner's token; only when Omnigent login is on

identity:                         # the running factory acts as itself; only setup runs as you (operations.md)
  github:
    app: acme-factory             # GitHub App on both repos; `aif apply` creates it (one click by an org owner)
  databricks:
    workspace: https://acme.cloud.databricks.com   # required: the workspace the factory lives in
    service_principal: acme-factory   # the dev target, and inference in principal mode; created by `aif apply`
    profile: acme-factory         # OAuth M2M CLI profile `aif apply` writes on the host
  warn_before: 14d                # notice ahead of any credential's known expiry

inference:
  provider: databricks            # Databricks AI Gateway / model serving
  identity: principal             # principal: as identity.databricks | owner: your own login on the factory host
  harness: claude-native          # default for every role (spike S1); or codex-native
  models:                         # aliases → AI Gateway model names (doctor checks they exist)
    strong: system.ai.claude-opus-5-5
    fast: system.ai.claude-sonnet-4-6

connections:                      # sources as Unity Catalog external MCP services, called as identity.databricks
  slack: {service: main.acme_factory.slack, auth: m2m}       # the connection holds a bot credential
  jira:  {service: main.acme_factory.jira,  auth: u2m_shared, owner: alice, expires_after: 90d}
  glean: {service: main.acme_factory.glean, auth: u2m_shared, owner: alice}

roles:                            # catalog roles; omit one or set enabled: false to turn it off
  foreman:   {model: fast}
  builder:   {model: strong, max_concurrent: 2}
  reviewer:  {model: strong, max_concurrent: 2, overlay: roles/reviewer.md}  # review standards from discovery
  tester:    {model: strong, max_concurrent: 1}
  ci_medic:  {model: strong}
  release:   {model: fast}
  clarifier: {model: strong}
  intake:    {model: strong}
  scout:     {model: fast}
  product:   {model: strong}
  janitor:   {model: fast}
  docs:      {enabled: false}
  custom:
    security_reviewer:
      description: Reviews changes that touch auth, secrets or Unity Catalog grants
      prompt: roles/security_reviewer.md
      model: strong
      wiring: check               # check (used by pipeline.checks) | daily (runs in the daily lane)

pipeline:
  base_branch: main
  checks:                         # verdicts every PR head needs, in order (review kinds, then test kinds)
    - {key: review,   kind: review, role: reviewer}
    - {key: security, kind: review, role: security_reviewer, paths: ["**/auth/**", "**/grants/**"]}
    - {key: e2e,      kind: test,   role: tester, environment: dev}
  pr:
    required_ci: [ci]             # GitHub checks that must be green; mirrored into the ruleset
    merge_method: squash
    max_changed_lines: 600        # builders split bigger work

intake:
  prd:
    location: issue_body
    sections: [Summary, Context, Scope, Out of scope, Acceptance criteria, Test plan]
  issues:       {enabled: true}   # issue forms apply source:human
  conversation: {enabled: true}   # the owner chats with acme-intake: "+" on "Acme · Plan" in the sidebar
  scout:
    enabled: true
    max_proposals_per_run: 5
    sources:
      - {kind: slack, channels: ["#data-platform-requests"]}
      - {kind: jira, jql: "project = DATA AND labels = factory-candidate"}
      - {kind: glean, queries: ["data platform feature request"]}
      - {kind: databricks, signals: [job_failures]}
      - {kind: github, signals: [flaky_tests]}
  roadmap:
    enabled: true
    docs: ["monorepo:docs/roadmap.md"]
  goals:                          # standing goals; the product role turns them into work when the backlog runs low
    - key: ops-health
      goal: Improve the operational health of every project (failing jobs, flaky tests, noisy alerts)
      per_project: true           # one workstream epic per monorepo project
      max_open: 3                 # open items per workstream
      triage: true                # items start proposed (keep or drop); false starts them in clarifying
  triage:                         # the owner keeps or drops agent-sourced items, one Inbox notice each
    max_open: 5                   # triage notices open at once; more proposals wait
    deadline: 3d
    default: drop                 # an ignored proposal is closed as not planned
  clarify:
    max_open: 1                   # one clarification in front of the owner at a time

autonomy:                         # auto | veto | approve | human
  merge:   {mode: auto}
  staging: {mode: auto}
  prod:    {mode: veto, deadline: 12h}

release:
  versioning: calver              # calver (2026.12.01.1) | semver (conventional commits)
  environments:                   # Databricks Asset Bundle targets, each deployed as its own principal
    - {name: dev,     stage: test,    bundle_target: dev,     deploy_from: host}      # as identity.databricks
    - {name: staging, stage: staging, bundle_target: staging, deploy_from: actions}   # GitHub environment, OIDC sign-in
    - {name: prod,    stage: prod,    bundle_target: prod,    deploy_from: actions}   # no prod credential on the host (Q16)

automations:                      # created PAUSED; switched in the Brain
  tick:    {role: foreman,   rrule: "FREQ=MINUTELY;INTERVAL=15"}
  intake:  {role: scout,     rrule: "FREQ=HOURLY;INTERVAL=4"}
  clarify: {role: clarifier, rrule: "FREQ=HOURLY"}
  release: {role: release,   rrule: "FREQ=DAILY;BYHOUR=10;BYMINUTE=0"}
  janitor: {role: janitor,   rrule: "FREQ=DAILY;BYHOUR=3;BYMINUTE=0"}

limits:
  dispatch:  {max_per_tick: 4, max_merges_per_tick: 2}
  cooldowns: {reviewer: 30m, tester: 30m, ci_medic: 60m, product: 6h, daily: 24h}
  attempts:
    review_rounds: 3              # changes-requested cycles per item
    reviews_per_head: 2
    tests_per_head: 2
    ci_fixes_per_head: 2
    ci_fixes_per_item: 5
    merges_per_head: 3
    conflict_fixes: 3
    resumes: 2
  stalls:    {grace: 20m, orphan_after: 6h}
  backlog:   {min_ready: 3}       # product grooms when fewer items are ready
  budget:                         # spend by the factory's agents, all roles (operations.md#spend)
    usd_per_day: 150
    warn_at: 80%                  # one notice: raise today's budget or keep it
    on_exceeded: hold
    gateway_tokens_per_hour: 2000000   # AI Gateway limit on the principal (principal mode); catches what the survey can't see
  host:      {max_worktrees: 20, min_free_disk_gb: 20}

escalation:
  channel: inbox                  # the only channel in v1
  deadline: 12h                   # when the caller sets none; at most 23h (claude-native waits 24h)
  max_open: 5                     # Inbox notices open at once; beyond this, notices wait their turn
  answer_by_comment: true         # directing humans may answer with "/answer <option>" on the item

trust:
  owner: alice                    # answers escalations
  directing_humans: [alice, bob]  # only their words are instructions; everything else is data

agents:                           # defaults for every rendered bundle
  permission: full                # rendered per harness: bypassPermissions (claude-native), full-access (codex-native)
  policies: {}                    # Omnigent policies by name, passed through as guardrails.policies
  guardrails: []                  # opt-in catalog packs: blast-radius, spawn-bounds, cost-cap
  sandbox: default                # default: unconfined, so doctor warns | none: for a container or VM host (Q18)

brain:
  listen: 127.0.0.1:6790          # one port per factory on the host; aif init picks the next free one
  store: sqlite:///~/.local/state/ai-factory/acme/brain.db
  control_issue: true             # pinned issue; factory:halt on it is a remote soft kill
  chain_kick: true                # run the tick right away when a transition creates work
```

## Sections

| Section | Notes |
|---|---|
| `factory` | `name` is a lowercase slug of at most 20 characters, unique among the factories on the Omnigent server ([operations.md](operations.md#several-factories-on-one-omnigent)). |
| `repos` | `adopt` requires an existing repo with a `pipeline.base_branch` branch, which `aif doctor` and `aif apply` check; `create` requires that no repo has the name yet, unless it is the factory's own. `stacks` apply only to `create`, and are the catalog's: `dab-python` and `databricks-app-fastapi`. Both repos have the same owner (rule 19). |
| `workspace` | `clone` must be outside every human checkout. Worker worktrees aren't configured: Omnigent creates them in `<clone>-worktrees/` ([protocol.md](protocol.md#claims-and-worktrees)). |
| `omnigent` | `host` names the factory's own host, which `aif apply` sets up and runs as a service next to the Brain ([operations.md](operations.md#several-factories-on-one-omnigent)). It defaults to `factory.name` and must be unique on the server; a host that runs another factory's or your own sessions is refused. `project_prefix` names the factory's four projects ([protocol.md](protocol.md#omnigent-projects)) and must be unique on the server. |
| `tracker` | `close_on: merge` means the release train also tracks closed items in `integrated` and `staged`. Jira adds `site`, `project` and a `status_map` from lifecycle states to Jira statuses; `kind: jira` parses, but fails as not supported yet until M5. |
| `identity` | What the running factory acts as ([operations.md](operations.md#identity-the-factory-acts-as-itself)). `databricks.workspace` is required: the `https://` URL of the workspace the factory lives in. The host's provider uses it for the AI Gateway, `aif apply` for the principal, and the stacks for `databricks.yml`; `aif apply` finds your own profile by it ([m1-plan.md](m1-plan.md#decisions), D1). `aif apply` creates the App and the service principal when they don't exist, asking for an org owner or workspace admin when you aren't one. `databricks.profile` may name an existing profile instead; if it is a person's, `aif doctor` warns that the factory runs as that person. Staging and prod principals are named `<factory>-<environment>` unless an environment sets `service_principal`; test environments deploy as the factory's own principal and profile. The factory's principal is created in both inference modes, since the dev target deploys as it ([Q17](open-questions.md)). |
| `inference` | Every role resolves to a harness and a model. `identity` says whose login every call runs as: `principal`, the default, is `identity.databricks`; `owner` is your own Databricks login, made once on the factory host. `aif init` asks ([operations.md](operations.md#whose-login-runs-inference)). A role may set `harness` and `model` (an alias or a literal model name; the `databricks-*` serving-endpoint spellings work too). The v1 harnesses are `claude-native` and `codex-native`, the two that passed spike S1. |
| `connections` | Each key is a source MCP server: a Unity Catalog external MCP service (`<catalog>.<schema>.<service>`) that `aif apply` registers, with `auth` `m2m` (a machine credential held by the connection) or `u2m_shared` (one person's login, shared; `owner` names them). `expires_after` is the provider's refresh-token lifetime, if it has one. A scout source of kind `slack` uses `connections.slack` unless it names another with `connection`. |
| `roles` | Catalog roles take `enabled`, `model`, `harness`, `max_concurrent` and `overlay` (a file appended to the catalog prompt). Custom roles also need `description`, `prompt` and `wiring`. A catalog role left out is off and gets no bundle; one with `enabled: false` keeps its bundle. Without a `roles` section, the core roles are on: foreman, builder, reviewer, ci_medic, release, clarifier and janitor. A role listed with no value (`builder:`) is on with its defaults, as `builder: {}` is. Paths are relative to the factory repo. |
| `pipeline.checks` | `kind: review` checks run in `in-review`, `kind: test` checks in `testing`. `paths` limits a check to PRs touching those globs. With no test checks, items go from `in-review` to `ready-to-merge`. Without `checks`, there is one: `{key: review, kind: review, role: reviewer}`. |
| `intake` | Routing from each mode to a first state is fixed by the protocol ([protocol.md](protocol.md#intake-routing)). Triage is one Inbox notice per proposal; `triage.max_open` limits how many are open at once. `goals` are standing objectives, not items: each becomes an `epic` (one per project with `per_project`) that the groom lane draws work from ([protocol.md](protocol.md#grooming)). |
| `autonomy` | `merge`, `staging` and `prod` gate the release path. See [autonomy gates](protocol.md#autonomy-gates). Triage and clarification always go to the owner and are set under `intake`. |
| `release.environments` | Optional: without it, the release train only merges and tags. When set, exactly one `staging` and one `prod` environment; any number of `test` ones. Each names a bundle target present in every stack's `databricks.yml`. `deploy_from: host` deploys from the host with `profile` (default: `identity.databricks.profile`); `deploy_from: actions` runs the monorepo's deploy workflow in the GitHub environment of the same name, signing in with workload identity federation ([operations.md](operations.md#environments-and-data), Q16). |
| `automations` | Keys are fixed in v1, and each runs one role: `tick` the foreman, `intake` the scout, `clarify` the clarifier, `release` the release role, `janitor` the janitor. An automation exists when its role is enabled, on the schedule in [protocol.md](protocol.md#automations) unless it sets `rrule`. Optional per automation: `prompt` (a file in the factory repo, rendered like an overlay; else the catalog's), `max_cost_usd` (native on Omnigent scheduled tasks), `model`. All run with `session_mode: new` in the clone, filed in their phase's project; `release` also gets `base_branch: origin/<pipeline.base_branch>` for a fresh worktree per run. `aif render` writes each to `automations/<key>.yaml`. |
| `limits` | Read by the survey on every call. `budget` is measured as in [operations.md](operations.md#spend); `gateway_tokens_per_hour` is set on the AI Gateway by `aif apply`, in `principal` mode only. |
| `escalation` | Every escalation has two or three options, a default and a deadline; `approve` gates use `hold` as the default. `deadline` applies to worker asks and escalation notices; gates and triage have their own. |
| `agents` | Everything here is rendered into every bundle. `permission: full` is the only value in v1 and becomes each harness's full-access mode. `sandbox: none` renders `os_env.sandbox.type: none`, for a factory host whose container or VM is its boundary. With `default` the bundles have no `os_env`. Omnigent confines a session's harness only when its agent declares a sandbox, so either way the factory's sessions reach whatever the host's user can, and with `default` `aif doctor` warns. On Linux, a `default` session still needs `bwrap` on `PATH` to start (spike S10d). Which sandbox the bundles should declare is open ([Q18](open-questions.md)). The renderer always turns off the `scheduled_tasks`, `memory`, `policies`, `projects` and `browser` tool groups, and `user_inbox` for every role but the foreman (none can be overridden). It writes tool names as the harness shows them (`mcp__omnigent__sys_*`, `mcp__omnigent__factory__*`, on both harnesses), and starts every claude-native prompt by loading its tools ([spike T0](spike-results.md#t0-tool-names-models-and-instruction-size)). No bundle gets `spawn: true`: the Brain creates worker sessions, not the foreman. `guardrails` parses, but must be empty until its milestone. |
| `brain` | `store` is a SQLAlchemy URL, so Lakebase is a URL change. `listen` is a port no other factory on the machine uses. |

## Validation rules

`aif validate` fails on any of these:

1. Schema: unknown keys, wrong types, bad durations, `spec_version` unknown,
   and fields for a later milestone (`tracker.kind: jira`, a non-empty
   `agents.guardrails`), which fail as not supported yet. Fields that don't
   apply fail too: `stacks` with `mode: adopt`, and the Jira-only tracker
   fields on a GitHub tracker. A custom role can't take a catalog role's name,
   or `doctor`, which names `aif doctor`'s own agent, `<factory>-doctor`.
2. Every lifecycle state the spec uses has a lane and an enabled role that
   moves items out of it (for example, a `kind: test` check needs an enabled
   tester or custom check role, and `ready` needs the builder). The same
   holds for lanes and intake modes: the foreman runs the tick, a conversation
   needs the intake role, the scout the scout role, and a roadmap or goals the
   product role. There is at least one `kind: review` check. The foreman,
   builder and release are always needed, and the clarifier whenever items can
   reach `clarifying`; ci_medic, docs and daily custom roles are optional.
3. A check's role is never `builder`, and no role appears twice in `checks`.
   Check keys are unique. A `review` check's role is the reviewer or a custom
   check role, and a `test` check's the tester or a custom check role.
4. Every role referenced by `checks`, `automations` and gates is enabled.
   Custom roles with `wiring: check` are referenced by a check. Each
   automation runs its key's role. Settings under `automations.<key>` need
   that role listed in `roles`, but it may be `enabled: false`, so the
   automation is ready when the role is turned on.
5. Every model alias resolves, including the defaults: a role without
   `model` runs on its catalog alias (`fast` for the foreman, release, scout
   and janitor, `strong` for the others and for custom roles). Every harness
   is `claude-native` or `codex-native`.
6. RRULEs parse, fire more than once, and fire no more often than every 10
   minutes. Omnigent's own validator decides, and `aif` also checks 14 days of
   fires, so a close pair later in the week is caught.
7. `veto` and `approve` gates have a deadline, and `auto` and `human` gates
   have none; `intake.triage.default` is `keep` or `drop`;
   `escalation.deadline` is at most 23 hours.
8. `release.environments`, when set, has one `staging` and one `prod`, and
   unique names. Only test checks set `environment`; it exists and has
   `stage: test`.
9. `trust.owner` is in `trust.directing_humans`.
10. The scout has at least one source when enabled; `roadmap.docs` is
    non-empty when enabled.
11. `label_prefix` plus the longest state name fits GitHub's 50-character
    label limit.
12. `repos.factory.name` and `repos.monorepo.name` differ, and the tracker
    repo is one of them.
13. The rendered bundles load with Omnigent's spec loader, and every tool a
    role's prompt names is one its bundle registers. Every `overlay`, custom
    `prompt` and automation `prompt` file exists, outside `bundles/` and
    `automations/`, and renders. A bundle's `instructions.md` is at most
    10,000 bytes on claude-native, as the shell quotes it, and 32,000 on
    codex-native ([spike T0](spike-results.md#t0-tool-names-models-and-instruction-size)).
14. Every scout source except `databricks` and `github` resolves to a
    connection; every `u2m_shared` connection has an `owner` in
    `trust.directing_humans`, and no other connection has one. No connection
    is named `factory`, the Brain's MCP server in every bundle.
15. A `deploy_from: host` environment other than `stage: test` sets
    `profile`.
16. Goal keys are unique slugs; `budget.warn_at` is below 100%.
17. `omnigent.project_prefix` plus ` · Operations` fits Omnigent's 100-character
    project names.
18. `inference.identity` is `principal` or `owner`; with `owner`,
    `limits.budget.gateway_tokens_per_hour` is unset.
19. `repos.factory.name` and `repos.monorepo.name` have the same owner. The
    App is private, and a private App installs only on the account that owns
    it ([m1-plan.md](m1-plan.md#decisions), D2).

GitHub logins and repo names compare without regard to case, as on GitHub.

`aif doctor` checks what can't be known statically: that the identities and
connections answer (and when their credentials expire), that inference runs as
`inference.identity` says, endpoints and profiles exist, the bundle targets
exist, and no other factory on the server already uses the `factory.name`, the
`omnigent.host`, the `project_prefix` or the `brain.listen` port.

## Runtime and structural fields

| Kind | Fields | `aif apply` does |
|---|---|---|
| Runtime | `limits` (except `budget.gateway_tokens_per_hour`), `autonomy`, `escalation`, `intake` (except `conversation`), `roles.*.enabled` (a disabled role keeps its installed bundle), `roles.*.max_concurrent`, `pipeline.checks`, `trust` | reloads the Brain |
| Structural | everything else | re-renders bundles and workflows, updates Omnigent and GitHub, then reloads the Brain |
