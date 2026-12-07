# ai-factory

Initialize an **AI factory**: an automated software development system in which AI
agents plan, build, test and release software, and prompt the human for decisions
instead of waiting to be prompted. You aren't using agents; agents are using you to
decide how best to complete the work.

`ai-factory` interviews you, crawls the systems you already use (GitHub, Jira, Slack,
Glean, Databricks, …), proposes a factory shaped to your business, and stands it up
on [Omnigent](https://omnigent.ai):

- an **`<org>-factory` repo**: the code and config that run the factory, pinned to a
  version of this repo;
- an **`<org>-monorepo`**: every piece of software the factory writes;
- Omnigent **agents and automations**: foreman, builder, reviewer, tester, release,
  scout, clarifier, and whatever custom roles your business needs, filed into four
  Omnigent projects (Plan, Build, Review, Operations) so each phase has its own view;
- the **Brain**: a small web server with a switch per automation and a kill switch
  for the whole factory;
- the factory's own **identities**: a GitHub App and Databricks service principals,
  so nothing it does runs on a person's login.

One Omnigent server can run several factories, each with its own Brain, next to
your other Omnigent work.

> **Status: M1, in progress.** `aif` validates a `factory.yaml` and renders the
> files a factory runs on, and `aif doctor` checks this machine is ready for one.
> `aif plan` and `aif apply` create the factory's two repos on GitHub, with
> their first commits, labels, rulesets, settings and the control issue. The
> GitHub App, Databricks and Omnigent come next: each M1 task adds a provider
> ([M1 plan](docs/design/m1-plan.md)).
> Start with [ADR 0001](docs/adr/0001-ai-factory-initializer.md).

## Try it

From a checkout, with [uv](https://docs.astral.sh/uv/) and, for the pipeline
diagram, [Graphviz](https://graphviz.org):

```sh
uv sync
uv run aif validate --spec examples/acme/factory.yaml
uv run aif render --check --spec examples/acme/factory.yaml
```

| Command | Does |
|---|---|
| `aif validate [--json]` | Checks `factory.yaml` against the [validation rules](docs/design/factory-spec.md#validation-rules), rendering the bundles in memory so Omnigent's loader can check them. Writes nothing |
| `aif render [--check]` | Writes the generated files into the factory repo: `PROTOCOL.md`, `bundles/`, `automations/`, `docs/pipeline.dot` and `.svg`, and `.github/workflows/check.yml`. `--check` writes nothing and fails if one is stale |
| `aif schema` | Prints the spec's JSON Schema, also in [`schema/`](schema/factory-spec.v1.json) for editors |
| `aif doctor [--json]` | Checks that the Omnigent server, your `gh` and Databricks logins, the factory's names and GitHub repos, org-managed harness config, the models, the tools and this machine are ready for `aif apply`, then what `aif apply` has made, with a fix for each problem. Writes nothing but the sandbox check's agent and session, which it deletes |
| `aif plan [--only <provider>] [--json] [--detailed-exitcode]` | Reads the live state of each resource and prints the changes. Writes nothing but `.aif/state.json` |
| `aif apply [--only <provider>] [--prune] [--yes]` | Shows the plan, asks once, then applies it. Exits 3 when a step waits on someone else; run it again once they are done. `--ai-factory-source <git url>@<commit>` names the `ai-factory` a new factory repo pins, when this `aif` wasn't installed from git |

Every command takes `--spec <path>`, or `--factory <name>` for a factory
already applied on this machine. The [M1 plan](docs/design/m1-plan.md#commands)
has the exit codes and the providers.

[`examples/acme/`](examples/acme/) is the annotated example spec with its
rendered tree; [its pipeline](examples/acme/docs/pipeline.svg) is drawn from it.

## Develop

CI runs these on every PR:

```sh
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest --omnigent -n auto
```

A plain `uv run pytest` runs against in-memory fakes only. `--omnigent` also
runs the tests that start a real Omnigent server, on a free port with its own
temporary folders, so they never touch your own server. `-n auto` runs the
tests on every core, and each worker starts its own server. While you work,
run only the files you changed, e.g. `uv run pytest tests/test_store.py`.

## Docs

| Doc | Covers |
|---|---|
| [ADR 0001](docs/adr/0001-ai-factory-initializer.md) | The decisions, what carries over from mercury-factory and what changes, Omnigent, Databricks and GitHub constraints |
| [Initializer](docs/design/initializer.md) | `aif` commands, recipes and the quick start, the Architect agent, discovery, interview, plan/apply, repo layouts, milestones |
| [Factory spec](docs/design/factory-spec.md) | An annotated `factory.yaml`: the contract between the Architect and the code |
| [Protocol](docs/design/protocol.md) | The running factory: roles, automations, Omnigent projects, ticks, lifecycle labels, lanes, dispatch and worktrees, asking the owner, autonomy gates, Factory MCP tools |
| [Brain](docs/design/brain.md) | Control plane v1: automation switches, kill switch, MCP endpoint, the Omnigent calls it makes, deployment |
| [Operations](docs/design/operations.md) | Running a factory 24/7: where to host it, the factory's own identities, credential health, spend, restarts and drain, why it stopped, environments and data, several factories on one Omnigent, scaling |
| [Spike results](docs/design/spike-results.md) | What S1–S7, S9, S10, S10d, S13, S13b and M0's T0 found on Omnigent 0.23, with the exact calls, and the decisions they led to |
| [M0 plan](docs/design/m0-plan.md) | The first milestone: spec models, catalog, rendering and `aif validate`; tasks and its decisions |
| [M1 plan](docs/design/m1-plan.md) | The second: `aif plan`, `apply`, `doctor` and `retire`, the resources and machine paths, tasks and decisions |
| [Open questions](docs/design/open-questions.md) | Undecided choices and the spikes still to run |

## Diagrams

Graphviz sources and rendered SVGs live in [`docs/diagrams/`](docs/diagrams/):

| Diagram | Shows |
|---|---|
| [architecture](docs/diagrams/architecture.svg) | What the initializer creates and how the pieces talk |
| [init-flow](docs/diagrams/init-flow.svg) | `aif init`, from doctor to first light |
| [lifecycle](docs/diagrams/lifecycle.svg) | Work-item states and human touchpoints |
| [tick](docs/diagrams/tick.svg) | One factory tick |

Re-render after editing a source: `dot -Tsvg docs/diagrams/<name>.dot -o docs/diagrams/<name>.svg`.

## Licence

Apache License, Version 2.0. See [LICENSE](LICENSE).
