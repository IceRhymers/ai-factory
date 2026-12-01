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
| Q6 | How is spend measured for `limits.budget`? | Omnigent `/v1/usage`; Databricks AI Gateway usage tables; per-automation `max_cost_usd` (native on scheduled tasks) | Omnigent `/v1/usage` for the survey; Databricks tables for reporting. S1 didn't check that gateway usage is visible per factory | M2 |
| Q7 | Which GitHub identity do agents use? | the owner's `gh` login (mercury); a factory GitHub App | the owner's login in v1, an App by M4. An App separates agent and human authorship and allows scoped tokens | M2 |
| Q8 | Close issues on merge or on release? | merge (`Closes #n`); release (`Refs #n`, the release agent closes) | merge | M2 |
| Q9 | In which order do review and test run? | review then test; test then review; both on the same head in parallel | review first (cheaper, catches design problems before a deploy) | M2 |
| Q10 | Should housekeeping be code instead of an agent? | janitor agent; janitor survey does it all in code | most of it in code inside `factory_survey(mode=janitor)`; the agent only removes worktrees on the host and summarises | M2 |
| Q11 | Should the merge lane be code? | the release agent merges; the Brain merges ready PRs itself | the agent, as in mercury; revisit once the merge lane's failure modes are known | M2 |
| Q12 | Can the factory improve itself? | never; it files proposals on the factory repo for a human; `aif evolve` only | it may file factory-repo issues for a human (agents still never write factory code) | M5 |
| Q13 | Who answers when there are several directing humans? | the owner only; route by area (CODEOWNERS); round-robin | the owner only | M4 |
| Q14 | How are agent sessions kept apart from the host user's own Claude Code setup? claude-native sessions load the user's plugins, hooks and `CLAUDE.md` ([spike results](spike-results.md#other-findings)). | run as the owner and live with it; a dedicated Unix user for the factory; a factory-only Claude config directory, if Omnigent can pass one | a dedicated Unix user is recommended (it also narrows what an agent's shell can reach); v1 runs as the owner, `aif doctor` lists the user-level plugins and hooks it finds, and the monorepo's `.gitignore` gets the directories they write | M2 |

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
