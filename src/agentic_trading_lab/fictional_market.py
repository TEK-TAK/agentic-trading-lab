"""Synthetic exercise data only. Codes A-F are share identities, not listed symbols."""

import csv
from dataclasses import asdict
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from importlib.resources import files

from .market import (
    NOTIONAL_INR, Decision, Fact, FactKind, Listing, MarketDay, Move, Policy, Security,
    market_json, review_decision, scan_market,
)
from .retrieval import session_cutoff_ist
from .simulator import Opening, PAISE, ValidationError


CALENDAR = ("2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22")
SESSIONS = CALENDAR[1:-1]
A = Security("A", "Aster Air", "Passenger airlines", 30)
B = Security("B", "Baywing", "Passenger airlines", 18)
C = Security("C", "Cloud Finch", "Passenger airlines", 35)
D = Security("D", "Dawn Skies", "Passenger airlines", 20)
E = Security("E", "Elm Freight", "Air cargo", 22)
F = Security("F", "Fern Cargo", "Air cargo", 24)
PORTFOLIOS = {
    "standard": Policy(),
    "issuer-cap": Policy(capped_issuers=(B.issuer,)),
    "low-cash": Policy(cash_inr=5_000),
}

_SERIES = ("A", "B", "C", "D", "sector", "market")


def _read_moves(text: str) -> list[Move]:
    """The bundled fictional calendar has 20 consecutive weekdays, not exchange holidays."""
    rows = csv.reader(text.splitlines(), strict=True)
    if next(rows, None) != ["end_session", *_SERIES]:
        raise ValidationError("Unexpected fictional move columns.")
    expected = date.fromisoformat(CALENDAR[0]) - timedelta(weeks=4)
    moves = []
    for row in rows:
        expected += timedelta(days=3 if expected.weekday() == 4 else 1)
        if len(row) != 1 + len(_SERIES) or row[0] != expected.isoformat():
            raise ValidationError(f"Expected one complete fictional row for {expected}.")
        known = session_cutoff_ist(row[0], "09:16")
        for key, value in zip(_SERIES, row[1:], strict=True):
            if not value.removeprefix("-").isdecimal() or int(value) <= -NOTIONAL_INR:
                raise ValidationError(f"Invalid fictional INR move for {key} on {expected}.")
            moves.append(Move(key, expected, known, Decimal(value)))
    if expected.isoformat() != CALENDAR[0]:
        raise ValidationError("Fictional history must end on the previous session.")
    return moves

# Fictional observations, revealed only after each decision. No Dec 22 price.
OPENINGS = {
    "2026-12-16": {"A": 400, "B": 500, "C": 200, "D": 250, "sector": 800, "market": 1000},
    "2026-12-17": {"A": 404, "B": 500, "C": 202, "D": 253, "sector": 802, "market": 1006},
    "2026-12-18": {"A": 396, "B": 505, "C": 201, "D": 255, "sector": 804, "market": 1004},
    "2026-12-21": {"A": 395, "B": 507, "C": 204, "D": 250, "sector": 803, "market": 1008},
}


def opening_observations() -> dict[tuple[date, str, str], Opening]:
    """Synthetic opening prices and maximum available quantities for the reveal."""
    capacity = {
        ("2026-12-17", "B", "BSE"): 12,
        ("2026-12-17", "B", "NSE"): 0,
        ("2026-12-21", "D", "BSE"): 0,
    }
    return {
        (date.fromisoformat(day), code, venue): Opening(
            session_cutoff_ist(day, "09:16"), Decimal(price), capacity.get((day, code, venue), 100)
        )
        for day, prices in OPENINGS.items()
        for code, price in prices.items() if code in {"A", "B", "C", "D"}
        for venue in ("NSE", "BSE")
    }


def _facts() -> tuple[Fact, ...]:
    def report(
        stock: Security | None, document: str, kind: FactKind, text: str,
        clock: str = "08:30", revision: int = 1, source: str = "Issuer",
    ) -> Fact:
        when = session_cutoff_ist(SESSIONS[0], clock)
        return Fact(stock.issuer if stock else "GLOBAL", document, revision, kind, text,
                    source, when, when, when, settled_at=when if kind == "case" else None)

    return (
        report(A, "F-A", "filing", "Passenger growth improved; fuel contracts remain unhedged.", source="NSE"),
        report(A, "F-A", "filing", "Passenger growth improved; fuel contracts remain unhedged.", source="BSE"),
        report(A, "F-A", "filing", "Correction: part of the fuel bill is hedged.", "09:04", 2),
        report(A, "O-A", "ownership", "Promoter stake unchanged at the last disclosure."),
        report(B, "F-B", "filing", "Fuel hedges cover part of next quarter's costs.", source="BSE"),
        report(B, "O-B", "ownership", "Fund ownership rose last quarter, not evidence of buying today."),
        report(B, "R-B", "challenge", "A weaker rupee could still raise unhedged lease costs."),
        report(B, "K-B", "case", "In an earlier fuel shock, hedging only partly offset the rise.", source="Casebook"),
        report(C, "F-C", "filing", "Bookings recovered but ticket discounts reduced margins."),
        report(C, "O-C", "ownership", "The latest disclosed institutional share fell slightly."),
        report(C, "R-C", "challenge", "Capacity expansion could help if demand holds.", "09:00"),
        report(D, "F-D", "filing", "Required release: occupancy rose; demand remains seasonal.", "09:04"),
        report(E, "F-E", "filing", "Cargo expansion remains on hold."),
        report(F, "F-F", "filing", "The freight business depends on imported fuel."),
        report(None, "M-OIL", "macro", "Higher fuel costs could pressure carriers without hedges.", source="Research"),
        report(None, "M-FX", "macro", "Foreign currency leases may amplify a weaker rupee.", source="Research"),
    )


def market_day(session: str) -> MarketDay:
    if session not in SESSIONS:
        raise ValidationError(f"No fictional session for {session}. Choose one of {', '.join(SESSIONS)}.")
    index = CALENDAR.index(session)
    prior = CALENDAR[index - 1]
    observed = session_cutoff_ist(prior, "15:30")
    listings = (
        Listing(A, "NSE", 120, observed), Listing(A, "BSE", 80, observed),
        Listing(B, "NSE", 60, observed), Listing(B, "BSE", 95, observed),
        Listing(C, "NSE", 80, observed), Listing(D, "BSE", 65, observed),
        Listing(E, "NSE", 90, observed, suspended=True),
        Listing(F, "BSE", 100, session_cutoff_ist("2026-12-15", "15:30")),
    )
    history = _read_moves(files("agentic_trading_lab").joinpath("fictional_moves.csv").read_text(encoding="utf-8"))
    for n in range(1, index):
        end = CALENDAR[n]
        start_prices, end_prices = OPENINGS[CALENDAR[n - 1]], OPENINGS[end]
        for key in _SERIES:
            change = Decimal(NOTIONAL_INR) * (end_prices[key] - start_prices[key]) / start_prices[key]
            history.append(Move(key, date.fromisoformat(end), session_cutoff_ist(end, "09:16"),
                                change.quantize(PAISE, ROUND_HALF_UP)))
    return MarketDay(
        date.fromisoformat(session), date.fromisoformat(prior), date.fromisoformat(CALENDAR[index + 1]),
        listings, _facts(), tuple(history),
    )


def verify_receipt(saved: object) -> Decision:
    """Reconstruct from the versioned fixture; never trust a supplied ranking or trade."""
    if not isinstance(saved, dict) or not isinstance(saved.get("decision"), dict):
        raise ValidationError("Expected a fictional scan-market decision receipt.")
    record = saved["decision"]
    sessions = {session_cutoff_ist(day, "09:00").isoformat(): day for day in SESSIONS}
    session = sessions.get(str(record.get("cutoff")))
    policy_data = market_json(record.get("policy"))
    policy = next((p for p in PORTFOLIOS.values() if market_json(asdict(p)) == policy_data), None)
    if session is None or policy is None or not isinstance(record.get("market"), str):
        raise ValidationError("Receipt does not match a supported session, market and portfolio.")
    decision = scan_market(market_day(session), record["market"], policy)
    if market_json(saved) != market_json({"decision": asdict(decision)}):
        raise ValidationError("Receipt differs from the frozen scan. Check the inputs and application version.")
    return decision


def review_times(snapshot: MarketDay) -> dict[str, datetime]:
    following = snapshot.next_session.isoformat()
    return {
        "first": session_cutoff_ist(snapshot.session.isoformat(), "09:16"),
        "hold": session_cutoff_ist(following, "09:00"),
        "next": session_cutoff_ist(following, "09:16"),
    }


def render_workbench(session: str, market: str, portfolio: str) -> str:
    """Bundle Python results, not a second implementation of the rules in JavaScript."""
    examples = []
    observations = opening_observations()
    for day in SESSIONS:
        snapshot = market_day(day)
        times = review_times(snapshot).values()
        for scope in ("BOTH", "NSE", "BSE"):
            for name, policy in PORTFOLIOS.items():
                decision = scan_market(snapshot, scope, policy)
                examples.append({
                    "session": day, "market": scope, "portfolio": name,
                    "decision": asdict(decision),
                    "reviews": [asdict(review_decision(decision, observations, t)) for t in times],
                })
    data = market_json({"examples": examples, "initial": [session, market, portfolio]})
    template = files("agentic_trading_lab").joinpath("market_view.html").read_text(encoding="utf-8")
    return template.replace("<!--MARKET_DATA-->", data.replace("<", "\\u003c"))
