# Open questions and spikes

## Open questions

Each has a working assumption the other docs use until it is decided.

| # | Question | Options | Working assumption | Decide by |
|---|---|---|---|---|
| Q1 | How is the Brain page reached in v1? | localhost only; `tailscale serve` like mercury's dispatch app; Databricks App early | **Decided:** localhost only | decided 2026-12-01 |
| Q2 | Where does the Architect run? | an interactive Omnigent session (questions arrive in the Inbox); a terminal chat inside `aif` | **Decided:** an Omnigent session | decided 2026-12-01 |
| Q3 | Which monorepo stacks ship first? | Databricks Asset Bundle (Python); FastAPI Databricks App; dbt; TypeScript web app | the first two | M1 |
| Q4 | What is the canary issue? | a `/healthz` endpoint on the sample App; a job that writes one row to a dev table; both | `/healthz` plus a smoke job, so build, review, test and both deploys all run | M2 |
| Q5 | How do custom roles join the pipeline? | as checks and daily roles only; also their own lanes and states | checks and daily roles only in v1 | M4 |
| Q6 | How is spend measured for `limits.budget`? | Omnigent `/v1/usage`; Databricks AI Gateway usage tables; per-automation `max_cost_usd` (native on scheduled tasks) | three layers ([operations.md](operations.md#spend)): Omnigent `/v1/usage` live for the survey; the factory principal's rows in `system.serving.endpoint_usage`, reconciled hourly; an AI Gateway tokens-per-hour limit on the principal as a backstop. Running as its own principal is what makes the factory's usage separable. The system table is readable only by admins by default, so `aif apply` asks for a `SELECT` grant | M2 |
| Q7 | Which GitHub identity do agents use? | the owner's `gh` login (mercury); a factory GitHub App | a factory GitHub App from M2 ([operations.md](operations.md#identity-the-factory-acts-as-itself)): bot authorship, the owner can approve its PRs, nothing stops when a person's login expires, and its access is two repos. Installation tokens last an hour, so git uses a credential helper and `gh` a shim (S10) | M1 |
| Q8 | Close issues on merge or on release? | merge (`Closes #n`); release (`Refs #n`, the release agent closes) | merge | M2 |
| Q9 | In which order do review and test run? | review then test; test then review; both on the same head in parallel | review first (cheaper, catches design problems before a deploy) | M2 |
| Q10 | Should housekeeping be code instead of an agent? | janitor agent; janitor survey does it all in code | most of it in code inside `factory_survey(mode=janitor)`; worktrees are removed when the survey archives finished sessions; the janitor agent deletes stale `review/` and `test/` branches and reports | M2 |
| Q11 | Should the merge lane be code? | the release agent merges; the Brain merges ready PRs itself | the agent, as in mercury; revisit once the merge lane's failure modes are known | M2 |
| Q12 | Can the factory improve itself? | never; it files proposals on the factory repo for a human; `aif evolve` only | it may file factory-repo issues for a human (agents still never write factory code) | M5 |
| Q13 | Who answers when there are several directing humans? | the owner only; route by area (CODEOWNERS); round-robin | the owner only | M4 |
| Q14 | How are agent sessions kept apart from the host user's own Claude Code setup? claude-native sessions load the user's plugins, hooks and `CLAUDE.md` ([spike results](spike-results.md#other-findings)). | run as the owner and live with it; a dedicated Unix user for the factory; a factory-only Claude config directory, if Omnigent can pass one; a managed sandbox per worker (Q15) | a dedicated Unix user is recommended (it also narrows what an agent's shell can reach); v1 runs as the owner, `aif doctor` lists the user-level plugins and hooks it finds, and the monorepo's `.gitignore` gets the directories they write. A sandbox per worker, such as a microsandbox VM on the same host, would remove the problem (S12) | M2 |
| Q15 | Where do workers run? | one Omnigent host, a worktree each; several Omnigent hosts; Omnigent's managed sandboxes (Databricks Sandbox, microsandbox, Kubernetes, Modal, Daytona and others), one fresh sandbox and clone per worker | one host in v1 ([operations.md](operations.md#scaling)). Managed sandboxes are the planned path alongside the M5 App move, sooner if S12 shows it is easy. They need the Omnigent server and the Brain reachable from the sandbox (microsandbox runs on the host, so localhost works), cap a sandbox at 24 h on some providers, and clone a branch instead of creating a worktree | M5 |
| Q16 | How do staging and prod get deployed? | from the host, with each environment's profile; from GitHub Actions with workload identity federation, run by the release agent; by a human | GitHub Actions with federation ([operations.md](operations.md#environments-and-data)): agents run with full permissions, so no staging or prod credential sits on the host. A GitHub environment's protection rules can add a second prod gate | M4 |

## Spikes

Short experiments against the local Omnigent 0.23 server.

### Done

S1–S7 ran on 2026-12-01. Details, exact calls and the design changes they led
to are in [spike-results.md](spike-results.md).

| # | Question | Result |
|---|---|---|
| S1 | Which harness runs on the Databricks AI Gateway? | `claude-native` (default) and `codex-native` with `full-access` pass; `codex` and `claude-sdk` fail; `opencode-native` not run. Usage in Databricks not checked (Q6). |
| S2 | Can automation runs and their children ask the owner? | Yes. The ask is a pending elicitation listed in the Inbox page; the Brain can answer it over REST. It waits at most 24 h on claude-native. |
| S3 | What does `sys_user_inbox_post` do? | Posts a persistent Inbox item with links and up to 3 buttons; the Brain can poll which button was pressed. Only agent sessions can post. |
| S4 | Can a bundle reach the Factory MCP over HTTP, and does it learn the caller? | HTTP with static headers works (`${VAR}` is expanded when the agent is added). No session id arrives; agents pass it from `sys_session_get_info`. |
| S5 | How is a running session interrupted? | `POST /v1/sessions/{id}/events {"type": "interrupt"}` stops the turn and its processes. It doesn't reach children. |
| S6 | How should the foreman dispatch? | Every path works, but workers start in the foreman's workspace. Replaced by the Brain creating worker sessions. |
| S7 | What does an automation's `base_branch` do? | A fresh worktree per run, kept until an archive with `delete_worktree`. `POST /v1/sessions` with `git` gives workers their own worktree. |

### To run

| # | Question | Why it matters | Test | Pass | Fallback | Before |
|---|---|---|---|---|---|---|
| S8 | How does the scout avoid re-proposing the same work? | Duplicates waste the owner's triage time. | Run the scout three times over a week of real Slack and Jira data with `dedup_key` (a hash of the source link) plus a similarity check against open and dropped items. | Under one duplicate in ten proposals. | Raise the similarity threshold; cap proposals per source; let triage drop with "duplicate of #n". | M4 |
| S9 | Do long waits survive? | Worker asks wait up to `escalation.deadline`, and Inbox notices up to 3 days. S2 only waited 7 minutes. | Leave a worker's AskUserQuestion and an Inbox notice open for 13 h, restart the Omnigent server in between, then answer the ask over REST and press the notice's button. | The worker continues with the answer; the button press is readable. | Lower the maximum `escalation.deadline`; on a lost ask the Brain interrupts the worker and the resume lane starts a fresh one from the item's history. | M2 |
| S10 | Do the factory's own identities work inside a session? | The running factory must never fall back on a person's login. The principal's access tokens and the App's installation tokens both last an hour. | Run a claude-native and a codex-native session on the AI Gateway as the service principal's OAuth M2M profile for over an hour. In the same session, after the first installation token has expired, commit, push and open a PR through the git credential helper and the `gh` shim. | Inference keeps working past the hour; the push and the PR come from the App's bot; no person's token is read. | The Brain refreshes a token file every 30 minutes and the shim, the helper and the profile read from it. | M2 |
| S11 | Can the scout reach a source as the factory's principal? | Sources must not depend on a person's token that expires every few months. Omnigent sends only static MCP headers. | Register Slack (`m2m`) and one `u2m_shared` provider as Unity Catalog external MCP services. Run the scout with `aif mcp-bridge` stdio entries as the principal for over an hour; use `tools/list` as the health check, then revoke the credential. | Tool calls work past the hour; the revoked credential shows up as a clear error in the credential check. | Where a provider has no working connection, the scout skips that source and the interview says so. | M4 |
| S12 | Can a worker run in an Omnigent managed sandbox? | Isolation from the host and scale-out (Q14, Q15); full permissions are safer on a throwaway machine. | Turn on the server's `sandbox:` block with microsandbox on the host, and with Databricks Sandbox. Start one builder in each with `host_type: "managed"` and `workspace: <monorepo URL>#<branch>`. Check whether the factory's principal can own the Databricks sandbox (Omnigent's launcher acts as the Omnigent user who owns it), how git in the sandbox can use the App instead of a person's GitHub connection, and what happens when a sandbox hits its 24 h cap mid-item. | Both builders push a canary PR as the App; a builder whose sandbox stopped is resumed by the resume lane from its pushed branch. | Stay on worktrees; add Omnigent hosts to scale out. | M5 |
