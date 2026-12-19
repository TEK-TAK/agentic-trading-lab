"""Fictional portfolio research: evidence may withhold a new entry, never authorize a fill."""

import csv
from dataclasses import asdict, dataclass
from datetime import datetime
from math import isfinite

from pydantic import ValidationError as SchemaError

from .fictional_market import PORTFOLIOS, market_day
from .market import Decision, MarketScreen, finalize_market, screen_market
from .offline_research import ResearchState, run_cited_research
from .research_memory import ResearchMemory
from .research_reader import MODEL, ROLE_KINDS, Source
from .retrieval import EvidenceFixtureError
from .simulator import IdempotencyConflictError, ValidationError


@dataclass(frozen=True)
class PlanReview:
    decision: Decision | None
    audit: dict


def _case_source(screen: MarketScreen, case: dict) -> Source:
    known = datetime.fromisoformat(case["known_at"])
    eligible = {(r.candidate.security.code, r.candidate.security.issuer, r.candidate.chosen_venue)
                for r in screen.ranked}
    if (known.utcoffset() is None or known >= screen.cutoff
            or (case["code"], case["issuer"], case["venue"]) not in eligible):
        raise ValidationError("Prior case does not belong to this screen or cutoff.")
    return Source(
        ref=f"PRIOR-{case['source_id']}-{case['code']}", issuer=case["issuer"],
        kind="challenge" if case["comparison"] == "Counterexample" else "case",
        source=case["source_id"], known_at=known,
        text=f"{case['comparison']}: {case['code']} at {case['venue']} went from "
             f"{case['entry_open']} to {case['following_open']} INR. Prior action: {case['action']}.",
    )


def _check_coverage(screen: MarketScreen, state: ResearchState) -> None:
    """Check all eligible names, not just the one that might later win."""
    findings = {finding.role: set(finding.citations) for finding in state["findings"]}
    if len(state["findings"]) != len(ROLE_KINDS) or findings.keys() != ROLE_KINDS.keys():
        raise ValidationError("Incomplete research team.")
    estimates = {item.code: item for item in state["estimates"]}
    sources = state["sources"]
    if not any(s.kind == "note" and s.issuer == "GLOBAL" for s in sources):
        raise ValidationError("No approved market note at this cutoff.")
    for row in screen.ranked:
        stock = row.candidate.security
        estimate = estimates.get(stock.code)
        if not any(s.kind == "filing" and s.issuer == stock.issuer for s in sources):
            raise ValidationError("Missing filing for an eligible company.")
        if not estimate or not isfinite(estimate.logistic) or not 0 <= estimate.logistic <= 1:
            raise ValidationError("Missing or invalid numerical estimate.")
        if f"MODEL-{stock.code}" not in findings["analyst"]:
            raise ValidationError("Missing analyst citation.")
    for role, kinds in ROLE_KINDS.items():
        required = {s.ref for s in sources if s.kind in kinds}
        if not required or findings[role] != required:
            raise ValidationError(f"Incomplete {role} citations.")


def prepare_plan(session: str, market: str, portfolio: str, memory: ResearchMemory) -> PlanReview:
    stages: list[str] = []
    audit: dict[str, object] = {"version": "coverage-v1", "reader": MODEL, "simulated": True, "stages": stages}
    try:
        screen = screen_market(market_day(session), market, PORTFOLIOS[portfolio])
        stages.append("screen")
        audit["snapshot_hash"] = screen.snapshot_hash
        cases = memory.cases_before_selection(screen, portfolio)
        prior = [_case_source(screen, case) for case in cases]
        stages.append("recall")
        audit["prior_count"] = len(prior)
        state = run_cited_research(screen, prior, stages)
        _check_coverage(screen, state)
    except ValidationError as exc:
        return PlanReview(None, {**audit, "status": "BLOCKED", "reason": str(exc)})
    except (OSError, csv.Error, EvidenceFixtureError, SchemaError):
        return PlanReview(None, {**audit, "status": "BLOCKED", "reason": "Invalid or unavailable research inputs."})

    stages.append("coverage")
    decision = finalize_market(screen)
    stages.append("rank")
    frozen = memory.confirm_decision(decision, portfolio, insert=True)
    if frozen != cases:
        raise IdempotencyConflictError("Prior cases changed while planning. Retry this checkpoint.")
    audit.update(
        status="COMPLETE", sources=[s.model_dump(mode="json") for s in state["sources"]],
        findings=[f.model_dump() for f in state["findings"]],
        estimates=[asdict(e) for e in state["estimates"]],
    )
    return PlanReview(decision, audit)
