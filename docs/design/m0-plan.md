# M0 plan: spec, catalog, rendering and `aif validate`

**Status: accepted, 2026-12-03**, with decisions 1–8 as proposed. T0 then
changed decision 1: an agent gets the parts of `PROTOCOL.md` its role needs,
not the whole file ([below](#decisions)).

M0 is the first milestone in
[initializer.md](initializer.md#milestones). It turns `factory.yaml` into the
files a factory runs on, and checks them. It creates nothing on GitHub,
Databricks or Omnigent; that is M1.

**Done when** a hand-written spec renders bundles that Omnigent's loader
accepts. In detail:

1. `aif validate` passes on the annotated example in
   [factory-spec.md](factory-spec.md#annotated-example), copied verbatim into
   `examples/acme/factory.yaml`, and on the other sample specs (below).
2. `aif render` writes the generated files for each sample spec, on both
   harnesses.
3. Every rendered bundle passes the pinned Omnigent's `validate_agent_bundle`,
   the check `POST /v1/agents` runs, and `aif`'s own bundle checks.
4. Every invalid fixture fails with its rule number and its path in the spec.
5. This repo's CI is green: lint, types, tests.

## Scope

| In M0 | Not in M0 |
|---|---|
| The FactorySpec as pydantic models, with JSON Schema export | `aif doctor`, `plan`, `apply` and everything they create (M1) |
| Validation rules 1–18, `aif validate` and `--json` | Monorepo stacks and the monorepo's files: `AGENTS.md`, issue forms, `ci.yml`, `deploy.yml` (M1, with the stacks, Q3) |
| The catalog: twelve roles (`role.yaml` and a Jinja prompt each), five automation prompts, `protocol.md.j2` | The Brain, the Factory MCP server, the survey engine and the tracker adapter (M2). M0 has only the list of Factory MCP tool names, which the Brain will share |
| Rendering: `PROTOCOL.md`, `bundles/`, automations, `pipeline.svg`, the factory repo's `check.yml` | Recipes, the Architect and `aif init` (M3) |
| `runtime/lifecycle.py`: states, edges, lanes, as data. Rules 2 and 11 need it; the Brain uses it in M2 | `aif mcp-bridge` itself (M4). M0 renders the scout's bridge entries, which name it |
| | Guardrail packs (no milestone yet), the Jira tracker (M5) |

Fields for later milestones parse, but fail validation with "not supported
yet": `tracker.kind: jira` and a non-empty `agents.guardrails`.
`agents.policies` is a mapping of Omnigent policies by name, as Omnigent's
`guardrails.policies` takes them. It passes through to every bundle, and
Omnigent's loader checks it.

## Package layout

This follows the planned layout in
[initializer.md](initializer.md#this-repos-layout-planned). M0 creates only
these parts:

```
pyproject.toml          uv; console script `aif`; Python 3.12, as Omnigent
src/ai_factory/
  cli/                  Typer app: validate, render, schema
  spec/
    model.py            pydantic models, extra="forbid"; Duration, Percent, Slug, RRule types
    load.py             reads YAML with line numbers (ruamel.yaml), builds the model
    rules.py            rules 2–18, each a function: spec → issues
    schema.py           JSON Schema export
  catalog/
    roles/<role>/       role.yaml and prompt.md.j2, one directory per role
    automations/        <key>.md.j2, one per automation key
    protocol.md.j2
    workflows/          check.yml.j2
    load.py             reads role.yaml into typed metadata
  render/
    context.py          spec + catalog → resolved roles: harness, model, project, tools
    jinja.py            sandboxed environment, StrictUndefined, the tool() helper
    bundle.py           a typed bundle model → config.yaml, instructions.md, tools/mcp/*.yaml
    automations.py      automations/<key>.yaml
    pipeline.py         DOT, then SVG through Graphviz
    tree.py             the header and YAML; writes the generated files, --check compares them
    files.py            every generated file, and the full check: rules 1–18 with 13
    omnigent_check.py   rule 13: Omnigent's loader and tool list, behind one module
  runtime/
    lifecycle.py        states, edges, lanes (data only in M0)
tests/
  fixtures/specs/       valid/*.yaml; invalid/<rule>-<case>.yaml, each naming its expected issues
  golden/<spec>/        the rendered tree for each sample spec but acme
examples/acme/          the annotated example, as a factory repo would hold it
```

Dependencies: Typer, pydantic 2, ruamel.yaml, Jinja2, python-dateutil (for
RRULEs) and `omnigent>=0.24,<0.25`. Graphviz is optional, for the SVG.

## Commands

| Command | Does | Exit codes |
|---|---|---|
| `aif validate [--json]` | Loads `factory.yaml`, checks rules 1–18, then renders the tree in memory and checks the bundles (rule 13). Never writes to the repo | 0 valid, 1 invalid, 2 can't read the spec |
| `aif render [--check]` | Checks the spec as `aif validate` does, then writes the generated files (below) into the factory repo. `--check` writes nothing and fails if a committed file differs from a fresh render | 0, 1 stale (`--check`), 2 invalid spec |
| `aif schema` | Prints the FactorySpec's JSON Schema | 0 |

`aif render` and `aif schema` are new; see [Decisions](#decisions). Both
`validate` and `render` take `--spec <path>`, default `factory.yaml`; the
factory repo is the directory it is in. Results go to stdout, and
`validate`'s issues are its result; `render`'s issues, and warnings and
errors, go to stderr.

Rule 13 runs only once rules 1–18 pass, since it needs the bundles rendered.
A template that can't render, such as an overlay that is missing or calls
`tool()` for a tool its role lacks, is a rule 13 issue at the overlay's or
prompt's path in the spec.

`--json` prints:

```json
{"valid": false,
 "issues": [{"rule": 3, "path": "pipeline.checks[1].role", "line": 91,
             "message": "a check's role can't be builder",
             "fix": "use reviewer or a custom role with wiring: check"}]}
```

Every issue has a rule number, a spec path and a line. The Architect (M3) runs
`aif validate --json` until the spec is valid, so the message and the fix are
written for an agent as much as for a person. A spec that can't be read
(exit 2) prints `{"valid": false, "error": {"message": …, "line": …},
"issues": []}`.

## The spec

- **Closed models.** Every model sets `extra="forbid"`, so an unknown key is
  rule 1 with its path. Defaults live in the models, not in the templates.
- **Types.** `Duration` takes `30m`, `12h`, `3d`. `Percent` takes `80%`.
  `Slug` is lowercase, at most 20 characters for `factory.name`. `RRule` is
  one line of `KEY=value` parts; rule 6 checks the rest. `timezone` must be an
  IANA zone.
- **Rule 6** (at most every 10 minutes) asks Omnigent's validator, which
  checks a day of fires from a fixed UTC start. It then expands the RRULE over
  14 days with python-dateutil, from the same start, and checks the smallest
  gap, so `BYDAY`, `BYHOUR` and `BYMINUTE` lists are covered. It uses UTC, not
  `factory.timezone`: Omnigent's verdict doesn't depend on the zone, and a
  check in local time refuses rules Omnigent accepts, such as
  `FREQ=MINUTELY;INTERVAL=13` on the day the clocks change.
- **Rules 2 and 11** read `runtime/lifecycle.py`. A test compares it with the
  state table in [protocol.md](protocol.md#lifecycle), so the doc and the code
  can't drift apart.
- **The example stays true.** A test extracts the YAML block from
  [factory-spec.md](factory-spec.md#annotated-example) and validates it.
- **JSON Schema.** `aif schema` prints it, and the repo commits
  `schema/factory-spec.v1.json`; a test fails if it is stale. Editors can then
  check `factory.yaml` as it is typed.

## The catalog

Each role directory holds `role.yaml` and `prompt.md.j2`. The prompts are
mercury's, made generic: the rules in prompt text become Factory MCP calls
([protocol.md](protocol.md#factory-mcp-tools)), and the repo names, paths and
shell scripts become spec values.

| Role | Project | Runs from | Starts from |
|---|---|---|---|
| foreman | Operations | `tick` | mercury's foreman, cut to the five steps in [Lanes](protocol.md#lanes) |
| builder | Build | build, rework, conflict, resume lanes | mercury's builder |
| reviewer | Review | review lane | mercury's reviewer |
| tester | Review | test lane | new |
| ci_medic | Build | ci_fix lane | mercury's ci_medic |
| release | Operations | merge lane; `release` | mercury's release |
| clarifier | Plan | `clarify` | mercury's clarifier |
| intake | Plan | a chat in the Plan project | new |
| scout | Plan | `intake` | parts of mercury's analyst |
| product | Plan | groom lane | mercury's product |
| janitor | Operations | `janitor` | mercury's janitor |
| docs | Build | daily lane | mercury's docs |

Custom roles have no `role.yaml`: the renderer builds their metadata from the
spec, as a check role (Review, verdict tools) or a daily role (Build).

`role.yaml`, for the builder:

```yaml
name: builder
description: Implements one item test-first in its worktree and opens a PR
project: build
lanes: [build, rework, conflict, resume]
transitions:
  - {from: building, to: in-review}
asks: true                # may ask the owner with the harness's ask tool
tools:
  factory: [factory_unclaim, factory_get, factory_transition, factory_escalate, factory_answer]
protocol: [principles, items, sessions, checks, asking-the-owner, factory-mcp-tools]
defaults: {model: strong, max_concurrent: 2}
```

`protocol` names the `PROTOCOL.md` sections that end the role's instructions.

The Brain enforces `transitions` in M2. Each role's `tools` list comes from the
callers column of the Factory MCP tool table; a test checks the two match.

The prompts are first drafts. M0 tests their structure: they render, they name
only registered tools, and they never edit `factory:*` labels themselves (a
lint for `--add-label` and `--remove-label` with `factory:`). Their behaviour
is tested in M2, when the canary runs.

## Rendering

`aif render` writes these files into the factory repo. Each starts with a
"generated by ai-factory <version>; don't edit" line:

| File | From |
|---|---|
| `PROTOCOL.md` | `protocol.md.j2` and the spec |
| `bundles/<role>/config.yaml`, `instructions.md`, `tools/mcp/*.yaml` | the role's template, its overlay, `PROTOCOL.md` and the spec |
| `automations/<key>.yaml` | the automation's template, or the prompt the spec names, and the spec (below) |
| `docs/pipeline.dot`, `docs/pipeline.svg` | the spec: the intake modes that are on, the states items can reach, the checks in `in-review` and `testing`, the gates with their modes (the ones that aren't `auto` in orange), and the lanes with their roles, disabled roles in grey. The SVG only when Graphviz is installed |
| `.github/workflows/check.yml` | `aif validate` and `aif render --check` on every PR. M1 adds `aif plan --detailed-exitcode` |

A bundle is rendered for every role the spec lists, even with
`enabled: false`, since a disabled role keeps its installed bundle
([runtime fields](factory-spec.md#runtime-and-structural-fields)). A role the
spec leaves out gets none.

**Prompt templates.** Jinja runs sandboxed with `StrictUndefined`, so a
misspelt variable fails the render, and immutable, so a template can't change
the spec. Prompts never spell a tool name out: they call
`tool("factory_verdict")`, which writes the name the harness shows, and fails
for a tool the role lacks. Overlays and custom prompts go through the same
environment, so they can use `tool()` too; literal `{{` needs `{% raw %}`.

**PROTOCOL.md** is rendered once for people, with tools by their short names,
and once per role. A role keeps only the sections its `role.yaml` lists, cut
from its own render, so they name its tools as its harness shows them. There,
`tool()` writes a marker for a tool the role lacks instead of failing, and the
render fails only if a marker is in a section the role keeps.

**The generated line.** Markdown files start with it as an HTML comment, then
a blank line; YAML files as a `#` comment; DOT as a `//` comment; the SVG as
an XML comment straight after its `<?xml …?>` declaration, which must come
first. `instructions.md` has none, since the harness reads it verbatim and
the preamble must come first.

**Automations.** Each file holds what `aif apply` sends to
`POST /v1/scheduled-tasks` (M1), with three keys it resolves first: `agent`
and `project` are names, not ids, and `model` becomes `model_override`. The
host and workspace are the factory host's, which the spec doesn't hold, and
the file has no on/off state, since every task is created paused:

| Key | Value |
|---|---|
| `name` | `<factory>:<key>` |
| `agent` | `<factory>-<role>` |
| `project` | the role's project, `<project_prefix> · <phase>` |
| `rrule` | the spec's, or the key's default |
| `timezone` | `factory.timezone` |
| `session_mode` | `new` |
| `base_branch` | `origin/<pipeline.base_branch>`, for `release` only: a fresh worktree per run from the remote's branch (S7) |
| `max_cost_usd`, `model` | only when the spec sets them; `model` resolved from its alias |
| `prompt` | a literal block. An automation prompt the spec names is rendered like an overlay, so it can use `tool()` |

**What each bundle gets.** Every value comes from the ADR and the spikes:

| Field | Rendered as | Why |
|---|---|---|
| `name` | `<factory>-<role>` | [initializer.md](initializer.md#plan-and-apply), step 12 |
| `executor.auth` | `{type: provider, name: <factory.name>}` | the factory host's `gateway` provider (S10d) |
| `executor.model` | the role's model, aliases resolved | `inference.models` |
| `executor.config.harness` | `claude-native` or `codex-native` | S1 |
| `executor.config.permission_mode` | `bypassPermissions` on claude-native, `full-access` on codex-native | decision 8, S1 |
| `instructions` | `instructions.md`: the harness preamble, the role prompt with its overlay, then the role's parts of `PROTOCOL.md`. At most 10,000 bytes on claude-native and 32,000 on codex-native | [Decisions](#decisions), 1; T0 |
| preamble | on claude-native: `WaitForMcpServers` if offered, then one `ToolSearch` call that loads the role's tools. None on codex-native | Claude Code loads MCP tools on demand; Codex lists them at start (T0) |
| `skills` | `none` | Q14 |
| `tool_groups` | `scheduled_tasks`, `memory`, `policies`, `projects` and `browser` off for every role; `user_inbox` off for all but the foreman | agent-made automations wait for approval; [Decisions](#decisions), 3 |
| `spawn` | never set | the Brain creates worker sessions (decision 16) |
| `timers` | `false` | Omnigent 0.24 gives agents timers by default, and saves one of two minutes or more on the server as a scheduled task; the Brain wakes the agents |
| `os_env` | `{sandbox: {type: none}}` on a container host, else absent | Q18 |
| `guardrails` | `{policies: <agents.policies>}` if any are set, else absent | decision 8 |
| `tools/mcp/factory.yaml` | HTTP to `http://127.0.0.1:<brain.listen port>/mcp`, header `Authorization: Bearer ${AIF_MCP_TOKEN}`. Always loopback, even with `listen: 0.0.0.0:…` | S4. `aif apply` fills in the token before the upload, so it never enters git |
| scout only | a stdio entry per source connection: `aif mcp-bridge <key>`, in `tools/mcp/<key>.yaml`. Rule 14 reserves the name `factory` | ADR, platform constraints |

Each role's bundle sits in `bundles/<role>/`; its agent is `<factory>-<role>`.
`user_inbox` is on for a role whose `role.yaml` lists a `sys_user_inbox_*` tool,
which only the foreman's does.

The builder's `config.yaml` for the example:

```yaml
# generated by ai-factory 0.1.0 from factory.yaml; don't edit
spec_version: 1
name: acme-builder
description: Implements one item test-first in its worktree and opens a PR
executor:
  type: omnigent
  auth: {type: provider, name: acme}
  model: system.ai.claude-opus-4-8
  config:
    harness: claude-native
    permission_mode: bypassPermissions
instructions: instructions.md
skills: none
tool_groups:
  scheduled_tasks: false
  memory: false
  policies: false
  projects: false
  browser: false
  user_inbox: false
timers: false
```

Output is deterministic: fixed key order, LF line endings, no timestamps.
Omnigent reads bundles with a YAML 1.1 loader, so YAML files quote any string
that YAML 1.1 reads as something else, such as `on`, `yes`, `0755` or `12:30`.
`--check` compares `pipeline.dot`, not the SVG, because Graphviz versions draw
the same graph differently. It ignores the version in the generated line;
`aif render` rewrites a file whose version differs. `check.yml` pins
`ai-factory==<version>`, so after an upgrade `--check` fails until the
factory repo is rendered again, as it should.

`aif render` owns `bundles/` and `automations/`: it removes any file in them
it didn't render, such as a role taken out of the spec, and `--check` reports
it. So overlays and prompts can't live there; the render refuses a prompt path
under either.

## Rule 13: bundles Omnigent accepts

Omnigent's loader is a weaker check than the spec docs assumed. A probe
against Omnigent 0.23 on 2026-12-03 fed it one bundle with one mistake at a
time:

| Mistake in `config.yaml` | Omnigent 0.23's loader |
|---|---|
| an unknown top-level key | accepted, and ignored |
| a misspelt key in `executor` (`modle`) | accepted; the model is silently unset |
| a permission mode the harness lacks (`bypass`, or `bypassPermissions` on codex-native) | accepted |
| an unknown `os_env.sandbox.type` | accepted |
| `spawn: true` | accepted |
| an unknown harness | rejected |
| an unknown tool group | rejected |
| an unknown `executor.auth.type` | rejected |
| `spec_version: 2` | rejected |
| `${VAR}` in an MCP header | kept as written, as for an upload |

So rule 13 has three parts:

1. **`aif`'s own checks.** The renderer builds `config.yaml` and the MCP
   server files from closed models, then reads them back through those models
   and checks the bundle table above: the provider, harness, permission mode,
   model, `skills`, the tool groups, no `spawn`, the sandbox, the policies,
   the Brain's port, the scout's bridges and the size of `instructions.md`.
2. **Omnigent's loader.** Each bundle is packed as `aif apply` will upload it
   and passed to `omnigent.server.bundles.validate_agent_bundle`, the call
   `POST /v1/agents` makes. The check loads Omnigent's built-in policy
   handlers first, as a server does at startup. A handler a server adds with
   `policy_modules` fails here, since the check can't see it.
3. **Tool names.** Omnigent's tool manager lists the tools a bundle registers
   without starting it (`ToolManager(spec, os_env_schema_only=True)`); the
   probe bundle had 57, none from scheduled tasks. Factory MCP tools come
   from `aif`'s own list. Every tool in the role's `role.yaml` must be
   registered. The check then scans `instructions.md` for tool names
   (`mcp__omnigent__…` and the two ask tools): each must be registered and in
   the role's list, or a tool of one of the bundle's own MCP servers. A name
   found in an overlay or custom prompt is reported against that file.

Parts 2 and 3 use Omnigent internals, not a public API. They sit in
`render/omnigent_check.py`, Omnigent is pinned to 0.24, and a test runs them
on every sample spec, so an Omnigent upgrade that changes them fails CI
instead of a factory.

## Tests

| Test | Checks |
|---|---|
| Spec | the factory-spec.md example validates; JSON Schema matches the committed file; every type rejects bad values |
| Rules | at least one invalid fixture per rule, each failing with exactly the issues its header names (`# expect: <rule> <path>`, one a line); every valid fixture passes |
| Lifecycle | `runtime/lifecycle.py` matches protocol.md's state and lane tables; each `role.yaml` matches the Factory MCP tool table |
| Rendering | the golden tree for each sample spec (`pytest --update-golden` rewrites it), compared as `--check` compares, so without the SVG; only acme's has one; every catalog role renders on both harnesses; StrictUndefined catches a misspelt variable |
| Rule 13 | every rendered bundle passes all three parts; one broken bundle per part fails |
| Prompts | no prompt edits `factory:*` labels; claude-native prompts start with the preamble; no prompt names an unregistered tool |
| CLI | `validate --json` output, exit codes, `render --check` on a stale file |

Sample specs: `acme` is `examples/acme/factory.yaml`, and its rendered tree
next to it is its golden tree. The others are under
`tests/fixtures/specs/valid/`, with golden trees in `tests/golden/<spec>/`.

| Spec | Covers |
|---|---|
| `acme` | the annotated example: claude-native, principal mode, three checks, three environments |
| `minimal` | only the required fields, so every default is exercised |
| `codex` | every role on codex-native |
| `owner` | `inference.identity: owner`, no gateway limit (rule 18) |
| `container` | the sandbox off |
| `no-tests` | no test checks and no environments: `in-review` goes to `ready-to-merge`, and the train only tags; a custom check role and a custom daily role |

## Tasks

Each task is one PR, in this order. Sizes are relative.

| # | Task | Size | Done when |
|---|---|---|---|
| T0 | Three checks on Omnigent 0.23 (below), on throwaway agents that are deleted afterwards | S | the answers are in [spike-results.md](spike-results.md#t0-tool-names-models-and-instruction-size) |
| T1 | Package skeleton: `pyproject.toml`, `aif --version`, CI for this repo (ruff, mypy, pytest) | S | CI is green on an empty test |
| T2 | Spec models, the loader with line numbers, JSON Schema, rule 1 | M | the example validates; rule 1 fixtures fail with their paths |
| T3 | `runtime/lifecycle.py`; rules 2–12 and 14–18 | M | one fixture per rule fails as expected |
| T4 | The catalog: twelve `role.yaml` files and prompts, five automation prompts, `protocol.md.j2` | L | each renders; the prompt lints pass |
| T5 | Render context, the Jinja environment and `tool()`, `PROTOCOL.md` | M | `PROTOCOL.md` for every sample spec matches its golden file |
| T6 | Bundles and rule 13 | M | every bundle passes all three parts, on both harnesses |
| T7 | Automations, the pipeline diagram, `check.yml`, `aif render [--check]` | M | golden trees for every sample spec |
| T8 | `aif validate [--json]`, `aif schema`; docs updated | S | the done-when list at the top holds |

**T0's checks.** All three are about what Omnigent passes to the harness, so
they can run on any host:

1. What codex-native calls Omnigent's tools and a bundle's MCP tools, and
   whether it needs a preamble like `WaitForMcpServers`. Every spike recorded
   claude-native's names only.
2. How a role's model reaches each harness through a `gateway` provider: from
   `executor.model`, or only from the provider's `models` map. S10d used the
   provider's default model, so per-role models (`strong`, `fast`) are
   untested.
3. How long the instructions can be on each harness (added: see the risks).

If the second shows that `executor.model` is ignored, the factory host's
provider (M1) needs a model per role, and the renderer names it. It isn't
ignored ([T0](spike-results.md#t0-tool-names-models-and-instruction-size)).

## Decisions

Accepted on 2026-12-03, and recorded in factory-spec.md and initializer.md.
Decision 1 is as T0 changed it.

| # | Question | Proposal | Alternatives |
|---|---|---|---|
| 1 | How does an agent read `PROTOCOL.md`? Its sessions run in the monorepo clone, not the factory repo | Inline it: each bundle's `instructions.md` ends with the parts of the rendered `PROTOCOL.md` its role needs. The whole file is committed at the factory repo's root for people. **Changed by T0**: claude-native launches with the instructions on its command line, and tmux refuses a command over about 16 KB, so the whole file doesn't fit | a Factory MCP tool that returns it (needs the Brain up, and a model may skip the call); a path on the host (machine-specific bundles); the factory host's `$CLAUDE_CONFIG_DIR/CLAUDE.md` and `$CODEX_HOME/AGENTS.md` (untested: Omnigent's own launch config may skip them) |
| 2 | How does the spec say a factory host is a container, so the sandbox is off (Q18)? | A new field `agents.sandbox: default \| none`, default `default`. `aif doctor` (M1) checks it against the host by starting a terminal | detect it at apply time (then the committed bundles don't show what runs) |
| 3 | Which Omnigent tool groups do bundles turn off, beyond `scheduled_tasks`? | `memory` (agents are stateless; the tracker holds the state), `policies` (no policies by default, decision 8), `projects` (the Brain files sessions and can link PRs over REST) and `browser`, for every role; `user_inbox` for every role but the foreman, which posts the notices | only `scheduled_tasks`, as the docs say today |
| 4 | New commands | `aif render [--check]` and `aif schema` | render only inside `plan` (M1), which leaves M0 nothing to show its output with |
| 5 | Should rendered automations be committed? | Yes, as `automations/<key>.yaml`, generated like the bundles, so their prompts are reviewed in PRs | render them only in `aif plan` |
| 6 | Pipeline diagram | Commit `pipeline.dot` and `pipeline.svg`; `--check` compares the DOT | SVG only (Graphviz versions differ); a pure-Python SVG |
| 7 | Omnigent as a dependency | A normal dependency pinned to 0.24, used in one module; where CI installs it from is still to confirm | an optional extra, with rule 13 skipped when it is missing (then CI can pass on bundles Omnigent would refuse) |
| 8 | Fields for later milestones | They parse, and fail validation with "not supported yet" | leave them out of the schema until their milestone |

## Risks

- **Prompts are the largest task and the least testable in M0.** T4 checks
  their structure only. The canary in M2 is their real test, and they will
  change then.
- **Omnigent internals.** Rule 13 depends on two internal functions. The pin
  and the tests contain it; each Omnigent upgrade is a deliberate PR.
- **The long instructions.** claude-native passes the instructions on the
  command line it starts in tmux, which refuses commands over about 16 KB (T0).
  Rule 13 caps `instructions.md` at 10,000 bytes on claude-native, as the shell
  quotes it, which leaves room for Omnigent's other arguments. Overlays count
  towards the cap.
