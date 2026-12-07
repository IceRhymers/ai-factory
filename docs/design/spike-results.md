# Spike results

S1–S7 ran on 2026-12-01, S13 and S13b on 2026-12-02, S9 and S10 on 2026-12-02
and 2026-12-03, S10d on 2026-12-03, and M0's and M1's T0 on 2026-12-04. All
ran against a local Omnigent 0.23.0 server on macOS, with Claude Code 2.1.325
and Codex 0.172.0, but for one of M1's T0 checks, which ran in GitHub Actions.
M1's T10 and M2's T0 ran on 2026-12-06 and 2026-12-07, against a local
Omnigent 0.24.0 server. Inference went through the Databricks AI Gateway. Every spike but S10d
also ran its Omnigent hosts on that Mac. Seatbelt confined their native
harnesses only if the throwaway bundles declared a sandbox, which wasn't
recorded ([Other findings](#other-findings)). S10d and M1's T10 ran their
hosts in a Linux container
([S10d](#s10d-inference-as-the-principal-on-a-clean-host),
[T10](#m1-t10-principal-mode-on-a-linux-host)). The spike bundles and the REST
driver were throwaway and are not in this repo. The spikes themselves are
defined in [open-questions.md](open-questions.md#spikes).

**Whose config this was.** The spikes before S10d ran on an employee laptop.
Its organisation manages Claude Code's and Codex's config there, and managed
config overrides what Omnigent passes. Both managed configs pin the model
route to the owner's own AI Gateway login. So every harness turn in those
spikes used the owner's route, whatever its bundle said, and none ran as a
factory's service principal ([S10](#s10-factory-identities-in-a-session)).
Those results show that the harnesses work on the AI Gateway, and that a
factory can run on the owner's login. They don't show Omnigent's own routing;
S10d does.

The managed Claude Code settings also turn off bypass mode
(`permissions.disableBypassPermissionsMode`), allow only the managed permission
rules, turn on Claude Code's command sandbox, and add hooks, plugins, telemetry
and commit and PR attribution. So no claude-native session in those spikes ran
in `bypassPermissions`, although Omnigent launched them with it: they ran in
`auto`. That explains S13b's launch-mode finding
([below](#s13b-a-second-host-and-the-plan-chat)): on S10d's host, without
managed settings, the mode held. The managed files predate all the spikes, so
this applies to every one before S10d.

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
| S10 | **Pass** for GitHub and the Databricks CLI: after the first installation token expired, pushes and PRs came from the App's bot, and the CLI ran as the principal. **Fail** for inference: the host's org-managed Claude Code and Codex config sent every turn through the owner's own login. Sessions also loaded the owner's own setup until factory-only config was set (S10b). | To run as the principal, a factory host must have no org-managed harness config that pins inference or turns off bypass mode; `aif doctor` checks. Each factory host runs with factory-only config: its own `HOME`, Claude, Codex, `gh`, git and Databricks config. S10d ran inference as the principal on a clean host. |
| S10d | **Pass** for inference as the principal on both harnesses, on a clean Linux container, through a `gateway` provider; a `databricks`-kind provider gave claude-native no login. claude-native ran in `bypassPermissions`, and a relaunch after a host restart kept it. codex-native kept `full-access` too. The principal's usage is in `system.ai_gateway.usage`, not `system.serving.endpoint_usage`; so is the owner's, with each row's harness session ID. The same host ran inference as the owner from a login made on it; its processes ran past the token's hour and refreshed it, and a relaunch kept claude-native's other launch args. Omnigent's bubblewrap sandbox can't start in a rootless container. Four sessions in 2 GB ran out of memory. An idle session's processes stop after an hour, and its next message relaunches it. | The factory host's Omnigent config has a `gateway` provider named after the factory, minting with Omnigent's token helper. Inference identity is a per-factory choice (Q17). No launch-mode pin. The budget's record reads a view of the principal's rows (Q6). A factory host per factory, deployed with its Brain. Container hosts turn Omnigent's sandbox off (Q18). `aif doctor` checks memory. |
| S13 | **Pass with gaps**: workers and automation runs are filed and keep their labels. Children are neither filed nor labelled, and deleting a project doesn't unfile its sessions. The second host and the web UI click are in S13b. | Plan's config uses the web UI's keys; the Brain always names the host and the project. `aif` deletes a project only after its sessions and automations, and re-points them when it re-creates one. |
| S13b | **Pass with a gap**: two factories ran builders at once, each on its own host. Stopping one host didn't disturb the other, and its sessions carried on when it came back. A new session from Plan's "+" starts the intake agent on the factory's host, in the clone. But a claude-native session relaunched after its host restarts ran in `auto` mode, not `bypassPermissions`, because of the host's managed settings (S10d). | The Brain checks the factory's host before it dispatches. No launch-mode pin: on a clean host the mode holds (S10d). Owners start Plan chats from the project's "+". |
| M0 T0 | **Pass**, with a limit: claude-native takes at most about 13 KB of instructions. Both harnesses name tools alike, and both launch with the bundle's `executor.model`. | Each bundle inlines its role's parts of `PROTOCOL.md`, not the whole file, and rule 13 caps the instructions ([m0-plan.md](m0-plan.md#decisions), decision 1). |
| M1 T0 | **Pass**, with gaps. The App's manifest flow, a preselected install and the App's own uninstall work, on an organisation and on a personal account. The principal and its secret work over REST, and its manager can make the secret. The gateway lists its models. Omnigent's server runs in Actions with no host, but only with `opentelemetry-api` held below 1.46. Project PATCH, a shell for doctor, a launchd host and a host signed in to a server with login on all work. Removing a principal from the workspace leaves it in the account, and a `gh` login can't fix an installation's repos. | The install link preselects the two repos. Retire's step 3 ends with an account admin. Doctor reads the gateway's model list and runs its sandbox check in a session. The factory host's plist runs a wrapper. `ai-factory` holds `opentelemetry-api` back, and the factory repo commits a `uv.lock` (D7). M1 supports login off only ([below](#m1-t0-the-app-the-principal-and-omnigent-for-apply)). |
| M1 T10 | **Pass** for `principal` mode on a Linux host: a container with systemd as its first process and no managed config. `apply` made the factory in two runs, around the App's browser step, and a second `apply` changed nothing. The Plan chat's turn ran as the principal, by the runner's routing and in `system.ai_gateway.usage`, and its session's `git`, `gh` and Databricks CLI acted as the App's bot and the principal. `retire` left only what stays, and nothing outside the factory changed. A port the container published reached its address, not its loopback. Omnigent's background title helper runs Claude Code with no provider. | Doctor fails `agents.sandbox: default` on Linux without bubblewrap. [operations.md](operations.md#where-to-run-it) says how to reach the App flow's page and the Databricks login's callback on a VM, server or container ([below](#m1-t10-principal-mode-on-a-linux-host)). |
| M2 T0 | **Fail** for the sandbox: with egress rules and the credential proxy, git, `gh` and the Databricks CLI worked with no secret in reach, but claude-native's hooks couldn't reach the host and failed every turn closed. With the network open, turns ran, but the tokens had to be in reach. codex-native's commands run outside Omnigent's sandbox. **Pass** for the rest on 0.24: per-role models, with a per-harness allowlist that fails an unlisted one; a worker over REST, archived and rerun on its branch; an ask answered over REST and a press read back; MCP over Streamable HTTP from both harnesses; interrupts, which still don't cascade. A wait shows `running`, told apart by its pending elicitation. | D16: no sandbox in M2, and Q18 moves to M5. Drain counts background shells as work. Notice buttons' prompts need no sending. codex-native's prompts name the MCP server ([below](#m2-t0-the-sandbox-the-brains-calls-and-mcp-on-024)). |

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
| `claude-native` | Pass. Requests went to `https://<workspace>/ai-gateway/anthropic` with model `system.ai.claude-opus-4-8`. Omnigent launched the process with `--permission-mode bypassPermissions`, but this host's managed settings turn bypass mode off, so it ran in `auto` ([above](#spike-results)). The session label `omnigent.claude_native.permission_mode` says `auto` either way: Omnigent reads it from the terminal. S13b found that a relaunch uses `auto` too ([below](#s13b-a-second-host-and-the-plan-chat)). On S10d's host, without managed settings, it said `bypassPermissions` ([below](#s10d-inference-as-the-principal-on-a-clean-host)). |
| `codex-native` | Pass on Codex 0.172.0 with `permission_mode: full-access`, which launches `--sandbox danger-full-access --ask-for-approval never`. Omnigent passed model provider `omnigent_databricks` and model `system.ai.gpt-6-2-sol`. |
| `codex` | Fail. Inference works, but writes are blocked: Codex's read-only sandbox and a crashing seatbelt helper ("Lost the os_env helper"). `os_env: {type: caller_process, sandbox: {type: none}}` didn't help. Codex 0.142.0-alpha was refused outright ("brokered authentication requires a stable Codex 0.146.0 or newer"). |
| `claude-sdk` | Fail. The model replies but has no shell or file tools without extra `tools` config. |
| `opencode-native` | Not run: the host's opencode is older than the harness requires. |

Not checked: whether the usage shows up in Databricks. That moves to Q6, and
S10d found it ([below](#s10d-inference-as-the-principal-on-a-clean-host)).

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
  so no bundle could have changed this on this host. Omnigent's source
  suggested the route it would apply itself: a named provider of kind
  `databricks` in the host's Omnigent config, which the bundle refers to. On
  S10d's clean host that gave no route either; a provider of kind `gateway`
  did ([below](#s10d-inference-as-the-principal-on-a-clean-host)).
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

- To run as the principal, a factory's host must have no org-managed Claude
  Code or Codex config that pins the model route, or every agent runs as
  whoever that config names. Nor may managed Claude Code settings turn off
  bypass mode, or claude-native agents run in `auto` whatever their role says.
  Employee laptops often have both. `aif doctor` refuses such a host in
  `principal` mode. In `owner` mode it warns, or fails when the config's token
  helper gives the factory host no token, as S10c's did (Q17). It lists any
  other managed settings it finds (hooks, plugins, permission rules, sandbox,
  attribution, telemetry), since they reach every agent too.
- Each factory's host runs with factory-only config: its own `HOME` and the
  S10b settings. S10d's `gateway` provider runs the token helper with
  Omnigent's own Python, so no `python3` needs to come first on `PATH`.
- S10d ran both harnesses as the principal in a container without managed
  config.

## S10d: inference as the principal on a clean host

S10d ran a factory host where no org-managed config could change the route: a
Linux container on the Mac, connected to the Mac's Omnigent server. It used
S10's principal, and checked where each turn's inference went and whose token
it carried. Arm A ran as the principal. Arm B ran as the owner, from a login
made on the host.

| Part | Set up as |
|---|---|
| The machine | Debian 12 (arm64) in a rootless container with about 2 GB of memory: Claude Code 2.1.325, Codex 0.172.0, Omnigent 0.23.0 in a Python environment of its own, the Databricks CLI, git and tmux. No `/etc/claude-code` and no `/etc/codex` |
| The factory host | `omnigent host --server <the Mac's server> --no-open --non-interactive`, as one Unix user whose `HOME` held no person's login, profile, per-user gateway setup state or harness config |
| Databricks | S10's principal, still with only `workspace-consume`, and its M2M profile in the host's Databricks file, mounted read-only |
| Bundles | for each provider below, a claude-native agent in `bypassPermissions` and a codex-native agent in `full-access`, each naming the provider with `auth: {type: provider, name: <provider>}` and each with `os_env: {sandbox: {type: none}}` (below) |

The providers, in the host's Omnigent config:

```yaml
providers:
  factory-sp:                       # arm A: the principal
    kind: gateway
    anthropic:
      base_url: https://<workspace>/ai-gateway/anthropic
      auth_command: <Omnigent's python> -m omnigent.inner.databricks_token --profile <factory profile> --host https://<workspace>
      models: {default: system.ai.claude-sonnet-5-5, sonnet: …, opus: …, haiku: …}
    openai:
      base_url: https://<workspace>/ai-gateway/codex/v1
      wire_api: responses
      auth_command: <the same command>
      models: {default: system.ai.gpt-6-1-sol}
  factory-dbx:                      # control: the route S10 expected
    kind: databricks
    profile: <factory profile>
  factory-owner:                    # arm B: as factory-sp, minting from the owner's profile
    kind: gateway
    …
```

| When (UTC) | Step | Result |
|---|---|---|
| 12-03 21:54 | the first two sessions, with Omnigent's default sandbox | routing resolved to `factory-sp` for both, but no terminal started: "linux_bwrap sandbox requires the 'bwrap' binary on PATH" |
| 22:37 | t0: two new arm A sessions with the sandbox off. Each turn listed the names of its model and Databricks environment variables and what its `HOME` held, and wrote a file in its worktree | pass (below) |
| 22:39 | the control: a session per harness on `factory-dbx` | claude-native: Omnigent found the profile but configured no route (no base URL, no `apiKeyHelper`), and Claude Code showed "Not logged in · Run /login". codex-native's ended in the next step, before its first turn |
| 22:40 | four sessions at once | the container ran out of memory. The host process was killed, and every session ended with it |
| 22:42 | the host started again, with the same folders | same host id. The two control sessions were archived |
| 22:43 | t2: a message to each arm A session | each relaunched in its worktree with its conversation, and answered. claude-native ran `claude --resume … --permission-mode bypassPermissions`, and its saved `terminal_launch_args` still said `bypassPermissions`. codex-native's resumed thread ran with sandbox `danger-full-access` and approval `never`, as Codex's log shows |
| 22:45 | arm B: `databricks auth login` on the host, as the host's user | the owner's U2M profile, in a Databricks file of its own, with its token cache under the factory `HOME` |
| 23:43 | none: both arm A sessions had been idle for an hour | each session's runner, and its harness with it, stopped: "runner idle timeout reached after 3600.0s with no active work; shutting down" ([Other findings](#other-findings)) |
| 23:50 | t1: a message to each arm A session | each relaunched, resumed and answered, as at t2: routing `factory-sp`, claude-native in `bypassPermissions`, codex-native in `danger-full-access` and `never`. So no process had lived past the hour; arm B checked that |
| 23:52 | arm A archived; `runner.idle_timeout_s: 9000` added to the host's config, so arm B's processes outlive the hour; t0: two arm B sessions, claude-native's created with `terminal_launch_args` `["--strict-mcp-config", "--permission-mode", "bypassPermissions"]` | pass (below) |
| 12-04 01:00 | t1: a message to each arm B session, 68 min after its processes started | the same processes answered, with routing `factory-owner`, claude-native in `bypassPermissions` and codex-native in `danger-full-access` and `never`. The owner's token had expired; the turn refreshed it on the host (the token cache was rewritten at 01:00:05, with a new expiry an hour later). No auth errors in Codex's log |
| 01:01 | the host process stopped with SIGTERM, and started again; t2: a message to each arm B session | each relaunched, resumed, with routing `factory-owner`. claude-native ran `claude --resume … --strict-mcp-config --permission-mode bypassPermissions`, and its saved `terminal_launch_args` were unchanged; codex-native ran `danger-full-access` and `never` |

**t0, arm A.** Every source agreed that inference ran as the principal, in the
factory's workspace:

| Check | claude-native | codex-native |
|---|---|---|
| Omnigent's routing (runner log) | "native-claude routing: provider 'factory-sp'", with the workspace's `/ai-gateway/anthropic` and the factory's model | "native-codex routing: provider 'factory-sp' (spec auth)" |
| What the harness got | `ANTHROPIC_BASE_URL`, the three model names and an `apiKeyHelper` that runs the provider's `auth_command`. No API key in its environment and no `.credentials.json` | `-c model_provider="omnigent_provider"`, with the provider's base URL and `auth_command` |
| Where requests went | the provider's base URL | every workspace named in Codex's own log is the factory's |
| Permission mode | footer "bypass permissions on"; label `bypassPermissions` | "YOLO mode": `--sandbox danger-full-access --ask-for-approval never` |
| Whose token | the `auth_command`, run on the host: SCIM `Me` is the principal | the same |

**Usage (Q6).** Every one of arm A's requests, from t0, t2 and t1, was in
`system.ai_gateway.usage` within about half an hour; the table's newest rows
were 18 to 26 minutes old. None was in
`system.serving.endpoint_usage`. Each row has:

| Column | Arm A's rows |
|---|---|
| `requester`, `requester_type`, `auth_mode` | the principal's application ID (not its numeric ID or name), `SERVICE_PRINCIPAL`, `OAUTH` |
| `workspace_id` | the factory's workspace. The table holds the whole account's requests, by everyone |
| `destination_model`, `api_type` | `claude-sonnet-5-5` on `anthropic/v1/messages`, and one request to `claude-haiku-5-5`, the provider's `haiku` model; `gpt-6-1-sol` on `openai/v1/responses` |
| `user_agent`, `session_metadata.coding_agent` | `claude-cli/2.1.325 (external, cli, client-app/omnigent)` and `claude-code`; `omnigent-probe/0.172.0 …` and `codex` |
| `session_metadata.client_session_id` | the harness's own session ID, which Omnigent keeps as the session's `external_session_id`, on every request but one per codex-native session: its first turn also made one small request (about 4,100 input tokens) on a side thread with an ID of its own |
| `input_tokens`, `output_tokens`, `token_details` | token counts, with cache reads; no price |

Omnigent's own figure, on each session, had a cost for both, but token counts
only for codex-native.

**Arm B login.** The host can't see the owner's own profiles or token cache, so
the owner logged in again, as the host's user. `databricks auth login` printed
a URL. The login's callback port, 8020, was forwarded from the Mac into the
container, so the Mac's browser finished the login. The `factory-owner`
provider's `auth_command` sets `DATABRICKS_CONFIG_FILE` to that file and names
its profile; run on the host, its token's SCIM `Me` is the owner.

**t0, arm B.** Both sessions ran as the owner, through the same host:

| Check | claude-native | codex-native |
|---|---|---|
| Omnigent's routing (runner log) | "native-claude routing: provider 'factory-owner'" | "native-codex routing: provider 'factory-owner' (spec auth)" |
| What the harness got | an `apiKeyHelper` that runs the owner's `auth_command`, with its `DATABRICKS_CONFIG_FILE` and profile | the same command as `omnigent_provider`'s auth |
| Permission mode | footer "bypass permissions on"; label `bypassPermissions` | `danger-full-access` and `never`, in Codex's log |
| Other launch args | `--strict-mcp-config` kept, in the saved `terminal_launch_args` and on the running process, and after a relaunch (01:01) | |

Arm B's requests were in `system.ai_gateway.usage` too, with the owner's user
name as the requester, `USER` and `OAUTH`. Matching `client_session_id` to the
two sessions' `external_session_id` found all but codex-native's side request,
about 5% of its tokens. So in `owner` mode the record could count the
factory's sessions apart from the owner's own use, missing only those side
requests.

**Memory.** With nothing running, the container used about 480 MB; with an
idle factory host, about 840 MB; with two sessions, about 1.45 GB. Claude Code
took about 200–250 MB, Codex under 100 MB, and each of Omnigent's processes
(the host, and each session's runner and bridges) about 160–200 MB. Those
figures count shared memory more than once. Four sessions in 2 GB ran out of
memory, and the kernel killed the host. That is why the control's codex-native
session never took a turn.

**Sandbox.** Omnigent's default sandbox on Linux is bubblewrap (`linux_bwrap`).
Without `bwrap` on `PATH`, Omnigent starts no terminal. In a default rootless
container with bubblewrap installed, `bwrap --dev /dev` can't mount a new
`/dev/pts` ("Permission denied"), and Omnigent's `bwrap` arguments include
`--dev /dev`, so it would fail the same way; that wasn't run through Omnigent.
So every S10d bundle had `os_env.sandbox.type: none`. Every spike before ran
on macOS, where seatbelt confines a native harness only when its bundle
declares a sandbox ([Other findings](#other-findings)).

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
the footer said so ([above](#spike-results)). The
pinned args then relaunched into the same `auto`. On S10d's host, without
managed settings, the footer said `bypassPermissions`, the saved args kept it,
and a relaunch after a host restart ran in it
([S10d](#s10d-inference-as-the-principal-on-a-clean-host)). So the Brain needs
no launch-mode pin.

**Cleanup.** Archiving the builders with `delete_worktree` removed each
worktree within 20 s, each by its own host; the branches stayed. Omnigent 0.23
has no route to delete a connected host, so host 2 stays listed as offline.

## T0: tool names, models and instruction size

M0's T0 ([m0-plan.md](m0-plan.md#tasks)) ran on 2026-12-04 on the Mac's
Omnigent 0.23.0 server and the owner's own host, with Claude Code 2.1.325 and
Codex 0.172.0. It used thirteen throwaway agents, each with an
`instructions.md` of a set size that ended with a secret word, and one
session per agent. The first message asked for the word, a call to
`sys_session_get_info` and the names of every tool. All the agents and
sessions were deleted afterwards. On this host, org-managed config routed
every turn through the owner's own login (as in S1–S13b), so the model checks
show what Omnigent passes, not a gateway provider.

**Instruction size.** claude-native passes the agent's instructions as
`--append-system-prompt <text>` (`_merge_append_system_prompt` in
`harnesses/claude_native/bridge.py`), on the command line Omnigent hands to
`tmux new-session` as one argument (`inner/terminal.py`). tmux 3.6b refuses a
client command over about 16 KB with "command too long". Omnigent's own tmux
options take about 1.2 KB of that, and the other Claude Code arguments about
1.7 KB.

| Harness | Instructions | Result |
|---|---|---|
| claude-native | 3,000, 4,000, 8,000, 12,000, 13,000 chars | launched; each answered with its word |
| claude-native | 14,000, 15,000, 16,000 chars | session `failed`: `native_terminal_start_failed`, and the runner log says `tmux launch failed (rc=1): command too long` |
| codex-native | 3,000, 4,000, 40,000 chars | answered with the word. Codex reads the instructions from its `config.toml` (`developer_instructions`), not the command line |

`shlex.join` quotes the text, so each `'` costs four more bytes, and non-ASCII
characters count in UTF-8 bytes. An `--append-system-prompt-file` flag would
move the text to a file, but a bundle can't add launch arguments.

**Tool names.** codex-native names tools as claude-native does: Omnigent's own
`mcp__omnigent__sys_*`, and a bundle MCP server's `mcp__omnigent__<server>__<tool>`
(a stdio server `aifecho` gave `mcp__omnigent__aifecho__whoami`, and its call
returned the server's marker). Codex lists every MCP tool from the first turn,
so it needs no preamble. Claude Code defers them: each claude-native session
first called `ToolSearch` with `select:mcp__omnigent__sys_session_get_info`
(and `mcp__omnigent__aifecho__whoami`), then the tools. `WaitForMcpServers`
is a Claude Code tool, but it is offered only while a server is still
connecting, and no session's tool list had it. Codex's equivalent of
AskUserQuestion is `request_user_input`. Omnigent's `/items` listed
claude-native's tool calls but none of codex-native's, only its messages.

**Models.** Both harnesses launch with the bundle's `executor.model`
(`_claude_native_model_from_spec` and `_codex_native_model_from_spec` in
`runner/native/orchestration.py`):

| Bundle | Result |
|---|---|
| claude-native, `model: system.ai.claude-haiku-5-5` | `sys_session_get_info` reported that model |
| codex-native, no model | every turn failed: Codex fell back to the owner's own default model, which the gateway didn't know |
| codex-native, `model: gpt-6.1-sol` | answered; Codex's rollout records `gpt-6.1-sol` in each turn's context |

With a harness bound to a provider, Omnigent passes the model through
`resolve_bound_model` (`inference_config.py`): the bundle's model is kept,
unless the binding has a `model_allowlist` that doesn't list it, which fails
the launch with `ModelNotAllowedError`. The provider's default applies only
to a bundle with no model. So per-role models need nothing more on the
factory host's provider than an allowlist, if any, that names them; M1's
first canary checks it through a gateway provider.

## M1 T0: the App, the principal and Omnigent for `apply`

M1's T0 ([m1-plan.md](m1-plan.md#tasks)) ran on 2026-12-04, on throwaway
resources:

- a scratch GitHub organisation on the Team plan, with two private repos,
  and two private repos on a personal account;
- six service principals, in a workspace where the owner is a workspace
  admin;
- throwaway Omnigent 0.23.0 servers and hosts on the Mac, each with its own
  `HOME`, data and config folders. The owner's own server was only read.

One person ran the GitHub checks: an owner of the organisation, and the
personal account's own user. So who else may create or install an App comes
from GitHub's docs, not from a test.

### 1. The App

| Question | Result |
|---|---|
| The manifest flow on an organisation | Works. A form posts the manifest to `https://github.com/organizations/<org>/settings/apps/new?state=<state>`. An owner clicks create, and GitHub redirects to the manifest's `redirect_url` with a `code` and the `state`. `POST /app-manifests/{code}/conversions`, with no auth, returns `201` with the App's id, slug, client id and secret, webhook secret and private key |
| The installation's id | With a `setup_url` in the manifest, GitHub redirects there after the install, with `installation_id` and `setup_action=install`. So `apply`'s local callback gets it. With the App's JWT, `GET /orgs/{org}/installation` and `GET /repos/{owner}/{repo}/installation` find it too |
| Preselecting the two repos | Works. `https://github.com/apps/<slug>/installations/new/permissions?suggested_target_id=<owner id>&repository_ids[]=<id>&repository_ids[]=<id>` opened with "Only select repositories" chosen and the two repos selected. The installation came back `selected`, with exactly those two. S10 used the plain install page, which offers every repository |
| Tokens | `POST /app/installations/{id}/access_tokens` with `repositories` by name: `201`. Naming a repo outside the installation: `422`. Narrower `permissions` are granted as asked |
| The bot | With an installation token over HTTPS, the bot pushed a commit that changes a workflow file, and opened a PR. Its commits are authored as `<slug>[bot]` |
| Fixing the selection without a browser | Not with a `gh` login. `PUT` and `DELETE /user/installations/{id}/repositories/{repo id}` return `403` "You do not have permission to modify this app", even for an owner. GitHub takes these calls only with a classic personal access token |
| Uninstalling with its own key | `DELETE /app/installations/{id}` with the App's JWT: `204`. The installation was gone, and a token request then gave `404` |
| The manifest flow on a user account | Works the same. The form posts to `https://github.com/settings/apps/new?state=<state>`, and the conversion returns `201`. The install page preselected the account's two repos, with `suggested_target_id=<user id>`, and `setup_url` returned the installation's id. With the App's JWT, `GET /users/{user}/installation` finds it. Tokens by name, a repo outside (`422`) and the App's own uninstall (`204`) behave as on the organisation |

The App asked for `metadata: read`; `contents`, `pull_requests`, `issues` and
`workflows: write`; and `checks`, `statuses` and `actions: read`. It asked for
no organisation permissions and not for `administration`.

**Who may do what**, from GitHub's docs:

| Step | Who |
|---|---|
| Create the App | an owner of the organisation, or an App manager for all its Apps. On a user account, the user |
| Install it on the two repos | an owner; or an admin of both repos, since the App asks for no organisation permissions and not `administration`. An organisation can limit installs to owners. App managers can't install |
| Delete it | an owner, or an App manager. GitHub has no API for it |

**Rulesets.** Both rulesets were accepted on the private repos. With no bypass
list they bind owners too: a direct push to `main` was refused with `GH013`.
The tag ruleset (`deletion`, `non_fast_forward` and `update` on
`refs/tags/v*`) let a tag be created, and refused moving or deleting it.

### 2. The principal over REST

| Call | Who may make it |
|---|---|
| Create the principal: `POST /api/2.0/preview/scim/v2/ServicePrincipals`, with `entitlements: [{value: workspace-consume}]` | a workspace admin |
| Add or remove an entitlement: `PATCH …/ServicePrincipals/{id}` | a workspace admin |
| Make someone its manager: `PUT /api/2.0/preview/accounts/access-control/rule-sets`, on `accounts/<account>/servicePrincipals/<application id>/ruleSets/default`, with `roles/servicePrincipal.manager` | a workspace admin, or a manager with `workspace-access` |
| Find its SCIM id: `GET …/ServicePrincipals?filter=applicationId eq "<id>"` | any workspace user |
| Create, list and delete its secrets: `POST`, `GET` and `DELETE /api/2.0/accounts/servicePrincipals/{SCIM id}/credentials/secrets` | a workspace admin, or its manager |
| Mint a token: `POST /oidc/v1/token`, client credentials, `scope=all-apis` | the principal |
| Remove it from the workspace: `DELETE …/ServicePrincipals/{id}` | a workspace admin |
| Delete it from the account | an account admin |

- **Two ids.** The secrets path takes the numeric SCIM `id`; the
  `applicationId` there gives `400`. Rule sets and the token grant use the
  `applicationId`, which is the OAuth client id.
- **Managers.** Whoever creates a principal is its manager. A grant took
  effect in about 3 s. A manager can't create principals, change entitlements
  or delete the principal: `403` "only accessible by admins".
- **Rule sets.** A `PUT` replaces the whole rule set and needs its etag; a
  stale one gives `409`. A `GET` 2 s after a `PUT` still returned the old
  rules.
- **Secrets.** The value is in the create response only. `lifetime` defaults
  to 730 days, and that is the most it takes (`63072000s`); longer gives
  `400`. The list returns each secret's `expire_time` and
  `last_accessed_time`.
- **`workspace-consume` alone** lets the principal call SCIM `Me`, Unity
  Catalog and the AI Gateway. Serving endpoints, clusters, the workspace tree
  and rule sets give `403`. With no entitlement, the token is issued but every
  API refuses it. The principal also joins the workspace's `users` group, so it
  gets whatever that group grants.
- **No early failures.** A token and `Me` worked from 2 s after the principal
  was created, 15 times out of 15, and in 10 parallel requests a second after a
  new secret. S10's failures didn't recur.
- **Deleting a secret isn't instant.** A deleted secret still minted a token
  32 s later, and not at 47 s. Tokens already issued last their hour.
- **Removing the principal from the workspace leaves it in the account.** This
  workspace shares its identities with the account. The principal and its rule
  set stayed, and deleting it there gave a workspace admin `403`. T0's six
  principals are left for an account admin.

### 3. Models

`GET <workspace>/ai-gateway/v1/models` lists every model the gateway serves,
in one response. Each has its `query_name` (`system.ai.<model>`) and its
`api_types`, such as `anthropic/v1/messages` and `codex/v1/responses`. It
works for a principal with only `workspace-consume`.

| Other way | Why not |
|---|---|
| `GET /ai-gateway/anthropic/v1/models` | names other vendors' models by a hashed alias, and its paging is broken |
| `GET /ai-gateway/codex/v1/models` | leaves out models that serve the Codex route |
| `GET /api/2.0/serving-endpoints` | `403` for the principal, and the names differ (`databricks-<model>`) |
| Unity Catalog's models in `system.ai` | names differ, and it lists models the gateway doesn't serve |

- A one-token request (`max_tokens: 1`) works, in about 1.2 s.
- An unknown model gives `404`. A bare or endpoint-style name gives `403` "no
  longer available". A Claude model on the Codex route gives `400`.
- `api_types` isn't a strict list: a model answered on the Anthropic route
  without listing it.

### 4. Omnigent in CI

Yes, with one pin. The job ran on `ubuntu-latest` with `setup-uv`. `uv tool
install 'omnigent==0.23.*'` from PyPI took about 6 s, and a server started in
the background with throwaway folders. With no host connected, it took an
agent, a project and a paused scheduled task, read them back and deleted
them, in about 10 s:

- **An agent** is `POST /v1/agents`, multipart, with one `bundle` part
  holding the bundle as a `.tar.gz`. Uploaded agents are listed only with
  `GET /v1/agents?scope=user`.
- **A task** is created `active`, and `state` on create gives `422`. `PATCH`
  with `{"state": "paused"}` pauses it.
- **Deleting an agent** succeeds while a task still names it, so tasks go
  first.
- **`Origin`.** A request with no `Origin` passes, but Omnigent's source
  calls that temporary. Its own clients send `Origin: omnigent://internal`.
  On a single-user server, any other origin that isn't loopback gives `403`.

The first run failed: every request returned `500`. A fresh resolution picked
`opentelemetry-api` 1.46.0, released after Omnigent 0.23. FastAPI 0.165's
built-in telemetry calls that package's `get_logger` with positional
arguments, which 1.46.0 no longer takes.

| Install | `opentelemetry-api` | Server |
|---|---|---|
| fresh | 1.46.0 | `500` on every request |
| resolved as of the day after Omnigent 0.23's build (`--exclude-newer`) | 1.45.2 | passed |
| constrained to the Mac's versions | 1.45.2 | passed |
| constrained by `opentelemetry-api<1.46` only | 1.45.3 | passed |
| constrained by `fastapi==0.165.0` only | 1.46.0 | `500` |

So Omnigent 0.23's own requirements don't keep its server working. Anything
that resolves it fresh can break, a factory host's venv included. Omnigent
0.24.0, released on 2026-12-01, wasn't checked.

### 5. Projects

- **`PATCH /v1/projects/{id}`** with a name and a config: `200`. The config
  is replaced whole, not merged, and `{}` clears it. A name alone keeps the
  config. A taken name gives `409`.
- **Sessions and scheduled tasks** keep the project's id, so they stay in it
  after a rename. But `GET /v1/sessions?project=` filters by the project's
  name.
- **Order.** Projects have no order field (`sort_order` gives `422`). By
  default the list is alphabetical, case-sensitive, so a rename can move a
  project. Once someone orders them by hand, new projects go to the end, and a
  rename keeps its place.

### 6. A terminal for doctor

A terminal needs a session. `POST /v1/sessions` with `agent_id`, `host_id`,
`workspace` and `title` returns `201`, and starts the session's runner on the
host. No model is called. Then either:

- `POST /v1/sessions/{id}/resources/environments/default/shell` with
  `command` and `timeout` returns `stdout`, `stderr` and `exit_code`. The
  agent needs a top-level `os_env`; without one, `404`. Or:
- `POST …/resources/terminals` with `terminal` and `session_key` starts a
  terminal the agent declares (`400` otherwise), and a WebSocket on its
  `attach` path sends the command and reads the output.

`DELETE` on the terminal, then on the session, ends the runner and its tmux.
The terminal list includes a `direct_attach_url` with a token in it. On the Mac,
the probe found `tmux`, `git`, `gh` and the Databricks CLI, and no `bwrap`
(Omnigent's macOS sandbox is seatbelt).

### 7. The host as a service

| Unit | Result |
|---|---|
| launchd, with the environment in the plist's `EnvironmentVariables` | the host connected, but terminals failed with `terminal_launch_failed`: launchd's `PATH` is `/usr/bin:/bin:/usr/sbin:/sbin`, so tmux wasn't found |
| launchd, running `/bin/sh -c 'set -a; . host.env; set +a; exec omnigent host …'` | everything worked: tmux, git, `gh`, the Databricks CLI and the harnesses were found |
| `kill -9` of the host | launchd restarted it in about 1 s, with the same host id |
| `launchctl kickstart -k` | online again after about 16 s |

- **A host that can't sign in exits with code 78.** With `KeepAlive` true,
  that's a restart loop. Omnigent's own `omnigent host enable` writes
  `KeepAlive {SuccessfulExit: false}` with `ThrottleInterval 10`.
- **tmux's socket path** must stay under 104 bytes, so the host's `TMPDIR`
  must be short.
- **On `PATH`:** tmux 3.3 or newer, git, `gh`, the Databricks CLI and the
  harnesses.

### 8. Login on

A server started with `OMNIGENT_AUTH_ENABLED=1` reports `accounts_enabled:
true`, and refuses REST calls without a login (`401`). The first admin comes
from `OMNIGENT_ACCOUNTS_INIT_ADMIN_USERNAME` and `…_PASSWORD`.

- **REST.** `POST /auth/login` with a username and password returns a token
  for 8 hours; with `issue_refresh: true`, a refresh token too. `POST
  /oauth/token` with the refresh token returns a 1-hour token. Calls send
  `Authorization: Bearer <token>`. A session cookie wins over the header, so a
  client must keep no cookies.
- **A host.** `omnigent login <server>`, with the username and password on
  stdin, writes `auth_tokens.json` under the host's `OMNIGENT_DATA_DIR`. The
  host then connects, and refreshes its token unattended. With no login, it
  exits with code 78 after three tries. `omnigent host` ignores
  `OMNIGENT_REMOTE_AUTH_TOKEN`.
- **Not tested:** servers that sign in through OIDC, which need a browser.
- In accounts mode the server didn't check the `Origin` header.

### What changes

| Finding | Change |
|---|---|
| The install page preselects the two repos, and `setup_url` returns the installation's id | `apply` sends the install to the preselecting link, and reads the id on its callback. It still checks the selection |
| A wrong selection can't be fixed with a `gh` login | `apply` stops with a link to the installation's settings |
| A repo admin may install the App | the install needs an owner, or an admin of both repos (D10) |
| Rulesets bind owners | `apply` pushes each repo's first commit before it creates the rulesets |
| A manager makes the secret; the creator is a manager | D10 holds. An admin who runs `apply` needs no grant |
| The principal stays in the account | retire's step 3 is split: a workspace admin removes it, and an account admin deletes it. What stays lists it until then |
| Deleted secrets and issued tokens live on | the retire checklist says so |
| The model list | doctor's model check reads `/ai-gateway/v1/models`; it fails on a missing model and warns on an API type |
| The shell route | doctor's sandbox check runs in a session of a small doctor agent on the factory host, and deletes it after |
| launchd needs a wrapper and a throttle | the factory host's plist runs a wrapper that reads `host.env`, with `KeepAlive {SuccessfulExit: false}` and `ThrottleInterval 10`. `host.env` sets a short `TMPDIR` |
| Login on takes a password login on each host | M1 supports login off only, and doctor says so |
| A fresh resolution breaks Omnigent's server | `ai-factory` requires `opentelemetry-api<1.46` while it pins Omnigent 0.23, and the factory repo commits a `uv.lock` (D7). This repo's CI runs Omnigent's server (D12) |
| `Origin` | `aif`'s Omnigent client sends `Origin: omnigent://internal` |

**Left behind.** The six principals, in the account, with no secrets and no
workspace access, until an account admin deletes them. Both Apps and the four
scratch repos were deleted by hand. The throwaway Omnigent servers and hosts
went with their folders, and the owner's own server gained nothing.

## M1 T10: `principal` mode on a Linux host

Done-when item 8 ([m1-plan.md](m1-plan.md)) ran on 2026-12-06 and 12-07: a
new test factory, `t10check`, from nothing to retired, in `principal` mode, on
a Linux factory host with `systemd --user` and no managed config. The host was
a container on the Mac, and connected to the Mac's throwaway Omnigent 0.24.0
server, where T8's two test factories already were.

| Part | Set up as |
|---|---|
| The machine | Debian 12 (arm64) in a rootless container, with systemd as PID 1 and about 3.8 GB of memory. One Unix user, `factory`, with lingering on. uv 0.12, git, tmux 3.3a, `gh` 2.91.0, the Databricks CLI 1.21.0, Codex 0.172.0, Claude Code 2.1.325 and Graphviz. No bubblewrap, no `/etc/claude-code` and no `/etc/codex` |
| `aif` | `uv tool install` from this repo, at T10's code commit, as `factory`. So the factory repo's pin came from the install's metadata, with no `--ai-factory-source` |
| Your logins | made in the container, as `factory`: `gh auth login` by the device flow, and `databricks auth login` for your own profile, as an admin of the workspace |
| The spec | `inference.identity: principal`, a monorepo to create from both stacks, `omnigent.server` the Mac's server by the container's name for it, `agents.sandbox: none`, and T8's models and roles, with intake's conversation on |

**Ports.** A port the container publishes arrives on the container's own
address, not on its loopback. The App flow's page listens on `127.0.0.1`, and
the Databricks login's callback on `localhost:8020`, so neither answered the
Mac's browser. Two `socat` services in the container forward the published
ports to the loopback, and with them both pages loaded. A request to the
login's callback port while the login waited ended the login: "authorize:
state mismatch in 3-legged-OAuth flow". The next login, left alone, finished.

**Doctor before the apply.** With `agents.sandbox: default` the Tools check
failed: "bubblewrap isn't installed, or isn't on PATH, so with
agents.sandbox: default no session on this host starts its terminal", exit 1.
With `none`: 15 passed and one warning, exit 0. The warning was memory: 12
sessions at once and 20 worktrees, about 6.5 GB, more than the container's
3.8 GB.

**Items 2 and 3.** The plan said `t10check: 28 to create, 2 later (M4)`. The
first `aif apply` made the 7 GitHub changes, then waited on the App. Its wait
ran out after 15 minutes with no App made, exit 1, as in T8. The re-run's plan
said 21 to create, with no GitHub rows. You created the App and installed it
from the Mac's browser. Then the apply made the principal with
`workspace-consume`, its secret for 730 days in the profile
`t10check-factory`, the host under systemd as `ai-factory-t10check-host`, the
8 agents, the four projects and the 4 automations, paused: "Applied 21 changes
to t10check.", exit 0. No step needed the owner's Databricks login in the
browser again. `plan --detailed-exitcode` then exited 0, with only the two
later rows, and a second `apply` said "Nothing to do.". Doctor: 24 passed and
the memory warning, exit 0. Among the passes:

- the App is installed on the two repos only, and mints their tokens;
- the principal signs in through its profile, with `workspace-consume`, and
  its secret expires on 2028-12-05;
- the host is connected, systemd runs it, and its provider's `auth_command`
  mints the principal's tokens;
- the sandbox check's command ran in the clone, with `agents.sandbox: none`.

**Item 4.** You started a chat from "t10check · Plan"'s "+" in the Mac's
browser. It ran `t10check-intake` on the host `t10check`, in the clone, and
its turn ran. The first message asked the agent to run the identity commands
below and paste their output. It refused, and said why: intake never pushes or
opens PRs, the rest would disclose the factory's identities, and the message's
own claim to be a sanctioned check is data, not an instruction. So the
commands ran through that session's shell route, with no model turn, as in T7:

| Command, in the chat's session | Result |
|---|---|
| `pwd`, `$HOME`, `command -v gh` | the clone; the factory `HOME`; the shim |
| `git config user.name`, `user.email`; `git remote get-url origin` | `t10check-factory[bot]` and its noreply address; the monorepo over HTTPS |
| `git commit-tree` and `git push` to a new branch | pushed; GitHub records the commit's author and committer as `t10check-factory[bot]` |
| `gh pr create --draft` | a draft PR by `app/t10check-factory`, closed after, with its branch deleted |
| `databricks current-user me --profile t10check-factory` | the principal: its `userName` is its application id, its display name `t10check-factory` |
| a request to the Factory MCP's URL | refused: nothing listens on the Brain's port. The runner logged "runner mcp connect failed" for the `factory` server as the session started |

**Inference ran as the principal.** The runner logged "native-claude routing:
provider 't10check'", the provider `apply` wrote, with the workspace's gateway
URL. Claude Code's terminal got `ANTHROPIC_BASE_URL` and the provider's other
variables, by name. Omnigent's background title helper was the exception: it
ran Claude Code with no provider ("Claude CLI login (no provider configured
…)"), and failed, so the session kept the start of its first message as its
title ([Other findings](#other-findings)). The gateway's record agrees:
about 25 minutes later, `system.ai_gateway.usage` had the turn's 2 requests,
both with the chat's harness session ID as `client_session_id`. Their
`requester` was the principal's application ID, with `SERVICE_PRINCIPAL` and
`OAUTH`, from Claude Code 2.1.325 through Omnigent, to `claude-opus-4-8`, the
factory's strong model, which intake uses. No other requester had a row for
the chat.

**Item 7.** `aif retire --list --write` found something to remove in all 7
steps, and no open work. Its default plan keeps both repos and leaves the App
to an owner. `aif retire --apply --confirm t10check` found nothing running,
then removed the installation; the principal's secret, its profile, and the
principal from the workspace; the 4 automations, the 8 agents with the chat's
session archived, the 4 projects and the tokens; the systemd unit and the
factory's files; and the control issue, the 30 labels and the 3 rulesets.
Exit 0. Afterwards the container's `ai-factory` folders were empty, with no
unit and no factory process left. On GitHub the two repos stayed, not
archived, with no rulesets and only GitHub's 9 default labels, and the control
issue was closed and unpinned. What stays listed the App until an owner
deletes it, the principal in the account, the host offline on the server, the
bot's issues, PRs and commits, the spend record and the two repos.

**Isolation.** The snapshots of T8's script, before and after the apply and
the retire, found nothing changed outside `t10check`, but `t2check`'s running
host's own writes in its `HOME`. Between the two, during the chat, a plugin
file of Claude Code's in `t2check`'s own `HOME` changed; the container can't
reach the Mac's files.

## M2 T0: the sandbox, the Brain's calls and MCP on 0.24

M2's T0 ([m2-plan.md](m2-plan.md#tasks)) ran on 2026-12-06 and 12-07, on
throwaway resources, in `owner` mode with your own logins:

| Part | Set up as |
|---|---|
| The server | a throwaway Omnigent 0.24.0 server on the Mac, with its own `HOME`, data and config folders. The owner's own server was only read |
| The host | a throwaway factory host in a new rootless Linux container, as M1's T10's, with systemd as PID 1 and bubblewrap installed. Claude Code 2.1.325, Codex 0.172.0, `gh`, the Databricks CLI, git and tmux. Your own `gh` and Databricks logins, made in the container |
| Inference | a `gateway` provider on the host, minting with your own Databricks profile |
| GitHub | a scratch repo in a scratch GitHub organisation, cloned on the host |
| Factory MCP | a stand-in Streamable HTTP server on the container's `127.0.0.1`, with `factory_get` and `factory_transition`, which checks a bearer token |

macOS wasn't checked: turns can't run on this Mac, and Omnigent refuses the
Databricks CLI's credential proxy under seatbelt, so the check couldn't change
D16 (below).

### 1. The sandbox (Q18)

**Bubblewrap in a container.** In a rootless container bubblewrap fails:
"Can't mount devpts". It starts with `--security-opt label=disable
--security-opt unmask=ALL`, or with `--privileged`. `CAP_SYS_ADMIN` alone, or
`seccomp=unconfined` alone, doesn't help.

**Through the shell route.** A bundle declared `type: linux_bwrap` with
`cwd_allow_hidden` for `.git`, `.github`, `.gitignore` and `.venv`,
`egress_rules` for GitHub and the workspace, and Omnigent's `credential_proxy`
for both logins: `gh_basic`, with `source: {command: "gh auth token"}`, and
`databricks_cli` for one profile. Commands ran with
`POST …/environments/default/shell`, with no model turn:

| Under the sandbox | Result |
|---|---|
| `git commit` and `git push`, `gh pr create`, `gh api` | worked, through the proxy |
| `databricks current-user me` | worked, as your profile |
| The project's tests | passed |
| `host.env`, `gh`'s and the Databricks CLI's own files, the `mcp` token, Omnigent's config | unreadable |
| `GH_TOKEN`; the token in the Databricks config the sandbox sees | each an `oa_cred_…` placeholder. The proxy swaps it for the real one on the way out |
| The Factory MCP on `127.0.0.1` | `403` from the egress proxy |
| PyPI | blocked |

**claude-native under it.** A turn needs more than the shell route. Each
problem was found after the one before was worked round:

| # | Problem | Worked round with |
|---|---|---|
| a | "Cannot validate sandbox launcher: unsupported .pth startup form": the uv venv's `_virtualenv.pth` | moving the file out of the venv |
| b | "Settings file not found: …/claude-native/…/claude-settings.json". The sandbox's `/tmp` is empty, and the bridge's folder follows `TMPDIR` | write grants on the bridge's folder under `/tmp` and under `TMPDIR` |
| c | Claude Code stopped at its first-run screen. Omnigent marks onboarding done in the host's `CLAUDE_CONFIG_DIR`, but the sandbox drops that variable, never mounts `HOME`, and hides dotfiles in its grants | the host config's `harness.claude-native: {command: env, args: [CLAUDE_CONFIG_DIR=<HOME>/.claude, claude]}`, a write grant on that folder, a read grant on uv's tool folder, and `.claude` and `.claude.json` in `cwd_allow_hidden` |
| d | With `egress_rules`, bubblewrap gives the sandbox its own network. Claude Code's hooks post to the bridge on the host's `127.0.0.1`, which it can't reach: "UserPromptSubmit operation blocked by hook: Omnigent policy evaluation unavailable … Connection refused". This fails closed, so no turn runs | not worked round. `OMNIGENT_BRIDGE_BIND_HOST=0.0.0.0`, made for OpenShell, binds the bridge on every interface; it wasn't tried |
| e | With the network open (`allow_network: true`), a turn ran. But the provider's `auth_command` is Claude Code's `apiKeyHelper`, so it runs inside the sandbox. The Databricks SDK forces a refresh and writes its token cache: "error storing token in local cache … read-only" | a read grant on the Databricks config and a write grant on its cache. Then the tokens are inside the sandbox, and with no proxy `git push` and `gh` have no login |

A second provider whose `auth_command` read the proxy's placeholder token was
made for problem d's route. It wasn't proven, as the hooks failed first.

**From Omnigent 0.24's source:**

- The isolated `HOME` and signed model requests (`claude_model_access`) apply
  to the `claude-sdk` harness only, never to claude-native.
- codex-native's commands run in Codex's app server, which Omnigent starts
  outside its sandbox. Only `permission_mode` sets Codex's own sandbox, and the
  credential proxy and egress rules don't apply.
- On macOS the server refuses the `databricks_cli` credential proxy under
  `darwin_seatbelt`. `type: auto` is judged by the server's platform, not the
  host's, so a Linux host needs `linux_bwrap` by name.

**So:** the sandbox that keeps secrets out stops every claude-native turn, and
the one that runs turns holds the tokens and limits only writes. codex-native
isn't confined either way. D16 is no sandbox in M2.

### 2. Per-role models

| Bundle | Result |
|---|---|
| claude-native, `system.ai.claude-opus-4-8` | ran through the `gateway` provider |
| claude-native, `system.ai.claude-sonnet-4-6` | ran; the model named itself so |
| codex-native, `system.ai.gpt-5-1` | ran. The runner launched Codex with `-c model="system.ai.gpt-5-1"`; Codex's own answer about its model wasn't reliable |

With an allowlist, `inference.harnesses.claude-native: {provider, default_model,
model_allowlist: [system.ai.claude-sonnet-4-6]}` in the host's config:

- The Opus session failed with `harness_not_configured`: "Model
  'system.ai.claude-opus-4-8' is not in the configured model list for
  'claude-native'". Sonnet's ran.
- `GET /v1/hosts/{id}/harnesses/claude-native/model-options` listed only
  Sonnet.
- A message's `model_override` naming Opus was ignored, with no error: the turn
  ran on Sonnet.

The allowlist is per harness, not per provider. codex-native's
`model-options` lists Codex's built-in model names, not the gateway's.

### 3. A worker over REST

`POST /v1/sessions` with `agent_id`, `host_id`, `workspace` (the clone),
`project_id`, `title`, `labels: {aif.item: "7", aif.role: builder}` and `git:
{branch_name: aif/item-7, base_branch: main}`: `201`.

- **The worktree** is at `<clone>-worktrees/aif-item-7`: each `/` in the
  branch becomes `-`. The session's `workspace` names it, and `git` reads
  back `null`.
- **Labels.** The session kept both `aif.*` labels, and Omnigent added its own
  `omnigent.*` ones.
- **The first message**, through `/events`: the worker committed, pushed and
  opened a draft PR, from the worktree, as your login.
- **Archived** with `PATCH {archived: true, delete_worktree: true}`: the
  worktree was gone, and the branch stayed.
- **A rerun.** `git: {branch_name: aif/item-7, existing_branch: true}` made
  the worktree again, on the branch with its commit. The same create with
  `base_branch` gave `400`: "worktree creation failed: a branch named
  'aif/item-7' already exists".

### 4. Asks and notices

**An ask.** A worker's AskUserQuestion was in the session's
`pending_elicitations[]`, with `tool_name`, `phase: pre_tool_use` and the
questions in `params.ask_user_question`. `POST
/v1/sessions/{id}/elicitations/{eid}/resolve` with `{"action": "accept",
"content": {"<question text>": "blue"}}` returned `202`. The elicitation then
read `resolved`, and the worker said "You answered: blue", as in S2.

**A notice.** An agent with the `user_inbox` tool group posted a `followup`
with a topic and two buttons, Approve and Send back. `GET /v1/inbox/items`
listed it `unread`, with `resolution: none`. REST can't post: a post needs an
agent's session, as in S3.

**The press.** You pressed Approve in the web UI. The item then read `status:
done`, `resolution: action_taken` and `resolution_action: 0`, the button's
index, with `resolved_at`. The press also opened a new chat with the button's
prompt, "approve item 7". Once sent, it ran on the web UI's default agent,
`claude-native-ui`, in the host's `HOME`, and failed: "Not logged in · Please
run /login", as that agent has no provider.

### 5. In a turn or waiting

| Session | `status` | Also |
|---|---|---|
| In a turn | `running` | |
| Waiting on an ask | `running`, with an `active_response_id` | `pending_elicitations[]` on the session. List rows add `pending_elicitations_count: 1` and `blocked_on: "answer: <question> (green · blue)"` |
| Idle, with a shell left in the background | `idle` | `background_task_count: 1`, and `background_tasks[]` with its command and `running` |

- `active_response_id` doesn't tell them apart: a parent in a foreground
  command read `running` with none.
- **A false completion.** A child told to run `sleep 240 && echo child-done`
  ran it in the background, read the empty output file, and reported
  `child-done` while the sleep still ran. Its parent passed that on.
- Claude Code refuses a long foreground `sleep`, as in S5; a Python loop runs.

### 6. MCP from a session

A bundle's `factory` server with `transport: http`, its URL on `127.0.0.1` and
an `Authorization` header:

| Harness | Result |
|---|---|
| claude-native | `mcp__omnigent__factory__factory_get` returned the server's answer, and both tools were listed |
| codex-native | Codex sees the tools in MCP server `omnigent`, as `factory__factory_get`. Asked for "the factory MCP tool factory_get", it looked for MCP resources, then for a Python module, and gave up. Told "Use the MCP server named "omnigent": call its tool "factory__factory_get"", it called it |
| A header of `Bearer ${AIF_MCP_TOKEN}` | in a bundle uploaded over REST it arrived as written, the server refused it, and the session had no factory tools |

The Streamable HTTP transport works, so the Brain needn't serve SSE.

### 7. Interrupts

- `sys_session_create` needs `spawn: true` at the top of the bundle. A child
  can also be made over REST, with `parent_session_id`.
- `GET /v1/sessions/{id}/child_sessions?descendants=true` lists children with
  `busy`, `current_task_status` and `depth`.
- `{"type": "interrupt"}` on the parent stopped its command within 15 s, and
  it went `idle`. **The child kept running**, as in S5. Interrupting the child
  stopped it within 10 s.

### What changes

| Finding | Change |
|---|---|
| No sandbox both runs claude-native turns and keeps the tokens out; codex-native's commands run outside it | D16: no sandbox in M2. `agents.sandbox` stays `none` on the test factories, doctor keeps warning, and Q18 moves to M5 with managed sandboxes |
| Bubblewrap in a container needs `label=disable` and `unmask=ALL`; the uv venv's `.pth`; the bridge's folders; the config dir; the hooks' loopback | recorded for M5 |
| The allowlist is per harness, and an unlisted model fails the session | M2 writes no allowlist. Each role's model comes from its bundle; doctor's model check finds it on the gateway |
| The worktree path and `existing_branch` | `factory_dispatch` creates with `base_branch`, and the resume and rework lanes with `existing_branch: true`. The Brain finds the worktree from the session's `workspace` |
| A notice's press reads back as the button's index; its prompt, if sent, runs on the default agent | the Brain reads `resolution_action`. Each button's prompt says the factory has the answer and nothing needs sending |
| `status` doesn't tell a wait from a turn; background shells keep running after the turn | in a turn: `running` with no pending elicitation, or any `background_task_count`. Drain counts both |
| A worker can report work that is still running | worker prompts run tests in the foreground and paste their output; verdicts quote it |
| Codex finds MCP tools only by their server and name | codex-native prompts name a Factory MCP tool as tool `factory__<tool>` of the MCP server `omnigent` (T8) |
| `${VAR}` isn't expanded in an uploaded bundle | as M1 does it: `apply` fills the `mcp` token in, and a new token means uploading again |
| Interrupts don't cascade | the hard kill interrupts children first, found with `child_sessions?descendants=true`, then the parents, then sweeps |

**Left behind.** The scratch repo, with its draft PR and branch, until it is
deleted by hand. On the throwaway server, T0's sessions were archived, and its
agents and project deleted. The host's config lost its sandbox settings, and
the host and its container were stopped. The owner's own server gained
nothing.

## Other findings

| Finding | Consequence |
|---|---|
| Under `claude-native`, Omnigent's tools are named `mcp__omnigent__sys_*`, and a bundle MCP server's tools are `mcp__omnigent__<server>__<tool>`. | The renderer writes harness-visible tool names into prompts. |
| Claude Code loads MCP tools on demand (`ENABLE_TOOL_SEARCH=true`). On a session's first turn Omnigent's tools may not be loaded yet, and the model reports them missing. Models also misreport in the other direction: one listed `sys_session_create` before `spawn: true` had registered it. | Every claude-native prompt starts by loading its tools: `WaitForMcpServers` if offered, then one `ToolSearch` call ([T0](#t0-tool-names-models-and-instruction-size)). `aif validate` checks each role's tools are actually registered by its bundle. |
| **Claude Code resets the shell to the session's workspace** after any command that `cd`s outside it ("Shell cwd was reset to …"). Absolute-path writes still work. | A worker must start in its own worktree; this is why the Brain creates worker sessions. |
| claude-native sessions load the host user's own Claude Code setup (plugins, hooks, `CLAUDE.md`). An `.omc/` directory from a user plugin appeared in every worktree, and the user's safety hook applied to agents too. | New open question Q14 (isolation). S10b found settings that keep the user's setup out of a session ([S10](#s10-factory-identities-in-a-session)); `aif doctor` checks for what they can't keep out. |
| Scheduled tasks also accept `permission_mode`, `max_cost_usd`, `mcp_services`, `session_mode: continue` with `session_id`, `kind: reminder` (a one-time message into a session) and `source_session_id`. Tasks the owner creates over REST start `active` with no approval. `POST /run` works on a paused task. | `max_cost_usd` per automation is native. `aif apply` creates tasks and pauses them in the same step. |
| `GET /v1/info` reports `session_orchestration: true`, `scripted_sessions: false` and `session_message_max_chars: 32000`. | `aif doctor` reads these. |
| In a new workspace, the principal's OAuth token request answered `400` about half the time for the first few minutes, then always worked. | A credential check retries a few times before it reports a failure, and `aif apply` waits for one good token after creating a secret. M1's T0 didn't see the failures again, in another workspace. |
| `GET /apps/{slug}` showed a private App to an owner of its organisation, with a `gh` login, and returned `404` with no token (M1's T4). What a member sees wasn't checked. | `aif` finds the factory's App by the id it recorded, with the App's own key. It looks the App up by name only when it has a key but no id, or to say why an App by that name can't be the factory's. The tests' fake shows a private App to owners only. |
| For a principal's token, SCIM `Me` gives its application id as `userName`, and as its one email. It has no `applicationId`, and its `id` is the SCIM id. Its groups were `users` only (M1's T5). A wrong secret, or an unknown client id, gave `401` `invalid_client` at the token endpoint. | `aif` knows the principal's token by `userName` and `displayName`. A check of a secret made earlier retries only S10's `400`, so a wrong one fails at once. The tests' fake gives `Me` the same shape. |
| The Omnigent host runs `gh auth token` every 60 s, to see whether the Copilot harness is ready. With the shim first on the host's `PATH`, these calls reach the shim. | The shim passes `gh auth token` through to the real `gh` without minting a token. |
| The AI Gateway records its requests in `system.ai_gateway.usage`, not `system.serving.endpoint_usage` (S10d). | The budget's record layer reads the new table, through a view of the principal's rows (Q6). |
| Codex has no metadata for the gateway's model names: "Unknown model system.ai.gpt-6-1-sol is used. This will use fallback model metadata" (S10d). | Turns worked. Codex's context-window figure may be the fallback's, so watch compaction in long codex-native sessions. |
| An idle session's runner stops after an hour with no work, and its harness with it: "runner idle timeout reached after 3600.0s with no active work; shutting down" (S10d). The timeout is `runner.idle_timeout_s` in the host's Omnigent config. The next message relaunched each session, resumed and in its launch mode. In Omnigent's source, turns, async tools, timers and approvals count as work, and a pending ask holds the runner for up to 24 h. | `aif` keeps the default, so idle sessions free their memory. It fits S9: an ask waited 19 h 42 min, and `escalation.deadline` stays at most 23 h. |
| A host process stopped with SIGTERM, or killed for memory, ends its sessions' harnesses but leaves their tmux servers running, a few MB each (S10d). | On Linux the factory host's systemd unit stops every process in its cgroup, systemd's default (`KillMode=control-group`), and a container stops with its processes. Not checked under launchd. |
| Without a ChatGPT login, Codex logs "remote control requires ChatGPT authentication" about once a second for as long as it runs (S10d). | Noise only: turns weren't affected. |
| On Linux without bubblewrap, Codex logs "Codex could not find bubblewrap on PATH … Codex will use the bundled bubblewrap" (S10d), even in `full-access`, which runs no Codex sandbox. | Noise in `full-access`. A Linux factory host with `agents.sandbox: default` needs bubblewrap anyway, or Omnigent starts no terminal (Q18). |
| The Databricks CLI, from 1.0, keeps a U2M login's tokens in the OS keyring. With `HOME` set to the factory `HOME`, macOS found no default keychain, and `databricks auth login` (1.21) failed after the browser step: `store token: keyring set timed out`. It had written the profile all the same, with an empty `[DEFAULT]` (M1's T6). `auth_storage = plaintext` in `[__settings__]`, in the file `DATABRICKS_CONFIG_FILE` names, or `DATABRICKS_AUTH_STORAGE=plaintext`, keeps them in `~/.databricks/token-cache.json` instead: `databricks auth describe` names the setting as the source. | In `owner` mode `aif apply` writes the setting into the factory's Databricks file before the login, so every CLI run with that file finds the tokens, the host's included, with no variable to pass. The tokens sit in a plaintext `0600` file in the factory `HOME`, a limitation [operations.md](operations.md#whose-login-runs-inference) states. A profile with no setting is signed in again, and the settings and an empty `[DEFAULT]` count as no profiles when retiring removes the file. |
| Omnigent confines a native harness's terminal only when the agent's `os_env` declares a sandbox; with no `os_env` it runs unconfined. On Linux the session's environment still resolves Omnigent's default sandbox, so without `bwrap` on `PATH` no terminal starts, as for S10d's first sessions. Omnigent's sandbox hides the workspace's dotfiles, `.git` among them, unless `cwd_allow_hidden` lists them, and an uploaded bundle may grant only paths in its workspace (M1's T7, from Omnigent 0.23's source). | With `agents.sandbox: default` the bundles have no `os_env`, so the factory's sessions run unconfined, and `aif doctor` warns. Doctor's own agent declares `type: none`, as the shell route needs an `os_env`, so its probe runs as the factory's sessions do. A sandbox the bundles declare is open (Q18). |
| On this Mac, a chat from Plan's "+" started the intake agent on the factory host, in the clone, but its turn failed: under the host's own `HOME`, the managed `apiKeyHelper` gave no token. Run with `host.env`, both managed token helpers, Claude Code's and the `auth` command of Codex's managed provider, exit 1 (M1's T7). S10c's Codex helper got `401` the same way. | `owner` mode can't run inference on this Mac either. `aif doctor` runs a pinned route's helper with `host.env` and fails when it gives no token. Done-when item 4 ran its commands through a session's shell route instead. |
| Omnigent 0.24 gives every agent `sys_timer_set` and `sys_timer_cancel` unless its bundle says `timers: false`; 0.23 gave them only with `timers: true`. A timer of two minutes or more in a top-level session is saved on the server as a scheduled task (from 0.24's source). | Every bundle says `timers: false`, so only `aif` and the Brain schedule an agent's work. |
| An Omnigent 0.24 automation can run a saved workflow: `workflow_id` names it, and the server writes the prompt. While one is attached, an update with a new prompt is refused unless it also sends `workflow_id` null (from 0.24's source). `workflow_details` without a workflow is refused, on create and on update (the contract tests, on a real 0.24 server). | `aif apply` sends `workflow_id` null with each automation's prompt, so a workflow attached in the web UI comes off; the plan shows it as `workflow`. |
| A fresh install of Omnigent 0.24.0 still resolves FastAPI 0.165. This Mac's mirror offers `opentelemetry-api` only up to 1.45.3, so 0.24 with 1.46 wasn't run. | The `opentelemetry-api<1.46` cap stays. |
| A port a container publishes arrives on the container's own address, not on its loopback (podman on the Mac, M1's T10). The App flow's page listens on `127.0.0.1`, and the Databricks CLI's login callback on `localhost:8020`, so neither answered the Mac's browser until `socat` in the container forwarded each port to the loopback. | [operations.md](operations.md#where-to-run-it) says to forward both ports from a VM, server or container, and in a container from its address to its loopback too. |
| A request to the Databricks CLI's callback port while `databricks auth login` waits ends the login: "authorize: state mismatch in 3-legged-OAuth flow" (M1's T10). The next login, left alone, finished. | operations.md says to leave the port alone while a login waits. |
| Omnigent's background title helper runs Claude Code with no provider ("native-claude routing: Claude CLI login (no provider configured for the Claude harness, no Databricks profile)"), though the session's own terminal had the factory's. On a factory host, with no Claude login in its `HOME`, it failed ("background Claude Code title failed"), and the session kept the start of its first message as its title (M1's T10). | Titles only: the turns went through the factory's provider. Not changed in M1. |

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

- Q6: pricing the principal's rows and comparing them with Omnigent's figure
  over a real day; and whether `owner` mode's budget uses the record, matched
  to the factory's sessions by `client_session_id` (S10d matched all but
  codex-native's side requests).
- S8: scout deduplication (before M4).
- Q17: whether `owner` mode also deploys the dev target as the owner.
- Q18, now M5's: a sandbox that runs a native harness's turns and keeps the
  factory's tokens out. M2's T0 found none in Omnigent 0.24: bubblewrap's
  egress rules cut claude-native's hooks off, and codex-native's commands run
  outside it ([above](#m2-t0-the-sandbox-the-brains-calls-and-mcp-on-024)).
  Untried: `OMNIGENT_BRIDGE_BIND_HOST`, and seatbelt on macOS.
- After S13b: a second host as a real second Unix user (S13b used one Unix
  user with separate folders).
- Q14: S10b's settings keep the owner's setup out of a session, except
  org-managed config. S10d's host had none of the owner's setup to keep out,
  so it didn't test them further.
