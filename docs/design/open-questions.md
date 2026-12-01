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
| Q6 | How is spend measured for `limits.budget`? | Omnigent `/v1/usage`; Databricks AI Gateway usage tables; per-automation `max_cost_usd` | Omnigent `/v1/usage` for the survey; Databricks tables for reporting | M2 |
| Q7 | Which GitHub identity do agents use? | the owner's `gh` login (mercury); a factory GitHub App | the owner's login in v1, an App by M4. An App separates agent and human authorship and allows scoped tokens | M2 |
| Q8 | Close issues on merge or on release? | merge (`Closes #n`); release (`Refs #n`, the release agent closes) | merge | M2 |
| Q9 | In which order do review and test run? | review then test; test then review; both on the same head in parallel | review first (cheaper, catches design problems before a deploy) | M2 |
| Q10 | Should housekeeping be code instead of an agent? | janitor agent; janitor survey does it all in code | most of it in code inside `factory_survey(mode=janitor)`; the agent only removes worktrees on the host and summarises | M2 |
| Q11 | Should the merge lane be code? | the release agent merges; the Brain merges ready PRs itself | the agent, as in mercury; revisit once the merge lane's failure modes are known | M2 |
| Q12 | Can the factory improve itself? | never; it files proposals on the factory repo for a human; `aif evolve` only | it may file factory-repo issues for a human (agents still never write factory code) | M5 |
| Q13 | Who answers when there are several directing humans? | the owner only; route by area (CODEOWNERS); round-robin | the owner only | M4 |

## Spikes

Short experiments against the local Omnigent 0.23 server. S1–S7 run before M2;
S8 before M4.

| # | Question | Why it matters | Test | Pass | Fallback |
|---|---|---|---|---|---|
| S1 | Does `claude-native` run on the Databricks AI Gateway? | The default harness and inference choice. Not every harness can use the gateway (cursor and antigravity can't). | A one-agent bundle with `executor.auth: databricks`; one turn that edits a file and runs a command, on `claude-native`, `claude-sdk`, `codex` and `opencode-native`. | A tool-using turn completes; usage appears in Databricks. | The first harness that passes becomes `inference.harness`. |
| S2 | Can sessions started by an automation, and their children, ask the owner? | The clarifier, triage and escalation asks depend on it, and Omnigent adds an "unattended run, don't ask" note to scheduled runs. | An automation whose agent asks one AskUserQuestion; then the same from a child created with `sys_session_create`. | The question shows in the Inbox, the session waits, and continues after the answer. | Asks become notices (S3) and answers come by `/answer` comments; the clarifier runs as a long-lived interactive session the owner opens. |
| S3 | What does `sys_user_inbox_post` do in 0.23? | A non-blocking way to tell the owner something (gate opened, kill triggered, release out). | Call it from a scheduled run; read the item in the Inbox; check its arguments. | A visible Inbox item, with a link, that needs no session to stay open. | Notices go only into signed comments and the Brain page. |
| S4 | Can a bundle reach the Factory MCP over HTTP, with a token from the environment, and can the server learn the caller's session? | Factory MCP is how every agent changes state. | An echo MCP server declared in `tools/mcp/factory.yaml` with an env-expanded header; log the headers it receives. | Calls arrive with the token; ideally with a session id header. | Agents pass `session_id` as an argument (the design already does this). |
| S5 | How is a running session interrupted over REST? | The hard kill and clearing stale asks. | Find the route behind the SDK's `interrupt`; interrupt a session mid-tool-call, including child sessions and their shell processes. | The harness stops, children stop, the session can be resumed. | Hard kill pauses automations and archives sessions; processes are stopped on the host by the Brain. |
| S6 | Should the foreman dispatch with `sys_session_send` or `sys_session_create(placement=same_host)`? | Mercury lost backgrounded jobs when a turn ended and guessed argument shapes. | Dispatch two workers each way from a scheduled foreman that ends its turn at once. | Workers outlive the foreman's turn, carry `created_by_session_id`, and their sessions show the right agent. | Use whichever passes; pin its exact arguments in the survey's `dispatch` block. |
| S7 | What does an automation's `base_branch` do? | Scout and janitor runs could get a fresh worktree each time instead of sharing the clone. | Create an automation with `base_branch`; inspect the run's working directory and what is left after it. | A fresh worktree per run, cleaned up or listable through `/v1/hosts/{id}/worktrees`. | Agents create worktrees themselves, as builders do. |
| S8 | How does the scout avoid re-proposing the same work? | Duplicates waste the owner's triage time. | Run the scout three times over a week of real Slack and Jira data with `dedup_key` (a hash of the source link) plus a similarity check against open and dropped items. | Under one duplicate in ten proposals. | Raise the similarity threshold; cap proposals per source; let triage drop with "duplicate of #n". |
