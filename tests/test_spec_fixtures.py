"""Sample specs: every valid one passes, and every invalid one fails as its header says.

An invalid fixture is `invalid/<rule>-<case>.yaml`. Its header names each
issue it expects, one a line, as `# expect: <rule> <path>`; the path is left
out for the spec as a whole. The issues must match exactly. Fixtures run the
full check, as `aif validate` does, so rule 13 fixtures render their bundles;
their overlays are in `invalid/roles/`.
"""

from pathlib import Path

import pytest

from ai_factory.render.files import check
from ai_factory.spec import SpecReadError, load, parse, validate

ROOT = Path(__file__).parent.parent
SPECS = ROOT / "tests" / "fixtures" / "specs"
VALID = [ROOT / "examples" / "acme" / "factory.yaml", *sorted((SPECS / "valid").glob("*.yaml"))]
INVALID = sorted((SPECS / "invalid").glob("*.yaml"))


def _expected(path: Path) -> set[tuple[int, str]]:
    expected = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("# expect:"):
            rule, _, where = line.removeprefix("# expect:").strip().partition(" ")
            expected.add((int(rule), where.strip()))
    return expected


def _name(path: Path) -> str:
    return path.stem if path.parent.name != "acme" else "acme"


@pytest.mark.parametrize("path", VALID, ids=_name)
def test_valid(path: Path) -> None:
    issues = validate(load(path))
    assert issues == [], "\n".join(f"{i.rule} {i.path}: {i.message}" for i in issues)


@pytest.mark.parametrize("path", INVALID, ids=_name)
def test_invalid(path: Path) -> None:
    expected = _expected(path)
    assert expected, f"{path.name} names no expected issue"
    assert int(path.stem.split("-", 1)[0]) in {rule for rule, _ in expected}, (
        f"{path.name} expects no issue for the rule its name gives"
    )
    issues = check(load(path), path.parent).issues
    assert {(i.rule, i.path) for i in issues} == expected
    for issue in issues:
        assert issue.message
        assert issue.line is not None


def test_issue_lines_and_hints() -> None:
    issues = validate(load(SPECS / "invalid" / "1-unknown-key.yaml"))
    [issue] = issues
    text = (SPECS / "invalid" / "1-unknown-key.yaml").read_text(encoding="utf-8")
    assert issue.line is not None
    assert text.splitlines()[issue.line - 1].strip().startswith("timezon:")
    assert issue.fix == "did you mean `timezone`?"


def test_issue_as_dict() -> None:
    [issue] = validate(load(SPECS / "invalid" / "1-bad-duration.yaml"))
    assert issue.as_dict() == {
        "rule": 1,
        "path": "escalation.deadline",
        "line": issue.line,
        "message": "`deadline` can't be `12 hours`",
        "fix": "a duration is a whole number and a unit (m, h or d), such as 30m, 12h or 3d",
    }


def test_issues_are_in_file_order() -> None:
    issues = validate(load(SPECS / "invalid" / "1-unknown-source-key.yaml"))
    lines = [issue.line or 0 for issue in issues]
    assert lines == sorted(lines)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SpecReadError, match="doesn't exist"):
        load(tmp_path / "factory.yaml")


def test_not_yaml() -> None:
    with pytest.raises(SpecReadError) as caught:
        parse("spec_version: 1\nfactory: [\n")
    assert caught.value.message.startswith("not valid YAML")
    assert caught.value.line == 3


def test_duplicate_key() -> None:
    with pytest.raises(SpecReadError) as caught:
        parse("spec_version: 1\nfactory: {name: a}\nfactory: {name: b}\n")
    assert caught.value.message == "`factory` is set twice in the same mapping"
    assert caught.value.line == 3
