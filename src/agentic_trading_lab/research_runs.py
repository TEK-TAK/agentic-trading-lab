"""Manual research-only run and restart boundary. No orders, ledger or tracking I/O."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
import os
from typing import Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field

from .fictional_market import PORTFOLIOS
from .llm_reader import LiveLLMReader, ReaderPermissionError
from .market import Policy, market_json
from .market_snapshot import MarketSnapshotPort, RunPurpose, preflight, read_snapshot
from .pre_decision import PlanReview
from .readiness import scenario_checks
from .research_context import freeze_research
from .research_contracts import ControlState, ResearchRunRequest, RunCheckpoint, _Record
from .research_pool import Database, transaction
from .simulator import IdempotencyConflictError, ValidationError
from .specialists import ReaderPort
from .supervised_research import ResearchStep, supervise


def book_policy(version: str) -> Policy:
    """Book names are opaque: only a server-defined version can set cash or limits."""
    if version == PORTFOLIOS["standard"].version:
        return PORTFOLIOS["standard"]
    if version == "multi_position_v1":
        return replace(PORTFOLIOS["standard"], version=version)
    for name in ("issuer-cap", "low-cash"):
        if version == f"fictional-{name}-v1":
            return replace(PORTFOLIOS[name], version=version)
    raise ValidationError("Unknown fictional book policy.")


def book_mode(request: ResearchRunRequest) -> Literal["single_exit_first", "multi_position_v1"]:
    return "multi_position_v1" if request.policy_version == "multi_position_v1" else "single_exit_first"


class ControlRequest(_Record):
    request: ResearchRunRequest
    generation: int = Field(ge=0)
    action: Literal["pause", "resume", "cancel"]


def lock_run(conn: psycopg.Connection, run_id: str) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (run_id,))


def read_control(conn: psycopg.Connection, request: ResearchRunRequest) -> ControlState:
    row = conn.execute("""
        SELECT c.generation, c.state, c.updated_at, r.request_hash
        FROM research_v1.run_controls c JOIN research_v1.runs r USING (experiment_id, book_id, run_id)
        WHERE experiment_id=%s AND book_id=%s AND run_id=%s ORDER BY generation DESC LIMIT 1
    """, (request.experiment_id, request.book_id, request.run_id)).fetchone()
    if not row or row[3] != request.digest():
        raise IdempotencyConflictError("Unknown or changed research request.")
    return ControlState(version=request.version, request=request, generation=row[0], state=row[1], updated_at=row[2])


def require_running(conn: psycopg.Connection, request: ResearchRunRequest, generation: int | None) -> int:
    current = read_control(conn, request)
    if current.state != "running" or (generation is not None and generation != current.generation):
        raise IdempotencyConflictError("Run paused, cancelled or superseded by a newer control generation.")
    return current.generation


def change_control(dsn: Database, command: ControlRequest) -> ControlState:
    with transaction(dsn) as conn:
        return change_control_in(conn, command)


def change_control_in(conn: psycopg.Connection, command: ControlRequest) -> ControlState:
    request = command.request
    lock_run(conn, request.run_id)
    current = read_control(conn, request)
    target = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[command.action]
    if current.generation == command.generation + 1 and current.state == target:
        return current
    if (current.generation != command.generation or current.state == "cancelled"
            or (command.action == "resume" and current.state != "paused")
            or (command.action == "pause" and current.state != "running")):
        raise IdempotencyConflictError("Stale or invalid control transition.")
    next_gen = current.generation + 1
    conn.execute("""
        INSERT INTO research_v1.run_controls (experiment_id, book_id, run_id, generation, state, updated_at)
        VALUES (%s, %s, %s, %s, %s, now())
    """, (request.experiment_id, request.book_id, request.run_id, next_gen, target))
    if conn.execute("SELECT to_regclass('research_v1.connected_run_links')").fetchone()[0] is not None:
        link_row = conn.execute(
            """
            SELECT replay_id, calendar_version
            FROM research_v1.connected_run_links
            WHERE experiment_id=%s AND book_id=%s AND run_id=%s
            """,
            (request.experiment_id, request.book_id, request.run_id),
        ).fetchone()
        if link_row is not None:
            from .event_journal import ReplayScope

            scope = ReplayScope(
                experiment_id=request.experiment_id,
                book_id=request.book_id,
                replay_id=link_row[0],
                calendar_version=link_row[1],
            )
            scope.lock(conn)
            conn.execute(
                """
                INSERT INTO research_v1.replay_controls (scope_id, generation, state)
                VALUES (%s, %s, %s)
                ON CONFLICT (scope_id, generation) DO NOTHING
                """,
                (scope.scope_id, next_gen, target),
            )
    return read_control(conn, request)


class ResearchLog:
    """Compare the last committed sequence on each append, never during reader calls."""

    def __init__(self, dsn: Database, request: ResearchRunRequest, *, purpose: RunPurpose = "paper_book"):
        if isinstance(dsn, str) and not dsn.strip():
            raise ValueError("An explicit research checkpoint connection is required.")
        self.dsn = dsn
        self.request = request
        self.purpose = purpose
        self.saved_purpose: RunPurpose | None = None
        self.key = request.experiment_id, request.book_id, request.run_id
        self.sequence = -1
        self.saved: ResearchStep | None = None
        self.requested: RunCheckpoint | None = None

    def reserve(
        self, *, port: MarketSnapshotPort | None = None,
        allow_historical: bool = False, require_external_model: bool = False,
    ) -> bool:
        """Commit the request before returning to the UI; only its creator dispatches."""
        with transaction(self.dsn) as conn:
            return self.reserve_in(
                conn, port=port,
                allow_historical=allow_historical,
                require_external_model=require_external_model,
            )

    def reserve_in(
        self, conn: psycopg.Connection, *, port: MarketSnapshotPort | None = None,
        allow_historical: bool = False, require_external_model: bool = False,
        connected: bool = False,
    ) -> bool:
        at = datetime.now(UTC)
        lock_run(conn, self.request.run_id)
        existing = conn.execute(
            "SELECT request_hash, run_purpose FROM research_v1.runs WHERE run_id=%s", (self.request.run_id,)
        ).fetchone()
        if existing:
            if existing != (self.request.digest(), self.purpose):
                raise IdempotencyConflictError("The run ID is bound to a different request.")
            return False
        if port is None:
            raise ValidationError("An explicit market source is required before reserving research.")
        source = port.source
        book_policy(self.request.policy_version)
        if self.request.batch_id != source.batch_id or not preflight(
            source, purpose="paper", at=at, run_purpose=self.purpose,
            allow_historical=allow_historical,
            require_external_model=require_external_model,
        ).allowed:
            raise ValidationError("An eligible market batch is required.")
        self._register(conn, at, data_class=source.data_class, authorization_id=source.authorization_id,
                       connected=connected)
        span = timedelta(minutes=5) if os.getenv("MARKET_READER") == "live_llm" else timedelta(minutes=1)
        requested = RunCheckpoint(
            version=self.request.version, run=self.request, generation=0, stage="requested",
            recorded_at=at, deadline=at + span, rechecks=0,
        )
        self._append(conn, requested, 0)
        return True

    def load(self, reader_dsn: Database | None = None) -> ResearchStep | None:
        with transaction(self.dsn if reader_dsn is None else reader_dsn, read_only=True) as conn:
            row = self.fetch_in(conn)
        return self.restore(row)

    def load_in(self, conn: psycopg.Connection) -> ResearchStep | None:
        return self.restore(self.fetch_in(conn))

    def fetch_in(self, conn: psycopg.Connection) -> tuple | None:
        # Portfolio checkpoints also reference this run, but never replace its research context.
        return conn.execute("""
            SELECT r.request_hash, f.input_hash, c.sequence_no, c.checkpoint, b.book_mode, r.run_purpose
            FROM research_v1.runs r
            LEFT JOIN research_v1.books b USING (experiment_id, book_id)
            LEFT JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
            LEFT JOIN (SELECT * FROM research_v1.run_checkpoints
                       WHERE checkpoint ? 'context' OR stage='requested') c
                USING (experiment_id, book_id, run_id)
            WHERE r.run_id = %s ORDER BY c.sequence_no DESC LIMIT 1
        """, (self.request.run_id,)).fetchone()

    def restore(self, row: tuple | None) -> ResearchStep | None:
        if not row:
            return None
        self.saved_purpose = row[5]
        if (row[0] != self.request.digest() or row[3] is None
                or (row[5] == "paper_book" and row[4] != book_mode(self.request))):
            raise IdempotencyConflictError("Changed request or missing original research checkpoint.")
        if row[3]["stage"] == "requested":
            self.requested = RunCheckpoint.model_validate_json(market_json(row[3]))
            if self.requested.run != self.request or row[1] is not None:
                raise IdempotencyConflictError("Inconsistent pending request.")
            self.sequence = row[2]
            return None
        step = ResearchStep.model_validate_json(market_json(row[3]))
        if step.context.run.request != self.request or step.run.digest() != row[1]:
            raise IdempotencyConflictError("Stored research and frozen run disagree.")
        self.sequence, self.saved = row[2], step
        return step

    def _register_book(self, conn: psycopg.Connection, data_class: str, authorization_id: str | None) -> None:
        request = self.request
        try:
            conn.execute("""
                INSERT INTO research_v1.books (experiment_id, book_id, policy_version, book_mode)
                VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING
            """, (*self.key[:2], request.policy_version, book_mode(request)))
        except psycopg.errors.UniqueViolation as exc:
            raise IdempotencyConflictError("Scope already belongs to research.") from exc
        book = conn.execute("""
            SELECT policy_version, book_mode FROM research_v1.books WHERE experiment_id=%s AND book_id=%s
        """, self.key[:2]).fetchone()
        if book != (request.policy_version, book_mode(request)):
            raise IdempotencyConflictError("The existing book has a different policy.")
        if data_class == "historical":
            conn.execute("""
                INSERT INTO research_v1.book_classes (experiment_id, book_id, data_class, authorization_id)
                VALUES (%s, %s, 'historical', %s) ON CONFLICT DO NOTHING
            """, (*self.key[:2], authorization_id))
            cls_row = conn.execute("""
                SELECT data_class, authorization_id FROM research_v1.book_classes
                WHERE experiment_id=%s AND book_id=%s
            """, self.key[:2]).fetchone()
            if cls_row != ("historical", authorization_id):
                raise IdempotencyConflictError("The existing book has a different data_class or authorization_id.")
        else:
            cls_row = conn.execute("""
                SELECT data_class FROM research_v1.book_classes WHERE experiment_id=%s AND book_id=%s
            """, self.key[:2]).fetchone()
            if cls_row is not None and cls_row[0] != "fictional":
                raise IdempotencyConflictError("Cannot register a fictional run in a historical book.")

    def _register(
        self, conn: psycopg.Connection, at: datetime, *, data_class: str, authorization_id: str | None,
        connected: bool = False,
    ) -> None:
        request = self.request
        binding = self.purpose
        if connected:
            # Existing holdings are read-only. Migration 0018 reserves their
            # namespace exclusively for the original book, never a second scope.
            book = conn.execute("""
                SELECT b.policy_version, b.book_mode, coalesce(c.data_class, 'fictional')
                FROM research_v1.books b LEFT JOIN research_v1.book_classes c USING (experiment_id, book_id)
                WHERE experiment_id=%s AND book_id=%s
            """, self.key[:2]).fetchone()
            if book is not None:
                if book != (request.policy_version, book_mode(request), "fictional"):
                    raise IdempotencyConflictError("Incompatible connected book.")
                binding = "paper_book"
        if binding == "research_only":
            if data_class not in ("fictional", "historical") or (data_class == "historical") != (authorization_id is not None):
                raise ValidationError("Research-only runs require matching data_class and authorization_id.")
            try:
                conn.execute("""
                    INSERT INTO research_v1.research_scopes (experiment_id, scope_id, policy_version)
                    VALUES (%s,%s,%s) ON CONFLICT DO NOTHING
                """, (*self.key[:2], request.policy_version))
            except psycopg.errors.UniqueViolation as exc:
                raise IdempotencyConflictError("Scope already belongs to a paper book.") from exc
            if conn.execute("""
                SELECT policy_version FROM research_v1.research_scopes
                WHERE experiment_id=%s AND scope_id=%s
            """, self.key[:2]).fetchone() != (request.policy_version,):
                raise IdempotencyConflictError("The existing research scope has a different policy.")
        elif not connected:
            self._register_book(conn, data_class, authorization_id)
        conn.execute("""
            INSERT INTO research_v1.runs
                (experiment_id, book_id, run_id, policy_version, request_hash, request, run_purpose)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (*self.key, request.policy_version, request.digest(),
              Jsonb(request.model_dump(mode="json")), binding))
        conn.execute("""
            INSERT INTO research_v1.run_controls (experiment_id, book_id, run_id, generation, state, updated_at)
            VALUES (%s, %s, %s, 0, 'running', %s)
        """, (*self.key, at))

    def _append(self, conn: psycopg.Connection, step: RunCheckpoint, sequence: int) -> None:
        conn.execute("""
            INSERT INTO research_v1.run_checkpoints
                (experiment_id, book_id, run_id, sequence_no, generation, stage, checkpoint)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (*self.key, sequence, step.generation, step.stage, Jsonb(step.model_dump(mode="json"))))

    def save(self, step: ResearchStep) -> None:
        previous = self.saved
        if step.context.run.request != self.request or (previous and (
            previous.context != step.context or previous.deadline != step.deadline
            or (previous.reader_plan is not None and previous.reader_plan != step.reader_plan)
            or previous.rechecks > step.rechecks or not set(previous.packet_ids) <= set(step.packet_ids)
            or previous.stage == "blocked" or previous.complete
        )):
            raise IdempotencyConflictError("Research inputs, deadline or prior attempts changed.")
        sequence = self.sequence + 1
        try:
            with transaction(self.dsn) as conn:
                lock_run(conn, self.request.run_id)
                if previous is None:
                    if self.requested is None:
                        manifest = step.context.run.manifest
                        self._register(
                            conn, step.recorded_at,
                            data_class=manifest.data_class,
                            authorization_id=manifest.authorization_id,
                        )
                    run = step.context.run
                    conn.execute("""
                        INSERT INTO research_v1.frozen_runs
                            (experiment_id, book_id, run_id, screen_id, snapshot_hash, input_hash, frozen)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """, (*self.key, run.screen_id, run.snapshot_hash, run.digest(), Jsonb(run.model_dump(mode="json"))))
                    if self.requested is not None:
                        self._append(conn, RunCheckpoint(
                            version=step.version, run=run, generation=step.generation, stage="screened",
                            recorded_at=step.recorded_at, deadline=step.deadline, rechecks=0,
                        ), sequence)
                        sequence += 1
                require_running(conn, self.request, step.generation)
                self._append(conn, step, sequence)
                for packet in step.attempts:
                    if previous and packet.digest() in previous.packet_ids:
                        continue
                    conn.execute("""
                        INSERT INTO research_v1.research_packets (experiment_id, book_id, run_id, packet_id, packet)
                        VALUES (%s, %s, %s, %s, %s)
                    """, (*self.key, packet.digest(), Jsonb(packet.model_dump(mode="json"))))
        except psycopg.errors.UniqueViolation as exc:
            raise IdempotencyConflictError("Concurrent research change; reopen the committed checkpoint.") from exc
        self.sequence = sequence
        self.saved = step


async def research_run(
    request: ResearchRunRequest, *, reader_dsn: Database, checkpoint_dsn: Database,
    reader: ReaderPort | None = None, expected_generation: int | None = None,
    port: MarketSnapshotPort | None = None, allow_historical: bool = False,
    require_external_model: bool = False, query: str = "fuel currency exchange flow",
    vector: tuple[float, ...] | None = (1.0, 0.0, 0.0),
    vector_version: str = "d1-synthetic-v1", at: datetime | None = None,
    vector_model_id: str = "d1-synthetic-v1",
    purpose: RunPurpose = "paper_book",
) -> PlanReview:
    log = ResearchLog(checkpoint_dsn, request, purpose=purpose)
    step = log.load(reader_dsn)
    if log.saved_purpose is not None and log.saved_purpose != purpose:
        raise IdempotencyConflictError("Run purpose cannot change.")
    if step and (step.complete or step.stage == "blocked"):
        with transaction(reader_dsn, read_only=True) as conn:
            require_running(conn, request, expected_generation)
        return step.verdict(research_only=purpose == "research_only")
    if require_external_model and not isinstance(reader, LiveLLMReader):
        raise ReaderPermissionError("External reader required; no local substitution.")
    if reader is None:
        raise ValidationError("An explicit research reader is required; no automatic substitution.")
    if step is None:
        if port is None:
            raise ValidationError("An explicit market source is required; no automatic substitution.")
        now_at = at if at is not None else datetime.now(UTC)
        if log.requested:
            with transaction(reader_dsn, read_only=True) as conn:
                generation = require_running(conn, request, expected_generation)
        readiness = ()
        if request.scenario:
            with transaction(reader_dsn, read_only=True) as conn:
                readiness = scenario_checks(conn, request.scenario, request.cutoff, before_cutoff=True)
        snapshot = read_snapshot(
            request, port, at=now_at, purpose=purpose,
            policy=book_policy(request.policy_version),
            allow_historical=allow_historical,
            require_external_model=require_external_model,
            readiness=readiness,
        )
        context = freeze_research(
            request, snapshot, reader_dsn, query=query,
            vector=vector, vector_version=vector_version, vector_model_id=vector_model_id,
            allow_historical=allow_historical,
        )
        span = timedelta(minutes=5) if os.getenv("MARKET_READER") == "live_llm" else timedelta(minutes=1)
        step = ResearchStep.start(context, now_at, span)
        if log.requested:
            step = step.model_copy(update={"generation": generation, "deadline": log.requested.deadline})
        log.save(step)
    with transaction(reader_dsn, read_only=True) as conn:
        generation = require_running(conn, request, expected_generation)
    if not step.complete and step.stage != "blocked" and step.generation != generation:
        step = step.model_copy(update={"generation": generation})

    def check_active() -> None:
        with transaction(reader_dsn, read_only=True) as conn:
            require_running(conn, request, generation)

    if isinstance(reader, LiveLLMReader):
        active_reader = reader.for_run(reader_dsn=reader_dsn)
    elif hasattr(reader, "for_run"):
        active_reader = reader.for_run()
    else:
        active_reader = reader
    result = await supervise(step, active_reader, log.save, check_active=check_active)
    return result.verdict(research_only=purpose == "research_only")
