"""Paper swing book: entries, stops, targets and a running balance on daily prices.

Paper only. Daily bars hide the order of prices inside a day, so every unclear
case is settled against the trade:

* a limit fills at the open, or once price trades *through* it; a touch is no fill;
* when one bar reaches both the stop and the target, the stop is used;
* a price gap below the stop sells at the open, not at the stop price;
* on the entry day a target counts only if the order filled at the open.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields, replace
from datetime import date
from decimal import Decimal
from hashlib import sha256
import json
from typing import Mapping

from .simulator import IdempotencyConflictError, ValidationError
from .swing_storage import SwingEvent, SwingEventStore
from .trade_plan import ZERO, RiskPolicy, TradePlan, money, parse_price, size_plan


class BookNotFoundError(LookupError):
    """Raised when a request names a book that was never opened."""


@dataclass(frozen=True)
class DailyBar:
    """One session's prices. Zero volume means no trading, so nothing can fill."""

    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    def __post_init__(self) -> None:
        for name in ("open", "high", "low", "close"):
            object.__setattr__(self, name, parse_price(name, getattr(self, name)))
        if type(self.volume) is not int or self.volume < 0:
            raise ValidationError("volume must be a whole number of at least zero.")
        if not self.low <= min(self.open, self.close) <= max(self.open, self.close) <= self.high:
            raise ValidationError("A bar needs low <= open and close <= high.")

    def to_dict(self) -> dict[str, str]:
        return {item.name: str(getattr(self, item.name)) for item in fields(self)}


@dataclass(frozen=True)
class PendingOrder:
    plan: TradePlan
    quantity: int


@dataclass(frozen=True)
class Position:
    plan: TradePlan
    quantity: int
    entry_price: Decimal
    entry_charges: Decimal
    last_close: Decimal


@dataclass
class BookState:
    """Current book, rebuilt only from saved events."""

    policy: RiskPolicy
    starting_cash: Decimal
    cash: Decimal
    peak_equity: Decimal
    halted: bool = False
    last_session: date | None = None
    sequence: int = 0
    orders: dict[str, PendingOrder] = field(default_factory=dict)
    positions: dict[str, Position] = field(default_factory=dict)
    closed_net_pnl: Decimal = ZERO

    @property
    def equity(self) -> Decimal:
        """Cash plus shares at their last close, before any selling charges."""
        return self.cash + sum(
            (p.last_close * p.quantity for p in self.positions.values()), ZERO
        )

    @property
    def cash_available(self) -> Decimal:
        """Cash not already promised to waiting orders."""
        return self.cash - sum(
            (self.policy.entry_cost(o.plan, o.quantity) for o in self.orders.values()), ZERO
        )

    def apply(self, event: SwingEvent) -> None:
        data = event.payload
        if event.event_type == "PLAN_ACCEPTED":
            plan = TradePlan.from_dict(data["plan"])
            self.orders[plan.instrument] = PendingOrder(plan, int(data["quantity"]))
        elif event.event_type == "ENTRY_FILLED":
            order = self.orders.pop(data["instrument"])
            price = Decimal(data["price"])
            self.positions[data["instrument"]] = Position(
                order.plan, order.quantity, price, Decimal(data["charges"]), price
            )
            self.cash = Decimal(data["cash_after"])
        elif event.event_type == "EXIT_FILLED":
            del self.positions[data["instrument"]]
            self.cash = Decimal(data["cash_after"])
            self.closed_net_pnl += Decimal(data["net_pnl"])
        elif event.event_type == "ORDER_CANCELLED":
            del self.orders[data["instrument"]]
        elif event.event_type == "SESSION_CLOSED":
            self.last_session = date.fromisoformat(data["session"])
            for instrument, close in data["closes"].items():
                self.positions[instrument] = replace(
                    self.positions[instrument], last_close=Decimal(close)
                )
            self.peak_equity = Decimal(data["peak_equity"])
            self.halted = bool(data["halted"])
        elif event.event_type != "PLAN_REJECTED":
            raise ValueError(f"Unknown swing event type {event.event_type!r}.")
        self.sequence = event.sequence


def _rebuild(events: list[SwingEvent]) -> BookState:
    opening = events[0].payload
    cash = Decimal(opening["starting_cash"])
    state = BookState(RiskPolicy.from_dict(opening["policy"]), cash, cash, cash, sequence=1)
    for event in events[1:]:
        state.apply(event)
    return state


def _entry_price(plan: TradePlan, bar: DailyBar) -> Decimal | None:
    if bar.open <= plan.entry_limit:
        return bar.open
    return plan.entry_limit if bar.low < plan.entry_limit else None


def _exit_fill(
    plan: TradePlan, bar: DailyBar, session: date, policy: RiskPolicy, *, after_open: bool
) -> tuple[Decimal, str] | None:
    """Return the sale price and reason. `after_open` marks a mid-session entry."""
    if not after_open:
        if bar.open <= plan.stop_loss:
            return policy.slipped(bar.open), "STOP_GAP" if bar.open < plan.stop_loss else "STOP"
        if bar.open >= plan.target:
            return bar.open, "TARGET"
    if bar.low <= plan.stop_loss:
        return policy.slipped(plan.stop_loss), "STOP"
    if not after_open and bar.high > plan.target:
        return plan.target, "TARGET"
    if session >= plan.exit_by:
        return policy.slipped(bar.close), "TIME"
    return None


class SwingBookService:
    """Runs one paper book at a time. No AI, no network and no live orders."""

    def __init__(self, store: SwingEventStore) -> None:
        self._store = store

    def _load(self, book: str) -> list[SwingEvent]:
        events = self._store.load(book)
        if not events:
            raise BookNotFoundError(f"Book {book!r} has not been opened.")
        return events

    def state(self, book: str) -> BookState:
        return _rebuild(self._load(book))

    def events(self, book: str) -> list[SwingEvent]:
        return self._load(book)

    def open_book(self, book: str, starting_cash: object, policy: RiskPolicy) -> BookState:
        if not isinstance(book, str) or not book.strip():
            raise ValidationError("book must be non-empty text.")
        payload = {
            "starting_cash": str(parse_price("starting_cash", starting_cash)),
            "policy": policy.to_dict(),
        }
        existing = self._store.load(book)
        if existing:
            if existing[0].payload != payload:
                raise IdempotencyConflictError(
                    f"Book {book!r} is already open with different cash or limits."
                )
            return _rebuild(existing)
        opening = SwingEvent(1, "BOOK_OPENED", "open", payload)
        self._store.append(book, [opening])
        return _rebuild([opening])

    def submit_plan(self, book: str, plan: TradePlan) -> SwingEvent:
        """Check a plan and save the answer. The same plan always gets the same answer."""
        events = self._load(book)
        key = f"plan:{plan.plan_id}"
        for event in events:
            if event.event_key == key:
                if event.payload["plan"] != plan.to_dict():
                    raise IdempotencyConflictError(
                        f"plan_id {plan.plan_id!r} was already used for a different plan."
                    )
                return event

        state = _rebuild(events)
        rejection = self._book_rejection(state, plan)
        payload: dict[str, object] = {"plan": plan.to_dict()}
        if rejection is None:
            decision = size_plan(
                plan, state.policy, equity=state.equity, cash_available=state.cash_available
            )
            rejection = decision.rejection
            if decision.accepted:
                payload["quantity"] = decision.quantity
                payload["planned_loss"] = str(decision.planned_loss)
        if rejection is not None:
            payload["rejection"] = rejection
        event = SwingEvent(
            state.sequence + 1,
            "PLAN_REJECTED" if rejection else "PLAN_ACCEPTED",
            key,
            payload,
        )
        self._store.append(book, [event])
        return event

    @staticmethod
    def _book_rejection(state: BookState, plan: TradePlan) -> str | None:
        if state.halted:
            return "The book is halted because it reached its largest allowed fall."
        if state.last_session is not None and plan.decided_on < state.last_session:
            return "The plan was decided before the latest processed session."
        if plan.instrument in state.positions or plan.instrument in state.orders:
            return "This share already has an open position or waiting order."
        if len(state.positions) + len(state.orders) >= state.policy.max_open_trades:
            return "The book already has the largest allowed number of open trades."
        return None

    def process_session(
        self, book: str, session: date, bars: Mapping[str, DailyBar]
    ) -> list[SwingEvent]:
        """Settle one finished session. Bars are keyed like `NSE:SYMBOL`.

        Every open position and eligible order needs a bar. For a suspended share,
        pass its previous close with zero volume.
        """
        events = self._load(book)
        digest = sha256(
            json.dumps({k: b.to_dict() for k, b in bars.items()}, sort_keys=True).encode()
        ).hexdigest()
        prefix = f"session:{session.isoformat()}:"
        saved = [event for event in events if event.event_key.startswith(prefix)]
        if saved:
            if saved[-1].payload["bars_sha256"] != digest:
                raise IdempotencyConflictError(
                    f"Session {session} was already processed with different prices."
                )
            return saved

        state = _rebuild(events)
        if state.last_session is not None and session <= state.last_session:
            raise ValidationError(f"Session {session} is not after {state.last_session}.")
        eligible = {k: o for k, o in state.orders.items() if o.plan.decided_on < session}
        tradable = {k for k, o in eligible.items() if session <= o.plan.entry_valid_until}
        missing = sorted((state.positions.keys() | tradable) - bars.keys())
        if missing:
            raise ValidationError(f"Missing prices for {', '.join(missing)}; nothing was saved.")

        new: list[SwingEvent] = []

        def record(event_type: str, suffix: str, payload: dict[str, object]) -> None:
            event = SwingEvent(
                state.sequence + 1, event_type, prefix + suffix,
                {"session": session.isoformat(), **payload},
            )
            state.apply(event)
            new.append(event)

        def try_exit(instrument: str, *, after_open: bool) -> None:
            position = state.positions[instrument]
            fill = _exit_fill(
                position.plan, bars[instrument], session, state.policy, after_open=after_open
            )
            if fill is None:
                return
            price, reason = fill
            proceeds = price * position.quantity
            charges = state.policy.charges(proceeds)
            cost = position.entry_price * position.quantity + position.entry_charges
            record("EXIT_FILLED", f"exit:{instrument}", {
                "plan_id": position.plan.plan_id,
                "instrument": instrument,
                "reason": reason,
                "quantity": position.quantity,
                "price": str(price),
                "charges": str(charges),
                "net_pnl": str(money(proceeds - charges - cost)),
                "cash_after": str(money(state.cash + proceeds - charges)),
            })

        for instrument in sorted(state.positions):
            if bars[instrument].volume:
                try_exit(instrument, after_open=False)

        for instrument in sorted(eligible):
            order = eligible[instrument]
            bar = bars.get(instrument)
            if instrument in tradable and bar.volume:
                price = _entry_price(order.plan, bar)
                if price is not None:
                    notional = price * order.quantity
                    charges = state.policy.charges(notional)
                    record("ENTRY_FILLED", f"entry:{instrument}", {
                        "plan_id": order.plan.plan_id,
                        "instrument": instrument,
                        "quantity": order.quantity,
                        "price": str(price),
                        "charges": str(charges),
                        "cash_after": str(money(state.cash - notional - charges)),
                    })
                    try_exit(instrument, after_open=bar.open > order.plan.entry_limit)
                    continue
            if session >= order.plan.entry_valid_until:
                self._cancel(record, order, "EXPIRED")

        closes = {k: str(bars[k].close) for k in sorted(state.positions)}
        equity = state.cash + sum(
            (bars[k].close * p.quantity for k, p in state.positions.items()), ZERO
        )
        peak = max(state.peak_equity, equity)
        halted = state.halted or equity <= peak * (1 - state.policy.max_drawdown)
        if halted:
            for instrument in sorted(state.orders):
                self._cancel(record, state.orders[instrument], "BOOK_HALTED")
        record("SESSION_CLOSED", "close", {
            "bars_sha256": digest,
            "closes": closes,
            "cash": str(state.cash),
            "equity": str(equity),
            "peak_equity": str(peak),
            "halted": halted,
        })
        self._store.append(book, new)
        return new

    @staticmethod
    def _cancel(record, order: PendingOrder, reason: str) -> None:
        instrument = order.plan.instrument
        record("ORDER_CANCELLED", f"cancel:{instrument}", {
            "plan_id": order.plan.plan_id, "instrument": instrument, "reason": reason,
        })
