Look at changes to the hot paths: the request handlers and the batch jobs.

- A query in a loop is blocking; batch it.
- A new full scan of a large table needs a reason in the PR.
- A cache needs a size limit and an expiry.
- A benchmark that got more than 10% slower is blocking.
