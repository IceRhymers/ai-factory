Look for these, and classify each as blocking:

- A secret, token or password in code, config, logs, notebooks or test data.
- A change to authentication or authorisation that no test covers.
- A Unity Catalog grant wider than the change needs: `ALL PRIVILEGES`, a
  grant to a person instead of a group, or `MODIFY` where `SELECT` would do.
- A service principal or token with a longer life than the job needs.

Pass a PR that touches none of these with a one-line summary.
