"""Deterministic, paper-only INR round-trip simulator and fixture parser."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
import re

from .models import LedgerEvent, PaperTradeInput, RunRequest, RunResult

PAISE = Decimal("0.01")


class ValidationError(ValueError):
    """Raised when trade or run inputs fail deterministic checks."""


class InsufficientCashError(ValidationError):
    """Raised when settled cash cannot cover the entry outlay plus charges."""


class IdempotencyConflictError(RuntimeError):
    """Raised when a run_id or economic event key collides with different data."""


class ReconciliationError(RuntimeError):
    """Raised if simulated cash flows fail independent reconciliation."""


@dataclass(frozen=True)
class HoldingBasis:
    shares: int
    total_inr: Decimal
    applied_splits: tuple[tuple[str, int], ...] = ()

    @property
    def per_share_inr(self) -> Decimal:
        return self.total_inr / self.shares

    def apply_split(self, event_id: str, factor: int) -> "HoldingBasis":
        if not event_id or type(factor) is not int or factor < 2 or self.shares <= 0:
            raise ValidationError("A resolved split on a held position is required.")
        previous = dict(self.applied_splits).get(event_id)
        if previous is not None:
            if previous != factor:
                raise IdempotencyConflictError("Split factor changed after application.")
            return self
        return HoldingBasis(self.shares * factor, self.total_inr, (*self.applied_splits, (event_id, factor)))


def _q2(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Opening:
    known_at: datetime
    price: Decimal
    capacity: int
    comparable: bool = True


@dataclass(frozen=True)
class PaperStep:
    at: datetime
    action: str
    quantity: int
    price: Decimal | None
    charges: Decimal
    shares: int
    cash: Decimal


@dataclass(frozen=True)
class WindowResult:
    net_inr: Decimal
    double_cost_net_inr: Decimal
    observed_drawdown_inr: Decimal


def closed_window_result(initial_cash: Decimal, steps: tuple[PaperStep, ...]) -> WindowResult | None:
    """Measure only completed fictional paths, with drawdown at observed fills."""
    if not steps or steps[-1].shares:
        return None
    peak = initial_cash
    drawdown = charges = Decimal(0)
    for step in steps:
        charges += step.charges
        if step.price is not None:
            equity = step.cash + step.shares * step.price
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
    net = steps[-1].cash - initial_cash
    return WindowResult(net, net - charges, drawdown)


def _validate_opening(quote: Opening) -> None:
    if (not quote.price.is_finite() or quote.price <= 0
            or type(quote.capacity) is not int or quote.capacity < 0):
        raise ValidationError("Opening requires a positive price and non-negative whole capacity.")


def _buy(cash: Decimal, notional: Decimal, costs: Decimal, entry: Opening) -> PaperStep:
    wanted = int(notional // entry.price)
    shares = min(wanted, entry.capacity)
    if not shares or not entry.comparable or entry.price * shares + costs > cash:
        return PaperStep(entry.known_at, "NO FILL", 0, None, Decimal(0), 0, cash)
    fee = _q2(costs / 2)
    action = "PARTIAL BUY" if shares < wanted else "BUY"
    return PaperStep(entry.known_at, action, shares, entry.price, fee, shares,
                     _q2(cash - shares * entry.price - fee))


def _sell(cash: Decimal, shares: int, fee_due: Decimal, quote: Opening) -> PaperStep:
    sell = min(shares, quote.capacity) if quote.comparable else 0
    fee = fee_due if sell else Decimal(0)
    remaining = shares - sell
    action = "EXIT" if not remaining else ("PARTIAL EXIT" if sell else "EXIT BLOCKED")
    return PaperStep(quote.known_at, action, sell, quote.price if sell else None,
                     fee, remaining, _q2(cash + sell * quote.price - fee))


def simulate_opening_window(
    *, cash: Decimal, notional: Decimal, costs: Decimal,
    entry: Opening | None, hold_at: datetime, exit_quote: Opening | None, as_of: datetime,
) -> tuple[PaperStep, ...]:
    """Replay a single fictional intent using only observations already revealed.

    The unused entry quantity expires. The exit may leave an open position.
    This calculation never submits a ledger run.
    """
    if cash < 0 or notional <= 0 or costs < 0:
        raise ValidationError("Invalid virtual cash, notional or cost.")
    if entry is None or entry.known_at > as_of:
        return ()
    if exit_quote is not None and exit_quote.known_at > as_of:
        exit_quote = None
    if entry.known_at >= hold_at or (exit_quote and exit_quote.known_at <= hold_at):
        raise ValidationError("Opening observations are out of sequence.")
    for quote in (entry, exit_quote):
        if quote:
            _validate_opening(quote)
    buy = _buy(cash, notional, costs, entry)
    if not buy.shares or as_of < hold_at:
        return (buy,)
    steps = [buy, PaperStep(hold_at, "HOLD", 0, None, Decimal(0), buy.shares, buy.cash)]
    if exit_quote is not None:
        steps.append(_sell(buy.cash, buy.shares, costs - buy.charges, exit_quote))
    return tuple(steps)


@dataclass(frozen=True)
class Balance:
    cash: Decimal
    unsettled: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)
    code: str | None = None
    venue: str | None = None
    shares: int = 0
    exit_fee: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if (not self.cash >= self.unsettled >= 0 or self.fees < 0 or self.exit_fee < 0
                or self.shares < 0 or bool(self.code) != bool(self.shares)
                or bool(self.venue) != bool(self.shares) or (not self.shares and self.exit_fee)):
            raise ReconciliationError("Inconsistent fictional portfolio balance.")


@dataclass(frozen=True)
class EntryIntent:
    code: str
    venue: str
    notional: Decimal
    costs: Decimal


@dataclass(frozen=True)
class PortfolioFill:
    code: str
    venue: str
    step: PaperStep


def _reconcile_portfolio(start: Balance, end: Balance, fills: list[PortfolioFill]) -> None:
    cash, fees, proceeds = start.cash, start.fees, Decimal(0)
    positions = {(start.code, start.venue): start.shares} if start.shares else {}
    for event in fills:
        fill = event.step
        key = (event.code, event.venue)
        if fill.quantity:
            if fill.price is None:
                raise ReconciliationError("Missing fill price.")
            selling = fill.action in ("EXIT", "PARTIAL EXIT")
            change = -fill.quantity if selling else fill.quantity
            positions[key] = positions.get(key, 0) + change
            if not positions[key]:
                del positions[key]
            delta = _q2(-change * fill.price - fill.charges)
            cash += delta
            fees += fill.charges
            if selling:
                proceeds += delta
        if cash != fill.cash or fill.shares != positions.get(key, 0):
            raise ReconciliationError("Cash or shares do not match the simulated fill.")
    held = {(end.code, end.venue): end.shares} if end.shares else {}
    if (cash, fees, proceeds, positions) != (end.cash, end.fees, end.unsettled, held):
        raise ReconciliationError("Portfolio closing state does not reconcile.")


def simulate_portfolio_open(
    balance: Balance, intent: EntryIntent | None, quotes: dict[tuple[str, str], Opening],
    cutoff: datetime, as_of: datetime,
) -> tuple[Balance, list[PortfolioFill], Decimal | None]:
    """Exit the old holding first. Today's net sale proceeds settle at the next cutoff."""
    if cutoff.date() != as_of.date() or as_of <= cutoff or balance.unsettled:
        raise ValidationError("An opening requires a settled start and a later time on the same day.")
    start = balance
    budget = balance.cash
    if intent and (intent.code == balance.code or intent.notional <= 0 or intent.costs < 0
                   or intent.notional + intent.costs > budget):
        raise ValidationError("Entry must be different and fully funded at the cutoff.")
    fills: list[PortfolioFill] = []
    mark = None

    def observed(code: str, venue: str) -> Opening | None:
        quote = quotes.get((code, venue))
        if quote is None or quote.known_at > as_of:
            return None
        if quote.known_at <= cutoff:
            raise ValidationError("Opening must follow the portfolio cutoff.")
        _validate_opening(quote)
        return quote

    if balance.code and balance.venue:
        code, venue = balance.code, balance.venue
        quote = observed(code, venue)
        if quote is None:
            return balance, [], None
        sell = _sell(budget, balance.shares, balance.exit_fee, quote)
        fills.append(PortfolioFill(code, venue, sell))
        balance = Balance(
            sell.cash, sell.cash - budget, balance.fees + sell.charges,
            code if sell.shares else None, venue if sell.shares else None, sell.shares,
            balance.exit_fee - sell.charges,
        )
        if sell.shares and quote.comparable:
            mark = quote.price

    if intent and not balance.shares:
        quote = observed(intent.code, intent.venue)
        if quote is not None:
            buy = _buy(budget, intent.notional, intent.costs, quote)
            buy = replace(buy, cash=buy.cash + balance.unsettled)
            fills.append(PortfolioFill(intent.code, intent.venue, buy))
            if buy.shares:
                mark = buy.price
                balance = Balance(
                    buy.cash, balance.unsettled, balance.fees + buy.charges,
                    intent.code, intent.venue, buy.shares, intent.costs - buy.charges,
                )
    _reconcile_portfolio(start, balance, fills)
    equity = balance.cash if not balance.shares else (
        _q2(balance.cash + balance.shares * mark) if mark is not None else None
    )
    return balance, fills, equity


def validate_run_request(request: RunRequest) -> None:
    if not request.run_id or not request.run_id.strip():
        raise ValidationError("run_id must be non-empty.")
    trade = request.trade
    for field_name in ("book", "session", "instrument", "cutoff_ist", "mode", "experiment_version"):
        value = getattr(trade, field_name)
        if not value or not str(value).strip():
            raise ValidationError(f"{field_name} must be non-empty.")
    if trade.quantity <= 0 or isinstance(trade.quantity, bool):
        raise ValidationError("quantity must be a positive whole number of shares.")
    if trade.starting_cash < Decimal("0"):
        raise ValidationError("starting_cash cannot be negative.")
    if trade.buy_fill <= Decimal("0") or trade.sell_fill <= Decimal("0"):
        raise ValidationError("buy_fill and sell_fill must be positive INR prices.")
    if trade.entry_charges < Decimal("0") or trade.exit_charges < Decimal("0"):
        raise ValidationError("entry_charges and exit_charges cannot be negative.")


def simulate_round_trip(request: RunRequest) -> RunResult:
    """Compute cash, shares, P&L, break-even price, and ledger events.

    Strictly paper-only and deterministic: no network calls, no LLMs, no broker orders.
    """
    validate_run_request(request)
    trade = request.trade

    starting_cash = _q2(trade.starting_cash)
    buy_fill = _q2(trade.buy_fill)
    sell_fill = _q2(trade.sell_fill)
    entry_charges = _q2(trade.entry_charges)
    exit_charges = _q2(trade.exit_charges)
    qty = trade.quantity

    buy_notional = _q2(buy_fill * qty)
    entry_cost_total = _q2(buy_notional + entry_charges)
    if entry_cost_total > starting_cash:
        raise InsufficientCashError(
            f"Starting cash INR {starting_cash} is below entry outlay INR {entry_cost_total}."
        )

    cash_after_entry = _q2(starting_cash - entry_cost_total)
    shares_after_entry = qty

    sell_notional = _q2(sell_fill * qty)
    exit_proceeds_net = _q2(sell_notional - exit_charges)
    cash_after_exit = _q2(cash_after_entry + exit_proceeds_net)
    shares_after_exit = 0

    gross_pnl = _q2(sell_notional - buy_notional)
    total_charges = _q2(entry_charges + exit_charges)
    net_pnl = _q2(gross_pnl - total_charges)
    break_even_exit = _q2(buy_fill + (total_charges / Decimal(qty)))

    cash_change = _q2(cash_after_exit - starting_cash)
    if cash_change != net_pnl or shares_after_exit != 0:
        raise ReconciliationError(
            f"Reconciliation failed: cash_change={cash_change}, net_pnl={net_pnl}, "
            f"shares_after_exit={shares_after_exit}"
        )

    events = (
        LedgerEvent(
            run_id=request.run_id,
            book=trade.book,
            session=trade.session,
            instrument=trade.instrument,
            decision="ROUND_TRIP_EXAMPLE",
            fill_sequence=1,
            side="BUY",
            quantity=qty,
            price=buy_fill,
            charges=entry_charges,
            cash_delta=_q2(-entry_cost_total),
            cash_after=cash_after_entry,
            shares_after=shares_after_entry,
        ),
        LedgerEvent(
            run_id=request.run_id,
            book=trade.book,
            session=trade.session,
            instrument=trade.instrument,
            decision="ROUND_TRIP_EXAMPLE",
            fill_sequence=2,
            side="SELL",
            quantity=qty,
            price=sell_fill,
            charges=exit_charges,
            cash_delta=exit_proceeds_net,
            cash_after=cash_after_exit,
            shares_after=shares_after_exit,
        ),
    )

    return RunResult(
        run_id=request.run_id,
        input_hash=request.input_hash(),
        status="SETTLED",
        book=trade.book,
        session=trade.session,
        instrument=trade.instrument,
        cutoff_ist=trade.cutoff_ist,
        mode=trade.mode,
        experiment_version=trade.experiment_version,
        starting_cash=starting_cash,
        cash_after_entry=cash_after_entry,
        shares_after_entry=shares_after_entry,
        cash_after_exit=cash_after_exit,
        shares_after_exit=shares_after_exit,
        entry_cost_total=entry_cost_total,
        exit_proceeds_net=exit_proceeds_net,
        gross_pnl=gross_pnl,
        total_charges=total_charges,
        net_pnl=net_pnl,
        break_even_exit=break_even_exit,
        reconciled=True,
        events=events,
        idempotent_replay=False,
        paper_only=True,
        live_orders_enabled=False,
        snapshot_hash=request.snapshot_hash,
    )


def _extract_number(value_cell: str) -> Decimal:
    cleaned = value_cell.replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    if not match:
        raise ValidationError(f"Could not parse numeric value from {value_cell!r}")
    return Decimal(match.group(0))


def parse_example_markdown(path: Path) -> PaperTradeInput:
    """Parse inputs directly from the Markdown table in vault/Example.md."""
    text = path.read_text(encoding="utf-8")
    values: dict[str, Decimal] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        parts = [cell.strip() for cell in line.strip("|").split("|")]
        if len(parts) != 2 or parts[0] in ("Input", "---"):
            continue
        values[parts[0].lower()] = _extract_number(parts[1])

    required = {
        "starting cash": "starting_cash",
        "quantity": "quantity",
        "buy fill": "buy_fill",
        "sell fill": "sell_fill",
        "total entry charges": "entry_charges",
        "total exit charges": "exit_charges",
    }
    missing = [key for key in required if key not in values]
    if missing:
        raise ValidationError(f"Missing rows in {path}: {', '.join(missing)}")

    qty_decimal = values["quantity"]
    if qty_decimal != qty_decimal.to_integral_value():
        raise ValidationError("Quantity in Example.md must be a whole number.")

    return PaperTradeInput(
        book="paper-exercise",
        session="2026-12-17",
        instrument="EXAMPLE_EQ",
        starting_cash=values["starting cash"],
        quantity=int(qty_decimal),
        buy_fill=values["buy fill"],
        sell_fill=values["sell fill"],
        entry_charges=values["total entry charges"],
        exit_charges=values["total exit charges"],
        cutoff_ist="09:00",
        mode="exercise",
        experiment_version="milestone-1-fixture",
    )


def load_example_fixture(example_path: Path | None = None) -> PaperTradeInput:
    """Load vault/Example.md when available, otherwise use its exact known values."""
    candidate = example_path or Path("vault/Example.md")
    if candidate.exists():
        return parse_example_markdown(candidate)
    return PaperTradeInput(
        book="paper-exercise",
        session="2026-12-17",
        instrument="EXAMPLE_EQ",
        starting_cash=Decimal("100000"),
        quantity=10,
        buy_fill=Decimal("500"),
        sell_fill=Decimal("502"),
        entry_charges=Decimal("12"),
        exit_charges=Decimal("12"),
    )
