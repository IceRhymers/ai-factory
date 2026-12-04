Review standards for Acme's data platform:

- A new table or column has a comment, and a new table has an owner.
- SQL names tables in full: `catalog.schema.table`.
- A job sets a timeout and a retry policy, and its failures alert someone.
- A pipeline change keeps a backfill possible, or the PR says why not.
- Secrets come from secret scopes, never from code or config.
- Notebooks hold no logic that a test can't reach; it goes in a module.
