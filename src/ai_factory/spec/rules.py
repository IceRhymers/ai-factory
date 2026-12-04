"""Validation rules that need more than the schema: each a function, spec → issues.

Rule numbers are those in docs/design/factory-spec.md. Rule 13 checks the
rendered bundles, so it lives in `render.omnigent_check`.
"""

from collections.abc import Callable, Iterator

from ai_factory.spec.issues import Issue
from ai_factory.spec.model import CATALOG_ROLES, FactorySpec

Rule = Callable[[FactorySpec], Iterator[Issue]]

RULES: list[Rule] = []


def rule(check: Rule) -> Rule:
    RULES.append(check)
    return check


def check(spec: FactorySpec) -> list[Issue]:
    """Run every rule on a spec that passed the schema."""
    return [issue for run in RULES for issue in run(spec)]


# Rule 1: the schema parts pydantic can't express.


@rule
def rule_1_not_supported_yet(spec: FactorySpec) -> Iterator[Issue]:
    if spec.tracker.kind == "jira":
        yield Issue(
            1,
            ("tracker", "kind"),
            "the Jira tracker is not supported yet; it arrives in M5",
            "use kind: github",
        )
    if spec.agents.guardrails:
        yield Issue(
            1,
            ("agents", "guardrails"),
            "guardrail packs are not supported yet",
            "set guardrails: []",
        )


@rule
def rule_1_jira_fields(spec: FactorySpec) -> Iterator[Issue]:
    if spec.tracker.kind == "jira":
        return
    for field in ("site", "project", "status_map"):
        if field in spec.tracker.model_fields_set:
            yield Issue(
                1,
                ("tracker", field),
                f"`tracker.{field}` is only for kind: jira",
                "remove it",
            )


@rule
def rule_1_custom_role_names(spec: FactorySpec) -> Iterator[Issue]:
    for name in spec.roles.custom:
        if name in CATALOG_ROLES:
            yield Issue(
                1,
                ("roles", "custom", name),
                f"custom role `{name}` has a catalog role's name",
                f"rename it, or configure the catalog role as roles.{name}",
            )
