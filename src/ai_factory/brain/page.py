"""The Brain's one page (brain.md, The page): server-rendered, with a little
JavaScript for the switches and "run now". The kill buttons come with T6."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, StrictUndefined, select_autoescape

from ai_factory.clients.brain import REQUEST_HEADER
from ai_factory.runtime.lifecycle import STATE_NAMES

TEMPLATES = Path(__file__).parent / "templates"

_env = Environment(
    loader=FileSystemLoader(TEMPLATES),
    autoescape=select_autoescape(["html"]),
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def page(status: dict[str, Any], others: list[dict[str, Any]], display: str, zone: str) -> str:
    tz = _zone(zone)

    def clock(value: Any) -> str:
        """An epoch or ISO time as the factory's local `HH:MM`."""
        at = _time(value)
        return "" if at is None else at.astimezone(tz).strftime("%H:%M")

    items = status.get("items") or {}
    shown = [(state, items[state]) for state in STATE_NAMES if items.get(state)]
    return _env.get_template("page.html").render(
        s=status,
        display=display,
        items=shown,
        others=others,
        clock=clock,
        header=REQUEST_HEADER,
    )


def _zone(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError):
        return UTC


def _time(value: Any) -> datetime | None:
    if isinstance(value, int | float) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, UTC)
    if isinstance(value, str):
        try:
            found = datetime.fromisoformat(value)
        except ValueError:
            return None
        return found if found.tzinfo else found.replace(tzinfo=UTC)
    return None
