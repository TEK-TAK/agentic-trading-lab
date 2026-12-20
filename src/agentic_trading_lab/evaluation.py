"""Explicit evaluation of two preregistered fictional books. No portfolio writes."""

from datetime import date, datetime, timedelta
from decimal import Decimal

import psycopg
from pydantic import TypeAdapter

from .book_evaluation import compare_books
from .market import Review, market_digest, market_json
from .research_contracts import ResearchRunRequest
from .research_memory import _verified_decision
from .research_runs import ResearchLog
from .simulator import IdempotencyConflictError, ReconciliationError, ValidationError
from .skill_scores import score_evidence, score_forecasts
from .supervised_book import _history
from .trial_store import inspect_trial, save_result
from .walk_forward import BookRef, TrialPlan, training_sample, walk_forward


_REVIEW = TypeAdapter(Review)


def _read_book(
    conn: psycopg.Connection, dsn: str, plan: TrialPlan, ref: BookRef, *, expected_prompt: str | None = None,
):
    scope = ref.experiment_id, ref.book_id
    history = _history(conn, scope)
    origins = {date.fromisoformat(row["as_of"][:10]): row for row in history[::2] if row["pre_decision"]}
    if tuple(origins) != plan.test_sessions:
        raise ValidationError("Inconclusive: committed plans must cover exactly the registered test sessions.")
    screens, evidence, reviews, blocked, prompts_seen, modes_seen = {}, {}, [], [], set(), set()
    for day, saved in origins.items():
        request = ResearchRunRequest.model_validate(saved["pre_decision"]["request"])
        if ((request.experiment_id, request.book_id) != scope or request.run_id != saved["run_id"]
                or request.digest() != saved["request_hash"] or request.market != plan.market
                or request.session != day.isoformat()):
            raise ReconciliationError("The trial book and research origin disagree.")
        step = ResearchLog(dsn, request).load_in(conn)
        if not step or step.digest() != saved["research_id"]:
            raise ReconciliationError("The original pre-decision research is missing or changed.")
        if step.context.run.manifest.data_class != plan.data_class:
            raise IdempotencyConflictError("Mixed fictional and historical data classes in trial.")
        run_mode = (
            "live_llm"
            if any(f.model_audit is not None and f.model_audit.reader_mode == "live_llm" for f in step.attempts)
            else "mock"
        )
        modes_seen.add(run_mode)
        if plan.reader_mode is not None and run_mode != plan.reader_mode:
            raise ReconciliationError(f"Expected reader_mode {plan.reader_mode}, found {run_mode}.")
        for f in step.attempts:
            if f.model_audit is not None:
                prompts_seen.add(f.model_audit.prompt_version)
        if expected_prompt is not None and prompts_seen and prompts_seen != {expected_prompt}:
            raise ReconciliationError(f"Expected prompt version {expected_prompt}, found {sorted(prompts_seen)}.")
        screens[day] = step.context.screen()
        started, = conn.execute("""
            SELECT min((checkpoint->>'recorded_at')::timestamptz)
            FROM research_v1.run_checkpoints WHERE run_id=%s
        """, (request.run_id,)).fetchone()
        source = {
            **score_evidence(step), "run_id": request.run_id, "decision_id": saved["decision_id"],
            "packet_ids": step.packet_ids, "review_id": None, "warnings": step.warnings,
            "blocked_reason": step.blocked_reason, "rechecks": step.rechecks,
            "duration_seconds": (step.recorded_at - started).total_seconds(),
            "attempts": len(step.attempts), "failed_attempts": sum(f.status == "blocked" for f in step.attempts),
        }
        if prompts_seen:
            source["prompt_versions"] = sorted(prompts_seen)
        evidence[day.isoformat()] = source
        if step.stage == "blocked":
            blocked.append(day.isoformat())
            continue
        rows = conn.execute("""
            SELECT d.receipt, r.review_id, r.result
            FROM research_v1.decisions d LEFT JOIN research_v1.reviews r
            USING (experiment_id, book_id, decision_id)
            WHERE d.experiment_id=%s AND d.book_id=%s AND d.run_id=%s AND d.decision_id=%s
        """, (*scope, request.run_id, saved["decision_id"])).fetchall()
        if len(rows) != 1:
            raise ReconciliationError("Missing or ambiguous decision and review.")
        receipt, review_id, outcome = rows[0]
        decision = _verified_decision(step.context.run, receipt)
        review = None
        if outcome is not None:
            if market_digest(outcome) != review_id:
                raise ReconciliationError("Review content no longer matches its identity.")
            review = _REVIEW.validate_json(market_json(outcome), strict=True)
            source["review_id"] = review_id
        reviews.append((decision, review))
    return history, screens, evidence, reviews, blocked, modes_seen


def assess_trial(plan: TrialPlan, books: dict, forecasts: dict, evidence: dict, blocked: dict) -> dict:
    """Retain counterexamples and gate an improvement claim, never a change to the active model."""
    old, new = books["incumbent"], books["challenger"]
    sources = [(side, day, record) for side, sessions in evidence.items() for day, record in sessions.items()]
    errors = {
        "retrieval": [{"side": side, "session": day, "run_id": r["run_id"]}
                      for side, day, r in sources if r["recall_at_5"] != 1 or r["citation_coverage"] != 1
                      or r["unsupported"] or r["permission_violations"] or r["cutoff_violations"]],
        "forecast": [p for p in forecasts["pairs"] if (p["candidate"] > 0.5) != p["rose"]],
        "selection": [p for p in forecasts["pairs"] if (p["action"] == "CONSIDER") != p["rose"]],
        "allocation": [{"as_of": a["as_of"], "incumbent": a["exposure"], "challenger": b["exposure"]}
                       for a, b in zip(old["observations"], new["observations"])
                       if a["as_of"] == b["as_of"] and a["exposure"] != b["exposure"]],
        "execution": new["unfilled_intents"],
        "cost": {"fees": new["fees"], "slippage": new["slippage"], "fixed_fill_stress": new["stress"]},
    }
    limits = list(books["limitations"])
    failures = []
    if any(r["permission_violations"] or r["cutoff_violations"] or r["unsupported"] for _, _, r in sources):
        failures.append("Ineligible evidence or unsupported claims.")
    if any(r["citation_coverage"] != 1 or r["abstentions"] for _, _, r in sources):
        limits.append("Incomplete evidence coverage.")
    if forecasts["paired"] < plan.minimum_pairs:
        limits.append("Insufficient matched observations.")
    if any(b["status"] == "insufficient" for group in forecasts["bands"].values() for b in group):
        limits.append("Sparse calibration bands.")
    if forecasts["excluded"] or any(blocked.values()):
        limits.append("Unresolved forecasts or blocked sessions.")
    brier = forecasts["brier"]
    gain = brier["baseline"] - brier["candidate"] if forecasts["paired"] else None
    interval = forecasts["gain_interval_95"]
    if not interval:
        limits.append("Insufficient independent dates for session-block uncertainty.")
    elif gain is None or min(gain, interval[0]) < float(plan.min_brier_gain):
        limits.append("Paired uncertainty does not establish the preregistered minimum improvement.")
    if new["drawdown_limit_breached"] or any(r["drawdown_limit_breached"] for r in new["stress"]):
        failures.append("Preregistered drawdown limit breached.")
    if new["drawdown_limit_breached"] is None or not books["comparable"]:
        limits.append("No comparable risk assessment.")
    if books["comparable"] and new["net_return"] is not None and old["net_return"] is not None:
        if Decimal(new["net_return"]) < Decimal(old["net_return"]):
            failures.append("Challenger underperformed after costs.")
    return {
        "errors": errors, "limitations": limits, "rejection_reasons": failures, "paired_brier_gain": gain,
        "judgement": "rejected" if failures else "inconclusive" if limits else "review required",
    }


def evaluate_trial(
    dsn: str,
    trial_id: str,
    *,
    observations_override: dict | None = None,
    fundamentals_pack=None,
    relationships=None,
) -> dict:
    plan, existing = inspect_trial(dsn, trial_id)
    if existing is not None:
        return existing
    with psycopg.connect(dsn) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        left, _, baseline_evidence, _, baseline_blocks, left_modes = _read_book(
            conn, dsn, plan, plan.incumbent, expected_prompt=plan.incumbent_prompt,
        )
        right, screens, candidate_evidence, reviews, candidate_blocks, right_modes = _read_book(
            conn, dsn, plan, plan.challenger, expected_prompt=plan.challenger_prompt,
        )
    listings_override = None
    if plan.data_class == "historical":
        first_screen = screens[plan.test_sessions[0]]
        listings_override = {
            (v.security.code, v.venue): v
            for row in (*first_screen.ranked, *first_screen.excluded)
            for v in row.candidate.venues
        }
    books = compare_books(
        left, right, cash_start=plan.cash_start, holding_code=plan.holding_code, holding_venue=plan.holding_venue,
        stress_multipliers=plan.stress_multipliers, max_drawdown=plan.max_drawdown,
        data_class=plan.data_class, listings_override=listings_override,
        observations_override=observations_override,
    )
    rows = training_sample(
        plan,
        screens=screens if plan.data_class == "historical" else None,
        fundamentals_pack=fundamentals_pack,
        relationships=relationships,
    )
    folds = walk_forward(
        plan, rows, screens,
        fundamentals_pack=fundamentals_pack,
        relationships=relationships,
    )
    as_of = max(datetime.fromisoformat(book[-1]["as_of"]) for book in (left, right)) + timedelta(seconds=1)
    forecasts = score_forecasts(plan, folds, reviews, as_of=as_of)
    evidence = {"incumbent": baseline_evidence, "challenger": candidate_evidence}
    blocked = {"incumbent": baseline_blocks, "challenger": candidate_blocks}
    modes = left_modes | right_modes
    reader_label = "live_llm" if modes == {"live_llm"} else ("mock" if modes == {"mock"} else "mixed")
    attribution = (
        f"Champion prompt {plan.incumbent_prompt} vs challenger prompt {plan.challenger_prompt}; "
        "calibrated forecast scored offline."
        if plan.incumbent_prompt and plan.challenger_prompt
        else "The calibrated forecast is scored offline. It did not select either book's fills."
    )
    payload = {
        "data_class": plan.data_class, "reader": reader_label, "purpose": "paper only", "horizon": "next_session",
        "as_of": as_of,
        "plan": plan.model_dump(mode="json"), "folds": folds, "forecasts": forecasts,
        "evidence": evidence, "blocked": blocked, "books": books,
        **assess_trial(plan, books, forecasts, evidence, blocked),
        "attribution": attribution,
    }
    if plan.shadow_feature_family is not None:
        payload["shadow_feature_family"] = plan.shadow_feature_family
    return save_result(dsn, plan, payload)
