"""The command line: aif render, validate and schema, their output and exit codes."""

import json
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from ai_factory import __version__
from ai_factory.cli import app

runner = CliRunner()

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme"
VALID = ROOT / "tests" / "fixtures" / "specs" / "valid"
INVALID = ROOT / "tests" / "fixtures" / "specs" / "invalid"


@pytest.fixture
def factory(tmp_path: Path) -> Path:
    """A factory repo with acme's spec and overlays, and nothing rendered."""
    shutil.copy(ACME / "factory.yaml", tmp_path / "factory.yaml")
    shutil.copytree(ACME / "roles", tmp_path / "roles")
    return tmp_path


def _spec(root: Path) -> list[str]:
    return ["--spec", str(root / "factory.yaml")]


def test_version() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"aif {__version__}"


# aif render


def test_render_writes_the_tree(factory: Path) -> None:
    result = runner.invoke(app, ["render", *_spec(factory)])
    assert result.exit_code == 0, result.output
    lines = result.stdout.splitlines()
    assert "added PROTOCOL.md" in lines
    assert "added bundles/builder/config.yaml" in lines
    assert "added automations/tick.yaml" in lines
    assert "added docs/pipeline.dot" in lines
    assert "added .github/workflows/check.yml" in lines
    assert lines[-1].endswith(" files changed.")
    for path in ("PROTOCOL.md", "bundles/scout/tools/mcp/slack.yaml", "docs/pipeline.dot"):
        assert (factory / path).read_text() == (ACME / path).read_text()

    again = runner.invoke(app, ["render", *_spec(factory)])
    assert again.exit_code == 0
    assert again.stdout == "The generated files are current.\n"


def test_render_check(factory: Path) -> None:
    result = runner.invoke(app, ["render", "--check", *_spec(factory)])
    assert result.exit_code == 1
    assert "PROTOCOL.md is missing" in result.stdout.splitlines()
    assert "Run aif render, then commit the result." in result.stderr
    assert not (factory / "bundles").exists()

    assert runner.invoke(app, ["render", *_spec(factory)]).exit_code == 0
    result = runner.invoke(app, ["render", "--check", *_spec(factory)])
    assert result.exit_code == 0, result.output
    assert result.stdout == "The generated files are current.\n"

    instructions = factory / "bundles" / "builder" / "instructions.md"
    instructions.write_text(instructions.read_text() + "Hand edit.\n")
    (factory / "bundles" / "old").mkdir()
    (factory / "bundles" / "old" / "config.yaml").write_text("name: old\n")
    result = runner.invoke(app, ["render", "--check", *_spec(factory)])
    assert result.exit_code == 1
    assert result.stdout.splitlines() == [
        "bundles/builder/instructions.md is stale",
        "bundles/old/config.yaml isn't one aif renders",
    ]
    assert instructions.read_text().endswith("Hand edit.\n")

    result = runner.invoke(app, ["render", *_spec(factory)])
    assert result.exit_code == 0
    assert result.stdout.splitlines()[:2] == [
        "changed bundles/builder/instructions.md",
        "removed bundles/old/config.yaml",
    ]
    assert not (factory / "bundles" / "old").exists()


def test_render_refuses_an_invalid_spec(factory: Path) -> None:
    spec = factory / "factory.yaml"
    text = spec.read_text().replace("prod:    {mode: veto, deadline: 12h}", "prod: {mode: veto}")
    assert text != spec.read_text()
    spec.write_text(text)
    result = runner.invoke(app, ["render", *_spec(factory)])
    assert result.exit_code == 2
    assert result.stdout == ""
    first, fix, count = result.stderr.splitlines()
    assert first == f"{spec}:118: autonomy.prod.deadline: a veto gate needs a deadline [rule 7]"
    assert fix == "  fix: add one, such as deadline: 24h"
    assert count == "1 issue."
    assert not (factory / "bundles").exists()


def test_render_refuses_a_bundle_that_fails_rule_13(factory: Path) -> None:
    (factory / "roles" / "reviewer.md").write_text("Use {{ tool('factory_dispatch') }}.\n")
    result = runner.invoke(app, ["render", *_spec(factory)])
    assert result.exit_code == 2
    assert ": roles.reviewer.overlay: roles/reviewer.md, line 1: " in result.stderr
    assert result.stderr.splitlines()[0].endswith("[rule 13]")


def test_render_needs_a_spec(tmp_path: Path) -> None:
    result = runner.invoke(app, ["render", *_spec(tmp_path)])
    assert result.exit_code == 2
    assert result.stderr == f"{tmp_path / 'factory.yaml'} doesn't exist\n"
    (tmp_path / "factory.yaml").write_text("a: [\n")
    result = runner.invoke(app, ["render", *_spec(tmp_path)])
    assert result.exit_code == 2
    assert result.stderr.startswith(f"{tmp_path / 'factory.yaml'}:2: not valid YAML")


def test_render_warns_without_graphviz(factory: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("ai_factory.cli.graphviz", lambda: None)
    result = runner.invoke(app, ["render", *_spec(factory)])
    assert result.exit_code == 0
    assert "warning: Graphviz isn't installed, so docs/pipeline.svg isn't drawn" in result.stderr
    assert not (factory / "docs" / "pipeline.svg").exists()


# aif validate


def test_validate_a_valid_spec(factory: Path) -> None:
    result = runner.invoke(app, ["validate", *_spec(factory)])
    assert result.exit_code == 0, result.output
    assert result.stdout == f"{factory / 'factory.yaml'} is valid.\n"
    assert not (factory / "bundles").exists()

    result = runner.invoke(app, ["validate", "--json", *_spec(factory)])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {"valid": True, "issues": []}


def test_validate_the_sample_specs() -> None:
    for spec in (ACME / "factory.yaml", *sorted(VALID.glob("*.yaml"))):
        result = runner.invoke(app, ["validate", "--spec", str(spec)])
        assert result.exit_code == 0, result.output


def test_validate_an_invalid_spec() -> None:
    spec = INVALID / "3-builder-check.yaml"
    result = runner.invoke(app, ["validate", "--spec", str(spec)])
    assert result.exit_code == 1
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    assert lines[0].startswith(f"{spec}:")
    assert lines[0].endswith("[rule 3]")
    assert lines[-1] == "1 issue."

    result = runner.invoke(app, ["validate", "--json", "--spec", str(spec)])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["valid"] is False
    [issue] = data["issues"]
    assert list(issue) == ["rule", "path", "line", "message", "fix"]
    assert issue["rule"] == 3
    assert isinstance(issue["line"], int)


def test_validate_runs_rule_13() -> None:
    spec = INVALID / "13-overlay-tool.yaml"
    result = runner.invoke(app, ["validate", "--json", "--spec", str(spec)])
    assert result.exit_code == 1
    [issue] = json.loads(result.stdout)["issues"]
    assert issue["rule"] == 13
    assert issue["path"] == "roles.reviewer.overlay"
    assert issue["fix"] == "take it out of roles/reviewer-dispatch.md"


def test_validate_a_spec_it_cant_read(tmp_path: Path) -> None:
    result = runner.invoke(app, ["validate", *_spec(tmp_path)])
    assert result.exit_code == 2
    assert result.stderr == f"{tmp_path / 'factory.yaml'} doesn't exist\n"

    (tmp_path / "factory.yaml").write_text("spec_version: 1\nfactory: [\n")
    result = runner.invoke(app, ["validate", "--json", *_spec(tmp_path)])
    assert result.exit_code == 2
    data = json.loads(result.stdout)
    assert data["valid"] is False and data["issues"] == []
    assert data["error"]["line"] == 3
    assert data["error"]["message"].startswith("not valid YAML")


# aif schema


def test_schema() -> None:
    result = runner.invoke(app, ["schema"])
    assert result.exit_code == 0
    assert result.stdout == (ROOT / "schema" / "factory-spec.v1.json").read_text(encoding="utf-8")
