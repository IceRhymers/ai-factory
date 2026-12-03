# Spike results: S1–S7, S9, S10, S13 and S13b

S1–S7 ran on 2026-12-01, S13 and S13b on 2026-12-02, and S9 and S10 on
2026-12-02 and 2026-12-03. All ran against a local Omnigent 0.23.0 server on
macOS, with Claude Code 2.1.325 and Codex 0.172.0. Inference went through the
Databricks AI Gateway. The spike bundles and the REST driver were throwaway and
are not in this repo. The spikes themselves are defined in
[open-questions.md](open-questions.md#spikes).

**Whose config this was.** The spikes ran on an employee laptop. Its
organisation manages Claude Code's and Codex's config there, and managed config
overrides what Omnigent passes. Both managed configs pin the model route to the
owner's own AI Gateway login. So every harness turn in these spikes used the
owner's route, whatever its bundle said, and none ran as a factory's service
principal ([S10](#s10-factory-identities-in-a-session)). The results show that
the harnesses work on the AI Gateway. They don't show Omnigent's own routing.

The managed Claude Code settings also turn off bypass mode
(`permissions.disableBypassPermissionsMode`), allow only the managed permission
rules, turn on Claude Code's command sandbox, and add hooks, plugins, telemetry
and commit and PR attribution. So no claude-native session in these spikes ran
in `bypassPermissions`, although Omnigent launched them with it: they ran in
`auto`. That probably explains S13b's launch-mode finding
([below](#s13b-a-second-host-and-the-plan-chat)). The managed files predate all
the spikes, so this applies to every one of them.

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
| S9 | **Pass**. An ask waited 19 h 42 min across a restart of the Omnigent server, and was answered over REST. Notices stayed open, and their presses could be read back. An ask is lost when its host goes down. | `escalation.deadline` of up to 23 h stands. Restart Omnigent only through Omnigent. A lost ask's answer goes to the item, as planned. |
| S10 | **Pass** for GitHub and the Databricks CLI: after the first installation token expired, pushes and PRs came from the App's bot, and the CLI ran as the principal. **Fail** for inference: the host's org-managed Claude Code and Codex config sent every turn through the owner's own login. Sessions also loaded the owner's own setup until factory-only config was set (S10b). | A factory host must have no org-managed harness config that pins inference or turns off bypass mode; `aif doctor` checks. Each factory host runs with factory-only config: its own `HOME`, Claude, Codex, `gh`, git and Databricks config. S10d runs inference as the principal on a clean host. |
| S13 | **Pass with gaps**: workers and automation runs are filed and keep their labels. Children are neither filed nor labelled, and deleting a project doesn't unfile its sessions. The second host and the web UI click are in S13b. | Plan's config uses the web UI's keys; the Brain always names the host and the project. `aif` deletes a project only after its sessions and automations, and re-points them when it re-creates one. |
| S13b | **Pass with a gap**: two factories ran builders at once, each on its own host. Stopping one host didn't disturb the other, and its sessions carried on when it came back. A new session from Plan's "+" starts the intake agent on the factory's host, in the clone. But a claude-native session relaunched after its host restarts runs in `auto` mode, not `bypassPermissions`, probably because of the host's managed settings. | The Brain checks the factory's host before it dispatches. Until S10d shows the `auto` came from the host, the Brain pins the launch mode of the sessions it starts back to the role's mode. Owners start Plan chats from the project's "+". |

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
| `claude-native` | Pass. Requests went to `https://<workspace>/ai-gateway/anthropic` with model `system.ai.claude-opus-4-8`. Omnigent launched the process with `--permission-mode bypassPermissions`, but this host's managed settings turn bypass mode off, so it ran in `auto` ([above](#spike-results-s1s7-s9-s10-s13-and-s13b)). The session label `omnigent.claude_native.permission_mode` says `auto` either way: Omnigent reads it from the terminal. S13b found that a relaunch uses `auto` too ([below](#s13b-a-second-host-and-the-plan-chat)). |
| `codex-native` | Pass on Codex 0.172.0 with `permission_mode: full-access`, which launches `--sandbox danger-full-access --ask-for-approval never`. Omnigent passed model provider `omnigent_databricks` and model `system.ai.gpt-6-2-sol`. |
| `codex` | Fail. Inference works, but writes are blocked: Codex's read-only sandbox and a crashing seatbelt helper ("Lost the os_env helper"). `os_env: {type: caller_process, sandbox: {type: none}}` didn't help. Codex 0.142.0-alpha was refused outright ("brokered authentication requires a stable Codex 0.146.0 or newer"). |
| `claude-sdk` | Fail. The model replies but has no shell or file tools without extra `tools` config. |
| `opencode-native` | Not run: the host's opencode is older than the harness requires. |

Not checked: whether the usage shows up in Databricks. That moves to Q6.

S10 later found where these routes came from. Claude Code's requests went
where the host's org-managed Claude Code settings point, and Codex used the
org-managed provider rather than `omnigent_databricks`
([S10](#s10-factory-identities-in-a-session)). So S1 shows that both harnesses
work on the AI Gateway, not that the bundle's `auth` routed them.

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
  `succeeded`. Every worker was launched with its agent's `bypassPermissions`
  (on this host they ran in `auto`; see the top of this page).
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

## S9: long waits

Two claude-native askers each posted an Inbox notice that expired three days
later, then asked the owner one AskUserQuestion and waited. Asker one ran on
the owner's host, asker two on S13b's second host. Both used the owner's
inference route ([S10](#s10-factory-identities-in-a-session)).

| When (UTC) | What happened | Result |
|---|---|---|
| 12-02 21:40 | both asks posted | both pending |
| 12-02 21:44 | the second host's process ended (it ran under the spike's shell) | its runner exited ("parent process died") and its ask was gone. The session said `running` until the host came back the next day, then `idle`, with no ask |
| 12-03 17:18 | the Omnigent server restarted; the owner's host daemon kept running | ask one still pending |
| 12-03 17:22 | ask one answered over REST, 19 h 42 min after it was asked | `202`; the worker carried on with the answer |
| 12-03, after the answer | both notices pressed with the web UI's `PATCH` | both still open after 19.6 h and the restart; each went to `done` and kept its `resolution_action` |

- A notice's `expires_at` takes epoch seconds.
- Pressing a button over REST sends nothing to any session, as in S3. The
  Brain reads the press.
- An ask survives a server restart and waits at least 19 hours, so an
  `escalation.deadline` of up to 23 hours holds while the worker's host stays
  up. When the host dies, the ask is lost, as the fallback assumed: it
  disappears from `pending_elicitations`, and the Brain applies the answer to
  the item instead.
- While a host is offline, its sessions keep their last status. The survey
  already treats the factory as `down` then (S13b).

**Restarting the server.** The first restart went wrong, which matters for
`aif drain`:

| Step | Result |
|---|---|
| SIGTERM to the server, then its command line run again | the old server removed `~/.omnigent/local_server.pid` as it stopped; the new one served on 6767 but wrote no pidfile |
| About 25 s later | the Omnigent desktop app ran `omnigent server --background`, which started a second server on a free port (50848), on the same `chat.db`, and wrote the pidfile |
| The owner's host daemon | refused to reconnect to 6767 ("the local server … is no longer running"): it checks the pidfile's pid and port |
| Both servers stopped, then `omnigent server --background` | one server on 6767 with its pidfile; the host back online within 2 s |

Restart the local server only through Omnigent (`omnigent server stop`, then
`omnigent server --background`, or the desktop app), never by signalling it
and running its command line again. A host started with
`omnigent host --server <url>`, like the second host, connects by URL and
doesn't read the pidfile.

## S10: factory identities in a session

A claude-native and a codex-native session got the factory's own identities.
From inside each session, S10 checked which identity every tool used. It ran on
S13b's second host, against a scratch repo and a new workspace.

| Identity | Set up as |
|---|---|
| GitHub | an App created with the manifest flow. GitHub's install page offered all of the owner's repositories by default, and a manifest can't change that, so the installation was narrowed to the scratch repo by hand. A throwaway `aif credential git` minted installation tokens for that repo by name |
| git | the clone's config: an empty `credential.helper`, then `!aif credential git`, and the App's bot as the author. The empty value clears the helpers set in the user's and the system's git config |
| `gh` | a shim first on the host's `PATH`, which runs the real `gh` with a fresh token in `GH_TOKEN` |
| Databricks | a service principal with an OAuth M2M secret, in a CLI profile in a factory-only file named by `DATABRICKS_CONFIG_FILE`, not in `~/.databrickscfg`. Its only grant was the `workspace-consume` entitlement. The bundles had `auth: {type: databricks, profile: <factory profile>}` |

| When (UTC) | Step | Result |
|---|---|---|
| 12-03 17:55 | t0: each session ran `gh`, a `git push` and `databricks current-user me --profile <factory profile>` | claude-native: `gh` was the shim, the push went through the helper, and the CLI ran as the principal. codex-native: `gh` was the owner's own (below), the push went through the helper, and the CLI found no factory profile |
| 18:52 | t0's installation token expired | |
| 18:53 | t1, a minute later: each session committed, pushed and opened a PR | both pushes went through the helper, which minted a new token, and both commits were the bot's. claude-native's PR came from the App. codex-native's came from the owner |
| 19:00 | t1b: the same two processes, 65 min after they started | both answered; claude-native's CLI still ran as the principal |
| 19:02 | S10b: new sessions, with factory-only config on the host (below) | both harnesses passed every `gh`, git and Databricks CLI check, and both PRs came from the App |
| 19:10–19:20 | the inference route, checked in the runner logs, Codex's logs and the config each harness read | no turn in S10 or S10b ran as the principal, or in its workspace (below) |
| 19:16 | S10c: a codex-native session with a factory `HOME` | failed closed with `401` |

Without `--profile`, the CLI found no default profile. Omnigent removes
`DATABRICKS_CONFIG_PROFILE` from a session's environment, but not
`DATABRICKS_CONFIG_FILE`.

**Who calls `gh`.** The shim logged its callers at t1:

- Claude Code itself: `gh pr view`, and `gh auth token` for its PR status.
- Omnigent's runners, for both harnesses: `gh pr view`,
  `gh api repos/…/commits/<sha>/pulls` and `gh repo view` after a push. A
  runner uses the host's `PATH`, so these ran as the App even for codex-native.
- The host itself, every 60 s: `gh auth token`
  ([Other findings](#other-findings)).

**What reached the sessions from the owner's own setup:**

| What | Harness | Effect |
|---|---|---|
| A login shell | codex-native | Codex runs commands with `zsh -lc`. The owner's `.zprofile` put Homebrew's `bin` ahead of the shim, so `gh` was the owner's, and it opened codex-native's PR as the owner. git still used the clone's helper |
| A deny-by-default environment | codex-native | Codex's app server didn't get `DATABRICKS_CONFIG_FILE`, so the CLI never found the factory's profile |
| User MCP servers, plugins and skills | codex-native | eight of the owner's MCP servers ran under the session, with the owner's logins, and two plugin daemons. Codex introduced itself with a persona from the owner's plugin instructions |
| User MCP servers | claude-native | Omnigent passes `--mcp-config` for its own bridge, but not `--strict-mcp-config`, so the owner's user-scope MCP servers load too, with the owner's logins. In an earlier run one of them wrote its own profiles into the factory's `DATABRICKS_CONFIG_FILE`. With `--strict-mcp-config` in the launch args, only Omnigent's bridge ran |
| Org-managed settings | claude-native | the managed settings' commit and PR attribution added a co-author trailer to every commit and a footer to the PR; their hooks and plugins loaded too. Claude Code applies managed settings whatever `CLAUDE_CONFIG_DIR` and the launch args say, so S10b's settings can't remove them |
| Global git hooks | both | the owner's global `core.hooksPath` hooks ran on every factory commit and push |

**S10b: factory-only config.** Host 2 was restarted with these set in its
environment, and two new sessions ran on it:

| Setting | Points to |
|---|---|
| `CLAUDE_CONFIG_DIR` | a factory directory for Claude Code |
| `CODEX_HOME` | a factory directory for Codex, whose config sets `allow_login_shell = false` |
| `GH_CONFIG_DIR` | a factory directory with no `gh` login |
| `GIT_CONFIG_GLOBAL` | a factory git config file with no hooks and no helpers |
| `DATABRICKS_CONFIG_FILE`, also named in `OMNIGENT_RUNNER_ENV_PASSTHROUGH` | the factory's Databricks config file |
| `skills: none` in each bundle; `--strict-mcp-config` in claude-native's launch args | |

Both harnesses then passed every check. `gh` was the shim, and git used the
App's token. Both PRs came from the bot, and no global git hooks ran. No plugin wrote into
the worktree. `DATABRICKS_CONFIG_FILE` reached both harnesses, Codex's app
server included. Codex ran its commands with `/bin/zsh -c`, so the shim stayed
first on `PATH`.

**Inference never ran as the principal.** After S10b, the runner logs, Codex's
own logs and the config each harness read showed where inference had gone:

- **claude-native.** A bundle's `auth: {type: databricks}` gives claude-native
  no route. The runner logged "native-claude routing: Claude CLI login (no
  provider configured for the Claude harness, no Databricks profile)". Claude
  Code then followed the host's org-managed settings
  (`/Library/Application Support/ClaudeCode/managed-settings.json`). Its
  `env.ANTHROPIC_BASE_URL` and `apiKeyHelper` are the owner's gateway and
  login. Managed settings also win over the `--settings` that Omnigent passes,
  so no bundle could have changed this on this host. Omnigent's source shows
  the route it would apply itself: a named provider of kind `databricks` in the
  host's Omnigent config, which the bundle refers to. S10d tests it.
- **codex-native.** Omnigent wrote an `omnigent_databricks` provider for the
  factory's workspace and passed `-c model_provider="omnigent_databricks"`.
  Its token command came from the owner's per-user gateway setup state for
  that workspace, so it ran the owner's helper with the owner's profile. The
  bundle's profile chose only the workspace. Either way, Codex's org-managed
  config (`/etc/codex/managed_config.toml`) sets `model_provider` to the
  organisation's provider, which uses another workspace and the owner's login.
  It wins over `-c`. Codex's own logs for the S10 and S10b sessions show every
  gateway request going to that workspace, and none to the factory's.

**Omnigent's token command for an M2M profile.** With no per-user state,
Omnigent's token command for Codex runs `databricks auth token`, which refuses
an M2M profile ("only supports U2M"). It falls back to
`python3 -m omnigent.inner.databricks_token`, run with whichever `python3`
comes first on `PATH`. The system's `python3` couldn't import `omnigent`. With
the `bin` of Omnigent's own environment first on `PATH`, the fallback minted
the principal's token.

**The principal on the gateway, called directly.** With a token from the
factory's profile, SCIM `Me` returned the principal. `POST
/ai-gateway/codex/v1/responses` and `POST /ai-gateway/anthropic/v1/messages`
both returned `200`. The principal had `workspace-consume` and no grant on any
model. So the gateway accepts the principal. What is missing is a harness that
uses it.

**S10c: a factory `HOME`.** Host 2 was restarted once more, with S10b's
settings, `HOME` set to a factory directory, and Omnigent's environment first
on `PATH`. A new codex-native session's provider now carried Omnigent's own
token command, with the factory's profile, because the factory `HOME` has no
per-user gateway state. The turn still failed. Codex used the org-managed
provider, whose helper found no owner login under the factory `HOME`, and got
`401`. That fails closed, but nothing on this host can run as the principal.

What this means for the design:

- A factory's host must have no org-managed Claude Code or Codex config that
  pins the model route, or every agent runs as whoever that config names.
  Nor may managed Claude Code settings turn off bypass mode, or claude-native
  agents run in `auto` whatever their role says. Employee laptops often have
  both. `aif doctor` refuses such a host, and lists any other managed settings
  it finds (hooks, plugins, permission rules, sandbox, attribution,
  telemetry), since they reach every agent too.
- Each factory's host runs with factory-only config: its own `HOME`, the S10b
  settings, and a `python3` first on `PATH` that can import `omnigent`.
- S10d runs both harnesses as the principal on a VM or container without
  managed config.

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

S10 later found the likely cause: the host, not Omnigent's own choice.
Omnigent reads a claude-native session's mode from the footer of Claude Code's
terminal and saves it into `terminal_launch_args`, replacing an existing
`--permission-mode` and keeping the other args. On this host, the managed
settings turn bypass mode off, so Claude Code ran in `auto` from the start, and
the footer said so ([above](#spike-results-s1s7-s9-s10-s13-and-s13b)). The
pinned args then relaunched into the same `auto`. On a host without managed
settings the footer would say `bypassPermissions` and nothing would change.
S10d checks this. If it holds, the Brain's launch-mode pin isn't needed.

**Cleanup.** Archiving the builders with `delete_worktree` removed each
worktree within 20 s, each by its own host; the branches stayed. Omnigent 0.23
has no route to delete a connected host, so host 2 stays listed as offline.

## Other findings

| Finding | Consequence |
|---|---|
| Under `claude-native`, Omnigent's tools are named `mcp__omnigent__sys_*`, and a bundle MCP server's tools are `mcp__omnigent__<server>__<tool>`. | The renderer writes harness-visible tool names into prompts. |
| Claude Code loads MCP tools on demand (`ENABLE_TOOL_SEARCH=true`). On a session's first turn Omnigent's tools may not be loaded yet, and the model reports them missing. Models also misreport in the other direction: one listed `sys_session_create` before `spawn: true` had registered it. | Every catalog prompt starts with `WaitForMcpServers(["omnigent"])`, and `aif validate` checks each role's tools are actually registered by its bundle. |
| **Claude Code resets the shell to the session's workspace** after any command that `cd`s outside it ("Shell cwd was reset to …"). Absolute-path writes still work. | A worker must start in its own worktree; this is why the Brain creates worker sessions. |
| claude-native sessions load the host user's own Claude Code setup (plugins, hooks, `CLAUDE.md`). An `.omc/` directory from a user plugin appeared in every worktree, and the user's safety hook applied to agents too. | New open question Q14 (isolation). S10b found settings that keep the user's setup out of a session ([S10](#s10-factory-identities-in-a-session)); `aif doctor` checks for what they can't keep out. |
| Scheduled tasks also accept `permission_mode`, `max_cost_usd`, `mcp_services`, `session_mode: continue` with `session_id`, `kind: reminder` (a one-time message into a session) and `source_session_id`. Tasks the owner creates over REST start `active` with no approval. `POST /run` works on a paused task. | `max_cost_usd` per automation is native. `aif apply` creates tasks and pauses them in the same step. |
| `GET /v1/info` reports `session_orchestration: true`, `scripted_sessions: false` and `session_message_max_chars: 32000`. | `aif doctor` reads these. |
| In a new workspace, the principal's OAuth token request answered `400` about half the time for the first few minutes, then always worked. | A credential check retries a few times before it reports a failure, and `aif apply` waits for one good token after creating a secret. |
| The Omnigent host runs `gh auth token` every 60 s, to see whether the Copilot harness is ready. With the shim first on the host's `PATH`, these calls reach the shim. | The shim passes `gh auth token` through to the real `gh` without minting a token. |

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

- Q6: whether gateway usage can be measured per factory (S1 didn't check, and
  no spike's inference ran as a principal).
- S8: scout deduplication (before M4).
- S10d (new): both harnesses' inference as the factory's principal, on a VM or
  container without org-managed Claude Code or Codex config, routed by a named
  `databricks` provider in the host's Omnigent config (before M2). The same
  run checks that claude-native runs in `bypassPermissions` and keeps it after
  a relaunch, without the Brain's pin.
- After S13b: a second host as a real second Unix user (S13b used one Unix
  user with separate folders), and codex-native's saved launch mode after a
  relaunch.
- Q14: S10b's settings keep the owner's setup out of a session, except
  org-managed config. S10d confirms them on a clean host.
