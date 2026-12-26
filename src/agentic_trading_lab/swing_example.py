"""Fictional swing book used by the CLI. Shares and prices are made up."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from .swing_book import DailyBar, SwingBookService
from .swing_storage import SwingEventStore
from .trade_plan import RiskPolicy, TradePlan

# symbol: (entry limit, stop loss, target)
_PLANS = {
    "TARGETCO": ("500", "480", "540"),
    "STOPCO": ("200", "190", "225"),
    "GAPCO": ("800", "760", "880"),
    "NOFILLCO": ("100", "95", "115"),
}

# session: {symbol: (open, high, low, close)}
_SESSIONS = {
    date(2026, 1, 6): {
        "TARGETCO": ("503", "508", "498", "506"),
        "STOPCO": ("199", "202", "197", "198"),
        "GAPCO": ("798", "806", "790", "795"),
        "NOFILLCO": ("104", "106", "102", "105"),
    },
    date(2026, 1, 7): {
        "TARGETCO": ("510", "528", "507", "525"),
        "STOPCO": ("197", "198", "188", "189"),
        "GAPCO": ("740", "750", "730", "735"),
        "NOFILLCO": ("106", "109", "105", "108"),
    },
    date(2026, 1, 8): {
        "TARGETCO": ("530", "545", "527", "542"),
        "NOFILLCO": ("109", "112", "108", "111"),
    },
}


def run_swing_example(store: SwingEventStore, book: str) -> dict[str, object]:
    service = SwingBookService(store)
    service.open_book(book, Decimal("100000"), RiskPolicy())
    for symbol, (entry, stop, target) in _PLANS.items():
        service.submit_plan(book, TradePlan(
            plan_id=f"example-{symbol}",
            exchange="NSE",
            symbol=symbol,
            decided_on=date(2026, 1, 5),
            entry_valid_until=date(2026, 1, 8),
            exit_by=date(2026, 1, 30),
            entry_limit=Decimal(entry),
            stop_loss=Decimal(stop),
            target=Decimal(target),
            reason="Fictional example.",
        ))
    for session, prices in _SESSIONS.items():
        service.process_session(book, session, {
            f"NSE:{symbol}": DailyBar(*map(Decimal, values), volume=100000)
            for symbol, values in prices.items()
        })
    state = service.state(book)
    return {
        "backend": store.backend_name,
        "book": book,
        "events": [
            {"sequence": event.sequence, "type": event.event_type, **event.payload}
            for event in service.events(book)
        ],
        "final_cash": str(state.cash),
        "closed_net_pnl": str(state.closed_net_pnl),
        "open_positions": sorted(state.positions),
        "halted": state.halted,
    }
