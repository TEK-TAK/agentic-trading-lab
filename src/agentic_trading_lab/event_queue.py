"""Manually stepped fictional analysis. No polling loop, external calls or book writes."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

import psycopg
from psycopg.rows import dict_row

from .event_journal import (
    JournalReceipt, JournalWindow, MarketEvent, ReplayScope, append_event, read_window, select_eligible_event,
)
from .market import market_digest
from .research_contracts import Identifier, Instant, _Record
from .research_pool import RESEARCH_WORKERS, Database, ResearchBusy, transaction
from .simulator import IdempotencyConflictError, ValidationError


CAPACITY = 21  # Leave the last place for held-risk work.
MAX_ATTEMPTS = 3
LEASE = timedelta(seconds=30)
BUDGET = timedelta(minutes=2)


class WorkSpec(_Record):
    cutoff: Instant
    kind: Literal["impact", "risk"]
    rule_version: Identifier


@dataclass(frozen=True)
class Work:
    scope: ReplayScope
    spec: WorkSpec
    event: MarketEvent

    @property
    def snapshot_id(self) -> str:
        # This worker sees one eligible event, not the rest of a changing journal.
        return market_digest(("event-input.v1", self.scope.scope_id, self.spec.cutoff,
                              self.event.model_dump(mode="json")))

    @property
    def work_id(self) -> str:
        return market_digest((self.snapshot_id, self.spec.kind, self.spec.rule_version))


@dataclass(frozen=True)
class Lease:
    work: Work
    attempt: int
    generation: int
    until: datetime
    budget: timedelta


@dataclass(frozen=True)
class JournalOnly:
    """The delivery is retained but not eligible for analysis at this cutoff."""

    receipt: JournalReceipt


@dataclass(frozen=True)
class Progress:
    work_id: str
    state: Literal["ready", "leased", "published", "failed"]
    attempts: int
    last_error: str | None
    report: str | None


class QueueFull(ResearchBusy):
    """No input was accepted. Retry the same submission after draining the queue."""

    def __init__(self, backlog: int):
        self.backlog = backlog
        super().__init__(f"Event queue overloaded ({backlog}/{CAPACITY}); retry later.")


class RetryAnalysis(RuntimeError):
    """An explicitly transient offline analysis failure."""


def _now(conn: psycopg.Connection) -> datetime:
    return conn.execute("SELECT clock_timestamp()").fetchone()[0]


def replay_control(conn: psycopg.Connection, scope: ReplayScope) -> tuple[int, str]:
    row = conn.execute("""
        SELECT generation, state FROM research_v1.replay_controls
        WHERE scope_id=%s ORDER BY generation DESC LIMIT 1
    """, (scope.scope_id,)).fetchone()
    return row if row else (0, "running")


def _reserve(conn: psycopg.Connection) -> datetime:
    # Shared across scopes/processes. Only admission and claim need the capacity lock.
    conn.execute("SELECT pg_advisory_xact_lock(684039223)")
    now = _now(conn)
    conn.execute("""
        UPDATE research_v1.event_work SET
            state=CASE WHEN deadline<=%(now)s OR attempts>=%(max)s THEN 'failed' ELSE 'ready' END,
            lease_until=NULL, available_at=%(now)s,
            last_error=CASE WHEN deadline<=%(now)s THEN 'deadline' ELSE 'lease_expired' END
        WHERE state IN ('ready','leased') AND (deadline<=%(now)s OR lease_until<=%(now)s)
    """, {"now": now, "max": MAX_ATTEMPTS})
    return now


def _eligible(window: JournalWindow, event_id: str, content_hash: str) -> MarketEvent | None:
    """Select the stored first receipt, collapsing syndicated copies to their original."""
    event = next((e for e in window.history if e.event_id(window.scope) == event_id
                  and e.content_hash == content_hash), None)
    if event is None:
        return None
    if event.payload in window.observations:
        return event
    for group in window.evidence.reports:
        if event.payload in group:
            return next(e for e in window.history if e.payload == group[0])
    return None


def _progress(conn: psycopg.Connection, scope: ReplayScope, work_id: str) -> Progress | None:
    row = conn.execute("""
        SELECT work_id, state, attempts, last_error, report FROM research_v1.event_work
        WHERE scope_id=%s AND work_id=%s
    """, (scope.scope_id, work_id)).fetchone()
    return Progress(*row) if row else None


@dataclass(frozen=True)
class EventQueue:
    database: Database
    scope: ReplayScope
    expected_generation: int | None = None

    def locked_control(self, conn: psycopg.Connection) -> tuple[int, str]:
        self.scope.lock(conn)
        generation, state = replay_control(conn, self.scope)
        if self.expected_generation is not None and self.expected_generation != generation:
            raise IdempotencyConflictError("Stale replay generation.")
        return generation, state

    def status(self, work_id: str) -> Progress | None:
        with transaction(self.database, read_only=True) as conn:
            return _progress(conn, self.scope, work_id)

    def backlog(self) -> int:
        """Database-wide pressure, without exposing other scopes' identifiers or reports."""
        with transaction(self.database, read_only=True) as conn:
            return conn.execute("""
                SELECT count(*) FROM research_v1.event_work WHERE state IN ('ready','leased')
            """).fetchone()[0]

    def submit(self, event: MarketEvent, spec: WorkSpec) -> Progress | JournalOnly:
        """Journal and enqueue atomically. Ineligible deliveries are journal-only."""
        with transaction(self.database) as conn:
            return self.submit_in(conn, event, spec)

    def submit_in(self, conn: psycopg.Connection, event: MarketEvent, spec: WorkSpec) -> Progress | JournalOnly:
        """Allow one manual step to admit all of its inputs or none."""
        spec = WorkSpec.model_validate(spec.model_dump())
        with conn.transaction():
            _, state = self.locked_control(conn)
            if state != "running":
                raise IdempotencyConflictError("Replay is not running.")
            receipt = append_event(conn, self.scope, event)
            selected = select_eligible_event(conn, self.scope, spec.cutoff, receipt.event_id, receipt.content_hash)
            if selected is None:
                return JournalOnly(receipt)
            work = Work(self.scope, spec, selected)
            existing = _progress(conn, self.scope, work.work_id)
            if existing:
                return existing
            now = _reserve(conn)
            count, impacts = conn.execute("""
                SELECT count(*), count(*) FILTER (WHERE kind='impact')
                FROM research_v1.event_work WHERE state IN ('ready','leased')
            """).fetchone()
            if count >= CAPACITY or (spec.kind == "impact" and impacts >= CAPACITY - 1):
                raise QueueFull(count)
            conn.execute("""
                INSERT INTO research_v1.event_work
                    (work_id, scope_id, snapshot_id, event_id, content_hash, cutoff, kind, rule_version,
                     queued_at, available_at, deadline)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            """, (work.work_id, self.scope.scope_id, work.snapshot_id, selected.event_id(self.scope),
                  selected.content_hash, spec.cutoff, spec.kind, spec.rule_version, now, now, now + BUDGET))
            return Progress(work.work_id, "ready", 0, None, None)

    def claim(self, work_ids: tuple[str, ...] | None = None) -> Lease | None:
        with transaction(self.database) as conn:
            generation, state = self.locked_control(conn)
            if state != "running":
                return None
            now = _now(conn)
            with conn.cursor(row_factory=dict_row) as cur:
                row = cur.execute("""
                    SELECT * FROM research_v1.event_work
                    WHERE scope_id=%s AND deadline>%s AND attempts<%s
                      AND (%s OR work_id=ANY(%s::text[]))
                      AND ((state='ready' AND available_at<=%s) OR (state='leased' AND lease_until<=%s))
                    ORDER BY (kind='risk') DESC, queued_at, work_id LIMIT 1
                """, (self.scope.scope_id, now, MAX_ATTEMPTS, work_ids is None, list(work_ids or ()),
                      now, now)).fetchone()
            if not row:
                _reserve(conn)
                return None
            spec = WorkSpec(cutoff=row["cutoff"], kind=row["kind"], rule_version=row["rule_version"])
            event = select_eligible_event(conn, self.scope, spec.cutoff, row["event_id"], row["content_hash"])
            work = Work(self.scope, spec, event) if event else None
            now = _reserve(conn)
            if now >= row["deadline"]:
                return None
            if not work or work.snapshot_id != row["snapshot_id"] or work.work_id != row["work_id"]:
                conn.execute("""
                    UPDATE research_v1.event_work SET state='failed', last_error='snapshot_changed'
                    WHERE work_id=%s
                """, (row["work_id"],))
                return None
            leased = conn.execute("SELECT count(*) FROM research_v1.event_work WHERE state='leased'").fetchone()[0]
            if leased >= RESEARCH_WORKERS:
                return None
            until = min(now + LEASE, row["deadline"])
            conn.execute("""
                UPDATE research_v1.event_work SET state='leased', attempts=attempts+1,
                    generation=%s, lease_until=%s WHERE work_id=%s
            """, (generation, until, work.work_id))
            return Lease(work, row["attempts"] + 1, generation, until, until - now)

    def finish(self, lease: Lease, report: str | None) -> Progress:
        """Publish once, or persist a bounded retry when analysis explicitly failed."""
        work = lease.work
        if work.scope != self.scope:
            raise IdempotencyConflictError("Lease belongs to another replay.")
        with transaction(self.database) as conn:
            generation, state = self.locked_control(conn)
            if state != "running" or generation != lease.generation:
                raise IdempotencyConflictError("Superseded replay generation.")
            event = select_eligible_event(
                conn, self.scope, work.spec.cutoff, work.event.event_id(self.scope), work.event.content_hash,
            )
            conn.execute("SELECT 1 FROM research_v1.event_work WHERE work_id=%s FOR UPDATE", (work.work_id,))
            now = _now(conn)
            error = None
            target = "published"
            retry_at = now
            if event != work.event:
                target, error, report = "failed", "snapshot_changed", None
            elif report is None:
                target = "ready" if lease.attempt < MAX_ATTEMPTS else "failed"
                error = "analysis_failed"
                retry_at = now + timedelta(seconds=2 ** (lease.attempt - 1))
            elif not report.strip() or len(report) > 4096:
                raise ValidationError("Expected a nonempty report of at most 4096 characters.")
            row = conn.execute("""
                UPDATE research_v1.event_work SET state=%s, lease_until=NULL, available_at=%s,
                    last_error=%s, report=%s, published_at=%s
                WHERE work_id=%s AND scope_id=%s AND snapshot_id=%s AND state='leased'
                  AND generation=%s AND attempts=%s AND lease_until=%s AND lease_until>%s AND deadline>%s
                RETURNING work_id, state, attempts, last_error, report
            """, (target, retry_at, error, report, now if report else None, work.work_id,
                  self.scope.scope_id, work.snapshot_id, generation, lease.attempt, lease.until, now, now)).fetchone()
            if not row:
                raise IdempotencyConflictError("Expired or superseded event lease.")
            return Progress(*row)

    async def consume(self, analyze: Callable[[Work], Awaitable[str]], *,
                      work_ids: tuple[str, ...] | None = None) -> tuple[Progress, ...]:
        """Run one bounded page. No database connection is held across the callback."""
        async def one() -> Progress | None:
            lease = await asyncio.to_thread(self.claim, work_ids)
            if not lease:
                return None
            try:
                async with asyncio.timeout(lease.budget.total_seconds()):
                    report = await analyze(lease.work)
                    if not isinstance(report, str):
                        raise ValidationError("Expected a text report or an explicit analysis failure.")
            except RetryAnalysis:
                report = None
            return await asyncio.to_thread(self.finish, lease, report)

        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(one()) for _ in range(RESEARCH_WORKERS)]
        return tuple(result for task in tasks if (result := task.result()) is not None)
