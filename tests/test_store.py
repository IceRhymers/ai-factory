"""The Brain's store: its tables, the ledger, the kill switch, the status,
claims, and writes from many threads."""

import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import insert, inspect, select, text

from ai_factory.brain.store import TABLES, Store, claims, ledger


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    store = Store(f"sqlite:///{tmp_path / 'state' / 'brain.db'}")
    store.create()
    yield store
    store.close()


def test_the_tables(tmp_path: Path, store: Store) -> None:
    assert set(TABLES) <= set(inspect(store.engine).get_table_names())
    assert "spend" not in inspect(store.engine).get_table_names()
    assert (tmp_path / "state").stat().st_mode & 0o777 == 0o700
    store.create()


def test_a_column_added_since_is_added_in_place(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'old.db'}"
    old = Store(url)
    with old.write() as conn:
        conn.execute(text("CREATE TABLE actions (id VARCHAR PRIMARY KEY, survey INTEGER NOT NULL)"))
        conn.execute(text("INSERT INTO actions (id, survey) VALUES ('act_1', 1)"))
    old.create()
    columns = {c["name"] for c in inspect(old.engine).get_columns("actions")}
    assert {"check", "session", "sha"} <= columns
    with old.read() as conn:
        assert conn.execute(text("SELECT id FROM actions")).scalars().all() == ["act_1"]
    old.close()


def test_a_column_that_may_be_null_now_is_relaxed(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'old.db'}"
    old = Store(url)
    with old.write() as conn:
        conn.execute(
            text(
                "CREATE TABLE escalations (id VARCHAR PRIMARY KEY, item INTEGER NOT NULL, "
                'question TEXT NOT NULL, options JSON NOT NULL, "default" VARCHAR NOT NULL, '
                "deadline DATETIME NOT NULL, route VARCHAR NOT NULL, status VARCHAR NOT NULL, "
                "opened_at DATETIME NOT NULL)"
            )
        )
        conn.execute(text("CREATE INDEX ix_escalations_item ON escalations (item)"))
        conn.execute(
            text(
                "INSERT INTO escalations VALUES ('esc_1', 7, 'Which?', '[]', 'a', "
                "'2026-12-07 10:00:00', 'ask', 'open', '2026-12-07 09:00:00')"
            )
        )
    old.create()
    found = inspect(old.engine)
    columns = {c["name"]: c["nullable"] for c in found.get_columns("escalations")}
    assert columns["deadline"] and not columns["item"]
    assert {"session", "answered_at"} <= set(columns)
    assert [i["name"] for i in found.get_indexes("escalations")] == ["ix_escalations_item"]
    assert "escalations_old" not in found.get_table_names()
    escalation = old.escalation("esc_1")
    assert escalation is not None
    assert escalation["deadline"] == datetime(2026, 12, 7, 10, tzinfo=UTC)
    old.create()
    old.close()


def test_the_ledger(store: Store) -> None:
    first = store.record("survey", detail={"mode": "tick", "actions": 2})
    second = store.record(
        "transition", item=7, role="builder", from_state="building", to_state="in-review"
    )
    assert second == first + 1
    with store.read() as conn:
        rows = conn.execute(select(ledger).order_by(ledger.c.id)).mappings().all()
    assert [(r["event"], r["item"], r["detail"]) for r in rows] == [
        ("survey", None, {"mode": "tick", "actions": 2}),
        ("transition", 7, {}),
    ]
    assert rows[0]["at"].tzinfo is not None


def test_the_kill_switch(store: Store) -> None:
    assert store.kill() is None
    assert not store.clear_kill("page")
    set_ = store.set_kill("soft", "a bad deploy", "page")
    found = store.kill()
    assert found == set_
    assert found is not None
    assert found.at.tzinfo is not None
    store.set_kill("drain", "a restart", "drain", resume_on_start=True)
    found = store.kill()
    assert found is not None
    assert (found.mode, found.resume_on_start) == ("drain", True)
    assert store.clear_kill("cli")
    assert store.kill() is None
    with store.read() as conn:
        events = conn.execute(select(ledger.c.event)).scalars().all()
    assert events == ["kill", "kill", "resume"]


def test_the_status_is_recorded_when_it_changes(store: Store) -> None:
    assert store.status() is None
    assert store.set_status("running", "1 building")
    assert not store.set_status("running", "1 building")
    assert store.set_status("degraded", "the App's token can't be minted")
    found = store.status()
    assert found is not None
    assert (found.status, found.reason) == ("degraded", "the App's token can't be minted")


def test_claims(store: Store) -> None:
    now = datetime.now(UTC)
    with store.write() as conn:
        conn.execute(
            insert(claims).values(id="c1", item=7, lane="build", role="builder", claimed_at=now)
        )
    claim = store.live_claim(7)
    assert claim is not None
    assert claim["id"] == "c1"
    assert store.live_claim(8) is None
    assert store.release("c1", "done")
    assert not store.release("c1", "again")
    assert store.live_claim(7) is None


def test_a_claim_and_its_session(store: Store) -> None:
    claim = store.claim(
        item=7, lane="build", role="builder", from_state="ready", to_state="building"
    )
    assert claim is not None
    assert (
        store.claim(item=7, lane="resume", role="builder", from_state=None, to_state=None) is None
    )
    found = store.get_claim(claim)
    assert found is not None
    assert (found["session"], found["from_state"], found["to_state"]) == (None, "ready", "building")
    [row] = store.ledger(7)
    assert (row["event"], row["claim"], row["detail"]) == ("claim", claim, {"lane": "build"})

    store.bind(claim, "conv_1")
    assert [c["session"] for c in store.live_claims()] == ["conv_1"]
    assert store.held(7, "conv_1", "builder")
    assert not store.held(7, "conv_1", "reviewer")
    assert not store.held(8, "conv_1", "builder")
    assert store.release(claim, "done")
    assert store.live_claims() == []
    assert store.held(7, "conv_1", "builder")
    again = store.claim(item=7, lane="review", role="reviewer", from_state=None, to_state=None)
    assert again is not None and again != claim
    assert store.get_claim("claim_missing") is None


def test_a_surveys_actions(store: Store) -> None:
    survey = store.record("survey", detail={"mode": "tick"})
    found = [
        {"lane": "build", "item": 7, "role": "builder", "state": "ready", "sha": None},
        {"lane": "review", "item": 8, "role": "reviewer", "state": "in-review", "sha": "abc"}
        | {"check": "review"},
    ]
    ids = store.save_actions(survey, found)
    assert len(set(ids)) == 2
    assert store.save_actions(survey, []) == []
    action = store.action(ids[1])
    assert action is not None
    assert (action["survey"], action["item"], action["sha"], action["check"]) == (
        survey,
        8,
        "abc",
        "review",
    )
    assert action["session"] is None
    store.dispatched(ids[1], "conv_1")
    assert (store.action(ids[1]) or {})["session"] == "conv_1"
    assert store.action("act_missing") is None


def test_an_escalation_and_its_answer(store: Store) -> None:
    deadline = datetime.now(UTC)
    options = [{"key": "a", "label": "A"}, {"key": "b", "label": "B"}]
    first = store.open_escalation(
        item=7,
        question="Which?",
        options=options,
        default="a",
        deadline=deadline,
        previous_state="building",
        route="ask",
        session="conv_1",
    )
    second = store.open_escalation(
        item=8,
        question="Why?",
        options=options,
        default="b",
        deadline=deadline,
        previous_state=None,
        route="notice",
        session=None,
    )
    assert [e["id"] for e in store.open_escalations()] == [first, second]
    assert [e["id"] for e in store.open_escalations(7)] == [first]
    found = store.escalation(first)
    assert found is not None
    assert (found["options"], found["deadline"], found["status"]) == (options, deadline, "open")
    assert store.answer(first, "b", "alice")
    assert not store.answer(first, "a", "alice")
    found = store.escalation(first)
    assert found is not None
    assert (found["status"], found["answer"], found["answered_by"]) == ("answered", "b", "alice")
    assert [e["id"] for e in store.open_escalations()] == [second]
    assert store.escalation("esc_missing") is None


def test_a_notice_queued_posted_pressed_and_resolved(store: Store) -> None:
    options = [{"key": "a", "label": "A", "effect": "resume"}]
    escalation = store.open_escalation(
        item=7,
        question="Which?",
        options=options,
        default="a",
        deadline=None,
        previous_state="building",
        route="notice",
        session=None,
    )
    first = store.queue_notice(
        factory="acme",
        kind="escalation",
        item=7,
        escalation=escalation,
        options=options,
        default="a",
        wait="4h",
    )
    second = store.queue_notice(
        factory="acme",
        kind="gate",
        item=8,
        options=options,
        default="a",
        wait="4h",
        gate="merge",
        sha="abc",
    )
    found = store.notice(first)
    assert found is not None
    assert (found["topic"], found["options"], found["items"]) == (f"acme:{first}", options, [])
    assert found["queued_at"] is not None and found["posted_at"] is None
    assert store.open_notices() == 2
    assert [n["id"] for n in store.notices(unresolved=True)] == [first, second]

    at = datetime(2026, 12, 7, 10, tzinfo=UTC)
    due = datetime(2026, 12, 7, 14, tzinfo=UTC)
    assert store.posted(first, "inb_1", at, due)
    assert not store.posted(first, "inb_2", at, due)
    found = store.notice(first)
    assert found is not None
    assert (found["inbox_item"], found["posted_at"], found["deadline"]) == ("inb_1", at, due)
    assert (store.escalation(escalation) or {})["deadline"] == due

    assert store.pressed(first, 0, "go on")
    assert not store.pressed(first, 0, "again")
    found = store.notice(first)
    assert found is not None
    assert (found["option"], found["note"], found["resolved_at"]) == (0, "go on", None)
    assert store.resolve_notice(first, 0)
    assert not store.resolve_notice(first, 0)
    assert not store.pressed(first, 0, "late")
    assert store.resolve_notice(second, None)
    assert store.open_notices() == 0
    assert store.notices(unresolved=True) == []
    assert len(store.notices()) == 2
    assert store.notices(resolved_since=datetime.now(UTC) + timedelta(hours=1)) == []
    assert len(store.notices(resolved_since=at)) == 2
    assert store.notice("ntc_missing") is None


def test_writes_from_many_threads(store: Store) -> None:
    def write(n: int) -> None:
        for i in range(20):
            store.record("kick", item=n, detail={"i": i})

    threads = [threading.Thread(target=write, args=(n,)) for n in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    with store.read() as conn:
        assert len(conn.execute(select(ledger.c.id)).all()) == 160
