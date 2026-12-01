# Factory spec: `factory.yaml`

`factory.yaml` (the FactorySpec) is the contract between the Architect and the
code ([ADR 0001](../adr/0001-ai-factory-initializer.md) decision 5). The
Architect writes it, a human can edit it, and `aif` validates, renders and
applies it. It lives at the root of the factory repo.

Unknown keys are errors, as in Omnigent's own specs. Durations are written
`30m`, `12h`, `3d`. Every change takes effect through `aif apply`; changes to
[runtime fields](#runtime-and-structural-fields) only reload the Brain.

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
  host: auto                      # connected host that runs agents; auto = the only one
  token_env: AIF_OMNIGENT_TOKEN   # only when Omnigent login is on

inference:
  provider: databricks            # Databricks AI Gateway / model serving
  profile: acme                   # Databricks CLI profile on the host
  harness: claude-native          # default for every role (spike S1); or codex-native
  models:                         # aliases → AI Gateway model names (doctor checks they exist)
    strong: system.ai.claude-opus-4-8
    fast: system.ai.claude-sonnet-4-6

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
  conversation: {enabled: true}   # the owner chats with acme-intake in Omnigent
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
  environments:                   # Databricks Asset Bundle targets
    - {name: dev,     stage: test,    bundle_target: dev,     profile: acme-dev}
    - {name: staging, stage: staging, bundle_target: staging, profile: acme-staging}
    - {name: prod,    stage: prod,    bundle_target: prod,    profile: acme-prod}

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
  budget:    {usd_per_day: 150, on_exceeded: hold}   # measurement: open question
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
  policies: []                    # Omnigent policy specs, passed through; none by default
  guardrails: []                  # opt-in catalog packs: blast-radius, spawn-bounds, cost-cap

brain:
  listen: 127.0.0.1:6790
  store: sqlite:///~/.local/state/ai-factory/acme/brain.db
  control_issue: true             # pinned issue; factory:halt on it is a remote soft kill
  chain_kick: true                # run the tick right away when a transition creates work
```

## Sections

| Section | Notes |
|---|---|
| `factory` | `name` is a lowercase slug of at most 20 characters. |
| `repos` | `adopt` requires an existing repo with a default branch; `stacks` apply only to `create`. |
| `workspace` | `clone` must be outside every human checkout. Worker worktrees aren't configured: Omnigent creates them in `<clone>-worktrees/` ([protocol.md](protocol.md#claims-and-worktrees)). |
| `tracker` | `close_on: merge` means the release train also tracks closed items in `integrated` and `staged`. Jira adds `site`, `project` and a `status_map` from lifecycle states to Jira statuses. |
| `inference` | Every role resolves to a harness and a model. A role may set `harness` and `model` (an alias or a literal model name; the `databricks-*` serving-endpoint spellings work too). The v1 harnesses are `claude-native` and `codex-native`, the two that passed spike S1. |
| `roles` | Catalog roles take `enabled`, `model`, `harness`, `max_concurrent` and `overlay` (a file appended to the catalog prompt). Custom roles also need `description`, `prompt` and `wiring`. |
| `pipeline.checks` | `kind: review` checks run in `in-review`, `kind: test` checks in `testing`. `paths` limits a check to PRs touching those globs. With no test checks, items go from `in-review` to `ready-to-merge`. |
| `intake` | Routing from each mode to a first state is fixed by the protocol ([protocol.md](protocol.md#intake-routing)). Triage is one Inbox notice per proposal; `triage.max_open` limits how many are open at once. |
| `autonomy` | `merge`, `staging` and `prod` gate the release path. See [autonomy gates](protocol.md#autonomy-gates). Triage and clarification always go to the owner and are set under `intake`. |
| `release.environments` | Exactly one `staging` and one `prod` environment; any number of `test` ones. Each names a bundle target present in every stack's `databricks.yml`. |
| `automations` | Keys are fixed in v1 (`tick`, `intake`, `clarify`, `release`, `janitor`). Optional per automation: `prompt` (else the catalog's), `max_cost_usd` (native on Omnigent scheduled tasks), `model`. All run with `session_mode: new` in the clone; `release` also gets `base_branch` for a fresh worktree per run. |
| `limits` | Read by the survey on every call. |
| `escalation` | Every escalation has two or three options, a default and a deadline; `approve` gates use `hold` as the default. `deadline` applies to worker asks and escalation notices; gates and triage have their own. |
| `agents` | Everything here is rendered into every bundle. `permission: full` is the only value in v1 and becomes each harness's full-access mode. The renderer always adds `tool_groups.scheduled_tasks: false` (can't be overridden), writes tool names as the harness shows them (`mcp__omnigent__sys_*`, `mcp__omnigent__factory__*`), and starts every prompt with `WaitForMcpServers(["omnigent"])`. No bundle gets `spawn: true`: the Brain creates worker sessions, not the foreman. |
| `brain` | `store` is a SQLAlchemy URL, so Lakebase is a URL change. |

## Validation rules

`aif validate` fails on any of these:

1. Schema: unknown keys, wrong types, bad durations, `spec_version` unknown.
2. Every lifecycle state the spec uses has a lane and an enabled role that
   moves items out of it (for example, a `kind: test` check needs an enabled
   tester or custom check role, and `ready` needs the builder).
3. A check's role is never `builder`, and no role appears twice in `checks`.
4. Every role referenced by `checks`, `automations` and gates is enabled.
   Custom roles with `wiring: check` are referenced by a check.
5. Every model alias resolves; every harness is `claude-native` or
   `codex-native`.
6. RRULEs parse and fire no more often than every 10 minutes.
7. `veto` and `approve` gates have a deadline; `intake.triage.default` is
   `keep` or `drop`; `escalation.deadline` is at most 23 hours.
8. `release.environments` has one `staging` and one `prod`; every check's
   `environment` exists and has `stage: test`.
9. `trust.owner` is in `trust.directing_humans`.
10. The scout has at least one source when enabled; `roadmap.docs` is
    non-empty when enabled.
11. `label_prefix` plus the longest state name fits GitHub's 50-character
    label limit.
12. `repos.factory.name` and `repos.monorepo.name` differ, and the tracker
    repo is one of them.
13. The rendered bundles load with Omnigent's spec loader, and every tool a
    role's prompt names is one its bundle registers.

`aif doctor` checks what can't be known statically: that the MCP servers
behind scout sources are connected, endpoints and profiles exist, and the
bundle targets exist.

## Runtime and structural fields

| Kind | Fields | `aif apply` does |
|---|---|---|
| Runtime | `limits`, `autonomy`, `escalation`, `intake` (except `conversation`), `roles.*.enabled` (a disabled role keeps its installed bundle), `roles.*.max_concurrent`, `pipeline.checks`, `trust` | reloads the Brain |
| Structural | everything else | re-renders bundles and workflows, updates Omnigent and GitHub, then reloads the Brain |
