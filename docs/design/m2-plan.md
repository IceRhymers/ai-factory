# M2 plan: the Brain, the pipeline and first light

**Status: draft, not yet reviewed.** The questions M2 decides were answered
on 2026-12-06 ([below](#questions)). Still to write: the package layout,
commands, resources, machine paths, tests, tasks (T0 first, the real-system
checks), decisions (D1, D2, …) and risks. It is then reviewed as one PR, as
M1's was.

M2 is the third milestone in [initializer.md](initializer.md#milestones). M1
creates a factory with every automation paused. M2 makes it run: the Brain
switches the automations on, the survey finds work, the Factory MCP tools
dispatch it, and release merges and tags it.

**Done when** (from the milestone table; the detailed list comes with the
tasks):

1. The canary issue, a `/healthz` endpoint on the sample App
   ([Q4](#questions)), goes from `ready` to `released` in a test org. It is
   built, reviewed, tested at its head with no deploy, merged by the release
   agent and tagged. Every step acts only as the factory's identities: the
   App's bot on GitHub, and the factory's principal for inference.
2. Every session it starts is filed in its phase's project.
3. Kill, drain and resume work.
4. A kill of one factory leaves a second one on the same server running.
5. This repo's CI is green.

Items 1 to 4 run on a Linux host ([below](#where-the-canary-runs)).

## Scope

| In M2 | Not in M2 |
|---|---|
| The lifecycle and its states ([protocol.md](protocol.md#lifecycle)) | The Architect, recipes, `aif init` and `--quick` (M3) |
| The survey engine in `tick`, `janitor` and `release` modes, and the GitHub adapter | The `intake` and `clarify` modes, with the rest of intake: scout, intake agent, triage, clarifier, roadmap and goals (M4) |
| The Factory MCP tools with `factory_dispatch` ([protocol.md](protocol.md#factory-mcp-tools)) | Connections and `aif mcp-bridge` (M4) |
| Inbox notices ([protocol.md](protocol.md#asking-the-owner)) | Databricks environments: the tester on dev, the smoke job, and the release train from staging to prod (M4, Q4) |
| Brain v1: its page, kill switch, REST API, loops and store, and status reasons ([brain.md](brain.md), [operations.md](operations.md#why-did-it-stop)) | The budget: the survey's check, the spend reconcile and the gateway limit (M4, Q6) |
| Resource step 15, the Brain's service ([initializer.md](initializer.md#plan-and-apply)) | Jira, the Brain as a Databricks App, managed sandboxes, `aif evolve` (M5) |
| Credential checks and `aif apply --rotate` ([operations.md](operations.md#credential-health)) | |
| `aif status`, `list`, `drain`, `resume` and `diagnose` ([initializer.md](initializer.md#commands)) | |
| Release as merge + tag: the release train with no `release.environments` ([protocol.md](protocol.md#autonomy-gates)) | |
| A test check with no environment: the tester runs the tests at the PR head in its worktree (Q4) | |
| A sandbox the bundles declare, if T0 shows it works (Q18) | |

## What M1 left for M2

- **The Brain.** Step 15 was left out (M1's D4b). M1 writes what the bundles
  and `aif list` need from it: the `mcp` and `control` tokens and the
  registration `factory.json`. Until the Brain serves them, an agent's
  Factory MCP tools fail, as M1's done-when item 4 showed.
- **Drain before a restart.** When the factory host's venv, environment,
  Omnigent config or unit changes, M1's `apply` restarts the host at once. M2
  drains it first ([m1-plan.md](m1-plan.md#resources), step 11).
- **Retire's open work.** `aif retire --list` lists open issues, open PRs and
  sessions in a turn. The Brain's notices, questions and release gates join
  them in M2 ([m1-plan.md](m1-plan.md#the-retire-plan)).
- **The prompts.** M0 checked their structure only. The canary is their
  first real test, and they will change ([m0-plan.md](m0-plan.md#risks)).
- **Per-role models.** A bundle's model must be on the gateway provider's
  allowlist, if it has one. The first canary checks this through a `gateway`
  provider
  ([spike-results.md](spike-results.md#t0-tool-names-models-and-instruction-size)).
- **The Databricks profile name.** Omnigent strips
  `DATABRICKS_CONFIG_PROFILE` from sessions, and the bundles don't tell
  agents which profile to pass to `--profile`. The harness preamble names
  it.
- **A sandbox the bundles declare (Q18).** An idea, untested, which T0 tries:
  each bundle declares a sandbox that allows the hidden files a clone needs
  (`.git`, `.github`, `.gitignore`). `aif` writes the read and write paths it
  grants into the factory host's Omnigent config, because an uploaded bundle
  may grant only paths in its own workspace. The App's key stays out of
  reach. Bubblewrap logs a warning when `.git` is allowed.

## Where the canary runs

Model turns as the factory need a host with no org-managed Claude Code or
Codex config that pins inference or turns bypass mode off. On the laptop the
spikes and M1 ran on, a turn under the factory host's own `HOME` fails in
both modes: the managed token helpers give it no token
([m1-plan.md](m1-plan.md#risks)). In M1, turns ran as the principal only on a
Linux container with systemd as its first process
([spike-results.md](spike-results.md#m1-t10-principal-mode-on-a-linux-host)).

So done-when items 1 to 4 run on such a container: two new test factories in
`principal` mode, each with its own factory host, on one Omnigent server.
Both factories' sessions need memory: in S10d, four sessions ran out of it in
2 GB.

## Questions

The [open questions](open-questions.md#open-questions) due by M2, as
answered on 2026-12-06:

| # | Question | Decided |
|---|---|---|
| Q4 | What is the canary issue? | `/healthz` on the sample App, with its test. Its test check runs the tests at the PR head in the tester's worktree, with no deploy. The smoke job and the dev deploy come with M4's environments |
| Q8 | Close issues on merge or on release? | on merge (`Closes #n`), the spec's default `close_on: merge` |
| Q9 | In which order do review and test run? | review, then test, as the lifecycle has it |
| Q10 | Should housekeeping be code? | as assumed: the janitor survey does the repairs in code; the janitor agent deletes stale `review/` and `test/` branches and reports |
| Q11 | Should the merge lane be code? | no: the release agent merges, as the merge lane has it. Revisit once its failure modes are known |
| Q6 | How is spend measured for `limits.budget`? | not in M2: M2 has no budget check. The survey's check, the reconcile and the gateway limit come together in M4, and Q6 is decided then |
| Q18 | Which sandbox do the sessions run in? | T0 tries the idea above, on macOS and on Linux, with a worker's git, `gh` and Databricks CLI calls under it. If it works, M2 builds it. If not, `aif doctor` keeps warning, and Q18 moves to M5 with managed sandboxes |
| Q17 | Whose login runs inference? | still open: whether `owner` mode also deploys the dev target as the owner. M2 deploys nothing, so it is due by M4 |
| Q14 | How are sessions kept apart from the host user's setup? | as M1 left it: factory-only config on each factory host. The done-when run checks the canary's sessions for any of the host user's own setup |

## Points for the rest of the plan

- **Filing the canary.** First light is `aif init`'s step 8
  ([initializer.md](initializer.md#steps-of-aif-init)), and `aif init` is M3.
  M2 needs its own way to file the canary, `ready` with `factory:priority`.
- **The tester with no environment.** The schema already lets a test check
  leave out `environment`, but the tester's prompt then says to deploy to the
  environment the check names. M2 gives it a branch that runs the changed
  projects' tests at the head, with nothing to deploy or tear down.
- **`limits.budget` with no budget check.** Whether `plan` shows it as
  "later (M4)", as M1 did with M4's resources, and what `aif status` shows in
  place of today's spend.
- **Issues people file.** An issue a directing human files starts in
  `clarifying`, which only the clarifier leaves, and the clarifier is M4. In
  M2 a directing human labels it `factory:ready` to skip clarification
  ([protocol.md](protocol.md#intake-routing)).
- **The test factories' spec.** No `release.environments`; a review check and
  a test check with no environment; `agents.sandbox: none` on the container,
  unless T0's sandbox works there.
