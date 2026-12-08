"""The FactorySpec models: the documented example, types, defaults and the JSON Schema."""

import json
import re
import typing
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter, ValidationError

from ai_factory.spec import FactorySpec, format_loc, load, parse, validate
from ai_factory.spec.model import (
    CORE_ROLES,
    STACKS,
    Brain,
    Connection,
    DatabricksIdentity,
    Duration,
    Environment,
    Login,
    Name,
    Omnigent,
    Percent,
    Pipeline,
    Repo,
    RepoPath,
    Roadmap,
    Slug,
    Stack,
    Timezone,
    duration,
    is_alias,
    percent,
)
from ai_factory.spec.schema import factory_spec_schema, schema_text

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "examples" / "acme" / "factory.yaml"
SPEC_DOC = ROOT / "docs" / "design" / "factory-spec.md"
SCHEMA = ROOT / "schema" / "factory-spec.v1.json"
MINIMAL = ROOT / "tests" / "fixtures" / "specs" / "valid" / "minimal.yaml"


def _doc_example() -> str:
    text = SPEC_DOC.read_text(encoding="utf-8")
    section = text.split("## Annotated example", 1)[1]
    match = re.search(r"```yaml\n(.*?)```", section, re.DOTALL)
    assert match, "factory-spec.md has no YAML block under 'Annotated example'"
    return match.group(1)


def _model(extra: str = "") -> FactorySpec:
    """minimal.yaml plus `extra`, which must pass the schema."""
    loaded = parse(MINIMAL.read_text(encoding="utf-8") + extra)
    assert loaded.spec is not None, loaded.schema_issues
    return loaded.spec


def _spec(extra: str = "") -> FactorySpec:
    """minimal.yaml plus `extra`, which must be valid."""
    loaded = parse(MINIMAL.read_text(encoding="utf-8") + extra)
    assert not validate(loaded), validate(loaded)
    assert loaded.spec is not None
    return loaded.spec


def test_example_is_the_documented_one() -> None:
    assert EXAMPLE.read_text(encoding="utf-8") == _doc_example(), (
        "examples/acme/factory.yaml differs from the annotated example in factory-spec.md"
    )


def test_example_validates() -> None:
    assert validate(load(EXAMPLE)) == []


def test_derived_defaults() -> None:
    spec = _spec()
    assert spec.factory.display_name == "mini"
    assert spec.factory.timezone == "UTC"
    assert spec.workspace.clone == "~/.local/share/ai-factory/mini/monorepo"
    assert spec.tracker.repo == "example-org/mini-monorepo"
    assert spec.omnigent.host == "mini"
    assert spec.omnigent.project_prefix == "mini"
    assert spec.identity.github.app == "mini-factory"
    assert spec.identity.databricks.service_principal == "mini-factory"
    assert spec.identity.databricks.profile == "mini-factory"
    assert spec.brain.store == "sqlite:///~/.local/state/ai-factory/mini/brain.db"
    assert spec.trust.directing_humans == ["alice"]


def test_other_defaults() -> None:
    spec = _spec()
    assert spec.repos.monorepo.mode == "adopt"
    assert sorted(spec.roles.enabled()) == sorted(CORE_ROLES)
    assert [(c.key, c.kind, c.role) for c in spec.pipeline.checks] == [
        ("review", "review", "reviewer")
    ]
    assert spec.intake.issues.enabled
    assert not spec.intake.conversation.enabled
    assert not spec.intake.scout.enabled
    assert not spec.intake.roadmap.enabled
    assert (spec.autonomy.merge.mode, spec.autonomy.staging.mode) == ("auto", "auto")
    assert (spec.autonomy.prod.mode, spec.autonomy.prod.deadline) == ("approve", "24h")
    assert spec.limits.budget.gateway_tokens_per_hour is None
    assert spec.brain.port == 6790


def test_derived_defaults_follow_set_values() -> None:
    text = MINIMAL.read_text(encoding="utf-8").replace(
        "  name: mini\n", "  name: mini\n  display_name: Mini Factory\n"
    )
    loaded = parse(text)
    assert loaded.spec is not None
    assert loaded.spec.omnigent.project_prefix == "Mini Factory"
    assert loaded.spec.omnigent.host == "mini"
    assert "project_prefix" not in loaded.spec.omnigent.model_fields_set
    assert "display_name" in loaded.spec.factory.model_fields_set


def test_set_values_are_kept() -> None:
    spec = _spec("\nworkspace:\n  clone: /srv/mini\nbrain:\n  store: postgresql://brain@db/mini\n")
    assert spec.workspace.clone == "/srv/mini"
    assert spec.brain.store == "postgresql://brain@db/mini"
    assert spec.tracker.repo == "example-org/mini-monorepo"


def test_environment_defaults() -> None:
    dev = Environment(name="dev", stage="test")
    prod = Environment(name="prod", stage="prod", bundle_target="production")
    assert (dev.bundle_target, dev.deploy_from) == ("dev", "host")
    assert (prod.bundle_target, prod.deploy_from) == ("production", "actions")


def test_a_roles_section_lists_only_its_roles() -> None:
    spec = _model("\nroles:\n  foreman: {}\n  builder: {enabled: false}\n  reviewer:\n")
    assert list(spec.roles.listed()) == ["foreman", "builder", "reviewer"]
    assert spec.roles.enabled() == {"foreman", "reviewer"}


def test_an_automation_without_a_value_takes_the_defaults() -> None:
    spec = _spec("\nautomations:\n  tick:\n")
    assert spec.automations.tick is not None
    assert spec.automations.tick.rrule is None


@pytest.mark.parametrize(
    ("kind", "good", "bad"),
    [
        (Duration, ["30m", "12h", "3d"], ["0m", "12", "12 hours", "1w", "1.5h", "-3d"]),
        (Percent, ["0%", "80%", "100%"], ["80", "101%", "080%", "8.5%"]),
        (Slug, ["acme", "acme-2"], ["Acme", "2acme", "acme_x", "-acme", ""]),
        (Name, ["strong", "perf_reviewer"], ["Strong", "perf-reviewer", "a" * 31]),
        (Repo, ["acme/acme-monorepo", "a/b.c"], ["acme", "acme/", "/x", "a/b/c"]),
        (Login, ["alice", "bob-2"], ["-alice", "a" * 40, "al ice"]),
        (Timezone, ["UTC", "America/Chicago"], ["Central", "Mars/Base", ""]),
        (RepoPath, ["roles/x.md", "x.md"], ["/etc/x", "~/x.md", "../x.md", "roles/../../x", ""]),
    ],
)
def test_types(kind: Any, good: list[str], bad: list[str]) -> None:
    adapter: TypeAdapter[Any] = TypeAdapter(kind)
    for value in good:
        adapter.validate_python(value)
    for value in bad:
        with pytest.raises(ValidationError):
            adapter.validate_python(value)


@pytest.mark.parametrize(
    ("model", "field", "good", "bad"),
    [
        (Omnigent, "server", "https://omnigent.example.com", "omnigent.example.com"),
        (Omnigent, "token_env", "AIF_TOKEN", "aif-token"),
        (DatabricksIdentity, "workspace", "https://acme.cloud.databricks.com", "acme.databricks"),
        (DatabricksIdentity, "workspace", "https://adb-1.2.azuredatabricks.net/", "http://acme"),
        (DatabricksIdentity, "workspace", "https://acme.example.com:8443", "https://a.b/c"),
        (Brain, "listen", "127.0.0.1:6790", "127.0.0.1:99999"),
        (Brain, "listen", "localhost:1", "6790"),
        (Roadmap, "docs", ["monorepo:docs/roadmap.md"], ["docs/roadmap.md"]),
        (Pipeline, "base_branch", "release/1.x", "-main"),
    ],
)
def test_field_formats(model: type[BaseModel], field: str, good: Any, bad: Any) -> None:
    model.model_validate({field: good})
    with pytest.raises(ValidationError):
        model.model_validate({field: bad})


def test_stacks_are_the_catalogs() -> None:
    assert typing.get_args(Stack) == STACKS


def test_connection_service_format() -> None:
    Connection(service="main.acme.slack", auth="m2m")
    with pytest.raises(ValidationError):
        Connection(service="main.slack", auth="m2m")


def test_models_are_closed() -> None:
    with pytest.raises(ValidationError):
        Environment.model_validate({"name": "dev", "stage": "test", "targett": "dev"})


def test_helpers() -> None:
    assert duration("30m") == timedelta(minutes=30)
    assert duration("3d") == timedelta(days=3)
    assert percent("80%") == 80
    assert is_alias("strong")
    assert not is_alias("system.ai.claude-opus-5-5")
    assert not is_alias("databricks-claude-sonnet-4")


def test_format_loc() -> None:
    assert format_loc(("pipeline", "checks", 1, "role")) == "pipeline.checks[1].role"
    assert format_loc(("connections", "my conn", "auth")) == "connections['my conn'].auth"
    assert format_loc(()) == ""


def test_schema_file_is_current() -> None:
    assert SCHEMA.read_text(encoding="utf-8") == schema_text(), (
        "schema/factory-spec.v1.json is stale; regenerate it with "
        "`uv run python -c 'from ai_factory.spec.schema import schema_text; "
        'print(schema_text(), end="")\' > schema/factory-spec.v1.json`'
    )


def test_schema_shape() -> None:
    schema = factory_spec_schema()
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["required"] == [
        "spec_version",
        "factory",
        "repos",
        "identity",
        "inference",
        "trust",
    ]
    assert schema["$defs"]["DatabricksIdentity"]["required"] == ["workspace"]
    stacks = schema["$defs"]["Monorepo"]["properties"]["stacks"]["items"]
    assert stacks["enum"] == list(STACKS)
    assert schema["additionalProperties"] is False
    info = schema["$defs"]["FactoryInfo"]["properties"]
    assert "default" not in info["display_name"], "a derived default has no fixed value"
    assert info["timezone"]["default"] == "UTC"
    assert all("\n" not in d for d in _descriptions(schema))


def _descriptions(node: Any) -> list[str]:
    if isinstance(node, dict):
        found = [node["description"]] if isinstance(node.get("description"), str) else []
        return found + [d for value in node.values() for d in _descriptions(value)]
    if isinstance(node, list):
        return [d for item in node for d in _descriptions(item)]
    return []


def test_schema_is_json() -> None:
    assert json.loads(schema_text()) == factory_spec_schema()
