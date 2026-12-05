# jobs

A Databricks Asset Bundle of Python jobs, built as one wheel.

| Path | Holds |
|---|---|
| `databricks.yml` | the bundle, its wheel and its targets: dev, staging, prod |
| `resources/jobs.yml` | the jobs; `main` runs `jobs.main:main` on serverless compute |
| `src/jobs/` | the package |
| `tests/` | its tests |

```
uv run pytest
databricks bundle validate
databricks bundle deploy --target dev
```
