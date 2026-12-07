"""The Brain's store: operational state only, with SQLAlchemy Core on SQLite
(m2-plan.md, D7). Work state stays in the tracker.

The tables are brain.md's (Store), but `spend`, which is M4's. The tools and
loops run in worker threads, so every write goes through `write()`, behind one
lock, in one transaction.
"""

import json
import secrets
import threading
from collections.abc import Iterator, Mapping, Sequence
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
    inspect,
    select,
    text,
    update,
)
from sqlalchemy.engine import CursorResult, make_url
from sqlalchemy.sql import Executable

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
    Column("check", String, comment="The check it runs, in the review and test lanes."),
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
    Column("deadline", UtcDateTime(), comment="None until its notice is posted (route `notice`)."),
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
    Column("options", JSON, comment="Each option's key, label and effect, in button order."),
    Column("default", String),
    Column("wait", String, comment="From posting to the deadline; None: no deadline."),
    Column("deadline", UtcDateTime(), comment="Set once the Inbox poll sees the post."),
    Column("gate", String, comment="`merge` or `prod`, for a gate's notice."),
    Column("sha", String, comment="The merge gate: the head it asks about."),
    Column("items", JSON, comment="The prod gate: the release candidate's items."),
    Column("reminder_of", String, comment="The notice an `approve` gate's reminder follows."),
    Column("queued_at", UtcDateTime()),
    Column("note", Text, comment="A press's feedback text, until the press is applied."),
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
        """Make the tables that aren't there yet, and the columns added since."""
        with self.write() as conn:
            metadata.create_all(conn)
            _add_columns(conn)
            _relax_columns(conn)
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

    def _execute(self, statement: Executable, conn: Connection | None) -> CursorResult[Any]:
        """Run a statement in the caller's transaction, or in one of its own."""
        if conn is not None:
            return conn.execute(statement)
        with self.write() as own:
            return own.execute(statement)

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

    def ledger(self, item: int | None = None) -> list[dict[str, Any]]:
        """Ledger rows, oldest first: every one, or the item's."""
        query = select(ledger).order_by(ledger.c.id)
        if item is not None:
            query = query.where(ledger.c.item == item)
        with self.read() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    # actions

    def save_actions(self, survey: int, found: Sequence[Mapping[str, Any]]) -> list[str]:
        """A survey's actions, each with its `lane`, `item`, `role`, `state`,
        `sha` and `check`; returns their ids, in order."""
        ids = [_new_id("act") for _ in found]
        rows = [
            {
                "id": action_id,
                "survey": survey,
                "lane": action["lane"],
                "item": action.get("item"),
                "role": action["role"],
                "state": action.get("state"),
                "sha": action.get("sha"),
                "check": action.get("check"),
                "session": None,
                "created_at": _now(),
            }
            for action_id, action in zip(ids, found, strict=True)
        ]
        if rows:
            with self.write() as conn:
                conn.execute(insert(actions), rows)
        return ids

    def action(self, action_id: str) -> dict[str, Any] | None:
        with self.read() as conn:
            row = conn.execute(select(actions).where(actions.c.id == action_id)).mappings().first()
        return None if row is None else dict(row)

    def dispatched(self, action_id: str, session: str, conn: Connection | None = None) -> None:
        """The session an action was dispatched to."""
        statement = update(actions).where(actions.c.id == action_id).values(session=session)
        self._execute(statement, conn)

    # claims

    def claim(
        self,
        *,
        item: int,
        lane: str,
        role: str,
        from_state: str | None,
        to_state: str | None,
        session: str | None = None,
        sha: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> str | None:
        """A claim on the item, with its ledger row: the state before the claim
        and the state it moves the item to. None if the item has a live claim."""
        with self.write() as conn:
            live = conn.execute(
                select(claims.c.id).where(claims.c.item == item, claims.c.released_at.is_(None))
            ).first()
            if live is not None:
                return None
            claim_id = _new_id("claim")
            conn.execute(
                insert(claims).values(
                    id=claim_id,
                    item=item,
                    lane=lane,
                    role=role,
                    session=session,
                    claimed_at=_now(),
                )
            )
            self.record(
                "claim",
                item=item,
                role=role,
                session=session,
                claim=claim_id,
                sha=sha,
                from_state=from_state,
                to_state=to_state,
                detail={"lane": lane, **(detail or {})},
                conn=conn,
            )
        return claim_id

    def bind(self, claim_id: str, session: str, conn: Connection | None = None) -> None:
        """The claim's session, once the dispatch has made it."""
        statement = update(claims).where(claims.c.id == claim_id).values(session=session)
        self._execute(statement, conn)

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

    def live_claims(self) -> list[dict[str, Any]]:
        """Every claim that hasn't been released, oldest first."""
        query = select(claims).where(claims.c.released_at.is_(None)).order_by(claims.c.claimed_at)
        with self.read() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    def get_claim(self, claim_id: str) -> dict[str, Any] | None:
        """A claim, live or released, with the states its ledger row recorded:
        `from_state`, before the claim, and `to_state`, the claim's."""
        with self.read() as conn:
            row = conn.execute(select(claims).where(claims.c.id == claim_id)).mappings().first()
            if row is None:
                return None
            states = conn.execute(
                select(ledger.c.from_state, ledger.c.to_state).where(
                    ledger.c.event == "claim", ledger.c.claim == claim_id
                )
            ).first()
        found = dict(row)
        found["from_state"], found["to_state"] = states if states is not None else (None, None)
        return found

    def held(self, item: int, session: str, role: str) -> bool:
        """Whether the session ever held a claim on the item for the role."""
        query = select(claims.c.id).where(
            claims.c.item == item, claims.c.session == session, claims.c.role == role
        )
        with self.read() as conn:
            return conn.execute(query).first() is not None

    def release(self, claim_id: str, reason: str, conn: Connection | None = None) -> bool:
        """Release a live claim; returns whether it was live."""
        statement = (
            update(claims)
            .where(claims.c.id == claim_id, claims.c.released_at.is_(None))
            .values(released_at=_now(), reason=reason)
        )
        return bool(self._execute(statement, conn).rowcount)

    # escalations

    def open_escalation(
        self,
        *,
        item: int,
        question: str,
        options: Sequence[Mapping[str, str]],
        default: str,
        deadline: datetime | None,
        previous_state: str | None,
        route: str,
        session: str | None,
        conn: Connection | None = None,
    ) -> str:
        """An open escalation. One routed to a notice has no deadline until the
        notice is posted."""
        escalation_id = _new_id("esc")
        row = {
            "id": escalation_id,
            "item": item,
            "question": question,
            "options": [dict(option) for option in options],
            "default": default,
            "deadline": deadline,
            "previous_state": previous_state,
            "route": route,
            "session": session,
            "status": "open",
            "opened_at": _now(),
        }
        if conn is not None:
            conn.execute(insert(escalations).values(row))
        else:
            with self.write() as own:
                own.execute(insert(escalations).values(row))
        return escalation_id

    def escalation(self, escalation_id: str) -> dict[str, Any] | None:
        query = select(escalations).where(escalations.c.id == escalation_id)
        with self.read() as conn:
            row = conn.execute(query).mappings().first()
        return None if row is None else dict(row)

    def open_escalations(self, item: int | None = None) -> list[dict[str, Any]]:
        """The escalations not yet answered, oldest first: every one, or the item's."""
        query = (
            select(escalations)
            .where(escalations.c.status == "open")
            .order_by(escalations.c.opened_at)
        )
        if item is not None:
            query = query.where(escalations.c.item == item)
        with self.read() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    def answer(
        self, escalation_id: str, option: str, by: str, conn: Connection | None = None
    ) -> bool:
        """Record the answer to an open escalation; returns whether it was open."""
        statement = (
            update(escalations)
            .where(escalations.c.id == escalation_id, escalations.c.status == "open")
            .values(status="answered", answer=option, answered_by=by, answered_at=_now())
        )
        return bool(self._execute(statement, conn).rowcount)

    def expire(self, escalation_id: str, conn: Connection | None = None) -> bool:
        """Close an open escalation with no answer; returns whether it was open."""
        statement = (
            update(escalations)
            .where(escalations.c.id == escalation_id, escalations.c.status == "open")
            .values(status="expired", answered_at=_now())
        )
        return bool(self._execute(statement, conn).rowcount)

    # notices

    def queue_notice(
        self,
        *,
        factory: str,
        kind: str,
        item: int | None,
        options: Sequence[Mapping[str, str]],
        default: str | None,
        wait: str | None,
        escalation: str | None = None,
        gate: str | None = None,
        sha: str | None = None,
        items: Sequence[int] = (),
        reminder_of: str | None = None,
        conn: Connection | None = None,
    ) -> str:
        """A notice for the foreman to post; its topic is `<factory>:<id>`."""
        notice_id = _new_id("ntc")
        row = {
            "id": notice_id,
            "kind": kind,
            "item": item,
            "escalation": escalation,
            "topic": f"{factory}:{notice_id}",
            "options": [dict(option) for option in options],
            "default": default,
            "wait": wait,
            "gate": gate,
            "sha": sha,
            "items": list(items),
            "reminder_of": reminder_of,
            "queued_at": _now(),
        }
        self._execute(insert(notices).values(row), conn)
        return notice_id

    def notice(self, notice_id: str) -> dict[str, Any] | None:
        query = select(notices).where(notices.c.id == notice_id)
        with self.read() as conn:
            row = conn.execute(query).mappings().first()
        return None if row is None else dict(row)

    def notices(
        self, *, unresolved: bool = False, resolved_since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Notices, oldest first: every one, the unresolved, or those and the
        ones resolved since a time."""
        query = select(notices).order_by(notices.c.queued_at, notices.c.id)
        if resolved_since is not None:
            query = query.where(
                notices.c.resolved_at.is_(None) | (notices.c.resolved_at >= resolved_since)
            )
        elif unresolved:
            query = query.where(notices.c.resolved_at.is_(None))
        with self.read() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    def posted(
        self,
        notice_id: str,
        inbox_item: str,
        at: datetime,
        deadline: datetime | None,
        conn: Connection | None = None,
    ) -> bool:
        """The Inbox item a notice was posted as, when the poll first saw it,
        and its deadline from then; returns whether it was news. An
        escalation's deadline starts then too."""
        statement = (
            update(notices)
            .where(notices.c.id == notice_id, notices.c.inbox_item.is_(None))
            .values(inbox_item=inbox_item, posted_at=at, deadline=deadline)
        )
        with self._own(conn) as own:
            if not own.execute(statement).rowcount:
                return False
            escalation = own.execute(
                select(notices.c.escalation).where(notices.c.id == notice_id)
            ).scalar()
            if escalation is not None and deadline is not None:
                own.execute(
                    update(escalations)
                    .where(escalations.c.id == escalation, escalations.c.deadline.is_(None))
                    .values(deadline=deadline)
                )
        return True

    def pressed(self, notice_id: str, option: int, note: str) -> bool:
        """A press, recorded before it is applied; returns whether it was news."""
        statement = (
            update(notices)
            .where(
                notices.c.id == notice_id,
                notices.c.resolved_at.is_(None),
                notices.c.option.is_(None),
            )
            .values(option=option, note=note)
        )
        return bool(self._execute(statement, None).rowcount)

    def resolve_notice(
        self, notice_id: str, option: int | None, conn: Connection | None = None
    ) -> bool:
        """Resolve a notice with the option chosen, or with none when it no
        longer applies; returns whether it was unresolved."""
        statement = (
            update(notices)
            .where(notices.c.id == notice_id, notices.c.resolved_at.is_(None))
            .values(resolved_at=_now(), option=option)
        )
        return bool(self._execute(statement, conn).rowcount)

    @contextmanager
    def _own(self, conn: Connection | None) -> Iterator[Connection]:
        """The caller's transaction, or one of its own."""
        if conn is not None:
            yield conn
        else:
            with self.write() as own:
                yield own


def _add_columns(conn: Connection) -> None:
    """The nullable columns a table gained after its store was made, added in
    place."""
    found = inspect(conn)
    quote = conn.dialect.identifier_preparer.quote
    for table in metadata.sorted_tables:
        have = {column["name"] for column in found.get_columns(table.name)}
        for column in table.columns:
            if column.name not in have and column.nullable:
                kind = column.type.compile(conn.dialect)
                conn.execute(
                    text(f"ALTER TABLE {quote(table.name)} ADD COLUMN {quote(column.name)} {kind}")
                )


def _relax_columns(conn: Connection) -> None:
    """The columns that may be null now but weren't when the store was made.
    SQLite can't drop a NOT NULL in place, so it copies the table."""
    found = inspect(conn)
    quote = conn.dialect.identifier_preparer.quote
    for table in metadata.sorted_tables:
        strict = {c["name"] for c in found.get_columns(table.name) if not c["nullable"]}
        relaxed = [c.name for c in table.columns if c.nullable and c.name in strict]
        if not relaxed:
            continue
        if conn.dialect.name != "sqlite":
            for name in relaxed:
                alter = f"ALTER TABLE {quote(table.name)} ALTER COLUMN {quote(name)}"
                conn.execute(text(f"{alter} DROP NOT NULL"))
            continue
        have = [c["name"] for c in found.get_columns(table.name)]
        for index in found.get_indexes(table.name):
            if index["name"]:
                conn.execute(text(f"DROP INDEX {quote(index['name'])}"))
        old = f"{table.name}_old"
        conn.execute(text(f"ALTER TABLE {quote(table.name)} RENAME TO {quote(old)}"))
        table.create(conn)
        columns = ", ".join(quote(c.name) for c in table.columns if c.name in have)
        conn.execute(
            text(f"INSERT INTO {quote(table.name)} ({columns}) SELECT {columns} FROM {quote(old)}")
        )
        conn.execute(text(f"DROP TABLE {quote(old)}"))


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


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"
