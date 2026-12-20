"""Connection boundaries for the isolated V2 worker, not the legacy research store."""

from collections.abc import Iterator
from contextlib import closing, contextmanager
from threading import Lock

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout, TooManyRequests


# Each worker borrows at most one connection at a time. Its five branches get
# only materialized inputs, leaving two slots per role for the UI and controls.
RESEARCH_WORKERS = 2
POOL_SIZE = RESEARCH_WORKERS + 2
ACQUIRE_SECONDS = 0.5
LOCK_MS = 750
Database = str | ConnectionPool


class ResearchBusy(RuntimeError):
    """A bounded resource was unavailable; the caller can retry."""


def require_research_socket(dsn: str) -> None:
    params = conninfo_to_dict(dsn)
    host = params.get("host", "")
    if not host.startswith("/") or "," in host or params.get("hostaddr") or params.get("service"):
        raise ValueError("An explicit local research socket is required.")


def _pool(dsn: str, role: str) -> ConnectionPool:
    require_research_socket(dsn)
    options = f"-c lock_timeout={LOCK_MS}ms -c statement_timeout=5s"
    if role == "reader":
        options += " -c default_transaction_read_only=on"
    return ConnectionPool(
        dsn, open=False, name=f"research-{role}", min_size=1, max_size=POOL_SIZE,
        timeout=ACQUIRE_SECONDS, max_waiting=POOL_SIZE,
        kwargs={"connect_timeout": 3, "options": options},
    )


class ResearchPools:
    def __init__(self, writer_dsn: str, reader_dsn: str, replay_dsn: str | None = None):
        self.writer = _pool(writer_dsn, "writer")
        self.reader = _pool(reader_dsn, "reader")
        self.replay = _pool(replay_dsn, "replay") if replay_dsn else None

    @contextmanager
    def open(self) -> Iterator[None]:
        try:
            self.writer.open(wait=True, timeout=5)
            self.reader.open(wait=True, timeout=5)
            if self.replay is not None:
                self.replay.open(wait=True, timeout=5)
            yield
        finally:
            if self.replay is not None:
                self.replay.close()
            self.reader.close()
            self.writer.close()


@contextmanager
def transaction(database: Database, *, read_only: bool = False) -> Iterator[psycopg.Connection]:
    """Direct DSNs are for standalone callers. Never bypass a busy or closed pool."""
    try:
        if isinstance(database, str):
            if not database.strip():
                raise ValueError("An explicit research connection is required.")
            lease = closing(psycopg.connect(database))
        else:
            lease = database.connection()
        with lease as conn, conn.transaction():
            if read_only:
                conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            if isinstance(database, str):
                conn.execute(f"SET LOCAL lock_timeout = '{LOCK_MS}ms'")
            yield conn
    except (PoolClosed, PoolTimeout, TooManyRequests, psycopg.errors.LockNotAvailable) as exc:
        raise ResearchBusy from exc


_outbox = Lock()


@contextmanager
def export_session(database: Database) -> Iterator[psycopg.Connection]:
    """Never return a session-level advisory lock to a pool, even on publish failure."""
    if not isinstance(database, str):
        if database.closed:
            raise ResearchBusy
        database = database.conninfo
    if not isinstance(database, str) or not database.strip():
        raise ValueError("An isolated research database is required.")
    if not _outbox.acquire(timeout=ACQUIRE_SECONDS):
        raise ResearchBusy
    try:
        with closing(psycopg.connect(database, autocommit=True, connect_timeout=3)) as conn:
            conn.execute(f"SET lock_timeout = '{LOCK_MS}ms'")
            yield conn
    except psycopg.errors.LockNotAvailable as exc:
        raise ResearchBusy from exc
    finally:
        _outbox.release()
