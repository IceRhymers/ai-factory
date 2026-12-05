# How code is written here

mini builds in this repo.
This file binds its builders and reviewers, and anyone who works alongside
them.

## Layout

This repo keeps its own layout. Describe it here: where each project lives,
and how to run its tests.

## Pull requests

- Branch from `main`, one branch per item.
- Keep a PR under 600 changed lines. Split bigger work into items of its own.
- Say in the PR which item it delivers, as the PR template asks.
- PRs are merged with `squash`, and their branches deleted.

## Testing

Run the tests the way this repo's CI does, before you push. A project that is
a Databricks Asset Bundle has a `databricks.yml`: check it with
`databricks bundle validate`.
