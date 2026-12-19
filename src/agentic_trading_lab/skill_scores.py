"""Measure source grounding and paired forecasts independently of simulated fills."""

from collections import defaultdict
from datetime import datetime
from itertools import pairwise
from random import Random
from statistics import fmean

from .market import Decision, Review
from .retrieval import session_cutoff_ist
from .simulator import ValidationError
from .specialists import claim_error
from .supervised_research import ResearchStep
from .walk_forward import TrialPlan


# Labels refer to the fixed fictional airline pack, not to a model-generated answer.
QUESTIONS = (
    ("B", "company_ownership", "Which filing describes fuel hedges?", ("F-B-R1",)),
    ("B", "macro_events", "What challenges the currency exposure thesis?", ("R-B-R1", "M-FX-R1")),
    ("B", "memory_cases", "Which earlier fuel shock is comparable?", ("K-B-R1",)),
    ("A", "sector_peers", "What does the peer report about discounts?", ("F-C-R1",)),
    ("A", "technical_liquidity", "Which NSE observation supports liquidity?", ("A-NSE",)),
)


def score_evidence(step: ResearchStep) -> dict:
    """Only count claims grounded in the branch's own permitted input, not just matching IDs."""
    latest = {}
    for attempt in step.attempts:
        key = attempt.subject, attempt.role
        if key not in latest or latest[key].attempt < attempt.attempt:
            latest[key] = attempt
    questions = {(q.subject, q.role): q for role in {row[1] for row in QUESTIONS}
                 for q in step.context.questions(role)}
    cutoff = step.context.run.request.cutoff
    supported = unsupported = forbidden = late = abstentions = 0
    matches = []
    for subject, role, question, relevant in QUESTIONS:
        key = subject, role
        if key not in questions:
            matches.append({"question": question, "status": "outside sample"})
            continue
        sources = {e.evidence.ref: e for e in questions[key].excerpts}
        ranked = sorted(sources, key=lambda ref: (
            -sum(1 / (60 + rank) for rank in (sources[ref].text_rank, sources[ref].vector_rank) if rank), ref
        ))
        finding = latest.get(key)
        cited = set()
        if not finding or finding.status == "blocked" or not finding.claims:
            abstentions += 1
        else:
            mode = finding.model_audit.reader_mode if finding.model_audit is not None else "mock"
            returned = {ref.ref: ref for ref in finding.evidence}
            for claim in finding.claims:
                ref = returned.get(claim.citation)
                item = sources.get(claim.citation)
                if ref and max(ref.published_at, ref.received_at, ref.available_from,
                               ref.settled_at or ref.available_from) >= cutoff:
                    late += 1
                elif not item or ref != item.evidence or finding.run != step.context.run:
                    forbidden += 1
                elif claim_error(claim, item, reader_mode=mode) is None:
                    supported += 1
                    cited.add(claim.citation)
                    continue
                unsupported += 1
        matches.append({
            "question": question, "status": "scored", "relevant": len(relevant),
            "retrieved_at_5": len(set(relevant).intersection(ranked[:5])),
            "correctly_cited": len(set(relevant).intersection(cited)),
        })
    total = sum(m.get("relevant", 0) for m in matches)
    return {
        "questions": matches, "recall_at_5": sum(m.get("retrieved_at_5", 0) for m in matches) / total if total else None,
        "citation_coverage": sum(m.get("correctly_cited", 0) for m in matches) / total if total else None,
        "claim_precision": supported / (supported + unsupported) if supported + unsupported else None,
        "unsupported": unsupported, "cutoff_violations": late, "permission_violations": forbidden,
        "abstentions": abstentions, "unknowns": sum(len(f.unknowns) for f in latest.values()),
    }


def _bands(plan: TrialPlan, rows: list[dict], model: str) -> list[dict]:
    result = []
    for low, high in pairwise(plan.bands):
        group = [r for r in rows if float(low) <= r[model] < float(high) or high == r[model] == 1]
        result.append({
            "lower": low, "upper": high, "count": len(group),
            "predicted": fmean(r[model] for r in group) if group else None,
            "observed": fmean(r["rose"] for r in group) if group else None,
            "status": "insufficient" if len(group) < plan.minimum_band_count else "measured",
        })
    return result


def _paired_interval(rows: list[dict]) -> tuple[float, float] | None:
    blocks = defaultdict(list)
    for row in rows:
        blocks[row["session"]].append(row["baseline_error"] - row["candidate_error"])
    if len(blocks) < 2:
        return None
    rng = Random(0)
    days = sorted(blocks)
    samples = sorted(fmean(v for d in rng.choices(days, k=len(days)) for v in blocks[d]) for _ in range(1000))
    return samples[24], samples[974]


def score_forecasts(
    plan: TrialPlan, folds: list[dict], reviews: list[tuple[Decision, Review | None]], *, as_of: datetime,
) -> dict:
    if as_of.utcoffset() is None:
        raise ValidationError("An evaluation cutoff requires a timezone.")
    by_origin = {f["cutoff"]: f for f in folds}
    if len(by_origin) != len(folds):
        raise ValidationError("Duplicate forecast window.")
    pairs = []
    excluded = []
    seen = set()
    for decision, review in reviews:
        if decision.cutoff >= as_of:
            continue
        session = decision.cutoff.date()
        if session not in plan.test_sessions or decision.market != plan.market:
            raise ValidationError("Decision outside the registered period or market.")
        fold = by_origin.get(decision.cutoff.isoformat())
        if not fold or fold["snapshot_hash"] != decision.snapshot_hash:
            raise ValidationError("Mismatched evidence at the forecast origin.")
        if review:
            reveal = session_cutoff_ist(decision.next_session.isoformat(), "09:16")
            if review.decision_id != decision.decision_id or (review.scored and review.as_of != reveal):
                raise ValidationError("Unrelated forecast outcome or horizon.")
            if len({o.code for o in review.outcomes}) != len(review.outcomes):
                raise ValidationError("Duplicate outcome in one forecast window.")
        outcomes = {o.code: o for o in review.outcomes} if review and review.as_of < as_of else {}
        for ranking in decision.ranked:
            code = ranking.candidate.security.code
            if code not in plan.universe:
                continue
            if (session, code) in seen:
                raise ValidationError("A forecast can only be paired once.")
            seen.add((session, code))
            outcome = outcomes.get(code)
            prediction = fold["predictions"].get(code)
            if not outcome or outcome.status != "SCORED" or outcome.rose is None or not prediction:
                reason = ("no candidate forecast" if not prediction else outcome.status if outcome else "PENDING")
                excluded.append({"session": session, "code": code, "reason": reason})
                continue
            if prediction["venue"] != ranking.candidate.chosen_venue:
                raise ValidationError("Forecast and opening venues differ.")
            observed = outcome.rose
            pair = {"session": session, "code": code, "action": ranking.action, "rose": observed}
            for key in ("baseline", "candidate"):
                probability = prediction[key]
                if not 0 <= probability <= 1:
                    raise ValidationError("Invalid forecast probability.")
                pair[key] = probability
                pair[f"{key}_error"] = (probability - observed) ** 2
            pairs.append(pair)
    return {
        "paired": len(pairs), "skipped_scored": sum(r["action"] == "SKIP" for r in pairs),
        "coverage": len(pairs) / len(seen) if seen else None, "pairs": pairs, "excluded": excluded,
        "brier": {k: fmean(r[f"{k}_error"] for r in pairs) if pairs else None for k in ("baseline", "candidate")},
        "bands": {k: _bands(plan, pairs, k) for k in ("baseline", "candidate")},
        "gain_interval_95": _paired_interval(pairs), "uncertainty": plan.uncertainty,
    }
