"""Fictional research experiment. Forecasts and citations never change the scanner's policy."""

from dataclasses import asdict, dataclass
from datetime import datetime
from itertools import pairwise
from math import prod
from statistics import fmean, pstdev
from typing import Callable, TypedDict

from langgraph.graph import END, START, StateGraph
from sklearn.linear_model import LogisticRegression

from .fictional_market import PORTFOLIOS, SESSIONS, market_day, opening_observations, verify_receipt
from .market import NOTIONAL_INR, Decision, MarketScreen, Move, review_decision, scan_market
from .research_reader import MODEL, ROUTE, Role, Selection, Source, dated_notes, read_role
from .retrieval import session_cutoff_ist
from .simulator import ValidationError


@dataclass(frozen=True)
class Indicators:
    last_pct: float
    momentum_5_pct: float
    volatility_5_pct: float
    sector_excess_5_pp: float


def indicators(history: tuple[Move, ...], sector: tuple[Move, ...], cutoff: datetime) -> Indicators:
    eligible = [m for m in history if m.known_at < cutoff and m.end_session < cutoff.date()][-5:]
    peers = {m.end_session: m for m in sector if m.known_at < cutoff}
    if len(eligible) != 5 or any(m.end_session not in peers for m in eligible):
        raise ValidationError("Need five aligned, settled observations for the stock and sector.")
    returns = [float(m.change_inr / NOTIONAL_INR) for m in eligible]
    sector_returns = [float(peers[m.end_session].change_inr / NOTIONAL_INR) for m in eligible]
    growth = prod(1 + r for r in returns)
    relative = growth - prod(1 + r for r in sector_returns)
    return Indicators(returns[-1] * 100, (growth - 1) * 100, pstdev(returns) * 100, relative * 100)


@dataclass(frozen=True)
class Estimate:
    code: str
    features: Indicators
    training_rows: int
    frequency_20: float
    frequency_5: float
    logistic: float


def estimate(decision: MarketScreen | Decision) -> list[Estimate]:
    sector = decision.benchmarks["sector"]
    estimates = []
    for row in decision.ranked:
        history = row.candidate.history
        features = indicators(history, sector, decision.cutoff)
        training: list[list[float]] = []
        labels: list[int] = []
        # Label i ends at the open of day i. At 09:00 on day i-1 even its own
        # open is unknown, so the most recent usable move ends on day i-2.
        for i in range(6, len(history)):
            origin = session_cutoff_ist(history[i - 1].end_session.isoformat(), "09:00")
            past = indicators(history[:i - 1], sector, origin)
            training.append(list(asdict(past).values()))
            labels.append(int(history[i].change_inr > 0))
        if len(set(labels)) != 2:
            raise ValidationError("Logistic comparison requires both rising and non-rising examples.")
        model = LogisticRegression(solver="lbfgs", max_iter=500).fit(training, labels)
        probability = float(model.predict_proba([list(asdict(features).values())])[0, 1])
        estimates.append(Estimate(
            row.candidate.security.code, features, len(training), float(row.forecast.probability),
            float(row.forecast.recent_probability), probability,
        ))
    if not estimates:
        raise ValidationError("No eligible fictional stocks; research stopped.")
    return estimates


def compare_prior(decision: Decision) -> dict:
    """Refit at each earlier origin. Score only matched, comparable labels known by this cutoff."""
    quotes = {key: q for key, q in opening_observations().items() if q.known_at < decision.cutoff}
    matched = []
    unscored = 0
    for session in SESSIONS:
        if session >= decision.cutoff.date().isoformat():
            break
        prior = scan_market(market_day(session), decision.market, decision.policy)
        estimates = estimate(prior)
        review = review_decision(prior, quotes, decision.cutoff)
        for pred, outcome in zip(estimates, review.outcomes, strict=True):
            if outcome.rose is None:
                unscored += 1
                continue
            matched.append({
                "session": session, "code": pred.code, "rose": outcome.rose,
                "frequency_20": pred.frequency_20, "frequency_5": pred.frequency_5, "logistic": pred.logistic,
            })
    scores = {
        key: fmean((row[key] - int(row["rose"])) ** 2 for row in matched)
        for key in ("frequency_20", "frequency_5", "logistic")
    } if matched else None
    return {"scored": len(matched), "unscored": unscored, "brier": scores, "matched": matched}


class ResearchState(TypedDict, total=False):
    decision: MarketScreen | Decision
    sources: list[Source]
    estimates: list[Estimate]
    findings: list[Selection]


def _ingest(state: ResearchState) -> ResearchState:
    decision = state["decision"]
    codes = {row.candidate.security.code for row in decision.ranked}
    sources = dated_notes(decision.cutoff, codes)
    sources.extend(state.get("sources", []))
    facts = [*decision.context, *(fact for row in decision.ranked for fact in row.candidate.evidence)]
    for fact in facts:
        sources.append(Source(
            ref=f"{fact.document}-R{fact.revision}", issuer=fact.issuer, kind=fact.kind,
            text=fact.text, source=fact.source,
            known_at=max(fact.published_at, fact.received_at, fact.available_at, fact.settled_at or fact.available_at),
        ))
    return {"sources": sources}


def _forecast(state: ResearchState) -> ResearchState:
    decision = state["decision"]
    estimates = estimate(decision)
    sources = list(state["sources"])
    for row, pred in zip(decision.ranked, estimates, strict=True):
        def calculated(ref: str, kind: str, text: str) -> Source:
            return Source(ref=f"{ref}-{pred.code}", issuer=row.candidate.security.issuer, kind=kind,
                          text=text, source=decision.decision_id, known_at=decision.cutoff)

        sources.append(calculated(
            "MODEL", "indicators",
            f"{pred.code}: five-session momentum {pred.features.momentum_5_pct:+.2f}%, "
            f"sector excess {pred.features.sector_excess_5_pp:+.2f} pp. "
            f"20-session rise rate {pred.frequency_20:.1%}, logistic estimate {pred.logistic:.1%}. "
            f"Scanner expected net INR {row.forecast.expected_net_inr}.",
        ))
        if (pred.logistic > 0.5) != (pred.frequency_20 > 0.5):
            sources.append(calculated("CHECK", "disagreement",
                                      f"{pred.code}: the two estimates disagree on the more likely direction."))
        if row.reasons:
            sources.append(calculated("LIMIT", "veto", f"{pred.code}: {'; '.join(row.reasons)}."))
    return {"estimates": estimates, "sources": sources}


def _reader(role: Role) -> Callable[[ResearchState], ResearchState]:
    def run(state: ResearchState) -> ResearchState:
        prior = state.get("findings", [])
        result = read_role(role, state["sources"], prior)
        return {"findings": [*prior, result]}
    return run


def research_market(session: str, market: str, portfolio: str) -> dict:
    if portfolio not in PORTFOLIOS:
        raise ValidationError("Unknown fictional portfolio.")
    return _research_decision(scan_market(market_day(session), market, PORTFOLIOS[portfolio]))


def research_saved_plan(plan: dict, saved: dict, *, market: str, portfolio: str) -> dict:
    """Bind the report to a verified planning checkpoint, not the latest book or a later fill."""
    decision = verify_receipt({"decision": saved.get("decision")})
    if (decision.decision_id != plan.get("decision_id") or decision.cutoff.isoformat() != plan.get("as_of")
            or decision.market != market or saved.get("portfolio") != portfolio
            or decision.policy != PORTFOLIOS.get(portfolio) or "review" in saved):
        raise ValidationError("The saved decision does not match this portfolio plan.")
    return _research_decision(decision)


def run_cited_research(
    screen: MarketScreen | Decision, prior_sources: list[Source], stages: list[str],
) -> ResearchState:
    """Run the same readers before selection or for a separate retrospective comparison."""
    graph = StateGraph(ResearchState)
    graph.add_node("ingest", _ingest)
    graph.add_node("forecast", _forecast)
    roles: tuple[Role, ...] = ("researcher", "analyst", "critic")
    for role in roles:
        graph.add_node(role, _reader(role))
    path = (START, "ingest", "researcher", "forecast", "analyst", "critic", END)
    for previous, following in pairwise(path):
        graph.add_edge(previous, following)
    state = ResearchState(decision=screen, sources=prior_sources)
    for update in graph.compile().stream(state, stream_mode="updates"):
        for name, values in update.items():
            state.update(values)
            stages.append(name)
    return state


def _research_decision(decision: Decision) -> dict:
    state = run_cited_research(decision, [], [])
    return {
        "fictional": True, "reader": {"simulated": True, "model": MODEL, "route": ROUTE},
        "decision": asdict(decision), "estimates": [asdict(p) for p in state["estimates"]],
        "comparison": compare_prior(decision),
        "sources": [s.model_dump(mode="json") for s in state["sources"]],
        "findings": [f.model_dump() for f in state["findings"]],
    }
