"""The Brain's store: its tables, the ledger, the kill switch, the status,
claims, and writes from many threads."""

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import insert, inspect, select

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
