"""Operator-stepped oil and currency exercise. No scheduler, reader dispatch or ledger access."""

import asyncio
from dataclasses import asdict, replace
from decimal import Decimal
from typing import Literal

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field

from .event_journal import MarketEvent, ReplayScope, read_window
from .event_queue import EventQueue, JournalOnly, Work, WorkSpec, replay_control
from .evidence_records import Economic, EvidenceRevision
from .fictional_market import market_day
from .market import finalize_market, market_json, screen_market
from .research_contracts import Identifier, _Record
from .research_pool import Database, ResearchBusy, transaction
from .retrieval import session_cutoff_ist
from .simulator import IdempotencyConflictError


SESSION = "2026-12-17"
CUTOFFS = ("09:00", "09:01", "11:31")
VERSION = "oil-fx.v1"


class ReplayKey(_Record):
    experiment_id: Identifier
    book_id: Identifier
    replay_id: Identifier

    @property
    def scope(self) -> ReplayScope:
        return ReplayScope(experiment_id=self.experiment_id, book_id=self.book_id,
                           replay_id=self.replay_id, calendar_version="dec-v1")


class ReplayStep(ReplayKey):
    action: Literal["step"]
    generation: int = Field(ge=0)
    step: int = Field(ge=0, lt=len(CUTOFFS))


class ReplayControl(ReplayKey):
    action: Literal["pause", "resume", "cancel"]
    generation: int = Field(ge=0)


def _release(series: Literal["oil", "fx"], revision: int, clock: str, value: str) -> MarketEvent:
    stamp = session_cutoff_ist(SESSION, clock)
    return MarketEvent(
        version="market-event.v1", data_class="fictional", observed_at=session_cutoff_ist(SESSION, "08:40"),
        affected_ids=("fuel", "transport") if series == "oil" else ("currency", "transport"),
        payload=EvidenceRevision(
            source_id="fixture-statistics", event_id=f"{series}-17", origin_id=f"{series}-reference-17",
            revision=revision, supersedes_revision=revision - 1 if revision > 1 else None,
            observation_date=stamp.date(), published_at=stamp, received_at=stamp, available_from=stamp,
            data=Economic(family="economic", issuer="GLOBAL", series_id=series, value=Decimal(value),
                          unit="index points" if series == "oil" else "INR/USD"),
        ),
    )


RELEASES = (
    (_release("oil", 1, "08:45", "100"),),
    (_release("oil", 2, "09:00", "105"), _release("fx", 1, "09:00", "82.40")),
    (_release("oil", 3, "11:30", "103"), _release("fx", 2, "11:30", "82.60")),
)


def _status(conn: psycopg.Connection, scope: ReplayScope) -> dict:
    generation, state = replay_control(conn, scope)
    history = [row[0] for row in conn.execute("""
        SELECT receipt FROM research_v1.replay_steps WHERE scope_id=%s ORDER BY step
    """, (scope.scope_id,))]
    if any(row["step"] != i or row["version"] != VERSION for i, row in enumerate(history)):
        raise IdempotencyConflictError("Inconsistent replay history.")
    return {
        "scope": scope.model_dump(), "generation": generation, "control": state, "history": history,
        "next_step": len(history) if len(history) < len(CUTOFFS) and state != "cancelled" else None,
    }


def replay_status(reader: Database, key: ReplayKey) -> dict:
    with transaction(reader, read_only=True) as conn:
        return _status(conn, key.scope)


def change_replay(writer: Database, command: ReplayControl) -> dict:
    scope = command.scope
    with transaction(writer) as conn:
        scope.lock(conn)
        generation, state = replay_control(conn, scope)
        target = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[command.action]
        if command.generation != generation or state == "cancelled" or state == target:
            raise IdempotencyConflictError("Stale or invalid replay control.")
        conn.execute("""
            INSERT INTO research_v1.replay_controls (scope_id, generation, state) VALUES (%s,%s,%s)
        """, (scope.scope_id, generation + 1, target))
        return {"scope": scope.model_dump(), "generation": generation + 1, "control": target}


def _check_step(conn: psycopg.Connection, queue: EventQueue, step: int) -> dict:
    _, state = queue.locked_control(conn)
    if state != "running":
        raise IdempotencyConflictError("Replay is not running.")
    status = _status(conn, queue.scope)
    if step > len(status["history"]):
        raise IdempotencyConflictError("Complete the preceding replay step first.")
    return status


async def _analyze(work: Work) -> str:
    row = work.event.payload
    if not isinstance(row, EvidenceRevision) or not isinstance(row.data, Economic):
        raise IdempotencyConflictError("Unexpected replay payload.")
    previous = f" (replaces revision {row.supersedes_revision})" if row.supersedes_revision else ""
    return f"{row.data.series_id.upper()}: {row.data.value} {row.data.unit}, revision {row.revision}{previous}."


def step_replay(ingest: Database, command: ReplayStep) -> dict:
    step, scope = command.step, command.scope
    queue = EventQueue(ingest, scope, command.generation)
    cutoff = session_cutoff_ist(SESSION, CUTOFFS[step])
    spec = WorkSpec(cutoff=cutoff, kind="impact", rule_version=VERSION)
    work_ids = []
    with transaction(ingest) as conn:
        status = _check_step(conn, queue, step)
        if step < len(status["history"]):
            return status
        for event in RELEASES[step]:
            job = queue.submit_in(conn, event, spec)
            if isinstance(job, JournalOnly):
                raise IdempotencyConflictError("Expected replay evidence is unavailable or disputed.")
            work_ids.append(job.work_id)
        if step == 0:
            # Deliver the exact-cutoff updates, but do not let them into the morning decision.
            for event in RELEASES[1]:
                if not isinstance(queue.submit_in(conn, event, spec), JournalOnly):
                    raise IdempotencyConflictError("Unexpected early replay update.")
        window = read_window(conn, scope, cutoff)
        if set(window.history) != {event for page in RELEASES[:step + 1] for event in page} or window.quarantined:
            raise IdempotencyConflictError("Use a separate replay ID for different inputs.")

    try:
        asyncio.run(queue.consume(_analyze, work_ids=tuple(work_ids)))
    except* IdempotencyConflictError as exc:
        raise IdempotencyConflictError("Replay changed during analysis.") from exc
    except* (ResearchBusy, psycopg.Error) as exc:
        raise ResearchBusy from exc

    decision = None
    if step == 0:
        day = market_day(SESSION)
        day = replace(day, facts=day.facts + window.evidence.publications)
        decision = finalize_market(screen_market(day, batch_digest=window.snapshot_id))

    with transaction(ingest) as conn:
        status = _check_step(conn, queue, step)
        if step < len(status["history"]):
            return status
        if read_window(conn, scope, cutoff).snapshot_id != window.snapshot_id:
            raise IdempotencyConflictError("Replay evidence changed during analysis.")
        results = {key: (state, report) for key, state, report in conn.execute("""
            SELECT work_id, state, report FROM research_v1.event_work
            WHERE scope_id=%s AND work_id=ANY(%s::text[])
        """, (scope.scope_id, work_ids))}
        if any(state == "failed" for state, _ in results.values()):
            raise IdempotencyConflictError("Replay work failed. Inspect it before starting another replay.")
        if len(results) != len(work_ids) or any(state != "published" for state, _ in results.values()):
            raise ResearchBusy
        receipt = {
            "version": VERSION, "step": step, "cutoff": cutoff.isoformat(), "generation": command.generation,
            "snapshot_id": window.snapshot_id, "kind": "plan" if decision else "advisory",
            "decision_id": decision.decision_id if decision else status["history"][0]["decision_id"],
            "updates": [{
                "work_id": key, "event_id": event.event_id(scope), "available_from": event.delivery.available_from.isoformat(),
                "revision": event.delivery.revision, "supersedes_revision": event.delivery.revision - 1 or None,
                "report": results[key][1],
            } for key, event in zip(work_ids, RELEASES[step], strict=True)],
        }
        if decision:
            receipt["action"] = decision.action
            receipt["selected"] = decision.selected
        conn.execute("""
            INSERT INTO research_v1.replay_steps
                (scope_id, step, generation, cutoff, snapshot_id, receipt, decision)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
        """, (scope.scope_id, step, command.generation, cutoff, window.snapshot_id,
              Jsonb(receipt), Jsonb(asdict(decision), dumps=market_json) if decision else None))
        return _status(conn, scope)
