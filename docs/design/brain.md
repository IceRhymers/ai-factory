# Brain: the factory's control plane (v1)

The Brain is a small FastAPI server that ships in the `ai-factory` package and
runs from the factory repo (`aif brain serve`). It has three jobs:

1. **Switches**: turn each factory automation on or off, run one now, and stop
   the whole factory with a kill switch.
2. **Factory MCP**: the tools agents use to read and change work state
   ([protocol.md](protocol.md#factory-mcp-tools)), including the survey.
3. **Status**: what the factory is doing and what is waiting on the owner.

Omnigent has no global pause ([ADR 0001](../adr/0001-ai-factory-initializer.md)),
so the kill switch has to live here.

## Scope

| In v1 | Not in v1 |
|---|---|
| One page: kill switch, automation switches, status, recent activity | Issue board, priority queue editing, charts |
| REST API for the page and for `aif` | Multi-factory view |
| Factory MCP endpoint | Notifications other than the Omnigent Inbox |
| SQLite store | Lakebase (a URL change later) |
| Local only, `127.0.0.1` | Databricks App hosting, real user auth |

## The page

```
┌ Acme AI Factory ─────────────────────────────── running ┐
│ [ Soft kill ]  [ Hard kill ]                            │
│                                                         │
│ Automations        schedule        last run    state    │
│  tick              every 15 min    10:45 ok    [on ] ▶  │
│  intake            every 4 h       08:00 ok    [on ] ▶  │
│  clarify           hourly          10:00 ok    [off] ▶  │
│  release           daily 10:00     10:00 ok    [on ] ▶  │
│  janitor           daily 03:00     03:00 ok    [on ] ▶  │
│                                                         │
│ Items: ready 4 · building 2 · in-review 1 · blocked 1   │
│ Waiting on you: 2 escalations · 1 clarification         │
│ Recent: 10:46 claim #42 builder · 10:31 verdict #57 …   │
└─────────────────────────────────────────────────────────┘
```

Server-rendered HTML with a little JavaScript; no build step. "Waiting on you"
counts open escalations from the store and `pending_elicitations_count` across
factory sessions.

## Kill switch

| Action | Steps, in order |
|---|---|
| **Soft kill** | 1. Record `killed = soft` (from this moment the survey returns `go: false`, claims and proposals fail, chain kicks stop). 2. Snapshot every factory automation's state. 3. Pause every factory automation. Running sessions finish their current step and can still transition, verdict and escalate, so state stays consistent. |
| **Hard kill** | Soft kill, then interrupt every running factory session (spike S5). All MCP calls except `factory_get` fail. Items keep their states and claims; after resume, stall detection hands interrupted work to fresh sessions. |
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
| `GET /api/status` | | factory name, `killed` (`null`, `soft`, `hard`) with reason and time, automations, item counts per state, waiting-on-you counts, the last survey per mode |
| `GET /api/automations` | | key, Omnigent task id, schedule, state, last run, next run |
| `PUT /api/automations/{key}/state` | `{state: active \| paused}` | the automation (or its snapshot while killed) |
| `POST /api/automations/{key}/run` | | `202`; `409` while killed |
| `POST /api/kill` | `{mode: soft \| hard, reason}` | the new status |
| `POST /api/resume` | | the new status |
| `POST /api/reload` | | re-reads `factory.yaml` (called by `aif apply`) |
| `GET /healthz` | | `200` when the store, Omnigent and the tracker are reachable |
| `/mcp` | MCP over Streamable HTTP | the Factory MCP tools; needs the `mcp` token |

## Omnigent endpoints the Brain uses

| Endpoint | For |
|---|---|
| `GET /v1/info` | health; checks automations and Inbox are enabled |
| `GET /v1/scheduled-tasks` | find factory automations by name `<factory>:<key>` |
| `PATCH /v1/scheduled-tasks/{id}` `{state}` | switches, kill, resume |
| `POST /v1/scheduled-tasks/{id}/run` | run now, chain kicks |
| `GET /v1/scheduled-tasks/{id}/runs` | last run and its outcome |
| `GET /v1/sessions`, `GET /v1/sessions/{id}` | verify MCP callers; find stalls; `pending_elicitations_count` |
| `GET /v1/agents` | map agent ids to roles |
| session interrupt (route to confirm, S5) | hard kill; clearing an ask whose escalation was answered elsewhere |
| `PATCH /v1/sessions/{id}` | archive idle sessions (janitor) |

The Omnigent Python SDK has no scheduled-task methods, so the Brain uses a
thin REST client (`ai_factory.omnigent`) for everything.

## Store

The store holds operational state only. Work state stays in the tracker.

| Table | Holds |
|---|---|
| `kill` | one row: mode, reason, source (page, control issue), time |
| `automation_snapshot` | key, task id, state at kill time |
| `ledger` | every survey, claim, unclaim, transition, verdict, escalation, answer, applied default and kick, with item, role, session, claim, SHA, from and to |
| `claims` | claim id, item, lane, role, session, claimed, bound, released |
| `escalations` | id, item, question, options, default, deadline, previous state, status, answer, answered by |

Every ledger write that touches an item also posts a signed comment with a
machine-readable trailer (`<!-- factory: {...} -->`). If the store is lost,
`aif brain rebuild` reconstructs claims, attempt counts and open escalations
from those comments.

## Credentials

| Credential | Used by | Scope |
|---|---|---|
| `control` token | the page, `aif` | switches, kill, resume, reload |
| `mcp` token | agents, through their bundle's MCP config (by env var) | `/mcp` only, so an agent can't kill or resume the factory |
| Omnigent token | Brain → Omnigent | only when Omnigent login is on |
| GitHub token | Brain → GitHub | the owner's `gh` token in v1; a factory GitHub App later (open question) |

In v1 the Brain binds to `127.0.0.1` and the `control` token is optional.

## Failure modes

| Failure | Effect | Recovery |
|---|---|---|
| Brain down | Surveys fail, so ticks dispatch nothing; workers can't transition. | Restart; work state is in the tracker. The service unit restarts it. |
| Omnigent down | No ticks; switches fail and say so. | Nothing to do; Omnigent doesn't replay missed runs, and the survey is safe to re-run. |
| GitHub down or rate-limited | Surveys return `go: false` with the reason. | Next tick. |
| Store lost | Claims, attempt counts and escalations gone. | `aif brain rebuild` from signed comments. |
| Brain restarts mid-claim | Claim written but label not swapped, or the reverse. | Claims are written ledger-first; the survey repairs half-done claims on start. |
| Kill during a tick | The tick's next MCP call fails with `killed`; it ends its turn. | Resume. |

## Deployment

**v1, local.** `aif apply` installs a user service (launchd on macOS,
`systemd --user` on Linux) that runs `aif brain serve` in the factory repo
checkout on the Omnigent host, listening on `brain.listen`. Bundles reach it
at `http://127.0.0.1:6790/mcp`.

**Later, a Databricks App.** `brain/deploy/` gets an `app.yaml` and a
`databricks.yml`; the store moves to Lakebase Postgres (`brain.store` becomes a
Postgres URL); the page uses the App's OAuth and checks the user's email
against `trust.directing_humans`; agents reach `/mcp` at the App URL with a
service principal token. Omnigent moves with it to a self-managed deployment
on Databricks Apps, which keeps automations. Host checks (disk, worktrees) move
from the Brain to the janitor, which reports them, because the Brain is no
longer on the host.
