# How code is written here

ai-factory builds in this repo, and the factory it makes builds here too.
This file binds its builders and reviewers, and anyone who works alongside
them.

## Layout

| Path | Holds |
|---|---|
| `src/ai_factory/spec/` | `factory.yaml`'s model, its rules and how it resolves |
| `src/ai_factory/render/` | the renderer: bundles, the protocol, the monorepo's files |
| `src/ai_factory/catalog/` | the templates the renderer uses: roles, the protocol, stacks, workflows |
| `src/ai_factory/provision/` | `aif plan` and `aif apply`: GitHub, Omnigent, Databricks, the host |
| `src/ai_factory/brain/` | the Brain: its store, the survey's view, the tools, the REST API and the page |
| `src/ai_factory/runtime/` | the pure survey, the lifecycle and the tracker |
| `src/ai_factory/doctor/` | `aif doctor`'s checks |
| `src/ai_factory/clients/` | HTTP clients: GitHub, Omnigent, Databricks |
| `src/ai_factory/cli/` | the `aif` command |
| `tests/` | the tests; `tests/fakes/` holds the fake GitHub, Omnigent and Databricks |
| `tests/golden/` | rendered trees the render tests compare against |
| `examples/acme/` | the example spec, and what it renders |
| `schema/` | the spec's JSON schema |
| `docs/design/` | the design: the protocol, the Brain, operations, the plans |
| `scripts/` | `leakcheck.sh`, which CI runs |
| `.github/` | `ci.yml`, and `leakcheck-allow` |

## Pull requests

- Branch from `main`, one branch per item.
- Keep a PR under 600 changed lines. Split bigger work into items of its own.
- Say in the PR which item it delivers, as the PR template asks.
- PRs are merged with `merge`, and their branches deleted.
- These checks must pass first: `check`, `leakcheck`.
- Before you push, read `git diff --stat origin/main...HEAD`. Take out any
  file you didn't mean to add.
- Read a CI failure against your diff before you call it transient. Never push
  an empty commit to run CI again.
- Everyone can read this repo: never quote hosts, local paths, ids, emails or
  logs in a commit, a PR or a comment.

## Testing

| When | Run |
|---|---|
| After each edit | the affected tests only, such as `uv run pytest tests/test_store.py -q` |
| Before each commit | `uv run pytest -n auto -q`, `uv run ruff check . && uv run ruff format --check .`, and `uv run mypy` (it checks the tests too) |
| Before each PR | the above, then `uv run pytest --omnigent -n auto -o addopts="" -q`, which starts a real Omnigent server |

A change to a template changes the golden trees: refresh them with
`uv run pytest --update-golden`, then read the diff.

`uv.lock` isn't committed, and `.gitignore` keeps it out: a lock made on the
factory host can name a package index that CI can't reach.

## Conventions

- Docs: short sentences, tables where they fit, British spelling. Keep them in
  step with the code, in the same PR.
- YAML: ruamel.yaml, as `YAML(typ="safe", pure=True)`. Never PyYAML.
- Tests import the fakes as `fakes.…`, never `tests.fakes.…`.
- Route the Brain through a fake transport in tests: a real Brain may listen
  on 127.0.0.1:6790.
- No passwords in test URLs: the secret scanner blocks them.
- A line `leakcheck` flags wrongly takes a `leakcheck: ok` marker, and its
  file a line in `.github/leakcheck-allow`.
