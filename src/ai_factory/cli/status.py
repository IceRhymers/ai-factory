"""`aif status` and `aif list`: what each factory's Brain says, as text
(m2-plan.md, Commands)."""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ai_factory.clients.brain import Brain
from ai_factory.clients.http import HttpError
from ai_factory.errors import AifError
from ai_factory.provision.paths import Paths
from ai_factory.provision.registration import Registration, registrations
from ai_factory.runtime.lifecycle import STATE_NAMES

Json = dict[str, Any]
SPEND = "not measured until M4"


def unreachable(
    registration: Registration, paths: Paths, error: HttpError | ValueError
) -> AifError:
    said = error.detail if isinstance(error, HttpError) and error.status is None else str(error)
    return AifError(
        f"{registration.factory}'s Brain at {registration.brain} can't be reached: {said}",
        f"run aif apply --only brain from the factory repo; its log is {paths.brain_log}",
    )


def fetch(registration: Registration, transport: httpx.BaseTransport | None) -> Json:
    client = Brain(registration.brain, transport=transport)
    try:
        return client.status()
    finally:
        client.close()


def status_lines(status: Mapping[str, Any]) -> list[str]:
    zone = _zone(str(status.get("timezone") or "UTC"))
    lines = [f"{status.get('factory')}: {status.get('status')}: {status.get('reason')}"]
    kill = status.get("killed")
    if kill:
        at = _clock(kill.get("at"), zone)
        lines.append(
            _row("killed", f"{kill.get('mode')}: {kill.get('reason')} ({kill.get('source')}, {at})")
        )
    lines.append(
        _row(
            "automations",
            " · ".join(_automation(a, zone) for a in status.get("automations") or [])
            or "Omnigent can't be reached",
        )
    )
    items = status.get("items") or {}
    shown = [f"{s} {items[s]}" for s in STATE_NAMES if items.get(s)]
    lines.append(_row("items", " · ".join(shown) or "none"))
    waiting = status.get("waiting") or {}
    notices, questions = int(waiting.get("notices", 0)), int(waiting.get("questions", 0))
    lines.append(_row("waiting", f"{_count(notices, 'notice')} · {_count(questions, 'question')}"))
    creds = [_credential(c) for c in status.get("credentials") or []]
    lines.append(_row("credentials", " · ".join(creds) or "not checked yet"))
    lines.append(_row("spend", SPEND))
    lines.append(_row("brain", str(status.get("brain"))))
    return lines


def listed(home: Path, platform: str, transport: httpx.BaseTransport | None) -> list[Json]:
    """Every registered factory, and what its Brain says; `down` when it doesn't answer."""
    out = []
    for found in registrations(home, platform):
        if isinstance(found, AifError):
            out.append(
                {
                    "factory": None,
                    "repo": None,
                    "brain": None,
                    "status": "unreadable",
                    "reason": found.message,
                }
            )
            continue
        row: Json = {"factory": found.factory, "repo": str(found.repo), "brain": found.brain}
        try:
            said = fetch(found, transport)
            row.update(status=said.get("status"), reason=said.get("reason"))
        except (HttpError, ValueError) as error:
            reason = (
                error.detail
                if isinstance(error, HttpError) and error.status is None
                else str(error)
            )
            row.update(status="down", reason=f"the Brain can't be reached: {reason}")
        out.append(row)
    return out


def list_lines(rows: Sequence[Mapping[str, Any]], home: Path) -> list[str]:
    if not rows:
        return ["No factories are registered on this machine; aif apply registers one."]
    table = [
        (
            str(r["factory"] or "?"),
            _tilde(r["repo"], home),
            str(r["brain"] or ""),
            f"{r['status']}: {r['reason']}",
        )
        for r in rows
    ]
    widths = [max(len(row[i]) for row in table) for i in range(3)]
    return [
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row[:3])) + "  " + row[3]
        for row in table
    ]


def _said(error: HttpError | ValueError) -> str:
    return error.detail if isinstance(error, HttpError) and error.status is None else str(error)


def _automation(a: Mapping[str, Any], zone: Any) -> str:
    key = a.get("key")
    if a.get("later"):
        return f"{key} {a['later']}"
    if not a.get("task_id"):
        return f"{key} not applied"
    word = "on" if a.get("state") == "active" else "off"
    if key != "tick":
        return f"{key} {word}"
    detail = [str(a.get("schedule"))]
    last = a.get("last_run")
    if last:
        result = "ok" if last.get("status") == "succeeded" else last.get("status")
        detail.append(f"{_clock(last.get('at'), zone)} {result}")
    return f"{key} {word} ({', '.join(detail)})"


def _credential(c: Mapping[str, Any]) -> str:
    text = f"{c.get('key')} {c.get('status')}"
    if c.get("expires_at"):
        text += f" (expires {str(c['expires_at'])[:10]})"
    if c.get("owner"):
        text += f" ({c['owner']})"
    return text


def _row(name: str, value: str) -> str:
    return f"  {name:<13} {value}"


def _clock(value: Any, zone: Any) -> str:
    at: datetime | None = None
    if isinstance(value, int | float) and not isinstance(value, bool):
        at = datetime.fromtimestamp(value, UTC)
    elif isinstance(value, str):
        try:
            at = datetime.fromisoformat(value)
        except ValueError:
            return value
    return "?" if at is None else at.astimezone(zone).strftime("%H:%M")


def _zone(name: str) -> Any:
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError):
        return UTC


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _tilde(path: str | None, home: Path) -> str:
    if path is None:
        return ""
    try:
        return "~/" + str(Path(path).relative_to(home))
    except ValueError:
        return path
