"""Append only simulated, scoped V2 book transitions. Never perform reader or tracking I/O here."""

from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
import json

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field

from .fictional_market import SESSIONS, opening_observations
from .market import Decision, market_digest, market_json, review_decision
from .multi_position import multi_step
from .portfolio import CLOCK, _BALANCE, _advance
from .pre_decision import PlanReview
from .research_contracts import ForecastScore, FrozenRun, PendingExport, ResearchRunRequest, RunCheckpoint, _Record
from .research_memory import _verified_decision
from .research_pool import Database, transaction
from .research_runs import ResearchLog, book_mode, book_policy, lock_run, read_control, require_running
from .simulator import Balance, IdempotencyConflictError, ReconciliationError
from .specialists import join_research
from .supervised_research import ResearchStep


class AdvanceRequest(_Record):
    request: ResearchRunRequest
    step: int = Field(ge=0, lt=len(CLOCK))
    generation: int = Field(ge=0)


def _history(conn: psycopg.Connection, scope: tuple[str, str]) -> list[dict]:
    rows = conn.execute("""
        SELECT step, run_id, as_of, decision_id, cash, unsettled, snapshot
        FROM research_v1.portfolio_steps WHERE experiment_id=%s AND book_id=%s ORDER BY step
    """, scope).fetchall()
    history = []
    for i, (step, run_id, at, decision_id, cash, unsettled, saved) in enumerate(rows):
        if (i >= len(CLOCK) or step != i or at != CLOCK[i] or saved["step"] != i
                or saved["run_id"] != run_id or saved["decision_id"] != decision_id
                or Decimal(saved["cash"]) != cash or Decimal(saved["unsettled"]) != unsettled
                or (saved["experiment_id"], saved["book_id"]) != scope):
            raise ReconciliationError("Scoped book history does not reconcile.")
        history.append(saved)
    return history


def _single_positions(snapshot: dict, previous: dict | None) -> list[dict]:
    if not snapshot["shares"]:
        return []
    buy = next((f["step"] for f in snapshot["fills"] if f["step"]["action"] in ("BUY", "PARTIAL BUY")), None)
    if buy:
        price = buy["price"]
    else:
        if not previous or len(previous["positions"]) != 1:
            raise ReconciliationError("Missing basis for an existing holding.")
        held = previous["positions"][0]
        if (held["code"], held["venue"]) != (snapshot["code"], snapshot["venue"]):
            raise ReconciliationError("Unexpected change in held security.")
        price = Decimal(held["basis_inr"]) / held["shares"]
    return [{"code": snapshot["code"], "venue": snapshot["venue"], "shares": snapshot["shares"],
             "basis_inr": price * snapshot["shares"]}]


def _verified_plan(research: ResearchStep) -> PlanReview:
    """A stored forecast alone is not authority to select a new position."""
    if research.estimates:
        joined = join_research(research.context, research.attempts)
        candidates = research.context.screen().ranked
        if (joined.objections or joined.attempts != research.attempts
                or [e.code for e in research.estimates] != [r.candidate.security.code for r in candidates]):
            raise ReconciliationError("Research did not clear the original evidence checks.")
    return research.verdict()


def _single_step(
    step: int, history: list[dict], research: ResearchStep, tradable: frozenset[tuple[str, str]],
) -> tuple[dict, Decision | None]:
    previous = history[-1] if history else None
    balance = (_BALANCE.validate_python(previous) if previous else
               Balance(Decimal(research.context.screen().policy.cash_inr)))
    decision = None

    def frozen_plan(session: str) -> PlanReview:
        nonlocal decision
        if session != research.context.run.request.session:
            raise IdempotencyConflictError("Plan session changed.")
        verdict = _verified_plan(research)
        decision = verdict.decision
        return verdict

    snapshot = _advance(step, history, balance, frozen_plan, None, tradable=tradable)
    snapshot["positions"] = _single_positions(snapshot, previous)
    return snapshot, decision


def _multi_step(
    step: int, history: list[dict], research: ResearchStep, tradable: frozenset[tuple[str, str]],
) -> tuple[dict, Decision | None]:
    at = CLOCK[step]
    previous = history[-1] if history else None
    decision = decision_id = reason = audit = None
    quotes = {}
    if step % 2:
        if not previous:
            raise ReconciliationError("Missing multi-position plan.")
        decision_id = previous["decision_id"]
        quotes = {(code, venue): q for (day, code, venue), q in opening_observations().items()
                  if day == at.date() and (code, venue) in tradable}
    elif at.date().isoformat() in SESSIONS:
        verdict = _verified_plan(research)
        decision = verdict.decision
        decision_id = decision.decision_id if decision else None
        reason = verdict.audit["reason"]
        audit = {**verdict.audit, "stages": [*verdict.audit["stages"], "portfolio"]}
    snapshot = multi_step(step=step, at=at, previous=previous, decision=decision,
                          blocked_reason=reason, quotes=quotes)
    snapshot.update(step=step, as_of=at, decision_id=decision_id, pre_decision=audit)
    return snapshot, decision


def _save_book_step(
    conn: psycopg.Connection, request: ResearchRunRequest, snapshot: dict, decision: Decision | None,
) -> None:
    scope = request.experiment_id, request.book_id
    key = *scope, request.run_id
    if decision:
        conn.execute("""
            INSERT INTO research_v1.decisions (experiment_id,book_id,run_id,decision_id,receipt)
            VALUES (%s,%s,%s,%s,%s)
        """, (*key, decision.decision_id, market_json(asdict(decision))))
    conn.execute("""
        INSERT INTO research_v1.portfolio_steps
            (experiment_id,book_id,run_id,step,as_of,decision_id,cash,unsettled,snapshot)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
    """, (*key, snapshot["step"], snapshot["as_of"], snapshot["decision_id"],
          snapshot["cash"], snapshot["unsettled"], Jsonb(snapshot)))
    for position in snapshot["positions"]:
        conn.execute("""
            INSERT INTO research_v1.positions (experiment_id,book_id,step,security_id,venue,shares,basis_inr)
            VALUES (%s,%s,%s,%s,%s,%s,%s)
        """, (*scope, snapshot["step"], position["code"], position["venue"],
              position["shares"], position["basis_inr"]))


def _review_input(
    conn: psycopg.Connection, scope: tuple[str, str], step: int, history: list[dict],
) -> tuple | None:
    if step < 3 or step % 2 == 0:
        return None
    prior = history[step - 3]
    if prior["decision_id"] is None:
        return None
    row = conn.execute("""
        SELECT d.receipt, f.frozen, f.input_hash
        FROM research_v1.decisions d JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
        WHERE experiment_id=%s AND book_id=%s AND run_id=%s AND d.decision_id=%s
    """, (*scope, prior["run_id"], prior["decision_id"])).fetchone()
    if not row:
        raise ReconciliationError("No matching prior decision for the forecast review.")
    return row


def _review_due(row: tuple | None, step: int, history: list[dict]) -> tuple[ForecastScore, str] | None:
    if row is None:
        return None
    prior = history[step - 3]
    frozen = FrozenRun.model_validate_json(market_json(row[1]))
    if frozen.digest() != row[2] or frozen.request.digest() != prior["request_hash"]:
        raise ReconciliationError("The prior review scope has changed.")
    decision = _verified_decision(frozen, row[0])
    review = review_decision(decision, opening_observations(), CLOCK[step])
    return ForecastScore.from_review(frozen, review), market_json(asdict(review))


def _commit_transition(
    conn: psycopg.Connection, command: AdvanceRequest, research: ResearchStep,
    snapshot: dict, decision: Decision | None, score: ForecastScore | None,
) -> dict:
    request = command.request
    key = request.experiment_id, request.book_id, request.run_id
    reason = snapshot["status"] if snapshot["decision_id"] is None else None
    checkpoint = RunCheckpoint(
        version=request.version, run=research.context.run, generation=command.generation,
        stage="observed" if command.step % 2 else ("blocked" if reason else "planned"),
        recorded_at=datetime.now(UTC), deadline=research.deadline, rechecks=research.rechecks,
        packet_ids=research.packet_ids, decision_id=snapshot["decision_id"], blocked_reason=reason,
    )
    conn.execute("""
        INSERT INTO research_v1.run_checkpoints
            (experiment_id, book_id, run_id, sequence_no, generation, stage, checkpoint)
        SELECT %s, %s, %s, COALESCE(max(sequence_no), -1) + 1, %s, %s, %s
        FROM research_v1.run_checkpoints WHERE experiment_id=%s AND book_id=%s AND run_id=%s
    """, (*key, command.generation, checkpoint.stage, Jsonb(checkpoint.model_dump(mode="json")), *key))
    pending = (PendingExport(version=request.version, book_step=command.step, score=score)
               if score and score.scored else None)
    snapshot.update(checkpoint_id=checkpoint.digest(), generation=command.generation,
                    review_id=score.review_id if score else None,
                    pending_export_id=pending.export_id if pending else None)
    saved = json.loads(market_json(snapshot))
    _save_book_step(conn, request, saved, decision)
    if pending:
        conn.execute("""
            INSERT INTO research_v1.pending_exports
                (experiment_id, book_id, export_id, step, decision_id, review_id, payload)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
        """, (*key[:2], pending.export_id, pending.book_step, pending.score.decision_id,
              pending.score.review_id, Jsonb(pending.model_dump(mode="json"))))
    return saved


def _saved_step(history: list[dict], command: AdvanceRequest) -> dict:
    saved = history[command.step]
    if saved["request_hash"] != command.request.digest():
        raise IdempotencyConflictError("This step belongs to a different request.")
    return saved


def advance_book(dsn: Database, command: AdvanceRequest, *, reader_dsn: Database | None = None) -> dict:
    """Return the exact committed step on retry, not a recomputation against current data."""
    request, step = command.request, command.step
    log = ResearchLog(dsn, request)
    scope = request.experiment_id, request.book_id
    at = CLOCK[step]
    required_session = SESSIONS[min(step // 2, len(SESSIONS) - 1)]
    if required_session != request.session:
        raise IdempotencyConflictError("Step does not match the requested session.")
    with transaction(dsn if reader_dsn is None else reader_dsn, read_only=True) as conn:
        history = _history(conn, scope)
        if step < len(history):
            return _saved_step(history, command)
        if step != len(history):
            raise IdempotencyConflictError("Advance one supervised checkpoint at a time.")
        if history and (history[0]["market"] != request.market or
                        history[0]["policy_version"] != request.policy_version):
            raise IdempotencyConflictError("Market or policy changed in an existing book.")
        require_running(conn, request, command.generation)
        original_history = history.copy()
        if step % 2 and history[-1]["request_hash"] != request.digest():
            previous = history[-1]
            original = request.model_copy(update={"run_id": previous["run_id"]})
            if (original.digest() != previous["request_hash"]
                    or read_control(conn, original).state != "cancelled"):
                raise IdempotencyConflictError("An opening must use its own saved plan.")
            # A replacement run can review exits but must not spend the cancelled reservation.
            history[-1] = {**previous, "intent": None, "decision_id": None, "status": "Cancelled; exits only",
                           "reservations": [], "reserved_inr": "0"}
        checkpoint = log.fetch_in(conn)
        prior = _review_input(conn, scope, step, history)

    research = log.restore(checkpoint)
    if not research or not (research.estimates or research.stage == "blocked"):
        raise IdempotencyConflictError("An original, completed research verdict is required.")
    screen = research.context.screen()
    if screen.policy != book_policy(request.policy_version):
        raise IdempotencyConflictError("The frozen policy does not match the book.")
    tradable = frozenset((v.security.code, v.venue) for row in (*screen.ranked, *screen.excluded)
                         for v in row.candidate.venues if not v.suspended)
    mode = book_mode(request)
    simulate = _multi_step if mode == "multi_position_v1" else _single_step
    snapshot, decision = simulate(step, history, research, tradable)
    snapshot.update(experiment_id=scope[0], book_id=scope[1], book_mode=mode, run_id=request.run_id,
                    market=request.market, policy_version=request.policy_version,
                    request_hash=request.digest(), research_id=research.digest())
    for sequence, fill in enumerate(snapshot["fills"]):
        execution = fill["step"] if mode == "single_exit_first" else fill
        if execution["quantity"]:
            fill["event_id"] = market_digest((*scope, at, fill["code"], fill["venue"],
                                              execution["action"], sequence))
    review = _review_due(prior, step, history)

    # Recheck the materialized inputs and generation under the original locks.
    with transaction(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", scope)
        current = _history(conn, scope)
        if step < len(current):
            return _saved_step(current, command)
        lock_run(conn, request.run_id)
        require_running(conn, request, command.generation)
        if current != original_history or log.fetch_in(conn) != checkpoint:
            raise IdempotencyConflictError("Book or research changed during simulation.")
        score = None
        if review:
            score, result = review
            conn.execute("""
                INSERT INTO research_v1.reviews (experiment_id, book_id, decision_id, review_id, result)
                VALUES (%s, %s, %s, %s, %s)
            """, (*scope, score.decision_id, score.review_id, result))
        return _commit_transition(conn, command, research, snapshot, decision, score)
