# Operations: running a factory 24/7

A factory is meant to run when nobody is watching. Agents that run around the
clock tend to stop for the same few reasons: a person's login expires, the
machine restarts and nothing brings the factory back, spend runs into a limit
set for one person, and when work stops nobody can tell why. This doc is how a
factory built by `aif` avoids each of those. It follows
[ADR 0001](../adr/0001-ai-factory-initializer.md) decisions 19 to 21.

## Where to run it

| Host | Good for | Notes |
|---|---|---|
| Your laptop | trying a factory, first light, developing `ai-factory` | It sleeps, and launchd user services stop when you log out. Run `aif drain` before you close the lid. A work laptop whose organisation manages Claude Code's or Codex's config can't run the factory's agents as the factory (below). |
| A small always-on VM or server | running a factory 24/7 | Linux with `systemd --user` and lingering on (`loginctl enable-linger <user>`), so services run without a login. A few cores, and disk for `limits.host.max_worktrees` worktrees, cover the default limits. |
| Databricks Apps (M5) | running without a machine to look after | The Brain on Lakebase, and a self-managed Omnigent on Databricks Apps ([brain.md](brain.md#deployment)). |

Three processes make up a factory on its host. Each runs under the service
manager, so it comes back after a crash or a reboot:

| Process | Installed by |
|---|---|
| Omnigent server | you, or your platform team |
| Omnigent host (the process that starts agent sessions) | you, or your platform team, with the factory-only environment that `aif apply` writes ([Isolation](#several-factories-on-one-omnigent)) |
| The Brain (`aif brain serve`) | `aif apply` |

`aif doctor` warns when the Omnigent server or host isn't run by a service
manager, and prints a unit file for it.

**No org-managed harness config.** Claude Code's managed settings
(`managed-settings.json`) and Codex's managed config
(`/etc/codex/managed_config.toml`, or macOS managed preferences for
`com.openai.codex`) win over everything Omnigent passes. Many organisations use
them to pin the model route to each employee's own login. On such a host every
agent's inference runs as that employee, not as the factory
([spike S10](spike-results.md#s10-factory-identities-in-a-session)). Managed
Claude Code settings can also turn bypass mode off, and then claude-native
agents run in `auto` whatever their role says. `aif doctor` refuses a host
where either config pins the model route or bypass mode is off. It lists the
other managed settings it finds, such as hooks, plugins, permission rules,
attribution and telemetry, because they apply to every agent too. Run the
factory on a VM or server without managed config.

**Factory-only config.** The factory's agents run on an Omnigent host of
their own, not the host your own sessions use. It starts with its own `HOME`
and its own Claude Code, Codex, `gh`, git and Databricks config
([Isolation](#several-factories-on-one-omnigent)). Its agents then don't load
your plugins, hooks, MCP servers, instructions or logins (spike S10b). Running
it as its own Unix user also keeps its shells out of your home directory, and
lets only that user read the factory's credentials ([Q14](open-questions.md)).
Factories that share one host may share that user, or each have their own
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
| Databricks: inference and the dev target | a service principal (`identity.databricks`) | an OAuth client secret in a CLI profile | up to two years; Databricks deletes a secret unused for 90 days | `aif apply --rotate databricks` before it expires; the SDK refreshes the hourly access tokens |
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
  a fresh token in `GH_TOKEN`. It finds the factory from the clone's git
  config (`aif.factory`), so factories that share a Unix user each get their
  own App's token. Claude Code and Omnigent's runners call `gh` too, and get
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
- **Inference**: each harness is routed by a provider of kind `databricks` in
  the host's Omnigent config, with the factory's profile, which the bundles
  name. A bundle's `auth: {type: databricks}` alone gives claude-native no
  route (spike S10; S10d confirms the provider route). For an M2M profile,
  Omnigent mints tokens by running `python3 -m omnigent.inner.databricks_token`,
  so a `python3` that can import `omnigent` comes first on the host's `PATH`.
  The factory's `HOME` holds no per-user gateway setup state for the
  workspace: Omnigent would use that state's login instead of the profile.
- **Sources**: each source MCP server in a bundle is a stdio entry that runs
  `aif mcp-bridge <connection>`. The bridge forwards to
  `https://<workspace>/ai-gateway/mcp-services/<catalog>.<schema>.<service>`
  with a fresh token for the principal. A bundle can't call the service
  directly, because Omnigent sends static MCP headers and the token lasts an
  hour ([spike S4](spike-results.md)).

Spike S10 showed the git, `gh` and Databricks CLI paths working past the
first token's hour
([spike S10](spike-results.md#s10-factory-identities-in-a-session)).
Inference as the principal is spike S10d, before M2, and sources are S11,
before M4 ([open questions](open-questions.md#to-run)).

Where a provider has no machine credential, a connection can share one
person's login (`auth: u2m_shared`, with `owner` naming that person). It is the
one place a person's login stays in the loop, so the Brain page shows whose it
is, and the Brain checks it like every other credential.

Some steps need an admin once. Creating the GitHub App needs an owner of the
GitHub org (one click in the browser), and creating service principals and
connections needs a Databricks workspace admin. When you aren't one,
`aif apply` prints exactly what to ask them for, and waits.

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
| Factory service principal | every agent, since there is no inference | the Brain and its page |
| A connection | the scout's sources that use it | everything else |
| A staging or prod sign-in (the deploy workflow fails to authenticate) | the release train | everything up to `integrated` |

On a failure the Brain:

1. sets the factory's status to `degraded`, naming the credential and the
   error ([Why did it stop?](#why-did-it-stop));
2. queues a credential notice with the link that fixes it (the connection's
   page in the workspace, the App's settings) and two buttons: "Fixed, check
   now" and "Turn off what depends on it". The default is to keep checking, and
   the notice closes itself once a check passes.

If the factory's service principal is what failed, no agent can run, so no one
can post the notice. The Brain page and `aif status` still show it.

Known expiries are flagged before they arrive. The Brain reads the service
principal's secret expiry from Databricks, and a connection can declare
`expires_after` (many providers expire refresh tokens after 90 days), counted
from its last successful login. `identity.warn_before` ahead of either, the
Brain queues a notice. `aif doctor` lists every credential with its status and
expiry.

## Spend

Spend is the factory's principals' spend, across every role. It is measured,
and limited, in three layers:

| Layer | Source | Delay | Does |
|---|---|---|---|
| Live | Omnigent `/v1/usage` for the factory's sessions | none | the survey checks it on every call |
| Record | the principal's rows in `system.serving.endpoint_usage`, priced per model | about an hour | the Brain reconciles hourly; the higher of the two figures counts |
| Backstop | an AI Gateway rate limit for the principal on each model endpoint (`budget.gateway_tokens_per_hour`) | none | Databricks refuses requests over the limit, whatever sent them |

At `budget.warn_at` the Brain queues one budget notice: "Raise today's budget
by half" or "Keep it" (the default). At 100% the survey holds every
dispatching lane until midnight in `factory.timezone`, and sessions in flight
finish; the notice then offers raising it or holding (the default).

`system.serving.endpoint_usage` is readable only by account admins by default.
`aif apply` asks for `SELECT` on it for the factory's principal; without it
the Brain uses the live layer alone and says so on its page.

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

When only the factory's Omnigent host goes down, Omnigent refuses work for it
and queues nothing, so the factory is `down` until the host is back. Its
sessions aren't lost: the next message relaunches each with its conversation,
in its worktree. In spike S13b a relaunched claude-native session came back in
`auto` mode, which is why the Brain pins the launch mode of the sessions it
starts ([brain.md](brain.md#background-loops)). That host's managed Claude
Code settings had turned bypass mode off, which probably caused it; S10d
checks on a host without them.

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
| Omnigent | the server, the factory host (by default), the owner's Inbox | agents `<factory>-<role>`, automations `<factory>:<key>`, four projects ([protocol.md](protocol.md#omnigent-projects)), session labels, Inbox topics `<factory>:<notice_id>` |
| Brain | | the process, its port, store, kill switch and status |
| GitHub | | the App, the factory repo, the monorepo |
| Databricks | the workspace; a connection, if both name the same service | service principals, the budget, the gateway limit |
| Host | CPU, disk, the free-disk minimum | the clone and its worktrees, the env file, `max_worktrees` |

- **A factory touches only its own sessions**: those running one of its own
  agents. Kills, drains, the survey's archiving, the janitor, the spend count
  and "waiting on you" use only those, never your other sessions or another
  factory's. Projects can't be used for this, because anyone can drag a
  session into another project.
- **Names are unique on the server.** `aif doctor` refuses a `factory.name`
  or `omnigent.project_prefix` that another factory already uses.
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
- **The host is shared.** Set each factory's `max_concurrent` and
  `max_worktrees` with the others in mind; `aif doctor` shows the totals across
  factories.

**Isolation.** Factory sessions never run on the host your own sessions use,
because that host loads your own setup and logins
([spike S10](spike-results.md#s10-factory-identities-in-a-session)). They run
on a factory host, an `omnigent host --server <url>` started with its own
config and data folders (`OMNIGENT_CONFIG_HOME`, `OMNIGENT_DATA_DIR`) and the
factory-only environment that `aif apply` writes to
`~/.config/ai-factory/<factory>/host.env`:

| Setting | Keeps out |
|---|---|
| `HOME`, a factory directory | your dotfiles, your login shell's `PATH`, per-user gateway setup state |
| `CLAUDE_CONFIG_DIR` | your Claude Code plugins, hooks, MCP servers and instructions |
| `CODEX_HOME`, whose config sets `allow_login_shell = false` | your Codex plugins, MCP servers and skills, and your login shell's `PATH` |
| `GH_CONFIG_DIR` | your `gh` login |
| `GIT_CONFIG_GLOBAL` | your global git hooks and credential helpers |
| `DATABRICKS_CONFIG_FILE`, named in `OMNIGENT_RUNNER_ENV_PASSTHROUGH` | your Databricks profiles |
| `PATH`, starting with the `gh` shim and a `python3` that can import `omnigent` | your own `gh`, and a `python3` that can't mint the principal's tokens |

Each bundle also sets `skills: none`. The claude-native worker sessions the
Brain creates launch with `--strict-mcp-config`. A bundle can't add launch
args beyond the permission mode, so automation runs rely on the factory's
`CLAUDE_CONFIG_DIR` holding no MCP servers (not yet tested on its own).
Org-managed Claude Code and Codex config wins over all of this
([Where to run it](#where-to-run-it)).

By default the factories on a server share one factory host and its Unix user
(decision 23). They then share the first factory's environment, and
`aif apply` adds each later factory's profile to the Databricks file it names.
Each factory has its own credentials, and
nothing in the factory makes one act as another: the git credential helper is
set per clone, the `gh` shim reads the clone's factory, and each bundle names
its own Databricks provider and connections. But agents run with full
permissions, so one factory's agents *could* read another factory's App key or
secret. That is fine when one person owns both, as in a demo. When the
factories belong to different teams, run each as its own Unix user with its
own factory host against the same server, and name that host in
`omnigent.host`. Each host keeps its identity in its own config folder, so
the hosts don't clash. `aif doctor` recommends this when two factories that
share a Unix user have different owners. Spike S13b ran two factories with a
host each on one server: their builders ran at the same time, each on its own
host, and stopping one host left the other factory working. Omnigent 0.23
can't delete a connected host, so a host you retire stays listed as offline.

**Proposed, not yet decided: a factory host per factory.** Each factory would
run its own factory host, even under one Unix user, as S13b's second host did.
Its `HOME`, harness config and Databricks file would then be its own, no
factory's profile would sit in another's file, and its host going down would
stop only that factory. It costs one more process per factory, and changes
decision 23's default.

## Scaling

v1 runs on one Omnigent host. `roles.*.max_concurrent`, `limits.dispatch` and
`limits.host` size it; raise them as far as the host allows. Running workers
elsewhere is open question Q15: on Omnigent's managed sandboxes, each worker
gets its own short-lived machine with its own clone, which also isolates it
from the host. Spike S12 tries one worker in a local microVM and one in
Databricks Sandbox.
