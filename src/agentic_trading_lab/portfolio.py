"""Append-only, single-position fictional books, separate from the D1 ledger."""

from collections.abc import Callable
from dataclasses import asdict, replace
from decimal import Decimal
import json

import psycopg
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from .fictional_market import CALENDAR, PORTFOLIOS, SESSIONS, opening_observations
from .market import Decision, market_json
from .pre_decision import PlanReview
from .retrieval import session_cutoff_ist
from .simulator import (
    Balance, EntryIntent, IdempotencyConflictError, ReconciliationError, simulate_portfolio_open,
)


# The final date is exit-only. It has no opening observation in this fixture.
CLOCK = tuple(session_cutoff_ist(day, time) for day in CALENDAR[1:] for time in ("09:00", "09:16"))
_BALANCE = TypeAdapter(Balance)
_INTENT = TypeAdapter(EntryIntent)
Research = Callable[[str], PlanReview]
Score = Callable[[str, str], str | None]


def plan_entry(balance: Balance, decision: Decision) -> tuple[EntryIntent | None, str]:
    if not decision.selected:
        return None, "No candidate passed the research limits"
    if decision.selected == balance.code:
        return None, "No same-session repurchase of the held stock"
    choices = [r for r in decision.ranked if r.action == "CONSIDER"]
    if len(choices) != 1 or choices[0].candidate.security.code != decision.selected:
        raise ReconciliationError("The selected security must match the only considered candidate.")
    row = choices[0]
    candidate = row.candidate
    if not candidate.chosen_venue or candidate.security.cost_inr is None:
        raise ReconciliationError("Selected security lacks a venue or cost estimate.")
    if (row.reasons or candidate.security.issuer in decision.policy.capped_issuers
            or row.forecast.expected_net_inr <= decision.policy.buffer_inr):
        raise ReconciliationError("The selected security violates its frozen entry controls.")
    intent = EntryIntent(decision.selected, candidate.chosen_venue,
                         Decimal(decision.policy.notional_inr), Decimal(candidate.security.cost_inr))
    if intent.notional + intent.costs > balance.cash - balance.unsettled:
        return None, "Insufficient settled cash before the open"
    return intent, f"Consider {intent.code} on {intent.venue} only if flat"


def _advance(
    step: int, history: list[dict], balance: Balance, research: Research, score: Score | None,
    *, tradable: frozenset[tuple[str, str]] | None = None,
) -> dict:
    at = CLOCK[step]
    session = at.date().isoformat()
    if step % 2 == 0:
        balance = replace(balance, unsettled=Decimal(0))
        intent = decision_id = None
        audit = None
        reason = "Exit only; end of the fictional calendar"
        if session in SESSIONS:
            result = research(session)
            audit = result.audit
            if result.decision is None:
                reason = f"No new entry: {audit['reason']}"
            else:
                decision_id = result.decision.decision_id
                intent, reason = plan_entry(balance, result.decision)
                audit = {**audit, "stages": [*audit["stages"], "portfolio"]}
        if balance.shares:
            reason = f"Exit {balance.code} first. {reason}"
        return {
            **asdict(balance), "step": step, "as_of": at, "decision_id": decision_id,
            "intent": asdict(intent) if intent else None, "status": reason, "fills": [],
            "equity": None if balance.shares else balance.cash, "pre_decision": audit,
        }

    plan = history[-1]
    intent = _INTENT.validate_python(plan["intent"]) if plan["intent"] else None
    quotes = {(code, venue): q for (day, code, venue), q in opening_observations().items()
              if day == at.date() and (tradable is None or (code, venue) in tradable)}
    after, fills, equity = simulate_portfolio_open(balance, intent, quotes, CLOCK[step - 1], at)
    actions = [f"{f.code}: {f.step.action}" for f in fills]
    if balance.shares and not fills:
        actions.append(f"{balance.code}: no opening price; still held")
    if intent and not any(f.code == intent.code for f in fills):
        actions.append("Entry cancelled: still holding shares" if after.shares else "No entry price")

    # Forecast scoring is linked for review only; never add the independent window's cash.
    run_id = None
    if score is not None and step >= 3 and history[step - 3]["decision_id"] is not None:
        prior = history[step - 3]
        run_id = score(CLOCK[step - 3].date().isoformat(), prior["decision_id"])
    return {
        **asdict(after), "step": step, "as_of": at, "decision_id": plan["decision_id"],
        "status": "; ".join(actions) or "No entry", "fills": [asdict(f) for f in fills],
        "equity": equity, "prior_forecast_run_id": run_id,
    }


def portfolio_book(
    dsn: str, market: str, portfolio: str, step: int | None, research: Research, score: Score,
) -> dict:
    """Serialize each book. Only an explicit next step may append; retries return their saved prefix."""
    initial = Balance(Decimal(PORTFOLIOS[portfolio].cash_inr))
    with psycopg.connect(dsn) as conn:
        if step is not None:
            conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))", (market, portfolio))
        rows = conn.execute(
            """SELECT step, snapshot FROM research.portfolio_steps
               WHERE market = %s AND portfolio = %s ORDER BY step""", (market, portfolio),
        ).fetchall()
        if any(i != number or snapshot["step"] != i for i, (number, snapshot) in enumerate(rows)):
            raise ReconciliationError("Portfolio history contains a gap.")
        history = [snapshot for _, snapshot in rows]
        if step is not None:
            if step > len(history) or not 0 <= step < len(CLOCK):
                raise IdempotencyConflictError("Advance one portfolio checkpoint at a time.")
            if step < len(history):
                history = history[:step + 1]
            else:
                balance = _BALANCE.validate_python(history[-1]) if history else initial
                snapshot = _advance(step, history, balance, research, score)
                snapshot = json.loads(market_json(snapshot))
                conn.execute(
                    """INSERT INTO research.portfolio_steps
                       (market, portfolio, step, as_of, decision_id, snapshot)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (market, portfolio, step, CLOCK[step], snapshot["decision_id"], Jsonb(snapshot)),
                )
                history.append(snapshot)
    return {
        "market": market, "portfolio": portfolio, "starting_cash": str(initial.cash),
        "history": history, "next_at": CLOCK[len(history)].isoformat() if len(history) < len(CLOCK) else None,
    }
