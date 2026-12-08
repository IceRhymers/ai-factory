# Brain: the factory's control plane (v1)

The Brain is a small FastAPI server that ships in the `ai-factory` package and
runs from the factory repo (`aif brain serve`). It has three jobs:

1. **Switches**: turn each factory automation on or off, run one now, and stop
   the whole factory with a kill switch.
2. **Factory MCP**: the tools agents use to read and change work state
   ([protocol.md](protocol.md#factory-mcp-tools)), including the survey and
   worker dispatch.
3. **Status**: what the factory is doing and what is waiting on the owner.

Omnigent has no global pause ([ADR 0001](../adr/0001-ai-factory-initializer.md)),
so the kill switch has to live here.

Each factory has its own Brain and its own Omnigent host, the factory host, even
when several share one Omnigent server.
**Factory sessions**, throughout, are the sessions running one of the
factory's own agents (`<factory>-<role>`). The Brain never acts on any other
session: not the owner's other work, and not another factory's
([operations.md](operations.md#several-factories-on-one-omnigent)).

## Scope

| In v1 | Not in v1 |
|---|---|
| One page: kill switch, automation switches, status, recent activity | Issue board, priority queue editing, charts |
| REST API for the page and for `aif` | One view across several factories; each Brain's page links to the others on the host |
| Factory MCP endpoint | Notifications other than the Omnigent Inbox |
| SQLite store | Lakebase (a URL change later) |
| Local only, `127.0.0.1` | Databricks App hosting, real user auth |

## The page

```
┌ Acme AI Factory ────────────────────────────── degraded ┐
│ Jira connection: refresh token expired → reconnect      │
│ [ Soft kill ]  [ Hard kill ]  [ Drain ]                 │
│                                                         │
│ Automations        schedule        last run    state    │
│  tick              every 15 min    10:45 ok    [on ] ▶  │
│  intake            every 4 h       08:00 ok    [on ] ▶  │
│  clarify           hourly          10:00 ok    [off] ▶  │
│  release           daily 10:00     10:00 ok    [on ] ▶  │
│  janitor           daily 03:00     03:00 ok    [on ] ▶  │
│                                                         │
│ Items: ready 4 · building 2 · in-review 1 · blocked 1   │
│ Waiting on you: 3 notices · 1 question                  │
│ Spend today: $61 of $150                                │
│ Credentials: github ok · databricks ok (2028-11-30)     │
│   slack ok · jira expired (alice) · glean ok (alice)    │
│ Recent: 10:46 dispatch #42 builder · 10:31 verdict …    │
│ Projects: Plan · Build · Review · Operations            │
│ Other factories here: demo (:6791) · running            │
└─────────────────────────────────────────────────────────┘
```

Server-rendered HTML with a little JavaScript; no build step. The header shows
the factory's one status and its reason
([operations.md](operations.md#why-did-it-stop)). "Waiting on you" counts open
notices from the store, and pending questions (`pending_elicitations_count`)
across factory sessions, which covers worker asks and the clarifier.
Credentials show their expiry when known, and whose login a `u2m_shared`
connection uses. "Projects" links to the factory's four Omnigent projects
([protocol.md](protocol.md#omnigent-projects)). "Other factories here" lists
the other factories on the host, from `aif list`, each linking to its own
Brain.

## Kill switch

| Action | Steps, in order |
|---|---|
| **Soft kill** | 1. Record `killed = soft` (from this moment the survey returns `go: false`, dispatches, claims and proposals fail, chain kicks stop). 2. Snapshot every factory automation's state. 3. Pause every factory automation. Running sessions finish their current step and can still transition, verdict and escalate, so state stays consistent. |
| **Hard kill** | Soft kill, then interrupt every running factory session. An interrupt doesn't reach child sessions, and an interrupted child wakes its parent for a new turn, so the Brain walks each session's children and interrupts leaves first, then sweeps once more for anything still running. All MCP calls except `factory_get` fail. Items keep their states and claims; after resume, stall detection hands interrupted work to fresh sessions. |
| **Drain** | Soft kill with reason `drain`, then wait until no factory session is running (sessions waiting on the owner don't count), record `resume_on_start`, and report "safe to restart". The Brain resumes a drained factory by itself when it sees Omnigent go away and come back, or when the Brain restarts. Used by `aif drain` and by `aif apply` on a version change ([operations.md](operations.md#restarts)). |
| **Resume** | Clear `killed`, restore each automation to its snapshot state, kick the tick once. Escalation deadlines that passed while killed are applied by the first survey. |

Details:

- The flag is set first, so a tick that fires while automations are being
  paused still does nothing.
- If Omnigent can't be reached, the flag still stops all dispatch, and the
  page shows which automations didn't pause, with a retry.
- Switching an automation while killed changes its snapshot, not its live
  state. "Run now" is refused while killed.
- `aif apply` during a kill leaves automations paused and updates the
  snapshot.
- **Remote soft kill**: with `brain.control_issue: true`, labelling the pinned
  control issue `factory:halt` (from GitHub mobile, say) makes the next survey
  perform a soft kill. Removing the label resumes only a kill the label
  started. Detection waits for the next scheduled survey, at most one tick
  interval.

## REST API

The page and `aif` use these. Mutating calls need the `control` token once
auth is on.

| Method and path | Body | Returns |
|---|---|---|
| `GET /api/status` | | factory name, `status` and `reason` ([operations.md](operations.md#why-did-it-stop)), `killed` (`null`, `soft`, `hard`) with reason and time, automations, item counts per state, waiting-on-you counts, spend today, the last survey per mode |
| `GET /api/status/history` | `?since=` | status changes with their reasons |
| `GET /api/credentials` | | each credential: kind, status, last check, error, expiry, owner |
| `POST /api/credentials/{key}/check` | | runs the check now |
| `POST /api/drain` | `{timeout}` | the new status; `draining` until sessions finish |
| `GET /api/automations` | | key, Omnigent task id, schedule, state, last run, next run |
| `PUT /api/automations/{key}/state` | `{state: active \| paused}` | the automation (or its snapshot while killed) |
| `POST /api/automations/{key}/run` | | `202`; `409` while killed |
| `POST /api/kill` | `{mode: soft \| hard, reason}` | the new status |
| `POST /api/resume` | | the new status |
| `POST /api/reload` | | re-reads the spec as `aif apply` last applied it (called by `apply`) |
| `GET /healthz` | | `200` when the store, Omnigent and the tracker are reachable |
| `/mcp` | MCP over Streamable HTTP | the Factory MCP tools; needs the `mcp` token |

## Omnigent endpoints the Brain uses

All of these were exercised against Omnigent 0.23 in the
[spikes](spike-results.md), and against 0.24 in
[M2's T0](spike-results.md#m2-t0-the-sandbox-the-brains-calls-and-mcp-on-024).
`clients/omnigent.py` makes them, and the fake Omnigent answers them as 0.24
does. An unknown session or task gives `404` with `{"error": {"code":
"not_found", …}}`.

| Endpoint | For |
|---|---|
| `GET /v1/info` | health; checks `automations_enabled`, `inbox_items_available` and `archive_worktree_cleanup` |
| `GET /v1/scheduled-tasks` | find factory automations by name `<factory>:<key>` |
| `PATCH /v1/scheduled-tasks/{id}` `{state}` | switches, kill, resume |
| `POST /v1/scheduled-tasks/{id}/run` | run now, chain kicks |
| `GET /v1/scheduled-tasks/{id}/runs` | last run and its outcome |
| `GET /v1/projects` | find the factory's four projects by name, for filing workers |
| `POST /v1/sessions` `{agent_id, title, host_id, workspace, git, project_id, labels}` | create a worker session in its own worktree, filed in its phase's project (`factory_dispatch`) |
| `POST /v1/sessions/{id}/events` `{"type": "message", "data": {"role": "user", "content": [{"type": "input_text", "text": …}]}}` | a worker's first message; answers `202` |
| `POST /v1/sessions/{id}/events` `{"type": "interrupt", "data": {}}` | hard kill |
| `GET /v1/sessions?agent_name=<factory>-<role>&kind=any`, `GET /v1/sessions/{id}`, `GET /v1/sessions/{id}/child_sessions?descendants=true` | find the factory's own sessions (labels can't be filtered on, and `kind=any` adds children); verify MCP callers; find stalls; find pending questions (`pending_elicitations_count` listed, `pending_elicitations` read alone) and background work (`background_work_running` listed, `background_task_count` read alone); walk session trees for the hard kill |
| `POST /v1/sessions/{id}/elicitations/{eid}/resolve` `{"action": "accept", "content": {"<question>": "<label>"}}` | answer a worker's pending ask when the answer came by comment or deadline |
| `PATCH /v1/sessions/{id}` `{"archived": true, "delete_worktree": true}` | archive finished workers and remove their worktrees (the branch is kept) |
| `GET /v1/hosts` | whether the factory's host is online (`status`), for the survey and before a dispatch |
| `GET /v1/inbox/items` | which notice buttons were pressed, by `resolution_action`, the button's index; notices are matched by `topic`, which Omnigent stores lowercased, with each run of spaces or `_` as one `-` |
| `PATCH /v1/inbox/items/{id}` `{"resolution": "action_taken", "resolution_action": i}` | close a notice answered by comment or deadline, with the chosen option's button; `{"resolution": "already_done"}` when it has none |
| `GET /v1/hosts/{id}/worktrees?path=<clone>` | count worktrees for the host limits |
| `GET /v1/agents` | map agent ids to roles |
| `GET /v1/usage` | live spend for the budget (not yet exercised; Q6) |

Outside Omnigent, the Brain calls GitHub as the factory's App, and Databricks
as its service principal: credential checks, and in `principal` mode an hourly
query of the principal's rows in `system.ai_gateway.usage`, through a view of
its own rows, for the budget. In `owner` mode it also checks that your login on the factory host
still mints a token
([operations.md](operations.md#whose-login-runs-inference)).

## GitHub calls the Brain makes

As the factory's App, with an installation token for the two repos, so what it
writes is by `<app>[bot]`. `clients/github.py` makes them, and
`runtime/tracker/github.py` is the adapter the survey and tools use. The lists
a survey reads are conditional: each page's ETag is kept, and a page that
hasn't changed answers `304`, which GitHub doesn't count against the rate
limit (m2-plan.md, D9).

| Call | For |
|---|---|
| `GET /repos/{tracker}/issues?state=open&sort=created&direction=asc` | the snapshot's items: the open issues with a state label or a modifier, and the control issue, found by its marker. Conditional |
| `GET /repos/{monorepo}/pulls?state=open&sort=created&direction=asc` | the snapshot's PRs: branch, head SHA, base, body and the items it closes (`Closes #n`, or `owner/repo#n` when the tracker is another repo). Conditional |
| `GET /repos/{monorepo}/commits/{sha}/check-runs`, `…/status` | each PR head's checks: a check run's conclusion, and each status context's latest state. Conditional |
| `GET /repos/{tracker}/issues/{n}/events` | who added an item's state label, so an unknown item joins only when the App or a directing human labelled it (m2-plan.md, D4). Conditional |
| `GET /repos/{tracker}/issues/{n}`, then `PATCH` it `{labels}` | a state or role swap: the issue read fresh, then the whole label list in one call, so it never has two state labels |
| `POST …/issues/{n}/labels`, `DELETE …/issues/{n}/labels/{name}` | the modifiers |
| `GET` and `POST /repos/{tracker}/issues/{n}/comments` | signed comments and their trailers; only the bot's comments count. The survey also reads `/answer` comments from directing humans (`since` the oldest open question), only on items with an open question whose issue changed |
| `GET /repos/{monorepo}/pulls/{n}`, `PUT …/pulls/{n}/merge` `{sha, merge_method}` | the merge lane: `409` when the head moved, `405` when it can't merge |
| `GET /repos/{monorepo}/git/ref/tags/{tag}`, `POST …/git/refs`; `GET …/releases/tags/{tag}`, `POST …/releases` | the release train's tag and release, each made once |

The Brain can't post Inbox items itself: Omnigent accepts posts only from agent
sessions with the `user_inbox` tool group. That is why the survey hands notices
to the foreman to post.

The Omnigent Python SDK has no scheduled-task methods, so the Brain uses a
thin REST client (`ai_factory.omnigent`) for everything.

## Background loops

| Loop | Every | Does |
|---|---|---|
| Inbox poll | about 60 s | reads `GET /v1/inbox/items` (bounded by `created_after`) and matches the factory's notices by `topic`, preferring a pressed post; records when each notice was posted, which starts its deadline; applies pressed buttons (while killed it only records them, and the first survey after resume applies them); closes the Inbox item of a notice answered by comment or deadline |
| Chain kick retry | 2 min after a skipped kick | one retry ([protocol.md](protocol.md#automations)) |
| Credential checks | 10 min, and before an automation that needs one | one cheap call per credential; a failure sets `degraded` and queues a credential notice; a pass closes it ([operations.md](operations.md#credential-health)) |
| Spend reconcile | hourly, in `principal` mode | reads the principal's usage from Databricks; the higher of it and Omnigent's figure counts |
| Drain watch | 30 s while draining | reports "safe to restart" once no factory session is running |
| Status | 60 s | reads the store, Omnigent, the factory host and the tracker; sets the status and its reason, and records each change in `status_history` |

Expired defaults and `/answer` comments are applied by the next survey, not by
a loop.

## Store

The store holds operational state only. Work state stays in the tracker.

| Table | Holds |
|---|---|
| `kill` | one row: mode, reason, source (page, control issue, drain), time, `resume_on_start` |
| `status_history` | time, status, reason |
| `credentials` | key, kind, last check, status, error, expiry, owner, last successful login |
| `spend` | day, live figure, recorded figure, warned, held |
| `automation_snapshot` | key, task id, state at kill time |
| `ledger` | every survey, join, dispatch, claim, unclaim, transition, verdict, move, escalation, notice, answer, applied default, proposal, ready, archive, repair and kick, with item, role, session, claim, SHA, from and to |
| `actions` | action id, survey, lane, item, role, the state and head SHA it expects, the check it runs (in the review and test lanes), the session it was dispatched to |
| `claims` | claim id, item, lane, role, session, claimed, released |
| `escalations` | id, item, question, options, default, deadline (empty until a `notice` route's post is seen), previous state, route (`ask` or `notice`), asking session, status, answer, answered by (`ask:<session>`, `inbox`, `comment:<login>` or `default`) |
| `notices` | id, kind (`escalation`, `gate`, `triage`, `credential`, `budget`), item, escalation, topic, Inbox item id, queued, posted, resolved, chosen option, options, default, wait, deadline, gate, head SHA (merge gate), items (prod gate), the notice a reminder follows, a press's note until it is applied |

On start, the Brain makes the tables and the columns that aren't there yet, so
a newer Brain opens an older store.

An action is valid for the survey that returned it; `factory_dispatch` refuses
it with `stale_action` once the item has moved or its head changed.

Every ledger write that touches an item also posts a signed comment with a
machine-readable trailer (`<!-- factory: {...} -->`). The trailer's JSON has
`v`, `factory` and `event`, then the ledger row's fields, with `--` written
`-\u002d` so no value ends the HTML comment. Only the App's bot's comments
count, and a comment's last trailer is the one read (`runtime/trailer.py`). If the store is lost,
`aif brain rebuild` reconstructs claims, attempt counts and open escalations
from those comments, and open notices from the Inbox by topic.

## Credentials

| Credential | Used by | Scope |
|---|---|---|
| `control` token | the page, `aif` | switches, kill, resume, reload |
| `mcp` token | agents, through their bundle's MCP config (by env var) | `/mcp` only, so an agent can't kill or resume the factory. `aif apply` writes it into each bundle before the upload, so the token sits in Omnigent's copy of each bundle; rotating it means `aif apply` re-adds the agents. |
| Omnigent token | Brain → Omnigent | only when Omnigent login is on. It is the owner's, because projects and the Inbox belong to one Omnigent user |
| GitHub App private key | Brain and agents → GitHub | the factory's App, installed on the factory repo and the monorepo only. `aif credential github` mints installation tokens (one hour) and caches them until five minutes before expiry; git gets them through a credential helper and `gh` through a shim ([operations.md](operations.md#identity-the-factory-acts-as-itself)) |
| Service principal OAuth secret | Brain and agents → Databricks | the factory's principal: its model endpoints (in `principal` mode), its connections, the dev target. The Brain reads the secret's expiry and warns `identity.warn_before` ahead |
| Your Databricks login on the factory host (`owner` mode only) | agents → the AI Gateway | inference. Agents could use it for anything you can reach, since they run as the user that holds it ([operations.md](operations.md#whose-login-runs-inference)). It refreshes itself; the Brain can't read when it expires, so it only checks it every 10 minutes |

The private key sits with the other tokens in
`~/.config/ai-factory/<factory>/env`, and the OAuth secret in the factory's
profile in `~/.config/ai-factory/<factory>/databrickscfg`, a file of its own
that the factory host names in `DATABRICKS_CONFIG_FILE`, not in
`~/.databrickscfg`. In `owner` mode your login is another profile in that file,
and its tokens are in a plaintext file under the factory `HOME`, not the OS
keyring ([operations.md](operations.md#whose-login-runs-inference)).
All are readable only by the factory's Unix user. No person's GitHub login is
used once the factory runs, nor, in `principal` mode, any person's Databricks
login; the factory host's own config keeps the owner's own setup out
([operations.md](operations.md#several-factories-on-one-omnigent)).

In v1 the Brain binds to `127.0.0.1` and the `control` token is optional.

## Failure modes

| Failure | Effect | Recovery |
|---|---|---|
| Brain down | Surveys fail, so ticks dispatch nothing; workers can't transition. | Restart; work state is in the tracker. The service unit restarts it. |
| Omnigent down | No ticks; switches fail and say so. | Nothing to do; Omnigent doesn't replay missed runs, and the survey is safe to re-run. |
| GitHub down or rate-limited | Surveys return `go: false` with the reason. | Next tick. |
| Store lost | Claims, attempt counts and escalations gone. | `aif brain rebuild` from signed comments. |
| Brain restarts mid-dispatch | Claim written but label not swapped, or a session created but not bound. | Dispatches are written ledger-first: the claim is the lock. On start the Brain rolls back each claim with no session, archiving the session it may have made, which it finds by its `aif.claim` label, and restoring the labels. |
| The foreman doesn't post a notice | The question doesn't reach the owner. | The survey returns the notice again until the Brain sees it in the Inbox. |
| A worker's ask is lost (its host went down, or 24 h passed). A restart of the Omnigent server alone keeps it ([spike S9](spike-results.md#s9-long-waits)) | The ask is gone from the session's `pending_elicitations`, so the answer has nowhere to go. | The Brain still applies the answer to the item, and the item continues through its normal lane. |
| Kill during a tick | The tick's next MCP call fails with `killed`; it ends its turn. | Resume. |
| A credential fails | What depends on it stops; the status is `degraded`. | The credential notice links to the fix; the next passing check clears it ([operations.md](operations.md#credential-health)). |
| The identity that runs inference fails: the principal, or your login in `owner` mode | No agent can run, so no notice can be posted. | The page and `aif status` show it. `aif apply --rotate databricks` replaces the principal's secret, or in `owner` mode logs you in on the factory host again. |
| The machine reboots | Everything stops at once. | The services restart; dispatches are reconciled, stalled builders resumed ([operations.md](operations.md#restarts)). |
| Only the factory host is down | Omnigent refuses messages (`503 runner_unavailable`) and new sessions (`400`) for that host, and queues nothing. Other factories, each on its own host, carry on. A Brain restart doesn't cause this: the host is a service of its own. | The survey returns `go: false` and the status is `down` until `GET /v1/hosts` shows the host online. A dispatch that got the `400` is rolled back like any failed one. Once the host is back, a message relaunches a session with its conversation, in its worktree ([spike S13b](spike-results.md#s13b-a-second-host-and-the-plan-chat)). |

## Deployment

**v1, local.** A factory is deployed as two user services (launchd on macOS,
`systemd --user` on Linux), both installed by `aif apply` and named after the
factory: its factory host, `ai-factory-<factory>-host`, and its Brain,
`ai-factory-<factory>`, which runs `aif brain serve` in the factory repo
checkout, listening on `brain.listen`. They are separate services, not parent
and child: a host stops with its parent process, and its sessions stop with it
([operations.md](operations.md#where-to-run-it)), so the Brain can restart
without ending the factory's work. Bundles reach the Brain at
`http://<brain.listen>/mcp`. Each factory on the machine has its own pair;
`aif init` gives each Brain the next free port from 6790. For a factory that
runs 24/7, the machine is always on, not a laptop. SQLite is enough there,
because the store can be rebuilt from the tracker.

**Later, a Databricks App per factory.** One App holds a factory's Brain and its
factory host, run as two processes under the App's own process manager; a
second factory is a second App against the same Omnigent. `brain/deploy/` gets
an `app.yaml` and a `databricks.yml`; the store moves to Lakebase Postgres
(`brain.store` becomes a Postgres URL); the page uses the App's OAuth and
checks the user's email against `trust.directing_humans`; agents reach `/mcp`
at the App URL with a service principal token. The bundles render
`os_env.sandbox.type: none`, because the App's container is the boundary
([Q18](open-questions.md)), and the App's size bounds how many sessions can run
at once ([operations.md](operations.md#where-to-run-it)). Omnigent moves to a
self-managed deployment on Databricks Apps, which keeps automations. Dispatch
doesn't change, because Omnigent creates worktrees on the factory host and the
Brain only calls its REST API; worktree counts also come from Omnigent. The
disk check stays with the Brain, which shares the App with the host.
