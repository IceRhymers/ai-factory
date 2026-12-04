"""Validates a loaded spec: the schema, then the rules."""

from dataclasses import replace

from ai_factory.spec import rules
from ai_factory.spec.issues import Issue
from ai_factory.spec.load import LoadedSpec


def validate(loaded: LoadedSpec) -> list[Issue]:
    """Every issue in the spec, with lines, in the order they appear in the file.

    Rules beyond the schema run only once the schema passes, since they read
    the model.
    """
    issues = list(loaded.schema_issues)
    if loaded.spec is not None:
        issues += [
            replace(issue, line=issue.line or loaded.line_of(issue.loc))
            for issue in rules.check(loaded.spec)
        ]
    return sorted(issues, key=Issue.sort_key)
