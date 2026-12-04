"""Validates a loaded spec: the schema, then the rules."""

from collections.abc import Iterable
from dataclasses import replace

from ai_factory.spec import rules
from ai_factory.spec.issues import Issue
from ai_factory.spec.load import LoadedSpec


def validate(loaded: LoadedSpec) -> list[Issue]:
    """Every issue in the spec, with lines, in the order they appear in the file.

    Rules beyond the schema run only once the schema passes, since they read
    the model. Rule 13 needs the bundles rendered, so render/files.py runs it.
    """
    issues = list(loaded.schema_issues)
    if loaded.spec is not None:
        issues += rules.check(loaded.spec)
    return located(loaded, issues)


def located(loaded: LoadedSpec, issues: Iterable[Issue]) -> list[Issue]:
    """`issues` with their lines in the spec, in the order they appear in it."""
    out = [replace(issue, line=issue.line or loaded.line_of(issue.loc)) for issue in issues]
    return sorted(out, key=Issue.sort_key)
