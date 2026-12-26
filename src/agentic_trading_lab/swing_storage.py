"""Append-only storage for swing book events: PostgreSQL, or SQLite for tests."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from typing import Protocol, Sequence

from .simulator import IdempotencyConflictError


@dataclass(frozen=True)
class SwingEvent:
    sequence: int
    event_type: str
    event_key: str
    payload: dict[str, object]


class SwingEventStore(Protocol):
    backend_name: str

    def load(self, book: str) -> list[SwingEvent]: ...

    def append(self, book: str, events: Sequence[SwingEvent]) -> None:
        """Save all events or none; raise IdempotencyConflictError on a clash."""
        ...


def _conflict(book: str) -> IdempotencyConflictError:
    return IdempotencyConflictError(
        f"Book {book!r} was changed by another writer. Nothing was saved; retry the request."
    )


class SQLiteTestSwingStore:
    """Isolated SQLite store for tests and the fictional example only."""

    backend_name = "sqlite-test-only"

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self._conn = sqlite3.connect(str(db_path))
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS swing_events (
                book TEXT NOT NULL, sequence INTEGER NOT NULL, event_type TEXT NOT NULL,
                event_key TEXT NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (book, sequence), UNIQUE (book, event_key)
            )
            """
        )

    def close(self) -> None:
        self._conn.close()

    def load(self, book: str) -> list[SwingEvent]:
        rows = self._conn.execute(
            "SELECT sequence, event_type, event_key, payload FROM swing_events"
            " WHERE book = ? ORDER BY sequence",
            (book,),
        ).fetchall()
        return [SwingEvent(row[0], row[1], row[2], json.loads(row[3])) for row in rows]

    def append(self, book: str, events: Sequence[SwingEvent]) -> None:
        try:
            with self._conn:
                self._conn.executemany(
                    "INSERT INTO swing_events VALUES (?, ?, ?, ?, ?)",
                    [
                        (book, e.sequence, e.event_type, e.event_key, json.dumps(e.payload))
                        for e in events
                    ],
                )
        except sqlite3.IntegrityError as exc:
            raise _conflict(book) from exc


class PostgresSwingStore:
    """Durable store. The ledger login can add events but not change or delete them."""

    backend_name = "postgresql"

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def load(self, book: str) -> list[SwingEvent]:
        import psycopg

        with psycopg.connect(self._dsn) as conn:
            rows = conn.execute(
                "SELECT sequence, event_type, event_key, payload FROM swing_events"
                " WHERE book = %s ORDER BY sequence",
                (book,),
            ).fetchall()
        return [SwingEvent(*row) for row in rows]

    def append(self, book: str, events: Sequence[SwingEvent]) -> None:
        import psycopg

        try:
            with psycopg.connect(self._dsn) as conn, conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO swing_events (book, sequence, event_type, event_key, payload)"
                    " VALUES (%s, %s, %s, %s, %s::jsonb)",
                    [
                        (book, e.sequence, e.event_type, e.event_key, json.dumps(e.payload))
                        for e in events
                    ],
                )
        except psycopg.errors.UniqueViolation as exc:
            raise _conflict(book) from exc
