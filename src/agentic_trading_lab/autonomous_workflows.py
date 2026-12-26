"""Five Autonomous Closed-Loop Algo Trading Workflows (Paper -> Shadow -> Live OMS).

Implements:
- Workflow 1: MarketClockScheduler (08:15 pre-open, 09:15-15:14 rolling loop, 15:15 square-off,
              16:15 settlement, 20:00 nightly self-improvement arena)
- Workflow 2: RollingSignalAndResearchWorkflow (rolling <= decision_ts universe screen,
              statutory cost-hurdle horizon selector, held-exit priority, Critic synthesis)
- Workflow 3: ExecutionRouterWorkflow (post-downtime revalidate_pending_action gatekeeper,
              PreTradeHardRiskEngine, T+1 cash locking, Paper L2 vs Live Broker OMS routing)
- Workflow 4: PostMarketSettlementAndAttributionWorkflow (slippage drift, MAE/MFE,
              counterfactual shadow scoring, regime-tagged mistake attribution)
- Workflow 5: AutonomousSkillArenaWorkflow (settled bandit updates, objective mathematical
              Champion-Challenger auto-promotion, and automatic live drift/drawdown rollback)
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Literal

from psycopg.types.json import Jsonb

from .broker_oms import (
    ExecutionMode,
    HorizonKind,
    L2BookTop,
    OmsOrderEvent,
    OrderExecutionPort,
    OrderIntent,
    OrderSide,
    OwnerRiskCeilings,
    PaperL2ExecutionAdapter,
    PortfolioRiskSnapshot,
    PreTradeHardRiskEngine,
    RiskDecision,
    VenueCode,
    compute_indian_charges,
    persist_oms_order_event,
)
from .market import market_digest, market_json
from .market_records import IST
from .research_pool import Database, transaction
from .simulator import PAISE, ValidationError

WorkflowPhase = Literal[
    "inert_unarmed",
    "holiday_or_weekend_standby",
    "pre_market_sync",
    "continuous_signal_loop",
    "intraday_auto_square_off",
    "post_market_settlement",
    "nightly_skill_arena",
    "off_hours_idle",
]

ProposalAction = Literal["BUY", "HOLD", "REDUCE", "EXIT", "SKIP"]
RevalidationVerdict = Literal["accept", "re_evaluate", "decline_stale"]


def _q2(value: Decimal) -> Decimal:
    return value.quantize(PAISE, rounding=ROUND_HALF_UP)


# ============================================================================
# WORKFLOW 1: Autonomous Market-Clock Scheduler (07:30 - 21:00 IST)
# ============================================================================


@dataclass(frozen=True)
class MarketClockScheduler:
    """Autonomous NSE/BSE market-day schedule resolver (zero manual clicks when armed)."""

    holidays: frozenset[date] = field(default_factory=frozenset)
    pre_open_start: time = time(8, 15)
    market_open: time = time(9, 15)
    intraday_square_off_start: time = time(15, 15)
    market_close: time = time(15, 30)
    settlement_start: time = time(16, 15)
    settlement_end: time = time(18, 0)
    arena_start: time = time(20, 0)
    arena_end: time = time(21, 30)

    def resolve_phase(self, now: datetime, *, lifecycle_state: str) -> WorkflowPhase:
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValidationError("Scheduler timestamp must be timezone-aware.")
        if lifecycle_state != "armed":
            return "inert_unarmed"

        now_ist = now.astimezone(IST)
        trading_day = now_ist.date()
        if trading_day.weekday() >= 5 or trading_day in self.holidays:
            return "holiday_or_weekend_standby"

        tod = now_ist.time()
        if self.pre_open_start <= tod < self.market_open:
            return "pre_market_sync"
        if self.market_open <= tod < self.intraday_square_off_start:
            return "continuous_signal_loop"
        if self.intraday_square_off_start <= tod < self.market_close:
            return "intraday_auto_square_off"
        if self.settlement_start <= tod < self.settlement_end:
            return "post_market_settlement"
        if self.arena_start <= tod < self.arena_end:
            return "nightly_skill_arena"
        return "off_hours_idle"


# ============================================================================
# WORKFLOW 2: Rolling <= decision_ts Discovery, Horizon Hurdle & Research
# ============================================================================


@dataclass(frozen=True)
class CandidateMarketRow:
    """Single NSE/BSE listing observation evaluated against rolling <= decision_ts."""

    security_id: str  # ISIN or canonical share code
    venue: VenueCode
    issuer: str
    sector: str
    quote: L2BookTop
    adv_turnover_inr: Decimal
    expected_gross_move_bps: Decimal
    ml_win_probability: Decimal
    catalyst_urgency: Literal["high", "medium", "low"] = "medium"
    surveillance: Literal["NONE", "ASM_STAGE_1", "ASM_STAGE_4", "GSM"] = "NONE"
    suspended: bool = False
    unresolved_split: bool = False
    published_at: datetime | None = None
    received_at: datetime | None = None
    factor_exposures: Mapping[str, Decimal] = field(default_factory=dict)
    instrument_key: str = ""
    atr14_bps: Decimal | None = None


@dataclass(frozen=True)
class StockAnalysisRow:
    security_id: str
    venue: VenueCode
    issuer: str
    sector: str
    decision_ts: datetime
    eligible: bool
    exclusion_reason: str | None
    horizon: HorizonKind | Literal["abstain"]
    proposal_action: ProposalAction
    expected_gross_inr: Decimal
    round_trip_cost_inr: Decimal
    expected_net_inr: Decimal
    score: Decimal
    critic_note: str = ""
    ltp_inr: Decimal = Decimal("0.00")

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "security_id": self.security_id,
            "venue": self.venue,
            "issuer": self.issuer,
            "sector": self.sector,
            "ltp_inr": str(self.ltp_inr),
            "decision_ts": self.decision_ts.isoformat(),
            "eligible": self.eligible,
            "exclusion_reason": self.exclusion_reason,
            "horizon": self.horizon,
            "proposal_action": self.proposal_action,
            "expected_gross_inr": str(self.expected_gross_inr),
            "round_trip_cost_inr": str(self.round_trip_cost_inr),
            "expected_net_inr": str(self.expected_net_inr),
            "score": str(self.score),
            "critic_note": self.critic_note,
        }


def select_cost_aware_horizon(
    *,
    venue: VenueCode,
    notional_inr: Decimal,
    expected_gross_move_bps: Decimal,
    spread_bps: Decimal,
    catalyst_urgency: Literal["high", "medium", "low"],
    market_open_continuous: bool,
    atr14_bps: Decimal | None = None,
    safety_buffer_inr: Decimal = Decimal("15.00"),
) -> tuple[HorizonKind | Literal["abstain"], Decimal, Decimal, Decimal]:
    """Choose intraday_15m, swing_1_5d, positional_5_20d, or abstain using sqrt(horizon_days) ATR scaling."""
    base_1d_gross_inr = _q2(notional_inr * expected_gross_move_bps / Decimal("10000"))
    spread_slippage_inr = _q2(notional_inr * (spread_bps + Decimal("5")) / Decimal("10000"))

    candidates: list[HorizonKind] = []
    if market_open_continuous and catalyst_urgency == "high":
        candidates.append("intraday_15m")
    candidates.extend(["swing_1_5d", "positional_5_20d"])

    best_horizon: HorizonKind | Literal["abstain"] = "abstain"
    best_net = Decimal("-999999.00")
    chosen_cost = Decimal("0.00")
    chosen_gross = base_1d_gross_inr

    for horizon in candidates:
        if atr14_bps is not None and atr14_bps > Decimal("0") and expected_gross_move_bps > Decimal("0"):
            sqrt_days = (
                Decimal("0.67")
                if horizon == "intraday_15m"
                else (Decimal("1.73") if horizon == "swing_1_5d" else Decimal("2.45"))
            )
            horizon_bps = _q2(expected_gross_move_bps * sqrt_days)
            if horizon == "positional_5_20d" and horizon_bps < _q2(atr14_bps * Decimal("1.25")):
                continue
            gross_for_h = _q2(notional_inr * horizon_bps / Decimal("10000"))
        else:
            horizon_mult = (
                Decimal("0.55")
                if horizon == "intraday_15m"
                else (Decimal("1.00") if horizon == "swing_1_5d" else Decimal("1.35"))
            )
            gross_for_h = _q2(base_1d_gross_inr * horizon_mult)

        buy_fee = compute_indian_charges(
            turnover_inr=notional_inr, venue=venue, side="BUY", horizon=horizon, debit_dp=False
        )["total"]
        sell_fee = compute_indian_charges(
            turnover_inr=_q2(notional_inr + max(gross_for_h, Decimal("0"))),
            venue=venue,
            side="SELL",
            horizon=horizon,
            debit_dp=horizon != "intraday_15m",
        )["total"]
        total_cost = _q2(buy_fee + sell_fee + spread_slippage_inr)
        net_inr = _q2(gross_for_h - total_cost)
        if net_inr > safety_buffer_inr and net_inr > best_net:
            best_net = net_inr
            best_horizon = horizon
            chosen_cost = total_cost
            chosen_gross = gross_for_h

    if best_horizon == "abstain":
        buy_fee = compute_indian_charges(
            turnover_inr=notional_inr, venue=venue, side="BUY", horizon="swing_1_5d", debit_dp=False
        )["total"]
        sell_fee = compute_indian_charges(
            turnover_inr=notional_inr, venue=venue, side="SELL", horizon="swing_1_5d", debit_dp=True
        )["total"]
        chosen_cost = _q2(buy_fee + sell_fee + spread_slippage_inr)
        best_net = _q2(base_1d_gross_inr - chosen_cost)

    return best_horizon, chosen_gross, chosen_cost, best_net


CriticHook = Callable[[CandidateMarketRow, HorizonKind], tuple[bool, str]]


class RollingSignalAndResearchWorkflow:
    """Rolling <= decision_ts Stage 1 Screener + Stage 2 Critic & Held-Risk Proposal Synthesizer."""

    def __init__(
        self,
        *,
        shortlist_limit: int = 20,
        min_adv_turnover_inr: Decimal = Decimal("5000000.00"),
        target_order_notional_inr: Decimal = Decimal("10000.00"),
        max_quote_age_seconds: int = 60,
    ) -> None:
        if not 1 <= shortlist_limit <= 20:
            raise ValidationError("shortlist_limit must be between 1 and 20.")
        self.shortlist_limit = shortlist_limit
        self.min_adv_turnover_inr = min_adv_turnover_inr
        self.target_order_notional_inr = target_order_notional_inr
        self.max_quote_age_seconds = max_quote_age_seconds

    def _exclusion_reason(self, row: CandidateMarketRow, decision_ts: datetime) -> str | None:
        if row.quote.observed_at > decision_ts:
            return "future_quote_after_decision_ts"
        if row.published_at is not None and row.published_at > decision_ts:
            return "future_publication_after_decision_ts"
        if row.received_at is not None and row.received_at > decision_ts:
            return "future_receipt_after_decision_ts"
        if (decision_ts - row.quote.observed_at).total_seconds() > self.max_quote_age_seconds:
            return "stale_quote"
        if row.suspended:
            return "suspended"
        if row.unresolved_split:
            return "unresolved_corporate_action"
        if row.surveillance in ("ASM_STAGE_4", "GSM"):
            return f"surveillance_restricted:{row.surveillance}"
        if row.adv_turnover_inr < self.min_adv_turnover_inr:
            return "insufficient_adv_liquidity"
        return None

    def run_cycle(
        self,
        *,
        experiment_id: str,
        book_id: str,
        data_class: str,
        decision_ts: datetime,
        universe: Sequence[CandidateMarketRow],
        held_positions: Mapping[tuple[str, VenueCode], int],
        held_stop_prices: Mapping[tuple[str, VenueCode], Decimal] | None = None,
    held_target_prices: Mapping[tuple[str, VenueCode], Decimal] | None = None,
    held_horizons: Mapping[tuple[str, VenueCode], HorizonKind] | None = None,
    market_open_continuous: bool = True,
        force_intraday_square_off: bool = False,
        eligible_entry_venues: frozenset[str] = frozenset({"NSE", "BSE"}),
        critic_hook: CriticHook | None = None,
        pre_critic_shortlist_hook: Callable[[Sequence[CandidateMarketRow], datetime], None] | None = None,
        order_notional_override_inr: Decimal | None = None,
        db: Database | str | None = None,
    ) -> tuple[list[StockAnalysisRow], list[OrderIntent]]:
        """Screen universe under rolling <= decision_ts, prioritize held exits, and emit OrderIntents."""
        if decision_ts.tzinfo is None or decision_ts.utcoffset() is None:
            raise ValidationError("decision_ts must be timezone-aware.")

        active_notional = (
            order_notional_override_inr
            if order_notional_override_inr is not None and order_notional_override_inr > Decimal("0")
            else self.target_order_notional_inr
        )

        stop_map = held_stop_prices or {}
        target_map = held_target_prices or {}
        horizon_map = held_horizons or {}
        intents: list[OrderIntent] = []
        analysis_rows: list[StockAnalysisRow] = []

        # Deduplicate dual listings (NSE vs BSE) onto the higher-liquidity venue for new entries,
        # while always preserving the exact held venue for open positions.
        by_security: dict[str, list[CandidateMarketRow]] = {}
        for item in universe:
            by_security.setdefault(item.security_id, []).append(item)

        # 1. Mandatory held-position EXIT / REDUCE checks FIRST (independent of LLM availability)
        quote_lookup = {(r.security_id, r.venue): r for r in universe}
        for (sec_id, venue), held_qty in sorted(held_positions.items()):
            if held_qty <= 0:
                continue
            row = quote_lookup.get((sec_id, venue))
            if row is None or row.quote.observed_at > decision_ts:
                continue
            stop_px = stop_map.get((sec_id, venue))
            target_px = target_map.get((sec_id, venue))
            forced_intraday_exit = (
                force_intraday_square_off and horizon_map.get((sec_id, venue), "swing_1_5d") == "intraday_15m"
            )
            should_exit = (
                forced_intraday_exit
                or row.suspended
                or (stop_px is not None and row.quote.bid <= stop_px)
                or (target_px is not None and row.quote.bid >= target_px)
                or row.expected_gross_move_bps < Decimal("-40")
            )
            if should_exit:
                order_type = "MARKET_SQUARE_OFF" if forced_intraday_exit else "LIMIT"
                intents.append(
                    OrderIntent(
                        client_order_id=market_digest(
                            ("exit", experiment_id, book_id, sec_id, venue, decision_ts.isoformat())
                        )[:20],
                        experiment_id=experiment_id,
                        book_id=book_id,
                        security_id=sec_id,
                        venue=venue,
                        issuer=row.issuer,
                        sector=row.sector,
                        side="SELL",
                        order_type=order_type,
                        horizon="intraday_15m" if forced_intraday_exit else horizon_map.get((sec_id, venue), "swing_1_5d"),
                        quantity=held_qty,
                        decision_ts=decision_ts,
                        limit_price=row.quote.bid if order_type == "LIMIT" else None,
                        instrument_key=row.instrument_key,
                    )
                )

        # 2. Stage 1 Deterministic Universe Screen & Dual-Listing Deduplication
        surviving_candidates: list[tuple[Decimal, CandidateMarketRow, HorizonKind, Decimal, Decimal, Decimal]] = []
        for sec_id in sorted(by_security):
            listings = sorted(
                by_security[sec_id],
                key=lambda r: (-r.adv_turnover_inr, 0 if r.venue == "NSE" else 1),
            )
            primary = listings[0]
            for extra in listings[1:]:
                analysis_rows.append(
                    StockAnalysisRow(
                        security_id=extra.security_id,
                        venue=extra.venue,
                        issuer=extra.issuer,
                        sector=extra.sector,
                        decision_ts=decision_ts,
                        eligible=False,
                        exclusion_reason=f"deduplicated_lower_liquidity_than_{primary.venue}",
                        horizon="abstain",
                        proposal_action="SKIP",
                        expected_gross_inr=Decimal("0.00"),
                        round_trip_cost_inr=Decimal("0.00"),
                        expected_net_inr=Decimal("0.00"),
                        score=Decimal("0.00"),
                        ltp_inr=extra.quote.ltp,
                    )
                )

            reason = self._exclusion_reason(primary, decision_ts)
            if reason is not None:
                analysis_rows.append(
                    StockAnalysisRow(
                        security_id=primary.security_id,
                        venue=primary.venue,
                        issuer=primary.issuer,
                        sector=primary.sector,
                        decision_ts=decision_ts,
                        eligible=False,
                        exclusion_reason=reason,
                        horizon="abstain",
                        proposal_action="SKIP",
                        expected_gross_inr=Decimal("0.00"),
                        round_trip_cost_inr=Decimal("0.00"),
                        expected_net_inr=Decimal("0.00"),
                        score=Decimal("0.00"),
                        ltp_inr=primary.quote.ltp,
                    )
                )
                continue

            spread_bps = _q2((primary.quote.ask - primary.quote.bid) * Decimal("10000") / primary.quote.ltp)
            horizon, gross_inr, cost_inr, net_inr = select_cost_aware_horizon(
                venue=primary.venue,
                notional_inr=active_notional,
                expected_gross_move_bps=primary.expected_gross_move_bps,
                spread_bps=spread_bps,
                catalyst_urgency=primary.catalyst_urgency,
                market_open_continuous=market_open_continuous,
                atr14_bps=primary.atr14_bps,
            )
            rank_score = _q2(net_inr * primary.ml_win_probability)
            is_held = held_positions.get((primary.security_id, primary.venue), 0) > 0
            is_exiting = any(
                i.side == "SELL" and i.security_id == primary.security_id and i.venue == primary.venue
                for i in intents
            )
            if is_held:
                analysis_rows.append(
                    StockAnalysisRow(
                        security_id=primary.security_id,
                        venue=primary.venue,
                        issuer=primary.issuer,
                        sector=primary.sector,
                        decision_ts=decision_ts,
                        eligible=True,
                        exclusion_reason=None,
                        horizon=horizon if horizon != "abstain" else "swing_1_5d",
                        proposal_action="EXIT" if is_exiting else "HOLD",
                        expected_gross_inr=gross_inr,
                        round_trip_cost_inr=cost_inr,
                        expected_net_inr=net_inr,
                        score=rank_score,
                        critic_note="stop_or_momentum_exit" if is_exiting else "held_position_monitor",
                        ltp_inr=primary.quote.ltp,
                    )
                )
                continue

            if primary.venue not in eligible_entry_venues:
                analysis_rows.append(
                    StockAnalysisRow(
                        security_id=primary.security_id, venue=primary.venue, issuer=primary.issuer,
                        sector=primary.sector, decision_ts=decision_ts, eligible=False,
                        exclusion_reason=f"asset_class_not_enabled_for_entries:{primary.venue}",
                        horizon="abstain", proposal_action="SKIP", expected_gross_inr=gross_inr,
                        round_trip_cost_inr=cost_inr, expected_net_inr=net_inr, score=rank_score,
                        critic_note="commodity_requires_contract_aware_margin_and_settlement_engine",
                        ltp_inr=primary.quote.ltp,
                    )
                )
                continue

            if horizon == "abstain" or force_intraday_square_off:
                analysis_rows.append(
                    StockAnalysisRow(
                        security_id=primary.security_id,
                        venue=primary.venue,
                        issuer=primary.issuer,
                        sector=primary.sector,
                        decision_ts=decision_ts,
                        eligible=True,
                        exclusion_reason=None,
                        horizon="abstain",
                        proposal_action="SKIP",
                        expected_gross_inr=gross_inr,
                        round_trip_cost_inr=cost_inr,
                        expected_net_inr=net_inr,
                        score=rank_score,
                        critic_note="cost_hurdle_not_cleared" if horizon == "abstain" else "square_off_window",
                        ltp_inr=primary.quote.ltp,
                    )
                )
                continue
            surviving_candidates.append((rank_score, primary, horizon, gross_inr, cost_inr, net_inr))

        # 3. Focus Shortlist (<= 20) + Stage 2 Specialist/Critic Gate
        surviving_candidates.sort(key=lambda item: (-item[0], item[1].security_id))
        shortlist = surviving_candidates[: self.shortlist_limit]
        deferred = surviving_candidates[self.shortlist_limit :]

        for rank_score, row, _, gross_inr, cost_inr, net_inr in deferred:
            analysis_rows.append(
                StockAnalysisRow(
                    security_id=row.security_id,
                    venue=row.venue,
                    issuer=row.issuer,
                    sector=row.sector,
                    decision_ts=decision_ts,
                    eligible=True,
                    exclusion_reason="deferred_shortlist_budget_cap",
                    horizon="abstain",
                    proposal_action="SKIP",
                    expected_gross_inr=gross_inr,
                    round_trip_cost_inr=cost_inr,
                    expected_net_inr=net_inr,
                    score=rank_score,
                    critic_note="deferred_beyond_top_20",
                    ltp_inr=row.quote.ltp,
                )
            )

        shortlist_codes: list[str] = []
        if pre_critic_shortlist_hook is not None and shortlist:
            try:
                pre_critic_shortlist_hook([item[1] for item in shortlist], decision_ts)
            except Exception:
                pass

        for rank_score, row, horizon, gross_inr, cost_inr, net_inr in shortlist:
            shortlist_codes.append(row.security_id)
            if (row.security_id, row.venue) in held_positions and held_positions[(row.security_id, row.venue)] > 0:
                analysis_rows.append(
                    StockAnalysisRow(
                        security_id=row.security_id,
                        venue=row.venue,
                        issuer=row.issuer,
                        sector=row.sector,
                        decision_ts=decision_ts,
                        eligible=True,
                        exclusion_reason=None,
                        horizon=horizon,
                        proposal_action="HOLD",
                        expected_gross_inr=gross_inr,
                        round_trip_cost_inr=cost_inr,
                        expected_net_inr=net_inr,
                        score=rank_score,
                        critic_note="already_held_keep",
                        ltp_inr=row.quote.ltp,
                    )
                )
                continue

            critic_passed = True
            critic_note = "verified_consensus"
            if critic_hook is not None:
                try:
                    critic_passed, critic_note = critic_hook(row, horizon)
                except Exception as exc:  # Gateway/LLM outage fails closed on new BUYs only!
                    critic_passed = False
                    critic_note = f"reader_unavailable_fail_closed:{type(exc).__name__}"

            action: ProposalAction = "BUY" if critic_passed else "SKIP"
            analysis_rows.append(
                StockAnalysisRow(
                    security_id=row.security_id,
                    venue=row.venue,
                    issuer=row.issuer,
                    sector=row.sector,
                    decision_ts=decision_ts,
                    eligible=True,
                    exclusion_reason=None,
                    horizon=horizon,
                    proposal_action=action,
                    expected_gross_inr=gross_inr,
                    round_trip_cost_inr=cost_inr,
                    expected_net_inr=net_inr,
                    score=rank_score,
                    critic_note=critic_note,
                    ltp_inr=row.quote.ltp,
                )
            )
            if action == "BUY":
                qty = int(active_notional // row.quote.ask)
                if qty > 0:
                    if row.atr14_bps is not None and row.atr14_bps > Decimal("0"):
                        atr_mult = Decimal("1.0") if horizon == "intraday_15m" else Decimal("1.5")
                        stop_bps = max(Decimal("60"), min(Decimal("400"), _q2(row.atr14_bps * atr_mult)))
                        target_bps = _q2(stop_bps * Decimal("2.0"))
                        stop_px = _q2(row.quote.ask * (Decimal("1") - stop_bps / Decimal("10000")))
                        target_px = _q2(row.quote.ask * (Decimal("1") + target_bps / Decimal("10000")))
                    else:
                        stop_px = _q2(row.quote.ask * Decimal("0.98"))
                        target_px = _q2(row.quote.ask * Decimal("1.04"))
                    intents.append(
                        OrderIntent(
                            client_order_id=market_digest(
                                ("buy", experiment_id, book_id, row.security_id, row.venue, decision_ts.isoformat())
                            )[:20],
                            experiment_id=experiment_id,
                            book_id=book_id,
                            security_id=row.security_id,
                            venue=row.venue,
                            issuer=row.issuer,
                            sector=row.sector,
                            side="BUY",
                            order_type="LIMIT",
                            horizon=horizon,
                            quantity=qty,
                            decision_ts=decision_ts,
                            limit_price=row.quote.ask,
                            stop_loss_price=stop_px,
                            target_price=target_px,
                            expected_net_inr=net_inr,
                            factor_exposures=row.factor_exposures,
                            instrument_key=row.instrument_key,
                        )
                    )

        if db is not None:
            shortlist_id = market_digest(
                ("shortlist", experiment_id, book_id, decision_ts.isoformat(), shortlist_codes)
            )
            eligible_cnt = sum(1 for r in analysis_rows if r.eligible)
            with transaction(db) as conn:
                conn.execute(
                    """
                    INSERT INTO research_v1.discovery_shortlists (
                        shortlist_id, experiment_id, book_id, data_class, decision_ts,
                        universe_count, eligible_count, shortlist_codes, summary
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (shortlist_id) DO NOTHING
                    """,
                    (
                        shortlist_id,
                        experiment_id,
                        book_id,
                        data_class,
                        decision_ts,
                        len(analysis_rows),
                        eligible_cnt,
                        shortlist_codes,
                        Jsonb({"shortlist_codes": shortlist_codes, "intent_count": len(intents)}),
                    ),
                )
                for arow in analysis_rows:
                    conn.execute(
                        """
                        INSERT INTO research_v1.stock_analysis_rows (
                            shortlist_id, security_id, venue, decision_ts, eligible,
                            exclusion_reason, horizon, proposal_action, expected_net_inr, analysis
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (shortlist_id, security_id, venue) DO NOTHING
                        """,
                        (
                            shortlist_id,
                            arow.security_id,
                            arow.venue,
                            arow.decision_ts,
                            arow.eligible,
                            arow.exclusion_reason,
                            arow.horizon,
                            arow.proposal_action,
                            arow.expected_net_inr,
                            Jsonb(arow.to_json_dict()),
                        ),
                    )

        return analysis_rows, intents


# ============================================================================
# WORKFLOW 3: Live Gatekeeper Revalidation + Risk & OMS Execution Router
# ============================================================================


@dataclass(frozen=True)
class RevalidationResult:
    revalidation_id: str
    mission_id: str
    action_key: str
    decision_ts: datetime
    market_status: str
    price_drift_bps: Decimal | None
    verdict: RevalidationVerdict
    reason: str


def revalidate_pending_action(
    *,
    mission_id: str,
    action_key: str,
    queued_at: datetime,
    decision_ts: datetime,
    market_status: Literal["open", "closed", "holiday", "halted", "stale", "unknown"],
    planned_price: Decimal,
    live_quote: L2BookTop | None,
    horizon: HorizonKind,
    max_quote_age_seconds: int = 30,
    max_entry_drift_bps: Decimal = Decimal("50.0"),
    is_exit: bool = False,
    db: Database | str | None = None,
) -> RevalidationResult:
    """Verify exchange status, quote freshness, and price drift after downtime or queue delay."""
    if market_status != "open" or live_quote is None:
        verdict: RevalidationVerdict = "decline_stale"
        drift_bps: Decimal | None = None
        reason = f"market_not_open:{market_status}"
    elif live_quote.observed_at > decision_ts:
        verdict = "decline_stale"
        drift_bps = None
        reason = "future_quote_rejected"
    elif (decision_ts - live_quote.observed_at).total_seconds() > max_quote_age_seconds:
        verdict = "decline_stale"
        drift_bps = None
        reason = "quote_stale"
    else:
        drift_bps = _q2(abs(live_quote.ltp - planned_price) * Decimal("10000") / planned_price)
        age_minutes = (decision_ts - queued_at).total_seconds() / 60.0
        if not is_exit and horizon == "intraday_15m" and age_minutes > 15.0:
            verdict = "decline_stale"
            reason = "intraday_15m_setup_expired"
        elif not is_exit and drift_bps > max_entry_drift_bps:
            verdict = "re_evaluate"
            reason = f"entry_price_drifted_{drift_bps}bps"
        else:
            verdict = "accept"
            reason = "fresh_and_within_band"

    rev_id = market_digest(("reval", mission_id, action_key, decision_ts.isoformat()))
    result = RevalidationResult(
        revalidation_id=rev_id,
        mission_id=mission_id,
        action_key=action_key,
        decision_ts=decision_ts,
        market_status=market_status,
        price_drift_bps=drift_bps,
        verdict=verdict,
        reason=reason,
    )
    if db is not None:
        with transaction(db) as conn:
            conn.execute(
                """
                INSERT INTO research_v1.action_revalidations (
                    revalidation_id, mission_id, action_key, decision_ts,
                    market_status, price_drift_bps, verdict, reason, receipt
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (revalidation_id) DO NOTHING
                """,
                (
                    result.revalidation_id,
                    result.mission_id,
                    result.action_key,
                    result.decision_ts,
                    result.market_status,
                    result.price_drift_bps,
                    result.verdict,
                    result.reason,
                    Jsonb(
                        {
                            "revalidation_id": result.revalidation_id,
                            "action_key": result.action_key,
                            "verdict": result.verdict,
                            "reason": result.reason,
                            "price_drift_bps": (
                                str(result.price_drift_bps) if result.price_drift_bps is not None else None
                            ),
                        }
                    ),
                ),
            )
    return result


class ExecutionRouterWorkflow:
    """Executes SELLs first (crediting T+1 unsettled cash), then risk-checked BUYs via OMS port."""

    def __init__(
        self,
        *,
        risk_engine: PreTradeHardRiskEngine | None = None,
        execution_port: OrderExecutionPort | None = None,
        warmup_verified: bool = True,
        max_open_positions: int = 8,
        max_open_sector_positions: int = 3,
    ) -> None:
        self.risk_engine = risk_engine or PreTradeHardRiskEngine()
        self.execution_port = execution_port or PaperL2ExecutionAdapter("forward_paper")
        self.warmup_verified = warmup_verified
        self.max_open_positions = max(1, max_open_positions)
        self.max_open_sector_positions = max(1, max_open_sector_positions)

    def execute_batch(
        self,
        *,
        mission_id: str,
        intents: Sequence[OrderIntent],
        quotes: Mapping[tuple[str, VenueCode], L2BookTop],
        portfolio: PortfolioRiskSnapshot,
        market_status: Literal["open", "closed", "holiday", "halted", "stale", "unknown"] = "open",
        db: Database | str | None = None,
    ) -> tuple[PortfolioRiskSnapshot, list[OmsOrderEvent], list[RevalidationResult]]:
        if self.execution_port.mode in ("forward_paper", "shadow_live", "live_broker") and not self.warmup_verified:
            raise ValidationError("Cannot execute forward/live orders before VAL-001 historical warmup calibration.")

        # Mandatory EXIT / SELL intents always execute BEFORE BUY intents!
        ordered = sorted(intents, key=lambda i: (0 if i.side == "SELL" else 1, i.client_order_id))
        state = portfolio
        events: list[OmsOrderEvent] = []
        revalidations: list[RevalidationResult] = []
        held = dict(state.held_shares)
        issuer_exp = dict(state.issuer_exposure_inr)
        sector_exp = dict(state.sector_exposure_inr)
        factor_exp = dict(state.factor_exposure_inr)
        dp_seen = set(state.dp_debited_today)
        position_sectors = dict(state.position_sectors)
        position_factors = {k: dict(v) for k, v in state.position_factor_exposures.items()}
        position_issuers = dict(state.position_issuers)
        position_cost_basis: dict[tuple[str, VenueCode], Decimal] = {
            k: _q2(v) for k, v in state.held_cost_basis_inr.items()
        }
        reserved_cash = Decimal("0.00")
        reserved_issuer: dict[str, Decimal] = {}
        reserved_sector: dict[str, Decimal] = {}
        reserved_factor: dict[str, Decimal] = {}

        for intent in ordered:
            quote = quotes.get((intent.security_id, intent.venue))
            planned_px = intent.limit_price or (quote.ltp if quote else Decimal("1.00"))
            action_key = market_digest(("intent", intent.client_order_id))
            reval = revalidate_pending_action(
                mission_id=mission_id,
                action_key=action_key,
                queued_at=intent.decision_ts,
                decision_ts=intent.decision_ts,
                market_status=market_status,
                planned_price=planned_px,
                live_quote=quote,
                horizon=intent.horizon,
                max_quote_age_seconds=self.risk_engine.ceilings.max_quote_age_seconds,
                is_exit=(intent.side == "SELL"),
                db=db,
            )
            revalidations.append(reval)
            if reval.verdict != "accept" or quote is None:
                continue

            risk = self.risk_engine.evaluate(intent, quote, state)
            if risk.allowed and intent.side == "BUY":
                # A packet/DB supplied sector/factor cap map is treated as canonical
                # initial state, then updated alongside per-position metadata below.
                order_key = (intent.security_id, intent.venue)
                projected_issuer = _q2(state.issuer_exposure_inr.get(intent.issuer, Decimal("0")) + reserved_issuer.get(intent.issuer, Decimal("0")) + risk.estimated_outlay_inr)
                if projected_issuer > self.risk_engine.ceilings.max_issuer_inr:
                    risk = RiskDecision(False, "issuer_batch_reservation_exceeded", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                projected_sector = _q2(state.sector_exposure_inr.get(intent.sector, Decimal("0")) + reserved_sector.get(intent.sector, Decimal("0")) + risk.estimated_outlay_inr)
                if risk.allowed and projected_sector > self.risk_engine.ceilings.max_sector_inr:
                    risk = RiskDecision(False, "sector_batch_reservation_exceeded", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                if risk.allowed:
                    for factor, sensitivity in intent.factor_exposures.items():
                        if sensitivity == 0:
                            continue
                        reserved_factor.setdefault(factor, Decimal("0.00"))
                        factor_limit = self.risk_engine.ceilings.factor_caps_inr.get(factor)
                        projected_factor = _q2(state.factor_exposure_inr.get(factor, Decimal("0")) + reserved_factor.get(factor, Decimal("0")) + risk.estimated_outlay_inr * abs(sensitivity))
                        if factor_limit is not None and projected_factor > factor_limit:
                            risk = RiskDecision(False, f"factor_batch_reservation_exceeded:{factor}", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                            break
                open_positions = {k for k, q in held.items() if q > 0}
                if order_key not in open_positions and len(open_positions) >= self.max_open_positions:
                    risk = RiskDecision(False, "max_open_positions_exceeded", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                if risk.allowed and order_key not in open_positions:
                    sector_positions = sum(
                        1 for k in open_positions if position_sectors.get(k) == intent.sector
                    )
                    if sector_positions >= self.max_open_sector_positions:
                        risk = RiskDecision(False, "max_open_sector_positions_exceeded", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                if risk.allowed and order_key in open_positions:
                    existing_issuer = position_issuers.get(order_key)
                    existing_sector = position_sectors.get(order_key)
                    if existing_issuer and existing_issuer != intent.issuer:
                        risk = RiskDecision(False, "issuer_identity_conflict_for_held_position", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                    if risk.allowed and existing_sector and existing_sector != intent.sector:
                        risk = RiskDecision(False, "sector_identity_conflict_for_held_position", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                # Reserve cash for this batch's accepted BUYs before testing the next
                # BUY, so multiple candidates cannot all spend the same settled balance.
                if risk.allowed:
                    projected_reserved = _q2(reserved_cash + risk.estimated_outlay_inr)
                    spendable = max(Decimal("0.00"), state.settled_cash_inr - self.risk_engine.ceilings.cash_buffer_inr)
                    if projected_reserved > spendable:
                        risk = RiskDecision(False, "cash_reservation_exceeded", risk.estimated_outlay_inr, risk.estimated_charges_inr)
                    else:
                        reserved_cash = projected_reserved
                        reserved_issuer[intent.issuer] = _q2(reserved_issuer.get(intent.issuer, Decimal("0")) + risk.estimated_outlay_inr)
                        reserved_sector[intent.sector] = _q2(reserved_sector.get(intent.sector, Decimal("0")) + risk.estimated_outlay_inr)
                        for fac, sensitivity in intent.factor_exposures.items():
                            if sensitivity == 0:
                                continue
                            reserved_factor[fac] = _q2(reserved_factor.get(fac, Decimal("0")) + risk.estimated_outlay_inr * abs(sensitivity))
            if not risk.allowed:
                blocked = OmsOrderEvent(
                    oms_event_id=market_digest(("oms-risk-block", intent.client_order_id, risk.reason)),
                    experiment_id=intent.experiment_id,
                    book_id=intent.book_id,
                    client_order_id=intent.client_order_id,
                    execution_mode=self.execution_port.mode,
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
                    status="BLOCKED_RISK",
                    broker_order_id=None,
                    sebi_ops_count=0,
                    static_ip_verified=(self.execution_port.mode == "live_broker"),
                    decision_ts=intent.decision_ts,
                    reason=risk.reason,
                )
                events.append(blocked)
                if db is not None:
                    persist_oms_order_event(db, blocked)
                continue

            debit_dp = intent.side == "SELL" and intent.horizon != "intraday_15m" and intent.security_id not in dp_seen
            ev = self.execution_port.execute_order(intent, quote, debit_dp=debit_dp)
            if ev.side == "BUY":
                reserved_cash = _q2(max(Decimal("0.00"), reserved_cash - risk.estimated_outlay_inr))
                reserved_issuer[intent.issuer] = _q2(max(Decimal("0.00"), reserved_issuer.get(intent.issuer, Decimal("0")) - risk.estimated_outlay_inr))
                reserved_sector[intent.sector] = _q2(max(Decimal("0.00"), reserved_sector.get(intent.sector, Decimal("0")) - risk.estimated_outlay_inr))
                for fac, sensitivity in intent.factor_exposures.items():
                    if sensitivity == 0:
                        continue
                    reserved_factor[fac] = _q2(max(Decimal("0.00"), reserved_factor.get(fac, Decimal("0")) - risk.estimated_outlay_inr * abs(sensitivity)))
                if ev.filled_quantity > 0 and ev.average_fill_price is not None:
                    actual_outlay = _q2(ev.average_fill_price * ev.filled_quantity + ev.charges_inr)
                    reserved_cash = _q2(reserved_cash + actual_outlay)
                    reserved_issuer[intent.issuer] = _q2(reserved_issuer.get(intent.issuer, Decimal("0")) + ev.average_fill_price * ev.filled_quantity)
                    reserved_sector[intent.sector] = _q2(reserved_sector.get(intent.sector, Decimal("0")) + ev.average_fill_price * ev.filled_quantity)
                    for fac, sensitivity in intent.factor_exposures.items():
                        reserved_factor[fac] = _q2(reserved_factor.get(fac, Decimal("0")) + ev.average_fill_price * ev.filled_quantity * abs(sensitivity))
            if ev.side != "SELL" or ev.filled_quantity <= 0 or ev.average_fill_price is None:
                events.append(ev)
                if db is not None:
                    persist_oms_order_event(db, ev)

            if ev.filled_quantity > 0 and ev.average_fill_price is not None:
                gross = _q2(ev.average_fill_price * ev.filled_quantity)
                key = (intent.security_id, intent.venue)
                if intent.side == "SELL":
                    # Sale proceeds land in T+1 unsettled cash — NOT settled_cash_inr.
                    net_proceeds = _q2(gross - ev.charges_inr)
                    prior_cost_basis = position_cost_basis.get(key, Decimal("0.00"))
                    avg_cost = _q2(prior_cost_basis / max(1, held.get(key, ev.filled_quantity)))
                    realized_delta = _q2(net_proceeds - avg_cost * ev.filled_quantity)
                    ev = replace(ev, realized_pnl_delta_inr=realized_delta)
                    events.append(ev)
                    if db is not None:
                        persist_oms_order_event(db, ev)
                    prior_cost_basis = max(Decimal("0.00"), _q2(prior_cost_basis - avg_cost * ev.filled_quantity))
                    if ev.filled_quantity < held.get(key, ev.filled_quantity):
                        position_cost_basis[key] = prior_cost_basis
                    else:
                        position_cost_basis.pop(key, None)
                    prev_qty = max(1, held.get(key, ev.filled_quantity))
                    rem_qty = max(0, prev_qty - ev.filled_quantity)
                    held[key] = rem_qty
                    prior_sector = position_sectors.get(key, intent.sector)
                    prior_factors = position_factors.get(key, dict(intent.factor_exposures))
                    prior_issuer = position_issuers.get(key, intent.issuer)
                    if rem_qty == 0:
                        position_sectors.pop(key, None)
                        position_factors.pop(key, None)
                        position_issuers.pop(key, None)
                        issuer_exp.pop(prior_issuer, None)
                    else:
                        position_sectors[key] = prior_sector
                        position_factors[key] = prior_factors
                        position_issuers[key] = prior_issuer
                        issuer_exp[prior_issuer] = max(
                            Decimal("0.00"), _q2(issuer_exp.get(prior_issuer, Decimal("0")) - gross)
                        )
                    if rem_qty == 0:
                        if not any(held.get(k, 0) > 0 and position_sectors.get(k) == prior_sector for k in held):
                            sector_exp.pop(prior_sector, None)
                        elif all(position_cost_basis.get(k, Decimal("0.00")) == 0 for k in held if held.get(k, 0) > 0 and position_sectors.get(k) == prior_sector):
                            sector_exp.pop(prior_sector, None)
                        else:
                            remaining_sector_gross = sum(
                                (position_cost_basis.get(k, Decimal("0.00"))
                                 for k in held if held.get(k, 0) > 0 and position_sectors.get(k) == prior_sector),
                                Decimal("0.00"),
                            )
                            sector_exp[prior_sector] = _q2(remaining_sector_gross)
                    else:
                        sector_exp[prior_sector] = max(
                            Decimal("0.00"), _q2(sector_exp.get(prior_sector, Decimal("0")) - gross)
                        )
                    if rem_qty == 0:
                        position_factors.pop(key, None)
                        for fac in set(factor_exp) | set(prior_factors):
                            if not any(
                                held.get(k, 0) > 0
                                and k in position_factors
                                and position_factors[k].get(fac, Decimal("0")) != 0
                                for k in held
                            ):
                                factor_exp.pop(fac, None)
                            else:
                                remaining_factor = sum(
                                    (_q2(position_cost_basis.get(k, Decimal("0.00")))
                                     * abs(position_factors.get(k, {}).get(fac, Decimal("0")))
                                     for k in held if held.get(k, 0) > 0 and fac in position_factors.get(k, {})),
                                    Decimal("0.00"),
                                )
                                if remaining_factor == Decimal("0.00"):
                                    factor_exp.pop(fac, None)
                                else:
                                    factor_exp[fac] = _q2(remaining_factor)
                    else:
                        for fac, sens in prior_factors.items():
                            factor_exp[fac] = max(
                                Decimal("0.00"),
                                _q2(factor_exp.get(fac, Decimal("0")) - _q2(gross * abs(sens))),
                            )
                        if rem_qty == 0:
                            position_factors.pop(key, None)
                    if debit_dp:
                        dp_seen.add(intent.security_id)
                    state = replace(
                        state,
                        unsettled_t1_cash_inr=_q2(state.unsettled_t1_cash_inr + net_proceeds),
                        held_shares=dict(held),
                        held_cost_basis_inr=dict(position_cost_basis),
                        position_issuers=dict(position_issuers),
                        position_sectors=dict(position_sectors),
                        position_factor_exposures={k: dict(v) for k, v in position_factors.items()},
                        issuer_exposure_inr=dict(issuer_exp),
                        sector_exposure_inr=dict(sector_exp),
                        factor_exposure_inr=dict(factor_exp),
                        dp_debited_today=frozenset(dp_seen),
                    )
                else:
                    # BUY deducts from settled_cash_inr immediately and updates exposures
                    total_cost = _q2(gross + ev.charges_inr)
                    held[key] = held.get(key, 0) + ev.filled_quantity
                    position_cost_basis[key] = _q2(position_cost_basis.get(key, Decimal("0.00")) + gross)
                    issuer_exp[intent.issuer] = _q2(issuer_exp.get(intent.issuer, Decimal("0")) + gross)
                    position_issuers[key] = intent.issuer
                    sector_exp[intent.sector] = _q2(sector_exp.get(intent.sector, Decimal("0")) + gross)
                    position_sectors[key] = intent.sector
                    position_factors[key] = dict(intent.factor_exposures)
                    for fac, sens in intent.factor_exposures.items():
                        factor_exp[fac] = _q2(
                            factor_exp.get(fac, Decimal("0")) + _q2(gross * abs(sens))
                        )
                        reserved_factor[fac] = _q2(max(
                            Decimal("0.00"), reserved_factor.get(fac, Decimal("0"))
                            - risk.estimated_outlay_inr * abs(sens)
                            + gross * abs(sens),
                        ))
                    state = replace(
                        state,
                        settled_cash_inr=_q2(state.settled_cash_inr - total_cost),
                        held_shares=dict(held),
                        held_cost_basis_inr=dict(position_cost_basis),
                        position_issuers=dict(position_issuers),
                        position_sectors=dict(position_sectors),
                        position_factor_exposures={k: dict(v) for k, v in position_factors.items()},
                        issuer_exposure_inr=dict(issuer_exp),
                        sector_exposure_inr=dict(sector_exp),
                        factor_exposure_inr=dict(factor_exp),
                    )

        return state, events, revalidations


# ============================================================================
# WORKFLOW 4: Post-Market Settlement, Slippage, MAE/MFE & Shadow Attribution
# ============================================================================


@dataclass(frozen=True)
class ExecutedTradeOutcome:
    client_order_id: str
    security_id: str
    venue: VenueCode
    horizon: HorizonKind
    regime: str
    quantity: int
    expected_entry_price: Decimal
    actual_entry_price: Decimal
    exit_price: Decimal
    intraday_low_price: Decimal
    intraday_high_price: Decimal
    predicted_win_prob: Decimal
    thesis_driver: str  # e.g., "momentum_breakout", "filing_margin_expansion"


@dataclass(frozen=True)
class TradeAttributionReport:
    client_order_id: str
    security_id: str
    net_pnl_inr: Decimal
    total_charges_inr: Decimal
    entry_slippage_bps: Decimal
    mae_bps: Decimal  # Maximum Adverse Excursion
    mfe_bps: Decimal  # Maximum Favorable Excursion
    brier_error: Decimal
    won: bool
    regime: str
    lesson_summary: str


@dataclass(frozen=True)
class CounterfactualShadowScore:
    security_id: str
    venue: VenueCode
    rejection_source: Literal["critic_veto", "risk_cap", "shortlist_cap"]
    hypothetical_net_pnl_inr: Decimal
    filter_helped: bool


class PostMarketSettlementAndAttributionWorkflow:
    """Runs after NSE/BSE market close (16:15 IST) to score real fills and skipped shadow picks."""

    def evaluate_trade(self, trade: ExecutedTradeOutcome) -> TradeAttributionReport:
        entry_turnover = _q2(trade.actual_entry_price * trade.quantity)
        exit_turnover = _q2(trade.exit_price * trade.quantity)
        buy_fee = compute_indian_charges(
            turnover_inr=entry_turnover,
            venue=trade.venue,
            side="BUY",
            horizon=trade.horizon,
            debit_dp=False,
        )["total"]
        sell_fee = compute_indian_charges(
            turnover_inr=exit_turnover,
            venue=trade.venue,
            side="SELL",
            horizon=trade.horizon,
            debit_dp=trade.horizon != "intraday_15m",
        )["total"]
        total_charges = _q2(buy_fee + sell_fee)
        net_pnl = _q2(exit_turnover - entry_turnover - total_charges)

        slippage_bps = _q2(
            (trade.actual_entry_price - trade.expected_entry_price)
            * Decimal("10000")
            / trade.expected_entry_price
        )
        mae_bps = _q2(
            max(Decimal("0"), trade.actual_entry_price - trade.intraday_low_price)
            * Decimal("10000")
            / trade.actual_entry_price
        )
        mfe_bps = _q2(
            max(Decimal("0"), trade.intraday_high_price - trade.actual_entry_price)
            * Decimal("10000")
            / trade.actual_entry_price
        )
        won = net_pnl > Decimal("0")
        outcome_val = Decimal("1") if won else Decimal("0")
        brier = (trade.predicted_win_prob - outcome_val) ** 2
        brier_q = brier.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)

        verdict_tag = "WIN" if won else "LOSS"
        lesson = (
            f"[{verdict_tag} | regime={trade.regime} | driver={trade.thesis_driver}] "
            f"{trade.security_id} net={net_pnl} INR (charges={total_charges}, "
            f"slip={slippage_bps}bps, MAE={mae_bps}bps, MFE={mfe_bps}bps)."
        )
        return TradeAttributionReport(
            client_order_id=trade.client_order_id,
            security_id=trade.security_id,
            net_pnl_inr=net_pnl,
            total_charges_inr=total_charges,
            entry_slippage_bps=slippage_bps,
            mae_bps=mae_bps,
            mfe_bps=mfe_bps,
            brier_error=brier_q,
            won=won,
            regime=trade.regime,
            lesson_summary=lesson,
        )

    def score_counterfactual_skip(
        self,
        *,
        security_id: str,
        venue: VenueCode,
        horizon: HorizonKind,
        rejection_source: Literal["critic_veto", "risk_cap", "shortlist_cap"],
        notional_inr: Decimal,
        entry_price: Decimal,
        settled_exit_price: Decimal,
    ) -> CounterfactualShadowScore:
        qty = max(1, int(notional_inr // entry_price))
        in_turn = _q2(entry_price * qty)
        out_turn = _q2(settled_exit_price * qty)
        fees = (
            compute_indian_charges(
                turnover_inr=in_turn, venue=venue, side="BUY", horizon=horizon, debit_dp=False
            )["total"]
            + compute_indian_charges(
                turnover_inr=out_turn,
                venue=venue,
                side="SELL",
                horizon=horizon,
                debit_dp=horizon != "intraday_15m",
            )["total"]
        )
        hypo_net = _q2(out_turn - in_turn - fees)
        return CounterfactualShadowScore(
            security_id=security_id,
            venue=venue,
            rejection_source=rejection_source,
            hypothetical_net_pnl_inr=hypo_net,
            filter_helped=(hypo_net <= Decimal("0")),
        )


# ============================================================================
# WORKFLOW 5: Autonomous Algorithm Self-Improvement & Auto-Rollback Arena
# ============================================================================


@dataclass(frozen=True)
class ModelArenaMetrics:
    version_id: str
    trial_id: str
    settled_trades: int
    net_return_bps: Decimal
    brier_score: Decimal
    deflated_sharpe: Decimal
    max_drawdown_bps: Decimal


@dataclass(frozen=True)
class ObjectivePromotionCriteria:
    """Mathematical gates enabling safe zero-click autonomous Champion promotion & rollback."""

    min_settled_trades: int = 30
    min_net_edge_improvement_bps: Decimal = Decimal("15.0")
    min_deflated_sharpe: Decimal = Decimal("0.50")
    max_brier_degradation: Decimal = Decimal("0.005000")
    max_allowed_drawdown_bps: Decimal = Decimal("300.0")
    # Live auto-rollback triggers
    live_rollback_drawdown_bps: Decimal = Decimal("350.0")
    live_rollback_slippage_bps: Decimal = Decimal("35.0")


@dataclass(frozen=True)
class ChampionBindingRecord:
    experiment_id: str
    book_id: str
    generation: int
    champion_version: str
    previous_champion_version: str | None
    promotion_source: Literal[
        "bootstrap",
        "objective_auto_gate",
        "human_review",
        "auto_drift_rollback",
        "manual_rollback",
    ]
    trial_id: str | None
    settled_trades: int
    net_edge_bps: Decimal
    deflated_sharpe: Decimal
    brier_score: Decimal
    max_drawdown_bps: Decimal
    reason: str


class AutonomousSkillArenaWorkflow:
    """Evaluates Challengers nightly/weekend, auto-promotes winners, and auto-rolls back on drift."""

    def __init__(self, criteria: ObjectivePromotionCriteria | None = None) -> None:
        self.criteria = criteria or ObjectivePromotionCriteria()
        # Settled-only bandit arm posterior scores: arm_name -> [count, cumulative_net_bps]
        # Strategy/prompt edits remain candidates until a distinct validated evaluation gate accepts them.
        self.bandit_arms: dict[str, tuple[int, Decimal]] = {}

    def update_bandit_arm_from_settled(
        self,
        *,
        arm_name: str,
        net_return_bps: Decimal,
        is_settled: bool,
    ) -> bool:
        """Update contextual/Thompson arm strictly on settled net-of-cost outcomes."""
        if not is_settled:
            return False
        count, total = self.bandit_arms.get(arm_name, (0, Decimal("0.00")))
        self.bandit_arms[arm_name] = (count + 1, _q2(total + net_return_bps))
        return True

    def select_best_bandit_arm(self, candidates: Sequence[str]) -> str:
        if not candidates:
            raise ValidationError("Bandit requires at least one candidate arm.")
        # Shrinkage mean with optimistic exploration bonus for low-count arms
        best_arm = candidates[0]
        best_score = Decimal("-999999")
        for arm in candidates:
            count, total = self.bandit_arms.get(arm, (0, Decimal("0")))
            shrunk_mean = total / Decimal(count + 5)
            bonus = Decimal("20") / Decimal(count + 1)
            score = shrunk_mean + bonus
            if score > best_score:
                best_score = score
                best_arm = arm
        return best_arm

    def bootstrap_champion(
        self,
        *,
        experiment_id: str,
        book_id: str,
        initial_version: str,
        metrics: ModelArenaMetrics,
        db: Database | str | None = None,
    ) -> ChampionBindingRecord:
        record = ChampionBindingRecord(
            experiment_id=experiment_id,
            book_id=book_id,
            generation=0,
            champion_version=initial_version,
            previous_champion_version=None,
            promotion_source="bootstrap",
            trial_id=metrics.trial_id,
            settled_trades=metrics.settled_trades,
            net_edge_bps=metrics.net_return_bps,
            deflated_sharpe=metrics.deflated_sharpe,
            brier_score=metrics.brier_score,
            max_drawdown_bps=metrics.max_drawdown_bps,
            reason="initial_warmup_champion",
        )
        if db is not None:
            self._persist_binding(db, record)
        return record

    def evaluate_and_auto_promote(
        self,
        *,
        current_binding: ChampionBindingRecord,
        champion_metrics: ModelArenaMetrics,
        challenger_metrics: ModelArenaMetrics,
        db: Database | str | None = None,
    ) -> tuple[bool, str, ChampionBindingRecord]:
        """Automatically promote Challenger if all objective mathematical gates pass."""
        c = self.criteria
        edge_delta = _q2(challenger_metrics.net_return_bps - champion_metrics.net_return_bps)

        if challenger_metrics.settled_trades < c.min_settled_trades:
            return False, "insufficient_settled_trades", current_binding
        if edge_delta < c.min_net_edge_improvement_bps or challenger_metrics.net_return_bps <= Decimal("0"):
            return False, "insufficient_net_edge_over_champion", current_binding
        if challenger_metrics.deflated_sharpe < c.min_deflated_sharpe:
            return False, "deflated_sharpe_below_gate", current_binding
        if challenger_metrics.brier_score > champion_metrics.brier_score + c.max_brier_degradation:
            return False, "brier_calibration_degraded", current_binding
        if challenger_metrics.max_drawdown_bps > c.max_allowed_drawdown_bps:
            return False, "max_drawdown_exceeded_gate", current_binding

        promoted = ChampionBindingRecord(
            experiment_id=current_binding.experiment_id,
            book_id=current_binding.book_id,
            generation=current_binding.generation + 1,
            champion_version=challenger_metrics.version_id,
            previous_champion_version=current_binding.champion_version,
            promotion_source="objective_auto_gate",
            trial_id=challenger_metrics.trial_id,
            settled_trades=challenger_metrics.settled_trades,
            net_edge_bps=edge_delta,
            deflated_sharpe=challenger_metrics.deflated_sharpe,
            brier_score=challenger_metrics.brier_score,
            max_drawdown_bps=challenger_metrics.max_drawdown_bps,
            reason=f"auto_promoted:edge_delta=+{edge_delta}bps,DSR={challenger_metrics.deflated_sharpe}",
        )
        if db is not None:
            self._persist_binding(db, promoted)
        return True, "auto_promoted", promoted

    def check_live_drift_and_auto_rollback(
        self,
        *,
        current_binding: ChampionBindingRecord,
        rolling_live_drawdown_bps: Decimal,
        rolling_live_slippage_bps: Decimal,
        fallback_brier: Decimal = Decimal("0.200000"),
        db: Database | str | None = None,
    ) -> tuple[bool, str, ChampionBindingRecord]:
        """Automatically revert to previous_champion_version if live drawdown or slippage spikes."""
        if current_binding.previous_champion_version is None:
            return False, "no_previous_champion_to_rollback", current_binding

        breach_reasons: list[str] = []
        if rolling_live_drawdown_bps >= self.criteria.live_rollback_drawdown_bps:
            breach_reasons.append(f"live_drawdown={rolling_live_drawdown_bps}bps")
        if rolling_live_slippage_bps >= self.criteria.live_rollback_slippage_bps:
            breach_reasons.append(f"live_slippage={rolling_live_slippage_bps}bps")

        if not breach_reasons:
            return False, "live_metrics_healthy", current_binding

        reason = "auto_rollback:" + ",".join(breach_reasons)
        reverted = ChampionBindingRecord(
            experiment_id=current_binding.experiment_id,
            book_id=current_binding.book_id,
            generation=current_binding.generation + 1,
            champion_version=current_binding.previous_champion_version,
            previous_champion_version=current_binding.champion_version,
            promotion_source="auto_drift_rollback",
            trial_id=None,
            settled_trades=current_binding.settled_trades,
            net_edge_bps=Decimal("0.00"),
            deflated_sharpe=Decimal("0.00"),
            brier_score=fallback_brier,
            max_drawdown_bps=rolling_live_drawdown_bps,
            reason=reason,
        )
        if db is not None:
            self._persist_binding(db, reverted)
        return True, reason, reverted

    @staticmethod
    def _persist_binding(db: Database | str, rec: ChampionBindingRecord) -> None:
        with transaction(db) as conn:
            conn.execute(
                """
                INSERT INTO research_v1.active_champion_bindings (
                    experiment_id, book_id, generation, champion_version,
                    previous_champion_version, promotion_source, trial_id,
                    settled_trades, net_edge_bps, deflated_sharpe, brier_score,
                    max_drawdown_bps, binding
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    rec.experiment_id,
                    rec.book_id,
                    rec.generation,
                    rec.champion_version,
                    rec.previous_champion_version,
                    rec.promotion_source,
                    rec.trial_id,
                    rec.settled_trades,
                    rec.net_edge_bps,
                    rec.deflated_sharpe,
                    rec.brier_score,
                    rec.max_drawdown_bps,
                    Jsonb(
                        {
                            "champion_version": rec.champion_version,
                            "previous_champion_version": rec.previous_champion_version,
                            "promotion_source": rec.promotion_source,
                            "reason": rec.reason,
                        }
                    ),
                ),
            )
