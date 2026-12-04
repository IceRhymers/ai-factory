"""The rules beyond the invalid fixtures: coverage, schedules and edge cases."""

from pathlib import Path

import pytest

from ai_factory.spec import parse, validate
from ai_factory.spec.issues import Issue
from ai_factory.spec.rules import rrule_problem

ROOT = Path(__file__).parent.parent
SPECS = ROOT / "tests" / "fixtures" / "specs"
MINIMAL = (SPECS / "valid" / "minimal.yaml").read_text(encoding="utf-8")
CORE = """
roles:
  foreman:   {}
  builder:   {}
  reviewer:  {}
  ci_medic:  {}
  release:   {}
  clarifier: {}
  janitor:   {}
"""


def _issues(extra: str = "", text: str = MINIMAL) -> list[Issue]:
    loaded = parse(text + extra)
    assert loaded.spec is not None, loaded.schema_issues
    return validate(loaded)


def test_every_rule_has_an_invalid_fixture() -> None:
    covered = {int(path.stem.split("-", 1)[0]) for path in (SPECS / "invalid").glob("*.yaml")}
    assert covered == set(range(1, 20))


@pytest.mark.parametrize(
    "rule",
    [
        "FREQ=MINUTELY;INTERVAL=10",
        "FREQ=MINUTELY;INTERVAL=15",
        "RRULE:FREQ=HOURLY",
        "FREQ=DAILY;BYHOUR=1,2;BYMINUTE=30",
        "FREQ=WEEKLY;BYDAY=MO;BYHOUR=9;BYMINUTE=0",
        "FREQ=DAILY;BYHOUR=2;BYMINUTE=30",
    ],
)
def test_good_schedules(rule: str) -> None:
    assert rrule_problem(rule) is None


@pytest.mark.parametrize(
    ("rule", "problem"),
    [
        ("FREQ=MINUTELY;INTERVAL=5", "fires 5 minutes apart"),
        ("FREQ=MINUTELY;INTERVAL=9", "fires 9 minutes apart"),
        ("FREQ=SECONDLY;INTERVAL=90", "fires 90 seconds apart"),
        ("FREQ=DAILY;BYHOUR=3;BYMINUTE=0,5", "fires 5 minutes apart"),
        ("FREQ=WEEKLY;BYDAY=TH;BYHOUR=9;BYMINUTE=0,5", "fires 5 minutes apart"),
        ("FREQ=YEARLY;COUNT=1", "fires only once"),
        ("FREQ=DAILY;UNTIL=20100101T000000Z", "never fires"),
        ("FREQ=FORTNIGHTLY", "isn't a valid RRULE: unknown recurrence frequency"),
        ("FREQ=DAILY;BYHOUR=25", "isn't a valid RRULE: hour must be in 0..23"),
    ],
)
def test_bad_schedules(rule: str, problem: str) -> None:
    found = rrule_problem(rule)
    assert found is not None
    assert problem in found


def test_a_close_pair_after_the_first_day() -> None:
    # Omnigent samples the day from the first fire, a Friday, and accepts this.
    # Sunday 23:55 and Monday 00:00 are 5 minutes apart.
    rule = "FREQ=WEEKLY;BYDAY=FR,SU,MO;BYHOUR=0,23;BYMINUTE=0,55"
    found = rrule_problem(rule)
    assert found is not None
    assert "5 minutes apart" in found


def test_logins_and_repos_ignore_case() -> None:
    text = MINIMAL.replace("  owner: alice\n", "  owner: Alice\n  directing_humans: [alice]\n")
    assert _issues(text=text) == []
    text = MINIMAL.replace("example-org/mini-monorepo", "Example-Org/Mini-Factory")
    assert [(i.rule, i.path) for i in _issues(text=text)] == [(12, "repos.monorepo.name")]
    text = MINIMAL.replace("example-org/mini-monorepo", "EXAMPLE-org/mini-monorepo")
    assert _issues(text=text) == []


def test_two_owners_name_both() -> None:
    text = MINIMAL.replace("example-org/mini-monorepo", "other-org/mini-monorepo")
    [issue] = _issues(text=text)
    assert issue.rule == 19
    assert "`other-org`" in issue.message
    assert "`example-org`" in issue.message


def test_without_test_checks_no_tester_is_needed() -> None:
    assert _issues(CORE) == []


def test_a_test_check_needs_the_tester() -> None:
    extra = (
        CORE
        + "release:\n  environments:\n    - {name: dev, stage: test}\n"
        + "    - {name: staging, stage: staging}\n    - {name: prod, stage: prod}\n"
        + "pipeline:\n  checks:\n    - {key: review, kind: review, role: reviewer}\n"
        + "    - {key: e2e, kind: test, role: tester, environment: dev}\n"
    )
    assert [(i.rule, i.path) for i in _issues(extra)] == [(4, "pipeline.checks[1].role")]
    assert _issues(extra.replace("  janitor:   {}\n", "  janitor:   {}\n  tester:    {}\n")) == []


def test_automation_settings_need_their_role_listed_not_enabled() -> None:
    extra = CORE.replace("  janitor:   {}", "  janitor:   {enabled: false}")
    assert _issues(extra + 'automations:\n  janitor: {rrule: "FREQ=DAILY;BYHOUR=4"}\n') == []


def test_optional_roles_can_be_off() -> None:
    for role in ("ci_medic", "janitor"):
        extra = CORE.replace(f"  {role + ':':<11}{{}}", f"  {role + ':':<11}{{enabled: false}}")
        assert _issues(extra) == [], role


def test_without_issue_intake_no_clarifier_is_needed() -> None:
    extra = CORE.replace("  clarifier: {}\n", "") + "intake:\n  issues: {enabled: false}\n"
    assert _issues(extra) == []


def test_the_clarifier_is_needed_when_items_can_reach_clarifying() -> None:
    extra = CORE.replace("  clarifier: {}\n", "  scout:     {}\n") + (
        "intake:\n  issues: {enabled: false}\n  scout:\n    enabled: true\n"
        "    sources:\n      - {kind: github, signals: [flaky_tests]}\n"
    )
    assert [(i.rule, i.path) for i in _issues(extra)] == [(2, "roles")]


def test_a_derived_project_prefix_points_at_the_display_name() -> None:
    long = "x" * 90
    text = MINIMAL.replace("  name: mini\n", f"  name: mini\n  display_name: {long}\n")
    [issue] = _issues(text=text)
    assert (issue.rule, issue.path) == (17, "factory.display_name")
    assert _issues(f"omnigent:\n  project_prefix: {long[:87]}\n", text=text) == []
