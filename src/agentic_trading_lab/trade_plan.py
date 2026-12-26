"""Swing trade plans and the fixed risk check that sizes or rejects them.

A plan carries prices, dates and a reason. It never carries a share count or a
risk limit: those come from this module and the book's saved policy.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, InvalidOperation

from .simulator import ValidationError, _q2 as money

PAISE = Decimal("0.01")
ZERO = Decimal("0")
EXCHANGES = ("NSE", "BSE")


def parse_decimal(name: str, value: object) -> Decimal:
    """Accept Decimal, int or numeric text. Binary floats are refused as inexact."""
    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise ValidationError(f"{name} must be a decimal number written as text.")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValidationError(f"{name} is not a number: {value!r}.") from exc
    if not number.is_finite():
        raise ValidationError(f"{name} must be a finite number.")
    return number


def parse_price(name: str, value: object) -> Decimal:
    number = parse_decimal(name, value)
    if number <= ZERO:
        raise ValidationError(f"{name} must be above zero.")
    if number != money(number):
        raise ValidationError(f"{name} must not be finer than one paisa.")
    return money(number)


def parse_date(name: str, value: object) -> date:
    if not isinstance(value, str):
        raise ValidationError(f"{name} must be a YYYY-MM-DD date.")
    try:
        parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(f"{name} must be a YYYY-MM-DD date.") from exc
    if parsed.isoformat() != value:
        raise ValidationError(f"{name} must be a YYYY-MM-DD date.")
    return parsed


def _parse_fields(cls, data: object) -> dict[str, object]:
    """Require exactly the dataclass fields, so extra input is never ignored."""
    if not isinstance(data, dict):
        raise ValidationError(f"{cls.__name__} must be an object.")
    expected = {item.name for item in fields(cls)}
    missing, unknown = expected - data.keys(), data.keys() - expected
    if missing:
        raise ValidationError(f"Missing fields: {', '.join(sorted(missing))}.")
    if unknown:
        raise ValidationError(f"Unknown fields: {', '.join(sorted(map(str, unknown)))}.")
    return dict(data)


@dataclass(frozen=True)
class TradePlan:
    """One long-only swing idea. Orders become eligible after `decided_on`."""

    plan_id: str
    exchange: str
    symbol: str
    decided_on: date
    entry_valid_until: date
    exit_by: date
    entry_limit: Decimal
    stop_loss: Decimal
    target: Decimal
    reason: str

    def __post_init__(self) -> None:
        for name in ("plan_id", "symbol", "reason"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValidationError(f"{name} must be non-empty text.")
        if self.exchange not in EXCHANGES:
            raise ValidationError("exchange must be NSE or BSE.")
        for name in ("entry_limit", "stop_loss", "target"):
            object.__setattr__(self, name, parse_price(name, getattr(self, name)))
        if not self.stop_loss < self.entry_limit < self.target:
            raise ValidationError("A long plan needs stop_loss < entry_limit < target.")
        if not self.decided_on < self.entry_valid_until < self.exit_by:
            raise ValidationError("Dates must satisfy decided_on < entry_valid_until < exit_by.")

    @property
    def instrument(self) -> str:
        return f"{self.exchange}:{self.symbol}"

    @classmethod
    def from_dict(cls, data: object) -> TradePlan:
        values = _parse_fields(cls, data)
        for name in ("decided_on", "entry_valid_until", "exit_by"):
            values[name] = parse_date(name, values[name])
        return cls(**values)

    def to_dict(self) -> dict[str, str]:
        return {item.name: str(getattr(self, item.name)) for item in fields(self)}


@dataclass(frozen=True)
class RiskPolicy:
    """Limits and cost assumptions saved when a book opens and never edited.

    The defaults are starting guesses, not tested values. Charges are a simple
    placeholder until dated brokerage and tax rates are added.
    """

    risk_per_trade: Decimal = Decimal("0.01")
    max_position: Decimal = Decimal("0.25")
    max_drawdown: Decimal = Decimal("0.10")
    max_open_trades: int = 5
    charge_rate: Decimal = Decimal("0.0015")
    charge_fixed: Decimal = Decimal("20")
    exit_slippage: Decimal = Decimal("0.001")

    def __post_init__(self) -> None:
        for name in ("risk_per_trade", "max_position", "max_drawdown"):
            value = parse_decimal(name, getattr(self, name))
            if not ZERO < value <= 1:
                raise ValidationError(f"{name} must be above 0 and at most 1.")
            object.__setattr__(self, name, value)
        for name in ("charge_rate", "exit_slippage"):
            value = parse_decimal(name, getattr(self, name))
            if not ZERO <= value < 1:
                raise ValidationError(f"{name} must be at least 0 and below 1.")
            object.__setattr__(self, name, value)
        fixed = parse_decimal("charge_fixed", self.charge_fixed)
        if fixed < ZERO:
            raise ValidationError("charge_fixed cannot be negative.")
        object.__setattr__(self, "charge_fixed", fixed)
        if type(self.max_open_trades) is not int or self.max_open_trades < 1:
            raise ValidationError("max_open_trades must be a whole number above zero.")

    @classmethod
    def from_dict(cls, data: object) -> RiskPolicy:
        return cls(**_parse_fields(cls, data))

    def to_dict(self) -> dict[str, object]:
        values = {item.name: str(getattr(self, item.name)) for item in fields(self)}
        return {**values, "max_open_trades": self.max_open_trades}

    def charges(self, notional: Decimal) -> Decimal:
        """Charges for one leg, rounded up so costs are never understated."""
        return (notional * self.charge_rate + self.charge_fixed).quantize(PAISE, ROUND_CEILING)

    def slipped(self, price: Decimal) -> Decimal:
        """Sale price after slippage, for exits that cannot wait for a limit."""
        return max(PAISE, (price * (1 - self.exit_slippage)).quantize(PAISE, ROUND_FLOOR))

    def entry_cost(self, plan: TradePlan, quantity: int) -> Decimal:
        notional = plan.entry_limit * quantity
        return notional + self.charges(notional)

    def planned_loss(self, plan: TradePlan, quantity: int) -> Decimal:
        """Loss if the stop fills at its slipped price. A price gap can lose more."""
        proceeds = self.slipped(plan.stop_loss) * quantity
        return self.entry_cost(plan, quantity) - proceeds + self.charges(proceeds)


@dataclass(frozen=True)
class RiskDecision:
    quantity: int
    planned_loss: Decimal
    rejection: str | None = None

    @property
    def accepted(self) -> bool:
        return self.rejection is None


def size_plan(
    plan: TradePlan, policy: RiskPolicy, *, equity: Decimal, cash_available: Decimal
) -> RiskDecision:
    """Return the largest whole share count inside every limit, or a rejection."""
    risk_budget = equity * policy.risk_per_trade
    position_cap = equity * policy.max_position

    def fits(quantity: int) -> bool:
        return (
            policy.planned_loss(plan, quantity) <= risk_budget
            and plan.entry_limit * quantity <= position_cap
            and policy.entry_cost(plan, quantity) <= cash_available
        )

    # Every measure rises with quantity, so a binary search finds the limit.
    low, high = 0, max(0, int(position_cap / plan.entry_limit))
    while low < high:
        middle = (low + high + 1) // 2
        if fits(middle):
            low = middle
        else:
            high = middle - 1
    if low == 0:
        return RiskDecision(0, ZERO, "Not even one share fits the risk, position and cash limits.")
    gain = plan.target * low
    if gain - policy.charges(gain) <= policy.entry_cost(plan, low):
        return RiskDecision(0, ZERO, "The target does not cover the charges.")
    return RiskDecision(low, policy.planned_loss(plan, low))
