"""Staged Order Management System (OMS): Hard Pre-Trade Risk, L2 Paper/Shadow & Live Broker OMS.

Enforces owner-locked capital/risk ceilings, SEBI <10 OPS throttling, static-IP verification,
dated Indian statutory charges (delivery & intraday), GTT/OCO brackets, 30s broker reconciliation,
and an emergency flatten-all kill switch.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
from psycopg.types.json import Jsonb

from .contextual_bandit import BanditDecision
from .market import market_digest, market_json
from .research_pool import Database, transaction
from .rust_accel import assess_charges as _assess_charges_accel
from .simulator import PAISE, ValidationError

ExecutionMode = Literal["fictional", "forward_paper", "shadow_live", "live_broker"]
OrderSide = Literal["BUY", "SELL"]
OrderType = Literal["LIMIT", "SL_M", "GTT_OCO", "MARKET_SQUARE_OFF"]
HorizonKind = Literal["intraday_15m", "swing_1_5d", "positional_5_20d"]
VenueCode = Literal["NSE", "BSE", "MCX"]
OrderStatus = Literal[
    "ACCEPTED",
    "PARTIAL",
    "COMPLETE",
    "CANCELLED",
    "REJECTED",
    "BLOCKED_RISK",
    "BLOCKED_COMPLIANCE",
]


def _q2(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class StatutoryChargeRate:
    """Rates per million INR of turnover, except gst_percent (%) and dp_inr (flat INR on delivery sell)."""

    product: Literal["equity_delivery", "equity_intraday", "commodity_futures"]
    venue: VenueCode
    side: OrderSide
    stt_per_million: int
    exchange_per_million: int
    sebi_per_million: int
    stamp_per_million: int
    brokerage_per_million: int
    gst_percent: int = 18
    dp_inr: int = 0


def indian_statutory_rate(
    *,
    venue: VenueCode,
    side: OrderSide,
    horizon: HorizonKind,
) -> StatutoryChargeRate:
    """Return Indian cash-equity (STT) & MCX commodity (CTT) statutory charge rates."""
    if venue == "MCX":
        return StatutoryChargeRate(
            product="commodity_futures",
            venue="MCX",
            side=side,
            stt_per_million=100 if side == "SELL" else 0,  # 0.01% MCX CTT on sell
            exchange_per_million=26,
            sebi_per_million=1,
            stamp_per_million=20 if side == "BUY" else 0,  # 0.002% stamp on buy
            brokerage_per_million=200,
            gst_percent=18,
            dp_inr=0,
        )
    is_intraday = horizon == "intraday_15m"
    exchange = 30 if venue == "NSE" else 38
    if is_intraday:
        return StatutoryChargeRate(
            product="equity_intraday",
            venue=venue,
            side=side,
            stt_per_million=250 if side == "SELL" else 0,  # 0.025% sell-side intraday STT
            exchange_per_million=exchange,
            sebi_per_million=1,
            stamp_per_million=30 if side == "BUY" else 0,  # 0.003% buy-side intraday stamp
            brokerage_per_million=300,  # 0.03% capped intraday brokerage estimate
            gst_percent=18,
            dp_inr=0,
        )
    return StatutoryChargeRate(
        product="equity_delivery",
        venue=venue,
        side=side,
        stt_per_million=1000,  # 0.1% buy & sell delivery STT
        exchange_per_million=exchange,
        sebi_per_million=1,
        stamp_per_million=150 if side == "BUY" else 0,  # 0.015% buy-side delivery stamp
        brokerage_per_million=0,  # zero/minimal delivery brokerage
        gst_percent=18,
        dp_inr=15 if side == "SELL" else 0,  # CDSL/NSDL DP debit on delivery sell
    )


def compute_indian_charges(
    *,
    turnover_inr: Decimal,
    venue: VenueCode,
    side: OrderSide,
    horizon: HorizonKind,
    debit_dp: bool = True,
) -> dict[str, Decimal]:
    """Compute exact statutory charge breakdown in INR using the Rust/Decimal core."""
    if turnover_inr <= Decimal("0"):
        zero = Decimal("0.00")
        return {
            "stt": zero,
            "exchange": zero,
            "sebi": zero,
            "stamp": zero,
            "brokerage": zero,
            "dp": zero,
            "gst_base": zero,
            "gst": zero,
            "total": zero,
        }
    rate = indian_statutory_rate(venue=venue, side=side, horizon=horizon)
    stt, exchange, sebi, stamp, brokerage, dp, gst_base, gst = _assess_charges_accel(
        _q2(turnover_inr),
        rate.stt_per_million,
        rate.exchange_per_million,
        rate.sebi_per_million,
        rate.stamp_per_million,
        rate.brokerage_per_million,
        rate.gst_percent,
        rate.dp_inr,
        bool(debit_dp and rate.dp_inr > 0),
    )
    total = _q2(stt + exchange + sebi + stamp + brokerage + dp + gst)
    return {
        "stt": _q2(stt),
        "exchange": _q2(exchange),
        "sebi": _q2(sebi),
        "stamp": _q2(stamp),
        "brokerage": _q2(brokerage),
        "dp": _q2(dp),
        "gst_base": _q2(gst_base),
        "gst": _q2(gst),
        "total": total,
    }


@dataclass(frozen=True)
class L2BookTop:
    """Real-time L2 quote snapshot for realistic paper/shadow execution and drift checks."""

    security_id: str
    venue: VenueCode
    ltp: Decimal
    bid: Decimal
    ask: Decimal
    bid_qty: int
    ask_qty: int
    observed_at: datetime
    total_buy_qty: int = 0
    total_sell_qty: int = 0
    upper_circuit: Decimal | None = None
    lower_circuit: Decimal | None = None

    def __post_init__(self) -> None:
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValidationError("L2BookTop.observed_at must be timezone-aware.")
        if self.ltp <= 0 or self.bid <= 0 or self.ask <= 0 or self.bid > self.ask:
            raise ValidationError("Invalid L2 bid/ask/ltp prices.")
        if self.bid_qty < 0 or self.ask_qty < 0:
            raise ValidationError("Negative L2 quantities are invalid.")


@dataclass(frozen=True)
class OrderIntent:
    """Actionable order emitted by Workflow 2 after net-of-cost & Critic synthesis."""

    client_order_id: str
    experiment_id: str
    book_id: str
    security_id: str
    venue: VenueCode
    issuer: str
    sector: str
    side: OrderSide
    order_type: OrderType
    horizon: HorizonKind
    quantity: int
    decision_ts: datetime
    limit_price: Decimal | None = None
    trigger_price: Decimal | None = None
    stop_loss_price: Decimal | None = None
    target_price: Decimal | None = None
    expected_net_inr: Decimal = Decimal("0.00")
    factor_exposures: Mapping[str, Decimal] = field(default_factory=dict)
    instrument_key: str = ""
    bandit_decision: BanditDecision | None = None

    def __post_init__(self) -> None:
        if self.decision_ts.tzinfo is None or self.decision_ts.utcoffset() is None:
            raise ValidationError("OrderIntent.decision_ts must be timezone-aware.")
        if self.quantity <= 0 or isinstance(self.quantity, bool):
            raise ValidationError("OrderIntent.quantity must be a positive integer.")


@dataclass(frozen=True)
class OwnerRiskCeilings:
    """Owner-locked capital and risk ceilings. Never mutable by LLM or RL challengers."""

    max_capital_inr: Decimal = Decimal("100000.00")
    cash_buffer_inr: Decimal = Decimal("1000.00")
    max_per_order_inr: Decimal = Decimal("15000.00")
    max_issuer_inr: Decimal = Decimal("15000.00")
    max_sector_inr: Decimal = Decimal("25000.00")
    factor_caps_inr: Mapping[str, Decimal] = field(
        default_factory=lambda: {
            "oil": Decimal("18000.00"),
            "usdinr": Decimal("18000.00"),
            "rates": Decimal("18000.00"),
        }
    )
    daily_loss_breaker_inr: Decimal = Decimal("2000.00")
    max_drawdown_inr: Decimal = Decimal("3000.00")
    max_quote_age_seconds: int = 30
    vix_position_scalar: Decimal = Decimal("1.00")


@dataclass(frozen=True)
class PortfolioRiskSnapshot:
    """Point-in-time portfolio risk & settlement state prior to order evaluation."""

    settled_cash_inr: Decimal
    unsettled_t1_cash_inr: Decimal
    realized_today_pnl_inr: Decimal
    peak_equity_inr: Decimal
    current_equity_inr: Decimal
    issuer_exposure_inr: Mapping[str, Decimal] = field(default_factory=dict)
    sector_exposure_inr: Mapping[str, Decimal] = field(default_factory=dict)
    factor_exposure_inr: Mapping[str, Decimal] = field(default_factory=dict)
    held_shares: Mapping[tuple[str, VenueCode], int] = field(default_factory=dict)
    held_cost_basis_inr: Mapping[tuple[str, VenueCode], Decimal] = field(default_factory=dict)
    position_issuers: Mapping[tuple[str, VenueCode], str] = field(default_factory=dict)
    position_sectors: Mapping[tuple[str, VenueCode], str] = field(default_factory=dict)
    position_factor_exposures: Mapping[tuple[str, VenueCode], Mapping[str, Decimal]] = field(default_factory=dict)
    dp_debited_today: frozenset[str] = field(default_factory=frozenset)
    kill_switch_active: bool = False
    protective_halt: bool = False


@dataclass(frozen=True)
class RiskDecision:
    allowed: bool
    reason: str
    estimated_outlay_inr: Decimal = Decimal("0.00")
    estimated_charges_inr: Decimal = Decimal("0.00")


class PreTradeHardRiskEngine:
    """Deterministic pre-trade risk gate. Mandatory protective exits bypass entry freezes."""

    def __init__(self, ceilings: OwnerRiskCeilings | None = None) -> None:
        self.ceilings = ceilings or OwnerRiskCeilings()

    def evaluate(
        self,
        intent: OrderIntent,
        quote: L2BookTop,
        portfolio: PortfolioRiskSnapshot,
    ) -> RiskDecision:
        if quote.observed_at > intent.decision_ts:
            return RiskDecision(False, "lookahead_quote_rejected")
        age_sec = (intent.decision_ts - quote.observed_at).total_seconds()
        if age_sec > self.ceilings.max_quote_age_seconds:
            return RiskDecision(False, f"stale_quote_{int(age_sec)}s")

        held_qty = portfolio.held_shares.get((intent.security_id, intent.venue), 0)
        if intent.side == "SELL":
            if held_qty <= 0:
                return RiskDecision(False, "no_long_position_to_sell")
            if intent.quantity > held_qty:
                return RiskDecision(False, "sell_quantity_exceeds_held_shares")
            ref_price = intent.limit_price or quote.bid
            turnover = _q2(ref_price * intent.quantity)
            charges = compute_indian_charges(
                turnover_inr=turnover,
                venue=intent.venue,
                side="SELL",
                horizon=intent.horizon,
                debit_dp=intent.security_id not in portfolio.dp_debited_today,
            )["total"]
            return RiskDecision(True, "protective_or_planned_exit_allowed", Decimal("0.00"), charges)

        # BUY path: enforce all kill-switches, circuit breakers, T+1 cash, and concentration caps
        if portfolio.kill_switch_active:
            return RiskDecision(False, "kill_switch_active")
        if portfolio.protective_halt:
            return RiskDecision(False, "protective_halt_active")
        if portfolio.realized_today_pnl_inr <= -self.ceilings.daily_loss_breaker_inr:
            return RiskDecision(False, "daily_loss_breaker_tripped")
        drawdown = portfolio.peak_equity_inr - portfolio.current_equity_inr
        if drawdown >= self.ceilings.max_drawdown_inr:
            return RiskDecision(False, "max_drawdown_breaker_tripped")
        if intent.expected_net_inr <= Decimal("0"):
            return RiskDecision(False, "non_positive_expected_net_edge")

        ref_price = intent.limit_price or quote.ask
        if quote.upper_circuit is not None and ref_price >= quote.upper_circuit:
            return RiskDecision(False, "locked_at_upper_circuit")

        turnover = _q2(ref_price * intent.quantity)
        charges = compute_indian_charges(
            turnover_inr=turnover,
            venue=intent.venue,
            side="BUY",
            horizon=intent.horizon,
            debit_dp=False,
        )["total"]
        total_outlay = _q2(turnover + charges)

        effective_order_cap = _q2(self.ceilings.max_per_order_inr * self.ceilings.vix_position_scalar)
        if turnover > effective_order_cap:
            return RiskDecision(False, "per_order_cap_exceeded", total_outlay, charges)

        spendable_settled_cash = portfolio.settled_cash_inr - self.ceilings.cash_buffer_inr
        if total_outlay > spendable_settled_cash:
            return RiskDecision(False, "insufficient_t1_settled_cash", total_outlay, charges)

        new_issuer = portfolio.issuer_exposure_inr.get(intent.issuer, Decimal("0")) + turnover
        if new_issuer > self.ceilings.max_issuer_inr:
            return RiskDecision(False, "issuer_cap_exceeded", total_outlay, charges)

        new_sector = portfolio.sector_exposure_inr.get(intent.sector, Decimal("0")) + turnover
        if new_sector > self.ceilings.max_sector_inr:
            return RiskDecision(False, "sector_cap_exceeded", total_outlay, charges)

        for factor, sensitivity in intent.factor_exposures.items():
            cap = self.ceilings.factor_caps_inr.get(factor)
            if cap is not None:
                projected = portfolio.factor_exposure_inr.get(factor, Decimal("0")) + _q2(
                    turnover * abs(sensitivity)
                )
                if projected > cap:
                    return RiskDecision(False, f"joint_factor_cap_exceeded:{factor}", total_outlay, charges)

        return RiskDecision(True, "risk_approved", total_outlay, charges)


class SlidingWindowOpsLimiter:
    """SEBI retail algorithmic trading < 10 orders/second sliding-window throttle."""

    def __init__(self, max_ops_per_second: int = 9) -> None:
        if not 1 <= max_ops_per_second < 10:
            raise ValidationError("SEBI retail OPS ceiling must be between 1 and 9 (< 10 OPS).")
        self.max_ops_per_second = max_ops_per_second
        self._timestamps: deque[datetime] = deque()

    def try_acquire(self, now: datetime) -> tuple[bool, int]:
        ts = now.astimezone(UTC)
        cutoff = ts - timedelta(seconds=1)
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) >= self.max_ops_per_second:
            return False, len(self._timestamps)
        self._timestamps.append(ts)
        return True, len(self._timestamps)


@dataclass(frozen=True)
class LiveGraduationGate:
    """Mandatory graduation and compliance state required before unlocking live_broker orders."""

    paper_graduation_passed: bool
    settled_paper_trades: int
    static_ip_verified: bool
    registered_static_ip: str = ""
    live_execution_authorized: bool = False
    min_required_trades: int = 30

    def verify(self) -> tuple[bool, str]:
        if not self.live_execution_authorized:
            return False, "missing_live_execution_authorization"
        if not self.paper_graduation_passed or self.settled_paper_trades < self.min_required_trades:
            return False, "paper_graduation_kpis_not_met"
        if not self.static_ip_verified or not self.registered_static_ip.strip():
            return False, "sebi_static_ip_unverified"
        return True, "live_broker_graduated"


@dataclass(frozen=True)
class OmsOrderEvent:
    oms_event_id: str
    experiment_id: str
    book_id: str
    client_order_id: str
    execution_mode: ExecutionMode
    security_id: str
    venue: VenueCode
    side: OrderSide
    order_type: OrderType
    horizon: HorizonKind
    quantity: int
    filled_quantity: int
    limit_price: Decimal | None
    trigger_price: Decimal | None
    average_fill_price: Decimal | None
    charges_inr: Decimal
    status: OrderStatus
    broker_order_id: str | None
    sebi_ops_count: int
    static_ip_verified: bool
    decision_ts: datetime
    reason: str
    protective_gtt_id: str | None = None
    stop_loss_price: Decimal | None = None
    target_price: Decimal | None = None
    bandit_decision: BanditDecision | None = None
    realized_pnl_delta_inr: Decimal | None = None

    def to_payload(self) -> dict[str, Any]:
        if self.realized_pnl_delta_inr is not None:
            payload_realized = str(self.realized_pnl_delta_inr)
        else:
            payload_realized = None
        return {
            "oms_event_id": self.oms_event_id,
            "client_order_id": self.client_order_id,
            "execution_mode": self.execution_mode,
            "security_id": self.security_id,
            "venue": self.venue,
            "side": self.side,
            "order_type": self.order_type,
            "horizon": self.horizon,
            "quantity": self.quantity,
            "filled_quantity": self.filled_quantity,
            "limit_price": str(self.limit_price) if self.limit_price is not None else None,
            "trigger_price": str(self.trigger_price) if self.trigger_price is not None else None,
            "average_fill_price": (
                str(self.average_fill_price) if self.average_fill_price is not None else None
            ),
            "charges_inr": str(self.charges_inr),
            "realized_pnl_delta_inr": payload_realized,
            "status": self.status,
            "broker_order_id": self.broker_order_id,
            "sebi_ops_count": self.sebi_ops_count,
            "static_ip_verified": self.static_ip_verified,
            "decision_ts": self.decision_ts.isoformat(),
            "reason": self.reason,
            "protective_gtt_id": self.protective_gtt_id,
            "stop_loss_price": str(self.stop_loss_price) if self.stop_loss_price is not None else None,
            "target_price": str(self.target_price) if self.target_price is not None else None,
            **({"linucb_v1": self.bandit_decision.model_dump(mode="json")} if self.bandit_decision else {}),
        }


def persist_oms_order_event(db: Database | str, event: OmsOrderEvent) -> None:
    """Append an immutable OMS order event row into research_v1.oms_orders."""
    with transaction(db) as conn:
        conn.execute(
            """
            INSERT INTO research_v1.oms_orders (
                oms_event_id, experiment_id, book_id, client_order_id, execution_mode,
                security_id, venue, side, order_type, horizon, quantity, filled_quantity,
                limit_price, trigger_price, average_fill_price, charges_inr, status,
                broker_order_id, sebi_ops_count, static_ip_verified, decision_ts, payload
            ) VALUES (
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
            )
            ON CONFLICT (oms_event_id) DO NOTHING
            """,
            (
                event.oms_event_id,
                event.experiment_id,
                event.book_id,
                event.client_order_id,
                event.execution_mode,
                event.security_id,
                event.venue,
                event.side,
                event.order_type,
                event.horizon,
                event.quantity,
                event.filled_quantity,
                event.limit_price,
                event.trigger_price,
                event.average_fill_price,
                event.charges_inr,
                event.status,
                event.broker_order_id,
                event.sebi_ops_count,
                event.static_ip_verified,
                event.decision_ts,
                Jsonb(event.to_payload()),
            ),
        )


class OrderExecutionPort(Protocol):
    """Unified execution port implemented by Paper/Shadow L2 and Live Broker OMS adapters."""

    mode: ExecutionMode

    def execute_order(
        self,
        intent: OrderIntent,
        quote: L2BookTop,
        *,
        debit_dp: bool = True,
    ) -> OmsOrderEvent: ...

    def cancel_all_and_flatten(
        self,
        *,
        experiment_id: str,
        book_id: str,
        held_positions: Mapping[tuple[str, VenueCode], int],
        quotes: Mapping[tuple[str, VenueCode], L2BookTop],
        now: datetime,
    ) -> list[OmsOrderEvent]: ...


class PaperL2ExecutionAdapter:
    """Simulates forward_paper and shadow_live orders against real-time L2 depth and slippage."""

    def __init__(self, mode: Literal["fictional", "forward_paper", "shadow_live"] = "forward_paper") -> None:
        self.mode: ExecutionMode = mode
        self.active_gtt_brackets: dict[str, dict[str, str]] = {}

    def execute_order(
        self,
        intent: OrderIntent,
        quote: L2BookTop,
        *,
        debit_dp: bool = True,
    ) -> OmsOrderEvent:
        available_depth = quote.ask_qty if intent.side == "BUY" else quote.bid_qty
        base_price = quote.ask if intent.side == "BUY" else quote.bid

        if intent.order_type == "LIMIT" and intent.limit_price is not None:
            marketable = (
                intent.limit_price >= quote.ask
                if intent.side == "BUY"
                else intent.limit_price <= quote.bid
            )
            if not marketable:
                event_id = market_digest(("oms-paper-open", intent.client_order_id, intent.decision_ts.isoformat()))
                return OmsOrderEvent(
                    oms_event_id=event_id,
                    experiment_id=intent.experiment_id,
                    book_id=intent.book_id,
                    client_order_id=intent.client_order_id,
                    execution_mode=self.mode,
                    security_id=intent.security_id,
                    venue=intent.venue,
                    side=intent.side,
                    order_type=intent.order_type,
                    horizon=intent.horizon,
                    quantity=intent.quantity,
                    filled_quantity=0,
                    limit_price=intent.limit_price,
                    trigger_price=intent.trigger_price,
                    average_fill_price=None,
                    charges_inr=Decimal("0.00"),
                    status="ACCEPTED",
                    broker_order_id=f"PAPER-{intent.client_order_id}",
                    sebi_ops_count=1,
                    static_ip_verified=False,
                    decision_ts=intent.decision_ts,
                    reason="resting_limit_order",
                )

        filled_qty = min(intent.quantity, max(available_depth, 0))
        if filled_qty == 0:
            event_id = market_digest(("oms-paper-noliquidity", intent.client_order_id, intent.decision_ts.isoformat()))
            return OmsOrderEvent(
                oms_event_id=event_id,
                experiment_id=intent.experiment_id,
                book_id=intent.book_id,
                client_order_id=intent.client_order_id,
                execution_mode=self.mode,
                security_id=intent.security_id,
                venue=intent.venue,
                side=intent.side,
                order_type=intent.order_type,
                horizon=intent.horizon,
                quantity=intent.quantity,
                filled_quantity=0,
                limit_price=intent.limit_price,
                trigger_price=intent.trigger_price,
                average_fill_price=None,
                charges_inr=Decimal("0.00"),
                status="REJECTED",
                broker_order_id=None,
                sebi_ops_count=1,
                static_ip_verified=False,
                decision_ts=intent.decision_ts,
                reason="zero_l2_depth",
            )

        # Participation-weighted volume impact (up to 20 bps cap)
        participation = Decimal(filled_qty) / Decimal(max(available_depth, 1))
        impact_bps = min(Decimal("0.0020"), _q2(participation * Decimal("0.0005")))
        fill_price = _q2(
            base_price * (Decimal("1") + impact_bps)
            if intent.side == "BUY"
            else base_price * (Decimal("1") - impact_bps)
        )
        turnover = _q2(fill_price * filled_qty)
        charges = compute_indian_charges(
            turnover_inr=turnover,
            venue=intent.venue,
            side=intent.side,
            horizon=intent.horizon,
            debit_dp=debit_dp and intent.side == "SELL",
        )["total"]
        status: OrderStatus = "COMPLETE" if filled_qty == intent.quantity else "PARTIAL"

        gtt_id: str | None = None
        if intent.side == "BUY" and (intent.stop_loss_price is not None or intent.target_price is not None):
            gtt_id = f"PAPER-GTT-{intent.client_order_id}"
            self.active_gtt_brackets[gtt_id] = {
                "security_id": intent.security_id,
                "stop_loss": str(intent.stop_loss_price) if intent.stop_loss_price else "",
                "target": str(intent.target_price) if intent.target_price else "",
            }

        event_id = market_digest(
            ("oms-paper-fill", intent.client_order_id, filled_qty, str(fill_price), intent.decision_ts.isoformat())
        )
        return OmsOrderEvent(
            oms_event_id=event_id,
            experiment_id=intent.experiment_id,
            book_id=intent.book_id,
            client_order_id=intent.client_order_id,
            execution_mode=self.mode,
            security_id=intent.security_id,
            venue=intent.venue,
            side=intent.side,
            order_type=intent.order_type,
            horizon=intent.horizon,
            quantity=intent.quantity,
            filled_quantity=filled_qty,
            limit_price=intent.limit_price,
            trigger_price=intent.trigger_price,
            average_fill_price=fill_price,
            charges_inr=charges,
            status=status,
            broker_order_id=f"PAPER-{intent.client_order_id}",
            sebi_ops_count=1,
            static_ip_verified=False,
            decision_ts=intent.decision_ts,
            reason="simulated_l2_fill",
            protective_gtt_id=gtt_id,
            stop_loss_price=intent.stop_loss_price,
            target_price=intent.target_price,
            bandit_decision=intent.bandit_decision if intent.side == "BUY" else None,
        )

    def cancel_all_and_flatten(
        self,
        *,
        experiment_id: str,
        book_id: str,
        held_positions: Mapping[tuple[str, VenueCode], int],
        quotes: Mapping[tuple[str, VenueCode], L2BookTop],
        now: datetime,
    ) -> list[OmsOrderEvent]:
        self.active_gtt_brackets.clear()
        events: list[OmsOrderEvent] = []
        for (sec_id, venue), shares in sorted(held_positions.items()):
            if shares <= 0:
                continue
            quote = quotes.get((sec_id, venue))
            if quote is None:
                continue
            flatten_intent = OrderIntent(
                client_order_id=f"kill-{sec_id}-{venue}",
                experiment_id=experiment_id,
                book_id=book_id,
                security_id=sec_id,
                venue=venue,
                issuer=sec_id,
                sector="flatten",
                side="SELL",
                order_type="MARKET_SQUARE_OFF",
                horizon="intraday_15m",
                quantity=shares,
                decision_ts=now,
            )
            events.append(self.execute_order(flatten_intent, quote))
        return events


class UpstoxV3LiveBrokerOMSAdapter:
    """Graduated Live Broker OMS Adapter (Upstox Order V3 + GTT OCO + <10 OPS + Kill Switch)."""

    mode: ExecutionMode = "live_broker"

    def __init__(
        self,
        *,
        graduation: LiveGraduationGate,
        token_path: Path | None = None,
        access_token: str | None = None,
        base_url: str = "https://api-hft.upstox.com",
        portfolio_base_url: str = "https://api.upstox.com",
        ops_limiter: SlidingWindowOpsLimiter | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.graduation = graduation
        self._token_path = token_path
        self._inline_token = access_token
        self.base_url = base_url.rstrip("/")
        self.portfolio_base_url = portfolio_base_url.rstrip("/")
        self.ops_limiter = ops_limiter or SlidingWindowOpsLimiter(max_ops_per_second=9)
        self._client = client

    def _read_live_token(self) -> str:
        if self._token_path is not None:
            if "analytics" in self._token_path.name.lower():
                raise ValidationError("Refusing read-only analytics token on live OMS adapter.")
            token = self._token_path.read_text(encoding="utf-8").strip()
        elif self._inline_token is not None:
            token = self._inline_token.strip()
        else:
            token = ""
        if not token:
            raise ValidationError("Missing dedicated live OMS execution token.")
        return token

    def _blocked_compliance_event(self, intent: OrderIntent, reason: str, ops_count: int = 0) -> OmsOrderEvent:
        event_id = market_digest(("oms-live-blocked", intent.client_order_id, reason, intent.decision_ts.isoformat()))
        return OmsOrderEvent(
            oms_event_id=event_id,
            experiment_id=intent.experiment_id,
            book_id=intent.book_id,
            client_order_id=intent.client_order_id,
            execution_mode="live_broker",
            security_id=intent.security_id,
            venue=intent.venue,
            side=intent.side,
            order_type=intent.order_type,
            horizon=intent.horizon,
            quantity=intent.quantity,
            filled_quantity=0,
            limit_price=intent.limit_price,
            trigger_price=intent.trigger_price,
            average_fill_price=None,
            charges_inr=Decimal("0.00"),
            status="BLOCKED_COMPLIANCE",
            broker_order_id=None,
            sebi_ops_count=min(ops_count, 9),
            static_ip_verified=self.graduation.static_ip_verified,
            decision_ts=intent.decision_ts,
            reason=reason,
        )

    def execute_order(
        self,
        intent: OrderIntent,
        quote: L2BookTop,
        *,
        debit_dp: bool = True,
    ) -> OmsOrderEvent:
        ok, grad_reason = self.graduation.verify()
        if not ok:
            return self._blocked_compliance_event(intent, grad_reason)

        try:
            token = self._read_live_token()
        except ValidationError as exc:
            return self._blocked_compliance_event(intent, str(exc))

        allowed_ops, ops_count = self.ops_limiter.try_acquire(intent.decision_ts)
        if not allowed_ops:
            return self._blocked_compliance_event(intent, "sebi_ops_rate_limit_exceeded", ops_count)

        product = "I" if intent.horizon == "intraday_15m" else "D"
        upstox_order_type = {
            "LIMIT": "LIMIT",
            "SL_M": "SL-M",
            "GTT_OCO": "LIMIT",
            "MARKET_SQUARE_OFF": "MARKET",
        }[intent.order_type]
        instrument_token = intent.instrument_key or f"{intent.venue}_EQ|{intent.security_id}"
        limit_px = intent.limit_price or (quote.ask if intent.side == "BUY" else quote.bid)
        payload = {
            "quantity": intent.quantity,
            "product": product,
            "validity": "DAY",
            "price": float(_q2(limit_px)) if upstox_order_type == "LIMIT" else 0.0,
            "tag": intent.client_order_id[:20],
            "instrument_token": instrument_token,
            "order_type": upstox_order_type,
            "transaction_type": intent.side,
            "disclosed_quantity": 0,
            "trigger_price": float(_q2(intent.trigger_price)) if intent.trigger_price else 0.0,
            "is_amo": False,
            "slice": True,
        }
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Algo-Static-IP": self.graduation.registered_static_ip,
        }
        close_after = self._client is None
        http = self._client or httpx.Client(timeout=5.0, trust_env=False)
        try:
            resp = http.post(f"{self.base_url}/v3/order/place", json=payload, headers=headers)
            if resp.status_code >= 400:
                event_id = market_digest(("oms-live-reject", intent.client_order_id, resp.status_code))
                return OmsOrderEvent(
                    oms_event_id=event_id,
                    experiment_id=intent.experiment_id,
                    book_id=intent.book_id,
                    client_order_id=intent.client_order_id,
                    execution_mode="live_broker",
                    security_id=intent.security_id,
                    venue=intent.venue,
                    side=intent.side,
                    order_type=intent.order_type,
                    horizon=intent.horizon,
                    quantity=intent.quantity,
                    filled_quantity=0,
                    limit_price=limit_px,
                    trigger_price=intent.trigger_price,
                    average_fill_price=None,
                    charges_inr=Decimal("0.00"),
                    status="REJECTED",
                    broker_order_id=None,
                    sebi_ops_count=ops_count,
                    static_ip_verified=True,
                    decision_ts=intent.decision_ts,
                    reason=f"broker_http_{resp.status_code}",
                )
            body = resp.json()
            data = body.get("data") or {}
            order_ids = data.get("order_ids") or ([data["order_id"]] if "order_id" in data else [])
            broker_order_id = str(order_ids[0]) if order_ids else f"UPX-{intent.client_order_id}"
            filled_qty = max(0, min(int(data.get("filled_quantity", intent.quantity)), intent.quantity))
            avg_px = _q2(Decimal(str(data.get("average_price", limit_px))))
            charges = compute_indian_charges(
                turnover_inr=_q2(avg_px * filled_qty),
                venue=intent.venue,
                side=intent.side,
                horizon=intent.horizon,
                debit_dp=debit_dp and intent.side == "SELL" and filled_qty > 0,
            )["total"]

            gtt_id: str | None = None
            if (
                intent.side == "BUY"
                and filled_qty > 0
                and (intent.stop_loss_price is not None or intent.target_price is not None)
            ):
                gtt_ok, _ = self.ops_limiter.try_acquire(intent.decision_ts)
                if gtt_ok:
                    rules = []
                    if intent.stop_loss_price is not None:
                        rules.append(
                            {
                                "strategy": "STOPLOSS",
                                "trigger_type": "BELOW",
                                "trigger_price": float(_q2(intent.stop_loss_price)),
                            }
                        )
                    if intent.target_price is not None:
                        rules.append(
                            {
                                "strategy": "TARGET",
                                "trigger_type": "ABOVE",
                                "trigger_price": float(_q2(intent.target_price)),
                            }
                        )
                    gtt_resp = http.post(
                        f"{self.base_url}/v3/order/gtt/place",
                        json={
                            "type": "MULTIPLE" if len(rules) > 1 else "SINGLE",
                            "quantity": filled_qty,
                            "product": product,
                            "instrument_token": instrument_token,
                            "transaction_type": "SELL",
                            "rules": rules,
                        },
                        headers=headers,
                    )
                    if gtt_resp.status_code < 400:
                        gtt_data = (gtt_resp.json() or {}).get("data") or {}
                        gtt_ids = gtt_data.get("gtt_order_ids") or []
                        if gtt_ids:
                            gtt_id = str(gtt_ids[0])

            status: OrderStatus = (
                "ACCEPTED"
                if filled_qty == 0
                else ("COMPLETE" if filled_qty == intent.quantity else "PARTIAL")
            )
            event_id = market_digest(("oms-live-ok", intent.client_order_id, broker_order_id, filled_qty))
            return OmsOrderEvent(
                oms_event_id=event_id,
                experiment_id=intent.experiment_id,
                book_id=intent.book_id,
                client_order_id=intent.client_order_id,
                execution_mode="live_broker",
                security_id=intent.security_id,
                venue=intent.venue,
                side=intent.side,
                order_type=intent.order_type,
                horizon=intent.horizon,
                quantity=intent.quantity,
                filled_quantity=filled_qty,
                limit_price=limit_px,
                trigger_price=intent.trigger_price,
                average_fill_price=avg_px if filled_qty > 0 else None,
                charges_inr=charges,
                status=status,
                broker_order_id=broker_order_id,
                sebi_ops_count=ops_count,
                static_ip_verified=True,
                decision_ts=intent.decision_ts,
                reason="live_broker_submitted",
                protective_gtt_id=gtt_id,
            )
        finally:
            if close_after:
                http.close()

    def fetch_broker_positions_and_margin(self) -> tuple[dict[tuple[str, VenueCode], int], Decimal]:
        """Query live broker positions and available equity margin for 30-second reconciliation."""
        token = self._read_live_token()
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        close_after = self._client is None
        http = self._client or httpx.Client(timeout=5.0, trust_env=False)
        try:
            pos_resp = http.get(f"{self.portfolio_base_url}/v2/portfolio/short-term-positions", headers=headers)
            pos_resp.raise_for_status()
            margin_resp = http.get(f"{self.portfolio_base_url}/v2/user/get-funds-and-margin", headers=headers)
            margin_resp.raise_for_status()
            positions: dict[tuple[str, VenueCode], int] = {}
            for row in (pos_resp.json() or {}).get("data") or []:
                qty = int(row.get("quantity", 0))
                if qty > 0:
                    venue: VenueCode = "BSE" if str(row.get("exchange", "NSE")).upper().startswith("BSE") else "NSE"
                    sec_id = str(row.get("isin") or row.get("tradingsymbol") or "").strip()
                    if sec_id:
                        positions[(sec_id, venue)] = qty
            equity_data = ((margin_resp.json() or {}).get("data") or {}).get("equity") or {}
            available_margin = _q2(Decimal(str(equity_data.get("available_margin", "0"))))
            return positions, available_margin
        finally:
            if close_after:
                http.close()

    def cancel_all_and_flatten(
        self,
        *,
        experiment_id: str,
        book_id: str,
        held_positions: Mapping[tuple[str, VenueCode], int],
        quotes: Mapping[tuple[str, VenueCode], L2BookTop],
        now: datetime,
    ) -> list[OmsOrderEvent]:
        events: list[OmsOrderEvent] = []
        for (sec_id, venue), shares in sorted(held_positions.items()):
            if shares <= 0:
                continue
            quote = quotes.get((sec_id, venue))
            if quote is None:
                continue
            flatten_intent = OrderIntent(
                client_order_id=f"live-kill-{sec_id}-{venue}",
                experiment_id=experiment_id,
                book_id=book_id,
                security_id=sec_id,
                venue=venue,
                issuer=sec_id,
                sector="flatten",
                side="SELL",
                order_type="MARKET_SQUARE_OFF",
                horizon="intraday_15m",
                quantity=shares,
                decision_ts=now,
            )
            events.append(self.execute_order(flatten_intent, quote))
        return events


@dataclass(frozen=True)
class ReconciliationReceipt:
    reconciliation_id: str
    experiment_id: str
    book_id: str
    execution_mode: Literal["forward_paper", "shadow_live", "live_broker"]
    checked_at: datetime
    matched: bool
    protective_halt_triggered: bool
    discrepancy_summary: str
    snapshot: dict[str, Any]


class BrokerReconciler:
    """30-second broker-vs-PostgreSQL position and margin reconciler with automatic protective halt."""

    def __init__(self, margin_tolerance_inr: Decimal = Decimal("5.00")) -> None:
        self.margin_tolerance_inr = margin_tolerance_inr

    def reconcile(
        self,
        *,
        experiment_id: str,
        book_id: str,
        execution_mode: Literal["forward_paper", "shadow_live", "live_broker"],
        checked_at: datetime,
        expected_positions: Mapping[tuple[str, VenueCode], int],
        observed_positions: Mapping[tuple[str, VenueCode], int],
        expected_settled_cash_inr: Decimal,
        observed_margin_inr: Decimal,
        db: Database | str | None = None,
    ) -> ReconciliationReceipt:
        norm_expected = {k: v for k, v in expected_positions.items() if v > 0}
        norm_observed = {k: v for k, v in observed_positions.items() if v > 0}
        mismatches: list[str] = []

        all_keys = sorted(set(norm_expected) | set(norm_observed))
        for key in all_keys:
            exp_q = norm_expected.get(key, 0)
            obs_q = norm_observed.get(key, 0)
            if exp_q != obs_q:
                mismatches.append(f"{key[0]}@{key[1]}:expected={exp_q},observed={obs_q}")

        cash_diff = abs(_q2(expected_settled_cash_inr) - _q2(observed_margin_inr))
        if cash_diff > self.margin_tolerance_inr:
            mismatches.append(
                f"margin_diff={cash_diff}:expected={_q2(expected_settled_cash_inr)},observed={_q2(observed_margin_inr)}"
            )

        matched = len(mismatches) == 0
        summary = "; ".join(mismatches)
        snapshot = {
            "expected_positions": {f"{k[0]}@{k[1]}": v for k, v in sorted(norm_expected.items())},
            "observed_positions": {f"{k[0]}@{k[1]}": v for k, v in sorted(norm_observed.items())},
            "expected_settled_cash_inr": str(_q2(expected_settled_cash_inr)),
            "observed_margin_inr": str(_q2(observed_margin_inr)),
            "matched": matched,
            "discrepancy_summary": summary,
        }
        rec_id = market_digest(
            ("oms-recon", experiment_id, book_id, execution_mode, checked_at.isoformat(), market_json(snapshot))
        )
        receipt = ReconciliationReceipt(
            reconciliation_id=rec_id,
            experiment_id=experiment_id,
            book_id=book_id,
            execution_mode=execution_mode,
            checked_at=checked_at,
            matched=matched,
            protective_halt_triggered=not matched,
            discrepancy_summary=summary,
            snapshot=snapshot,
        )
        if db is not None:
            with transaction(db) as conn:
                conn.execute(
                    """
                    INSERT INTO research_v1.oms_reconciliations (
                        reconciliation_id, experiment_id, book_id, execution_mode,
                        checked_at, matched, protective_halt_triggered, discrepancy_summary, snapshot
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (reconciliation_id) DO NOTHING
                    """,
                    (
                        receipt.reconciliation_id,
                        receipt.experiment_id,
                        receipt.book_id,
                        receipt.execution_mode,
                        receipt.checked_at,
                        receipt.matched,
                        receipt.protective_halt_triggered,
                        receipt.discrepancy_summary,
                        Jsonb(receipt.snapshot),
                    ),
                )
        return receipt
