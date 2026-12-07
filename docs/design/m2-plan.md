# M2 plan: the Brain, the pipeline and first light

**Status: draft, not yet reviewed.** So far it holds what M2 starts from: its
scope and done-when from the milestone table, what M1 left for it, the
questions it decides, and where its canary can run. The package layout,
commands, resources, tests, tasks (T0 first, the real-system checks) and
decisions (D1, D2, …) come next, once the [questions](#questions) are
answered. It is then reviewed as one PR, as M1's was.

M2 is the third milestone in [initializer.md](initializer.md#milestones). M1
creates a factory with every automation paused. M2 makes it run: the Brain
switches the automations on, the survey finds work, the Factory MCP tools
dispatch it, and release merges and tags it.

**Done when** (from the milestone table; the detailed list comes with the
tasks):

1. The canary issue goes from `ready` to `released` in a test org, acting
   only as the factory's identities: the App's bot on GitHub, and the
   factory's principal, or the owner's login in `owner` mode, for inference.
2. Every session it starts is filed in its phase's project.
3. Kill, drain and resume work.
4. A kill of one factory leaves a second one on the same server running.
5. This repo's CI is green.

## Scope

| In M2 | Not in M2 |
|---|---|
| The lifecycle and its states ([protocol.md](protocol.md#lifecycle)) | The Architect, recipes, `aif init` and `--quick` (M3) |
| The survey engine and the GitHub adapter | Intake: scout, intake agent, triage, clarifier, roadmap and goals (M4) |
| The Factory MCP tools with `factory_dispatch` ([protocol.md](protocol.md#factory-mcp-tools)) | Connections and `aif mcp-bridge` (M4) |
| Inbox notices ([protocol.md](protocol.md#asking-the-owner)) | Databricks environments: the tester on dev, the release train from staging to prod (M4) |
| Brain v1: its page, kill switch, REST API, loops and store, and status reasons ([brain.md](brain.md), [operations.md](operations.md#why-did-it-stop)) | The spend reconcile (M4) |
| Resource step 15, the Brain's service ([initializer.md](initializer.md#plan-and-apply)) | Jira, the Brain as a Databricks App, managed sandboxes, `aif evolve` (M5) |
| Credential checks and `aif apply --rotate` ([operations.md](operations.md#credential-health)) | |
| `aif status`, `list`, `drain`, `resume` and `diagnose` ([initializer.md](initializer.md#commands)) | |
| Release as merge + tag | |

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
- **A sandbox the bundles declare (Q18).** An idea, untested: each bundle
  declares a sandbox that allows the hidden files a clone needs (`.git`,
  `.github`, `.gitignore`). `aif` writes the read and write paths it grants
  into the factory host's Omnigent config, because an uploaded bundle may
  grant only paths in its own workspace. The App's key stays out of reach.
  Bubblewrap logs a warning when `.git` is allowed.

## Where the canary runs

Model turns as the factory need a host with no org-managed Claude Code or
Codex config that pins inference or turns bypass mode off. On the laptop the
spikes and M1 ran on, a turn under the factory host's own `HOME` fails in
both modes: the managed token helpers give it no token
([m1-plan.md](m1-plan.md#risks)). In M1, turns ran as the principal only on a
Linux container with systemd as its first process
([spike-results.md](spike-results.md#m1-t10-principal-mode-on-a-linux-host)).
So the canary, and any test that needs a real turn, runs on such a host. The
plan says which.

## Questions

These [open questions](open-questions.md#open-questions) are due by M2. The
first five need an answer before the tasks are written.

| # | Question | Working assumption | Still to settle |
|---|---|---|---|
| Q4 | What is the canary issue? | `/healthz` plus a smoke job, so build, review, test and both deploys run | Deploy environments and the tester on dev are M4, and M2's release is merge + tag. So either the canary deploys nothing in M2, or M2 takes the dev deploy from M4 |
| Q8 | Close issues on merge or on release? | merge (`Closes #n`) | |
| Q9 | In which order do review and test run? | review, then test | What the tester runs without a dev environment |
| Q10 | Should housekeeping be code? | most of it in code, in `factory_survey(mode=janitor)` | |
| Q11 | Should the merge lane be code? | the release agent merges | |
| Q6 | How is spend measured for `limits.budget`? | three layers ([operations.md](operations.md#spend)); the reconcile is M4 | Whether M2's budget check uses Omnigent's `/v1/usage` alone |
| Q14 | How are sessions kept apart from the host user's setup? | factory-only config on the factory host | Whether the canary's sessions show any of the host user's own setup |
| Q17 | Whose login runs inference? | decided: per factory | Whether `owner` mode also deploys the dev target as the owner; tied to Q4 |
| Q18 | Which sandbox do the sessions run in? | none on a container or VM host; elsewhere none yet, and `aif doctor` warns | The idea above, on macOS and Linux, with a worker's git, `gh` and Databricks CLI calls under it |

The survey modes are a point for the plan too. `factory_survey` has five:
`intake` and `clarify` belong to intake (M4), and `release` mode's train steps
are for staging and prod. M2 needs `tick`, `janitor` (Q10) and a `release`
mode that merges and tags.
