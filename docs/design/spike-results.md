# Spike results: S1–S7, S13 and S13b

S1–S7 ran on 2026-12-01 and S13 and S13b on 2026-12-02, against a local Omnigent 0.23.0
server on macOS, with Claude Code 2.1.325 and Codex 0.172.0. Inference went
through the Databricks AI Gateway. The spike bundles and the REST driver were
throwaway and are not in this repo. The spikes themselves are defined in
[open-questions.md](open-questions.md#spikes).

## Summary

| # | Result | What changes in the design |
|---|---|---|
| S1 | **Pass** for `claude-native` and `codex-native`. Usage in Databricks not checked. | `inference.harness: claude-native`; `codex-native` is the alternative. Permission modes are per harness. |
| S2 | **Pass**. Automation runs and their children can ask, despite the "unattended" note. | Workers ask in their own session. The Brain answers the pending ask over REST when the answer comes by comment or deadline, instead of interrupting the session. |
| S3 | **Pass**. Items persist without a session; button presses can be read back. | Gates, triage and foreman-raised escalations become Inbox items with buttons; the Brain polls for the pressed button. |
| S4 | **Pass** for HTTP MCP with a header from the environment. No session id reaches the server. | Agents keep passing `session_id`, read from `sys_session_get_info`, not from the environment. |
| S5 | **Pass with a caveat**: interrupt works but doesn't reach child sessions. | The hard kill interrupts every factory session itself, leaves first, then sweeps again. |
| S6 | **Pass** for every dispatch path, but workers start in the foreman's workspace. | Superseded by S7c: the Brain creates worker sessions (`factory_dispatch`). |
| S7 | **Pass**. A fresh worktree per run; never removed unless the archive asks for it. | Only the `release` automation uses `base_branch`. Worker sessions get server-made worktrees; archiving with `delete_worktree` cleans them up. |
| S13 | **Pass with gaps**: workers and automation runs are filed and keep their labels. Children are neither filed nor labelled, and deleting a project doesn't unfile its sessions. The second host and the web UI click are in S13b. | Plan's config uses the web UI's keys; the Brain always names the host and the project. `aif` deletes a project only after its sessions and automations, and re-points them when it re-creates one. |
| S13b | **Pass with a gap**: two factories ran builders at once, each on its own host. Stopping one host didn't disturb the other, and its sessions carried on when it came back. A new session from Plan's "+" starts the intake agent on the factory's host, in the clone. But a claude-native session relaunched after its host restarts runs in `auto` mode, not `bypassPermissions`. | The Brain checks the factory's host before it dispatches, and pins the launch mode of the sessions it starts back to the role's mode. Owners start Plan chats from the project's "+". |

## S1: harness and inference

Each harness got a one-agent bundle and one turn that edits a file and runs a
command:

```yaml
executor:
  type: omnigent
  auth: {type: databricks, profile: ai}   # optional on this host
  config:
    harness: claude-native
    permission_mode: bypassPermissions
```

| Harness | Result |
|---|---|
| `claude-native` | Pass. Requests went to `https://<workspace>/ai-gateway/anthropic` with model `system.ai.claude-opus-4-8`. The process runs with `--permission-mode bypassPermissions`. The session label `omnigent.claude_native.permission_mode` says `auto` either way. It doesn't change the running process, but S13b found that a relaunch uses `auto` ([below](#s13b-a-second-host-and-the-plan-chat)). |
| `codex-native` | Pass on Codex 0.172.0 with `permission_mode: full-access`, which launches `--sandbox danger-full-access --ask-for-approval never`. Model provider `omnigent_databricks`, model `system.ai.gpt-6-2-sol`. |
| `codex` | Fail. Inference works, but writes are blocked: Codex's read-only sandbox and a crashing seatbelt helper ("Lost the os_env helper"). `os_env: {type: caller_process, sandbox: {type: none}}` didn't help. Codex 0.142.0-alpha was refused outright ("brokered authentication requires a stable Codex 0.146.0 or newer"). |
| `claude-sdk` | Fail. The model replies but has no shell or file tools without extra `tools` config. |
| `opencode-native` | Not run: the host's opencode is older than the harness requires. |

Not checked: whether the usage shows up in Databricks. That moves to Q6.

## S2: asking the owner from automation runs

An automation's agent called AskUserQuestion even though the run's prompt
carried `<omnigent-automation-context>` ("no one is watching this run"). It
worked:

- The ask became a **pending elicitation** on the session
  (`pending_elicitations[]`, with a structured `ask_user_question` block). The
  session waited.
- The web UI's Inbox page lists it under "Awaiting response". It builds that
  list from sessions with `pending_elicitations_count > 0`. It is not a
  `/v1/inbox/items` record.
- The owner answered in the UI, the session continued with the answer, and the
  run ended `succeeded`.
- From a child created with `sys_session_create`: the child's elicitation is
  mirrored onto the parent's `pending_elicitations` under the same id.
- **Answering over REST works**:
  `POST /v1/sessions/{id}/elicitations/{eid}/resolve` with
  `{"action": "accept", "content": {"<question text>": "<option label>"}}`
  returned `202`, and Claude received the answer as if picked in the UI. The
  server passes `content` through as AskUserQuestion's `answers` map.

The claude-native permission hook waits at most **24 hours**
(`_CLAUDE_NATIVE_PERMISSION_HOOK_TIMEOUT_S = 86400`). After that Claude falls
back to its terminal prompt, which nobody sees. The longest wait tested was
about 7 minutes (S9 tests longer ones).

## S3: Inbox items

A scheduled run called `mcp__omnigent__sys_user_inbox_post` with:

```json
{"kind": "followup", "title": "…", "body_md": "…",
 "links": [{"type": "url", "ref": "https://github.com/…", "label": "repo"}],
 "actions": [{"label": "Veto prod", "prompt": "…"}, {"label": "Ship now", "prompt": "…"}],
 "topic": "aif-spike-s3"}
```

- The item showed in the Inbox and **stayed after its source session was
  archived**.
- Item fields: `id`, `status` (`unread`, `read`, `done`, `dismissed`),
  `resolution`, `resolution_action`, `feedback_text`, `resolved_at`,
  `dedupe_key`, `expires_at`, `topic`, `links`, `actions`,
  `source_session_id`.
- Clicking a button in the web UI sends
  `PATCH /v1/inbox/items/{id} {"resolution": "action_taken", "resolution_action": <index>}`.
  It then opens a new-session composer prefilled with the button's `prompt`;
  nothing is sent unless the owner sends it. The PATCH sets `status: done`, so
  **the Brain can poll `GET /v1/inbox/items` for the pressed button**.
- Limits: at most **3 actions**, 10 links, a 200-character title and an
  8000-character body. `topic` is required. `expires_at` is optional.
- A post that repeats an open item's kind, first link and topic returns the
  existing item (`duplicate: true`). A unique topic per notice avoids that.
- **Only agent sessions can post**: the route requires an agent origin with the
  `user_inbox` tool group (on by default). The Brain can't post on its own.

## S4: Factory MCP over HTTP

An echo server declared in the bundle at `tools/mcp/aifecho.yaml`:

```yaml
name: aifecho
transport: http
url: http://127.0.0.1:8799/mcp
headers:
  X-Aif-Static: spike-static
  X-Aif-Env: ${AIF_SPIKE_ENV}
```

- The runner connected and the tool reached Claude as
  `mcp__omnigent__aifecho__whoami`.
- Only the static headers arrive. `${VAR}` is expanded **when the agent is
  added** (`omnigent agent add`, from the caller's shell), so the token is
  stored in Omnigent's copy of the bundle.
- No session id arrives: no header and no `_meta`. The connection is shared
  across sessions. (`X-Omnigent-Session-Id` is sent only to Omnigent's own
  `/v1/mcp/{service}` proxy.)
- The agent can find its own session id, but **not from the environment**.
  `OMNIGENT_RUNNER_PRIMARY_SESSION_ID` is the session the runner was spawned
  for, and a default child shares its parent's runner. In a child the variable
  held the parent's id, while `sys_session_get_info` returned the child's own
  id.

## S5: interrupting a session

- `POST /v1/sessions/{id}/events {"type": "interrupt", "data": {}}` stopped a
  turn in the middle of a 10-minute shell command. The command's process was
  gone within 15 seconds, and the session took its next message normally.
- **It doesn't cascade.** A child running its own long command kept going
  until it was interrupted itself.
- An interrupted child wakes its parent with a "finished (cancelled)" notice,
  which starts a new turn in the parent.
- Claude Code itself refuses a foreground `sleep 600` ("Blocked: sleep 600
  followed by …"). The test used `python3 -c "import time; time.sleep(N)"`.
  Its Bash tool also caps a call at 10 minutes, so long test suites must run in
  the background and be polled.

## S6: how the foreman dispatches

A scheduled foreman made five dispatch calls in one response and ended its
turn:

```json
mcp__omnigent__sys_session_send   {"agent": "aif-spike-sub", "title": "S6 send A", "args": {"input": "…"}}
mcp__omnigent__sys_session_create {"placement": "same_host", "agent_id": "fd4a…", "title": "…", "message": "…"}
mcp__omnigent__sys_session_create {"agent_id": "fd4a…", "title": "…", "message": "…"}
```

- All five workers outlived the foreman's turn and finished. The run ended
  `succeeded`. Every worker ran with its agent's `bypassPermissions`.
- 0.23 has no `created_by_session_id`.
- **Children** (`sys_session_send` and the default `sys_session_create`) have
  `parent_session_id` and show in `/child_sessions`. Each completion wakes the
  foreman for another turn. `sys_session_send`'s named mode only reaches the
  sub-agents listed in `tools.agents` (here, a sub-agent directory inside the
  foreman's bundle).
- **`same_host`** sessions have no parent, carry `family.id` = the foreman's
  session, don't wake it, and **start in the foreman's workspace**.
- Tool gating: `sys_session_create` needs top-level `spawn: true`.
  `sys_session_send` and `sys_session_close` need `tools.agents` or
  `spawn: true`. A `permission_mode` argument of `bypassPermissions` is
  refused; omit it to get the agent's own.

Every path works, but the workspace matters (see the cwd finding below), so
S7c replaced all three.

## S7: worktrees

**Automations with `base_branch`.** Each run got a fresh worktree at
`<workspace>-worktrees/worktree-<id>`, on a new branch `worktree-<id>` cut from
the base's HEAD. `GET /v1/hosts/{host}/worktrees?path=<repo>` lists them (the
`path` parameter is required). They stay after the run. A plain archive leaves
them. `PATCH /v1/sessions/{id} {"archived": true, "delete_worktree": true}`
removes the directory after the Undo grace (under 20 seconds here) and keeps
the branch.

**S7c: sessions created over REST with a worktree.** `POST /v1/sessions`
takes a `git` block, and the server creates the worktree on the host and
starts the runner in it:

| `git` | Result |
|---|---|
| `{"branch_name": "factory/s7c-main", "base_branch": "main"}` | New branch from `main` at `<workspace>-worktrees/factory-s7c-main`; the agent's `pwd` and branch matched |
| `{"branch_name": "review/s7c-70201dd", "base_branch": "70201dd"}` | New branch at a commit SHA (the reviewer's case) |
| `{"branch_name": "worktree-4ed7975c680b", "existing_branch": true}` | An existing branch whose worktree had been deleted, checked out again (the rework and resume case) |
| `{"branch_name": "…", "existing_worktree": true}` with `workspace` = the worktree | Bind to a worktree that exists (from the schema; not run) |

The same options in the foreman's `sys_session_create(placement="host", git=…)`
need the `scripted_sessions` server feature (`OMNIGENT_FEATURES`), which is
off by default. The REST route doesn't.

## S13: Omnigent projects

A throwaway factory `aif-s13` got its four projects, one agent and a scratch
monorepo with an `origin`, on the same server and host as the owner's own
projects.

**Projects.** `POST /v1/projects {name, config}` creates one, and a name
already taken returns `409 already_exists`. `GET /v1/projects` returns each
project's `id`, `name` and `config`. Creating and deleting projects left the
owner's sidebar order alone (`GET /v1/projects/order` stayed
`sort_mode: alphabetical`). Sorted alphabetically, a factory's four projects
list as Build, Operations, Plan, Review.

**Project config.** The web UI's project settings save `agent_id`, `host_id`,
`workspace`, `use_worktree`, `base_branch`, `model` and `effort`, and its
new-chat composer reads them back. On `POST /v1/sessions` with a `project_id`,
the server itself fills in only `agent_id`, `workspace` and `git` (and
`sandbox_provider` and `repository`), and only when the body leaves them out:

| Body | Result |
|---|---|
| `{project_id: <Plan>, host_id, title}` | Plan's agent, in Plan's workspace, on that host |
| `{project_id: <Plan>, title}` | Plan's agent and workspace, but `host_id: null` |

S13 read what the composer sends from the web UI's code; S13b clicked it in
the browser ([below](#s13b-a-second-host-and-the-plan-chat)).

**Workers.** `POST /v1/sessions` with `agent_id`, `title`, `host_id`,
`workspace`, `git: {branch_name: "factory/1-s13", base_branch: "origin/main"}`,
`project_id` and four `aif.*` labels: filed in Build, all four labels kept,
and the worktree at `<clone>-worktrees/factory-1-s13`. The same request without
`host_id` fails with `400 git worktree creation requires host_id`.

**Automation runs.** A task created with `project_id` (it starts `active`, and
was then paused) and fired with `POST /run`: the run's session was filed in
Operations and labelled `omnigent.scheduled_task_origin=<task id>`.

**Children aren't filed.** A child the worker started with
`sys_session_create` (default placement) had `parent_session_id` set, but no
project, no host and none of the `aif.*` labels. `GET /v1/sessions` shows it
only with `kind=any` or `kind=sub_agent`; `/child_sessions` lists it.

**Moving and labelling.** `PATCH /v1/sessions/{id}`:

| Body | Result |
|---|---|
| `{project_id: <Review>}` | moved; labels kept |
| `{project_id: ""}` | unfiled; labels kept |
| `{project_id: null}` | `400` |
| `{project_id: <unknown id>}` | `404 Project not found` |
| `{project_id: <Build>, labels: {…}}` on the child | filed and labelled |
| `{labels: {"aif.claim": "c-0001"}}` | merged into the existing labels |

Dragging a session in the sidebar sends the same `PATCH`, and also clears the
legacy project label. Archiving from the web UI sends `project_id: ""` as well,
so a session archived there leaves its project.

**Listing.** `GET /v1/sessions?project=` takes a project's **name**. An id
returns an empty list, not an error. `?project=` with an empty value lists
unfiled sessions. `?agent_name=` works, and `kind=any` adds children. Labels
can't be filtered on.

**Deleting a project.** `DELETE /v1/projects/{id}` keeps the project's
sessions, but **doesn't unfile them**: they and its automations keep the
deleted `project_id`. Such a session shows neither under a project nor in the
unfiled list until it gets a `PATCH {project_id: ""}`. The automation still
ran, and its new run came out unfiled.

**Cleanup.** `DELETE /v1/agents/{id}` returns `409 agent_in_use` while any
session uses the agent, archived ones included; `?force=true` removes it. The
`omnigent agent` CLI acts on the CLI's default server, which here was a remote
one, not the local server. `POST /v1/agents` stores an uploaded tarball as is,
so nothing in it is expanded. The two automation runs cost $0.16 and $0.90.

## S13b: a second host and the Plan chat

Two throwaway factories, `aif-s13-one` and `aif-s13-two`, each got an
`-intake` and a `-builder` agent, four projects and its own clone of a scratch
monorepo. Factory one used the owner's host. Factory two used a second host on
the same server.

**A second host.** Adding a macOS user needs admin rights, so the second host
ran as the same Unix user, with its own config and data folders:

```
OMNIGENT_CONFIG_HOME=<dir>/config OMNIGENT_DATA_DIR=<dir>/data \
  omnigent host --server http://127.0.0.1:6767 --no-open --non-interactive
```

It connected as a new host, named by `host.name` in that `config.yaml`, and
wrote its new `host.host_id` there. Restarted with the same folders, it came
back with the same id. This shows two hosts on one server. It doesn't show
isolation between Unix users: with one Unix user, each host could list the
other factory's worktrees.

**Two builders at once.** Both builders were created a second apart with
`POST /v1/sessions`, each with its own factory's `host_id`, clone, `git` block
and Build project, and their turns overlapped. Each ran on its own host (host 2's runner logs held only its
own sessions), in its own worktree `<clone>-worktrees/factory-1-<name>`, on its
own branch, and committed there. `GET /v1/hosts/{id}/worktrees?path=<clone>`
listed each worktree.

**The Plan chat.** Plan's config was `{agent_id: <factory>-intake, host_id,
workspace: <clone>, use_worktree: false}`. The owner started a chat in the web
UI twice:

| Started from | Agent | Host | Folder | Project |
|---|---|---|---|---|
| The project's "+" (or "New session" in its menu) | `aif-s13-two-intake` | host 2 | the clone | Plan |
| The sidebar's top "New session" | `claude-native-ui`, the default | the one picked | the home folder | none |

The composer reads a project's config only when the URL has
`?project=<name>`, which the project's own buttons add. It then sends the
`project_id` and the host; the server fills in the agent and the workspace
from the config, as in S13. The chat answered from the clone, on `main`. It
carries no `aif.*` labels, so it is found by its agent. It ran in the
composer's permission mode (`auto`), not the bundle's.

**Taking a host away.** With both builders idle, host 2's `omnigent host` was
stopped with SIGTERM:

| Step | Result |
|---|---|
| The server | host 2 `offline` within 8 s; its sessions stayed `idle`, with no error |
| Host 2's processes | its runners and CLIs ended |
| A message to host 1's builder | answered as normal |
| A message to host 2's builder | `503 runner_unavailable` ("The host for this session is offline … send the message again"); not queued |
| `POST /v1/sessions` on host 2, with or without `git` | `400 invalid_input` ("host … is offline; reconnect the host and try again"); nothing created |
| Host 2 started again, same folders | same host id, "0 live runner(s)" |
| A message to host 2's builder | accepted; a new runner ran `claude --resume` in the same worktree, and the builder remembered its earlier commit |

Each stopped session left a small terminal-wrapper process behind whose CLI had
exited. The same leftovers exist on this machine from the owner's own use.

**Launch mode after a relaunch.** The relaunched builder ran with
`--permission-mode auto`, not its bundle's `bypassPermissions`. A session's
saved `terminal_launch_args` start as the bundle's mode, and within 25 s of its
terminal starting Omnigent rewrites them to `--permission-mode auto`, together
with the `omnigent.claude_native.permission_mode` label. It did so with and
without explicit `terminal_launch_args` in the create request. The running CLI
keeps its mode, which is why S1 saw nothing; only a relaunch reads the saved
value. `PATCH /v1/sessions/{id}`
`{"terminal_launch_args": ["--permission-mode", "bypassPermissions"]}` after the
rewrite stayed through a turn (the label still said `auto`). codex-native
wasn't checked.

**Cleanup.** Archiving the builders with `delete_worktree` removed each
worktree within 20 s, each by its own host; the branches stayed. Omnigent 0.23
has no route to delete a connected host, so host 2 stays listed as offline.

## Other findings

| Finding | Consequence |
|---|---|
| Under `claude-native`, Omnigent's tools are named `mcp__omnigent__sys_*`, and a bundle MCP server's tools are `mcp__omnigent__<server>__<tool>`. | The renderer writes harness-visible tool names into prompts. |
| Claude Code loads MCP tools on demand (`ENABLE_TOOL_SEARCH=true`). On a session's first turn Omnigent's tools may not be loaded yet, and the model reports them missing. Models also misreport in the other direction: one listed `sys_session_create` before `spawn: true` had registered it. | Every catalog prompt starts with `WaitForMcpServers(["omnigent"])`, and `aif validate` checks each role's tools are actually registered by its bundle. |
| **Claude Code resets the shell to the session's workspace** after any command that `cd`s outside it ("Shell cwd was reset to …"). Absolute-path writes still work. | A worker must start in its own worktree; this is why the Brain creates worker sessions. |
| claude-native sessions load the host user's own Claude Code setup (plugins, hooks, `CLAUDE.md`). An `.omc/` directory from a user plugin appeared in every worktree, and the user's safety hook applied to agents too. | New open question Q14 (isolation). `aif doctor` warns. |
| Scheduled tasks also accept `permission_mode`, `max_cost_usd`, `mcp_services`, `session_mode: continue` with `session_id`, `kind: reminder` (a one-time message into a session) and `source_session_id`. Tasks the owner creates over REST start `active` with no approval. `POST /run` works on a paused task. | `max_cost_usd` per automation is native. `aif apply` creates tasks and pauses them in the same step. |
| `GET /v1/info` reports `session_orchestration: true`, `scripted_sessions: false` and `session_message_max_chars: 32000`. | `aif doctor` reads these. |

## Decisions taken from the results

Decided with the owner on 2026-12-01 (recorded in the ADR, decisions 16–18):

1. **The Brain dispatches workers.** The foreman calls
   `factory_dispatch(action_id)`. The Brain claims the item, creates the worker
   session with `POST /v1/sessions` and a `git` block, sends the first message
   and binds the claim to the new session. Workers start in their own
   worktree, claims are never pending, and it keeps working when the Brain
   moves to a Databricks App (Omnigent makes the worktree on the host).
2. **Owner questions take two routes.** A worker that needs the answer to carry
   on asks in its own session (S2). Everything else (gates, triage,
   escalations from caps and orphans) is an Inbox item with one button per
   option, posted by the foreman. The Brain polls for the pressed button. No
   session waits for hours, and the clarifier's "ask" mode is gone.
3. **Escalations have two or three options**, which fits both AskUserQuestion
   (four at most) and Inbox buttons (three at most).

## Still open

- Q6: whether gateway usage can be measured per factory (S1 didn't check).
- S8: scout deduplication (before M4).
- S9 (new): an ask and an Inbox notice left open for 13 hours, across an
  Omnigent restart (before M2).
- After S13b: a second host as a real second Unix user (S13b used one Unix
  user with separate folders), and codex-native's saved launch mode after a
  relaunch.
- Q14 (new): isolating agent sessions from the host user's Claude Code setup.
