"""The signed comment: what the factory posts on an item, as the App, each time
the ledger records something about it.

Its text is for people. The signature names the factory and who acted. The
trailer, an HTML comment GitHub doesn't show, is for the Brain:

    <!-- factory: {"v": 1, "factory": "acme", "event": "claim", ...} -->

so `aif brain rebuild` can later rebuild claims, attempts and escalations from
the comments alone (m2-plan.md, D15). In the JSON, `--` is written `-\\u002d`,
so no value can end the HTML comment early.
"""

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

VERSION = 1
TRAILER = re.compile(r"<!-- factory: (\{.*?\}) -->", re.DOTALL)


@dataclass(frozen=True)
class Trailer:
    factory: str
    event: str
    """What the ledger recorded: `claim`, `transition`, `verdict`, …"""
    fields: dict[str, Any] = field(default_factory=dict)
    """The rest: item, role, session, claim, sha, from and to, as the event has them."""
    v: int = VERSION


def render(
    text: str,
    *,
    signature: str,
    factory: str,
    event: str,
    fields: Mapping[str, Any] | None = None,
) -> str:
    """The comment's body: the text, the signature, and the trailer last."""
    data = {"v": VERSION, "factory": factory, "event": event, **(fields or {})}
    encoded = json.dumps(data, ensure_ascii=False, sort_keys=False).replace("--", "-\\u002d")
    return f"{text.rstrip()}\n\n— {signature}\n\n<!-- factory: {encoded} -->\n"


def parse(body: str) -> Trailer | None:
    """The comment's last trailer, if it has one that reads."""
    for match in reversed(list(TRAILER.finditer(body or ""))):
        try:
            data = json.loads(match[1])
        except ValueError:
            continue
        if (
            isinstance(data, dict)
            and isinstance(data.get("v"), int)
            and isinstance(data.get("factory"), str)
            and isinstance(data.get("event"), str)
        ):
            v, factory, event = data.pop("v"), data.pop("factory"), data.pop("event")
            return Trailer(factory, event, data, v)
    return None
