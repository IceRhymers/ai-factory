"""The Brain's store: operational state only, with SQLAlchemy Core on SQLite
(m2-plan.md, D7). Work state stays in the tracker.

The tables are brain.md's (Store), but `spend`, which is M4's. The tools and
loops run in worker threads, so every write goes through `write()`, behind one
lock, in one transaction.
"""

import json
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Connection,
    DateTime,
    Engine,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    TypeDecorator,
    create_engine,
    event,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.engine import make_url

from ai_factory.provision.paths import private_dir

SCHEMA_VERSION = 1

metadata = MetaData()


class UtcDateTime(TypeDecorator[datetime]):
    """A time stored as UTC and read back aware: SQLite keeps no zone."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        return None if value is None else value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        return None if value is None else value.replace(tzinfo=UTC)


def _time() -> Column[Any]:
    return Column("at", UtcDateTime(), nullable=False)


meta = Table(
    "meta",
    metadata,
    Column("key", String, primary_key=True),
    Column("value", String, nullable=False),
)

kill = Table(
    "kill",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("mode", String, nullable=False, comment="`soft`, `hard` or `drain`."),
    Column("reason", Text, nullable=False),
    Column(
        "source",
        String,
        nullable=False,
        comment="`page`, `cli`, `control_issue`, `drain`, `retire`.",
    ),
    Column("at", UtcDateTime(), nullable=False),
    Column("resume_on_start", Boolean, nullable=False, default=False),
)

status_history = Table(
    "status_history",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    _time(),
    Column("status", String, nullable=False),
    Column("reason", Text, nullable=False),
)

credentials = Table(
    "credentials",
    metadata,
    Column("key", String, primary_key=True),
    Column("kind", String, nullable=False),
    Column("checked_at", UtcDateTime()),
    Column("status", String, nullable=False),
    Column("error", Text),
    Column("expires_at", UtcDateTime()),
    Column("owner", String),
    Column("last_login", UtcDateTime()),
)

automation_snapshot = Table(
    "automation_snapshot",
    metadata,
    Column("key", String, primary_key=True),
    Column("task_id", String, nullable=False),
    Column("state", String, nullable=False),
)

ledger = Table(
    "ledger",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    _time(),
    Column("event", String, nullable=False, index=True),
    Column("item", Integer, index=True),
    Column("role", String),
    Column("session", String),
    Column("claim", String),
    Column("sha", String),
    Column("from_state", String),
    Column("to_state", String),
    Column("detail", JSON, nullable=False, default=dict),
)

actions = Table(
    "actions",
    metadata,
    Column("id", String, primary_key=True),
    Column(
        "survey", Integer, nullable=False, comment="The ledger row of the survey that returned it."
    ),
    Column("lane", String, nullable=False),
    Column("item", Integer),
    Column("role", String, nullable=False),
    Column("state", String),
    Column("sha", String),
    Column("session", String),
    Column("created_at", UtcDateTime(), nullable=False),
)

claims = Table(
    "claims",
    metadata,
    Column("id", String, primary_key=True),
    Column("item", Integer, nullable=False, index=True),
    Column("lane", String, nullable=False),
    Column("role", String, nullable=False),
    Column("session", String),
    Column("claimed_at", UtcDateTime(), nullable=False),
    Column("released_at", UtcDateTime()),
    Column("reason", Text),
)

escalations = Table(
    "escalations",
    metadata,
    Column("id", String, primary_key=True),
    Column("item", Integer, nullable=False, index=True),
    Column("question", Text, nullable=False),
    Column("options", JSON, nullable=False),
    Column("default", String, nullable=False),
    Column("deadline", UtcDateTime(), nullable=False),
    Column("previous_state", String),
    Column("route", String, nullable=False, comment="`ask` or `notice`."),
    Column("session", String),
    Column("status", String, nullable=False, comment="`open`, `answered` or `expired`."),
    Column("answer", String),
    Column("answered_by", String),
    Column("opened_at", UtcDateTime(), nullable=False),
    Column("answered_at", UtcDateTime()),
)

notices = Table(
    "notices",
    metadata,
    Column("id", String, primary_key=True),
    Column(
        "kind",
        String,
        nullable=False,
        comment="`escalation`, `gate` or `credential` in M2; `triage` and `budget` in M4.",
    ),
    Column("item", Integer),
    Column("escalation", String),
    Column("topic", String, nullable=False, index=True),
    Column("inbox_item", String),
    Column("posted_at", UtcDateTime()),
    Column("resolved_at", UtcDateTime()),
    Column("option", Integer, comment="The button pressed, by its index."),
)

TABLES = (
    "kill",
    "status_history",
    "credentials",
    "automation_snapshot",
    "ledger",
    "actions",
    "claims",
    "escalations",
    "notices",
)
"""brain.md's tables, but `spend`."""


@dataclass(frozen=True)
class Kill:
    mode: str
    reason: str
    source: str
    at: datetime
    resume_on_start: bool


@dataclass(frozen=True)
class Status:
    status: str
    reason: str
    at: datetime


class Store:
    def __init__(self, url: str) -> None:
        self.url = url
        parsed = make_url(url)
        args: dict[str, Any] = {}
        if parsed.get_backend_name() == "sqlite":
            database = parsed.database or ""
            if database and database != ":memory:":
                private_dir(Path(database).parent)
            args["connect_args"] = {"check_same_thread": False}
        self.engine: Engine = create_engine(url, **args)
        if parsed.get_backend_name() == "sqlite":
            event.listen(self.engine, "connect", _sqlite_pragmas)
        self._lock = threading.Lock()

    def create(self) -> None:
        """Make the tables that aren't there yet."""
        with self.write() as conn:
            metadata.create_all(conn)
            found = conn.execute(select(meta.c.value).where(meta.c.key == "schema")).scalar()
            if found is None:
                conn.execute(insert(meta).values(key="schema", value=str(SCHEMA_VERSION)))

    def close(self) -> None:
        self.engine.dispose()

    @contextmanager
    def write(self) -> Iterator[Connection]:
        """One transaction, behind the store's one lock."""
        with self._lock, self.engine.begin() as conn:
            yield conn

    @contextmanager
    def read(self) -> Iterator[Connection]:
        with self.engine.connect() as conn:
            yield conn

    # the ledger

    def record(
        self,
        event_name: str,
        *,
        item: int | None = None,
        role: str | None = None,
        session: str | None = None,
        claim: str | None = None,
        sha: str | None = None,
        from_state: str | None = None,
        to_state: str | None = None,
        detail: Mapping[str, Any] | None = None,
        at: datetime | None = None,
        conn: Connection | None = None,
    ) -> int:
        """A ledger row; returns its id. Inside another write, pass its `conn`."""
        row = {
            "at": at or _now(),
            "event": event_name,
            "item": item,
            "role": role,
            "session": session,
            "claim": claim,
            "sha": sha,
            "from_state": from_state,
            "to_state": to_state,
            "detail": json.loads(json.dumps(dict(detail or {}))),
        }
        if conn is not None:
            return _inserted(conn, insert(ledger).values(row))
        with self.write() as own:
            return _inserted(own, insert(ledger).values(row))

    # the kill switch

    def kill(self) -> Kill | None:
        with self.read() as conn:
            row = conn.execute(select(kill)).mappings().first()
        if row is None:
            return None
        return Kill(row["mode"], row["reason"], row["source"], row["at"], row["resume_on_start"])

    def set_kill(
        self, mode: str, reason: str, source: str, *, resume_on_start: bool = False
    ) -> Kill:
        found = Kill(mode, reason, source, _now(), resume_on_start)
        with self.write() as conn:
            conn.execute(kill.delete())
            conn.execute(insert(kill).values(id=1, **found.__dict__))
            self.record(
                "kill", detail={"mode": mode, "reason": reason, "source": source}, conn=conn
            )
        return found

    def clear_kill(self, source: str) -> bool:
        """End the kill or drain; returns whether there was one."""
        with self.write() as conn:
            gone = conn.execute(kill.delete()).rowcount
            if gone:
                self.record("resume", detail={"source": source}, conn=conn)
        return bool(gone)

    # the status

    def status(self) -> Status | None:
        with self.read() as conn:
            row = (
                conn.execute(select(status_history).order_by(status_history.c.id.desc()))
                .mappings()
                .first()
            )
        return None if row is None else Status(row["status"], row["reason"], row["at"])

    def set_status(self, status: str, reason: str) -> bool:
        """Record the status if it changed; returns whether it did."""
        with self.write() as conn:
            last = (
                conn.execute(select(status_history).order_by(status_history.c.id.desc()))
                .mappings()
                .first()
            )
            if last is not None and (last["status"], last["reason"]) == (status, reason):
                return False
            conn.execute(insert(status_history).values(at=_now(), status=status, reason=reason))
        return True

    def history(self, since: datetime | None = None) -> list[Status]:
        """The status changes, oldest first: every one, or those after `since`."""
        query = select(status_history).order_by(status_history.c.id)
        if since is not None:
            query = query.where(status_history.c.at > since)
        with self.read() as conn:
            rows = conn.execute(query).mappings().all()
        return [Status(row["status"], row["reason"], row["at"]) for row in rows]

    # what the page shows

    def open_notices(self) -> int:
        """Notices posted or due, not yet resolved."""
        query = select(func.count()).select_from(notices).where(notices.c.resolved_at.is_(None))
        with self.read() as conn:
            return int(conn.execute(query).scalar() or 0)

    def recent(self, limit: int = 10) -> list[dict[str, Any]]:
        """The newest ledger rows, newest first."""
        query = select(ledger).order_by(ledger.c.id.desc()).limit(limit)
        with self.read() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    def credentials(self) -> list[dict[str, Any]]:
        with self.read() as conn:
            rows = conn.execute(select(credentials).order_by(credentials.c.key)).mappings()
            return [dict(row) for row in rows]

    # the automations' snapshot, while killed

    def snapshot(self) -> dict[str, str]:
        """Each automation's state as the kill found it, by key."""
        with self.read() as conn:
            rows = conn.execute(select(automation_snapshot)).mappings()
            return {row["key"]: row["state"] for row in rows}

    def set_snapshot(self, key: str, task_id: str, state: str) -> None:
        with self.write() as conn:
            conn.execute(automation_snapshot.delete().where(automation_snapshot.c.key == key))
            conn.execute(insert(automation_snapshot).values(key=key, task_id=task_id, state=state))

    # claims

    def live_claim(self, item: int) -> dict[str, Any] | None:
        """The item's claim that hasn't been released, if there is one."""
        with self.read() as conn:
            row = (
                conn.execute(
                    select(claims).where(claims.c.item == item, claims.c.released_at.is_(None))
                )
                .mappings()
                .first()
            )
        return None if row is None else dict(row)

    def release(self, claim_id: str, reason: str, conn: Connection | None = None) -> bool:
        """Release a live claim; returns whether it was live."""
        statement = (
            update(claims)
            .where(claims.c.id == claim_id, claims.c.released_at.is_(None))
            .values(released_at=_now(), reason=reason)
        )
        if conn is not None:
            return bool(conn.execute(statement).rowcount)
        with self.write() as own:
            return bool(own.execute(statement).rowcount)


def _inserted(conn: Connection, statement: Any) -> int:
    key = conn.execute(statement).inserted_primary_key
    assert key is not None
    return int(key[0])


def _sqlite_pragmas(connection: Any, _: Any) -> None:
    cursor = connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.close()


def _now() -> datetime:
    return datetime.now(UTC)
