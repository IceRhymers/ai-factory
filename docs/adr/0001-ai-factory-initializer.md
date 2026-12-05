# ADR 0001: ai-factory, an initializer for AI factories

- Status: accepted, 2026-12-02; decisions 19 and 23 amended, and decision
  20's table name corrected, 2026-12-03; decision 24 added, 2026-12-04
- Date: 2026-12-01

## Context

An **AI factory** is an automated software development system. Agents plan,
create, test and release software on their own, and connect to the human when
they need a decision. The human's job is to answer the agents' questions; the
agents prompt the human, not the other way round. Development never stops.

How a factory should be organised depends on the business running it: where
work comes from, how code is reviewed, what "tested" means, and how much of
releasing can be automated. One factory layout doesn't fit every business.

A previous, hand-built factory,
[mercurypg/mercury-factory](https://github.com/mercurypg/mercury-factory), ran
one product end to end on Omnigent and proved the core loop. It was hand-written
for one repo, it needed many guardrails that misfired, and it had no way to go
out and find work.

Agents that run around the clock also stop in a few ordinary ways, whoever
runs them: a person's login expires and everything that used it stops; the
machine restarts and nothing brings the agents back; spend runs into a limit
set for one person; and when work stops, nobody can tell why. A factory has to
be designed for these from the start ([operations.md](../design/operations.md)).

This repo turns that experience into a tool. You run it, and it helps you stand
up a factory for your business, rooted in code.

## Decisions

| # | Decision | Why | Rejected |
|---|---|---|---|
| 1 | **Three repos.** `ai-factory` (this repo: the initializer, a catalog of roles and the runtime library); `<org>-factory` (generated per business, pins an `ai-factory` version); `<org>-monorepo` (all product code). | The code that runs the factory is never the code its agents write. Upgrades reach every factory through one package (`aif upgrade`). | A `factory/` directory in the product repo; vendoring the runtime into each factory. |
| 2 | **One monorepo for everything the factory produces.** New by default; an existing repo can be adopted as the monorepo. | One place for cross-cutting changes, one CI, one ruleset, one `AGENTS.md`; agents see all the context. | Polyrepo. Importing existing repos at init (possible later). |
| 3 | **Omnigent is the platform**: agents on any harness, automations for ticks, sessions, the Inbox. | A meta-harness: different agents for different workflows, scheduled runs, and a built-in place for agents to ask the human. | A custom daemon; GitHub Actions only; cron or systemd timers. |
| 4 | **Agentic where judgment is needed, deterministic where state changes.** Discovery, interviewing, proposing, sourcing work, clarifying and the work itself are agents. Validation, plan/apply, the per-tick survey, state transitions, caps and the kill switch are code. | Judgment is what models are good at; state changes must be repeatable, testable and safe to re-run. | Letting the Architect create resources directly; letting the Foreman query and judge GitHub on every tick. |
| 5 | **`factory.yaml` (the FactorySpec) is the contract.** The Architect writes it, code validates, renders and applies it, and a human can edit it by hand. | A reviewable artifact between proposal and action; the same spec rebuilds the factory. | Imperative setup scripts. |
| 6 | **The tracker holds the shared work state.** GitHub Issues with `factory:*` labels in v1, behind a tracker adapter; a Jira adapter comes later. Code and PRs are on GitHub. The Brain keeps only operational state (kill switch, automation snapshot, dispatch ledger). | Agents are stateless between runs; work state survives crashes and restarts and is visible from a phone. The ledger can be rebuilt from the signed comments on items. | Session memory; a database as the source of work state. |
| 7 | **Agents change work state only through Factory MCP tools** served by the Brain: `factory_survey`, `factory_dispatch`, `factory_transition`, `factory_verdict`, `factory_escalate`, `factory_propose`, … The Brain derives the caller's role from its verified Omnigent session and refuses transitions the role may not make. | Prompts don't depend on the tracker, so Jira can replace GitHub; the rules live in one place; typed calls replace shell quoting. Role checks in code replace most of mercury's command-string policies. | `gh`/Jira commands in prompts (mercury); a local CLI wrapper. |
| 8 | **Agents run with full permissions and no Omnigent policies by default**: `bypassPermissions` on claude-native, `full-access` on codex-native. The hard guarantees sit outside the agent: monorepo rulesets, caps in the survey, role checks in the Brain, the kill switch. Opt-in guardrail packs exist for factories that want them. | In mercury, ASK verdicts stalled unattended runs, root-agent policies blocked sub-agents, and loop guards misfire and ask the human about things that don't matter. | Policies as the main safety layer. |
| 9 | **Intake is a first-class stage** with four modes: human-written issues, a conversational intake agent, a scout that mines MCP sources, and roadmap decomposition, which includes standing goals that keep a workstream per project supplied. PRDs live in the issue body. Agent-sourced items get a one-tap keep/drop triage before the clarifier. | A factory that waits for humans to file issues runs dry. Triage keeps cheap proposals from costing the owner deep clarification time. | Humans-only intake; PRDs in separate docs. |
| 10 | **Autonomy is set per gate**: `auto`, `veto` (proceeds after a deadline unless the owner objects), `approve` (waits) or `human`. The initializer proposes the most agentic setting that is safe: automatic through merge and staging, `veto` for production. Clarification always involves the human. | Businesses differ most in how much testing and releasing they let agents do; the interview asks. | One global autonomy level. |
| 11 | **Human contact is the Omnigent Inbox only** in v1. Every escalation carries two or three options, a default and a deadline (decisions 17 and 18). | The Inbox is the system of record. Escalations go through `factory_escalate`, so other channels (Slack, push) can be added later. | Slack bot or ntfy in v1. |
| 12 | **The Brain is a minimal web server**: one switch and a run-now button per automation, a soft and a hard kill switch, the Factory MCP endpoint, and status. It runs locally in v1 and becomes a Databricks App later. | Omnigent has no global pause, and the owner needs one place to stop everything. | A full dashboard in v1. |
| 13 | **Databricks first.** Inference comes from the Databricks AI Gateway / model serving. Monorepo stacks are Databricks Asset Bundles and Apps; the tester deploys to a dev target and the release agent promotes staging → prod. | The factories this serves build on Databricks; inference is governed and metered there. | Personal model subscriptions as the default. |
| 14 | **v1 runs on a local Omnigent server (0.24 or later).** | Managed Omnigent on Databricks has no recurring schedules. Self-managed Omnigent on Databricks Apps does, and is the path for later. | Managed Omnigent on Databricks for v1. |
| 15 | **Python**: uv, Typer, pydantic, Jinja, FastAPI. | Matches Omnigent (its spec loader validates our bundles), the Databricks SDK and Databricks Apps. | TypeScript. |
| 16 | **The Brain creates worker sessions.** The foreman calls `factory_dispatch(action_id)`. The Brain claims the item, creates the session over REST with a `git` block so Omnigent makes the worker's worktree, sends the first message, and binds the claim to the session. | Claude Code resets its shell to the session's workspace, so a worker must start in its own worktree. Claims are never pending. Nothing changes when the Brain becomes a Databricks App, since Omnigent makes the worktree on the host. ([spike results](../design/spike-results.md)) | The foreman creating `same_host` sessions (workers start in the foreman's workspace); `sys_session_create(placement="host")` (needs the `scripted_sessions` server feature, off by default). |
| 17 | **Owner questions take two routes.** A worker that needs the answer asks with AskUserQuestion in its own session; an answer that arrives by comment or deadline is delivered to that session over REST. Gates, triage and the escalations the survey opens itself are Inbox notices with one button per option, posted by the foreman; the Brain polls for the pressed button. | An ask keeps the worker's context. A notice needs no session to wait for it and survives the session that posted it. No session waits hours only to relay a question. | A clarifier session in "ask" mode for every escalation (holds a session for up to the 24-hour limit); interrupting a waiting worker when the answer arrives another way. |
| 18 | **Escalations have two or three options.** | Inbox items take at most three buttons and AskUserQuestion at most four, so three fits both. Anything else goes in a comment ending in `/answer <option>`. | Two to four options (the fourth would have no Inbox button). |
| 19 | **The factory acts as itself; setup runs as you.** `aif init` and `aif apply` use your GitHub and Databricks logins. The running factory uses only its own identities: a GitHub App installed on its two repos, a Databricks service principal for inference and the dev target, one principal per staging and prod environment that signs in from GitHub Actions through federation, and Unity Catalog connections for sources ([operations.md](../design/operations.md#identity-the-factory-acts-as-itself)). *Amended 2026-12-03: inference may run as the owner instead, chosen per factory ([below](#amendments)).* | Nothing stops when a person's login expires or a person leaves. The bot's authorship lets the owner approve the factory's PRs. Access and spend belong to the factory, so they can be granted, measured and limited on their own. Agents run with full permissions (decision 8), so these grants are the real boundary. | The owner's `gh` login and Databricks profile (mercury); personal access tokens; staging or prod credentials on the host. |
| 20 | **Spend is measured per principal and capped twice.** The survey uses Omnigent's live usage; the Brain reconciles the principal's rows in `system.ai_gateway.usage` hourly, and the higher figure counts. An AI Gateway rate limit on the principal is the backstop ([operations.md](../design/operations.md#spend)). *Table corrected 2026-12-03 ([below](#notes-from-later-spikes)).* | The survey only sees sessions it knows about; the gateway limit holds whatever sent the requests. | A budget tied to one person; Omnigent's usage alone. |
| 21 | **Unattended by default.** Every process runs under a service manager. `aif drain` makes a planned restart safe, and the factory resumes by itself. The Brain always has one status and one reason, with history. A failing credential stops only what depends on it ([operations.md](../design/operations.md#why-did-it-stop)). | A 24/7 factory is mostly unwatched. When it stops, the owner needs the reason in one line, not a search through logs. | Manual restarts with a bootstrap script; a single healthy/unhealthy flag. |
| 22 | **Each factory files its sessions into four Omnigent projects**: Plan (intake, clarification, the scout, grooming, the Architect), Build (builders, ci_medic, daily roles), Review (reviewers, testers, custom checks) and Operations (ticks, the release train, the janitor) ([protocol.md](../design/protocol.md#omnigent-projects)). | The owner sees planning, building and reviewing apart, with the factory's own machinery out of the way. Projects are flat, so each phase is a project rather than a folder inside one. | One project per factory; five, with Release separate; using projects to decide which sessions belong to the factory (anyone can move a session). |
| 23 | **One Omnigent server can run several factories.** Each has its own Brain (process, port, store, kill switch), factory host (an `omnigent host`), App, principals, clone, agents, automations, projects and Inbox topics, all named after the factory, and acts only on sessions running its own agents. They may share a Unix user; a Unix user per factory is the option when owners differ ([operations.md](../design/operations.md#several-factories-on-one-omnigent)). *Amended 2026-12-03: a factory host per factory ([below](#amendments)).* | Omnigent is the owner's platform for more than the factory, and demos run two factories side by side. Each factory repo pins its own `ai-factory` version, so each needs its own Brain. | One Brain for several factories; an Omnigent server per factory; a Unix user per factory by default; one factory host for several factories. |
| 24 | **Retiring a factory is guided by an agent and carried out by code.** `aif retire` lists everything the factory has and its open work. The Architect talks the owner through what to finish, keep and delete, and writes a plan. Code shows the plan, asks for the factory's name, and carries it out, credentials first. The repos are kept unless the plan says otherwise. The list and the plan's execution also run without the agent, and a checklist covers it by hand ([operations.md](../design/operations.md#retiring-a-factory)). *Added 2026-12-04.* | Retiring is mostly decisions: the work in flight, which repos and identities to keep, and steps only an org owner or a workspace admin can do. A stopped factory still holds live credentials: an App that can write to two repos, and a principal's secret. Decision 4 holds: the agent judges, code deletes. Keeping the identities makes spinning a test factory down and up again quick. | No teardown: stop with the kill switch and leave the rest; a `destroy` command that deletes everything after one confirmation; an agent that deletes resources itself. |

### Amendments

Agreed with the owner on 2026-12-03, after spike S10d
([spike results](../design/spike-results.md#s10d-inference-as-the-principal-on-a-clean-host)).

| # | Amendment | Why | Rejected |
|---|---|---|---|
| 19 | **Whose login runs inference is chosen per factory** (`inference.identity`, [Q17](../design/open-questions.md)). `principal` is decision 19 as written: the factory's service principal. `owner` runs inference with the owner's own Databricks login, made once on the factory host. `aif init` asks, suggesting `owner` for trying a factory and `principal` for one that runs 24/7. GitHub is the factory's App in both. | Owners want to try a factory with the Databricks login they already have, and many work laptops can only run inference as their user. A factory that runs 24/7 still needs the principal: nothing then stops when a person's login expires, and its spend is its own. | Principal only; the owner's login only. |
| 23 | **A factory host per factory**, deployed with its Brain as one unit: two services on a laptop or VM, one Databricks App in M5. A second factory is a second deployment against the same server. The host is a service of its own, not a child process of the Brain. | The host is the factory's working half, so its `HOME`, harness config and Databricks file are the factory's alone, and a host going down stops only its own factory. A host stops with its parent process (spike S9), and its sessions stop with it (S10d), so a Brain restart must not take the host down. | One factory host shared by the factories on a server (the earlier default); the host as a child process of the Brain. |

### Notes from later spikes

These don't change the decisions above. Spikes S10 and S10d ran after the ADR
was accepted
([spike results](../design/spike-results.md#s10-factory-identities-in-a-session)).

- **Decision 8.** Org-managed Claude Code settings can turn bypass mode off
  (`permissions.disableBypassPermissionsMode`), and then claude-native agents
  run in `auto` whatever their role says. That is why no claude-native agent
  ran in `bypassPermissions` before S10d. On a host without managed settings it
  did, and kept it after a relaunch (S10d). `aif doctor` refuses a host whose
  managed settings turn it off in `principal` mode, and warns in `owner` mode.
- **Decision 19.** Shown for GitHub and the Databricks CLI past the first
  token's hour (S10), and for inference on both harnesses (S10d): on a clean
  Linux host, every turn ran as the principal, in the factory's workspace,
  through a `gateway` provider. The same host also ran inference as the owner,
  and a session's harness ran past the owner's token's hour, refreshing it on
  the host. The principal's sessions relaunched after Omnigent's idle timeout
  instead (below), so no one process ran past the hour as the principal; its
  profile mints a new token each time, through the same command.
- **Decision 20.** The AI Gateway records its requests in
  `system.ai_gateway.usage`, not `system.serving.endpoint_usage`: the
  principal's S10d requests were in the first only, about half an hour later,
  with its application ID as the requester. The table name is corrected above;
  the decision stands.

## What carries over from mercury-factory

- Agents are stateless; the tracker is the shared state.
- The Foreman dispatches and never writes code. No agent reviews its own work.
- A deterministic survey runs before the model does anything; idle ticks
  archive themselves.
- An item is claimed in the same step that dispatches it, so two ticks can't
  send the same work.
- Lanes finish work before starting new work. Attempt caps, cooldowns, stall
  detection with resume, and orphan detection keep work from looping or starving.
- Every escalation has options, a default and a deadline; expired defaults are
  applied automatically.
- The clarifier is its own automation and holds one discussion at a time.
- `priority`, `paused` and `halt` modifiers.
- Agents work in a factory-owned clone with one worktree per item, never in a
  human's checkout.
- Rulesets require a PR and green checks on `main`, and release tags are immutable.
- A web control surface (mercury's dispatch plane becomes the Brain).

## What changes

| mercury-factory | ai-factory | Why |
|---|---|---|
| Written for one repo; about 3,900 lines of shell and jq | Generated from a spec; runtime in a tested Python package | Reusable across businesses; testable |
| About ten CEL and function policies per agent tree | No policies by default | Misfires stalled the factory |
| Agents ran `gh` and scripts, with the rules in prompt text | Factory MCP tools; the Brain enforces transitions | Tracker-agnostic; fewer prompt-following failures |
| Dispatch log as comments on a control issue | A ledger in the Brain, plus a signed comment on each item | Queryable; the control issue was noisy |
| A separate `factory-priority` automation | Priority items go first in every tick; the Brain can run a tick now and chain ticks | Fewer automations to manage |
| The product role came last; nothing sourced work | Intake: scout, intake agent, roadmap decomposition, triage | The factory never runs dry |
| Claude subscription | Databricks AI Gateway | Enterprise governance and metering; avoids subscription terms for 24/7 use |
| ntfy doorbell | Inbox only in v1 | Owner decision; channels can be added behind `factory_escalate` |
| Tailscale-only dispatch app | The Brain: local first, Databricks App later | Databricks-first deployment path |
| The foreman created worker sessions; workers made their own worktrees | The Brain creates each worker session in a worktree Omnigent makes | Workers start where they work; no pending claims |
| The owner's `gh` login and personal Databricks auth | The factory's GitHub App and service principals | Nothing stops when a person's login expires; authorship, access and spend are the factory's |

## Omnigent constraints we design around

Sources: the Omnigent repo's `docs/AUTOMATIONS.md`, `docs/POLICIES.md`,
`docs/databricks.md`, `feature-map/session-orchestration.md`, mercury-factory's
`docs/HANDOFF.md`, and our own spikes against Omnigent 0.23
([spike-results.md](../design/spike-results.md)).

- **Automations** use RRULE schedules with a 10-minute minimum on a connected
  host, and are managed only through REST or the web UI (no CLI or YAML).
  Missed fires aren't replayed, failed runs aren't retried, and overlapping runs
  are skipped. → `aif apply` creates them over REST; the survey is safe to re-run.
- **Agent-created automations always wait for approval.** → Only `aif` and the
  Brain manage automations; agents get `tool_groups.scheduled_tasks: false`,
  and `timers: false`: Omnigent 0.24 saves an agent's timer of two minutes or
  more as a scheduled task.
- **No webhooks**: event triggers poll. → Ticks, plus chain kicks from the Brain.
- **No global pause.** → The Brain's kill switch.
- **Scheduled runs get an "unattended run" note** telling the agent not to ask
  questions. Asks from them, and from their children, still reach the owner
  and wait (spike S2). → Workers and the clarifier ask normally.
- **claude-native waits at most 24 hours for an answer**, then falls back to a
  terminal prompt nobody sees. → `escalation.deadline` is at most 23 hours;
  gates and triage, which can wait longer, are notices (decision 17).
- **Pending questions aren't Inbox items.** The Inbox page builds its "Awaiting
  response" list from sessions with `pending_elicitations_count > 0`. → The
  Brain counts them the same way, and answers them over REST.
- **Only agent sessions can post Inbox items, with at most three buttons.** →
  The foreman posts the survey's notices; escalations have two or three
  options (decision 18).
- **Claude Code resets its shell to the session's workspace** after any
  command that `cd`s outside it. → Workers start in their own worktree
  (decision 16).
- **`sys_session_create` takes `git` options only with the `scripted_sessions`
  server feature**, off by default; `POST /v1/sessions` takes them anyway. →
  The Brain creates worker sessions over REST.
- **An interrupt doesn't reach child sessions**, and an interrupted child
  wakes its parent. → The hard kill walks session trees, leaves first, then
  sweeps again.
- **Bundle MCP servers get static headers only.** Only the `omnigent agent`
  CLI expands `${VAR}`, when it adds an agent; a bundle uploaded over REST is
  stored as is. No session id is sent. → Agents pass their `session_id` on
  every Factory MCP call; `aif apply` writes the `mcp` token into each bundle
  before the upload, so it is stored in Omnigent's copy.
- **Sessions load the host user's own setup**: Claude Code's and Codex's
  plugins, hooks, MCP servers (with the user's logins), skills and
  instructions; the user's global git hooks; and, through codex-native's login
  shell, the user's `PATH` (spike S10). → Factory sessions run on a factory
  host with factory-only config: its own `HOME`, Claude Code, Codex, `gh`, git
  and Databricks config (Q14,
  [operations.md](../design/operations.md#several-factories-on-one-omnigent)).
- **A bundle's `auth: {type: databricks}` gives claude-native no model route,
  and nor does a provider of kind `databricks`**: on a factory `HOME`, Claude
  Code starts "Not logged in" (spikes S10 and S10d). codex-native's token
  command prefers the per-user gateway setup state under `HOME` to the
  bundle's profile (S10). → The factory host's Omnigent config declares a
  provider of kind `gateway`, which every bundle names. It gives the
  workspace's `/ai-gateway/anthropic` and `/ai-gateway/codex/v1` routes, the
  factory's model names and one `auth_command` that mints from the profile
  `inference.identity` picks. Omnigent passes that command to Claude Code as
  its `apiKeyHelper` and to Codex as its provider's auth command (S10d). The
  factory `HOME` holds no per-user state.
- **codex-native gives its app server a deny-by-default environment, and runs
  commands in a login shell.** → The factory host lists
  `DATABRICKS_CONFIG_FILE` in `OMNIGENT_RUNNER_ENV_PASSTHROUGH`, and the
  factory's Codex config sets `allow_login_shell = false`.
- **Sessions don't get `DATABRICKS_CONFIG_PROFILE`.** → Commands pass
  `--profile`.
- **Omnigent's token helper, `python -m omnigent.inner.databricks_token`,
  needs `--host` as well as `--profile`**, or it prints nothing. With a
  `databricks` provider, Omnigent runs it with whichever `python3` comes first
  on `PATH` (spike S10). → The `gateway` provider's `auth_command` runs it with
  the Python of Omnigent's own environment, by full path, and both flags;
  `aif doctor` runs the command and checks whose token it returns (S10d).
- **Omnigent confines a native harness only when its agent declares a
  sandbox**: seatbelt on macOS, bubblewrap (`linux_bwrap`) on Linux (M1's T7).
  An agent with no `os_env` runs unconfined, though on Linux no terminal
  starts without `bwrap` on `PATH`; and Omnigent's `bwrap` call can't mount
  `/dev/pts` in a default rootless container (spike S10d). → A container or VM
  host, a Databricks App included (M5), renders `os_env.sandbox.type: none`
  into every bundle, and is the boundary. Elsewhere the bundles declare no
  sandbox yet either, and `aif doctor` warns
  ([Q18](../design/open-questions.md)). It runs a command in a session on the
  factory host to check.
- **Signalling the Omnigent server breaks its restart.** The pidfile goes with
  the old server, a desktop app starts a second server on another port, and
  the host refuses to reconnect (spike S9). → Restart Omnigent only through
  Omnigent: its service unit, the desktop app, or `omnigent server
  --background`.
- **An ask is lost when its host goes down**, though a restart of the server
  alone keeps it (spike S9). → The Brain applies the answer to the item.
- **Projects are flat and private to their owner, and only group sessions.**
  Anyone can drag a session into another project. Deleting a project leaves
  its sessions and automations holding the deleted id, so the sessions show in
  no project (spike S13). Over REST, a project's config gives new sessions
  their agent, workspace and `git` defaults, but not their host; a session
  started from the project in the web UI also gets the host (spike S13b), but
  the sidebar's top "New session" ignores projects. Sessions an agent starts
  itself are neither filed nor labelled. → Four projects per factory
  (decision 22); the Brain finds its sessions by agent and labels, and always
  names the host and the project; `aif` deletes a project only after its
  sessions and automations. With Omnigent login on, the factory's sessions
  belong to the owner's account, where its projects and Inbox are.
- **A host's identity is kept in its config folder** (`~/.omnigent/config.yaml`
  by default; `OMNIGENT_CONFIG_HOME` moves it). → Factory hosts can each run
  their own `omnigent host` against one server, under one Unix user or several
  (decision 23, spike S13b).
- **An offline host's work is refused, not queued.** Messages to its sessions
  get `503` and new sessions on it get `400`; other hosts carry on, and its
  sessions resume with their conversation once it is back (spike S13b). → The
  survey checks the factory's host; the factory is `down` while it is offline.
- **Omnigent saves a claude-native session's launch mode from its terminal's
  footer**, and a relaunch uses the saved mode. Where managed settings turn
  bypass mode off, that is `auto`, whatever the bundle says (spike S13b). On a
  host without them it stays `bypassPermissions`, and a relaunch after a host
  restart kept it, with the session's other launch args (spike S10d). → No launch-mode pin; the managed settings are
  `aif doctor`'s check (below).
- **A session's runner stops after an hour with no work**
  (`runner.idle_timeout_s` in the host's Omnigent config, 3600 by default),
  and its harness with it. Its next message relaunches it, resumed and in its
  launch mode (spike S10d). Turns, async tools, timers and approvals count as
  work, and, in Omnigent's source, a pending ask holds the runner for up to
  24 hours. → `aif` keeps the default, so idle sessions free their memory; an
  `escalation.deadline` stays under 24 hours (above).
- **No native Jira integration.** → A Jira tracker adapter in the Brain; a
  Jira MCP server for discovery and the scout.
- **Managed Omnigent on Databricks** has no recurring schedules and no custom
  Python policies.

## Harness constraints (Claude Code and Codex)

From spikes S10 and S10d ([spike results](../design/spike-results.md#s10-factory-identities-in-a-session)).

- **Org-managed config wins over Omnigent.** Claude Code's managed settings and
  Codex's managed config override the launch args, `--settings` and `-c`
  values that Omnigent passes, and a factory's own config too. Organisations
  use them to pin the model route to each employee's login, turn off bypass
  mode, and add hooks, plugins, permission rules, attribution and telemetry. →
  In `principal` mode, `aif doctor` refuses a factory host whose managed config
  pins inference or turns off bypass mode, since every agent would run as the
  employee. In `owner` mode it warns, and lists what applies instead: the
  organisation's route and workspace, `auto` instead of `bypassPermissions`,
  and the managed rules, hooks, plugins, attribution and telemetry. Every spike
  before S10d ran that way and passed, but with the owner's own `HOME`. Under
  the factory host's own, the managed token helpers gave no token (S10c, M1's
  T7), so `aif doctor` runs them with the host's settings and fails in `owner`
  mode too when they give none. In both modes it lists the other managed
  settings it finds.
- **Claude Code's `--mcp-config` adds to the user's MCP servers** unless
  `--strict-mcp-config` is passed too, and a bundle can't add launch args
  beyond the permission mode. → The Brain launches worker sessions with
  `--strict-mcp-config`, and the factory's `CLAUDE_CONFIG_DIR` holds no MCP
  servers, which covers automation runs.

## Platform constraints (Databricks and GitHub)

From the public Databricks and GitHub documentation, and spike S10.

- **A service principal's OAuth secret lasts at most 730 days, and Databricks
  deletes one that goes unused for 90 days.** → The Brain reads the expiry and
  warns `identity.warn_before` ahead; `aif apply --rotate databricks` replaces
  it. A factory switched off for 90 days needs a new secret.
- **GitHub App installation tokens last one hour.** → git gets them through a
  credential helper and `gh` through a shim, each fetching a fresh one.
- **GitHub's App install page offers all of the owner's repositories by
  default, and a manifest can't narrow it.** → `aif apply` checks that the
  installation lists only the two repos, and mints tokens for them by name.
- **`databricks auth token` refuses an M2M profile** ("only supports U2M"). →
  The provider's `auth_command` is Omnigent's own token helper (above), which
  mints for M2M and U2M profiles alike.
- **The AI Gateway refuses a principal without the `workspace-consume`
  entitlement**; S10 needed no grant per model. → `aif apply` grants the
  entitlement.
- **In a new workspace, a principal's token request fails about half the time
  for the first few minutes.** → Credential checks retry, and `aif apply`
  waits for one good token after creating a secret.
- **A U2M connection holds a person's refresh token.** → `m2m` wherever the
  provider has a machine credential. `u2m_shared` names its owner, and the
  Brain checks it and shows whose login it is.
- **`system.ai_gateway.usage` is readable only by admins by default, and holds
  the whole account's gateway requests.** → `aif apply` asks an admin for a
  view of the factory principal's own rows, and `SELECT` on it for the
  principal; without it, the budget uses Omnigent's figure alone.
- **AI Gateway rate limits count per minute or per hour, not per day.** → The
  gateway limit catches runaways; the daily budget is the survey's.
- **Databricks access tokens last an hour, and bundle MCP servers get static
  headers** (above). → Sources go through `aif mcp-bridge`, a stdio server
  that adds a fresh token to each call.
- **Creating an org's GitHub App needs an org owner; creating service
  principals and connections needs a workspace admin.** → `aif apply` prints
  what to ask for, and waits.

## Consequences

- The Brain is on the critical path. If it is down, `factory_survey` fails, the
  tick dispatches nothing, and in-flight workers can't transition until it is
  back. Work state is in the tracker, so restarting the Brain loses nothing that
  matters.
- Without command policies, an agent can do anything its Unix user can.
  Rulesets and the Brain's role checks bound what lands on `main`, and what an
  agent can reach is what the factory's identities can reach (decision 19):
  two repos, its model endpoints, its connections and the dev target. Per-role
  tokens would narrow it further, later.
- Setting a factory up needs an org owner and a workspace admin once: for the
  App, the principals, the connections, and the usage view and its grant.
  Retiring one needs them again, unless the identities are kept.
- Two things outlive a retired factory: its GitHub App, until an org owner
  deletes it in GitHub's settings (there is no API for it), and its Omnigent
  host, listed as offline, since Omnigent 0.24 can't delete one.
- Each factory runs its own Omnigent host, so a second factory costs a second
  host process and its memory.
- Factories that share a Unix user share what it can read, even with a factory
  host each, so one factory's agents could read another's App key and
  principal secret. That is fine when one person owns both; for different
  owners, `aif doctor` recommends a Unix user per factory.
- In `principal` mode, a factory host must have no org-managed Claude Code or
  Codex config that pins inference or turns off bypass mode. Many employee
  laptops have one, so they run a factory in `owner` mode, or the factory runs
  on a VM or in a container.
- In `owner` mode, the factory's agents can use the owner's Databricks login
  for anything the owner can reach, not only inference, because they run with
  full permissions as the user that holds it. Its spend is mixed with the
  owner's own, and inference stops when that login does.
- If the identity that runs inference fails (the principal, or the owner's
  login in `owner` mode), no agent can run, so no Inbox notice can be posted.
  The problem then shows only on the Brain page and in `aif status`.
- With Inbox-only notifications, nothing reaches the owner's phone in v1 unless
  they open Omnigent.
- Notices reach the Inbox only through a tick, so a gate or a triage question
  can take up to one tick interval to appear, and none appear while the tick
  is switched off.
- Prompts and the catalog become product surface. They need tests (fixtures for
  the survey and transitions, bundle validation with Omnigent's loader) like any
  other code.
