"""The survey against the fixture snapshots in tests/fixtures/snapshots/.

Each file holds cases: a snapshot of the tracker, the store's view, and what
the survey must return. The spec is acme's, with the file's and the case's
overrides merged in. Times are written as how long ago (`30m`, `7h`, `2d`) or
how long from now (`+2h`), from 09:00 in Chicago on 2026-12-07.

What the survey returns is compared in a short form, every field at once: a
field a case doesn't name must be empty.
"""

import io
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from ruamel.yaml import YAML

from ai_factory.runtime.lifecycle import LANES
from ai_factory.runtime.survey import survey
from ai_factory.runtime.survey.model import (
    Action,
    Claim,
    Dispatch,
    GateDecision,
    Host,
    ItemView,
    OpenEscalation,
    Recorded,
    ReleaseView,
    Run,
    Session,
    Survey,
    View,
)
from ai_factory.runtime.survey.release import next_version
from ai_factory.runtime.survey.tick import TICK_LANES, applies, depends_on
from ai_factory.runtime.tracker.model import Check, Item, Labels, PullRequest, Snapshot
from ai_factory.spec import FactorySpec, parse
from ai_factory.spec.model import Check as SpecCheck
from ai_factory.spec.model import duration

ROOT = Path(__file__).parent.parent
ACME = ROOT / "examples" / "acme" / "factory.yaml"
FIXTURES = Path(__file__).parent / "fixtures" / "snapshots"
NOW = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
PREFIX = "factory:"
YAML_SAFE = YAML(typ="safe", pure=True)


# reading a fixture


def _load(path: Path) -> Any:
    return YAML_SAFE.load(path.read_text(encoding="utf-8"))


def _merge(base: Any, over: Any) -> Any:
    if isinstance(base, dict) and isinstance(over, dict):
        out = dict(base)
        for key, value in over.items():
            out[key] = _merge(base.get(key), value) if key in base else value
        return out
    return over


def _spec(*overrides: Mapping[str, Any]) -> FactorySpec:
    raw = _load(ACME)
    for over in overrides:
        raw = _merge(raw, over or {})
    out = io.StringIO()
    YAML_SAFE.dump(raw, out)
    loaded = parse(out.getvalue())
    assert loaded.spec is not None, loaded.schema_issues
    return loaded.spec


def _when(value: Any, now: datetime) -> datetime:
    """`30m` ago, `+2h` from now, or a time."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    text = str(value)
    if text.startswith("+"):
        return now + duration(text[1:])
    return now - duration(text)


def _item(raw: Mapping[str, Any], now: datetime) -> Item:
    states = raw.get("state", [])
    states = [states] if isinstance(states, str) else states
    names = [PREFIX + s for s in states]
    names += [PREFIX + m for m in raw.get("modifiers", [])]
    names += ["role:" + r for r in raw.get("roles", [])]
    number = int(raw["n"])
    created = _when(raw.get("age", f"{30 * 24 * 60 - number}m"), now)
    return Item(
        number=number,
        title=raw.get("title", f"item {number}"),
        body=raw.get("body", ""),
        labels=Labels.read(names, PREFIX),
        author=raw.get("author", "alice"),
        created_at=created,
        updated_at=created,
        url=f"https://github.com/acme/acme-monorepo/issues/{number}",
    )


def _pull(raw: Mapping[str, Any], now: datetime) -> PullRequest:
    closes = raw.get("closes", [])
    closes = [closes] if isinstance(closes, int) else closes
    number = int(raw["n"])
    checks = tuple(Check(name, "run", state) for name, state in raw.get("checks", {}).items())
    return PullRequest(
        number=number,
        title=raw.get("title", f"pull {number}"),
        branch=raw.get("branch", f"factory/{closes[0] if closes else number}-x"),
        head_sha=str(raw["head"]),
        base="main",
        author="acme-factory[bot]",
        draft=False,
        body="".join(f"Closes #{n}\n" for n in closes),
        closes=tuple(closes),
        labels=(),
        checks=checks,
        created_at=now - timedelta(hours=1),
        updated_at=now - timedelta(hours=1),
        url=f"https://github.com/acme/acme-monorepo/pull/{number}",
        mergeable=raw.get("mergeable", True),
    )


def _gate(raw: Mapping[str, Any] | None) -> GateDecision | None:
    if raw is None:
        return None
    return GateDecision(raw.get("decision"), raw.get("sha"), tuple(raw.get("items", ())))


def _item_view(
    number: int, raw: Mapping[str, Any], pulls: list[PullRequest], now: datetime
) -> ItemView:
    pull = next((p for p in pulls if number in p.closes), None)
    pr = raw.get("pr", pull.number if pull else None)
    named = next((p for p in pulls if p.number == pr), None)
    dispatches = []
    for line in raw.get("dispatches", []):
        lane, ago, *rest = str(line).split()
        sha = rest[0] if rest and rest[0] != "-" else None
        check = rest[1] if len(rest) > 1 else None
        dispatches.append(Dispatch(lane, _when(ago, now), sha, check))
    verdicts = []
    for line in raw.get("verdicts", []):
        check, sha, verdict = str(line).split()
        verdicts.append(Recorded(check, sha, verdict))  # type: ignore[arg-type]
    paths = raw.get("paths")
    return ItemView(
        pr=pr,
        branch=raw.get("branch", named.branch if named else None),
        state=raw.get("ledger_state"),
        touched=_when(raw.get("touched", "1h"), now),
        dispatches=tuple(dispatches),
        verdicts=tuple(verdicts),
        same_as=dict(raw.get("same_as", {})),
        changed_paths=tuple(paths) if paths is not None else None,
        merge_gate=_gate(raw.get("merge_gate")),
        allowances=dict(raw.get("allow", {})),
    )


def _view(raw: Mapping[str, Any], snapshot: Snapshot, now: datetime) -> View:
    pulls = list(snapshot.pulls)
    outside = set(raw.get("unknown", [])) | set(raw.get("joining", []))
    raw_items = {int(k): v or {} for k, v in raw.get("items", {}).items()}
    numbers = {i.number for i in snapshot.items if i.number not in outside} | set(raw_items)
    kill = raw.get("kill") or {}
    host = raw.get("host") or {}
    release = raw.get("release") or {}
    return View(
        kill=kill.get("mode"),
        kill_reason=kill.get("reason", ""),
        host=Host(
            online=host.get("online", True),
            worktrees=host.get("worktrees", 3),
            free_disk_gb=host.get("free_disk_gb", 100),
        ),
        credentials=dict(raw.get("credentials", {})),
        items={n: _item_view(n, raw_items.get(n, {}), pulls, now) for n in sorted(numbers)},
        joining=frozenset(raw.get("joining", [])),
        claims=tuple(
            Claim(
                id=c["id"],
                item=int(c["item"]),
                lane=c.get("lane", "build"),
                role=c.get("role", "builder"),
                session=c.get("session"),
                claimed_at=_when(c.get("age", "15m"), now),
                stopped_at=_when(c["stopped"], now) if "stopped" in c else None,
            )
            for c in raw.get("claims", [])
        ),
        sessions=tuple(
            Session(s["id"], s.get("role", "builder"), s.get("item"), s.get("running", False))
            for s in raw.get("sessions", [])
        ),
        runs=tuple(
            Run(r["id"], r.get("key", "tick"), r.get("task", "task_tick"), r.get("running", False))
            for r in raw.get("runs", [])
        ),
        caller=raw.get("caller"),
        escalations=tuple(
            OpenEscalation(
                e["id"],
                int(e["item"]),
                e.get("default", "hold"),
                None if e.get("deadline") is None else _when(e["deadline"], now),
            )
            for e in raw.get("escalations", [])
        ),
        release=ReleaseView(
            integrated=tuple(release.get("integrated", ())),
            titles={int(k): v for k, v in release.get("titles", {}).items()},
            tags=tuple(release.get("tags", ())),
            prod_gate=_gate(release.get("prod_gate")),
        ),
    )


def _run(case: Mapping[str, Any], file_spec: Mapping[str, Any]) -> Survey:
    now = _when(case["now"], NOW) if "now" in case else NOW
    spec = _spec(file_spec, case.get("spec") or {})
    raw = case.get("snapshot") or {}
    control = raw.get("control")
    snapshot = Snapshot(
        taken_at=now,
        items=tuple(_item(i, now) for i in raw.get("items", [])),
        pulls=tuple(_pull(p, now) for p in raw.get("pulls", [])),
        control=_item({"n": 1000, **control}, now) if control is not None else None,
    )
    view = _view(case.get("view") or {}, snapshot, now)
    return survey(case.get("mode", "tick"), spec, snapshot, view, now)


# what it returns, in short


def _action(action: Action) -> str:
    parts = [action.lane]
    parts += [f"#{action.item}"] if action.item is not None else [f"#{n}" for n in action.items]
    parts += [action.check] if action.check else []
    parts += [f"v{action.version}"] if action.version else []
    parts += [f"replaces {action.replaces}"] if action.replaces else []
    return " ".join(parts)


def _short(found: Survey) -> dict[str, Any]:
    return {
        "go": found.go,
        "reason": found.reason,
        "actions": [_action(a) for a in found.actions],
        "moves": [f"#{m.item} {m.from_state} -> {m.to_state}" for m in found.moves],
        "unclaims": [u.claim for u in found.unclaims],
        "archives": [
            a.session
            + ("" if a.delete_worktree else " keep")
            + (f" run {a.run_origin}" if a.run_origin else "")
            for a in found.archives
        ],
        "escalations": [
            " ".join([f"#{e.item}", e.kind, *([e.cap] if e.cap else [])]) for e in found.escalations
        ],
        "gate_notices": [
            " ".join(
                [
                    g.gate,
                    *([f"#{g.item}"] if g.item else []),
                    *(f"#{n}" for n in g.items),
                    *([g.sha] if g.sha else []),
                ]
            )
            for g in found.gate_notices
        ],
        "defaults": [f"{d.escalation} {d.option}" for d in found.defaults],
        "repairs": [
            " ".join([f"#{r.item}", *(f"+{a}" for a in r.add), *(f"-{x}" for x in r.remove)])
            for r in found.repairs
        ],
        "joins": list(found.joins),
        "held": dict(found.held),
    }


def _expected(raw: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "go": True,
        "reason": "",
        **{key: [] for key in ("actions", "moves", "unclaims", "archives", "escalations")},
        **{key: [] for key in ("gate_notices", "defaults", "repairs", "joins")},
        "held": {},
    }
    unknown = set(raw) - set(out)
    assert not unknown, f"unknown keys in expect: {unknown}"
    return out | dict(raw)


def _cases() -> list[Any]:
    out = []
    for path in sorted(FIXTURES.glob("*.yaml")):
        data = _load(path)
        for case in data["cases"]:
            name = f"{path.stem}: {case['name']}"
            out.append(pytest.param(data.get("spec") or {}, case, id=name))
    return out


@pytest.mark.parametrize(("file_spec", "case"), _cases())
def test_fixture(file_spec: Mapping[str, Any], case: Mapping[str, Any]) -> None:
    assert _short(_run(case, file_spec)) == _expected(case.get("expect") or {})


def test_every_tick_lane_has_a_fixture() -> None:
    picked = set()
    for path in FIXTURES.glob("*.yaml"):
        for case in _load(path)["cases"]:
            for action in (case.get("expect") or {}).get("actions", []):
                picked.add(action.split()[0])
    assert {lane.name for lane in TICK_LANES} | {"prod"} <= picked


# the pieces


def test_tick_lanes_are_protocols_first_eight() -> None:
    assert [lane.name for lane in TICK_LANES] == [lane.name for lane in LANES[:8]]
    assert [lane.name for lane in TICK_LANES] == [
        "merge",
        "test",
        "review",
        "conflict",
        "rework",
        "resume",
        "ci_fix",
        "build",
    ]


def test_depends_on() -> None:
    body = "## Summary\nx\n\nDepends on #12, #13 and #12\n- depends on: #4\nNot depends on #9"
    assert depends_on(body) == (12, 13, 4)
    assert depends_on("") == ()


def test_applies() -> None:
    check = SpecCheck(key="security", kind="review", role="reviewer", paths=["**/auth/**"])
    assert applies(check, None)
    assert applies(check, ("src/auth/login.py",))
    assert applies(check, ("auth/login.py",))
    assert not applies(check, ("src/main.py",))
    assert applies(SpecCheck(key="review", kind="review", role="reviewer"), ("src/main.py",))


def test_versions() -> None:
    calver = _spec({})
    semver = _spec({"release": {"versioning": "semver"}})

    def version(spec: FactorySpec, tags: list[str], titles: list[str], now: datetime = NOW) -> str:
        view = View(
            release=ReleaseView(
                titles=dict(enumerate(titles, 1)),
                tags=tuple(tags),
            )
        )
        return next_version(spec, view, tuple(range(1, len(titles) + 1)), now)

    assert version(calver, [], ["fix: x"]) == "2026.12.07.1"
    assert version(calver, ["v2026.12.07.1", "v2026.12.07.3", "v2026.12.06.9"], []) == (
        "2026.12.07.4"
    )
    late = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)
    assert version(calver, [], [], late) == "2026.12.07.1", "the date is Chicago's"
    assert version(semver, [], ["feat: x"]) == "0.1.0"
    assert version(semver, ["v1.2.3", "v1.10.0", "v0.9.9", "nightly"], ["fix: y"]) == "1.10.1"
    assert version(semver, ["v1.2.3"], ["fix: a", "feat(api): b"]) == "1.3.0"
    assert version(semver, ["v1.2.3"], ["feat!: c"]) == "2.0.0"
    assert version(semver, ["v1.2.3"], ["fix: d\n\nBREAKING CHANGE: e"]) == "2.0.0"


def test_escalation_questions() -> None:
    case = {
        "snapshot": {
            "items": [
                {"n": 1, "state": "building"},
                {"n": 2, "state": "in-review"},
            ]
        },
        "view": {
            "items": {
                1: {"dispatches": ["resume 3h", "resume 2h"]},
                2: {"pr": None, "touched": "7h"},
            }
        },
    }
    found = _run(case, {})
    cap, orphan = found.escalations
    assert cap.question == (
        "#1 has had 2 resumes, the most `limits.attempts.resumes` allows. "
        "Try once more, hold it, or drop it?"
    )
    assert [o.key for o in cap.options] == ["retry", "hold", "drop"]
    assert cap.default == "hold"
    assert orphan.question == (
        "#2 has been `in-review` for 7 hours with no lane picking it up. "
        "Send it back to ready, hold it, or drop it?"
    )
    assert [(o.key, o.effect) for o in orphan.options] == [
        ("ready", "ready"),
        ("hold", "hold"),
        ("drop", "drop"),
    ]


def test_moves_and_unclaims_say_why() -> None:
    case = {
        "snapshot": {
            "items": [{"n": 1, "state": "ready-to-merge"}, {"n": 2, "state": "building"}],
            "pulls": [{"n": 11, "closes": 1, "head": "bbbbbbbbbb", "checks": {"ci": "success"}}],
        },
        "view": {
            "items": {1: {"verdicts": ["review aaaa pass", "e2e aaaa pass"]}},
            "claims": [{"id": "c2", "item": 2, "stopped": "45m"}],
        },
    }
    found = _run(case, {"pipeline": {"checks": [_check("review"), _check("e2e", "test")]}})
    assert found.moves[0].reason == "new head bbbbbbb: the verdicts were for an earlier one"
    assert found.unclaims[0].reason == "stalled: its session stopped 45 minutes ago"


def _check(key: str, kind: str = "review") -> dict[str, str]:
    return {"key": key, "kind": kind, "role": "reviewer" if kind == "review" else "tester"}
