"""Pure multi_position_v1 paper simulator. All prices, rates and limits are fictional.

The next session's cutoff settles the preceding open's net proceeds. A qualifying
leader is held, a displaced qualifier is halved, and other holdings are due out.
Only a new, pre-funded intent can add a security; unused quantity expires.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import TYPE_CHECKING

from .fictional_market import CALENDAR
from .market import NOTIONAL_INR, SINGLE_NAME_LIMIT, Decision, Ranking
from .simulator import Opening, ReconciliationError, ValidationError, _q2, _validate_opening

if TYPE_CHECKING:
    from .exposure_graph import DatedExposureGraph


INITIAL_CASH = Decimal(100_000)
NOTIONAL = Decimal(NOTIONAL_INR)
CASH_BUFFER = Decimal(1_000)
ISSUER_CAP = Decimal(15_000)
SECTOR_CAP = Decimal(25_000)
FACTOR_CAP = Decimal(18_000)
DEFAULT_FACTOR_CAPS: dict[str, Decimal] = {
    "oil": FACTOR_CAP,
    "usdinr": FACTOR_CAP,
    "rates": FACTOR_CAP,
}
DAILY_LOSS = Decimal(2_000)
DRAWDOWN = Decimal(3_000)
MAX_IMPACT = Decimal("0.002")


@dataclass(frozen=True)
class Schedule:
    """Delivery rates per million INR of turnover, except GST (%) and DP (INR)."""

    version: str
    start: str
    until: str  # exclusive
    venue: str
    side: str
    stt: int
    exchange: int
    sebi: int
    stamp: int
    brokerage: int
    gst_percent: int
    dp_inr: int
    product: str = "equity_delivery"
    gst_basis: str = "rounded exchange + SEBI + brokerage + DP"
    rounding: str = "per execution, half-up: STT to INR, other charges to paise"


SCHEDULES = tuple(
    Schedule(version, start, until, venue, side, stt, exchange + (10 if venue == "BSE" else 0),
             sebi, stamp if side == "BUY" else 0, brokerage, 18, dp if side == "SELL" else 0)
    for version, start, until, stt, exchange, sebi, stamp, brokerage, dp in (
        ("fictional-1", "2026-12-17", "2026-12-21", 1000, 30, 1, 150, 500, 12),
        ("fictional-2", "2026-12-21", "2026-12-23", 1100, 35, 2, 160, 600, 13),
    )
    for venue in ("NSE", "BSE") for side in ("BUY", "SELL")
)


def _schedule(day: str, venue: str, side: str) -> Schedule | None:
    matches = [s for s in SCHEDULES if s.start <= day < s.until and s.venue == venue
               and s.product == "equity_delivery" and s.side == side]
    if len(matches) != 1:
        return None
    schedule = matches[0]
    rates = (schedule.stt, schedule.exchange, schedule.sebi, schedule.stamp, schedule.brokerage,
             schedule.gst_percent, schedule.dp_inr)
    return schedule if all(type(rate) is int and rate >= 0 for rate in rates) else None


@dataclass(frozen=True)
class Assessment:
    stt: Decimal
    exchange: Decimal
    sebi: Decimal
    stamp: Decimal
    brokerage: Decimal
    dp: Decimal
    gst_base: Decimal
    gst: Decimal

    @property
    def total(self) -> Decimal:
        return self.stt + self.exchange + self.sebi + self.stamp + self.brokerage + self.dp + self.gst


from .rust_accel import assess_charges as _assess_charges_accel


def _assess(schedule: Schedule, turnover: Decimal, debit_dp: bool = False) -> Assessment:
    """Per positive execution, half-up to INR for STT, paise for other components."""
    stt, exchange, sebi, stamp, brokerage, dp, gst_base, gst = _assess_charges_accel(
        turnover,
        schedule.stt,
        schedule.exchange,
        schedule.sebi,
        schedule.stamp,
        schedule.brokerage,
        schedule.gst_percent,
        schedule.dp_inr,
        debit_dp,
    )
    return Assessment(stt, exchange, sebi, stamp, brokerage, dp, gst_base, gst)


@dataclass(frozen=True)
class Position:
    code: str  # Stable fictional ISIN equivalent across venues.
    venue: str
    issuer: str
    sector: str
    shares: int
    basis_inr: Decimal
    mark: Decimal | None
    due: int = 0

    @property
    def key(self) -> tuple[str, str]:
        return self.code, self.venue


@dataclass(frozen=True)
class Review:
    code: str
    venue: str
    action: str
    quantity: int
    reason: str
    schedule: Schedule | None


@dataclass(frozen=True)
class Reservation:
    code: str
    venue: str
    issuer: str
    sector: str
    rank: int
    notional: Decimal
    reserved_inr: Decimal
    schedule: Schedule


@dataclass(frozen=True)
class Fill:
    code: str
    venue: str
    action: str
    quantity: int
    price: Decimal
    reference_price: Decimal
    turnover: Decimal
    slippage: Decimal
    charges: Decimal
    assessment: Assessment
    schedule_version: str


@dataclass(frozen=True)
class Balance:
    cash: Decimal = INITIAL_CASH
    unsettled: Decimal = Decimal(0)
    fees: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        if not 0 <= self.unsettled <= self.cash or self.fees < 0:
            raise ReconciliationError("Invalid settled cash or fees.")

    @property
    def available(self) -> Decimal:
        return self.cash - self.unsettled - CASH_BUFFER

    def apply(self, fill: Fill) -> Balance:
        sale = "EXIT" in fill.action
        net = (fill.turnover if sale else -fill.turnover) - fill.charges
        unsettled = self.unsettled + (max(net, 0) if sale else 0)
        return Balance(self.cash + net, unsettled, self.fees + fill.charges)


def _reconcile(
    start: Balance, before: list[Position], end: Balance, after: list[Position], fills: list[Fill],
) -> None:
    cash, fees, unsettled = start.cash, start.fees, start.unsettled
    shares = {p.key: p.shares for p in before}
    for f in fills:
        change = f.quantity if "BUY" in f.action else -f.quantity
        key = (f.code, f.venue)
        shares[key] = shares.get(key, 0) + change
        net = -change * f.price - f.assessment.total
        cash += net
        fees += f.assessment.total
        unsettled += max(net, 0)
    if ((cash, fees, unsettled) != (end.cash, end.fees, end.unsettled)
            or {k: v for k, v in shares.items() if v} != {p.key: p.shares for p in after}):
        raise ReconciliationError("Multi-position cash, fees or shares differ from executions.")


@dataclass(frozen=True)
class Risk:
    equity: Decimal | None
    peak_equity: Decimal
    daily_loss: Decimal | None
    drawdown: Decimal | None

    @property
    def blocks(self) -> list[str]:
        if self.equity is None:
            return ["Missing holding mark"]
        reasons = []
        if self.daily_loss is not None and self.daily_loss >= DAILY_LOSS:
            reasons.append("Daily loss limit")
        if self.drawdown is not None and self.drawdown >= DRAWDOWN:
            reasons.append("Drawdown limit")
        return reasons


def _risk(cash: Decimal, positions: list[Position], start: Decimal | None, peak: Decimal) -> Risk:
    equity = cash
    for p in positions:
        if p.mark is None:
            return Risk(None, peak, None, None)
        equity += p.shares * p.mark
    equity = _q2(equity)
    peak = max(peak, equity)
    return Risk(equity, peak, max(start - equity, Decimal(0)) if start is not None else None, peak - equity)


def _cap(
    exposure: list[tuple[str, str, str, Decimal]],
    code: str,
    issuer: str,
    sector: str,
    amount: Decimal,
    *,
    exposure_graph: DatedExposureGraph | None = None,
    factor_caps: Mapping[str, Decimal] | None = None,
) -> str | None:
    if amount + sum(value for _, iss_name, _, value in exposure if iss_name == issuer) > ISSUER_CAP:
        return "Issuer cap"
    if amount + sum(value for _, _, sec_name, value in exposure if sec_name == sector) > SECTOR_CAP:
        return "Sector cap"
    if exposure_graph is not None:
        caps = factor_caps if factor_caps is not None else DEFAULT_FACTOR_CAPS
        for factor_name, limit_inr in caps.items():
            cand_sens = Decimal(str(round(exposure_graph.factor_sensitivity(factor_name, code), 6)))
            if cand_sens == 0:
                continue
            same_dir_existing = Decimal(0)
            for held_code, _, _, held_val in exposure:
                held_sens = Decimal(str(round(exposure_graph.factor_sensitivity(factor_name, held_code), 6)))
                if held_sens * cand_sens > 0:
                    same_dir_existing += abs(held_sens) * held_val
            if abs(cand_sens) * amount + same_dir_existing > limit_inr:
                return f"Joint factor cap ({factor_name})"
    return None


def _qualifies(row: Ranking, decision: Decision) -> bool:
    security = row.candidate.security
    selected = row.action == "CONSIDER" and security.code == decision.selected and not row.reasons
    displaced = row.action == "SKIP" and row.reasons == (SINGLE_NAME_LIMIT,)
    return bool(decision.selected and (selected or displaced) and row.candidate.chosen_venue
                and security.cost_inr is not None and security.cost_inr >= 0
                and security.issuer not in decision.policy.capped_issuers
                and row.forecast.expected_net_inr > decision.policy.buffer_inr)


def _plan(
    day: str,
    balance: Balance,
    positions: list[Position],
    decision: Decision | None,
    blocks: list[str],
    *,
    exposure_graph: DatedExposureGraph | None = None,
    factor_caps: Mapping[str, Decimal] | None = None,
) -> tuple[list[Review], list[Reservation], list[str]]:
    ranked = []
    if decision and not blocks:
        ranked = sorted((r for r in decision.ranked if _qualifies(r, decision)),
                        key=lambda r: (r.rank, r.candidate.security.code))
    qualified = {r.candidate.security.code: r.action for r in ranked}
    reviews, reservations, messages = [], [], []
    exposure: list[tuple[str, str, str, Decimal]] = []
    # Mandatory exit review executes first and remains completely independent of entry/factor caps.
    for p in positions:
        action = qualified.get(p.code)
        if action == "CONSIDER":
            wanted, reason = 0, "Qualifying leader"
        elif action == "SKIP":
            wanted, reason = (p.shares + 1) // 2, "Displaced qualifier"
        else:
            wanted, reason = p.shares, "Blocked or no longer eligible"
        if p.due > wanted:
            reason = "Outstanding sale"
        quantity = max(p.due, wanted)
        verdict = "EXIT" if quantity == p.shares else "REDUCE" if quantity else "HOLD"
        schedule = _schedule(day, p.venue, "SELL") if quantity else None
        if quantity and schedule is None:
            blocks.append(f"{p.code}: unresolved sell schedule")
        reviews.append(Review(p.code, p.venue, verdict, quantity, reason, schedule))
        messages.append(f"{p.code}: {verdict}")
        if p.mark is not None and (p.shares - quantity) > 0:
            exposure.append((p.code, p.issuer, p.sector, (p.shares - quantity) * p.mark))

    available = balance.available
    held = {p.code for p in positions}
    for row in ranked:
        security = row.candidate.security
        venue = row.candidate.chosen_venue
        if blocks or security.code in held or not venue or security.cost_inr is None:
            continue
        schedule = _schedule(day, venue, "BUY")
        if schedule is None:
            messages.append(f"{security.code}: unresolved buy schedule")
            continue
        reserve = NOTIONAL + max(Decimal(security.cost_inr), _assess(schedule, NOTIONAL).total)
        reason = _cap(
            exposure, security.code, security.issuer, security.industry, NOTIONAL,
            exposure_graph=exposure_graph, factor_caps=factor_caps,
        )
        if reserve > available:
            reason = "Insufficient settled cash including fees and buffer"
        if reason:
            messages.append(f"{security.code}: {reason}")
            continue
        reservations.append(Reservation(security.code, venue, security.issuer, security.industry,
                                        row.rank, NOTIONAL, reserve, schedule))
        exposure.append((security.code, security.issuer, security.industry, NOTIONAL))
        available -= reserve
        held.add(security.code)
        messages.append(f"{security.code}: reserved")
    return reviews, reservations, messages


def _price(quote: Opening, volume: int, buy: bool) -> Decimal:
    impact = MAX_IMPACT * volume / quote.capacity
    return _q2(quote.price * (1 + impact if buy else 1 - impact))


def _fill(
    code: str, schedule: Schedule, action: str, quantity: int, price: Decimal,
    reference: Decimal, debit_dp: bool = False,
) -> Fill:
    turnover = quantity * price
    assessment = _assess(schedule, turnover, debit_dp)
    return Fill(code, schedule.venue, action, quantity, price, reference, turnover,
                _q2(abs(price - reference) * quantity), assessment.total, assessment, schedule.version)


def _open(
    plan: dict, cutoff: datetime, at: datetime, balance: Balance, positions: list[Position],
    quotes: dict[tuple[str, str], Opening],
    *,
    exposure_graph: DatedExposureGraph | None = None,
    factor_caps: Mapping[str, Decimal] | None = None,
) -> tuple[Balance, list[Position], list[Fill], list[str], Risk]:
    def observed(key: tuple[str, str]) -> Opening | None:
        quote = quotes.get(key)
        if not quote or not cutoff < quote.known_at <= at or not quote.comparable:
            return None
        _validate_opening(quote)
        if _q2(quote.price * (1 - MAX_IMPACT)) <= 0:
            raise ValidationError("Opening below executable paise precision.")
        return quote

    start = Decimal(plan["equity"]) if plan["equity"] is not None else None
    peak = Decimal(plan["peak_equity"])
    survivors, fills, messages = [], [], []
    debited = set()
    reviews = {(r["code"], r["venue"]): r for r in plan["reviews"]}
    for p in positions:
        review = reviews[p.key]
        quote = observed(p.key)
        wanted = review["quantity"]
        sold = 0
        if wanted and quote and quote.capacity and review["schedule"]:
            schedule = Schedule(**review["schedule"])
            # Two bid depths. The second half of observed volume pays more impact.
            quantity = min(wanted, quote.capacity)
            first = min(quantity, (quote.capacity + 1) // 2)
            for size in (first, quantity - first):
                if not size:
                    continue
                sold += size
                action = "EXIT" if sold == p.shares else "PARTIAL EXIT"
                fill = _fill(p.code, schedule, action, size, _price(quote, sold, False),
                             quote.price, p.code not in debited)
                balance = balance.apply(fill)
                debited.add(p.code)
                fills.append(fill)
        if sold < wanted:
            messages.append(f"{p.code}: {wanted - sold} unsold")
        if sold < p.shares:
            remaining = p.shares - sold
            survivors.append(replace(p, shares=remaining, due=wanted - sold,
                                     basis_inr=_q2(p.basis_inr * remaining / p.shares),
                                     mark=quote.price if quote else None))

    risk = _risk(balance.cash, survivors, start, peak)
    if risk.blocks:
        return balance, survivors, fills, messages, risk
    exposure: list[tuple[str, str, str, Decimal]] = [
        (p.code, p.issuer, p.sector, p.shares * p.mark) for p in survivors if p.mark is not None
    ]
    for intent in plan["reservations"]:
        code, venue = intent["code"], intent["venue"]
        quote = observed((code, venue))
        if not quote or not quote.capacity:
            messages.append(f"{code}: no executable opening")
            continue
        notional = Decimal(intent["notional"])
        wanted = int(notional // quote.price)
        quantity = min(quote.capacity, wanted)
        if quantity:
            quantity = min(quantity, int(notional // _price(quote, quantity, True)))
        if not quantity:
            messages.append(f"{code}: no affordable shares")
            continue
        price = _price(quote, quantity, True)
        fill = _fill(code, Schedule(**intent["schedule"]), "BUY" if quantity == wanted else "PARTIAL BUY",
                     quantity, price, quote.price)
        cost = fill.turnover + fill.charges
        issuer, sector = intent["issuer"], intent["sector"]
        reason = _cap(
            exposure, code, issuer, sector, fill.turnover,
            exposure_graph=exposure_graph, factor_caps=factor_caps,
        )
        if cost > min(Decimal(intent["reserved_inr"]), balance.available):
            reason = "Insufficient reserved or settled cash"
        if reason:
            messages.append(f"{code}: {reason}")
            continue
        bought = Position(code, venue, issuer, sector, quantity, cost, quote.price)
        projected = _risk(balance.cash - cost, [*survivors, bought], start, risk.peak_equity)
        if projected.blocks:
            messages.append(f"{code}: {', '.join(projected.blocks)}")
            continue
        risk = projected
        balance = balance.apply(fill)
        survivors.append(bought)
        exposure.append((code, issuer, sector, fill.turnover))
        fills.append(fill)
        if quantity < wanted:
            messages.append(f"{code}: {wanted - quantity} unfilled")
    return balance, survivors, fills, messages, risk


def multi_step(
    *, step: int, at: datetime, previous: dict | None, decision: Decision | None,
    blocked_reason: str | None, quotes: dict[tuple[str, str], Opening],
    exposure_graph: DatedExposureGraph | None = None,
    factor_caps: Mapping[str, Decimal] | None = None,
) -> dict:
    """Freeze at even steps, then reveal only eligible quotes against that saved plan."""
    if (type(step) is not int or not 0 <= step <= 7 or (step == 0) != (previous is None) or at.utcoffset() is None
            or previous is not None and (previous.get("book_mode") != "multi_position_v1"
                                         or previous.get("step", step - 1) != step - 1)):
        raise ValidationError("Expected a fresh or consecutive multi-position checkpoint.")
    balance = Balance()
    positions, reviews, reservations, fills = [], [], [], []
    risk = Risk(INITIAL_CASH, INITIAL_CASH, Decimal(0), Decimal(0))
    cutoff = at
    if previous:
        cutoff = datetime.fromisoformat(previous["cutoff"])
        balance = Balance(*(Decimal(previous[k]) for k in ("cash", "unsettled", "fees")))
        positions = [Position(**{**row, "basis_inr": Decimal(row["basis_inr"]),
                                 "mark": Decimal(row["mark"]) if row["mark"] is not None else None})
                     for row in previous["positions"]]
        risk = Risk(*(Decimal(previous[k]) if previous[k] is not None else None
                      for k in ("equity", "peak_equity", "daily_loss", "drawdown")))
    if step % 2 == 0:
        day = at.date().isoformat()
        if ((previous and (at.date() <= cutoff.date() or day != previous["next_session"]))
                or (step < 6 and decision and decision.cutoff != at)):
            raise ValidationError("Expected a later session and matching cutoff.")
        cutoff = at
        next_session = (decision.next_session.isoformat() if step < 6 and decision
                        else next((d for d in CALENDAR if d > day), None))
        balance = replace(balance, unsettled=Decimal(0))
        blocks = risk.blocks
        if any(p.mark is None for p in positions):
            blocks.append("Missing holding mark")
        if step == 6:
            blocks.append("Exit only; end of the fictional calendar")
        elif blocked_reason or not decision:
            blocks.append(blocked_reason or "No entry decision")
        reviews, reservations, messages = _plan(
            day, balance, positions, decision, blocks,
            exposure_graph=exposure_graph, factor_caps=factor_caps,
        )
    else:
        if not previous or at.date() != cutoff.date() or at <= cutoff or step == 7 and previous["reservations"]:
            raise ValidationError("The opening must follow its cutoff on the same day.")
        next_session = previous["next_session"]
        start, before = balance, positions
        balance, positions, fills, messages, risk = _open(
            previous, cutoff, at, balance, positions, quotes,
            exposure_graph=exposure_graph, factor_caps=factor_caps,
        )
        _reconcile(start, before, balance, positions, fills)
        blocks = [*previous["blocks"], *risk.blocks]
        messages.extend(f"{f.code}: {f.action}" for f in fills)
    blocks = list(dict.fromkeys(blocks))
    return {
        "book_mode": "multi_position_v1", "cutoff": cutoff.isoformat(), "next_session": next_session,
        **asdict(balance), **asdict(risk),
        "positions": [asdict(p) for p in sorted(positions, key=lambda p: p.key)],
        "reviews": [asdict(r) for r in reviews], "reservations": [asdict(r) for r in reservations],
        "reserved_inr": sum((r.reserved_inr for r in reservations), Decimal(0)),
        "fills": [asdict(f) for f in fills], "blocks": blocks,
        "status": "; ".join([*blocks, *messages]) or "No entry",
    }
