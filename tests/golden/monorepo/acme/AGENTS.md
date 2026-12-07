# How code is written here

Acme AI Factory builds in this repo.
This file binds its builders and reviewers, and anyone who works alongside
them.

## Layout

| Path | Holds |
|---|---|
| `projects/jobs/` | Python jobs, built as one wheel, in a Databricks Asset Bundle |
| `projects/app/` | A FastAPI app on Databricks Apps, in a Databricks Asset Bundle |
| `projects/<name>/` | each new project, in a directory of its own, with its own `pyproject.toml` and tests |
| `docs/` | ADRs, and the roadmap documents the product role reads |
| `.github/` | the issue forms, the PR template and `ci.yml` |

## Pull requests

- Branch from `main`, one branch per item.
- Keep a PR under 600 changed lines. Split bigger work into items of its own.
- Say in the PR which item it delivers, as the PR template asks.
- PRs are merged with `squash`, and their branches deleted.
- These checks must pass first: `ci`.

## Testing

Each project under `projects/` with a `pyproject.toml` runs its tests with
`uv run pytest`, in its directory; `ci.yml` runs them all. A project that is a
Databricks Asset Bundle has a `databricks.yml`: check it with
`databricks bundle validate` before you push.

`uv.lock` isn't committed, and `.gitignore` keeps it out: a lock made on the
factory host can name a package index that CI can't reach.
