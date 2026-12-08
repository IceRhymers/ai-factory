# Operations: running a factory 24/7

A factory is meant to run when nobody is watching. Agents that run around the
clock tend to stop for the same few reasons: a person's login expires, the
machine restarts and nothing brings the factory back, spend runs into a limit
set for one person, and when work stops nobody can tell why. This doc is how a
factory built by `aif` avoids each of those, and how one is retired. It
follows [ADR 0001](../adr/0001-ai-factory-initializer.md) decisions 19 to 21,
and 24.

## Where to run it

| Host | Good for | Notes |
|---|---|---|
| Your laptop | trying a factory, first light, developing `ai-factory` | It sleeps, and launchd user services stop when you log out. Run `aif drain` before you close the lid. On a work laptop whose organisation manages Claude Code's or Codex's config, inference can't run as the factory's principal, and runs as you (`owner` mode) only where the managed token helpers work under the factory's own `HOME`. `aif doctor` checks (below). |
| A small always-on VM, server or container | running a factory 24/7 | Linux with `systemd --user` and lingering on (`loginctl enable-linger <user>`), so services run without a login, or a container's own process manager. A few cores, memory for the sessions (below), and disk for `limits.host.max_worktrees` worktrees cover the default limits. |
| Databricks Apps (M5) | running without a machine to look after | One App per factory, holding its Brain on Lakebase and its factory host, against a self-managed Omnigent on Databricks Apps ([brain.md](brain.md#deployment)). |

Each factory is two processes, its Brain and its factory host, deployed
together. They and the Omnigent server they use each run under a service
manager, so they come back after a crash or a reboot:

| Process | Installed by |
|---|---|
| Omnigent server | you, or your platform team. Shared by every factory on it, and by your own sessions |
| The factory host: an `omnigent host` that starts only this factory's agent sessions, with the factory-only environment ([Isolation](#several-factories-on-one-omnigent)) | `aif apply` |
| The Brain (`aif brain serve`) | `aif apply` |

The factory host is a service of its own, not a child process of the Brain. A
host stops when its parent process does (spike S9), and every session stops
with it (spike S10d), so the Brain can restart, for example on an upgrade,
without ending the factory's sessions. `aif doctor` warns when the Omnigent
server isn't run by a service manager, and prints a unit file for it.

**Memory.** In spike S10d an idle factory host took about 350 MB, and each
running session about 300 MB more, mostly Omnigent's runner and bridge for the
session and the harness itself (Claude Code about 200–250 MB, Codex under
100 MB). Four sessions in a 2 GB container ran out of memory, and the kernel
killed the host and every session with it. Allow about 0.5 GB per session that
can run at once (the sum of `roles.*.max_concurrent` and the automations), plus
0.5 GB for the host. `aif doctor` adds that up across the machine's factories,
and warns when it's more than the machine's memory, or a container's limit.

An idle session keeps its memory for an hour. Then Omnigent stops its runner
and harness, and the session's next message relaunches it, resumed and in its
launch mode (spike S10d). `aif` leaves that timeout (`runner.idle_timeout_s`)
at its default. A worker waiting on your answer isn't idle; it holds its
memory for up to 24 hours. The tick and janitor surveys archive finished
workers, and every automation run that has stopped but the one surveying: a
session labelled `omnigent.scheduled_task_origin` with one of the factory's
task ids. Each lands in the ledger as `archive`, a run's with its `run_origin`.
Only a release run's worktree is deleted with it. Archiving stops the
session's runner and harness: over an hour of ticks with a chain kick, each
archived run's runner stopped, one live run session stayed (the newest), and
the runner count stayed flat once the workers finished. Nothing needs deleting.

**Sandbox.** Omnigent confines a session's harness only when its agent's
`os_env` declares a sandbox: seatbelt on macOS, bubblewrap on Linux. The
factory's bundles declare none. With `agents.sandbox: default` they have no
`os_env`, so every session can reach whatever the host's user can, and
`aif doctor` warns. On Linux such a session still needs `bwrap` on `PATH`, or
Omnigent starts no terminal (spike S10d), so there doctor fails without it.
With `none` the bundles render `os_env.sandbox.type: none`, for a container or
VM that is the boundary. In a default rootless container bubblewrap can't
start anyway (spike S10d).
Declaring a sandbox waits for M5 ([Q18](open-questions.md)): in Omnigent
0.24, a bubblewrap sandbox that keeps the factory's tokens out also cuts
claude-native's hooks off from the host, and codex-native runs its commands
outside it (M2's T0).

**Org-managed harness config.** Claude Code's managed settings
(`managed-settings.json`, its drop-ins in `managed-settings.d/`, and
`managed-mcp.json`), Codex's managed config and requirements
(`/etc/codex/managed_config.toml` and `requirements.toml`), and macOS managed
preferences for either win over everything Omnigent passes. Many organisations
use them to pin the model route to each employee's own login, and to turn
bypass mode off, so that claude-native agents run in `auto` whatever their role
says ([spike S10](spike-results.md#s10-factory-identities-in-a-session)). What
`aif doctor` does with them depends on whose login runs inference
([below](#whose-login-runs-inference)):

| `inference.identity` | Managed config that pins the route or turns bypass mode off | Other managed settings |
|---|---|---|
| `principal` | refused: every agent would run as the employee, not the factory. So is managed config that can't be read | listed as warnings |
| `owner` | a warning that lists what applies: the organisation's route and workspace, not the factory's, and `auto` instead of `bypassPermissions`. A failure when the route's token helper, run with the factory host's settings, gives no token | listed as warnings, since they reach every agent too: permission rules, hooks, plugins, commit and PR attribution, telemetry |

Once `apply` has made the factory host, `aif doctor` runs each pinned route's
token helper as the host's sessions would: Claude Code's `apiKeyHelper`, or
the `auth` command of Codex's managed `model_provider`, with `host.env`. It
never shows what the helper prints. Every spike before S10d ran on such a
laptop and passed in `owner` mode, but with the owner's own `HOME`. The
factory host has a `HOME` of its own (factory-only config, below), and there
the laptop's helpers gave no token: Codex's got `401` (spike S10c), and in M1
both exited 1, so no turn ran. So on such a laptop the factory runs no
inference in either mode. Use a VM, server or container without managed
config.

**On a VM, server or container.** Run `aif` on that machine, as the user the
factory host runs as: `apply` installs the host under that user's service
manager. Two kinds of step there load a page in your browser. The App's
manifest flow serves its page on the machine's loopback, on the port in the
URL `aif apply` prints, and a Databricks login's callback is on port 8020:
your own `databricks auth login` there, and in `owner` mode the factory
host's. Forward both ports to your machine, as with `ssh -L`, before the step.
A port a container publishes arrives on the container's own address, not on
its loopback, so in a container also forward each one from that address to
the loopback, as with `socat`
([spike-results.md](spike-results.md#m1-t10-principal-mode-on-a-linux-host)).
Leave the callback port alone while a login waits: a request to it ends the
login with "state mismatch".

**Factory-only config.** The factory's agents run on an Omnigent host of
their own, not the host your own sessions use. It starts with its own `HOME`
and its own Claude Code, Codex, `gh`, git and Databricks config
([Isolation](#several-factories-on-one-omnigent)). Its agents then don't load
your plugins, hooks, MCP servers, instructions or logins (spike S10b). Running
it as its own Unix user also keeps its shells out of your home directory, and
lets only that user read the factory's credentials ([Q14](open-questions.md)).
Each factory has its own factory host; factories on one machine may share
that user, or each have their own
([Several factories on one Omnigent](#several-factories-on-one-omnigent)).

Workers share the host in v1, one worktree each. Omnigent can also run each
worker in its own managed sandbox (Databricks Sandbox, a local microVM, a
Kubernetes pod, and others); that is open question Q15 and spike S12.

## Identity: the factory acts as itself

Setting a factory up runs as you. `aif init` and `aif apply` use your GitHub
login and your Databricks profile, because creating repos, an app and service
principals needs a person with the rights to do it. The running factory never
uses them: the Brain, every automation and every agent act as the factory's
own identities.

| System | Identity | What the host holds | Lifetime | Renewal |
|---|---|---|---|---|
| GitHub | a GitHub App (`identity.github.app`) installed on the factory repo and the monorepo | the App's private key | until revoked | none; `aif credential github` mints installation tokens, which last an hour |
| Databricks: inference and the dev target | a service principal (`identity.databricks`); in `owner` mode, inference runs as you ([below](#whose-login-runs-inference)) | an OAuth client secret in a CLI profile | up to two years; Databricks deletes a secret unused for 90 days | `aif apply --rotate databricks` before it expires; the SDK refreshes the hourly access tokens |
| Databricks: staging and prod | one service principal per environment | nothing: GitHub Actions signs in with workload identity federation ([Environments and data](#environments-and-data)) | one workflow run | none |
| Sources: Slack, Jira, Confluence, Glean, … | Unity Catalog connections behind external MCP services (`connections`) | nothing: the factory calls them with its Databricks token | set by the provider | `m2m`: the provider's machine credential, held by the connection; `u2m_shared`: the named person logs in again |
| Omnigent | the owner's Omnigent account, when login is on. Projects and the Inbox belong to one Omnigent user, so the factory's sessions must be the owner's for them to appear there | the owner's Omnigent token | set by Omnigent | `aif apply` |

What this buys:

- Nothing stops because a person's login expired or a person left. Handing the
  factory to someone else is a change to `trust.owner`, plus a fresh login for
  any `u2m_shared` connection.
- Authorship is clear. Commits, PRs and comments come from `<app>[bot]`, and
  the owner can approve the factory's PRs (GitHub doesn't let you approve a PR
  opened under your own login).
- Spend belongs to the service principal, so it is measured and limited on its
  own ([Spend](#spend)).
- What the factory can reach is exactly what its identities can reach. Agents
  run with full permissions (decision 8), so these grants are the real
  boundary. The App gets only the two repos. The principal gets the
  `workspace-consume` entitlement, `USE CONNECTION` on its connections, and the
  dev catalog and schemas its bundles deploy to. It never gets staging or prod.
  The AI Gateway needs that entitlement, but no grant per model (spike S10), so
  the principal can call any model the workspace serves; the gateway's rate
  limit and the [spend](#spend) checks bound its use.

How agents use them:

- **git**: the clone's config sets an empty `credential.helper`, which drops
  the helpers from any other git config, then names `aif credential git`. It
  also sets the App's bot as the commit author. Worktrees share that config.
  The host's own `GIT_CONFIG_GLOBAL` keeps your global hooks and helpers out.
- **`gh`**: a shim first on the factory host's `PATH` runs the real `gh` with
  a fresh token in `GH_TOKEN`. Each factory has its own shim, which names its
  factory, so factories that share a Unix user each get their own App's
  token. Claude Code and Omnigent's runners call `gh` too, and get
  the App. The shim passes `gh auth token` through unchanged, because the
  Omnigent host calls it every 60 s. Codex's login shell would put your own
  `gh` first again, so the factory's Codex config turns it off
  (`allow_login_shell = false`).
- **Databricks**: the profile `identity.databricks.profile`, in a factory-only
  file, `~/.config/ai-factory/<factory>/databrickscfg`. The host names it in
  `DATABRICKS_CONFIG_FILE` and lists that variable in
  `OMNIGENT_RUNNER_ENV_PASSTHROUGH`, without which Codex sessions don't get
  it. Omnigent removes `DATABRICKS_CONFIG_PROFILE` from sessions, so commands
  pass `--profile`; writing the profile as the file's `[DEFAULT]` too would
  make that optional (untested). The harness and the Databricks CLI refresh
  tokens themselves.
- **Inference**: the factory host's Omnigent config declares one provider of
  kind `gateway`, named after the factory, and every bundle names it
  (`auth: {type: provider, name: <factory>}`). It gives Claude Code the
  workspace's `/ai-gateway/anthropic` route and Codex its
  `/ai-gateway/codex/v1` route (`wire_api: responses`), each with the
  factory's model names and the same `auth_command`: Omnigent's own token
  helper, run with the Python of Omnigent's environment, with `--profile`,
  `--host`, and `DATABRICKS_CONFIG_FILE` set to the factory's file. Omnigent
  hands that command to Claude Code as its `apiKeyHelper` and to Codex as its
  provider's auth command, and both run it again for a fresh token. The
  profile is the factory's M2M profile, or your own in `owner` mode
  ([below](#whose-login-runs-inference)). Claude Code's tiers, `opus`,
  `sonnet`, `haiku` and `fable`, are each pinned to the first of the spec's
  models with the tier in its name, `inference.models` first; a tier none
  names stays unpinned. A provider of kind
  `databricks`, or a bundle's `auth: {type: databricks}`, gives claude-native
  no route on a factory `HOME` (spikes S10 and S10d). The factory's `HOME`
  holds no per-user gateway setup state for the workspace: Omnigent would use
  that state's login instead of the profile.
- **Sources**: each source MCP server in a bundle is a stdio entry that runs
  `aif mcp-bridge <connection>`. The bridge forwards to
  `https://<workspace>/ai-gateway/mcp-services/<catalog>.<schema>.<service>`
  with a fresh token for the principal. A bundle can't call the service
  directly, because Omnigent sends static MCP headers and the token lasts an
  hour ([spike S4](spike-results.md)).

Spike S10 showed the git, `gh` and Databricks CLI paths working past the
first token's hour
([spike S10](spike-results.md#s10-factory-identities-in-a-session)), and
S10d showed inference as the principal on both harnesses
([spike S10d](spike-results.md#s10d-inference-as-the-principal-on-a-clean-host)).
Sources are S11, before M4 ([open questions](open-questions.md#to-run)).

Where a provider has no machine credential, a connection can share one
person's login (`auth: u2m_shared`, with `owner` naming that person). It is the
one place a person's login stays in the loop, so the Brain page shows whose it
is, and the Brain checks it like every other credential.

Some steps need an admin once. Creating the GitHub App needs an owner of the
GitHub org (one click in the browser), and creating service principals and
connections needs a Databricks workspace admin. When you aren't one,
`aif apply` prints exactly what to ask them for, and waits.

### Whose login runs inference

`inference.identity` picks it, per factory ([Q17](open-questions.md)).
`aif init` asks, suggesting `owner` for trying a factory and `principal` for
one that runs 24/7. GitHub is the factory's App either way, so commits and PRs
are the bot's.

| | `principal` | `owner` |
|---|---|---|
| Inference runs as | the factory's service principal (OAuth M2M) | you: your own Databricks login (OAuth U2M), made once on the factory host |
| Stops when | the principal's secret expires or is deleted; the Brain warns ahead | your login on the host expires or is revoked, or you leave |
| Spend | the principal's own, measured and limited apart from yours ([Spend](#spend)) | yours, mixed with your own use; the budget uses Omnigent's live figure alone |
| Agents can reach on Databricks | what the principal is granted | everything you can reach: agents run with full permissions as the user that holds your login |
| Org-managed harness config on the host | refused | allowed, with a warning, unless its token helper gives the factory host no token ([Where to run it](#where-to-run-it)) |
| Shown in | spike S10d | spike S10d |

In `owner` mode `aif apply` runs `databricks auth login` for the factory host
([initializer.md](initializer.md#plan-and-apply), step 11), with the host's
`HOME` and the factory's own Databricks file, since the host can't see your
own profiles or their token cache. The login is the profile
`<factory>-owner`, which `identity.databricks.profile` can't be. `aif` runs it
without your `DATABRICKS_*` variables, so they can't send it to another
workspace or profile, and makes the file `0600` after. The login needs a
browser: on a remote host, forward its callback port, 8020, to your machine
([Where to run it](#where-to-run-it)). After that the login renews itself: in
spike S10d a running session went past its first token's hour, and its next
turn refreshed the token on the host.

A limitation: in `owner` mode your login's tokens are in a plaintext file.
From version 1.0 the Databricks CLI keeps them in the OS keyring by default,
and under the host's own `HOME` there is none to use. On macOS that `HOME`
has no default keychain: the login failed after the browser step, with
`store token: keyring set timed out`, and left its profile behind
([spike-results.md](spike-results.md#other-findings)). On Linux the keyring
is D-Bus's Secret Service, which a headless host doesn't run. So before the
login `aif apply` sets `auth_storage = plaintext` in the `[__settings__]`
section of the factory's Databricks file. The CLI then keeps the tokens in
`.databricks/token-cache.json` under the factory `HOME`, for the login and
for every later run with that file, the host's included. The file is
`0600`, under the `0700` factory `HOME`, but it holds a refresh token:
whoever can read your files can mint tokens as you until it is revoked.
Retiring the factory deletes it, unless it keeps your login (`--keep
identities`). A profile that a failed login left behind is signed in again
by the next `aif apply`. If macOS asks for a keychain while you sign in,
click Cancel, not Reset To Defaults, which would set your own login keychain
aside.

## Credential health

Every 10 minutes, and before an automation that depends on one runs, the Brain
checks each credential with the cheapest real call: an installation token from
GitHub, a token and an endpoint lookup from Databricks, `tools/list` on each
connection. A check retries a few times before it counts as failed: in a new
workspace, the principal's token request failed about half the time for the
first few minutes (spike S10). A failure stops only what depends on that
credential:

| Credential fails | Stops | Keeps running |
|---|---|---|
| GitHub App | every lane, since work state is on GitHub | the Brain and its page |
| The identity that runs inference: the factory's principal, or your login in `owner` mode | every agent, since there is no inference | the Brain and its page |
| A connection | the scout's sources that use it | everything else |
| A staging or prod sign-in (the deploy workflow fails to authenticate) | the release train | everything up to `integrated` |

On a failure the Brain:

1. sets the factory's status to `degraded`, naming the credential and the
   error ([Why did it stop?](#why-did-it-stop));
2. queues a credential notice with the link that fixes it (the connection's
   page in the workspace, the App's settings) and two buttons: "Fixed, check
   now" and "Turn off what depends on it". The default is to keep checking, and
   the notice closes itself once a check passes.

If the identity that runs inference is what failed, no agent can run, so no
one can post the notice. The Brain page and `aif status` still show it.

Known expiries are flagged before they arrive. The Brain reads the service
principal's secret expiry from Databricks, and a connection can declare
`expires_after` (many providers expire refresh tokens after 90 days), counted
from its last successful login. `identity.warn_before` ahead of either, the
Brain queues a notice. `aif doctor` lists every credential with its status and
expiry.

## Spend

Spend is the factory's agents' spend, across every role: in `principal` mode,
the factory's principals' spend. It is measured, and limited, in three layers:

| Layer | Source | Delay | Does |
|---|---|---|---|
| Live | Omnigent `/v1/usage` for the factory's sessions | none | the survey checks it on every call |
| Record | the principal's rows in `system.ai_gateway.usage`, priced per model | about half an hour (S10d) | the Brain reconciles hourly; the higher of the two figures counts |
| Backstop | an AI Gateway rate limit for the principal on each model endpoint (`budget.gateway_tokens_per_hour`) | none | Databricks refuses requests over the limit, whatever sent them |

At `budget.warn_at` the Brain queues one budget notice: "Raise today's budget
by half" or "Keep it" (the default). At 100% the survey holds every
dispatching lane until midnight in `factory.timezone`, and sessions in flight
finish; the notice then offers raising it or holding (the default).

`system.ai_gateway.usage` holds every AI Gateway request in the account, by
everyone, and is readable only by admins by default. Each row names its
requester: for a principal, its application ID. Agents hold the principal's
credentials, so the principal doesn't get the table. `aif apply` asks an admin
for a view of the principal's own rows in the factory's workspace, and
`SELECT` on that view for the principal. Without it the Brain uses the live
layer alone and says so on its page.

In `owner` mode the record and the backstop would count and limit your own use
too, so the Brain uses the live layer alone, `aif apply` sets no gateway limit,
and the Brain page says so. Each row also carries the harness's session ID,
which is the one Omnigent keeps for the session, so the record could later be
matched to the factory's own sessions in `owner` mode too. In spike S10d that
found every request but one small side request per codex-native session
([Q6](open-questions.md)).

Set the gateway limit well above a normal hour (the catalog's default is a
fifth of a day's budget in tokens), so it only catches runaways, such as an
agent that loops outside the survey's caps.

## Restarts

**Unplanned** (a crash, a reboot, a power cut). The services come back by
themselves. The Brain finishes or rolls back half-done dispatches from its
ledger ([brain.md](brain.md#failure-modes)). Automations keep their state in
Omnigent and fire at their next time; missed fires aren't replayed. A builder
whose session died is a stall, and after `stalls.grace` the resume lane starts
a fresh builder in the same worktree. Review and test claims whose sessions
died are released and dispatched again. Builders push after every commit, so a
resumed builder, even on another host, loses at most the step it was in.

A crash during `aif apply` loses nothing it wrote: each file is written beside
its target, synced, renamed over it, and the directory synced. Without the
syncs, a VM that stopped seconds after an apply once left `.aif/state.json` and
the Brain's applied spec empty. If the state is lost all the same, deleting it
is enough when the factory made nothing yet. Otherwise rebuild it from what the
providers hold, by name: the repos' ids, and the Omnigent agents, projects and
automations. Plan then shows only the agents' updates, and apply writes the
rest again.

When only the factory's Omnigent host goes down, Omnigent refuses work for it
and queues nothing, so the factory is `down` until the host is back. Its
sessions aren't lost: the next message relaunches each with its conversation,
in its worktree, and in its launch mode. On a host without managed settings, a
relaunched claude-native session came back in `bypassPermissions` (spike
S10d); where managed settings turn bypass mode off, it runs in `auto` from the
start (spike S13b).

**Planned** (OS updates, an Omnigent upgrade, moving hosts):

```
aif drain      # soft kill with reason "drain"; waits until no factory session is running
               # prints "safe to restart"
<restart>      # the factory resumes by itself
```

With several factories on the host, `aif drain --all` drains every one
([below](#several-factories-on-one-omnigent)). A drained factory resumes once
the Brain sees Omnigent go away and come back, or when the Brain itself
restarts; `aif resume` resumes it by hand. A worker
waiting on the owner doesn't hold up a drain. Its question survives a restart
of the Omnigent server (spike S9). It is lost only if the worker's host goes
down, and then the answer still reaches the item.

Restart Omnigent only through Omnigent: its service unit, the desktop app, or
`omnigent server stop` and `omnigent server --background`. Never signal the
server and run its command line again. Hosts started with
`omnigent host --server <url>`, which `aif` uses for factory hosts, find the
server by URL. But the host daemon that Omnigent starts for its own local
server finds the server through `~/.omnigent/local_server.pid`. A server
started any other way doesn't write that file, so the daemon won't reconnect,
and a running desktop app starts a second server on another port
([spike S9](spike-results.md#s9-long-waits)). On a host where the desktop app
runs, leave the server to the app rather than adding a service unit.

**Upgrading `ai-factory`**: `aif upgrade` opens a PR on the factory repo. Once
it is merged, `aif apply` drains the factory, restarts the Brain on the new
version, and resumes.

## Why did it stop?

The Brain always has one status and one reason. They head its page, and
`GET /api/status` and `aif status` return them. Every change is kept in the
Brain's status history, so "why did nothing happen last night?" has an answer.

| Status | Means | Example reason | What to do |
|---|---|---|---|
| `running` | lanes are dispatching | 2 building, 1 in review | nothing |
| `idle` | nothing to do | no ready items; the scout found nothing new; every goal's workstreams are full | add work, a goal or a scout source |
| `waiting` | the only work left needs the owner | 3 notices and 1 question open | answer in the Inbox |
| `held` | a limit stopped new work | budget spent until 00:00; 21 worktrees, limit 20; 12 GB free, minimum 20 | raise the limit, or wait |
| `degraded` | a credential or dependency failed, and what depends on it stopped | Slack connection: refresh token expired | follow the link in the reason |
| `down` | Omnigent, the factory's Omnigent host or GitHub can't be reached | Omnigent: connection refused; Omnigent host `build-01` offline | `aif doctor`; start `omnigent host` |
| `draining` | `aif drain` is waiting for sessions to finish | 2 sessions still running | wait |
| `killed` | a soft or hard kill is on | soft, from the control issue, 02:14 | resume |

When several are true, the first of these wins: `killed`, `draining`, `down`,
`degraded`, `held`, `waiting`, `running`, `idle`. An item that is stuck (a
spent attempt cap, an orphan) isn't a factory stop: it is an escalation on the
item, counted under "waiting on you". An automation switched off on the page
isn't one either, but the page lists switched-off automations next to the
status, so an idle tick is easy to spot.

When the reason isn't enough, `aif diagnose` writes one archive for a bug
report: the `aif doctor` output, the status history and ledger for the last
day (`--since` to change it), recent survey results, credential check results,
Omnigent's `/v1/info`, recent automation runs, factory session states, and the
Brain's log. Tokens and keys are removed; `--no-content` also drops item
titles and question text.

## Environments and data

Agents run with full permissions on the host, so anything the host can reach,
an agent can reach. That decides where each environment's credentials live:

| Environment | Deployed by | Signs in as | Credential on the host |
|---|---|---|---|
| dev (`stage: test`) | the tester, from its worktree | the factory's principal | yes |
| staging | the release agent, by running the monorepo's deploy workflow in the GitHub environment `staging` | the staging principal, through workload identity federation | none |
| prod | the same, in the GitHub environment `prod` | the prod principal | none |

With `deploy_from: actions`, the release agent runs the deploy workflow with
the environment and the release candidate's tag, and watches the run. Each
environment's federation policy names its subject, for example
`repo:acme/acme-monorepo:environment:prod`, so only that workflow in that
environment can sign in as the prod principal, and no Databricks secret for it
is stored anywhere. A GitHub environment's protection rules, such as required
reviewers, can enforce the prod gate a second time, outside the factory.
This is open question Q16. `deploy_from: host` with a `profile` remains
possible, and `aif doctor` warns when a prod profile is on the host.

**The factory keeps links, not content.** Discovery findings, the Brain's store
and the factory repo hold ids, states, links and the owner's questions, never
text copied from your sources. The Brain can therefore run somewhere with less
access than your product data, and losing its store loses no business data:
it is rebuilt from the tracker.

## Several factories on one Omnigent

One Omnigent server can run more than one factory: usually one, sometimes two
(two products, or a demo next to a real factory). Omnigent stays yours for
other work too, so a factory only ever touches what it created.

| | Shared | Each factory's own |
|---|---|---|
| Omnigent | the server, the owner's Inbox | its factory host (`omnigent.host`), agents `<factory>-<role>`, automations `<factory>:<key>`, four projects ([protocol.md](protocol.md#omnigent-projects)), session labels, Inbox topics `<factory>:<notice_id>` |
| Brain | | the process, its port, store, kill switch and status |
| GitHub | | the App, the factory repo, the monorepo |
| Databricks | the workspace; a connection, if both name the same service | service principals, the budget, the gateway limit |
| The machine | CPU, memory, disk, the free-disk minimum | the factory host's `HOME` and environment, the clone and its worktrees, `max_worktrees` |

- **A factory touches only its own sessions**: those running one of its own
  agents. Kills, drains, the survey's archiving, the janitor, the spend count
  and "waiting on you" use only those, never your other sessions or another
  factory's. Projects can't be used for this, because anyone can drag a
  session into another project.
- **Names are unique on the server.** `aif doctor` refuses a `factory.name`,
  `omnigent.project_prefix` or `omnigent.host` that another factory already
  uses, on this machine or on the server.
- **One Brain per factory.** Each factory repo pins its own `ai-factory`
  version, so two factories may run different versions. `aif init` gives each
  Brain the next free port from 6790, and each Brain's page links to the
  others on the host.
- **Commands pick a factory.** `aif` acts on the factory whose repo you are in,
  or the one named with `--factory`. `aif list` shows every factory on the host
  with its status. Before restarting the host or Omnigent, `aif drain --all`
  drains every factory; each resumes by itself afterwards.
- **The Inbox is shared.** Every notice's title starts with its factory's
  display name, and each factory's `escalation.max_open` counts only its own
  notices.
- **The machine is shared.** Set each factory's `max_concurrent` and
  `max_worktrees` with the others in mind; `aif doctor` shows the totals across
  factories, and the memory they need ([Where to run it](#where-to-run-it)).

**Isolation.** Factory sessions never run on the host your own sessions use,
because that host loads your own setup and logins
([spike S10](spike-results.md#s10-factory-identities-in-a-session)). They run
on their factory's own factory host, which its unit starts as
`omnigent host-service-entry --server <url>`, with the factory-only
environment that `aif apply` writes to
`~/.config/ai-factory/<factory>/host.env`. It also gives the host its own
config and data folders (`OMNIGENT_CONFIG_HOME`, `OMNIGENT_DATA_DIR`) and a
`TMPDIR` of the factory's own when the path is short enough for tmux:

| Setting | Keeps out |
|---|---|
| `HOME`, a factory directory | your dotfiles, your login shell's `PATH`, per-user gateway setup state |
| `CLAUDE_CONFIG_DIR` | your Claude Code plugins, hooks, MCP servers and instructions |
| `CODEX_HOME`, whose config sets `allow_login_shell = false` | your Codex plugins, MCP servers and skills, and your login shell's `PATH` |
| `GH_CONFIG_DIR` | your `gh` login |
| `GIT_CONFIG_GLOBAL` | your global git hooks and credential helpers |
| `DATABRICKS_CONFIG_FILE`, named in `OMNIGENT_RUNNER_ENV_PASSTHROUGH` | your Databricks profiles |
| `PATH`, starting with the `gh` shim | your own `gh` |

Each bundle also sets `skills: none`. The claude-native worker sessions the
Brain creates launch with `--strict-mcp-config`. A bundle can't add launch
args beyond the permission mode, so automation runs rely on the factory's
`CLAUDE_CONFIG_DIR` holding no MCP servers (not yet tested on its own).
Org-managed Claude Code and Codex config wins over all of this
([Where to run it](#where-to-run-it)).

**A factory host per factory** (decision 23, amended). Each factory's host is
deployed with its Brain, named in `omnigent.host`, and keeps its identity in
its own config folder, so the hosts don't clash. Its `HOME`, harness config
and Databricks file are its own, so no factory's profile sits in another's
file, and its host going down stops only that factory. Spike S13b ran two
factories with a host each on one server: their builders ran at the same
time, each on its own host, and stopping one host left the other factory
working. Omnigent 0.24 can't delete a connected host, so a host you retire
stays listed as offline.

Factories on one machine may share a Unix user. Each has its own credentials,
and nothing in the factory makes one act as another: the git credential
helper is set per clone, each factory's `gh` shim names its factory, and each
host's provider and each bundle's connections are the factory's own. But
agents run with full permissions, so one factory's agents *could* read another
factory's App key or secret when they share a Unix user. That is fine when one
person owns both, as in a demo. When the factories belong to different teams,
run each factory host as its own Unix user. `aif doctor` recommends this when
two factories that share a Unix user have different owners.

## Scaling

v1 runs each factory on one Omnigent host, its factory host. `roles.*.max_concurrent`, `limits.dispatch` and
`limits.host` size it; raise them as far as the host allows. Running workers
elsewhere is open question Q15: on Omnigent's managed sandboxes, each worker
gets its own short-lived machine with its own clone, which also isolates it
from the host. Spike S12 tries one worker in a local microVM and one in
Databricks Sandbox.

## Retiring a factory

Stopping a factory and retiring it are different. To stop one, use the kill
switch or `aif drain`. With no session running and its automations paused, it
costs nothing, and `aif resume` starts it again. Retiring removes what lets it
act. A stopped factory still holds live credentials: an App that can write to
two repos, and a principal's secret.

`aif retire` guides you through it
([initializer.md](initializer.md#retiring-a-factory)). Code lists what the
factory has, the Architect talks through what to finish, keep and delete, and
code carries out the plan you agree. The checklist below is what it covers,
in its order. It also works by hand, so a broken factory can still be retired.

| # | Step | Where | Who | Notes |
|---|---|---|---|---|
| 1 | Settle the work in flight, then stop | the tracker, the Brain | you | Items in review or testing, a release candidate waiting on a gate, open notices and questions: finish, hand over or drop each. Then a soft kill and `aif drain` |
| 2 | Uninstall the GitHub App | the App's installation | `aif`, with the App's own key; or an admin of the two repos | Ends every installation token at once. Its private key can't mint another |
| 3 | Delete the principals | the workspace, then the account | you, as the principal's manager, for its secret; a workspace admin; an account admin | Delete the factory principal's secret first, then remove each principal from the workspace: the factory's, and each staging and prod principal with its federation policy. Their grants and entitlements go with them. A deleted secret still mints tokens for up to a minute, and tokens already issued last their hour. Where the workspace shares its identities with the account, a principal removed from the workspace stays in the account, and only an account admin can delete it ([M1's T0](spike-results.md#2-the-principal-over-rest)) |
| 4 | Delete the connections | Unity Catalog | a workspace admin | Each connection and its external MCP service, unless another factory names the same one. A `u2m_shared` connection holds its owner's login, so tell them |
| 5 | Remove the usage grant and the gateway limits | the workspace | an admin | `principal` mode only: the view of the principal's rows in `system.ai_gateway.usage`, and the AI Gateway rate limit on each model endpoint |
| 6 | Remove the Omnigent side | Omnigent | you | Delete the automations, archive the sessions with `delete_worktree`, delete the agents (with `force=true`, [spike S13](spike-results.md#s13-omnigent-projects)), then the four projects. In that order: a project deleted first leaves its sessions showing nowhere. Move your own sessions and automations out of the projects first, for the same reason |
| 7 | Remove the services and files | the machine | you | Stop and remove the Brain's and the factory host's service units. Then delete `~/.config/ai-factory/<factory>/` (the App's key, the factory's Databricks file, the host's environment, the `aif list` registration), the factory `HOME` with its token cache, and the clone with its worktrees |
| 8 | Remove the factory's GitHub setup | each repo you keep | you | `factory:*` labels, the `ai-factory` rulesets, the deploy environments, the control issue |
| 9 | Keep, archive or delete the repos | GitHub | you | Kept by default: the monorepo is the work. Deleting needs the `delete_repo` scope on your `gh` login. An adopted monorepo is never deleted |
| 10 | Delete the GitHub App | the App's settings | an org owner, or an App manager | GitHub has no API for it |

Steps 2 to 5 come first because they are what the factory acts with. Once
they are done and its last tokens have expired, within the hour, nothing left
can act as the factory.

What stays:

- the factory's Omnigent host, listed as offline, since Omnigent 0.24 can't
  delete one;
- the GitHub App, until an org owner or App manager does step 10;
- the principals in the account, until an account admin deletes them, where
  the workspace shares its identities with the account. They have no secret
  and no access to the workspace;
- the issues, PRs, comments and commits the App's bot made, in the repos you
  keep;
- the spend record in `system.ai_gateway.usage`.

**Spinning down to spin up again.** To test `aif apply` from nothing, retire
a factory but keep its identities: skip steps 2 to 5 and 10, and in step 7
keep the App's key, the principal's profile and the factory host's config
folder. The next `aif apply` then reuses the App and the principals, so it
needs no org owner or admin. The host reconnects as the same host, as it does
after a restart, instead of leaving another one offline. M1 checks both.
`aif retire --list --write --keep identities` writes that plan. In `owner`
mode it keeps your login's token cache too, so the host needs no new login.
