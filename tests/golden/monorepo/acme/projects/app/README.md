# app

A FastAPI app on Databricks Apps, deployed as a Databricks Asset Bundle.

| Path | Holds |
|---|---|
| `databricks.yml` | the bundle, the app and its targets: dev, staging, prod. The app is named `acme-<target>` |
| `src/` | what the app runs: `app.yaml` starts `main.py`, with `requirements.txt` |
| `tests/` | its tests |

`src/requirements.txt` is what Databricks Apps installs; keep it in step with
the dependencies in `pyproject.toml`, which the tests use.

```
uv run pytest
databricks bundle validate
databricks bundle deploy --target dev
```
