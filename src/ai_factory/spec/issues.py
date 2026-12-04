"""Validation issues: a rule number, a path in the spec, a line and a message."""

import re
from dataclasses import dataclass
from typing import Any

Loc = tuple[str | int, ...]
"""A path into the spec, such as ("pipeline", "checks", 1, "role")."""

_PLAIN_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def format_loc(loc: Loc) -> str:
    """Write a path as `pipeline.checks[1].role`."""
    out = ""
    for part in loc:
        if isinstance(part, int):
            out += f"[{part}]"
        elif _PLAIN_KEY.match(part):
            out += f".{part}" if out else part
        else:
            out += f"[{part!r}]"
    return out


@dataclass(frozen=True)
class Issue:
    """One reason a spec is invalid.

    `message` and `fix` are written for an agent as much as for a person: the
    Architect runs `aif validate --json` until the spec is valid.
    """

    rule: int
    loc: Loc
    message: str
    fix: str | None = None
    line: int | None = None

    @property
    def path(self) -> str:
        return format_loc(self.loc)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "path": self.path,
            "line": self.line,
            "message": self.message,
            "fix": self.fix,
        }

    def sort_key(self) -> tuple[int, int, str]:
        return (self.line or 0, self.rule, self.path)
