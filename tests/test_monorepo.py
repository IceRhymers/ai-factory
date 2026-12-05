"""The monorepo's files from aif: each stack's project, `AGENTS.md`, the PR
template, `ci.yml` and the issue forms, against their golden trees."""

import shutil
import tomllib
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from ai_factory.render.monorepo import (
    BUG_FORM,
    FEATURE_FORM,
    HUMAN,
    Target,
    issue_forms,
    monorepo_files,
    targets,
)
from ai_factory.spec import FactorySpec, load, parse

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"
MINIMAL = ROOT / "tests" / "fixtures" / "specs" / "valid" / "minimal.yaml"
GOLDEN = ROOT / "tests" / "golden" / "monorepo"
FORMS = [BUG_FORM, FEATURE_FORM]


def _spec(path: Path = ACME, change: tuple[str, str] | None = None) -> FactorySpec:
    if change is None:
        spec = load(path).spec
    else:
        text = path.read_text(encoding="utf-8")
        assert change[0] in text
        spec = parse(text.replace(change[0], change[1], 1)).spec
    assert spec is not None
    return spec


def _yaml(text: str) -> dict[str, object]:
    data = YAML(typ="safe").load(text)
    assert isinstance(data, dict)
    return data


def _tree(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


@pytest.mark.parametrize("path", [ACME, MINIMAL], ids=["acme", "minimal"])
def test_the_golden_tree(path: Path, update_golden: bool) -> None:
    """acme creates its monorepo, from both stacks; the minimal spec adopts one."""
    golden = GOLDEN / ("acme" if path == ACME else path.stem)
    files = monorepo_files(_spec(path))
    if update_golden:
        shutil.rmtree(golden, ignore_errors=True)
        for name, text in files.items():
            (golden / name).parent.mkdir(parents=True, exist_ok=True)
            (golden / name).write_text(text, encoding="utf-8", newline="\n")
    have = _tree(golden)
    stale = sorted(name for name in {*files, *have} if files.get(name) != have.get(name))
    assert stale == [], f"{golden} is stale; run pytest --update-golden"


def test_a_created_monorepo() -> None:
    files = monorepo_files(_spec())
    assert list(files) == sorted(files)
    assert {".gitignore", ".github/workflows/ci.yml", "AGENTS.md", *FORMS} <= set(files)
    assert {path.split("/")[1] for path in files if path.startswith("projects/")} == {
        "app",
        "jobs",
    }
    for path, text in files.items():
        assert text.endswith("\n") and "\r" not in text, path
        if path.endswith(".py"):
            compile(text, path, "exec")
        elif path.endswith(".toml"):
            tomllib.loads(text)
        elif path.endswith((".yml", ".yaml")):
            _yaml(text)
    ci = _yaml(files[".github/workflows/ci.yml"])
    assert set(ci["jobs"]) >= set(_spec().pipeline.pr.required_ci)  # type: ignore[call-overload]


def test_an_adopted_monorepo_has_its_own_ci_and_gitignore() -> None:
    files = monorepo_files(_spec(MINIMAL))
    assert list(files) == [*FORMS, ".github/pull_request_template.md", "AGENTS.md"]


def test_the_issue_forms_go_to_the_tracker_repo() -> None:
    spec = _spec(MINIMAL, ("trust:", "tracker:\n  repo: example-org/mini-factory\n\ntrust:"))
    assert not set(FORMS) & set(monorepo_files(spec))
    assert list(issue_forms(spec)) == FORMS


def test_the_issue_forms() -> None:
    spec = _spec()
    forms = {path: _yaml(text) for path, text in issue_forms(spec).items()}
    for form in forms.values():
        assert form["labels"] == [HUMAN]
    feature = forms[FEATURE_FORM]["body"]
    assert isinstance(feature, list)
    labels = [field["attributes"]["label"] for field in feature]
    assert labels == spec.intake.prd.sections
    required = [field["attributes"]["label"] for field in feature if "validations" in field]
    assert required == ["Summary"]
    assert len({field["id"] for field in feature}) == len(feature)
    off = _spec(MINIMAL, ("trust:", "intake:\n  issues:\n    enabled: false\n\ntrust:"))
    assert issue_forms(off) == {}
    assert not set(FORMS) & set(monorepo_files(off))


def test_the_bundle_targets() -> None:
    assert targets(_spec(MINIMAL)) == [
        Target("dev", "development", True),
        Target("staging", "production", False),
        Target("prod", "production", False),
    ]
    names = [target.name for target in targets(_spec())]
    assert names == [env.bundle_target for env in _spec().release.environments]
    assert [target.default for target in targets(_spec())].count(True) == 1
