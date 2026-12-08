# M2 plan: the Brain, the pipeline and first light

**Status: accepted, 2026-12-06**, with decisions D1–D15 as proposed. T0 then
decided D16, no sandbox in M2, and settled how the Brain tells a turn from a
wait ([below](#decisions)). The questions M2 decides were answered on
2026-12-06 ([below](#questions)). The decisions are numbered D1, D2, … as in
M1's plan; M1's are named "M1's D4b" and so on.

M2 is the third milestone in [initializer.md](initializer.md#milestones). M1
creates a factory with every automation paused. M2 makes it run: the Brain
switches the automations on, the survey finds work, the Factory MCP tools
dispatch it, and release merges and tags it.

**Done when** the canary goes from `ready` to `released` on two test
factories that share one Omnigent server, acting only as their own
identities, and kill, drain and resume work on one without touching the
other. In detail:

1. `aif apply` makes two new test factories from nothing, `m2check` and
   `m2peer` ([D14](#decisions)), in `principal` mode on the Linux host
   ([below](#where-the-canary-runs)): each with its factory host and its
   Brain under `systemd --user`, on one Omnigent server. `aif plan
   --detailed-exitcode` then exits 0, `aif doctor` passes its Brain checks,
   and `aif list` shows both `idle`, with every automation paused.
2. `aif first-light` files the canary on each: a `/healthz` endpoint on the
   sample App ([Q4](#questions)). With `tick` and `release` switched on from
   the Brain's page, each canary goes from `ready` to `released`. A builder
   opens a PR that closes it; the reviewer's and the tester's verdicts are on
   its head, and the tester ran the tests in its worktree with nothing
   deployed; the release agent merges it, which closes the issue; and the
   `release` run tags it. On `m2check` the prod gate is `approve`: the
   foreman posts its notice, and a press in the Inbox opens it.
3. Every commit, PR, comment, label change, merge and tag on GitHub is the
   App's bot's. Every request in `system.ai_gateway.usage` from the canaries'
   sessions is the factory's principal's. No session loaded any of the host
   user's own setup (Q14).
4. Every session the canary starts is filed in its phase's project, with its
   `aif.*` labels if the Brain made it.
5. On `m2check`, while a builder runs: a soft kill stops dispatch and pauses
   the automations, and `aif resume` puts them back as they were. A hard kill
   interrupts its sessions, children first; after resume, the resume lane
   gives the item to a fresh builder in the same worktree. `aif drain` prints
   "safe to restart" once none of its sessions is in a turn. An `apply` that
   restarts its host drains it first, and the factory resumes by itself.
6. While `m2check` is hard-killed, `m2peer`'s sessions keep running and its
   tick keeps dispatching. The isolation snapshots find nothing changed
   outside `m2check` but what the kill is meant to change.
7. `aif apply --rotate databricks` on `m2peer` replaces its principal's
   secret, and its next tick runs on the new one. A credential made to fail
   shows `degraded` with its reason in `aif status`, and the next check that
   passes clears it.
8. `aif retire --list` names the Brain's open notices, questions and release
   gates. `aif retire --apply` takes `m2peer` down to what stays with the
   default plan, and `m2check` with `--keep identities`, the Brain's service
   and store included.
9. This repo's CI is green, with the survey, Brain, dispatch, notice, kill
   and isolation tests.

Items 1 to 8 run on a Linux host ([below](#where-the-canary-runs)).

## Scope

| In M2 | Not in M2 |
|---|---|
| The lifecycle and its states ([protocol.md](protocol.md#lifecycle)) | The Architect, recipes, `aif init` and `--quick` (M3) |
| The survey engine in `tick`, `janitor` and `release` modes, and the GitHub adapter | The `intake` and `clarify` modes, with the rest of intake: scout, triage, clarifier, roadmap, goals and the groom lane (M4, D3) |
| The Factory MCP tools with `factory_dispatch` ([protocol.md](protocol.md#factory-mcp-tools)) | Connections and `aif mcp-bridge` (M4) |
| Inbox notices for escalations, gates and credentials ([protocol.md](protocol.md#asking-the-owner)) | Databricks environments: the tester on dev, the smoke job, and the release train from staging to prod (M4, Q4) |
| Brain v1: its page, kill switch, REST API, loops and store, and status reasons ([brain.md](brain.md), [operations.md](operations.md#why-did-it-stop)) | The budget: the survey's check, the spend reconcile and the gateway limit (M4, Q6, D5) |
| Resource step 15, the Brain's service ([initializer.md](initializer.md#plan-and-apply)) | The daily lane and custom roles' lanes (M4, Q5, D3) |
| Credential checks and `aif apply --rotate` ([operations.md](operations.md#credential-health)) | `aif brain rebuild` (later, D15) |
| `aif status`, `list`, `drain`, `resume` and `diagnose` ([initializer.md](initializer.md#commands)), and `aif first-light` (D1) | Jira, the Brain as a Databricks App, managed sandboxes, `aif evolve` (M5) |
| Release as merge + tag: the release train with no `release.environments` ([protocol.md](protocol.md#autonomy-gates)) | Omnigent login on (as in M1) |
| A test check with no environment: the tester runs the tests at the PR head in its worktree (Q4, D2) | A sandbox the bundles declare (M5, Q18, D16) |

## What M1 left for M2

- **The Brain.** Step 15 was left out (M1's D4b). M1 writes what the bundles
  and `aif list` need from it: the `mcp` and `control` tokens and the
  registration `factory.json`. Until the Brain serves them, an agent's
  Factory MCP tools fail, as M1's done-when item 4 showed.
- **Drain before a restart.** When the factory host's venv, environment,
  Omnigent config or unit changes, M1's `apply` restarts the host at once. M2
  drains it first ([m1-plan.md](m1-plan.md#resources), step 11; D12).
- **Retire's open work.** `aif retire --list` lists open issues, open PRs and
  sessions in a turn. The Brain's notices, questions and release gates join
  them in M2 ([m1-plan.md](m1-plan.md#the-retire-plan)).
- **The prompts.** M0 checked their structure only. The canary is their
  first real test, and they will change ([m0-plan.md](m0-plan.md#risks)).
- **Per-role models.** A bundle's model must be on the harness's allowlist,
  if the host's config has one. T0 found the allowlist is per harness, and an
  unlisted model fails the session, so M2 writes none: each role's model comes
  from its bundle
  ([spike-results.md](spike-results.md#m2-t0-the-sandbox-the-brains-calls-and-mcp-on-024)).
- **The Databricks profile name.** Omnigent strips
  `DATABRICKS_CONFIG_PROFILE` from sessions, and the bundles don't tell
  agents which profile to pass to `--profile`. Every role's instructions name
  it (T8).
- **A sandbox the bundles declare (Q18).** T0 tried one: each bundle declares
  a sandbox that allows the hidden files a clone needs, and the host's
  Omnigent config grants the paths. Under bubblewrap, git, `gh` and the
  Databricks CLI worked with the tokens out of reach, but claude-native's
  turns failed, and codex-native's commands run outside the sandbox. So M2
  has none (D16), and Q18 moves to M5
  ([spike-results.md](spike-results.md#m2-t0-the-sandbox-the-brains-calls-and-mcp-on-024)).
- **Session titles.** Omnigent's background title helper runs Claude Code
  with no provider, and on a factory host it fails
  ([spike-results.md](spike-results.md#other-findings)). The Brain names each
  worker session when it makes it, so only chats from Plan's "+" keep the
  start of their first message as their title.

## Where the canary runs

Model turns as the factory need a host with no org-managed Claude Code or
Codex config that pins inference or turns bypass mode off. On the laptop the
spikes and M1 ran on, a turn under the factory host's own `HOME` fails in
both modes: the managed token helpers give it no token
([m1-plan.md](m1-plan.md#risks)). In M1, turns ran as the principal only on a
Linux container with systemd as its first process
([spike-results.md](spike-results.md#m1-t10-principal-mode-on-a-linux-host)).

So done-when items 1 to 8 run on such a container: two new test factories in
`principal` mode, each with its own factory host and Brain, on one Omnigent
server outside the container. The Brains run in the container too, because
the bundles reach `/mcp` at `127.0.0.1`. Their pages are reached from the
browser outside the container by forwarding each Brain's port, as M1 forwarded
the App flow's and the Databricks login's
([operations.md](operations.md#where-to-run-it)).

Both factories' sessions need memory: in S10d, four sessions ran out of it in
2 GB. The done-when run has two factory hosts, two Brains, and up to four
sessions of each factory at once, which is about 5 GB by doctor's figures. The
container's machine may need more memory than M1's run had ([Risks](#risks)).

The tasks' own runs, T4 to T8, use a third throwaway factory in the same
container, with a review check and a test check with no environment. It is
retired before T9, so the done-when run's factories start clean.

## Questions

The [open questions](open-questions.md#open-questions) due by M2, as
answered on 2026-12-06:

| # | Question | Decided |
|---|---|---|
| Q4 | What is the canary issue? | `/healthz` on the sample App, with its test. Its test check runs the tests at the PR head in the tester's worktree, with no deploy. The smoke job and the dev deploy come with M4's environments |
| Q8 | Close issues on merge or on release? | on merge (`Closes #n`), the spec's default `close_on: merge` |
| Q9 | In which order do review and test run? | review, then test, as the lifecycle has it |
| Q10 | Should housekeeping be code? | as assumed: the janitor survey does the repairs in code; the janitor agent deletes stale `review/` and `test/` branches and reports |
| Q11 | Should the merge lane be code? | no: the release agent merges, as the merge lane has it. Revisit once its failure modes are known |
| Q6 | How is spend measured for `limits.budget`? | not in M2: M2 has no budget check. The survey's check, the reconcile and the gateway limit come together in M4, and Q6 is decided then |
| Q18 | Which sandbox do the sessions run in? | T0 tried the idea above, and it doesn't work in Omnigent 0.24 (D16). `aif doctor` keeps warning, and Q18 moves to M5 with managed sandboxes |
| Q17 | Whose login runs inference? | still open: whether `owner` mode also deploys the dev target as the owner. M2 deploys nothing, so it is due by M4 |
| Q14 | How are sessions kept apart from the host user's setup? | as M1 left it: factory-only config on each factory host. The done-when run checks the canary's sessions for any of the host user's own setup |

## Package layout

This follows the planned layout in
[initializer.md](initializer.md#this-repos-layout-planned), with M1's
`clients/` in place of `omnigent/`. M2 adds:

```
src/ai_factory/
  cli/                  + status, list, drain, resume, diagnose, first-light, brain serve;
                          apply --rotate
  clients/
    omnigent.py         + Inbox items, elicitations, child sessions, session events,
                          scheduled-task runs, host worktrees
    github.py           + issues, their labels, comments and events; PRs, check runs and
                          statuses; merges; tags and releases. As you, or as the App
  runtime/
    lifecycle.py        (M0) + each role's edges, from the catalog's role.yaml
    tracker/
      model.py          Item, PullRequest, Snapshot: what a survey reads
      github.py         the GitHub adapter, as the App: a snapshot in a few paged calls,
                        label swaps, signed comments
    trailer.py          the signed comment and its `<!-- factory: {...} -->` trailer
    survey/
      tick.py           lanes 1 to 8, caps, cooldowns, stalls and orphans: pure functions
                        over a snapshot and the store's view
      release.py        the train's steps and gates, with no environments
      janitor.py        the repairs
      checks.py         what every survey checks first: the kill, halt, the host, the
                        credentials, the host limits
      sessions.py       stalled claims, and the idle sessions and runs to archive
      model.py          the view the Brain builds for a survey, and what a survey returns
  brain/
    app.py              FastAPI: the page, the REST API, /mcp and /healthz
    config.py           what it reads: the applied spec, the env file, factory.json
    store.py            the tables, with SQLAlchemy Core
    tools.py            the Factory MCP tools, on the mcp SDK's Streamable HTTP
    dispatch.py         factory_dispatch: ledger first, the session, the rollback
    kill.py             soft and hard kill, drain, resume, the control issue's halt
    notices.py          the queue, the Inbox poll, answers by button, comment and deadline
    credentials.py      the checks, and the status they set
    status.py           the one status and its reason
    loops.py            the background loops
    page.py, templates/ the page
  provision/
    brain.py            step 15: the applied spec, the unit, the start, reload
    rotate.py           apply --rotate
  diagnose.py           the archive
  firstlight.py         the canary issue
tests/
  fakes/                + the fake Omnigent's sessions, children, elicitations and Inbox;
                          the fake GitHub's issues, PRs, checks, merges and tags
  fixtures/snapshots/   tracker snapshots with the store's view, and the survey's answer
  golden/plans/         + step 15's rows
```

New dependencies, all already in the environment through Omnigent 0.24:
FastAPI, uvicorn, the `mcp` SDK and SQLAlchemy, each with the range Omnigent
0.24 resolves (D7).

## Commands

| Command | Does | Exit codes |
|---|---|---|
| `aif status [--json]` | The factory's status and reason, the kill, the automations, item counts per state, what is waiting on you, the credentials, and "spend: not measured until M4" (D5), from the Brain's `GET /api/status`. Outside a factory repo and without `--factory`, it prints `aif list` | 0; 1 the Brain can't be reached, and it says how to start it |
| `aif list [--json]` | Every factory registered on this machine: name, factory repo, Brain URL, status and reason. A Brain that doesn't answer shows `down` | 0 |
| `aif drain [--all] [--timeout <d>]` | Asks the Brain for a drain, then waits until none of the factory's sessions is in a turn, and prints "safe to restart". Sessions waiting on you don't count. `--all` drains every registered factory. `--timeout` (default 30 minutes) only ends the wait: the factory stays drained | 0 safe; 1 the Brain can't be reached; 4 the wait ran out, with the sessions still running |
| `aif resume` | Ends a kill or a drain | 0, 1 |
| `aif diagnose [--since <d>] [--no-content] [--out <path>]` | Writes one archive: `aif doctor --json`, the status history, the ledger and survey results since `--since` (default a day), the credential checks, `/v1/info`, recent automation runs, the factory's sessions and their states, and the Brain's log. Tokens and keys are removed; `--no-content` drops item titles and question text. Works with the Brain down, from its store and log | 0, 1 |
| `aif first-light [--stack <stack>]` | Files the canary issue as the App, `ready` with `factory:priority` (D1). Refuses when an open canary exists, the factory is killed, or the monorepo has no project of the stack | 0 filed; 1 refused, with why |
| `aif brain serve` | Runs the Brain. The unit runs it; not for people | |
| `aif apply --rotate <credential>` | Replaces one credential, `github`, `databricks` or `tokens`, and restarts what uses it, after a drain (D13) | as `apply` |

`status`, `drain`, `resume` and `first-light` find the Brain through the
registration, so they work from anywhere with `--factory`. `apply` gains the
provider `brain` for `--only`, last, after `omnigent`.

`aif status` for a running factory:

```
acme: running: 1 building, 1 in review
  automations   tick on (every 15 min, 10:45 ok) · intake later (M4) · clarify later (M4) · release on · janitor on
  items         ready 2 · building 1 · in-review 1 · blocked 1
  waiting       1 notice · 0 questions
  credentials   github ok · databricks ok (expires 2028-11-30)
  spend         not measured until M4
  brain         http://127.0.0.1:6790
```

## The Brain in M2

As [brain.md](brain.md) has it, with these limits:

- **The page, the REST API and `/mcp`** as brain.md lists them. `GET
  /api/status` returns `spend: null`, and the page says spend comes in M4.
  Automations of M4's modes show as "later (M4)", and the Brain refuses to
  switch them on.
- **Auth.** `/mcp` needs the `mcp` token. The page and the REST API need no
  token in M2: they listen on `127.0.0.1`, and an agent on the same Unix user
  can read the `control` token anyway (D8). Two guards keep a web page in the
  browser from using them: a request whose `Host` isn't `brain.listen`,
  `localhost` or `127.0.0.1` gets `400`, and a change without the header
  `X-AIF-Request: 1` gets `403`.
- **The store** has brain.md's tables but `spend`. Ledger rows that touch an
  item also post the signed comment with its trailer, so a later `aif brain
  rebuild` can work from them (D15).
- **The loops**: the Inbox poll, the chain kick's retry, the credential
  checks, the drain watch and the status, each with the task that brings its
  calls: the status in T3, the chain kick's retry in T4, the Inbox poll in T5,
  the drain watch in T6 and the credential checks in T7. The spend reconcile
  is M4's.
- **What it reads** is the spec as last applied, which `apply` writes beside
  the registration, not the checkout's `factory.yaml` (D6). `POST
  /api/reload` reads it again.
- **One process**: uvicorn with FastAPI, the `mcp` SDK's Streamable HTTP
  mounted at `/mcp`, and the loops as tasks. The clients are M1's, which are
  synchronous, so the tools and loops run them in worker threads, with the
  store's writes behind one lock (D7).

### The survey in M2

| Mode | Runs | Does |
|---|---|---|
| `tick` | the foreman | the checks below, then lanes 1 to 8: merge, test, review, conflict, rework, resume, ci_fix, build. The notices it owes, and the archive of finished workers and the automations' stopped runs |
| `release` | the release agent | the train with no `release.environments`: once items are `integrated` and the prod gate is open, one step, lane `prod`, that tags `v<version>` and moves them to `released` |
| `janitor` | the janitor | protocol.md's repairs in code, then the agent's branch clean-up and report ([protocol.md](protocol.md#caps-and-housekeeping)) |
| `intake`, `clarify` | | `go: false`, reason "later (M4)" (D3) |

Every survey first applies `/answer` comments and expired defaults, then
checks the kill switch, the control issue's `factory:halt`, whether the
factory host is online, the last check of each credential the mode needs, and
the host limits. There is no budget check in M2 (D5).

| Check | Result |
|---|---|
| A drain | `go: false`, "draining: …" |
| A soft or hard kill | `go: false`, "killed (soft kill): …" |
| `factory:halt` on the control issue | `go: false`, "halted: …" |
| The factory host offline | `go: false` |
| The GitHub App's or inference's last check failed | `go: false` |
| More than `max_worktrees` worktrees, or less than `min_free_disk_gb` free | the build lane is held; the others run |

The defaults due come back even when the survey stops, so the Brain applies
them. The survey returns its writes (moves, released claims, archives, label
repairs and escalations) beside its actions, and the Brain applies them before
it hands the actions out.

From T5, the Brain also applies the escalations the survey opens (spent caps
and orphans), its gate notices and the defaults due, even when the survey
stops. Before the survey it marks stale notices, applies due deadlines, and
reads presses and `/answer` comments; if any of them changed the work, it
takes a fresh snapshot. The tick's `notices[]` are the queued notices that
`escalation.max_open` leaves room for, and `applied_defaults` lists the
defaults it applied. The view's `merge_gate`, `prod_gate` and `allowances`
come from the notices and answers in the store, so a gate's notice is queued
once per head. The view doesn't read a PR's changed files
yet, so every check applies, nor the heads that only merged the base, so such
a head is checked again.

A PR's `mergeable` isn't in GitHub's PR list, so the snapshot leaves it unset.
The Brain reads it per PR for the items that have one, from T4.

The survey reads one snapshot of the tracker per call, as the App: the open
issues with a factory label, the open PRs on the monorepo, and each PR head's
check runs and statuses (D9). An item's PR is the one its builder named in
`factory_transition`, recorded in the ledger, whose body closes the item
(D10). The survey itself is pure functions of the snapshot, the store's view
and the time, so the fixture tests cover it without a server.

An item the ledger doesn't know yet is the factory's only when its state
label was added by the App or a directing human, as its issue events show
(D4). So in M2 an issue a directing human files joins the factory when they
label it `factory:ready` ([protocol.md](protocol.md#intake-routing)). The
issue forms' `clarifying` and `proposed` items wait for M4's clarifier and
triage, and `aif status` counts them.

### Dispatch, verdicts and notices

- **Dispatch** as [protocol.md](protocol.md#claims-and-worktrees) has it:
  ledger first, then the labels, the session with its `git` block, project
  and labels on the factory host, the first message, the binding and the
  signed comment. A failure after the claim rolls it back. On start the Brain
  rolls back each half-done dispatch, finding its session by its `aif.claim`
  label ([brain.md](brain.md#failure-modes)). `GET /v1/sessions`
  has no label filter, so the Brain lists its agents' sessions and reads the
  labels itself.
- **Worktrees.** A build creates its branch with `base_branch`. The resume
  and rework lanes take the item's worktree again with `existing_worktree:
  true` while it is there, and its branch with `existing_branch: true` once
  it has gone, since a second create of the branch gives `400`. The worktree
  is the session's `workspace`, `<clone>-worktrees/<branch with / as ->` (T0).
  Archiving with `delete_worktree` keeps the branch, so a new branch counts
  the lane's rolled-back claims too ([protocol.md](protocol.md#claims-and-worktrees)).
- **Verdicts** bind to the head SHA. With no test checks, `in-review` goes to
  `ready-to-merge`; the test factories have one (D14).
- **Notices** in M2 are escalations the survey opens (spent caps, orphans),
  the `merge` and `prod` gates in `veto` or `approve`, and credential
  notices. Triage and budget notices are M4's. The foreman posts them, as REST
  can't. The Brain reads a press as `resolution_action`, the button's index. A
  press also opens a chat with the button's prompt, which runs on the web
  UI's default agent if sent, so each prompt only says the factory has the
  answer. Asks work as in [protocol.md](protocol.md#asking-the-owner), with
  the Brain answering a pending ask over REST when the answer comes by comment
  or deadline.
- **Chain kicks** start the tick when a move makes work for a tick lane, at
  most once a minute, with one retry after two minutes. There are none while
  the factory is killed or draining, with `brain.chain_kick` off, or while the
  tick is paused.

### Kill, drain and resume

As in [brain.md](brain.md#kill-switch). The factory's sessions are those of
its own agents, `<factory>-<role>`, found with `kind=any` so children come
too. A session is in a turn while it is `running` and has no pending
elicitation, or while it has background work: Omnigent 0.24 shows a wait on an
ask as `running`, and a shell left in the background keeps going after the
turn (T0). A listed session says so with `pending_elicitations_count` and
`background_work_running`; one read alone with `pending_elicitations[]` and
`background_task_count`. The hard kill interrupts children first, found with
`child_sessions?descendants=true`, as interrupts don't cascade. The Brain
resumes a drained factory by itself once it sees Omnigent go and come back,
or when it restarts itself.

- **`apply` during a kill** leaves every automation paused, and a created one
  joins the snapshot paused.
- **`apply` that restarts the host** asks the Brain to drain, waits up to 10
  minutes, restarts the host, and resumes. When the wait runs out it resumes,
  changes nothing on the host, names the sessions and exits 1 (D12).
- **`retire --apply`** stops the factory with the Brain's soft kill, then a
  hard kill after 10 minutes, when the Brain answers. Otherwise it runs M1's
  minimal drain (D11).

### Credentials

Every 10 minutes, and before an automation that needs one, the Brain checks
the App (an installation token for the two repos) and the identity that runs
inference: a token from the principal's profile and a call with it, or in
`owner` mode your login on the host, through the provider's `auth_command`.
Each check retries a few times. A failure sets `degraded`, stops what depends
on it ([operations.md](operations.md#credential-health)) and queues a
credential notice; one that passes closes it. The principal's secret warns
`identity.warn_before` ahead of its expiry. Connections are M4's.

## Resources

What changes in the [resource table](initializer.md#plan-and-apply); every
other step is as M1 built it.

| # | Resource | `apply` in M2 | `retire` in M2 | Task |
|---|---|---|---|---|
| 8 | Control issue | as in M1. The Brain reads its `factory:halt` | as in M1 | T6 |
| 11 | Host clone and factory host | a change that restarts the host drains the factory first (D12) | as in M1 | T6 |
| 12 | Omnigent agents | uploaded again when `--rotate tokens` makes a new `mcp` token, which is filled in, as Omnigent doesn't expand `${VAR}` in an uploaded bundle; each role's instructions name the Databricks profile | as in M1 | T8 |
| 14 | Automations | as in M1; created paused, and while the factory is killed, added to the Brain's snapshot. M4's modes stay paused | as in M1 | T3 |
| 15 | Brain | the applied spec, `~/.config/ai-factory/<factory>/brain/spec.yaml`, with the factory repo's roles it names; the unit `ai-factory-<factory>`, running `<venv>/bin/aif brain serve --factory <factory>` with the host's environment; then start it and wait up to 60 seconds for `/healthz`. A changed spec is `POST /api/reload`. A changed venv or unit restarts the Brain, which needs no drain: the factory host is a service of its own. The plan stops on a port another factory uses or something else listens on | 6: the tokens; 7: the unit, the applied spec and the store | T3 |

`plan` shows step 15 and the budget, which is M4's (D5). Every other row is
M1's.

`aif plan` for the acme example, from nothing, as a workspace user who isn't
an admin:

```
acme: 34 to create, 1 waiting on someone else, 7 later (M4)

github
  + repo          acme/acme-factory        private; factory.yaml and the rendered tree
  + repo          acme/acme-monorepo       from dab-python, databricks-app-fastapi
  + labels        acme/acme-monorepo       35 labels
  + issue         acme/acme-monorepo       the control issue, pinned
  + rulesets      acme/acme-factory        ai-factory (main)
  + rulesets      acme/acme-monorepo       ai-factory (main), ai-factory-tags (v*)
  + settings      acme/acme-monorepo       squash only; delete branches on merge
  · environments  staging, prod            later (M4)
  · workflow      deploy.yml               later (M4)
app
  + github app    acme-factory             in the browser, as an owner of acme or an App manager
  + installation  acme-factory             on acme-factory and acme-monorepo only
databricks
  ! principal     acme-factory             needs a workspace admin (below)
  + secret        acme-factory             for 730 days, in the profile acme-factory
  · principals    acme-staging, acme-prod  later (M4)
  · grants        dev catalog, usage view  later (M4)
  · rate limits   strong, fast             later (M4)
  · connections   slack, jira, glean       later (M4)
host
  + host          acme                     clone, HOME, host.env, Omnigent config, launchd unit
omnigent
  + agents        acme-foreman             and 12 more
  + projects      Acme · Plan              and 3 more; "+" in Plan starts acme-intake in the clone
  + automations   acme:tick                and 4 more; paused
brain
  + service       ai-factory-acme          127.0.0.1:6790; the applied spec; launchd unit
  · budget        limits.budget            later (M4)

Waiting on someone else:
  principal acme-factory: ask a workspace admin to create the service principal acme-factory, with the workspace-consume entitlement, and to make you its manager
    https://acme.cloud.databricks.com/settings/workspace/identity-and-access/service-principals
```

## Machine paths

Added to [M1's](m1-plan.md#machine-paths), with the same rules: per factory,
under the factory host's Unix user, directories `0700`, files with a secret
`0600`.

| Path | Holds | Task | Kept with `--keep identities` |
|---|---|---|---|
| `~/.config/ai-factory/<factory>/brain/spec.yaml` | the spec as last applied, for the Brain (D6) | T3 | no |
| `~/.local/state/ai-factory/<factory>/brain.db` | the Brain's store, by `brain.store`'s default | T3 | no |
| `~/.local/state/ai-factory/<factory>/brain.log` | the Brain's log | T3 | no |
| `~/Library/LaunchAgents/ai-factory-<factory>.plist`, or `~/.config/systemd/user/ai-factory-<factory>.service` | the Brain's unit. It runs `/bin/sh -c 'set -a; . host.env; set +a; exec <venv>/bin/aif brain serve --factory <factory>'`, and restarts on failure, as the host's does | T3 | no |

`factory.json` is as M1 wrote it: the factory repo's path and the Brain's URL.

## The canary

`aif first-light` files it on the tracker repo, as the App, labelled
`factory:ready`, `factory:priority` and `source:factory`, as factory-found
work is ([protocol.md](protocol.md#intake-routing)). Its body is a PRD with
the spec's sections:

- **Summary**: add `GET /healthz` to the sample App, returning `200` and
  `{"status": "ok"}`, with its test.
- **Scope**: the App's `src/main.py` and `tests/test_main.py`; nothing else.
- **Acceptance criteria**: the endpoint, the test, the project's tests and the
  required CI green.
- **Test plan**: the project's tests at the PR head.

The App's `/health` stays; `/healthz` is new, so the canary always has
something to build. Its dedup key is `canary:<stack>`, so a second run
refuses while one is open. In M3, `aif init`'s step 8 runs the same code
([initializer.md](initializer.md#steps-of-aif-init)).

## `aif doctor`

M1's checks, and:

| Check | Fails when | Task |
|---|---|---|
| The Brain | its unit is missing or not running; `/healthz` doesn't answer `200` on `brain.listen`; `GET /api/status` names another factory; its `aif` isn't the venv's. Warns when it is killed or draining, with the reason. Checks nothing until `apply` has made it | T3 |
| The Brain's `/mcp` | the env file has no `mcp` token; `/mcp` refuses it, as the agents send it; or `tools/list` lacks a tool an enabled role calls. Runs once the Brain answers as this factory's | T4 |
| Names | also when another factory's registration has the Brain's port | T3 |

The sandbox check stays as in M1, and warns with no sandbox (D16).

## Tests

| Test | Checks |
|---|---|
| Survey | each mode against fixture snapshots and the store's view: each lane's picks, order and caps; priority first; cooldowns; stalls and orphans; verdicts bound to the head, and a base-only update keeping them; `go: false` for each check, with its reason; the release train with no environments; the janitor's repairs. Pure functions, no server |
| Tracker | the GitHub adapter against the fake GitHub: the snapshot's calls, label swaps, signed comments and trailers, who added a state label (D4), merges and tags, as the App |
| Dispatch | the REST calls `factory_dispatch` makes for each lane: the `git` block, the project, the labels, the host and the title; the rollback; a restart in the middle, finished or rolled back ([initializer.md](initializer.md#this-repos-layout-planned)) |
| Tools | each Factory MCP tool over Streamable HTTP against the fakes: the caller's session looked up and mapped to a role; each error code; the edges per role; a claim held and released; refused while killed |
| Notices | a notice queued, returned to the foreman until it is in the Inbox, a press applied, a `/answer` comment, a deadline, `escalation.max_open`; a pending ask answered over REST, and a lost one applied to the item |
| Kill | soft, hard (children first, then a sweep), drain, resume to the snapshot; `apply` while killed; the halt label; Omnigent going and coming back |
| Isolation | two factories and your own sessions, automations and Inbox items on one fake Omnigent: one's survey, janitor, kill, drain and notices touch nothing of the other's or yours |
| Brain | the REST API and the page against the fakes; the status and its reason for each case in [operations.md](operations.md#why-did-it-stop); the credential checks; step 15's provider and doctor's Brain check; `aif status`, `list`, `drain`, `resume`, `diagnose` and `first-light` |
| Omnigent | the client's new calls against the fake, and against a real Omnigent 0.24 server where they need no host: Inbox items, scheduled-task runs, and an unknown session's elicitations and children. `pytest --omnigent`, as in M1 |
| Rotate | each credential: what is replaced, what restarts, and the drain first |
| Live | `pytest -m live`, never in CI. The done-when run is the end-to-end test |

## Tasks

Each task is one PR, in this order; T6 to T9 come alongside B2 or after it.
Each brings its tests and its docs.

| # | Task | Size | Done when |
|---|---|---|---|
| T0 | Real-system checks (below), on throwaway resources | M | the answers are in spike-results.md, and D16 is decided |
| T1 | Foundations: the tracker model and the GitHub adapter as the App, the trailer, the store, the Brain's config and the applied spec; the clients' new calls and their fakes; the dependencies (D7) | M | the adapter reads a snapshot of `t2check` for real, as the App |
| T2 | The survey: `tick`, `release` and `janitor` modes, the checks first, caps, stalls and orphans, with the fixture snapshots | L | the fixture tests pass; the lanes and modes match protocol.md |
| T3 | Brain v1: the app, the REST API, the page, status and reasons, the loops; step 15 and doctor's Brain check; `aif status` and `list` | L | `t2check`'s Brain runs under launchd, its page loads, and `aif status` and `list` show it |
| T4 | The Factory MCP tools, dispatch, verdicts and chain kicks; doctor's `/mcp` check; the tester's no-deploy branch (D2), brought forward from T8 for the run | L | on the Linux host a tick dispatches a builder for a test item, filed and labelled, and its verdicts move the item |
| T5 | Notices and asks: the queue, the Inbox poll, `/answer` comments, deadlines, answering a pending ask; the merge and prod gates | M | a gate's notice and a worker's ask, each answered by button, comment and deadline, on the Linux host |
| B1 | The bootstrap slice, so that ai-factory can build itself: the tick and janitor surveys archive the automations' stopped runs; the prompt fixes from T4's and T5's runs; `leakcheck` in CI, its patterns from a secret; `AGENTS.md`; the adopt check; `strong` on Opus 5.5 | M | over an hour of ticks with a chain kick, at most one live run session at a time and the runner count flat; `leakcheck` required on `main`; the adopt test green |
| B2 | Self-hosted: a factory that builds ai-factory, on a private mirror of this repo, with an App and a factory repo of its own; claude-native for every role | M | its first items reach merged PRs on the mirror, and the mirror's `main` is pushed here after a look |
| T6 | Kill, drain and resume; the control issue's halt; `aif drain` and `resume`; `apply` drains before it restarts the host; retire's open work and its stop through the Brain | M | done-when item 5's steps hold on a test factory, and retire lists the Brain's open work |
| T7 | Credential checks, `aif apply --rotate` and `aif diagnose` | M | `--rotate databricks` and `tokens` work for real; a failed check shows `degraded` and clears |
| T8 | The catalog for the canary: the profile in the instructions, codex-native's tool names (T0), prompt fixes from T6's and T7's runs (B1 has T4's and T5's), `aif first-light` | M | a canary on a test factory reaches `released` |
| T9 | The done-when run, both factories, and the docs | M | the done-when list at the top holds; the docs match what was built |

**T0's checks.** On the throwaway Omnigent 0.24 server, with a factory host
on macOS and one in the Linux container.

| # | Check | If not |
|---|---|---|
| 1 | **The sandbox (Q18).** Bundles that declare a sandbox with `cwd_allow_hidden` for `.git`, `.github` and `.gitignore`, and the host's `runner.sandbox_grants` with the read and write paths a worker needs: on macOS (seatbelt) and Linux (bubblewrap, on a host where it starts). A worker's `git` commit and push, `gh pr create` and a Databricks CLI call under it; the factory's state and the App's key out of reach | `aif doctor` keeps warning; Q18 moves to M5 (D16) |
| 2 | **Per-role models.** Two roles with different models through the factory's `gateway` provider, with and without an allowlist | the provider lists the spec's models as its allowlist, or names none |
| 3 | **A worker over REST on 0.24.** `POST /v1/sessions` with a `git` block, `project_id`, labels and `host_id` on a factory host, and its first message; then archived with `delete_worktree` (S7c ran on 0.23) | `factory_dispatch` follows what 0.24 takes |
| 4 | **Asks and notices on 0.24.** A pending ask answered over REST, and an Inbox press read back with `GET /v1/inbox/items` (S2, S3 and S9 ran on 0.23) | the Brain applies answers to the item only, and the worker carries on from `factory_get` |
| 5 | **In a turn or waiting.** How a session in a turn differs from one waiting on an ask in 0.24's API: `pending_elicitations_count`, the session's own status, its items | drain treats every `running` session as in a turn, and says so |
| 6 | **MCP from a session.** A bundle's `factory` server reaching a Streamable HTTP server on `127.0.0.1` with the `mcp` token, from claude-native and codex-native, and its tools loaded by name | the Brain serves the older SSE transport |
| 7 | **Interrupts on 0.24.** A hard kill's order on a session with a child, as S5 found on 0.23 | the Brain sweeps until nothing runs |

The results are in
[spike-results.md](spike-results.md#m2-t0-the-sandbox-the-brains-calls-and-mcp-on-024).
macOS wasn't checked: turns can't run there, and the server refuses the
Databricks CLI's credential proxy under seatbelt.

## Decisions

Accepted on 2026-12-06; T0 decided D16. ADR decisions 1–24, M0's 1–8 and
M1's D1–D13 stand.

| # | Question | Proposal | Alternatives |
|---|---|---|---|
| D1 | How does M2 file the canary, with `aif init` in M3? | `aif first-light`: files the canary as the App, `ready` with `factory:priority` and `source:factory`, deduplicated by stack. `aif init`'s step 8 calls it in M3, and adds the kill and drain exercises | file it by hand with `gh` as a directing human (not the factory's identity; nothing to reuse in M3); a test script outside the package |
| D2 | What does the tester do with no environment? | A second branch in its prompt: run each changed project's tests at the head in its worktree, as `AGENTS.md` says, with nothing to deploy or tear down, and give the commands and their output in the verdict | a check of kind `ci` that the Brain passes when required CI is green (a new kind, and no agent judges it); skip test checks in M2 (then the test lane is first run in M4) |
| D3 | Which lanes and modes does M2 build? | `tick` with lanes 1 to 8, `release` and `janitor`. Every Factory MCP tool, `factory_propose` and `factory_ready` included, so the Plan chat's intake agent and factory-found work work too. The groom and daily lanes, the `intake` and `clarify` modes and triage notices are M4's: their automations stay paused, the Brain refuses to switch them on, and `proposed` items wait | the daily lane in M2 too (the docs role has no M2 user); only the tools the canary calls (then the tools change again in M4) |
| D4 | Whose labels does the survey trust? | An item joins the factory the first time the survey sees it with a state label added by the App or a directing human, by its issue events. After that the ledger knows it, and labels people change are read as they are (protocol principle 2). A directing human's `factory:ready` is M2's way in for issues people file | read every label as it is (anyone with triage rights could start a build); adopt issues in every survey, as the `clarify` mode will (then M2 has issues in `clarifying` that nothing moves) |
| D5 | What does `limits.budget` do in M2? | Nothing: the survey has no budget check. `plan` shows the budget as "later (M4)", as M1 showed M4's resources, and `aif status` and the page say "spend: not measured until M4". `max_cost_usd` on an automation still passes to Omnigent | refuse specs that set it (acme's would fail); a check on Omnigent's `/v1/usage` alone (Q6 isn't decided) |
| D6 | Which spec does the Brain run on? | The spec as last applied, which step 15 writes to `~/.config/ai-factory/<factory>/brain/spec.yaml`, read again on `POST /api/reload`. So a branch checked out in the factory repo doesn't change the running factory | the checkout's `factory.yaml`, as brain.md has it (changes under the Brain with the branch, as M1's D13 found for the venv) |
| D7 | How is the Brain built? | One process: uvicorn and FastAPI; the `mcp` SDK's Streamable HTTP at `/mcp`; SQLAlchemy Core on SQLite; M1's synchronous clients in worker threads, the store's writes behind one lock. FastAPI, uvicorn, `mcp` and SQLAlchemy become direct dependencies, in the ranges Omnigent 0.24 resolves | async clients (rewrites M1's); a hand-written MCP server (the SDK is already there); the ORM |
| D8 | Does the REST API need the `control` token in M2? | No. The Brain listens on `127.0.0.1`, and agents run as the Unix user that holds the token, so it would stop nothing. `/mcp` needs the `mcp` token, which keeps a stray caller from another user's process out | the token on mutating calls (the page then needs a way to hold it, for no gain on one Unix user) |
| D9 | How does the survey read GitHub? | REST as the App: one snapshot per survey of the open issues with a factory label, the open PRs, and each PR head's check runs and statuses, with conditional requests, which GitHub doesn't count against the rate limit when nothing changed | GraphQL (fewer calls, but a second client and fake); webhooks (the App's are off, and the Brain is on loopback) |
| D10 | How does the Brain know an item's PR? | The PR the builder names in `factory_transition`, recorded in the ledger, whose head branch is the item's and whose body closes the item. The survey checks both on each snapshot | search PRs for `Closes #n` (REST can't read closing references); the branch name alone |
| D11 | What do the commands do when the Brain is down? | `status`, `drain`, `resume` and `first-light` say it can't be reached and how to start it, and exit 1. `list` shows it `down`. `diagnose` reads the store and log. `retire --apply` falls back to M1's minimal drain | fall back to acting on Omnigent directly (two code paths that can disagree about the kill) |
| D12 | How does `apply` restart a host while work runs? | It drains through the Brain, waits up to 10 minutes, restarts the host and resumes. When the wait runs out, it resumes, leaves the host as it was, names the sessions still running and exits 1. The Brain's own restart needs no drain | interrupt what still runs, as retire does (loses a builder's step); restart at once, as in M1 |
| D13 | What can `--rotate` replace? | `databricks`: a new secret, checked, then the old one deleted; in `owner` mode a new login on the host. `github`: a new App key, which only a person can make in the App's settings, so `apply` opens that page and asks for the downloaded file, checks it mints, then says to delete the old key there. `tokens`: new `mcp` and `control` tokens, every agent uploaded again, and the Brain restarted. Each drains first when it restarts the host | `databricks` only (then a leaked key or token has no command) |
| D14 | What are the test factories? | `m2check` and `m2peer`, new, in a scratch GitHub organisation, `principal` mode, `agents.sandbox: none` (D16), the `databricks-app-fastapi` stack, a review check and a test check with no environment, no `release.environments`, `max_concurrent` of 1 per role. `m2check`'s prod gate is `approve` with a short deadline, so a notice is pressed; `m2peer`'s is `auto`. Brains on 6794 and 6795. `m2check` is retired with `--keep identities`, for M3 | reuse `t2check` (it is on the Mac, where turns fail); one factory and a stand-in for the second (item 6 then shows nothing) |
| D15 | Does M2 build `aif brain rebuild`? | No. M2 writes every signed comment's trailer, so rebuild can come later with nothing lost; until then a lost store loses claims, attempt counts and open escalations, and the next surveys see orphans | build it in M2 (one more large piece with no done-when item) |
| D16 | Which sandbox do the bundles declare? | None in M2, decided after T0. Under bubblewrap with egress rules, claude-native's hooks can't reach the host, so every turn fails closed. With the network open, the Databricks token cache and the `gh` login must be in reach. codex-native's commands run outside Omnigent's sandbox. So `agents.sandbox` keeps M1's values, the test factories use `none`, doctor keeps warning, and Q18 moves to M5 with managed sandboxes | `workspace`: bubblewrap with the network open, as a guard on writes only (the tokens are in reach); more T0 time on `OMNIGENT_BRIDGE_BIND_HOST` with the proxy (untested, and codex-native stays outside) |

## Risks

- **The prompts are untested.** The canary is their first real run, so T4 to
  T8 will change them. Each change is a re-render, and a re-upload by
  `apply`.
- **Inference can't run on this Mac.** Every task's real run that needs a
  turn runs on the Linux host ([above](#where-the-canary-runs)).
- **Memory.** Two factory hosts, two Brains and their sessions may need more
  than M1's container had. `max_concurrent` of 1 keeps the canaries to one
  worker each at a time, beside the foreman's tick.
- **Omnigent 0.24's API.** T0 ran asks, the Inbox and interrupts on 0.24,
  and the contract tests keep the fake in step.
- **False completions.** A worker reported a command done while it still ran
  in the background (T0). Prompts run tests in the foreground, and verdicts
  quote their output.
- **GitHub's rate limit.** An App's installation gets 5,000 requests an hour.
  A survey every 15 minutes with conditional requests stays far below it, but
  a factory with many open PRs costs one call per head for its checks.
- **Claude Code's 10-minute Bash cap.** The tester and the builder run tests
  in the foreground; a long suite must run in the background and be polled
  (S5). The canary's are short.
- **Loading MCP tools.** claude-native loads them on demand; if the Brain is
  slow to answer when a session starts, its first turn may not see them. The
  preamble's `ToolSearch` covers it, and T4 watches for it.
- **Each new host stays listed offline** after a retire, as in M1. Two more
  test factories add two.
- **The store is local SQLite.** Losing it loses claims and attempt counts
  until `rebuild` exists (D15).
- **Secrets.** As in M1: `aif` and the Brain never print a token or key,
  `aif diagnose` removes them, and the files that hold them are `0600`.
