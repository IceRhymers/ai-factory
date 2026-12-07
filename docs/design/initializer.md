# Initializer: how `aif` creates a factory

The initializer turns a conversation and a crawl of your systems into a running
factory. It follows [ADR 0001](../adr/0001-ai-factory-initializer.md) decision 4:
agents do the parts that need judgment (discover, interview, propose), and code
does the parts that change state (validate, plan, apply).

![init flow](../diagrams/init-flow.svg)

## Commands

Every command acts on the factory whose repo you are in, or on the one named
with `--factory <name>`. One Omnigent server can run several factories
([operations.md](operations.md#several-factories-on-one-omnigent)).

| Command | Kind | Does |
|---|---|---|
| `aif doctor` | code | Checks the host: Omnigent ≥ 0.24 reachable; `automations_enabled`, `inbox_items_available`, `session_orchestration` and `archive_worktree_cleanup` in `/v1/info`; the factory's own host, named in `omnigent.host`, connected with the chosen harness installed (Codex 0.146 or newer for `codex-native`); your own `gh` and Databricks logins (for setup); once applied, the factory's identities and connections, each with its status and expiry; that the AI Gateway serves each model the spec names (`GET /ai-gateway/v1/models`); whether the Omnigent server, the factory host and the Brain run under a service manager. Refuses a `factory.name`, `omnigent.project_prefix`, `omnigent.host` or Brain port that another factory already uses, and shows the `max_concurrent` and `max_worktrees` totals across the machine's factories, with the memory they need next to the machine's ([operations.md](operations.md#where-to-run-it)). Recommends a Unix user per factory when another factory shares this one with a different owner. Looks for org-managed config that pins inference: Claude Code's managed settings with `env.ANTHROPIC_BASE_URL` or `apiKeyHelper`, or Codex's managed config (`/etc/codex/managed_config.toml`, or macOS managed preferences for `com.openai.codex`) with `model_provider` ([spike S10](spike-results.md#s10-factory-identities-in-a-session)); and for managed config that turns bypass mode off: Claude Code's `permissions.disableBypassPermissionsMode`, which runs claude-native agents in `auto`, or a Codex approval policy or sandbox short of `never` and `danger-full-access`. Either wins over Omnigent. In `principal` mode it refuses such a factory host, since every agent would run as whoever the config names; in `owner` mode it warns, and lists what applies instead, and once the factory host is made, runs the route's token helper with the host's settings and fails when it gives no token ([operations.md](operations.md#where-to-run-it)). Lists any other managed settings it finds (hooks, plugins, permission rules, sandbox, attribution, telemetry), which reach every agent too. Checks the factory host's environment ([operations.md](operations.md#several-factories-on-one-omnigent)): each factory-only setting present, no per-user gateway setup state for the factory's workspace under its `HOME`, and a provider whose `auth_command` returns a token for the identity `inference.identity` names. Runs a command in a session of a small doctor agent on the factory host, which declares no sandbox, as the factory's agents don't: it fails when the command can't run in the clone, and warns with `agents.sandbox: default`, whose sessions reach whatever the host's user can. Then it deletes both ([operations.md](operations.md#where-to-run-it)). Warns about any user-level plugins, hooks, MCP servers or skills it still finds under that `HOME` ([Q14](open-questions.md)). Prints fixes. |
| `aif init <name>` | both | Runs every step below in order, in a new local directory `<name>-factory/` that becomes the factory repo. Resumable: each step writes a checkpoint under `.aif/`, so a re-run continues where it stopped. `--recipe <name>` starts from a recipe; `--quick` skips discovery and the interview ([Recipes and the quick start](#recipes-and-the-quick-start)). |
| `aif discover` | agentic | Runs (or re-runs) the Architect's crawl only and writes the discovery report. |
| `aif propose` | agentic | Runs the interview and proposal steps from an existing discovery report. |
| `aif validate` | code | Validates `factory.yaml` and the rendered bundles. `--json` for machine-readable errors (the Architect uses it). Writes nothing. |
| `aif render` | code | Writes the generated files into the factory repo: `PROTOCOL.md`, `bundles/`, `automations/`, `docs/pipeline.dot` and `.svg`, and `check.yml`. `--check` writes nothing and fails if a committed file is stale; it compares the DOT, not the SVG. |
| `aif schema` | code | Prints the FactorySpec's JSON Schema, for editors. |
| `aif plan` | code | Renders, reads the current state of every resource, prints the diff. `--detailed-exitcode` for scripts. It runs where your logins and the Omnigent server are, not in Actions. |
| `aif apply` | code | Applies the plan. Idempotent. Never changes an automation's on/off state except when creating it (paused). `--rotate <credential>` replaces one credential (`github`, `databricks`) and restarts what uses it. |
| `aif upgrade` | code | Bumps the pinned `ai-factory` version in the factory repo, re-renders, opens a PR on the factory repo. |
| `aif status` | code | The factory's status and reason, what is waiting on you, and today's spend ([operations.md](operations.md#why-did-it-stop)). Outside a factory repo and without `--factory`, it prints `aif list`. |
| `aif list` | code | Every factory on the host: name, factory repo, Brain URL, status and reason. Factories on the same server that run as another Unix user are listed by name, without their status. |
| `aif drain` | code | Soft kill, then waits until no factory session is running and prints "safe to restart" ([operations.md](operations.md#restarts)). `--all` drains every factory on the host, before restarting the host or Omnigent. |
| `aif resume` | code | Ends a kill or a drain. |
| `aif retire` | both | Retires the factory. Code lists what it has; the Architect talks through what to finish, keep and delete, and writes a plan; code shows the plan, asks you to type the factory's name, and carries it out, credentials first. The repos are kept unless the plan says otherwise. `--list` and `--apply` run the code steps without the agent ([Retiring a factory](#retiring-a-factory)). |
| `aif diagnose` | code | Writes one archive for a bug report: doctor output, status history, ledger, survey and credential results, Omnigent's `/v1/info`, the Brain's log. Secrets removed; `--no-content` drops item text. |
| `aif brain serve` | code | Runs the Brain from the factory repo (see [brain.md](brain.md)). `aif apply` installs it as a user service. |
| `aif credential <kind>` | code | Helper, not for people: prints a fresh GitHub installation token (`github`), or answers git's credential protocol (`git`). The `gh` shim and git's credential helper call it. |
| `aif mcp-bridge <connection>` | code | Helper, not for people: a stdio MCP server that forwards to the connection's Unity Catalog MCP service with a fresh token for the factory's principal. Bundles run it for each source. |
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
   Architect never writes to a source. It runs as you, so it reads what you
   can read; the factory it proposes runs as its own identities
   ([operations.md](operations.md#identity-the-factory-acts-as-itself)).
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
   `ready` to `released`. Every step runs as the factory's identities: the
   canary's PR comes from the App's bot. The kill switch is exercised once
   (soft, then resume), and so is `aif drain`.
9. **enable**: the owner switches the automations on in the Brain. A factory
   meant to run 24/7 belongs on an always-on host
   ([operations.md](operations.md#where-to-run-it)).

## Recipes and the quick start

Not every team needs the whole interview, and some don't need a factory. There
are three ways in, from the smallest:

| You need | Use | You get |
|---|---|---|
| One agent doing one recurring job, such as summarising last night's failed jobs | an Omnigent automation: one agent, one prompt, a schedule. No `aif` | results in the Inbox; no tracker, PRs or reviews |
| A factory for a well-known kind of work | `aif init <name> --quick --recipe <recipe>` | a full factory from a recipe, without discovery or the interview |
| A factory fitted to your org | `aif init <name>` | discovery, the interview and a proposal with evidence |

`--quick` asks only what a recipe can't know, in the terminal or as flags: the
owner, the GitHub org, whether to create or adopt the monorepo, and the
Databricks workspace. It then fills the recipe's spec in and goes straight to
validate, plan, apply and first light. A quick factory can be fitted later:
`aif discover` and `aif propose` start from its current `factory.yaml`.
`--recipe` without `--quick` hands the recipe to the Architect as its starting
point, so the interview mostly confirms.

Recipes ship in `catalog/recipes/<name>/`: a `recipe.yaml` (a spec without
names), any role overlays, and a `README.md` that says what the factory does
and shows a week of example work.

| Recipe | For | Turns on | Leaves off |
|---|---|---|---|
| `feature-delivery` | building what people ask for | issue forms, the intake chat, the roadmap; review and e2e checks; the release train to prod | scout, goals |
| `ops-health` | keeping running projects healthy | the `ops-health` goal per project; scout on Databricks job failures and flaky tests; review and e2e checks | the intake chat, the roadmap |
| `docs` | keeping docs in step with the code | a `docs` goal and the `docs` role in the daily lane; review checks; the release merges and tags | tester, environments, scout |
| `data-quality` | tests and expectations for the tables each project writes | a `data-quality` goal per project; scout on Databricks job failures; review and e2e checks; the release train to prod | the intake chat |

## The Architect agent

The Architect is an Omnigent bundle shipped in this repo
(`src/ai_factory/architect/`). `aif` installs it on the local Omnigent server
as `<name>-architect`, so two factories can be set up side by side. It first
creates the factory's Plan project, `<name> · Plan`
([protocol.md](protocol.md#omnigent-projects)), then starts an
**interactive** session with the Architect (`POST /v1/sessions`) filed in that
project, with its workspace set to the new factory directory. `aif` prints the
session URL and waits until `.aif/approved` appears or the session ends.
`aif apply` later renames the project if the spec sets another
`project_prefix`.

Because the session is interactive, not a scheduled run, its questions reach
the owner through Omnigent's normal elicitation and Inbox. (A terminal chat
inside `aif` was considered and rejected; see [open questions](open-questions.md) Q2.)

| Bundle part | Contents |
|---|---|
| Prompt | The job (discover → interview → propose), the evidence rule (every proposed value cites a finding or an interview answer), the stop condition. |
| Skills | `crawl-github`, `crawl-jira`, `crawl-docs`, `crawl-chat`, `crawl-databricks`, `interview`, `write-spec` (the FactorySpec reference; the catalog of roles, stacks, automations and recipes; how to choose identities, connections and goals from the operations doc). `aif retire` gives it `retire` alone: the retirement checklist and the plan's format ([Retiring a factory](#retiring-a-factory)). |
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
| Factory identities | a GitHub App and a service principal named after the factory, created by `aif apply`; who can do the admin steps | `identity` |
| Whose login runs inference | `owner` to try a factory, `principal` for one that runs 24/7; `owner` only, with a warning, where org-managed config pins inference ([operations.md](operations.md#whose-login-runs-inference)) | `inference.identity` |
| Intake modes and scout sources | all four modes; the channels, projects and docs where requests were found | `intake` |
| How each source connects | a Unity Catalog connection per source, `m2m` where the provider has a machine credential, else `u2m_shared` with the owner's login | `connections` |
| Standing goals | none, or the recipe's; a per-project health goal when the crawl shows recurring job failures or flaky tests | `intake.goals` |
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
deterministic names; `.aif/state.json` (git-ignored) records their ids, so
that a name it doesn't know is a clash. Losing it stops the next plan on what
the factory made on the Omnigent server, and on a monorepo it created
([M1's plan](m1-plan.md#resources)).

| # | Resource | Identity | Create | Update | Delete |
|---|---|---|---|---|---|
| 1 | Factory repo | `repos.factory.name` | create, and push your checkout's first commit: the spec, the rendered tree, `pyproject.toml` with its `uv.lock`, and `.gitignore`. What the checkout has already is kept | by PR after that; `apply` warns when your checkout differs from its `main` | never |
| 2 | Monorepo | `repos.monorepo.name` | create from the stacks, with the factory's files in the first commit: `AGENTS.md`, the issue forms, the PR template, `ci.yml` and `.gitignore`. Or adopt, with one PR of those it lacks but `ci.yml` and `.gitignore`. The issue forms go to the tracker repo | none: the files are the monorepo's after that ([M1's D6](m1-plan.md#decisions)). `deploy.yml` is M4's | never |
| 3 | GitHub App | `identity.github.app` | GitHub's manifest flow: `aif` opens the browser, an org owner or App manager clicks create, and `aif` receives the App's id and private key on a local callback. It then opens the install page with the two repos preselected, and the manifest's `setup_url` brings the installation's id back to the same callback. `aif` checks that the installation's `repository_selection` is `selected` and lists only the two repos, and stops otherwise with a link to the installation's settings: a `gh` login can't change the selection. The App asks for `contents`, `pull_requests`, `issues` and `workflows: write`, and `checks`, `statuses`, `actions` and `metadata: read`, and no organisation permissions, so an owner or an admin of both repos may install it. Installation tokens are always minted for the two repos by name ([spike S10](spike-results.md#s10-factory-identities-in-a-session), [M1's T0](spike-results.md#m1-t0-the-app-the-principal-and-omnigent-for-apply)) | permissions, the installation's repos | never |
| 4 | Labels | name, on the tracker repo | create | name's case, colour, description | with `--prune`, those not in the spec that the state records or that have `tracker.label_prefix` |
| 5 | Rulesets | names `ai-factory` and `ai-factory-tags` | the base branch of each repo: PR required, required checks, no force-push or deletion; the monorepo's tags `v*`: immutable. Created after each repo's first commit, since they bind owners too. GitHub Free has none for private repos, and `apply` warns | replace | never |
| 6 | Repo settings | the monorepo | merge method, auto-delete branches | set | n/a |
| 7 | Deploy environments | each `deploy_from: actions` environment, as a GitHub environment on the monorepo | create, with its principal's client id and workspace as variables (no secrets); protection rules are yours to add | variables | with `--prune` |
| 8 | Control issue | its title or marker, on the tracker repo | create and pin it if `brain.control_issue` | reopen it, title, body, pin it again | with `--prune` once `brain.control_issue` is off: unpin and close it |
| 9 | Databricks principals | `identity.databricks.service_principal`, and one per staging and prod environment | create; an OAuth secret for the factory's principal, written to its profile in the factory's own Databricks file; a federation policy for each environment's principal (subject `repo:<monorepo>:environment:<name>`); the `workspace-consume` entitlement, without which the AI Gateway refuses the principal (S10 needed no grant per model); grants: `CAN QUERY` on any custom model endpoints, and the dev target's catalog and schemas; in `principal` mode, `SELECT` on a view of the principal's own rows in `system.ai_gateway.usage`, which an admin creates ([operations.md](operations.md#spend)), and the AI Gateway rate limit on each model endpoint | grants, the rate limit; `--rotate databricks` replaces the secret | never |
| 10 | Connections | `connections.<key>.service` | the Unity Catalog connection and its external MCP service, `USE CONNECTION` for the factory's principal; for `u2m_shared`, prints the login link for its owner | grants | with `--prune` |
| 11 | Host clone and factory host | `workspace.clone`, `omnigent.host`, and the host's id | sync the venv from the factory repo's `uv.lock`, with the pinned `ai-factory` and its Omnigent; clone the monorepo (Omnigent creates worktrees next to it); git config with an empty `credential.helper` and then `aif credential git`, the App's bot as author, and the factory (`aif.factory`); the `gh` shim, which names its factory and passes `gh auth token` through. The factory host's environment, `~/.config/ai-factory/<factory>/host.env`, and the directories it names: a factory `HOME`, Claude Code, Codex (`allow_login_shell = false`), `gh` and git config, the Databricks file, and `PATH`; the host's Omnigent config, named `omnigent.host`, with a `gateway` provider named after the factory ([operations.md](operations.md#identity-the-factory-acts-as-itself)). Its `auth_command` mints from the factory's profile, or in `owner` mode from your own login, which `aif apply` makes into the profile `<factory>-owner` in the host's Databricks file with `databricks auth login` ([operations.md](operations.md#whose-login-runs-inference)). Then the factory host's launchd or `systemd --user` unit, `ai-factory-<factory>-host`, separate from the Brain's, and starts it, and waits for it to connect. The host keeps its id across restarts and renames | fetch, config, environment; restarts the host when its venv, environment, Omnigent config or unit changes, after a drain (at once in M1) | never; `--prune` stops the host |
| 12 | Omnigent agents | `<factory>-<role>` | `POST /v1/agents` with the rendered bundle, which names the factory's own Brain port. Omnigent stores an uploaded bundle as is, so `aif` fills in values such as the `mcp` token before the upload. It never uses the `omnigent agent` CLI, which acts on the CLI's default server | re-upload when the bundle, the `mcp` token or the server's version changes (Omnigent upserts by id) | with `--prune`, after archiving its open sessions; Omnigent refuses (`409 agent_in_use`) while any session uses the agent, archived ones included, so `aif` passes `force=true` |
| 13 | Omnigent projects | `<project_prefix> · Plan`, `· Build`, `· Review`, `· Operations` | `POST /v1/projects` (a taken name returns `409`). With `intake.conversation` on, Plan's config `{agent_id, host_id, workspace, use_worktree: false}` makes a new session started from the project (its "+") run `<factory>-intake` on the factory's host, in the clone (spike S13b) | name, config. Only those four keys of Plan's config are aif's: the rest, such as a project's icon, stays as set. A deleted project is re-created, and its automations and open sessions are moved into the new one, since Omnigent leaves them on the old id | none: there are always four. Retiring deletes them last |
| 14 | Automations | name `<factory>:<key>` | `POST /v1/scheduled-tasks` on the factory host, in the clone, with its phase's `project_id`, then **pause** in the same step (tasks created over REST start active) | PATCH everything except `state`, with `workflow_id` null, which takes off a saved workflow attached in the web UI | with `--prune`, before the agents |
| 15 | Brain | service name `ai-factory-<factory>` | config, tokens, launchd or `systemd --user` unit, start; registers the factory for `aif list` in `~/.config/ai-factory/<factory>/factory.json` (repo path, Brain URL) | reload (`POST /api/reload`); on a new `ai-factory` version, drain, restart and resume | `--prune` stops it and removes the registration |

`aif apply` runs as you. A step that needs rights you don't have (an org owner
or App manager to create the App, an owner or an admin of both repos to
install it, a workspace admin for principals, connections and the system
table grant) stops and prints exactly what to ask for; re-run `aif apply` once
it is done.

Secrets never enter git. Tokens and the App's private key live in
`~/.config/ai-factory/<factory>/env`, and rendered bundles reference them by
environment variable name. The principal's OAuth secret is in the factory's
own Databricks file, `~/.config/ai-factory/<factory>/databrickscfg`, which the
factory host names in `DATABRICKS_CONFIG_FILE` for the harnesses and the
Databricks CLI. It never goes into `~/.databrickscfg`, so the factory's
sessions see no person's profile, and your own tools don't touch the
factory's. In `owner` mode, your login for the factory host is a profile in
that same file, and its tokens are in the factory `HOME`'s token cache, a
plaintext file, since the OS keyring has no keychain under that `HOME`
([operations.md](operations.md#whose-login-runs-inference)). All of
these are readable only by the factory's Unix user, which other factories on
the machine may share
([operations.md](operations.md#several-factories-on-one-omnigent)). Staging and
prod principals have no secret at all: they sign in through federation.

While the Brain reports a kill, `apply` still updates resources but leaves
every automation paused and updates the Brain's restore snapshot instead.

`apply` never deletes the factory itself: `--prune` removes only what the spec
no longer has. Retiring a factory is `aif retire` ([below](#retiring-a-factory)).

## Retiring a factory

`aif retire` ends a factory as `aif init` starts one, and follows decision 4
the same way: the Architect talks it through, and code changes state
([ADR 0001](../adr/0001-ai-factory-initializer.md) decision 24). It is also
how a test factory is spun down to be applied again.

1. **list** (code): reads every resource in the [table above](#plan-and-apply)
   as `aif plan` does, and the factory's open work: items by state, open PRs,
   a release candidate waiting on a gate, open notices and questions. Writes
   `.aif/retire/inventory.json`. Read-only.
2. **talk** (agentic): `aif` starts an interactive session with the
   Architect, given only its `retire` skill. It reads the inventory and asks
   what to finish, hand over or drop, and what to keep: the repos (keep,
   archive or delete) and the identities (keep them to apply the factory
   again, or delete them). It asks in batches, its recommendation first, as in
   the [interview](#interview), and writes the plan, `.aif/retire.yaml`.
3. **retire** (code): shows the plan, asks you to type the factory's name, and
   carries it out in the order of the
   [checklist](operations.md#retiring-a-factory), credentials first. A step
   that needs rights you don't have stops and prints exactly what to ask for,
   as `aif apply` does; a re-run continues where it stopped.
4. **by hand** (agentic): the Architect walks you through what only a person
   can do, such as an org owner deleting the App, and writes each request. It
   lists the factory again to tick them off, and ends by saying what stays.
   When the session ends, `aif` archives it and deletes the Architect agent.

The plan has one entry per step of the checklist, each `delete`, `keep` or
`by hand` (with who does it and the link they need). The Architect never
deletes anything itself: it only writes the plan.

The session runs as you, on your own Omnigent host, like the Architect's at
init, because the factory's identities and its host are what step 3 removes.
It is unfiled, since step 3 deletes the factory's Plan project.

The code steps also run alone, so a factory can be retired without the agent,
for example when its Omnigent is broken:

| Command | Does |
|---|---|
| `aif retire --list` | Step 1: prints what the factory has. `--write` also writes a default plan: everything deleted but the repos, and the App deleted by hand, since GitHub has no API for it. `--keep identities` keeps the App, its installation and the principals as well, with the files the host reconnects with |
| `aif retire --apply` | Step 3, from `.aif/retire.yaml`. `--confirm <name>` stands in for typing the name, for scripts. There is no `--yes` |

## Generated repos

### `<org>-factory`

```
factory.yaml            the FactorySpec (factory-spec.md)
pyproject.toml          depends on ai-factory==<pinned>, from git ([tool.uv.sources]);
                        uv.lock alongside, which the factory host's venv syncs from
PROTOCOL.md             GENERATED: the protocol with the spec's values; each bundle
                        inlines its role's parts of it
roles/                  overlays: roles/<role>.md is appended to the catalog prompt
  <custom>.md           prompts for custom roles
bundles/                GENERATED, committed for review, never edited by hand
  <role>/config.yaml …
automations/            GENERATED: <key>.yaml, each automation's schedule and prompt
docs/
  adr/0001-factory.md   why this factory looks the way it does
  discovery/report.md   findings with evidence links
  pipeline.dot, .svg    GENERATED from the spec; `aif render --check` compares the DOT
brain/deploy/           service unit now; app.yaml + databricks.yml later
.github/workflows/check.yml   GENERATED: aif validate + aif render --check on PRs. No
                        aif plan: Actions can't reach Omnigent or your logins
.github/ISSUE_TEMPLATE/ the issue forms, when this repo is the tracker
.gitignore              .aif/ and .venv/
```

### `<org>-monorepo`

```
AGENTS.md               how code is written here; binding for builders and reviewers
projects/<name>/        one Databricks Asset Bundle per project (databricks.yml with
                        dev, staging and prod targets), or an App
docs/                   ADRs and roadmap docs the product role reads
.github/
  ISSUE_TEMPLATE/       feature.yml, bug.yml (forms that apply source:human), when
                        this repo is the tracker
  pull_request_template.md
  workflows/ci.yml      per-project tests, bundle validate
  workflows/deploy.yml  bundle deploy of one release candidate to one environment;
                        the release agent runs it for staging and prod (Q16)
.gitignore              with uv.lock: a lock made on the factory host can name a
                        private package index CI can't reach
```

An adopted repo keeps its layout and its own CI and `.gitignore`. `aif` adds
the files it lacks of `AGENTS.md`, the issue forms and the PR template in one
PR, from the branch `ai-factory/files`, and sets the labels itself. The
Architect records the existing layout in `AGENTS.md`.

## This repo's layout (planned)

```
pyproject.toml
src/ai_factory/
  cli/          Typer app: the commands above
  spec/         pydantic FactorySpec, validation, JSON Schema export (schema/factory-spec.v1.json)
  catalog/
    roles/      Jinja prompt templates + role.yaml metadata (lanes, allowed transitions)
    automations/
    stacks/     monorepo templates
    recipes/    starting specs for `aif init --recipe`
    guardrails/ opt-in policy packs
    protocol.md.j2
  architect/    the Architect bundle and its skills, retire included
  render/       spec → PROTOCOL.md, bundles, workflows, pipeline.svg
  provision/    plan, apply and retire providers: github, databricks, omnigent, host, brain
  identity/     the git credential helper, the gh shim, the MCP bridge
  omnigent/     thin REST client: sessions, agents, scheduled tasks, Inbox items, hosts
  runtime/
    tracker/    Tracker protocol; github adapter (jira later)
    lifecycle.py  states, edges, role permissions
    survey/     lane engine (pure functions over a tracker snapshot)
    ledger.py
  brain/        FastAPI app: UI, REST, MCP
tests/
  fixtures/     sample specs; tracker snapshots and expected survey output
  golden/       the rendered tree for each sample spec
examples/acme/  the factory-spec.md example, as a factory repo holds it
```

Tests that matter most:

- **Survey and transitions**: pure functions tested against fixture snapshots,
  like mercury's `survey-lanes.jq` tests.
- **Rendering**: every catalog role renders for a set of sample specs, and the
  bundles load with Omnigent's own spec loader.
- **Plan**: golden diffs against fake GitHub and Omnigent servers.
- **Retire**: the order of the deletions, and what a plan with `keep` entries
  leaves, against the same fake servers.
- **Dispatch and notices**: the REST calls `factory_dispatch` makes for each
  lane (including its project and labels), and how button presses and
  `/answer` comments are applied, against a fake Omnigent server.
- **Isolation**: two factories and some unrelated sessions on one fake
  Omnigent server. The survey, janitor, kill, drain and budget of one never
  touch the other's sessions, automations or Inbox items, or the unrelated
  ones.
- **End to end**: a test GitHub org and a local Omnigent server run the
  canary issue, as the factory's own App and service principal.

## Milestones

| Milestone | Delivers | Done when |
|---|---|---|
| M0 | FactorySpec, catalog (mercury roles made generic), rendering, `aif validate` ([plan](m0-plan.md)) | A hand-written spec renders bundles that Omnigent's loader accepts |
| M1 | `aif doctor`, `plan`, `apply` for GitHub, Databricks and Omnigent, including the factory's App and service principal, its factory host, and the credential helper and `gh` shim it needs; `aif retire --list` and `--apply` with a minimal drain. M4's resources show in `plan` as later, and `apply` skips them. The Brain is M2; M1 writes its tokens and the registration ([plan](m1-plan.md)) | `apply` creates everything, including the four projects; a second `apply` is a no-op; a second factory applied to the same server clashes with nothing. A test factory retired with its identities kept comes back with `apply`, needing no org owner or admin, on the same Omnigent host. Spikes S13 and S13b are done ([results](spike-results.md#s13-omnigent-projects)) |
| M2 | Lifecycle, survey engine, GitHub adapter, Factory MCP with dispatch, Inbox notices, Brain v1 with status reasons, credential checks and drain, `aif status`, `aif diagnose`, `aif apply --rotate`, release as merge + tag ([draft plan](m2-plan.md)) | The canary goes `ready` → `released` in a test org, acting only as the factory's identities, with every session filed in its phase's project; kill, drain and resume work, and a kill of one factory leaves a second one running. Spikes S1–S7 are done ([results](spike-results.md)); S9 and S10 run first |
| M3 | The Architect (discover, interview, propose, retire), recipes and `--quick` | `aif init` against a real org yields a spec the owner accepts with small edits; `aif init --quick --recipe ops-health` reaches first light without the Architect; `aif retire` takes an owner from a running test factory to the checklist's "what stays" and nothing more |
| M4 | Intake (scout, intake agent, triage, clarifier, roadmap, goals), connections and the MCP bridge, Databricks environments (tester on dev, release train staging → prod through the deploy workflow), the budget and its spend reconcile (Q6) | Scout proposals with evidence reach `ready` through triage and clarification; a goal fills its workstreams; a release candidate reaches prod through the veto gate with no prod credential on the host. Spikes S8 and S11 done first |
| M5 | Jira adapter, Brain as a Databricks App on Lakebase, workers in managed sandboxes (Q15), `aif evolve` | A factory runs with Jira as its tracker. Spike S12 done first |
