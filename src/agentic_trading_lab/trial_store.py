"""Append-only registration and evaluation receipts in the isolated research schema."""

from datetime import datetime
import json
from typing import Literal, Self

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, model_serializer, model_validator

from .error_drift import DraftHypothesis, DriftReport
from .market import market_digest, market_json
from .research_contracts import Digest, Identifier, Instant, Text, _Contract, _Record
from .simulator import IdempotencyConflictError, ValidationError
from .walk_forward import TrialPlan

AUTOMATED_WORKER_ROLES = frozenset({
    "r2p_trial", "r2p_checkpoint", "r2p_ingest", "r2p_reader", "r2p_tracking",
})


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
    review_origin: Literal["human_review", "demonstration"] = "human_review"

    @model_validator(mode="after")
    def validate_action(self) -> Self:
        if (self.action == "draft") != (self.draft is not None):
            raise ValueError("Supply lesson content only when drafting.")
        if (self.action in ("approve_lesson", "rollback")) != (self.reference is not None):
            raise ValueError("Reference the original draft or paper approval.")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.review_origin == "human_review":
            data.pop("review_origin", None)
        return data


def _require_human_reviewer_role(conn: psycopg.Connection) -> str:
    role_name, role_sep = conn.execute("""
        SELECT current_user,
               EXISTS (
                   SELECT 1 FROM pg_roles
                   WHERE rolname = 'r2p_review'
                     AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')
               )
    """).fetchone()
    if role_name in AUTOMATED_WORKER_ROLES:
        raise PermissionError(f"Automated worker role {role_name!r} cannot record human reviews.")
    if role_sep and role_name != "r2p_review":
        raise PermissionError(
            f"Positive reviewer role 'r2p_review' required; {role_name!r} is not authorized."
        )
    return str(role_name)


def _reviews(conn: psycopg.Connection, trial_id: str) -> dict[str, dict]:
    records = {}
    for key, review, at, origin, role_name in conn.execute("""
        SELECT review_id, review, saved_at, review_origin, recorded_by_role
        FROM research_v1.trial_reviews
        WHERE trial_id=%s ORDER BY saved_at, review_id
    """, (trial_id,)):
        if market_digest(review) != key or review["trial_id"] != trial_id:
            raise IdempotencyConflictError("Changed trial review.")
        records[key] = {
            **review,
            "saved_at": at,
            "review_origin": origin,
            "recorded_by_role": role_name,
        }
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
            available_from, requires_settlement, settlement_status, settled_at, verified_review_id
        ) VALUES (%s,'book',%s,%s,%s,%s,%s,%s,'lesson',%s,'next_session','issuer',
                  'reviewed_context',%s,'Reviewed paper lesson',%s,'approved',ARRAY['paper_analyst'],
                  %s,%s,%s,true,'settled',%s,%s) RETURNING document_id
    """, (draft.target_batch, scope.experiment_id, scope.book_id, plan.data_class, plan.authorization_id,
          key, key, draft.issuer,
          f"trial:{plan.trial_id}/{draft.supporting_review}", market_digest(draft.model_dump(mode="json")),
          approved_at, approved_at, available, settled, key)).fetchone()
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
    is_human = command.review_origin == "human_review"
    with psycopg.connect(dsn) as conn:
        _require_human_reviewer_role(conn)
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (plan.trial_id,))
        prior = _reviews(conn, plan.trial_id)
        if key in prior:
            return key
        human_prior = [r for r in prior.values() if r.get("review_origin") == "human_review"]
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
            if is_human and any(r["action"] in ("approve_paper", "reject") for r in human_prior):
                raise IdempotencyConflictError("A paper verdict is already recorded.")
            if command.action == "approve_paper" and result["judgement"] != "review required":
                raise ValidationError("An inconclusive or rejected trial cannot be approved.")
        if command.reference:
            allowed_parents = ("draft",) if command.action == "approve_lesson" else ("approve_paper", "approve_lesson")
            parent = prior.get(command.reference)
            if not parent or parent["action"] not in allowed_parents or parent["result_hash"] != command.result_hash:
                raise ValidationError("The referenced review does not match the required prior action.")
            if is_human and parent.get("review_origin") != "human_review":
                raise ValidationError("Human approval cannot reference an unverified or demonstration parent.")
            if is_human and any(r["reference"] == command.reference for r in human_prior):
                raise IdempotencyConflictError("This review has already been acted on.")
        saved_at, = conn.execute("""
            INSERT INTO research_v1.trial_reviews (trial_id, review_id, review_origin, review, saved_at)
            VALUES (%s, %s, %s, %s, clock_timestamp()) RETURNING saved_at
        """, (plan.trial_id, key, command.review_origin, Jsonb(payload))).fetchone()
        if command.action == "rollback" and is_human and command.reference:
            conn.execute("""
                INSERT INTO research_v1.review_revocations (review_id, reason)
                VALUES (%s, %s) ON CONFLICT (review_id) DO NOTHING
            """, (command.reference, command.reason))
        if command.action == "approve_lesson" and is_human:
            _publish_lesson(conn, plan, result, LessonDraft.model_validate_json(market_json(parent["draft"])),
                            key, saved_at)
    return key


class DriftReview(_Record):
    version: Literal["drift-review.v1"] = "drift-review.v1"
    report_id: Digest
    draft_id: Digest
    action: Literal["reject", "approve_lesson", "approve_paper", "rollback"]
    reason: Text
    review_origin: Literal["human_review", "demonstration"] = "human_review"
    issuer: Identifier | None = None
    supporting_review: Digest | None = None
    target_batch: Identifier | None = None
    lesson: Text | None = None
    questions: tuple[Text, ...] = ()
    reference: Digest | None = None
    authorization_id: Identifier | None = None
    reviewed_at: Instant | None = None

    @model_validator(mode="after")
    def validate_drift_review(self) -> Self:
        has_lesson_fields = all(
            v is not None for v in (self.issuer, self.supporting_review, self.target_batch, self.lesson)
        ) and 1 <= len(self.questions) <= 5
        if self.action == "approve_lesson" and not has_lesson_fields:
            raise ValueError("approve_lesson requires issuer, supporting_review, target_batch, lesson, and 1..5 questions.")
        if self.action != "approve_lesson" and any(
            v is not None for v in (self.issuer, self.supporting_review, self.target_batch, self.lesson)
        ):
            raise ValueError("Lesson fields are only allowed when action is approve_lesson.")
        if (self.action == "rollback") != (self.reference is not None):
            raise ValueError("rollback requires reference to the original approve_paper review_id.")
        return self


def _drift_reviews(conn: psycopg.Connection, draft_id: str) -> dict[str, dict]:
    records = {}
    for key, review, at, origin, role_name in conn.execute("""
        SELECT review_id, review, saved_at, review_origin, recorded_by_role
        FROM research_v1.drift_reviews
        WHERE draft_id = %s ORDER BY saved_at, review_id
    """, (draft_id,)):
        if market_digest(review) != key or review["draft_id"] != draft_id:
            raise IdempotencyConflictError("Changed drift review receipt.")
        records[key] = {
            **review,
            "saved_at": at,
            "review_origin": origin,
            "recorded_by_role": role_name,
        }
    return records


def drift_review_receipt(dsn: str, draft_id: str) -> dict:
    if not dsn.strip():
        raise ValidationError("An isolated review database is required.")
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        row = conn.execute("""
            SELECT d.draft, r.report
            FROM research_v1.drift_drafts d
            JOIN research_v1.drift_reports r USING (report_id)
            WHERE d.draft_id = %s
        """, (draft_id,)).fetchone()
        if row is None:
            raise ValidationError("No saved drift draft matches draft_id.")
        draft = DraftHypothesis.model_validate_json(market_json(row[0]))
        report = DriftReport.model_validate_json(market_json(row[1]))
        reviews = _drift_reviews(conn, draft_id)
    return {
        "draft": draft.model_dump(mode="json"),
        "report_id": report.report_id,
        "reviews": reviews,
    }


def record_drift_review(dsn: str, command: DriftReview) -> str:
    """Human-only review bound to exact (report_id, draft_id) and settled supporting case."""
    if not dsn.strip():
        raise ValidationError("An isolated review database is required.")
    is_human = command.review_origin == "human_review"
    with psycopg.connect(dsn) as conn:
        _require_human_reviewer_role(conn)
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"drift_review:{command.draft_id}",))
        row = conn.execute("""
            SELECT d.draft, r.report
            FROM research_v1.drift_drafts d
            JOIN research_v1.drift_reports r USING (report_id)
            WHERE d.draft_id = %s AND d.report_id = %s
        """, (command.draft_id, command.report_id)).fetchone()
        if row is None:
            raise IdempotencyConflictError("Review must bind to an exact saved (report_id, draft_id).")
        draft = DraftHypothesis.model_validate_json(market_json(row[0]))
        report = DriftReport.model_validate_json(market_json(row[1]))
        if draft.draft_id != command.draft_id or report.report_id != command.report_id:
            raise IdempotencyConflictError("Stored drift draft or report digest mismatch.")

        payload = {
            **command.model_dump(mode="json"),
            "experiment_id": draft.experiment_id,
            "book_id": draft.book_id,
            "previous_version": draft.baseline_version,
            "candidate_version": draft.model_version,
            "proposed_shadow_family": draft.proposed_shadow_family,
            "paper_only": True,
            "activates_change": False,
        }
        key = market_digest(payload)
        prior = _drift_reviews(conn, command.draft_id)
        if key in prior:
            return key
        human_prior = [r for r in prior.values() if r.get("review_origin") == "human_review"]

        settled_ts: datetime | None = None
        if command.action == "approve_lesson":
            assert command.issuer and command.supporting_review and command.target_batch and command.lesson
            if not any(
                c.code == command.issuer and c.review_id == command.supporting_review
                for c in draft.affected_cases
            ):
                raise ValidationError("Supporting review must match an affected case in the exact drift draft.")
            rev_row = conn.execute("""
                SELECT result FROM research_v1.reviews
                WHERE experiment_id = %s AND book_id = %s AND review_id = %s
            """, (draft.experiment_id, draft.book_id, command.supporting_review)).fetchone()
            if rev_row is None or market_digest(rev_row[0]) != command.supporting_review:
                raise IdempotencyConflictError("Supporting settled review is missing or changed in this book.")
            settled_ts = datetime.fromisoformat(rev_row[0]["as_of"])
            if is_human and any(
                r["action"] == "approve_lesson" and r.get("supporting_review") == command.supporting_review
                for r in human_prior
            ):
                raise IdempotencyConflictError("A human lesson approval already exists for this draft case.")

        if command.action in ("approve_paper", "reject"):
            if is_human and any(r["action"] in ("approve_paper", "reject") for r in human_prior):
                raise IdempotencyConflictError("A human paper verdict is already recorded for this draft.")

        if command.action == "rollback":
            assert command.reference is not None
            parent = prior.get(command.reference)
            if (
                parent is None
                or parent["action"] not in ("approve_paper", "approve_lesson")
                or parent["report_id"] != command.report_id
                or (is_human and parent.get("review_origin") != "human_review")
            ):
                raise ValidationError("rollback must reference a verified approve_paper or approve_lesson review on this draft.")
            if is_human and any(r.get("reference") == command.reference for r in human_prior):
                raise IdempotencyConflictError("This approval has already been rolled back.")

        saved_at, = conn.execute("""
            INSERT INTO research_v1.drift_reviews (draft_id, report_id, review_id, review_origin, review, saved_at)
            VALUES (%s, %s, %s, %s, %s, clock_timestamp())
            RETURNING saved_at
        """, (command.draft_id, command.report_id, key, command.review_origin, Jsonb(payload))).fetchone()

        if command.action == "rollback" and is_human and command.reference:
            conn.execute("""
                INSERT INTO research_v1.review_revocations (review_id, reason)
                VALUES (%s, %s) ON CONFLICT (review_id) DO NOTHING
            """, (command.reference, command.reason))

        if command.action == "approve_lesson" and is_human:
            assert settled_ts is not None and command.target_batch and command.issuer and command.lesson
            available = max(saved_at, settled_ts, report.as_of)
            doc_hash = market_digest({
                "draft_id": draft.draft_id,
                "supporting_review": command.supporting_review,
                "lesson": command.lesson,
                "questions": command.questions,
            })
            doc_id, = conn.execute("""
                INSERT INTO research_v1.evidence_documents (
                    batch_id, scope, experiment_id, book_id, data_class, authorization_id,
                    evidence_id, revision_id, evidence_type, issuer_id, trading_horizon,
                    scope_level, granularity, source_path, title, document_sha256,
                    publication_status, access_roles, published_at, received_at,
                    available_from, requires_settlement, settlement_status, settled_at,
                    verified_review_id
                ) VALUES (
                    %s, 'book', %s, %s, %s, %s,
                    %s, %s, 'lesson', %s, 'next_session',
                    'issuer', 'reviewed_context', %s, 'Reviewed drift lesson', %s,
                    'approved', ARRAY['paper_analyst'], %s, %s,
                    %s, true, 'settled', %s, %s
                ) RETURNING document_id
            """, (
                command.target_batch, draft.experiment_id, draft.book_id, draft.data_class,
                command.authorization_id, key, key, command.issuer,
                f"drift:{draft.draft_id}/{command.supporting_review}", doc_hash,
                saved_at, saved_at, available, settled_ts, key,
            )).fetchone()
            passages = [("lesson", "Reviewed context", command.lesson)]
            passages.extend((f"question-{i}", command.lesson, text) for i, text in enumerate(command.questions))
            for p_id, heading, text in passages:
                conn.execute("""
                    INSERT INTO research_v1.evidence_passages (document_id, passage_id, heading, passage)
                    VALUES (%s, %s, %s, %s)
                """, (doc_id, p_id, heading, text))
    return key


def revoke_review(dsn: str, *, review_id: str, reason: str) -> str:
    """Explicitly revoke a human review / approved lesson via positive r2p_review identity."""
    if not dsn.strip():
        raise ValidationError("An isolated review database is required.")
    clean_reason = str(reason).strip()
    if not clean_reason:
        raise ValidationError("Revocation requires a non-empty reason.")
    with psycopg.connect(dsn) as conn:
        _require_human_reviewer_role(conn)
        exists = conn.execute("""
            SELECT 1 FROM research_v1.trial_reviews WHERE review_id = %s AND review_origin = 'human_review'
            UNION ALL
            SELECT 1 FROM research_v1.drift_reviews WHERE review_id = %s AND review_origin = 'human_review'
            LIMIT 1
        """, (review_id, review_id)).fetchone()
        if exists is None:
            raise ValidationError("No verified human review matches review_id.")
        conn.execute("""
            INSERT INTO research_v1.review_revocations (review_id, reason)
            VALUES (%s, %s) ON CONFLICT (review_id) DO NOTHING
        """, (review_id, clean_reason))
    return review_id
