"""Append-only registration and evaluation receipts in the isolated research schema."""

from datetime import datetime
import json
from typing import Literal, Self

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from .market import market_digest, market_json
from .research_contracts import Digest, Identifier, Text, _Contract, _Record
from .simulator import IdempotencyConflictError, ValidationError
from .walk_forward import TrialPlan


def register_trial(dsn: str, plan: TrialPlan) -> str:
    if not dsn.strip():
        raise ValidationError("An isolated trial database is required.")
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (plan.trial_id,))
        existing = conn.execute(
            "SELECT plan_hash FROM research_v1.trials WHERE trial_id=%s", (plan.trial_id,)
        ).fetchone()
        if existing:
            if existing[0] != plan.digest():
                raise IdempotencyConflictError("An existing trial cannot be retuned.")
            return existing[0]
        for ref in (plan.incumbent, plan.challenger):
            if conn.execute("""
                SELECT 1 FROM research_v1.runs WHERE experiment_id=%s AND book_id=%s
                  AND (request->>'session')::date = ANY(%s) LIMIT 1
            """, (ref.experiment_id, ref.book_id, list(plan.test_sessions))).fetchone():
                raise IdempotencyConflictError("Register comparisons before running either test book.")
            class_row = conn.execute("""
                SELECT coalesce(bc.data_class, 'fictional')
                FROM research_v1.books b
                LEFT JOIN research_v1.book_classes bc USING (experiment_id, book_id)
                WHERE b.experiment_id=%s AND b.book_id=%s
            """, (ref.experiment_id, ref.book_id)).fetchone()
            if class_row is not None and class_row[0] != plan.data_class:
                raise IdempotencyConflictError("Trial data_class conflicts with an existing book.")
        conn.execute("INSERT INTO research_v1.trials (trial_id,plan_hash,plan) VALUES (%s,%s,%s)",
                     (plan.trial_id, plan.digest(), Jsonb(plan.model_dump(mode="json"))))
        for session in plan.test_sessions:
            reserved = conn.execute("""
                INSERT INTO research_v1.holdouts (session_date,trial_id)
                VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING session_date
            """, (session, plan.trial_id)).fetchone()
            if not reserved:
                raise IdempotencyConflictError("Previously reserved holdout; choose untouched sessions.")
    return plan.digest()


def inspect_trial(dsn: str, trial_id: str) -> tuple[TrialPlan, dict | None]:
    """A read never fits a model, consumes a holdout or invokes the tracker."""
    if not dsn.strip():
        raise ValidationError("An isolated trial database is required.")
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        row = conn.execute("""
            SELECT plan, plan_hash, result, result_hash FROM research_v1.trials
            LEFT JOIN research_v1.trial_results USING (trial_id) WHERE trial_id=%s
        """, (trial_id,)).fetchone()
    if not row:
        raise ValidationError("Inconclusive: no registered trial.")
    plan = TrialPlan.model_validate_json(market_json(row[0]))
    if (plan.digest() != row[1] or plan.trial_id != trial_id
            or row[2] is not None and (market_digest(row[2]) != row[3] or row[2]["plan_hash"] != row[1])):
        raise IdempotencyConflictError("The trial receipt no longer matches its registration.")
    return plan, row[2]


def save_result(dsn: str, plan: TrialPlan, result: dict) -> dict:
    registered, previous = inspect_trial(dsn, plan.trial_id)
    if registered != plan:
        raise IdempotencyConflictError("Use the original registered plan.")
    verdict = "historical paper" if plan.data_class == "historical" else "engineering only"
    extra = {"data_class": "historical"} if plan.data_class == "historical" else {}
    frozen = json.loads(market_json({
        **result, **extra, "trial_id": plan.trial_id, "plan_hash": plan.digest(), "verdict": verdict,
    }))
    digest = market_digest(frozen)
    if previous != frozen:
        with psycopg.connect(dsn) as conn:
            inserted = conn.execute("""
                INSERT INTO research_v1.trial_results (trial_id, result_hash, result)
                VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING result_hash
            """, (plan.trial_id, digest, Jsonb(frozen))).fetchone()
            if not inserted and inspect_trial(dsn, plan.trial_id)[1] != frozen:
                raise IdempotencyConflictError("The holdout has already been evaluated.")
    return frozen


class LessonDraft(_Record):
    issuer: Identifier
    supporting_review: Digest
    target_batch: Identifier
    lesson: Text
    questions: tuple[Text, ...] = Field(min_length=1, max_length=5)


class TrialReview(_Contract):
    trial_id: Identifier
    result_hash: Digest
    action: Literal["reject", "draft", "approve_lesson", "approve_paper", "rollback"]
    reason: Text
    draft: LessonDraft | None = None
    reference: Digest | None = None

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if (self.action == "draft") != (self.draft is not None):
            raise ValueError("Supply lesson content only when drafting.")
        if (self.action in ("approve_lesson", "rollback")) != (self.reference is not None):
            raise ValueError("Reference the original draft or paper approval.")
        return self


def _reviews(conn: psycopg.Connection, trial_id: str) -> dict[str, dict]:
    records = {}
    for key, review, at in conn.execute("""
        SELECT review_id, review, saved_at FROM research_v1.trial_reviews
        WHERE trial_id=%s ORDER BY saved_at, review_id
    """, (trial_id,)):
        if market_digest(review) != key or review["trial_id"] != trial_id:
            raise IdempotencyConflictError("Changed trial review.")
        records[key] = {**review, "saved_at": at}
    return records


def trial_receipt(dsn: str, trial_id: str) -> dict:
    plan, result = inspect_trial(dsn, trial_id)
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        reviews = _reviews(conn, trial_id)
    return {"plan": plan.model_dump(mode="json"), "result": result, "reviews": reviews,
            "result_hash": market_digest(result) if result is not None else None}


def _publish_lesson(
    conn: psycopg.Connection, plan: TrialPlan, result: dict, draft: LessonDraft, key: str, approved_at: datetime,
) -> None:
    scope = plan.challenger
    row = conn.execute("""
        SELECT result FROM research_v1.reviews
        WHERE experiment_id=%s AND book_id=%s AND review_id=%s
    """, (scope.experiment_id, scope.book_id, draft.supporting_review)).fetchone()
    if not row or market_digest(row[0]) != draft.supporting_review:
        raise IdempotencyConflictError("The supporting case is missing or changed.")
    settled = datetime.fromisoformat(row[0]["as_of"])
    available = max(approved_at, settled, datetime.fromisoformat(result["as_of"]))
    document, = conn.execute("""
        INSERT INTO research_v1.evidence_documents (
            batch_id, scope, experiment_id, book_id, data_class, authorization_id, evidence_id, revision_id,
            evidence_type, issuer_id, trading_horizon, scope_level, granularity, source_path,
            title, document_sha256, publication_status, access_roles, published_at, received_at,
            available_from, requires_settlement, settlement_status, settled_at
        ) VALUES (%s,'book',%s,%s,%s,%s,%s,%s,'lesson',%s,'next_session','issuer',
                  'reviewed_context',%s,'Reviewed paper lesson',%s,'approved',ARRAY['paper_analyst'],
                  %s,%s,%s,true,'settled',%s) RETURNING document_id
    """, (draft.target_batch, scope.experiment_id, scope.book_id, plan.data_class, plan.authorization_id,
          key, key, draft.issuer,
          f"trial:{plan.trial_id}/{draft.supporting_review}", market_digest(draft.model_dump(mode="json")),
          approved_at, approved_at, available, settled)).fetchone()
    passages = [("lesson", "Reviewed context", draft.lesson)]
    passages.extend((f"question-{i}", draft.lesson, text) for i, text in enumerate(draft.questions))
    for passage, heading, text in passages:
        conn.execute("""
            INSERT INTO research_v1.evidence_passages (document_id,passage_id,heading,passage)
            VALUES (%s,%s,%s,%s)
        """, (document, passage, heading, text))


def record_review(dsn: str, command: TrialReview) -> str:
    """A separate human-only command. No review installs a model or edits an earlier receipt."""
    plan, result = inspect_trial(dsn, command.trial_id)
    if not result or market_digest(result) != command.result_hash:
        raise IdempotencyConflictError("Review the exact saved result first.")
    payload = {**command.model_dump(mode="json"), "previous_version": plan.baseline,
               "candidate_version": plan.candidate, "paper_only": True}
    if plan.incumbent_prompt is not None and plan.challenger_prompt is not None:
        payload["previous_prompt_version"] = plan.incumbent_prompt
        payload["candidate_prompt_version"] = plan.challenger_prompt
    key = market_digest(payload)
    with psycopg.connect(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (plan.trial_id,))
        prior = _reviews(conn, plan.trial_id)
        if key in prior:
            return key
        if command.draft:
            draft = command.draft
            sources = result["evidence"]["challenger"]
            if not any(
                pair["code"] == draft.issuer and sources[pair["session"]]["review_id"] == draft.supporting_review
                and not sources[pair["session"]]["permission_violations"]
                and not sources[pair["session"]]["cutoff_violations"]
                for pair in result["forecasts"]["pairs"]
            ):
                raise ValidationError("A lesson needs a matched, eligible case from this challenger.")
        if command.action in ("approve_paper", "reject"):
            if any(r["action"] in ("approve_paper", "reject") for r in prior.values()):
                raise IdempotencyConflictError("A paper verdict is already recorded.")
            if command.action == "approve_paper" and result["judgement"] != "review required":
                raise ValidationError("An inconclusive or rejected trial cannot be approved.")
        if command.reference:
            required = "draft" if command.action == "approve_lesson" else "approve_paper"
            parent = prior.get(command.reference)
            if not parent or parent["action"] != required or parent["result_hash"] != command.result_hash:
                raise ValidationError("The referenced review does not match the required prior action.")
            if any(r["reference"] == command.reference for r in prior.values()):
                raise IdempotencyConflictError("This review has already been acted on.")
        saved_at, = conn.execute("""
            INSERT INTO research_v1.trial_reviews (trial_id,review_id,review,saved_at)
            VALUES (%s,%s,%s,clock_timestamp()) RETURNING saved_at
        """, (plan.trial_id, key, Jsonb(payload))).fetchone()
        if command.action == "approve_lesson":
            _publish_lesson(conn, plan, result, LessonDraft.model_validate_json(market_json(parent["draft"])),
                            key, saved_at)
    return key
