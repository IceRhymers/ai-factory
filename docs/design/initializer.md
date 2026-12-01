# Initializer: how `aif` creates a factory

The initializer turns a conversation and a crawl of your systems into a running
factory. It follows [ADR 0001](../adr/0001-ai-factory-initializer.md) decision 4:
agents do the parts that need judgment (discover, interview, propose), and code
does the parts that change state (validate, plan, apply).

![init flow](../diagrams/init-flow.svg)

## Commands

| Command | Kind | Does |
|---|---|---|
| `aif doctor` | code | Checks the host: Omnigent ≥ 0.23 reachable; `automations_enabled`, `inbox_items_available`, `session_orchestration` and `archive_worktree_cleanup` in `/v1/info`; a connected host with the chosen harness installed (Codex 0.146 or newer for `codex-native`); `gh` auth; Databricks profiles; the model names; MCP connections. Warns about user-level Claude Code plugins and hooks, which load into every claude-native session ([Q14](open-questions.md)). Prints fixes. |
| `aif init <name>` | both | Runs every step below in order, in a new local directory `<name>-factory/` that becomes the factory repo. Resumable: each step writes a checkpoint under `.aif/`, so a re-run continues where it stopped. |
| `aif discover` | agentic | Runs (or re-runs) the Architect's crawl only and writes the discovery report. |
| `aif propose` | agentic | Runs the interview and proposal steps from an existing discovery report. |
| `aif validate` | code | Validates `factory.yaml` and the rendered bundles. `--json` for machine-readable errors (the Architect uses it). |
| `aif plan` | code | Renders, reads the current state of every resource, prints the diff. `--detailed-exitcode` for CI. |
| `aif apply` | code | Applies the plan. Idempotent. Never changes an automation's on/off state except when creating it (paused). |
| `aif upgrade` | code | Bumps the pinned `ai-factory` version in the factory repo, re-renders, opens a PR on the factory repo. |
| `aif brain serve` | code | Runs the Brain from the factory repo (see [brain.md](brain.md)). `aif apply` installs it as a user service. |
| `aif evolve` | agentic | Later (M5). Re-runs discovery against the running factory and proposes changes as a PR to the factory repo. |

## Steps of `aif init`

1. **doctor**: as above. Stops on anything that would make apply fail.
2. **connect**: confirms which sources are reachable and writes
   `.aif/sources.yaml`: the GitHub org and repos, and the MCP servers for Jira,
   Confluence, Slack, Glean and Databricks. The Architect bundle is rendered
   with exactly these MCP servers. A source the user can't connect is skipped
   and noted in the report.
3. **discover** (agentic): the Architect crawls the sources (table below) and
   writes `docs/discovery/report.md` and `.aif/findings.json`. Read-only: the
   Architect never writes to a source.
4. **interview** (agentic): the Architect asks only what the crawl couldn't
   answer, in batches of AskUserQuestion choices with its recommendation first.
5. **propose** (agentic): the Architect writes `factory.yaml`,
   `docs/adr/0001-factory.md` and the role overlays it needs, then runs
   `aif validate --json` until the spec is valid. `aif` renders
   `docs/pipeline.svg` from the spec (code, not the agent, draws it).
6. **approve**: the owner reads the proposal in the Omnigent chat and the
   rendered files, and asks for changes until satisfied. The Architect ends the
   session by writing `.aif/approved` with the spec's hash.
7. **validate, plan, apply** (code): see [Plan and apply](#plan-and-apply).
8. **first light**: `aif` files the canary issue (ready, `factory:priority`)
   and the owner runs one tick from the Brain, watching the item go from
   `ready` to `released`. The kill switch is exercised once (soft, then resume).
9. **enable**: the owner switches the automations on in the Brain.

## The Architect agent

The Architect is an Omnigent bundle shipped in this repo
(`src/ai_factory/architect/`). `aif` installs it on the local Omnigent server
and starts an **interactive** session with it (`POST /v1/sessions`), with its
workspace set to the new factory directory. `aif` prints the session URL and
waits until `.aif/approved` appears or the session ends.

Because the session is interactive, not a scheduled run, its questions reach
the owner through Omnigent's normal elicitation and Inbox. (A terminal chat
inside `aif` was considered and rejected; see [open questions](open-questions.md) Q2.)

| Bundle part | Contents |
|---|---|
| Prompt | The job (discover → interview → propose), the evidence rule (every proposed value cites a finding or an interview answer), the stop condition. |
| Skills | `crawl-github`, `crawl-jira`, `crawl-docs`, `crawl-chat`, `crawl-databricks`, `interview`, `write-spec` (the FactorySpec reference and the catalog of roles, stacks and automations). |
| MCP | The servers listed in `.aif/sources.yaml`. GitHub goes through `gh`; Databricks through the Databricks CLI and its managed MCP servers. |
| Executor | The factory's default harness and its strongest model, full permissions, no policies. |

Every value the Architect sets in `factory.yaml` carries a trailing comment
naming its source, for example `max_concurrent: 2  # F-07, interview Q3`.
`aif` keeps these comments when it rewrites the file.

## Discovery

| Source | Reads | Informs |
|---|---|---|
| GitHub repos | languages, layout, activity, size, existing monorepo candidates | `repos.monorepo` (create or adopt), `stacks` |
| GitHub CI | workflows, required checks, durations, flaky jobs | `pipeline.pr.required_ci`, CI stack, scout `github` signals |
| GitHub PRs and reviews | PR size distribution, review comments, approval habits | `pipeline.pr.max_changed_lines`, reviewer standards overlay |
| GitHub releases | tags, cadence, release notes, deploy workflows | `release.versioning`, the release automation's schedule |
| GitHub settings | rulesets, branch protection, CODEOWNERS, issue templates, labels | `trust.directing_humans` candidates, PRD template, label conflicts |
| Jira | projects, workflows, statuses, issue types, description quality, sprint cadence | scout `jira` source, clarification depth, the future Jira status map |
| Confluence, Drive, Glean | PRD and design-doc templates, roadmaps, ADR practice | `intake.prd.sections`, `intake.roadmap.docs` |
| Slack | channels where requests and incidents arrive | scout `slack` sources |
| Meeting notes | recurring asks and decisions | scout sources, interview prompts |
| Databricks | profiles, workspaces, existing bundles and their targets, Unity Catalog layout, serving endpoints, job failures, Apps | `inference.models`, `release.environments`, scout `databricks` signals |

Each finding in `.aif/findings.json` has an id, a one-line claim, evidence
links (never copied content), a confidence, and the spec paths it informs. The
report groups findings by spec section and lists what couldn't be determined;
that list drives the interview.

## Interview

The Architect asks about gaps and confirms findings it isn't confident in. It
always confirms the first three topics.

| Topic | Default it proposes | Spec field |
|---|---|---|
| Owner and directing humans | the user running `aif`; top reviewers and CODEOWNERS as candidates | `trust` |
| Monorepo: create or adopt | create, unless one repo dominates activity | `repos.monorepo.mode` |
| Intake modes and scout sources | all four modes; the channels, projects and docs where requests were found | `intake` |
| Stacks | Databricks Asset Bundle (Python) and FastAPI Databricks App | `repos.monorepo.stacks` |
| PRD sections | the template found, else the standard set | `intake.prd.sections` |
| Review standards | a checklist inferred from review comments | `roles.reviewer.overlay` |
| What "tested" means | e2e on the dev bundle target | `pipeline.checks`, `release.environments` |
| Merge, staging and prod gates | `auto`, `auto`, `veto` 12 h | `autonomy` |
| Release cadence and versioning | daily, calver, unless tags show otherwise | `release`, `automations.release` |
| Limits | 2 builders, 2 reviewers, daily budget from interview | `limits`, `roles.*.max_concurrent` |
| Models | strongest endpoint for build/review/test, cheaper for foreman/scout/janitor | `inference.models`, `roles.*.model` |
| Custom roles | none, unless the crawl shows a recurring specialist review (security, data quality, cost) | `roles.custom` |

## Plan and apply

`aif plan` renders the factory repo from the spec and the catalog, reads the
live state of each resource, and prints create/update/no-op per resource.
`aif apply` executes it in the order below. Resources are found by
deterministic names; `.aif/state.json` (git-ignored) caches their ids, and
losing it costs one slower plan.

| # | Resource | Identity | Create | Update | Delete |
|---|---|---|---|---|---|
| 1 | Factory repo | `repos.factory.name` | create, push the rendered tree | push via PR after creation | never |
| 2 | Monorepo | `repos.monorepo.name` | create from stacks, or adopt | PR with the factory files (`AGENTS.md`, templates, workflows) | never |
| 3 | Labels | name | create | color, description | only `factory:*` labels not in the spec, with `--prune` |
| 4 | Rulesets | name `ai-factory` | `main`: PR required, required checks, no force-push; tags `v*`: immutable | replace | with `--prune` |
| 5 | Repo settings | the repo | merge method, auto-delete branches | set | n/a |
| 6 | Control issue | title, pinned | create if `brain.control_issue` | body | never |
| 7 | Host clone | `workspace.clone` | clone the monorepo (Omnigent creates worktrees next to it) | fetch | never |
| 8 | Omnigent agents | `<factory>-<role>` | `POST /v1/agents` with the rendered bundle; `${VAR}` references, such as the `mcp` token, are expanded at this step | re-upload (Omnigent upserts by id) | with `--prune` |
| 9 | Automations | name `<factory>:<key>` | `POST /v1/scheduled-tasks`, then **pause** in the same step (tasks created over REST start active) | PATCH everything except `state` | with `--prune` |
| 10 | Brain | service name | config, tokens, launchd or `systemd --user` unit, start | reload (`POST /api/reload`) | `--prune` stops it |

Secrets never enter git. Tokens live in `~/.config/ai-factory/<factory>/env`,
and rendered bundles reference them by environment variable name.

While the Brain reports a kill, `apply` still updates resources but leaves
every automation paused and updates the Brain's restore snapshot instead.

## Generated repos

### `<org>-factory`

```
factory.yaml            the FactorySpec (factory-spec.md)
pyproject.toml          depends on ai-factory==<pinned>; uv.lock alongside
PROTOCOL.md             rendered from the catalog and the spec; agents read it
roles/                  overlays: roles/<role>.md is appended to the catalog prompt
  <custom>.md           prompts for custom roles
bundles/                GENERATED, committed for review, never edited by hand
  <role>/config.yaml …
docs/
  adr/0001-factory.md   why this factory looks the way it does
  discovery/report.md   findings with evidence links
  pipeline.svg          rendered from the spec
brain/deploy/           service unit now; app.yaml + databricks.yml later
.github/workflows/check.yml   aif validate + aif plan --detailed-exitcode on PRs
```

### `<org>-monorepo`

```
AGENTS.md               how code is written here; binding for builders and reviewers
projects/<name>/        one Databricks Asset Bundle per project (databricks.yml with
                        dev, staging and prod targets), or an App
docs/                   ADRs and roadmap docs the product role reads
.github/
  ISSUE_TEMPLATE/       feature.yml, bug.yml (forms that apply source:human)
  pull_request_template.md
  workflows/ci.yml      per-project tests, bundle validate
```

An adopted repo keeps its layout; `aif` adds `AGENTS.md`, the templates and the
factory labels through a PR, and the Architect records the existing layout in
`AGENTS.md`.

## This repo's layout (planned)

```
pyproject.toml
src/ai_factory/
  cli/          Typer app: the commands above
  spec/         pydantic FactorySpec, validation, JSON Schema export
  catalog/
    roles/      Jinja prompt templates + role.yaml metadata (lanes, allowed transitions)
    automations/
    stacks/     monorepo templates
    guardrails/ opt-in policy packs
    protocol.md.j2
  architect/    the Architect bundle and its skills
  render/       spec → PROTOCOL.md, bundles, workflows, pipeline.svg
  provision/    plan/apply providers: github, omnigent, host, brain
  omnigent/     thin REST client: sessions, agents, scheduled tasks, Inbox items, hosts
  runtime/
    tracker/    Tracker protocol; github adapter (jira later)
    lifecycle.py  states, edges, role permissions
    survey/     lane engine (pure functions over a tracker snapshot)
    ledger.py
  brain/        FastAPI app: UI, REST, MCP
tests/
  fixtures/     tracker snapshots and expected survey output
```

Tests that matter most:

- **Survey and transitions**: pure functions tested against fixture snapshots,
  like mercury's `survey-lanes.jq` tests.
- **Rendering**: every catalog role renders for a set of sample specs, and the
  bundles load with Omnigent's own spec loader.
- **Plan**: golden diffs against fake GitHub and Omnigent servers.
- **Dispatch and notices**: the REST calls `factory_dispatch` makes for each
  lane, and how button presses and `/answer` comments are applied, against a
  fake Omnigent server.
- **End to end**: a sandbox GitHub org and a local Omnigent server run the
  canary issue.

## Milestones

| Milestone | Delivers | Done when |
|---|---|---|
| M0 | FactorySpec, catalog (mercury roles made generic), rendering, `aif validate` | A hand-written spec renders bundles that Omnigent's loader accepts |
| M1 | `aif doctor`, `plan`, `apply` for GitHub and Omnigent | `apply` creates everything; a second `apply` is a no-op |
| M2 | Lifecycle, survey engine, GitHub adapter, Factory MCP with dispatch, Inbox notices, Brain v1, release as merge + tag | The canary goes `ready` → `released` on a sandbox; kill and resume work. Spikes S1–S7 are done ([results](spike-results.md)); S9 runs first |
| M3 | The Architect: discover, interview, propose | `aif init` against a real org yields a spec the owner accepts with small edits |
| M4 | Intake (scout, intake agent, triage, clarifier, roadmap) and Databricks environments (tester on dev, release train staging → prod) | Scout proposals with evidence reach `ready` through triage and clarification; a release candidate reaches prod through the veto gate. Spike S8 done first |
| M5 | Jira adapter, Brain as a Databricks App on Lakebase, `aif evolve` | A factory runs with Jira as its tracker |
