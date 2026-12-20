"""Point-in-time research on a fictional cash-equity universe, not a trading API."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import json
from typing import Literal

from .retrieval import session_cutoff_ist
from .simulator import (
    Opening, PAISE, PaperStep, ValidationError, WindowResult, closed_window_result, simulate_opening_window,
)

FactKind = Literal["filing", "ownership", "challenge", "case", "macro", "news", "participant", "participant_final"]
NOTIONAL_INR = 10_000
SINGLE_NAME_LIMIT = "One candidate limit; a higher-ranked candidate qualified"


@dataclass(frozen=True)
class Security:
    code: str  # Stable fictional share-class ID, not a venue symbol.
    issuer: str
    industry: str
    cost_inr: int | None


@dataclass(frozen=True)
class Listing:
    security: Security
    venue: Literal["NSE", "BSE"]
    liquidity: int
    observed_at: datetime
    suspended: bool = False

    def exclusion(self, previous: datetime) -> str | None:
        if self.suspended:
            return "suspended"
        if self.observed_at < previous:
            return "stale input"
        if self.liquidity <= 0:
            return "no liquidity"
        return None


@dataclass(frozen=True)
class Fact:
    issuer: str
    document: str
    revision: int
    kind: FactKind
    text: str
    source: str
    published_at: datetime
    received_at: datetime
    available_at: datetime
    approved: bool = True
    permitted: bool = True
    settled_at: datetime | None = None
    other_publications: tuple[tuple[str, datetime], ...] = ()

    def eligible(self, cutoff: datetime) -> bool:
        return (
            self.approved and self.permitted
            and max(self.published_at, self.received_at, self.available_at) < cutoff
            and (self.kind != "case" or self.settled_at is not None)
            and (self.settled_at is None or self.settled_at < cutoff)
        )


@dataclass(frozen=True)
class Move:
    """Settled open-to-open change on a common INR 10,000 notional, before costs."""

    series: str
    end_session: date
    known_at: datetime
    change_inr: Decimal


@dataclass(frozen=True)
class MarketDay:
    session: date
    previous_session: date
    next_session: date
    listings: tuple[Listing, ...]
    facts: tuple[Fact, ...]
    history: tuple[Move, ...]


@dataclass(frozen=True)
class Policy:
    cash_inr: int = 100_000
    buffer_inr: int = 15
    capped_issuers: tuple[str, ...] = ()
    notional_inr: int = NOTIONAL_INR
    version: str = "fictional-long-only-v1"


@dataclass(frozen=True)
class Forecast:
    samples: int
    rises: int
    probability: Decimal
    mean_gain_inr: Decimal | None
    mean_loss_inr: Decimal | None
    expected_net_inr: Decimal
    recent_probability: Decimal


@dataclass(frozen=True)
class Candidate:
    security: Security
    venues: tuple[Listing, ...]
    chosen_venue: str | None
    evidence: tuple[Fact, ...]
    history: tuple[Move, ...]


@dataclass(frozen=True)
class Exclusion:
    candidate: Candidate
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class Ranking:
    candidate: Candidate
    forecast: Forecast
    reasons: tuple[str, ...]
    peers: tuple[str, ...] = ()
    rank: int = 0
    action: str = "SKIP"


@dataclass(frozen=True)
class _MarketInputs:
    decision_id: str
    snapshot_hash: str
    market: str
    cutoff: datetime
    previous_session: date
    next_session: date
    policy: Policy
    coverage: dict[str, int]
    ranked: tuple[Ranking, ...]
    excluded: tuple[Exclusion, ...]


@dataclass(frozen=True)
class MarketScreen(_MarketInputs):
    """Cutoff observations in security-code order, before ranking or selection."""

    context: tuple[Fact, ...]
    benchmarks: dict[str, tuple[Move, ...]]
    model: str = "fictional-frequency-20-v1"


@dataclass(frozen=True)
class Decision(_MarketInputs):
    selected: str | None
    action: str
    context: tuple[Fact, ...]
    benchmarks: dict[str, tuple[Move, ...]]
    model: str = MarketScreen.model
    paper_only: bool = True
    live_orders_enabled: bool = False


def _encode(value: object) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(f"Unsupported market value: {type(value).__name__}")


def market_json(value: object) -> str:
    return json.dumps(value, default=_encode, sort_keys=True, ensure_ascii=False, allow_nan=False)


def market_digest(value: object) -> str:
    return sha256(market_json(value).encode()).hexdigest()


def _evidence(
    facts: tuple[Fact, ...], cutoff: datetime,
) -> tuple[dict[str, tuple[Fact, ...]], dict[str, list[str]]]:
    by_document: dict[tuple[str, str], list[Fact]] = defaultdict(list)
    for fact in facts:
        if fact.eligible(cutoff):
            by_document[fact.issuer, fact.document].append(fact)

    result: dict[str, list[Fact]] = defaultdict(list)
    conflicts: dict[str, list[str]] = defaultdict(list)
    for (issuer, document), versions in sorted(by_document.items()):
        latest = max(f.revision for f in versions)
        copies = sorted({f for f in versions if f.revision == latest}, key=lambda f: (
            max(f.published_at, f.received_at, f.available_at), f.source, market_json(asdict(f))
        ))
        if len({(f.text, f.kind) for f in copies}) != 1:
            conflicts[issuer].append(f"Conflicting sources for {document} revision {latest}")
            result[issuer].extend(copies)
            continue
        # Cite one revision, preserving the other eligible publication times.
        result[issuer].append(replace(
            copies[0], other_publications=tuple((c.source, c.published_at) for c in copies[1:])
        ))
    return {issuer: tuple(items) for issuer, items in result.items()}, conflicts


def _forecast(history: tuple[Move, ...], cost: int) -> Forecast:
    changes = [case.change_inr for case in history]
    gains = [n for n in changes if n > 0]
    losses = [-n for n in changes if n <= 0]
    # Use the sample mean directly so intermediate rounding cannot flip a veto.
    net = sum(changes) / len(changes) - cost
    return Forecast(
        samples=len(changes),
        rises=len(gains),
        probability=Decimal(len(gains)) / len(changes),
        mean_gain_inr=(sum(gains) / len(gains)).quantize(PAISE, ROUND_HALF_UP) if gains else None,
        mean_loss_inr=(sum(losses) / len(losses)).quantize(PAISE, ROUND_HALF_UP) if losses else None,
        expected_net_inr=net.quantize(PAISE, ROUND_HALF_UP),
        recent_probability=Decimal(sum(n > 0 for n in changes[-5:])) / 5,
    )


def screen_market(
    day: MarketDay, market: str = "BOTH", policy: Policy = Policy(), *,
    entry_blocks: dict[tuple[str, str], str] | None = None, batch_digest: str | None = None,
    venue_history: dict[tuple[str, str], tuple[Move, ...]] | None = None,
) -> MarketScreen:
    """Collect eligible observations, baseline forecasts and hard constraints at the cutoff."""
    if market not in ("BOTH", "NSE", "BSE"):
        raise ValidationError("Market must be BOTH, NSE or BSE.")
    if not day.previous_session < day.session < day.next_session:
        raise ValidationError("Expected an ordered session calendar.")
    if policy.cash_inr < 0 or policy.buffer_inr < 0 or policy.notional_inr != NOTIONAL_INR:
        raise ValidationError("Use non-negative cash and buffer with the INR 10,000 fixture.")
    cutoff = session_cutoff_ist(day.session.isoformat(), "09:00")
    previous = session_cutoff_ist(day.previous_session.isoformat(), "00:00")

    def exclusion(row: Listing) -> str | None:
        return row.exclusion(previous) or (entry_blocks or {}).get((row.security.code, row.venue))

    grouped: dict[str, list[Listing]] = defaultdict(list)
    for listing in day.listings:
        if (market == "BOTH" or listing.venue == market) and listing.observed_at < cutoff:
            grouped[listing.security.code].append(listing)
    if not grouped:
        raise ValidationError("No listings were known for this market at the cutoff.")

    evidence, conflicts = _evidence(day.facts, cutoff)
    moves: dict[str, dict[date, Move]] = defaultdict(dict)
    for move in day.history:
        if move.end_session >= day.session or move.known_at >= cutoff:
            continue
        if move.end_session in moves[move.series] or not move.change_inr.is_finite():
            raise ValidationError(f"Duplicate or invalid historical move for {move.series}.")
        moves[move.series][move.end_session] = move

    def history_for(series: str) -> tuple[Move, ...]:
        records = moves[series]
        return tuple(records[d] for d in sorted(records)[-20:])

    inputs: list[Candidate] = []
    candidates: list[Ranking] = []
    rejected: list[Exclusion] = []
    for code, rows in sorted(grouped.items()):
        security = rows[0].security
        if len({row.venue for row in rows}) != len(rows) or any(row.security != security for row in rows):
            raise ValidationError(f"Duplicate venue or inconsistent security identity for {code}.")
        venues = tuple(sorted(rows, key=lambda row: row.venue))
        permitted = [row for row in venues if exclusion(row) is None]
        chosen = min(permitted, key=lambda row: (-row.liquidity, row.venue)) if permitted else None
        facts = evidence.get(security.issuer, ())
        history = history_for(code)
        if chosen and venue_history and (code, chosen.venue) in venue_history:
            records = {m.end_session: m for m in history}
            for move in venue_history[code, chosen.venue]:
                if move.series != code or move.end_session >= day.session or move.known_at >= cutoff:
                    raise ValidationError("A listing adjustment does not match the screened history.")
                records[move.end_session] = move
            history = tuple(records[d] for d in sorted(records)[-20:])
        candidate = Candidate(security, venues, chosen.venue if chosen else None, facts, history)
        inputs.append(candidate)
        reasons = conflicts.get("GLOBAL", []) + conflicts.get(security.issuer, [])
        if not chosen:
            reasons.extend(f"{row.venue}: {exclusion(row)}" for row in venues)
        if not any(f.kind == "filing" for f in facts):
            reasons.append("Required filing not available before cutoff")
        if chosen and (len(history) < 20 or history[-1].end_session != day.previous_session):
            reasons.append("Need 20 settled observations through the previous session")
        cost = security.cost_inr
        if cost is None or cost < 0:
            reasons.append("Missing or invalid cost estimate")
        if reasons or chosen is None or cost is None:
            rejected.append(Exclusion(candidate, tuple(reasons)))
            continue

        forecast = _forecast(history, cost)
        if forecast.expected_net_inr <= policy.buffer_inr:
            reasons.append(f"Expected net must exceed INR {policy.buffer_inr}")
        if security.issuer in policy.capped_issuers:
            reasons.append("Issuer exposure cap reached")
        if policy.cash_inr < policy.notional_inr + cost:
            reasons.append("Insufficient cash including estimated costs")
        candidates.append(Ranking(candidate, forecast, tuple(reasons), action="PENDING"))

    coverage = {
        "listings": sum(map(len, grouped.values())),
        "NSE": sum(r.venue == "NSE" for rows in grouped.values() for r in rows),
        "BSE": sum(r.venue == "BSE" for rows in grouped.values() for r in rows),
        "securities": len(grouped),
        "issuers": len({rows[0].security.issuer for rows in grouped.values()}),
        "dual_listed": sum(len(rows) > 1 for rows in grouped.values()),
        "eligible": len(candidates),
        "excluded": len(rejected),
    }
    context = evidence.get("GLOBAL", ())
    benchmarks = {code: history_for(code) for code in ("sector", "market")}
    snapshot = {
        "market": market, "cutoff": cutoff, "previous_session": day.previous_session,
        "next_session": day.next_session, "context": [asdict(f) for f in context],
        "benchmarks": {name: [asdict(m) for m in series] for name, series in benchmarks.items()},
        "inputs": [asdict(c) for c in inputs],
    }
    if batch_digest is not None:
        snapshot["batch_digest"] = batch_digest
    snapshot_hash = market_digest(snapshot)
    identity = {"snapshot": snapshot_hash, "policy": asdict(policy), "model": MarketScreen.model}
    return MarketScreen(
        decision_id=market_digest(identity),
        snapshot_hash=snapshot_hash, market=market, cutoff=cutoff,
        previous_session=day.previous_session, next_session=day.next_session,
        policy=policy, coverage=coverage, ranked=tuple(candidates),
        excluded=tuple(rejected), context=context, benchmarks=benchmarks,
    )


def finalize_market(screen: MarketScreen) -> Decision:
    """Rank the screened observations and choose at most one qualifying security."""
    candidates = sorted(screen.ranked, key=lambda c: (-c.forecast.expected_net_inr, c.candidate.security.code))
    selected = next((c.candidate.security.code for c in candidates if not c.reasons), None)
    ranked = []
    for rank, entry in enumerate(candidates, 1):
        sec = entry.candidate.security
        peers = {c.candidate.security.issuer for c in candidates
                 if c.candidate.security.industry == sec.industry and c.candidate.security.issuer != sec.issuer}
        action = "CONSIDER" if sec.code == selected else "SKIP"
        vetoes = entry.reasons
        if not vetoes and action == "SKIP":
            vetoes = (SINGLE_NAME_LIMIT,)
        ranked.append(replace(entry, peers=tuple(sorted(peers)), rank=rank, action=action, reasons=vetoes))

    return Decision(
        decision_id=screen.decision_id, snapshot_hash=screen.snapshot_hash,
        market=screen.market, cutoff=screen.cutoff,
        previous_session=screen.previous_session, next_session=screen.next_session,
        policy=screen.policy, coverage=screen.coverage.copy(), ranked=tuple(ranked),
        excluded=screen.excluded, selected=selected, action="CONSIDER" if selected else "NO TRADE",
        context=screen.context, benchmarks=screen.benchmarks.copy(), model=screen.model,
    )


def scan_market(day: MarketDay, market: str = "BOTH", policy: Policy = Policy()) -> Decision:
    """Produce a dated, deterministic decision receipt without reading later prices."""
    return finalize_market(screen_market(day, market, policy))


@dataclass(frozen=True)
class Outcome:
    code: str
    status: str
    entry_open: Decimal | None
    following_open: Decimal | None
    rose: bool | None


@dataclass(frozen=True)
class Review:
    decision_id: str
    as_of: datetime
    outcomes: tuple[Outcome, ...]
    scored: int
    baseline_brier: Decimal | None
    recent_brier: Decimal | None
    observed_rise_rate: Decimal | None
    baseline_mean_probability: Decimal | None
    recent_mean_probability: Decimal | None
    paper_steps: tuple[PaperStep, ...]
    closed_window: WindowResult | None


def review_decision(
    decision: Decision,
    openings: dict[tuple[date, str, str], Opening],
    as_of: datetime,
) -> Review:
    """Reveal only known observations. Score all eligible names, not just the winner."""
    if as_of.utcoffset() is None or as_of < decision.cutoff:
        raise ValidationError("Review time must include a timezone and cannot precede the decision.")
    hold_at = session_cutoff_ist(decision.next_session.isoformat(), "09:00")

    def observed(day: datetime, code: str, venue: str) -> Opening | None:
        quote = openings.get((day.date(), code, venue))
        if quote is None or quote.known_at > as_of:
            return None
        if (quote.known_at <= day or quote.known_at.astimezone(day.tzinfo).date() != day.date()
                or not quote.price.is_finite() or quote.price <= 0):
            raise ValidationError(f"Invalid opening observation for {code} at {venue}.")
        return quote

    outcomes: list[Outcome] = []
    steps: tuple[PaperStep, ...] = ()
    matched: list[tuple[Forecast, bool]] = []
    for ranking in decision.ranked:
        security = ranking.candidate.security
        venue = ranking.candidate.chosen_venue
        if not venue or security.cost_inr is None:
            raise ValidationError("Ranked security requires a venue and known costs.")
        first = observed(decision.cutoff, security.code, venue)
        second = observed(hold_at, security.code, venue)
        rose = None
        if not first or not second:
            status = "PENDING"
        elif not first.comparable or not second.comparable:
            status = "NOT COMPARABLE"
        else:
            status = "SCORED"
            rose = second.price > first.price
            matched.append((ranking.forecast, rose))
        outcomes.append(Outcome(security.code, status, first.price if first else None,
                                second.price if second else None, rose))
        if security.code == decision.selected:
            steps = simulate_opening_window(
                cash=Decimal(decision.policy.cash_inr), notional=Decimal(decision.policy.notional_inr),
                costs=Decimal(security.cost_inr), entry=first, exit_quote=second, hold_at=hold_at, as_of=as_of,
            )
    def average(values: list[Decimal]) -> Decimal | None:
        return sum(values, Decimal(0)) / len(values) if values else None

    return Review(
        decision_id=decision.decision_id, as_of=as_of, outcomes=tuple(outcomes), scored=len(matched),
        baseline_brier=average([(f.probability - int(up)) ** 2 for f, up in matched]),
        recent_brier=average([(f.recent_probability - int(up)) ** 2 for f, up in matched]),
        observed_rise_rate=average([Decimal(int(up)) for _, up in matched]),
        baseline_mean_probability=average([f.probability for f, _ in matched]),
        recent_mean_probability=average([f.recent_probability for f, _ in matched]),
        paper_steps=steps,
        closed_window=closed_window_result(Decimal(decision.policy.cash_inr), steps),
    )
