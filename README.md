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

> **Status: design.** There is no code yet. Start with [ADR 0001](docs/adr/0001-ai-factory-initializer.md).

## Docs

| Doc | Covers |
|---|---|
| [ADR 0001](docs/adr/0001-ai-factory-initializer.md) | The decisions, what carries over from mercury-factory and what changes, Omnigent, Databricks and GitHub constraints |
| [Initializer](docs/design/initializer.md) | `aif` commands, recipes and the quick start, the Architect agent, discovery, interview, plan/apply, repo layouts, milestones |
| [Factory spec](docs/design/factory-spec.md) | An annotated `factory.yaml`: the contract between the Architect and the code |
| [Protocol](docs/design/protocol.md) | The running factory: roles, automations, Omnigent projects, ticks, lifecycle labels, lanes, dispatch and worktrees, asking the owner, autonomy gates, Factory MCP tools |
| [Brain](docs/design/brain.md) | Control plane v1: automation switches, kill switch, MCP endpoint, the Omnigent calls it makes, deployment |
| [Operations](docs/design/operations.md) | Running a factory 24/7: where to host it, the factory's own identities, credential health, spend, restarts and drain, why it stopped, environments and data, several factories on one Omnigent, scaling |
| [Spike results](docs/design/spike-results.md) | What S1–S7, S9, S10, S10d, S13 and S13b found on Omnigent 0.23, with the exact calls, and the decisions they led to |
| [M0 plan](docs/design/m0-plan.md) | The first milestone: spec models, catalog, rendering and `aif validate`; tasks and the decisions it needs (draft) |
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
