"""Open-World Continuous Cognitive Virtual Trading Runtime (NSE + BSE + MCX).

Replaces static watchlists and 15-minute sleeps with:
- Dynamic Exchange Master auto-discovery (~5,700+ NSE Equities, BSE Equities & MCX Commodities)
- Continuous 2.5-second background radar sweep + instant 2.5s GTT stop/target monitoring
- 60-day Stability Profiler + self-training Walk-Forward LightGBM probability calibration (VAL-001)
- 1024-D VIO Titan semantic pgvector RAG + Bull-vs-Bear -> Critic Thesis Cards (agent_hypotheses)
- Dynamic Intraday -> Swing horizon promotion (position_horizon_transitions)
- Real live-price Counterfactual Shadow-Skip scoring, LinUCB Bandit sizing & Playbook Evolution (0024)
- LinUCB feedback rebuilt from paper fills, credited to the entry policy at T+1 roll.
  Legacy positions without their original decision context are not used for training.
- Broker-terminal Search, Live Multi-TF Candlestick Chart + L2 Depth & On-Demand AI Analysis APIs
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json
import logging
import os
from pathlib import Path
from time import monotonic
from threading import Event, Lock, Thread
import time
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import JSONResponse
import httpx
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

from .api import bearer_guard, configure_local_api
from .autonomous_workflows import (
    AutonomousSkillArenaWorkflow,
    CandidateMarketRow,
    CriticHook,
    ExecutedTradeOutcome,
    ExecutionRouterWorkflow,
    MarketClockScheduler,
    PostMarketSettlementAndAttributionWorkflow,
    RollingSignalAndResearchWorkflow,
)
from .broker_oms import (
    HorizonKind,
    L2BookTop,
    OmsOrderEvent,
    OrderIntent,
    OwnerRiskCeilings,
    PaperL2ExecutionAdapter,
    PortfolioRiskSnapshot,
    PreTradeHardRiskEngine,
    VenueCode,
    _q2,
    compute_indian_charges,
)
from .contextual_bandit import BanditArm, BanditDecision, SeededLinUCB
from .db_config import connection_dsn
from .historical_market import RateLimiter, UpstoxAnalyticsCollector
from .live_secondary_brain import (
    LiveSecondaryBrain,
    MultiBarTechnicals,
    compute_candle_technicals,
    evaluate_bull_bear_thesis,
    evaluate_position_lifecycle,
)
from .market import market_digest, market_json
from .market_records import IST
from .market_snapshot import SourcePolicy
from .open_world_scanner import (
    InstrumentRecord,
    LiveRadarPulseRow,
    OpenWorldInstrumentCatalog,
    StabilityAndQuantProfile,
    WalkForwardLightGBMModel,
    fetch_chart_candles,
    infer_indian_sector,
    profile_instrument_stability_and_quant,
)
from .research_contracts import FamilyCoverage
from .research_pool import transaction
from .simulator import ValidationError


@dataclass
class _BanditTrade:
    decision: BanditDecision
    cost_inr: Decimal
    net_inr: Decimal


# Retained strictly as a minimal fixture constant for offline unit test imports
DEFAULT_NSE_WATCHLIST: tuple[dict[str, str], ...] = (
    {"security_id": "INE002A01018", "venue": "NSE", "symbol": "RELIANCE", "issuer": "Reliance Industries", "sector": "Energy"},
    {"security_id": "INE090A01021", "venue": "NSE", "symbol": "ICICIBANK", "issuer": "ICICI Bank", "sector": "Banking"},
)


class VirtualMissionActionBody(BaseModel):
    action: Literal["arm", "pause", "stop", "refresh_session"]
    mission_id: str = "virtual-nse-live"
    expected_generation: int = Field(default=0, ge=0)


class AnalyzeInstrumentBody(BaseModel):
    instrument_key: str = Field(min_length=3, max_length=64)


def parse_upstox_full_quotes_to_candidates(
    payload: Mapping[str, Any],
    watchlist: Sequence[Mapping[str, str]],
    *,
    decision_ts: datetime,
    daily_candles_by_key: Mapping[str, Sequence[Sequence[Any]]] | None = None,
    intraday_candles_by_key: Mapping[str, Sequence[Sequence[Any]]] | None = None,
    tech_out: dict[tuple[str, VenueCode], MultiBarTechnicals] | None = None,
    stability_out: dict[tuple[str, VenueCode], StabilityAndQuantProfile] | None = None,
    lgbm_model: WalkForwardLightGBMModel | None = None,
    require_real_l2_depth: bool = False,
) -> list[CandidateMarketRow]:
    """Convert Upstox /v2/market-quote/quotes payload into CandidateMarketRows."""
    data = payload.get("data")
    if not isinstance(data, Mapping):
        raise ValidationError("Upstox quote payload missing data map.")

    by_isin = {item["security_id"]: item for item in watchlist}
    by_sym = {f"{item['segment'] if 'segment' in item else item['venue'] + '_EQ'}:{item['symbol']}": item for item in watchlist}
    by_pipe = {
        (item.get("instrument_key") or f"{item['venue']}_EQ|{item['security_id']}"): item
        for item in watchlist
    }

    candidates: list[CandidateMarketRow] = []
    for raw_key, quote_obj in data.items():
        if not isinstance(quote_obj, Mapping):
            continue
        tok_str = str(quote_obj.get("instrument_token", ""))
        meta = (
            by_pipe.get(raw_key)
            or by_pipe.get(tok_str)
            or by_sym.get(raw_key)
            or by_isin.get(tok_str.split("|")[-1])
        )
        if meta is None:
            continue

        ltp_raw = quote_obj.get("last_price")
        if ltp_raw is None:
            continue
        ltp = _q2(Decimal(str(ltp_raw)))
        if ltp <= 0:
            continue

        depth = quote_obj.get("depth") or {}
        buy_levels = depth.get("buy") if isinstance(depth, Mapping) else None
        sell_levels = depth.get("sell") if isinstance(depth, Mapping) else None
        has_real_buy = (
            isinstance(buy_levels, list)
            and bool(buy_levels)
            and Decimal(str(buy_levels[0].get("price") or 0)) > 0
            and int(buy_levels[0].get("quantity") or 0) > 0
        )
        has_real_sell = (
            isinstance(sell_levels, list)
            and bool(sell_levels)
            and Decimal(str(sell_levels[0].get("price") or 0)) > 0
            and int(sell_levels[0].get("quantity") or 0) > 0
        )

        if has_real_buy and has_real_sell:
            bid = _q2(Decimal(str(buy_levels[0]["price"])))  # type: ignore[index]
            bid_qty = int(buy_levels[0]["quantity"])  # type: ignore[index]
            ask = max(bid, _q2(Decimal(str(sell_levels[0]["price"]))))  # type: ignore[index]
            ask_qty = int(sell_levels[0]["quantity"])  # type: ignore[index]
        elif require_real_l2_depth:
            # No synthetic L2 depth in strict live mode: zero depth blocks simulated fills cleanly
            bid = ltp
            ask = ltp
            bid_qty = 0
            ask_qty = 0
        else:
            bid = max(Decimal("0.05"), _q2(ltp - Decimal("0.05")))
            ask = max(bid, _q2(ltp + Decimal("0.05")))
            bid_qty = 250
            ask_qty = 250

        ohlc = quote_obj.get("ohlc") if isinstance(quote_obj.get("ohlc"), Mapping) else {}
        live_ohlc = quote_obj.get("live_ohlc") if isinstance(quote_obj.get("live_ohlc"), Mapping) else {}
        prev_ohlc = quote_obj.get("prev_ohlc") if isinstance(quote_obj.get("prev_ohlc"), Mapping) else {}
        ref_px = Decimal(
            str(ohlc.get("open") or live_ohlc.get("open") or prev_ohlc.get("close") or ltp)
        )
        intraday_ret_bps = (
            _q2((ltp - ref_px) * Decimal("10000") / ref_px) if ref_px > 0 else Decimal("0")
        )
        volume = max(1, int(quote_obj.get("volume") or live_ohlc.get("volume") or 100_000))
        adv_inr = _q2(ltp * Decimal(volume))

        v_raw = str(meta.get("venue", "NSE")).upper()
        venue: VenueCode = "MCX" if v_raw == "MCX" else ("BSE" if v_raw == "BSE" else "NSE")
        inst_key = str(meta.get("instrument_key") or f"{venue}_EQ|{meta['security_id']}")
        d_bars = (daily_candles_by_key or {}).get(inst_key) or ()
        i_bars = (intraday_candles_by_key or {}).get(inst_key) or ()

        atr_val: Decimal | None = None
        if d_bars:
            prof = profile_instrument_stability_and_quant(
                instrument_key=inst_key,
                symbol=str(meta.get("symbol") or meta["security_id"]),
                daily_candles=d_bars,
                intraday_candles=i_bars,
                live_ltp=ltp,
                live_open=ref_px,
                lgbm_model=lgbm_model,
            )
            projected_bps = prof.expected_1d_move_bps
            win_prob = prof.lgbm_win_prob
            atr_val = prof.atr14_bps
            if stability_out is not None:
                stability_out[(meta["security_id"], venue)] = prof
            if tech_out is not None:
                tech_out[(meta["security_id"], venue)] = compute_candle_technicals(
                    d_bars, live_ltp=ltp, live_open=ref_px
                )
        else:
            projected_bps = max(Decimal("-250"), min(Decimal("250"), _q2(intraday_ret_bps * Decimal("0.85"))))
            win_prob = (
                Decimal("0.62")
                if projected_bps >= Decimal("80")
                else (Decimal("0.54") if projected_bps > Decimal("0") else Decimal("0.38"))
            )

        l2 = L2BookTop(
            security_id=meta["security_id"],
            venue=venue,
            ltp=ltp,
            bid=bid,
            ask=ask,
            bid_qty=max(0, bid_qty),
            ask_qty=max(0, ask_qty),
            observed_at=decision_ts - timedelta(seconds=1),
            upper_circuit=(
                _q2(Decimal(str(quote_obj["upper_circuit_limit"])))
                if quote_obj.get("upper_circuit_limit")
                else None
            ),
            lower_circuit=(
                _q2(Decimal(str(quote_obj["lower_circuit_limit"])))
                if quote_obj.get("lower_circuit_limit")
                else None
            ),
        )
        candidates.append(
            CandidateMarketRow(
                security_id=meta["security_id"],
                venue=venue,
                issuer=str(meta.get("issuer") or meta.get("symbol") or meta["security_id"]),
                sector=str(meta.get("sector") or meta.get("asset_class") or "Equity"),
                quote=l2,
                adv_turnover_inr=max(Decimal("10000000.00"), adv_inr),
                expected_gross_move_bps=projected_bps,
                ml_win_probability=win_prob,
                catalyst_urgency="high" if abs(intraday_ret_bps) >= Decimal("110") else "medium",
                instrument_key=inst_key,
                atr14_bps=atr_val,
            )
        )
    return candidates


class LiveVirtualTradingEngine:
    """Open-World Continuous 2.5s Radar + Multi-Angle Cognitive Virtual Trading Engine."""

    def __init__(
        self,
        *,
        mode: Literal["forward_paper", "shadow_live"] = "forward_paper",
        starting_cash_inr: Decimal = Decimal("100000.00"),
        quote_fetcher: Callable[[Sequence[Mapping[str, str]], datetime], tuple[str, list[CandidateMarketRow]]] | None = None,
        critic_hook: CriticHook | None = None,
        exit_review_hook: Callable[[str, str, VenueCode, Decimal, Decimal, datetime], tuple[bool, str]] | None = None,
        secondary_brain: LiveSecondaryBrain | None = None,
        tech_cache: dict[tuple[str, VenueCode], MultiBarTechnicals] | None = None,
        ai_route_label: str = "deterministic_only",
        checkpoint_dsn: str | None = None,
        watchlist: Sequence[Mapping[str, str]] = DEFAULT_NSE_WATCHLIST,
        upstox_token_path: Path | None = None,
        reader_token_path: Path | None = None,
        omniroute_api_base: str = "http://omniroute:20128/v1",
        omniroute_model_id: str = "vio/Default",
        enable_background_radar: bool = False,
        quote_timeout_seconds: float | None = None,
    ) -> None:
        self.mode = mode
        self._lock = Lock()
        self._cognitive_busy = Lock()
        self._trade_cycle_lock = Lock()
        self.mission_id = "virtual-nse-live"
        self.experiment_id = f"live-{mode}"
        self.book_id = "virtual-inr-100k"
        self.lifecycle_state: Literal["unarmed", "armed", "paused", "stopped"] = "unarmed"
        self.generation = 0
        self.last_phase = "inert_unarmed"
        self.watchlist = tuple(watchlist)
        self._quote_fetcher = quote_fetcher
        self._critic_hook = critic_hook
        self._exit_review_hook = exit_review_hook
        self.secondary_brain = secondary_brain
        self.tech_cache: dict[tuple[str, VenueCode], MultiBarTechnicals] = tech_cache if tech_cache is not None else {}
        self.stability_cache: dict[tuple[str, VenueCode], StabilityAndQuantProfile] = {}
        self.ai_route_label = ai_route_label
        self._checkpoint_dsn = checkpoint_dsn

        # Open-World Radar, LightGBM & LinUCB Bandit components
        self._upstox_token_path = upstox_token_path
        self._reader_token_path = reader_token_path
        self._quote_timeout_seconds = quote_timeout_seconds
        self._omniroute_api_base = omniroute_api_base.rstrip("/")
        self._omniroute_model_id = omniroute_model_id
        self._rate_limiter = RateLimiter()
        # A private single-flight lock prevents background radar and dashboard chart requests
        # from running overlapping slow candle downloads through the corporate relay.
        self._chart_lock = Lock()
        self._chart_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._chart_ttl_seconds = 15.0
        self._chart_timeout_seconds = 6.0
        self._ai_http = httpx.Client(timeout=httpx.Timeout(45.0, connect=5.0), trust_env=False)
        self.catalog = OpenWorldInstrumentCatalog()
        self.lgbm_model = WalkForwardLightGBMModel()
        self._last_bandit_context: tuple[float, ...] = (1.0, 0.5, 0.0, 1.2, 1.0)
        self.active_bandit_arm: BanditArm = "standard_research_single"
        self._bandit_trades: dict[tuple[str, VenueCode], _BanditTrade] = {}
        self._pending_rewards: dict[str, tuple[datetime, _BanditTrade]] = {}
        self.active_order_notional_inr: Decimal = Decimal("10000.00")
        self.active_playbook_version: str = "playbook-gen0-v1"
        self.active_playbook_rules: str = (
            "Favor CLEAN_BREAKOUT or STABLE_ACCUMULATION above VWAP with RVOL >= 1.2x; "
            "avoid chasing RSI > 76 without filing/news catalyst; promote winning intraday breakouts to swing before 15:00 IST."
        )
        self._playbook_gen: int = 0

        # Continuous 2.5s Radar state
        self._enable_bg_radar = enable_background_radar
        self._stop_event = Event()
        self._bg_thread: Thread | None = None
        self.radar_tick_count: int = 0
        self.sweep_cursor: int = 0
        self._last_feed_error_code: str | None = None
        self._last_feed_error_at: str | None = None
        self._last_persistence_error: str | None = None
        self._last_successful_feed_at: str | None = None
        self._last_success_monotonic: float | None = None
        self._source_health: dict[str, dict[str, Any]] = {}
        self._market_open_scans_completed: int = 0
        self._halt_requested: str | None = None
        self._status_snapshot: dict[str, Any] | None = None
        self.last_radar_tick_ts: str | None = None
        self.last_deep_cycle_ts: datetime | None = None
        self.radar_pulse_map: dict[str, LiveRadarPulseRow] = {}
        self.selected_chart_key: str = "NSE_EQ|INE018A01030"
        self.latest_l2_depth: dict[str, dict[str, Any]] = {}
        self.thesis_cards: list[dict[str, Any]] = []
        self.pending_shadow_skips: dict[tuple[str, VenueCode], dict[str, Any]] = {}
        self.shadow_stats: dict[str, Any] = {
            "evaluated_count": 0,
            "filter_helped_count": 0,
            "filter_saved_inr": "0.00",
            "missed_winner_inr": "0.00",
            "recent": [],
        }

        self.scheduler = MarketClockScheduler()
        self.screener = RollingSignalAndResearchWorkflow()
        self.router = ExecutionRouterWorkflow(
            risk_engine=PreTradeHardRiskEngine(OwnerRiskCeilings(max_capital_inr=starting_cash_inr)),
            execution_port=PaperL2ExecutionAdapter(mode),
            warmup_verified=True,
        )
        self.settlement_wf = PostMarketSettlementAndAttributionWorkflow()
        self.arena = AutonomousSkillArenaWorkflow()
        self._starting_cash_inr = starting_cash_inr
        self.portfolio = PortfolioRiskSnapshot(
            settled_cash_inr=starting_cash_inr,
            unsettled_t1_cash_inr=Decimal("0.00"),
            realized_today_pnl_inr=Decimal("0.00"),
            peak_equity_inr=starting_cash_inr,
            current_equity_inr=starting_cash_inr,
        )
        self._position_issuers: dict[tuple[str, VenueCode], str] = {}
        self._position_sectors: dict[tuple[str, VenueCode], str] = {}
        self._position_factors: dict[tuple[str, VenueCode], dict[str, Decimal]] = {}
        self._position_invested_cost: dict[tuple[str, VenueCode], Decimal] = {}
        self.held_stop_prices: dict[tuple[str, VenueCode], Decimal] = {}
        self.held_target_prices: dict[tuple[str, VenueCode], Decimal] = {}
        self.held_entry_prices: dict[tuple[str, VenueCode], Decimal] = {}
        self.held_horizons: dict[tuple[str, VenueCode], HorizonKind] = {}
        self.blotter: list[dict[str, Any]] = []
        self.latest_analysis_table: list[dict[str, Any]] = []
        self.settlement_reports: list[dict[str, Any]] = []
        self._last_t1_roll_date: date | None = None
        self._last_mark_prices: dict[tuple[str, VenueCode], Decimal] = {}
        self._mission_seeded = False
        if self._checkpoint_dsn:
            self._rehydrate_from_db()
        else:
            self._reset_learning()

    def _make_collector(
        self, today: date, *, timeout: float | None = None
    ) -> UpstoxAnalyticsCollector | None:
        if self._upstox_token_path is None or not self._upstox_token_path.is_file():
            return None
        pol = SourcePolicy(
            source_id="upstox-analytics",
            batch_id=f"live-{today.isoformat()}",
            data_class="historical",
            authorization_id="owner-upstox-semantic-v1",
            permitted_uses=("paper", "replay", "external_model"),
            prohibited_uses=("live_orders",),
            expires_at=None,
            universe="open-world-nse-bse-mcx",
            coverage=FamilyCoverage(market="partial", company="partial", participants="partial", macro="missing"),
        )
        return UpstoxAnalyticsCollector(
            pol,
            token_path=self._upstox_token_path,
            rate_limiter=self._rate_limiter,
            check_grant=lambda: None,
            timeout=(httpx.Timeout(timeout, connect=min(2.0, timeout)) if timeout is not None else httpx.Timeout(15.0, connect=3.0)),
        )

    def start_background_workers(self) -> None:
        if not self._enable_bg_radar or self._bg_thread is not None:
            return
        self._stop_event.clear()
        self._bg_thread = Thread(target=self._radar_loop, name="open-world-radar-2s", daemon=True)
        self._bg_thread.start()

    def stop_background_workers(self) -> None:
        self._stop_event.set()
        if self._bg_thread is not None:
            self._bg_thread.join(timeout=4.0)
            self._bg_thread = None

    def _radar_loop(self) -> None:
        """Continuous 2.5-second live market radar & instant stop-loss/shadow-eval daemon."""
        while not self._stop_event.is_set():
            try:
                now_ist = datetime.now(UTC).astimezone(IST)
                collector = self._make_collector(now_ist.date())
                if collector is not None:
                    self.catalog.ensure_loaded(collector, now_ist.date())
                    self._run_fast_2s_radar_tick(collector, now_ist)

                    phase = self.scheduler.resolve_phase(now_ist, lifecycle_state=self.lifecycle_state)
                due_deep = (
                    self.lifecycle_state == "armed"
                    and phase in ("continuous_signal_loop", "intraday_auto_square_off")
                    and (
                        self.last_deep_cycle_ts is None
                        or (now_ist - self.last_deep_cycle_ts).total_seconds() >= 42.0
                    )
                )
                if due_deep and not self._cognitive_busy.locked() and not self._trade_cycle_lock.locked():
                    Thread(
                        target=self._safe_async_cognitive_cycle,
                        args=(now_ist,),
                        daemon=True,
                    ).start()
            except Exception as exc:
                self._last_feed_error_code = type(exc).__name__
                self._last_feed_error_at = datetime.now(UTC).isoformat()
                logging.warning("Market radar tick failed (%s)", type(exc).__name__)
            self._stop_event.wait(2.5)

    def _safe_async_cognitive_cycle(self, ts: datetime) -> None:
        if not self._cognitive_busy.acquire(blocking=False):
            return
        try:
            self.last_deep_cycle_ts = ts
            self.run_live_virtual_cycle(now=ts)
        except Exception as exc:
            logging.error("Virtual trading cycle failed at %s (%s)", ts.isoformat(), type(exc).__name__)
        finally:
            self._cognitive_busy.release()

    def _run_fast_2s_radar_tick(self, collector: UpstoxAnalyticsCollector, now_ist: datetime) -> None:
        """Execute 1) priority L2 tick on held positions + selected chart, and 2) 180-stock market sweep."""
        # 1. Priority L2 depth & instant stop/target check on held positions + chart symbol
        with self._lock:
            held_keys = [
                f"{ven}_EQ|{sec}" if ven != "MCX" else f"MCX_FO|{sec.replace('MCX_', '')}"
                for (sec, ven), q in self.portfolio.held_shares.items()
                if q > 0
            ]
            chart_key = self.selected_chart_key

        priority_keys = list(dict.fromkeys([chart_key, *held_keys]))[:15]
        if priority_keys:
            try:
                q_resp = collector.request_json(
                    "GET",
                    "/v2/market-quote/quotes",
                    params={"instrument_key": ",".join(priority_keys)},
                )
                q_data = q_resp.get("data") or {}
                if isinstance(q_data, Mapping):
                    for _, q_obj in q_data.items():
                        if not isinstance(q_obj, Mapping):
                            continue
                        itok = str(q_obj.get("instrument_token") or "")
                        if itok:
                            self.latest_l2_depth[itok] = {
                                "ltp": q_obj.get("last_price"),
                                "volume": q_obj.get("volume"),
                                "ohlc": q_obj.get("ohlc"),
                                "depth": q_obj.get("depth"),
                                "updated_at": now_ist.isoformat(),
                            }
                            # Instant 2.5s protective Stop-Loss / Target trigger on open holdings
                            self._check_instant_holding_trigger(itok, q_obj, now_ist)
            except Exception:
                pass

        # 2. Rotating 180-instrument Whole-Market Sweep across all ~3,000+ NSE/BSE/MCX listings
        sweep = self.catalog.sweep_keys
        if sweep:
            batch_sz = 180
            start = self.sweep_cursor % len(sweep)
            chunk = sweep[start : start + batch_sz]
            if len(chunk) < batch_sz:
                chunk = chunk + sweep[: batch_sz - len(chunk)]
            self.sweep_cursor = (start + batch_sz) % len(sweep)

            try:
                started = monotonic()
                ohlc_resp = collector.request_json(
                    "GET",
                    "/v3/market-quote/ohlc",
                    params={"instrument_key": ",".join(chunk), "interval": "1d"},
                )
                odata = ohlc_resp.get("data") or {}
                if isinstance(odata, Mapping):
                    for _, item in odata.items():
                        if not isinstance(item, Mapping):
                            continue
                        itok = str(item.get("instrument_token") or "")
                        rec = self.catalog.by_key.get(itok)
                        if rec is None:
                            continue
                        ltp_f = float(item.get("last_price") or 0.0)
                        if ltp_f <= 0:
                            continue
                        live_o = item.get("live_ohlc") if isinstance(item.get("live_ohlc"), Mapping) else {}
                        prev_o = item.get("prev_ohlc") if isinstance(item.get("prev_ohlc"), Mapping) else {}
                        op_f = float(live_o.get("open") or ltp_f)
                        hi_f = float(live_o.get("high") or ltp_f)
                        lo_f = float(live_o.get("low") or ltp_f)
                        pc_f = float(prev_o.get("close") or op_f or ltp_f)
                        vol_i = int(live_o.get("volume") or 0)
                        chg_pct = round(((ltp_f - pc_f) / pc_f) * 100.0, 2) if pc_f > 0 else 0.0
                        turn_cr = round((ltp_f * vol_i) / 1e7, 2)
                        self.radar_pulse_map[itok] = LiveRadarPulseRow(
                            instrument_key=itok,
                            security_id=rec.security_id,
                            venue=rec.venue,
                            symbol=rec.symbol,
                            name=rec.name,
                            asset_class=rec.asset_class,
                            ltp=round(ltp_f, 2),
                            open_price=round(op_f, 2),
                            high_price=round(hi_f, 2),
                            low_price=round(lo_f, 2),
                            prev_close=round(pc_f, 2),
                            change_pct=chg_pct,
                            volume=vol_i,
                            turnover_cr=turn_cr,
                            updated_at=now_ist.strftime("%H:%M:%S IST"),
                        )
                        self._evaluate_live_shadow_mark(rec, Decimal(str(round(ltp_f, 2))), now_ist)
                    if odata:
                        # A successful live sweep proves the read-only feed is working.
                        latency_ms = (monotonic() - started) * 1000.0
                        self._record_source_result(
                            "upstox_quotes",
                            success=True,
                            ts=now_ist,
                            rows=len(odata),
                            latency_ms=latency_ms,
                        )
                        self._last_feed_error_code = None
                        self._last_feed_error_at = None
                        self._last_successful_feed_at = now_ist.isoformat()
                        self._last_success_monotonic = monotonic()
                        if self.scheduler.resolve_phase(now_ist, lifecycle_state=self.lifecycle_state) == "continuous_signal_loop":
                            self._market_open_scans_completed += 1
            except Exception as exc:
                self._record_source_result(
                    "upstox_quotes", success=False, ts=now_ist, error=type(exc).__name__
                )
                self._last_feed_error_code = type(exc).__name__
                self._last_feed_error_at = now_ist.isoformat()
                logging.warning("Radar sweep failed (%s)", type(exc).__name__)

        with self._lock:
            self.radar_tick_count += 1
            self.last_radar_tick_ts = now_ist.isoformat()

    def _check_instant_holding_trigger(
        self,
        instrument_key: str,
        q_obj: Mapping[str, Any],
        now_ist: datetime,
    ) -> None:
        """Trigger immediate 2.5s stop-loss or target exit if armed and continuous market is open."""
        if not self._trade_cycle_lock.acquire(blocking=False):
            return
        try:
            self._check_instant_holding_trigger_locked(instrument_key, q_obj, now_ist)
        finally:
            self._trade_cycle_lock.release()

    def _check_instant_holding_trigger_locked(
        self, instrument_key: str, q_obj: Mapping[str, Any], now_ist: datetime
    ) -> None:
        rec = self.catalog.by_key.get(instrument_key)
        if rec is None:
            return
        key = (rec.security_id, rec.venue)
        with self._lock:
            if self.lifecycle_state != "armed":
                return
            qty = self.portfolio.held_shares.get(key, 0)
            if qty <= 0:
                return
            stop_px = self.held_stop_prices.get(key)
            target_px = self.held_target_prices.get(key)

        ltp_raw = q_obj.get("last_price")
        if ltp_raw is None:
            return
        ltp = _q2(Decimal(str(ltp_raw)))
        depth = q_obj.get("depth") if isinstance(q_obj.get("depth"), Mapping) else {}
        buys = depth.get("buy") if isinstance(depth, Mapping) else None
        bid = _q2(Decimal(str(buys[0]["price"]))) if isinstance(buys, list) and buys and Decimal(str(buys[0].get("price") or 0)) > 0 else ltp
        bid_q = int(buys[0].get("quantity") or qty) if isinstance(buys, list) and buys else qty

        hit_stop = stop_px is not None and bid <= stop_px
        hit_target = target_px is not None and bid >= target_px
        if not (hit_stop or hit_target):
            return

        with self._lock:
            cur_qty = self.portfolio.held_shares.get(key, 0)
            if cur_qty <= 0:
                return
            l2 = L2BookTop(
                security_id=rec.security_id,
                venue=rec.venue,
                ltp=ltp,
                bid=bid,
                ask=max(bid, ltp),
                bid_qty=max(1, bid_q),
                ask_qty=max(1, bid_q),
                observed_at=now_ist - timedelta(milliseconds=200),
            )
            horizon = self.held_horizons.get(key, "swing_1_5d")
            sell_intent = OrderIntent(
                client_order_id=market_digest(("instant-gtt", rec.security_id, rec.venue, now_ist.isoformat()))[:20],
                experiment_id=self.experiment_id,
                book_id=self.book_id,
                security_id=rec.security_id,
                venue=rec.venue,
                issuer=rec.name,
                sector=rec.asset_class,
                side="SELL",
                order_type="LIMIT",
                horizon=horizon,
                quantity=cur_qty,
                decision_ts=now_ist,
                limit_price=bid,
                instrument_key=instrument_key,
            )
            next_port, evs, _ = self.router.execute_batch(
                mission_id=self.mission_id,
                intents=[sell_intent],
                quotes={key: l2},
                portfolio=self._portfolio_with_canonical_risk(self.portfolio),
                market_status="open",
                db=self._checkpoint_dsn,
            )
            self.portfolio = next_port
            for ev in evs:
                if ev.filled_quantity > 0 and ev.average_fill_price is not None:
                    key = (ev.security_id, ev.venue)
                    if ev.side == "BUY":
                        self._position_invested_cost[key] = _q2(self._position_invested_cost.get(key, Decimal("0.00")) + ev.average_fill_price * ev.filled_quantity)
                        self.held_entry_prices[key] = ev.average_fill_price
                        self.held_horizons[key] = ev.horizon
                        self.held_stop_prices[key] = ev.stop_loss_price or self.held_stop_prices.get(key, ev.average_fill_price * Decimal("0.98"))
                        self.held_target_prices[key] = ev.target_price or self.held_target_prices.get(key, ev.average_fill_price * Decimal("1.03"))
                        self._last_mark_prices[key] = ev.average_fill_price
                    else:
                        self._position_invested_cost[key] = max(Decimal("0.00"), _q2(self._position_invested_cost.get(key, Decimal("0.00")) - self.held_entry_prices.get(key, ev.average_fill_price) * ev.filled_quantity))
                        self.blotter[-1] = {**ev.to_payload(), "realized_pnl_delta_inr": str(ev.realized_pnl_delta_inr or Decimal("0.00"))}
                        if next_port.held_shares.get(key, 0) == 0:
                            self.held_entry_prices.pop(key, None)
                            self.held_horizons.pop(key, None)
                            self.held_stop_prices.pop(key, None)
                            self.held_target_prices.pop(key, None)
                self._track_bandit_fill(ev, next_port)
                if ev.filled_quantity > 0 and ev.average_fill_price is not None and ev.realized_pnl_delta_inr is not None:
                    realized_payload = {**ev.to_payload(), "realized_pnl_delta_inr": str(ev.realized_pnl_delta_inr)}
                    self.blotter[-1] = realized_payload
                    self._position_invested_cost[key] = max(Decimal("0.00"), _q2(self._position_invested_cost.get(key, Decimal("0.00")) - _q2(self.held_entry_prices.get(key, bid) * ev.filled_quantity)))
                    if self._checkpoint_dsn:
                        try:
                            persist_oms_order_event(self._checkpoint_dsn, ev)
                        except Exception as exc:
                            self._last_persistence_error = type(exc).__name__
                            logging.exception("Persist realized sell attribution failed")
                if ev.filled_quantity > 0 and next_port.held_shares.get(key, 0) == 0:
                    entry_px = self.held_entry_prices.pop(key, bid)
                    self.held_stop_prices.pop(key, None)
                    self.held_target_prices.pop(key, None)
                    self.held_horizons.pop(key, None)
                    rep = self.settlement_wf.evaluate_trade(
                        ExecutedTradeOutcome(
                            client_order_id=ev.client_order_id,
                            security_id=rec.security_id,
                            venue=rec.venue,
                            horizon=horizon,
                            regime="INSTANT_2S_GTT",
                            quantity=ev.filled_quantity,
                            expected_entry_price=entry_px,
                            actual_entry_price=entry_px,
                            exit_price=ev.average_fill_price or bid,
                            intraday_low_price=min(entry_px, bid),
                            intraday_high_price=max(entry_px, bid),
                            predicted_win_prob=Decimal("0.60"),
                            thesis_driver="gtt_target_hit" if hit_target else "gtt_stop_hit",
                        )
                    )
                    self.settlement_reports.append(asdict(rep))
                    if self.secondary_brain is not None:
                        self.secondary_brain.record_trade_lesson(
                            security_id=rec.security_id,
                            lesson_id=ev.client_order_id,
                            lesson_text=rep.lesson_summary,
                            decision_ts=now_ist,
                        )

    def _evaluate_live_shadow_mark(
        self,
        rec: InstrumentRecord,
        live_ltp: Decimal,
        now_ist: datetime,
    ) -> None:
        """Compare real live market movement against earlier SKIP decisions (fixes zero-diff bug!)."""
        key = (rec.security_id, rec.venue)
        pending = self.pending_shadow_skips.get(key)
        if pending is None:
            return
        entry_px = Decimal(str(pending["entry_price"]))
        dec_ts: datetime = pending["decision_ts"]
        elapsed_sec = (now_ist - dec_ts).total_seconds()
        if live_ltp == entry_px:
            return

        notional = Decimal("10000.00")
        qty = max(1, int(notional // entry_px))
        in_turn = _q2(entry_px * qty)
        out_turn = _q2(live_ltp * qty)
        horizon: HorizonKind = pending.get("horizon") if pending.get("horizon") in ("intraday_15m", "swing_1_5d", "positional_5_20d") else "swing_1_5d"  # type: ignore[assignment]
        fees = (
            compute_indian_charges(turnover_inr=in_turn, venue=rec.venue, side="BUY", horizon=horizon, debit_dp=False)["total"]
            + compute_indian_charges(
                turnover_inr=out_turn,
                venue=rec.venue,
                side="SELL",
                horizon=horizon,
                debit_dp=horizon != "intraday_15m" and rec.venue != "MCX",
            )["total"]
        )
        hypo_net = _q2(out_turn - in_turn - fees)
        hypo_bps = _q2(hypo_net * Decimal("10000") / in_turn)
        helped = hypo_net <= Decimal("0")
        rej_src = str(pending.get("rejection_source", "critic_veto"))

        # Keep counterfactual scoring horizon-matched. For multi-session horizons, this
        # function is called at live marks but must not finalize until the minimum horizon.
        min_minutes = {"intraday_15m": 15, "swing_1_5d": 390, "positional_5_20d": 1950}.get(horizon, 390)
        elapsed_minutes = (now_ist - dec_ts).total_seconds() / 60.0
        if elapsed_minutes < min_minutes:
            self.pending_shadow_skips[key] = pending
            return

        # A single counterfactual outcome is evidence for evaluation, not permission
        # to modify the active playbook. Candidate rules must pass the challenger lab.
        self.pending_shadow_skips.pop(key, None)

        eval_id = market_digest(("shadow-eval", self.experiment_id, self.book_id, rec.security_id, dec_ts.isoformat(), now_ist.isoformat()))
        row_payload = {
            "symbol": rec.symbol,
            "issuer": rec.name,
            "security_id": rec.security_id,
            "venue": rec.venue,
            "rejection_source": rej_src,
            "entry_price": str(entry_px),
            "mark_price": str(live_ltp),
            "hypothetical_net_pnl_inr": str(hypo_net),
            "hypothetical_net_bps": str(hypo_bps),
            "filter_helped": helped,
            "evaluated_at": now_ist.isoformat(),
        }
        if self._checkpoint_dsn:
            try:
                with transaction(self._checkpoint_dsn) as conn:
                    conn.execute(
                        """
                        INSERT INTO research_v1.shadow_evaluations (
                            shadow_eval_id, experiment_id, book_id, security_id, venue,
                            issuer, sector, rejection_source, horizon, eval_window,
                            decision_ts, evaluated_at, entry_price, mark_price,
                            hypothetical_net_pnl_inr, hypothetical_net_bps, filter_helped,
                            lesson_written, payload
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'mark_live', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (shadow_eval_id) DO NOTHING
                        """,
                        (
                            eval_id,
                            self.experiment_id,
                            self.book_id,
                            rec.security_id,
                            rec.venue,
                            rec.name,
                            rec.asset_class,
                            rej_src,
                            horizon,
                            dec_ts,
                            now_ist,
                            entry_px,
                            live_ltp,
                            hypo_net,
                            hypo_bps,
                            helped,
                            False,
                            Jsonb({**row_payload, "decision_horizon_minutes": min_minutes, "evaluated_after_horizon": True}),
                        ),
                    )
            except Exception as exc:
                self._last_persistence_error = type(exc).__name__
                self._last_feed_error_code = "shadow_persistence_failed"
                self._last_feed_error_at = now_ist.isoformat()
                logging.exception("Shadow evaluation could not be persisted")
                return
        self._refresh_shadow_stats_from_db()

    def _evolve_playbook_on_evidence(self, *, reason: str, addition: str) -> None:
        if addition in self.active_playbook_rules:
            return
        prior_gen = self._playbook_gen
        prior_version = self.active_playbook_version
        prior_rules = self.active_playbook_rules
        self._playbook_gen += 1
        self.active_playbook_version = f"playbook-gen{self._playbook_gen}-v1"
        self.active_playbook_rules = f"{self.active_playbook_rules} | Evolved({self._playbook_gen}): {addition}"[:900]
        if self._checkpoint_dsn:
            try:
                with transaction(self._checkpoint_dsn) as conn:
                    conn.execute(
                        """
                        INSERT INTO research_v1.skill_playbooks (
                            experiment_id, book_id, generation, playbook_version,
                            rules_text, evolved_from_reason, payload
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s)
                        ON CONFLICT (experiment_id, book_id, generation) DO NOTHING
                        """,
                        (
                            self.experiment_id,
                            self.book_id,
                            self._playbook_gen,
                            self.active_playbook_version,
                            self.active_playbook_rules,
                            reason[:200],
                            Jsonb({"version": self.active_playbook_version, "reason": reason}),
                        ),
                    )
            except Exception as exc:
                self._last_persistence_error = type(exc).__name__
                logging.exception("Playbook persistence failed; reverting unpersisted playbook generation")
                self._playbook_gen = prior_gen
                self.active_playbook_version = prior_version
                self.active_playbook_rules = prior_rules

    def _refresh_shadow_stats_from_db(self) -> None:
        if not self._checkpoint_dsn:
            return
        try:
            with transaction(self._checkpoint_dsn) as conn:
                agg = conn.execute(
                    """
                    SELECT count(*),
                           count(*) FILTER (WHERE filter_helped),
                           coalesce(sum(CASE WHEN filter_helped THEN abs(hypothetical_net_pnl_inr) ELSE 0 END), 0),
                           coalesce(sum(CASE WHEN NOT filter_helped THEN hypothetical_net_pnl_inr ELSE 0 END), 0)
                    FROM research_v1.shadow_evaluations
                    WHERE experiment_id = %s AND book_id = %s
                    """,
                    (self.experiment_id, self.book_id),
                ).fetchone()
                rec_rows = conn.execute(
                    """
                    SELECT payload
                    FROM research_v1.shadow_evaluations
                    WHERE experiment_id = %s AND book_id = %s
                    ORDER BY evaluated_at DESC LIMIT 12
                    """,
                    (self.experiment_id, self.book_id),
                ).fetchall()
            if agg:
                self.shadow_stats = {
                    "evaluated_count": int(agg[0] or 0),
                    "filter_helped_count": int(agg[1] or 0),
                    "filter_saved_inr": str(_q2(Decimal(str(agg[2] or 0)))),
                    "missed_winner_inr": str(_q2(Decimal(str(agg[3] or 0)))),
                    "recent": [dict(r[0]) for r in rec_rows if isinstance(r[0], Mapping)],
                }
        except Exception as exc:
            self._last_persistence_error = type(exc).__name__
            logging.exception("Shadow statistics refresh failed")

    def _ensure_mission_row(self) -> None:
        if self._mission_seeded or not self._checkpoint_dsn:
            return
        with transaction(self._checkpoint_dsn) as conn:
            conn.execute(
                """
                INSERT INTO research_v1.missions (
                    mission_id, experiment_id, scope_id, replay_id, calendar_version,
                    data_class, execution_mode, objective, allowed_issuers,
                    max_actions, max_model_calls, objective_digest, spec
                ) VALUES (
                    %s, %s, %s, %s, 'nse-bse-v1',
                    %s, %s, 'Open-World Autonomous NSE/BSE/MCX Cognitive Trading', '{}',
                    100000, 100000, %s, %s
                )
                ON CONFLICT (mission_id) DO NOTHING
                """,
                (
                    self.mission_id,
                    self.experiment_id,
                    self.book_id,
                    "live-stream",
                    self.mode,
                    self.mode,
                    market_digest(("virtual-mission", self.mission_id, self.mode)),
                    Jsonb({"mission_id": self.mission_id, "execution_mode": self.mode}),
                ),
            )
            has_ctrl = conn.execute(
                "SELECT 1 FROM research_v1.mission_controls WHERE mission_id = %s LIMIT 1",
                (self.mission_id,),
            ).fetchone()
            if not has_ctrl:
                conn.execute(
                    """
                    INSERT INTO research_v1.mission_controls (
                        mission_id, generation, lifecycle_state, interaction_mode, reason
                    ) VALUES (%s, 0, 'unarmed', NULL, 'initial_bootstrap')
                    """,
                    (self.mission_id,),
                )
        self._mission_seeded = True

    def _append_mission_control(
        self,
        new_state: Literal["unarmed", "armed", "paused", "stopped"],
        reason: str,
    ) -> None:
        next_gen = self.generation + 1
        if self._checkpoint_dsn:
            self._ensure_mission_row()
            interaction = "autonomous" if new_state == "armed" else None
            with transaction(self._checkpoint_dsn) as conn:
                conn.execute(
                    """
                    INSERT INTO research_v1.mission_controls (
                        mission_id, generation, lifecycle_state, interaction_mode, reason
                    ) VALUES (%s, %s, %s, %s, %s)
                    """,
                    (self.mission_id, next_gen, new_state, interaction, reason),
                )
        self.lifecycle_state = new_state
        self.generation = next_gen

    def _rehydrate_from_db(self, *, now: datetime | None = None) -> None:
        """Reload mission state, OMS fills, cash/T+1, GTT brackets, hypotheses & playbooks from PostgreSQL."""
        if not self._checkpoint_dsn:
            return
        self._ensure_mission_row()
        cutoff = (now or datetime.now(UTC)).astimezone(IST)
        roll_date = cutoff.date()
        if cutoff.time() < self.scheduler.pre_open_start:
            roll_date -= timedelta(days=1)
        while roll_date.weekday() >= 5 or roll_date in self.scheduler.holidays:
            roll_date -= timedelta(days=1)

        with transaction(self._checkpoint_dsn) as conn:
            ctrl = conn.execute(
                """
                SELECT generation, lifecycle_state
                FROM research_v1.mission_controls
                WHERE mission_id = %s
                ORDER BY generation DESC LIMIT 1
                """,
                (self.mission_id,),
            ).fetchone()
            if ctrl is not None:
                self.generation = int(ctrl[0])
                st_val = str(ctrl[1])
                if st_val in ("unarmed", "armed", "paused", "stopped"):
                    self.lifecycle_state = st_val  # type: ignore[assignment]

            order_rows = conn.execute(
                """
                SELECT security_id, venue, side, horizon, filled_quantity, average_fill_price,
                       charges_inr, decision_ts, payload, client_order_id
                FROM research_v1.oms_orders
                WHERE experiment_id = %s AND book_id = %s
                  AND execution_mode = %s AND decision_ts <= %s
                ORDER BY decision_ts ASC, recorded_at ASC, oms_event_id ASC
                """,
                (self.experiment_id, self.book_id, self.mode, cutoff),
            ).fetchall()

            last_shortlist = conn.execute(
                """
                SELECT shortlist_id
                FROM research_v1.discovery_shortlists
                WHERE experiment_id = %s AND book_id = %s
                ORDER BY decision_ts DESC, recorded_at DESC LIMIT 1
                """,
                (self.experiment_id, self.book_id),
            ).fetchone()
            saved_analysis: list[dict[str, Any]] = []
            if last_shortlist is not None:
                arows = conn.execute(
                    """
                    SELECT analysis
                    FROM research_v1.stock_analysis_rows
                    WHERE shortlist_id = %s
                    ORDER BY expected_net_inr DESC NULLS LAST, security_id ASC
                    """,
                    (last_shortlist[0],),
                ).fetchall()
                saved_analysis = [dict(r[0]) for r in arows if isinstance(r[0], Mapping)]

            hyp_rows = conn.execute(
                """
                SELECT thesis
                FROM research_v1.agent_hypotheses
                WHERE experiment_id = %s AND book_id = %s
                ORDER BY decision_ts DESC LIMIT 15
                """,
                (self.experiment_id, self.book_id),
            ).fetchall()
            self.thesis_cards = [dict(r[0]) for r in hyp_rows if isinstance(r[0], Mapping)]

            pb_row = conn.execute(
                """
                SELECT generation, playbook_version, rules_text
                FROM research_v1.skill_playbooks
                WHERE experiment_id = %s AND book_id = %s
                ORDER BY generation DESC LIMIT 1
                """,
                (self.experiment_id, self.book_id),
            ).fetchone()
            if pb_row is not None:
                self._playbook_gen = int(pb_row[0])
                self.active_playbook_version = str(pb_row[1])
                self.active_playbook_rules = str(pb_row[2])

        settled = self._starting_cash_inr
        unsettled_t1 = Decimal("0.00")
        held: dict[tuple[str, VenueCode], int] = {}
        issuer_exp: dict[str, Decimal] = {}
        sector_exp: dict[str, Decimal] = {}
        dp_today: set[str] = set()
        realized_today = Decimal("0.00")
        stops: dict[tuple[str, VenueCode], Decimal] = {}
        targets: dict[tuple[str, VenueCode], Decimal] = {}
        entries: dict[tuple[str, VenueCode], Decimal] = {}
        horizons: dict[tuple[str, VenueCode], HorizonKind] = {}
        blotter_loaded: list[dict[str, Any]] = []

        self._reset_learning()
        for sec_id, ven_str, side, h_str, filled_qty, avg_px, charges, dec_ts, payload, order_id in order_rows:
            if isinstance(payload, Mapping):
                blotter_loaded.append(dict(payload))
            qty = int(filled_qty or 0)
            if qty <= 0 or avg_px is None:
                continue
            v_up = str(ven_str).upper()
            venue: VenueCode = "MCX" if v_up == "MCX" else ("BSE" if v_up == "BSE" else "NSE")
            px = _q2(Decimal(str(avg_px)))
            fee = _q2(Decimal(str(charges or 0)))
            gross = _q2(px * qty)
            key = (str(sec_id), venue)
            order_day = dec_ts.astimezone(IST).date()

            if side == "BUY":
                decision = BanditDecision.model_validate(payload["linucb_v1"]) if "linucb_v1" in payload else None
                self._track_bandit_entry(key, decision, gross + fee, held.get(key, 0) > 0)
                settled = _q2(settled - gross - fee)
                held[key] = held.get(key, 0) + qty
                entries[key] = px
                horizons[key] = h_str if h_str in ("intraday_15m", "swing_1_5d", "positional_5_20d") else "swing_1_5d"  # type: ignore[assignment]
                issuer_exp[str(sec_id)] = _q2(issuer_exp.get(str(sec_id), Decimal("0")) + gross)
                sector_exp["Equity"] = _q2(sector_exp.get("Equity", Decimal("0")) + gross)
                sl_raw = payload.get("stop_loss_price") if isinstance(payload, Mapping) else None
                tg_raw = payload.get("target_price") if isinstance(payload, Mapping) else None
                stops[key] = _q2(Decimal(str(sl_raw))) if sl_raw else _q2(px * Decimal("0.98"))
                targets[key] = _q2(Decimal(str(tg_raw))) if tg_raw else _q2(px * Decimal("1.04"))
            else:
                net_proc = _q2(gross - fee)
                allocated_cost = _q2(entries.get(key, px) * qty)
                realized_today = _q2(realized_today + net_proc - allocated_cost)
                if order_day < roll_date or venue == "MCX":
                    settled = _q2(settled + net_proc)
                else:
                    unsettled_t1 = _q2(unsettled_t1 + net_proc)
                    dp_today.add(str(sec_id))
                rem = max(0, held.get(key, 0) - qty)
                self._track_bandit_exit(key, order_id, dec_ts, net_proc, rem)
                held[key] = rem
                issuer_exp[str(sec_id)] = max(Decimal("0.00"), _q2(issuer_exp.get(str(sec_id), Decimal("0")) - gross))
                sector_exp["Equity"] = max(Decimal("0.00"), _q2(sector_exp.get("Equity", Decimal("0")) - gross))
                if rem == 0:
                    stops.pop(key, None)
                    targets.pop(key, None)
                    entries.pop(key, None)
                    horizons.pop(key, None)

        # Mark-to-market total equity across free cash, T+1 receivables, and all open holdings.
        # The virtual account's total asset value must not be presented as cash.
        previous_marks = getattr(self, "_last_mark_prices", {})
        open_equity = sum(
            (previous_marks.get(k, entries.get(k, Decimal("0.00"))) * qty for k, qty in held.items() if qty > 0),
            Decimal("0.00"),
        )
        portfolio_equity = _q2(settled + unsettled_t1 + open_equity)
        realized_today = sum(
            (
                _q2(Decimal(str(ev.get("realized_pnl_delta_inr", "0.00"))))
                for ev in blotter_loaded
                if ev.get("side") == "SELL"
                and ev.get("status") in ("COMPLETE", "PARTIAL")
                and ev.get("decision_ts", "")[:10] == cutoff.date().isoformat()
            ),
            Decimal("0.00"),
        )
        self.portfolio = replace(
            self.portfolio,
            settled_cash_inr=settled,
            unsettled_t1_cash_inr=unsettled_t1,
            held_shares={k: v for k, v in held.items() if v > 0},
            current_equity_inr=portfolio_equity,
            peak_equity_inr=max(self.portfolio.peak_equity_inr, portfolio_equity),
            realized_today_pnl_inr=realized_today,
            issuer_exposure_inr=issuer_exp,
            sector_exposure_inr=sector_exp,
            dp_debited_today=frozenset(dp_today),
            held_cost_basis_inr={k: self._position_invested_cost.get(k, _q2(entries.get(k, Decimal("0.00")) * held.get(k, 0))) for k in held if held.get(k, 0) > 0},
        )
        self._last_mark_prices = dict(entries)
        self.held_stop_prices = stops
        self.held_target_prices = targets
        self.held_entry_prices = entries
        self.held_horizons = horizons
        self._position_issuers = {}
        self._position_sectors = {}
        self._position_factors = {}
        for k, q in held.items():
            if q <= 0:
                continue
            rec = self.catalog.by_security.get(k[0])
            self._position_issuers[k] = rec.name if rec else k[0]
            self._position_sectors[k] = infer_indian_sector(rec.name, rec.symbol, rec.asset_class) if rec else "Unknown"
            self._position_factors[k] = {}
        self.portfolio = self._portfolio_with_canonical_risk(self.portfolio)
        self._position_invested_cost = {k: _q2(entries.get(k, Decimal("0")) * held.get(k, 0)) for k in held if held.get(k, 0) > 0}
        self.blotter = blotter_loaded
        self.latest_analysis_table = saved_analysis
        self._last_t1_roll_date = roll_date
        self._apply_settled_rewards(cutoff)
        self._refresh_shadow_stats_from_db()
        self.last_phase = self.scheduler.resolve_phase(
            (now or datetime.now(UTC)).astimezone(IST),
            lifecycle_state=self.lifecycle_state,
        )

    def _discover_dynamic_candidates(
        self,
        collector: UpstoxAnalyticsCollector,
        decision_ts: datetime,
    ) -> tuple[str, list[CandidateMarketRow], list[dict[str, str]]]:
        """Discover top live movers & news-triggered instruments across ALL ~5,700+ NSE/BSE/MCX listings."""
        today = decision_ts.date()
        self.catalog.ensure_loaded(collector, today)

        st_payload = collector.request_json("GET", "/v2/market/status/NSE")
        st_raw = str((st_payload.get("data") or {}).get("status", "")).lower()
        market_status = "open" if "open" in st_raw or "normal" in st_raw else "closed"

        # Ensure radar pulse has a strong cross-market sample even on the very first second after boot
        if len(self.radar_pulse_map) < 120:
            for _ in range(3):
                self._run_fast_2s_radar_tick(collector, decision_ts)

        # Rank live radar pulse by liquid momentum & volume turnover (zero hardcoded tickers!)
        liquid_pulses = [
            p for p in self.radar_pulse_map.values()
            if p.ltp >= 25.0 and (p.turnover_cr >= 1.5 or p.volume >= 50_000 or p.asset_class == "COMMODITY")
        ]
        if not liquid_pulses:
            liquid_pulses = list(self.radar_pulse_map.values())

        # Combine top positive movers, top turnover leaders, any open positions, and selected chart symbol
        top_movers = sorted(liquid_pulses, key=lambda p: (-p.change_pct, -p.turnover_cr))[:12]
        top_liquid = sorted(liquid_pulses, key=lambda p: (-p.turnover_cr, -abs(p.change_pct)))[:8]

        focus_keys: list[str] = []
        for (sec_id, ven), q in self.portfolio.held_shares.items():
            if q > 0:
                ik = f"{ven}_EQ|{sec_id}" if ven != "MCX" else f"MCX_FO|{sec_id.replace('MCX_', '')}"
                focus_keys.append(ik)
        if self.selected_chart_key:
            focus_keys.append(self.selected_chart_key)
        for p in [*top_movers, *top_liquid]:
            focus_keys.append(p.instrument_key)

        dedup_keys = list(dict.fromkeys(focus_keys))[:20]
        dynamic_meta: list[dict[str, str]] = []
        for ik in dedup_keys:
            rec = self.catalog.by_key.get(ik)
            if rec is not None:
                dynamic_meta.append(
                    {
                        "instrument_key": rec.instrument_key,
                        "security_id": rec.security_id,
                        "venue": rec.venue,
                        "segment": rec.segment,
                        "symbol": rec.symbol,
                        "issuer": rec.name,
                        "sector": infer_indian_sector(rec.name, rec.symbol, rec.asset_class),
                        "asset_class": rec.asset_class,
                    }
                )

        if not dynamic_meta:
            return market_status, [], []

        if self.secondary_brain is not None:
            self.secondary_brain.sync_live_market_knowledge(collector, dynamic_meta, decision_ts)

        # Fetch 80-day daily + 15m intraday candles & train/refresh Walk-Forward LightGBM when needed
        daily_by_key: dict[str, Sequence[Sequence[Any]]] = {}
        intra_by_key: dict[str, Sequence[Sequence[Any]]] = {}
        now_utc = decision_ts.astimezone(UTC)
        if self.secondary_brain is not None:
            for m in dynamic_meta:
                ik = m["instrument_key"]
                daily_by_key[ik] = self.secondary_brain.fetch_cached_daily_candles(collector, ik, today)
                intra_by_key[ik] = self.secondary_brain.fetch_cached_intraday_candles(collector, ik, now_utc)

            if self.lgbm_model.model is None and len(daily_by_key) >= 6:
                trained_ok, brier, n_samp, oos_stats = self.lgbm_model.fit_walk_forward(daily_by_key)
                if trained_ok and self._checkpoint_dsn:
                    cal_id = market_digest(("warmup-lgbm", self.experiment_id, self.book_id, today.isoformat(), n_samp))
                    try:
                        with transaction(self._checkpoint_dsn) as conn:
                            conn.execute(
                                """
                                INSERT INTO research_v1.warmup_calibrations (
                                    calibration_id, experiment_id, book_id, stage, passed,
                                    settled_trades, net_return_bps, brier_score, deflated_sharpe,
                                    max_drawdown_bps, receipt
                                ) VALUES (%s, %s, %s, 'historical_warmup', true, %s, %s, %s, %s, %s, %s)
                                ON CONFLICT (calibration_id) DO NOTHING
                                """,
                                (
                                    cal_id,
                                    self.experiment_id,
                                    self.book_id,
                                    n_samp,
                                    oos_stats["net_return_bps"],
                                    round(brier, 6),
                                    oos_stats["deflated_sharpe"],
                                    oos_stats["max_drawdown_bps"],
                                    Jsonb(
                                        {
                                            "model": self.lgbm_model.model_version,
                                            "samples": n_samp,
                                            "brier": round(brier, 6),
                                            **oos_stats,
                                        }
                                    ),
                                ),
                            )
                    except Exception:
                        pass

        q_payload = collector.request_json(
            "GET",
            "/v2/market-quote/quotes",
            params={"instrument_key": ",".join(m["instrument_key"] for m in dynamic_meta)},
        )
        rows = parse_upstox_full_quotes_to_candidates(
            q_payload,
            dynamic_meta,
            decision_ts=decision_ts,
            daily_candles_by_key=daily_by_key,
            intraday_candles_by_key=intra_by_key,
            tech_out=self.tech_cache,
            stability_out=self.stability_cache,
            lgbm_model=self.lgbm_model,
            require_real_l2_depth=(market_status == "open"),
        )
        return market_status, rows, dynamic_meta

    def _reset_learning(self) -> None:
        # Replay immutable fills into a fresh posterior, never on top of previous rewards.
        self.linucb = SeededLinUCB(alpha=0.45, ridge_lambda=1.0, seed=42)
        self.arena.bandit_arms.clear()
        self._bandit_trades.clear()
        self._pending_rewards.clear()

    def _track_bandit_entry(
        self, key: tuple[str, VenueCode], decision: BanditDecision | None, cost: Decimal, already_held: bool
    ) -> None:
        if already_held or decision is None:
            # Never guess credit for mixed entries or fills from an older runtime.
            self._bandit_trades.pop(key, None)
            logging.warning("Unattributable LinUCB entry for %s", key)
            return
        self._bandit_trades[key] = _BanditTrade(decision, cost, -cost)

    def _track_bandit_exit(
        self, key: tuple[str, VenueCode], order_id: str, closed_at: datetime, proceeds: Decimal, remaining: int
    ) -> None:
        trade = self._bandit_trades.get(key)
        if trade is None:
            logging.warning("Skipping LinUCB reward: no entry context for %s", order_id)
            return
        trade.net_inr += proceeds
        if remaining == 0:
            self._pending_rewards[order_id] = (closed_at, trade)
            del self._bandit_trades[key]

    def _track_bandit_fill(self, event: OmsOrderEvent, portfolio: PortfolioRiskSnapshot) -> None:
        if event.filled_quantity <= 0 or event.average_fill_price is None:
            return
        key = (event.security_id, event.venue)
        gross = _q2(event.average_fill_price * event.filled_quantity)
        remaining = portfolio.held_shares.get(key, 0)
        if event.side == "SELL" and event.realized_pnl_delta_inr is not None:
            event = replace(event, realized_pnl_delta_inr=event.realized_pnl_delta_inr)
        if event.side == "BUY":
            self._track_bandit_entry(
                key, event.bandit_decision, gross + event.charges_inr, remaining > event.filled_quantity
            )
        else:
            self._track_bandit_exit(key, event.client_order_id, event.decision_ts, gross - event.charges_inr, remaining)

    def _apply_settled_rewards(self, cutoff: datetime) -> None:
        if self._last_t1_roll_date is None:
            return
        for order_id, (closed_at, trade) in list(self._pending_rewards.items()):
            if closed_at.astimezone(IST).date() >= self._last_t1_roll_date:
                continue
            if not self.linucb.update_settled(
                arm=trade.decision.arm,
                context=trade.decision.context,
                reward=float(trade.net_inr / Decimal("100")),
                ready_at=closed_at,
                decision_cutoff=cutoff,
            ):
                raise ValidationError(f"LinUCB rejected settled reward for {order_id}")
            self.arena.update_bandit_arm_from_settled(
                arm_name=trade.decision.arm,
                net_return_bps=_q2(trade.net_inr * Decimal("10000") / trade.cost_inr),
                is_settled=True,
            )
            del self._pending_rewards[order_id]

    def _select_bandit_notional(self, universe: Sequence[CandidateMarketRow]) -> Decimal:
        """Use SeededLinUCB over pre-cutoff market breadth, volatility & settled-cash share."""
        if not universe:
            return Decimal("10000.00")
        pos_breadth = sum(1 for u in universe if u.expected_gross_move_bps > 0) / max(1, len(universe))
        avg_move = float(sum(u.expected_gross_move_bps for u in universe)) / (len(universe) * 100.0)
        avg_atr = float(sum(u.atr14_bps or Decimal("120") for u in universe)) / (len(universe) * 100.0)
        cash_share = float(self.portfolio.settled_cash_inr / max(Decimal("1"), self._starting_cash_inr))
        ctx = (1.0, round(pos_breadth, 4), round(avg_move, 4), round(avg_atr, 4), round(cash_share, 4))
        self._last_bandit_context = ctx
        arm = self.linucb.select_arm(ctx)
        self.active_bandit_arm = arm
        notional_map = {
            "hold_or_defensive_cash": Decimal("6000.00"),
            "tight_notional_single": Decimal("7500.00"),
            "standard_research_single": Decimal("10500.00"),
            "strict_buffer_single": Decimal("13500.00"),
        }
        self.active_order_notional_inr = notional_map.get(arm, Decimal("10000.00"))
        return self.active_order_notional_inr

    def status_dict(self) -> dict[str, Any]:
        """Never block readers behind a long research/trading cycle.

        A cycle may hold the state lock while waiting for market data or AI review.
        Health, readiness and dashboard reads then receive the last consistent
        snapshot (marked stale) instead of queueing indefinitely.
        """
        if self._lock.acquire(timeout=0.25):
            try:
                snap = self._unlocked_status()
                self._status_snapshot = snap
                return {**snap, "status_snapshot_stale": False}
            finally:
                self._lock.release()
        cached = getattr(self, "_status_snapshot", None)
        if cached is None:
            return {
                "mission_id": self.mission_id,
                "execution_mode": self.mode,
                "paper_only": True,
                "live_orders_enabled": False,
                "lifecycle_state": self.lifecycle_state,
                "radar_tick_count": self.radar_tick_count,
                "last_feed_error_code": self._last_feed_error_code,
                "last_successful_feed_at": self._last_successful_feed_at,
                "market_feed_ready": self.market_feed_ready(),
                "status_snapshot_stale": True,
            }
        return {
            **cached,
            "radar_tick_count": self.radar_tick_count,
            "last_feed_error_code": self._last_feed_error_code,
            "last_successful_feed_at": self._last_successful_feed_at,
            "market_feed_ready": self.market_feed_ready(),
            "source_health": dict(self._source_health),
            "status_snapshot_stale": True,
        }

    def _record_source_result(
        self,
        source: str,
        *,
        success: bool,
        ts: datetime,
        rows: int = 0,
        latency_ms: float | None = None,
        error: str | None = None,
    ) -> None:
        """Keep bounded operational evidence of source freshness, latency, and failures."""
        prior = self._source_health.get(source, {})
        self._source_health[source] = {
            "last_attempt_at": ts.isoformat(),
            "last_success_at": ts.isoformat() if success else prior.get("last_success_at"),
            "rows": max(0, int(rows)) if success else prior.get("rows", 0),
            "latency_ms": round(latency_ms, 2) if success and latency_ms is not None else prior.get("latency_ms"),
            "consecutive_failures": 0 if success else int(prior.get("consecutive_failures", 0)) + 1,
            "last_error": None if success else (error or "unknown"),
        }

    def _passage_count_cached(self) -> int:
        """Avoid a database round-trip on every status read."""
        if self.secondary_brain is None:
            return 0
        now_m = monotonic()
        cached = getattr(self, "_passage_count_cache", None)
        if cached is not None and now_m - cached[0] < 30.0:
            return cached[1]
        try:
            count = int(self.secondary_brain.passage_count())
        except Exception:
            count = cached[1] if cached is not None else 0
        self._passage_count_cache = (now_m, count)
        return count

    def market_feed_ready(self) -> bool:
        """True only when an actual successful read-only sweep completed recently."""
        return (
            self._last_feed_error_code is None
            and self._last_successful_feed_at is not None
            and self._last_success_monotonic is not None
            and monotonic() - self._last_success_monotonic <= 90.0
        )

    def _unlocked_status(self) -> dict[str, Any]:
        return {
            "mission_id": self.mission_id,
            "execution_mode": self.mode,
            "ai_route": self.ai_route_label,
            "paper_only": True,
            "live_orders_enabled": False,
            "lifecycle_state": self.lifecycle_state,
            "generation": self.generation,
            "last_phase": self.last_phase,
            "settled_cash_inr": str(self.portfolio.settled_cash_inr),
            "unsettled_t1_cash_inr": str(self.portfolio.unsettled_t1_cash_inr),
            "held_positions": {
                f"{sec}@{ven}": qty for (sec, ven), qty in sorted(self.portfolio.held_shares.items()) if qty > 0
            },
            "active_gtt_brackets": {
                f"{sec}@{ven}": {
                    "stop_loss": str(self.held_stop_prices.get((sec, ven), "")),
                    "target": str(self.held_target_prices.get((sec, ven), "")),
                    "horizon": self.held_horizons.get((sec, ven), "swing_1_5d"),
                }
                for (sec, ven), qty in sorted(self.portfolio.held_shares.items())
                if qty > 0
            },
            "blotter_count": len(self.blotter),
            "shortlist_rows": len(self.latest_analysis_table),
            "settlement_reports_count": len(self.settlement_reports),
            "secondary_brain_docs": self._passage_count_cached(),
            "catalog_instruments_count": self.catalog.count(),
            "radar_tick_count": self.radar_tick_count,
            "radar_pulsed_instruments": len(self.radar_pulse_map),
            "last_radar_tick_ts": self.last_radar_tick_ts,
            "lgbm_model_version": self.lgbm_model.model_version,
            "lgbm_oos_brier": self.lgbm_model.oos_brier_score,
            "active_bandit_arm": self.active_bandit_arm,
            "linucb_updates": self.linucb.updates_applied,
            "linucb_pending_rewards": len(self._pending_rewards),
            "active_order_notional_inr": str(self.active_order_notional_inr),
            "active_playbook_version": self.active_playbook_version,
            "last_feed_error_code": self._last_feed_error_code,
            "last_feed_error_at": self._last_feed_error_at,
            "last_successful_feed_at": self._last_successful_feed_at,
            "market_feed_ready": self.market_feed_ready(),
            "last_persistence_error": self._last_persistence_error,
            "source_health": dict(self._source_health),
            "market_open_scans_completed": self._market_open_scans_completed,
        }

    def apply_command(self, cmd: VirtualMissionActionBody, *, now: datetime | None = None) -> dict[str, Any]:
        ts = (now or datetime.now(UTC)).astimezone(IST)
        if cmd.action in ("pause", "stop"):
            # Safety controls must not wait behind a slow market/AI cycle. The flag is
            # honoured before any new paper entry is executed; exits remain allowed.
            self._halt_requested = cmd.action
        if not self._lock.acquire(timeout=3.0):
            if cmd.action in ("pause", "stop"):
                return {**self.status_dict(), "halt_requested": cmd.action, "accepted": True}
            raise ValidationError("Trading cycle in progress; retry the command shortly.")
        try:
            if cmd.expected_generation != self.generation:
                raise ValidationError(
                    f"Generation mismatch: expected {self.generation}, received {cmd.expected_generation}."
                )
            if self.lifecycle_state == "stopped":
                raise ValidationError("Stopped virtual mission cannot advance.")

            if cmd.action == "arm":
                self._halt_requested = None
                self._append_mission_control("armed", "operator_armed")
                self.last_phase = self.scheduler.resolve_phase(ts, lifecycle_state="armed")
                return self._unlocked_status()
            if cmd.action == "pause":
                self._append_mission_control("paused", "operator_paused")
                self.last_phase = "inert_unarmed"
                return self._unlocked_status()
            if cmd.action == "stop":
                self._append_mission_control("stopped", "operator_stopped")
                self.last_phase = "inert_unarmed"
                return self._unlocked_status()
        finally:
            self._lock.release()

        # Non-blocking return when background radar is active so Node-RED never times out!
        if self._enable_bg_radar and self._quote_fetcher is None:
            if not self._cognitive_busy.locked():
                Thread(target=self._safe_async_cognitive_cycle, args=(ts,), daemon=True).start()
            return {**self.status_dict(), "cycle_dispatched_async": True}

        return self.run_live_virtual_cycle(now=ts)

    def _persist_hypothesis_card(self, card: dict[str, Any], decision_ts: datetime) -> None:
        self.thesis_cards = [card, *[c for c in self.thesis_cards if c.get("instrument_key") != card.get("instrument_key")]][:20]
        if not self._checkpoint_dsn:
            return
        hyp_id = market_digest(("hyp", self.experiment_id, self.book_id, card["instrument_key"], decision_ts.isoformat()))
        try:
            with transaction(self._checkpoint_dsn) as conn:
                conn.execute(
                    """
                    INSERT INTO research_v1.agent_hypotheses (
                        hypothesis_id, experiment_id, book_id, instrument_key, security_id,
                        venue, symbol, issuer, asset_class, decision_ts, stability_regime,
                        stability_score, lgbm_win_prob, chosen_horizon, approved, confidence_pct,
                        why_chosen, bull_case, bear_case, critic_verdict, rag_hits,
                        ltp_at_decision, expected_net_inr, thesis
                    ) VALUES (
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                    )
                    ON CONFLICT (hypothesis_id) DO NOTHING
                    """,
                    (
                        hyp_id,
                        self.experiment_id,
                        self.book_id,
                        card["instrument_key"],
                        card["security_id"],
                        card["venue"],
                        card["symbol"],
                        card["issuer"],
                        card.get("asset_class", "EQUITY"),
                        decision_ts,
                        card["stability_regime"],
                        card["stability_score"],
                        card["lgbm_win_prob"],
                        card["chosen_horizon"],
                        card["approved"],
                        card["confidence_pct"],
                        card["why_chosen"],
                        card["bull_case"],
                        card["bear_case"],
                        card["critic_verdict"],
                        card["rag_hits"],
                        card["ltp_inr"],
                        card["expected_net_inr"],
                        Jsonb(card),
                    ),
                )
        except Exception:
            pass

    def run_live_virtual_cycle(self, *, now: datetime | None = None) -> dict[str, Any]:
        if not self._trade_cycle_lock.acquire(blocking=False):
            return {**self.status_dict(), "cycle_executed": False, "retryable": True, "feed_error": "cycle_already_running"}
        try:
            return self._run_live_virtual_cycle_locked(now=now)
        finally:
            self._trade_cycle_lock.release()

    def _run_live_virtual_cycle_locked(self, *, now: datetime | None = None) -> dict[str, Any]:
        decision_ts = (now or datetime.now(UTC)).astimezone(IST)
        phase = self.scheduler.resolve_phase(decision_ts, lifecycle_state=self.lifecycle_state)
        self.last_phase = phase

        if phase == "pre_market_sync":
            with self._lock:
                rolled = Decimal("0.00")
                if (
                    self.portfolio.unsettled_t1_cash_inr > Decimal("0")
                    and self._last_t1_roll_date != decision_ts.date()
                ):
                    rolled = self.portfolio.unsettled_t1_cash_inr
                    self.portfolio = replace(
                        self.portfolio,
                        settled_cash_inr=_q2(self.portfolio.settled_cash_inr + rolled),
                        unsettled_t1_cash_inr=Decimal("0.00"),
                        dp_debited_today=frozenset(),
                    )
                    self._last_t1_roll_date = decision_ts.date()
                self._apply_settled_rewards(decision_ts)
                return {**self._unlocked_status(), "cycle_executed": rolled > Decimal("0"), "phase": phase, "t1_cash_settled_inr": str(rolled)}

        if phase == "post_market_settlement":
            with self._lock:
                self._refresh_shadow_stats_from_db()
                self._append_mission_control("armed", f"post_market_settlement:{self.shadow_stats['evaluated_count']}")
                return {**self._unlocked_status(), "cycle_executed": True, "phase": phase}

        if phase == "nightly_skill_arena":
            with self._lock:
                before = self.linucb.updates_applied
                self._apply_settled_rewards(decision_ts)
                updated_arms = self.linucb.updates_applied - before
                self._append_mission_control("armed", f"nightly_skill_arena:{updated_arms}")
                return {**self._unlocked_status(), "cycle_executed": True, "phase": phase, "bandit_updates": updated_arms}

        if phase not in ("continuous_signal_loop", "intraday_auto_square_off"):
            return {**self.status_dict(), "cycle_executed": False, "phase": phase}

        # Fetch universe & quotes OUTSIDE self._lock so dashboard reads stay instant (< 5ms)!
        try:
            if self._quote_fetcher is not None:
                market_status, universe = self._quote_fetcher(self.watchlist, decision_ts)
                meta_lookup: dict[str, dict[str, str]] = {w["security_id"]: dict(w) for w in self.watchlist}
            else:
                col = self._make_collector(decision_ts.date(), timeout=self._quote_timeout_seconds)
                if col is None:
                    raise ValidationError("No read-only live market quote fetcher configured.")
                market_status, universe, dyn_meta = self._discover_dynamic_candidates(col, decision_ts)
                meta_lookup = {m["security_id"]: m for m in dyn_meta}
        except Exception as exc:
            self._last_feed_error_code = type(exc).__name__
            self._last_feed_error_at = decision_ts.isoformat()
            self._record_source_result(
                "upstox_quotes", success=False, ts=decision_ts, error=type(exc).__name__
            )
            logging.warning("Virtual market cycle deferred (%s)", type(exc).__name__)
            # Preserve previously committed portfolio/analysis/blotter state on upstream failure.
            return {
                **self.status_dict(),
                "cycle_executed": False,
                "phase": phase,
                "feed_error": type(exc).__name__,
                "retryable": isinstance(exc, (ConnectionError, httpx.HTTPError, TimeoutError)),
                "portfolio_preserved": True,
                "persistence_error": self._last_persistence_error,
            }

        # Quotes arrived: the market feed itself is healthy, independent of AI review latency.
        self._last_feed_error_code = None
        self._last_feed_error_at = None
        self._last_successful_feed_at = decision_ts.isoformat()
        self._last_success_monotonic = monotonic()
        self._record_source_result(
            "upstox_quotes", success=True, ts=decision_ts, rows=len(universe)
        )

        force_sq = phase == "intraday_auto_square_off"

        # Build Bull-vs-Bear Thesis Hook when live OmniRoute reader is enabled
        active_critic = self._critic_hook
        if active_critic is None and self._reader_token_path is not None and self._reader_token_path.is_file():
            active_critic = self._make_bull_bear_critic_hook(meta_lookup, decision_ts)

        # 1) Short critical section: snapshot the state research needs.
        with self._lock:
            self.portfolio = self._portfolio_with_canonical_risk(self.portfolio)
            self._ensure_mission_row()
            notional_inr = self._select_bandit_notional(universe)
            # Only force-square-off positions whose horizon is still intraday_15m (promoted swings stay open!)
            intraday_only_sq = force_sq and any(
                h == "intraday_15m" for k, h in self.held_horizons.items() if self.portfolio.held_shares.get(k, 0) > 0
            )
            held_snapshot = dict(self.portfolio.held_shares)
            stop_snapshot = dict(self.held_stop_prices)
            target_snapshot = dict(self.held_target_prices)
            horizon_snapshot = dict(self.held_horizons)

        # 2) Slow research (AI bull/bear/critic, DB writes) runs WITHOUT the state lock,
        #    so health, readiness, dashboard reads and pause/stop stay responsive.
        analysis_rows, intents = self.screener.run_cycle(
            experiment_id=self.experiment_id,
            book_id=self.book_id,
            data_class=self.mode,
            decision_ts=decision_ts,
            universe=universe,
            held_positions=held_snapshot,
            held_stop_prices=stop_snapshot,
            held_target_prices=target_snapshot,
            held_horizons=horizon_snapshot,
            market_open_continuous=(market_status == "open" and not force_sq),
            force_intraday_square_off=intraday_only_sq,
            critic_hook=active_critic,
            order_notional_override_inr=notional_inr,
            db=self._checkpoint_dsn,
        )

        # 3) Re-lock only for lifecycle evaluation and paper execution. The risk engine
        #    re-validates every intent against the CURRENT portfolio (held shares, T+1 cash),
        #    so any exit that happened meanwhile (e.g. 2.5 s stop trigger) cannot be double-sold.
        with self._lock:
            # Rebuild risk exposures from the current held positions before evaluating any candidate.
            self.portfolio = self._portfolio_with_canonical_risk(self.portfolio)
            # Evaluate open positions for Early Exit OR Intraday -> Swing Promotion!
            quote_map = {(u.security_id, u.venue): u.quote for u in universe}
            if not force_sq:
                self._evaluate_open_positions_lifecycle(quote_map, analysis_rows, intents, meta_lookup, decision_ts)

            decision = BanditDecision(arm=self.active_bandit_arm, context=self._last_bandit_context)
            if getattr(self, "_halt_requested", None) or self.lifecycle_state != "armed":
                # Operator pause/stop arrived mid-cycle: drop new entries, keep protective exits.
                intents = [i for i in intents if i.side == "SELL"]
            next_port, oms_events, _ = self.router.execute_batch(
                mission_id=self.mission_id,
                intents=[replace(i, bandit_decision=decision) if i.side == "BUY" else i for i in intents],
                quotes=quote_map,
                portfolio=self._portfolio_with_canonical_risk(self.portfolio),
                market_status="open" if market_status == "open" else "closed",
                db=self._checkpoint_dsn,
            )
            for ev in oms_events:
                self.blotter.append(ev.to_payload())
                self._track_bandit_fill(ev, next_port)
                if ev.filled_quantity > 0 and ev.average_fill_price is not None:
                    key = (ev.security_id, ev.venue)
                    if ev.side == "BUY":
                        old_qty = max(0, self.portfolio.held_shares.get(key, 0) - ev.filled_quantity)
                        old_cost = self._position_invested_cost.get(key, Decimal("0.00"))
                        self._position_invested_cost[key] = _q2(old_cost + ev.average_fill_price * ev.filled_quantity)
                        self._position_issuers[key] = meta_lookup.get(ev.security_id, {}).get("issuer", ev.security_id)
                        self._position_sectors[key] = meta_lookup.get(ev.security_id, {}).get("sector", "Unknown")
                        self._position_factors[key] = next((u.factor_exposures for u in universe if u.security_id == ev.security_id and u.venue == ev.venue), {})
                        self._last_mark_prices[key] = ev.average_fill_price
                        self.held_entry_prices[key] = _q2(
                            (self.held_entry_prices.get(key, ev.average_fill_price) * old_qty
                             + ev.average_fill_price * ev.filled_quantity)
                            / max(1, old_qty + ev.filled_quantity)
                        )
                        self.held_horizons[key] = ev.horizon
                        if ev.stop_loss_price is not None:
                            self.held_stop_prices[key] = ev.stop_loss_price
                        if ev.target_price is not None:
                            self.held_target_prices[key] = ev.target_price
                    elif next_port.held_shares.get(key, 0) == 0:
                        entry_px = self.held_entry_prices.pop(key, ev.average_fill_price)
                        self.held_horizons.pop(key, None)
                        rep = self.settlement_wf.evaluate_trade(
                            ExecutedTradeOutcome(
                                client_order_id=ev.client_order_id,
                                security_id=ev.security_id,
                                venue=ev.venue,
                                horizon=ev.horizon,
                                regime="OPEN_WORLD_LIVE",
                                quantity=ev.filled_quantity,
                                expected_entry_price=entry_px,
                                actual_entry_price=entry_px,
                                exit_price=ev.average_fill_price,
                                intraday_low_price=min(entry_px, ev.average_fill_price),
                                intraday_high_price=max(entry_px, ev.average_fill_price),
                                predicted_win_prob=Decimal("0.60"),
                                thesis_driver="autonomous_roundtrip",
                            )
                        )
                        self.settlement_reports.append(asdict(rep))
                        if self.secondary_brain is not None:
                            try:
                                self.secondary_brain.record_trade_lesson(
                                    security_id=ev.security_id,
                                    lesson_id=ev.client_order_id,
                                    lesson_text=rep.lesson_summary,
                                    decision_ts=decision_ts,
                                )
                            except Exception as exc:
                                # Trade, portfolio and attribution are already committed; preserve
                                # the lesson error for operations rather than hiding it.
                                self._last_persistence_error = type(exc).__name__
                        self.held_stop_prices.pop(key, None)
                        self.held_target_prices.pop(key, None)
                        self.held_entry_prices.pop(key, None)
                        self._position_invested_cost.pop(key, None)
                        self._position_issuers.pop(key, None)
                        self._position_sectors.pop(key, None)
                        self._position_factors.pop(key, None)
                        self._last_mark_prices.pop(key, None)

            self.portfolio = next_port
            for candidate in universe:
                self._last_mark_prices[(candidate.security_id, candidate.venue)] = candidate.quote.ltp
            realized_total = Decimal("0.00")
            for bp in self.blotter:
                if bp.get("side") == "SELL" and bp.get("realized_pnl_delta_inr") is not None:
                    try:
                        realized_total += Decimal(str(bp["realized_pnl_delta_inr"]))
                    except Exception:
                        continue
            open_mark_value = sum(
                (self._last_mark_prices.get(k, self.held_entry_prices.get(k, Decimal("0.00"))) * qty
                 for k, qty in self.portfolio.held_shares.items() if qty > 0),
                Decimal("0.00"),
            )
            marked_equity = _q2(
                self.portfolio.settled_cash_inr + self.portfolio.unsettled_t1_cash_inr + open_mark_value
            )
            updated_peak = max(self.portfolio.peak_equity_inr, marked_equity)
            drawdown_halt = (
                marked_equity <= Decimal("0.00")
                or self.portfolio.peak_equity_inr - marked_equity >= self.router.risk_engine.ceilings.max_drawdown_inr
            )
            self.portfolio = replace(
                self.portfolio,
                realized_today_pnl_inr=realized_total,
                current_equity_inr=marked_equity,
                peak_equity_inr=updated_peak,
                protective_halt=self.portfolio.protective_halt or drawdown_halt,
            )
            if drawdown_halt:
                self.portfolio = replace(self.portfolio, protective_halt=True)
                logging.error("Virtual risk drawdown freeze engaged; new buys blocked")
            enriched_rows: list[dict[str, Any]] = []
            for r in analysis_rows:
                d = r.to_json_dict()
                meta_i = meta_lookup.get(r.security_id, {})
                d["symbol"] = meta_i.get("symbol", r.issuer)
                d["instrument_key"] = meta_i.get("instrument_key", f"{r.venue}_EQ|{r.security_id}")
                prof = self.stability_cache.get((r.security_id, r.venue))
                t = self.tech_cache.get((r.security_id, r.venue))
                if prof is not None:
                    d["trend_regime"] = prof.stability_regime
                    d["stability_score"] = prof.stability_score
                    d["rsi14"] = str(prof.rsi14)
                    d["ema9"] = str(prof.ema9)
                    d["ema21"] = str(prof.ema21)
                    d["rvol"] = str(prof.rvol_20d)
                    d["lgbm_prob"] = str(prof.lgbm_win_prob)
                elif t is not None:
                    d["trend_regime"] = t.trend_regime
                    d["rsi14"] = str(t.rsi14)
                    d["ema9"] = str(t.ema9)
                    d["ema21"] = str(t.ema21)
                enriched_rows.append(d)

                # Queue skipped candidates for real live-price counterfactual tracking!
                if r.proposal_action == "SKIP" and r.eligible and r.ltp_inr > Decimal("0"):
                    skey = (r.security_id, r.venue)
                    if skey not in self.pending_shadow_skips:
                        self.pending_shadow_skips[skey] = {
                            "entry_price": r.ltp_inr,
                            "decision_ts": decision_ts,
                            "horizon": r.horizon,
                            "rejection_source": (
                                "cost_hurdle" if "cost_hurdle" in r.critic_note else "critic_veto"
                            ),
                            "stability_regime": d.get("trend_regime", "RANGE"),
                        }

            self.latest_analysis_table = enriched_rows
            self._append_mission_control("armed", f"cycle:{phase}:orders={len(oms_events)}")
            return {
                **self._unlocked_status(),
                "cycle_executed": True,
                "phase": phase,
                "orders_processed": len(oms_events),
            }

    def _portfolio_with_canonical_risk(self, state: PortfolioRiskSnapshot) -> PortfolioRiskSnapshot:
        """Supply per-position identities, canonical sectors/factors, and cost basis to the hard gate."""
        return replace(
            state,
            position_issuers=dict(self._position_issuers),
            position_sectors=dict(self._position_sectors),
            position_factor_exposures={k: dict(v) for k, v in self._position_factors.items()},
            held_cost_basis_inr=dict(self._position_invested_cost),
        )

    def _make_bull_bear_critic_hook(
        self,
        meta_lookup: Mapping[str, Mapping[str, str]],
        decision_ts: datetime,
    ) -> CriticHook:
        def _hook(row: CandidateMarketRow, horizon: str) -> tuple[bool, str]:
            assert self._reader_token_path is not None
            api_key = self._reader_token_path.read_text(encoding="utf-8").strip()
            spread_bps = _q2((row.quote.ask - row.quote.bid) * Decimal("10000") / row.quote.ltp)
            prof = self.stability_cache.get((row.security_id, row.venue))
            meta = meta_lookup.get(row.security_id, {})
            sym = str(meta.get("symbol") or row.issuer)
            rag_hits = (
                self.secondary_brain.retrieve_hybrid_context(
                    security_id=row.security_id,
                    issuer=row.issuer,
                    sector=row.sector,
                    decision_ts=decision_ts,
                    limit=4,
                )
                if self.secondary_brain is not None
                else []
            )
            net_est = _q2(self.active_order_notional_inr * row.expected_gross_move_bps / Decimal("10000") - Decimal("46"))
            res = evaluate_bull_bear_thesis(
                http_client=self._ai_http,
                api_base=self._omniroute_api_base,
                api_key=api_key,
                model_id=self._omniroute_model_id,
                symbol=sym,
                issuer=row.issuer,
                security_id=row.security_id,
                venue=row.venue,
                sector=row.sector,
                ltp=row.quote.ltp,
                spread_bps=spread_bps,
                expected_net_inr=net_est,
                proposed_horizon=horizon,
                stability_regime=prof.stability_regime if prof else "RANGE",
                stability_score=prof.stability_score if prof else 50.0,
                ema9=prof.ema9 if prof else row.quote.ltp,
                ema21=prof.ema21 if prof else row.quote.ltp,
                ema50=prof.ema50 if prof else row.quote.ltp,
                rsi14=prof.rsi14 if prof else Decimal("50.0"),
                atr14_bps=prof.atr14_bps if prof else Decimal("120.0"),
                rvol_20d=prof.rvol_20d if prof else Decimal("1.0"),
                vwap_intraday=prof.vwap_intraday if prof else row.quote.ltp,
                lgbm_win_prob=prof.lgbm_win_prob if prof else row.ml_win_probability,
                rag_passages=rag_hits,
                playbook_rules=self.active_playbook_rules,
            )
            card = {
                "instrument_key": row.instrument_key or f"{row.venue}_EQ|{row.security_id}",
                "security_id": row.security_id,
                "venue": row.venue,
                "symbol": sym,
                "issuer": row.issuer,
                "asset_class": meta.get("asset_class", "EQUITY"),
                "decision_ts": decision_ts.isoformat(),
                "ltp_inr": str(row.quote.ltp),
                "expected_net_inr": str(net_est),
                "stability_regime": prof.stability_regime if prof else "RANGE",
                "stability_score": prof.stability_score if prof else 50.0,
                "lgbm_win_prob": str(prof.lgbm_win_prob if prof else row.ml_win_probability),
                "rag_hits": len(rag_hits),
                "approved": bool(res["approve"]),
                **res,
            }
            self._persist_hypothesis_card(card, decision_ts)
            verdict_note = f"[{res['chosen_horizon']} · {res['confidence_pct']}% · RAG({len(rag_hits)})] {res['critic_verdict']}"
            return bool(res["approve"]), verdict_note[:140]

        return _hook

    def _evaluate_open_positions_lifecycle(
        self,
        quote_map: Mapping[tuple[str, VenueCode], L2BookTop],
        analysis_rows: list[Any],
        intents: list[OrderIntent],
        meta_lookup: Mapping[str, Mapping[str, str]],
        decision_ts: datetime,
    ) -> None:
        already_selling = {(i.security_id, i.venue) for i in intents if i.side == "SELL"}
        for (sec_id, ven), qty in sorted(self.portfolio.held_shares.items()):
            if qty <= 0 or (sec_id, ven) in already_selling:
                continue
            q = quote_map.get((sec_id, ven))
            if q is None:
                continue
            entry_px = self.held_entry_prices.get((sec_id, ven), q.ltp)
            cur_h = self.held_horizons.get((sec_id, ven), "swing_1_5d")
            meta = meta_lookup.get(sec_id, {"issuer": sec_id, "sector": "Equity"})

            if self._exit_review_hook is not None:
                try:
                    should_exit, note = self._exit_review_hook(
                        str(meta.get("issuer", sec_id)), sec_id, ven, entry_px, q.bid, decision_ts
                    )
                    act = "EXIT" if should_exit else "HOLD"
                except Exception:
                    act, note = "HOLD", "exit_monitor_hold"
            elif self._reader_token_path is not None and self._reader_token_path.is_file():
                try:
                    api_key = self._reader_token_path.read_text(encoding="utf-8").strip()
                    prof = self.stability_cache.get((sec_id, ven))
                    rag_hits = (
                        self.secondary_brain.retrieve_hybrid_context(
                            security_id=sec_id,
                            issuer=str(meta.get("issuer", sec_id)),
                            sector=str(meta.get("sector", "Equity")),
                            decision_ts=decision_ts,
                            limit=3,
                        )
                        if self.secondary_brain is not None
                        else []
                    )
                    can_promote = cur_h == "intraday_15m" and ven != "MCX" and q.bid > entry_px
                    act, note = evaluate_position_lifecycle(
                        http_client=self._ai_http,
                        api_base=self._omniroute_api_base,
                        api_key=api_key,
                        model_id=self._omniroute_model_id,
                        issuer=str(meta.get("issuer", sec_id)),
                        security_id=sec_id,
                        current_horizon=cur_h,
                        entry_price=entry_px,
                        current_bid=q.bid,
                        stability_regime=prof.stability_regime if prof else "RANGE",
                        ema9=prof.ema9 if prof else q.ltp,
                        ema21=prof.ema21 if prof else q.ltp,
                        vwap_intraday=prof.vwap_intraday if prof else q.ltp,
                        rsi14=prof.rsi14 if prof else Decimal("50"),
                        rag_passages=rag_hits,
                        can_promote_to_swing=can_promote,
                    )
                except Exception:
                    act, note = "HOLD", "lifecycle_monitor_hold"
            else:
                act, note = "HOLD", "held_position_monitor"

            if act == "PROMOTE_TO_SWING":
                self.held_horizons[(sec_id, ven)] = "swing_1_5d"
                # Raise stop-loss to entry breakeven on swing promotion!
                self.held_stop_prices[(sec_id, ven)] = entry_px
                if self._checkpoint_dsn:
                    tr_id = market_digest(("promote", sec_id, ven, decision_ts.isoformat()))
                    try:
                        with transaction(self._checkpoint_dsn) as conn:
                            conn.execute(
                                """
                                INSERT INTO research_v1.position_horizon_transitions (
                                    transition_id, experiment_id, book_id, security_id, venue,
                                    from_horizon, to_horizon, action_taken, rationale, decision_ts, payload
                                ) VALUES (%s, %s, %s, %s, %s, %s, 'swing_1_5d', 'PROMOTE_TO_SWING', %s, %s, %s)
                                ON CONFLICT (transition_id) DO NOTHING
                                """,
                                (
                                    tr_id,
                                    self.experiment_id,
                                    self.book_id,
                                    sec_id,
                                    ven,
                                    cur_h,
                                    note,
                                    decision_ts,
                                    Jsonb({"from": cur_h, "to": "swing_1_5d", "note": note}),
                                ),
                            )
                    except Exception:
                        pass
            elif act == "EXIT":
                intents.append(
                    OrderIntent(
                        client_order_id=market_digest(("ai-exit", self.experiment_id, self.book_id, sec_id, ven, decision_ts.isoformat()))[:20],
                        experiment_id=self.experiment_id,
                        book_id=self.book_id,
                        security_id=sec_id,
                        venue=ven,
                        issuer=str(meta.get("issuer", sec_id)),
                        sector=str(meta.get("sector", "Equity")),
                        side="SELL",
                        order_type="LIMIT",
                        horizon=cur_h,
                        quantity=qty,
                        decision_ts=decision_ts,
                        limit_price=q.bid,
                        instrument_key=str(meta.get("instrument_key") or f"{ven}_EQ|{sec_id}"),
                    )
                )

            for idx, arow in enumerate(analysis_rows):
                if arow.security_id == sec_id and arow.venue == ven and arow.proposal_action == "HOLD":
                    analysis_rows[idx] = replace(
                        arow,
                        proposal_action="EXIT" if act == "EXIT" else "HOLD",
                        critic_note=f"[SWING PROMOTED] {note}" if act == "PROMOTE_TO_SWING" else note,
                    )

    def search_instruments(self, query: str, segment: str = "ALL", limit: int = 25) -> list[dict[str, Any]]:
        today = datetime.now(UTC).astimezone(IST).date()
        if self.catalog.count() == 0:
            col = self._make_collector(today)
            if col is not None:
                self.catalog.ensure_loaded(col, today)
        results = self.catalog.search(query, asset_filter=segment.upper(), limit=limit)
        # Attach live radar LTP & % change if already swept
        enriched: list[dict[str, Any]] = []
        for item in results:
            pulse = self.radar_pulse_map.get(item["instrument_key"])
            d = dict(item)
            if pulse is not None:
                d["ltp"] = pulse.ltp
                d["change_pct"] = pulse.change_pct
                d["turnover_cr"] = pulse.turnover_cr
            enriched.append(d)
        return enriched

    def get_live_chart_bundle(
        self,
        instrument_key: str,
        interval: Literal["1m", "5m", "15m", "1D"] = "15m",
    ) -> dict[str, Any]:
        """Return chart snapshot without letting a slow upstream feed block dashboard/API health."""
        now_ist = datetime.now(UTC).astimezone(IST)
        self.selected_chart_key = instrument_key
        cache_key = (instrument_key, interval)
        now_mono = monotonic()
        cached = self._chart_cache.get(cache_key)
        if cached is not None and now_mono - cached[0] <= self._chart_ttl_seconds:
            return {**cached[1], "stale": False, "source_error": None}

        # Do not queue concurrent dashboard chart calls behind a slow feed request.
        if not self._chart_lock.acquire(blocking=False):
            if cached is not None:
                return {**cached[1], "stale": True, "source_error": "market_feed_busy"}
            raise ValidationError("Market chart feed is busy; retry shortly.")
        try:
            col = self._make_collector(now_ist.date(), timeout=self._chart_timeout_seconds)
            if col is None:
                return {
                    "instrument_key": instrument_key,
                    "interval": interval,
                    "candles": [],
                    "quote_depth": None,
                    "instrument": None,
                    "stale": True,
                    "source_error": "market_data_credentials_unavailable",
                }

            self.catalog.ensure_loaded(col, now_ist.date())
            rec = self.catalog.by_key.get(instrument_key)
            candles = fetch_chart_candles(col, instrument_key, interval, now_ist.date())
            try:
                q_resp = col.request_json(
                    "GET", "/v2/market-quote/quotes", params={"instrument_key": instrument_key}
                )
                q_map = q_resp.get("data") or {}
                q_first = next(iter(q_map.values()), {}) if isinstance(q_map, Mapping) else {}
                if isinstance(q_first, Mapping) and q_first:
                    self.latest_l2_depth[instrument_key] = {
                        "ltp": q_first.get("last_price"),
                        "volume": q_first.get("volume"),
                        "ohlc": q_first.get("ohlc"),
                        "depth": q_first.get("depth"),
                        "updated_at": now_ist.isoformat(),
                    }
            except (ConnectionError, httpx.HTTPError, ValidationError) as exc:
                logging.warning("Chart quote refresh failed (%s)", type(exc).__name__)

            gtt = None
            if rec is not None:
                key = (rec.security_id, rec.venue)
                if self.portfolio.held_shares.get(key, 0) > 0:
                    gtt = {
                        "held_qty": self.portfolio.held_shares[key],
                        "entry_price": str(self.held_entry_prices.get(key, "")),
                        "stop_loss": str(self.held_stop_prices.get(key, "")),
                        "target": str(self.held_target_prices.get(key, "")),
                    }

            bundle = {
                "instrument_key": instrument_key,
                "interval": interval,
                "instrument": asdict(rec) if rec else {"instrument_key": instrument_key, "symbol": instrument_key},
                "candles": candles,
                "quote_depth": self.latest_l2_depth.get(instrument_key),
                "active_position": gtt,
                "stale": False,
                "source_error": None,
            }
            self._chart_cache[cache_key] = (monotonic(), bundle)
            return bundle
        except Exception as exc:
            logging.warning("Chart endpoint unavailable (%s)", type(exc).__name__)
            if cached is not None:
                return {**cached[1], "stale": True, "source_error": type(exc).__name__}
            return {
                "instrument_key": instrument_key,
                "interval": interval,
                "candles": [],
                "quote_depth": self.latest_l2_depth.get(instrument_key),
                "instrument": {"instrument_key": instrument_key, "symbol": instrument_key},
                "active_position": None,
                "stale": True,
                "source_error": type(exc).__name__,
            }
        finally:
            self._chart_lock.release()

    def analyze_single_instrument_on_demand(self, instrument_key: str) -> dict[str, Any]:
        """Run full 60-Day Stability + LightGBM + 1024-D pgvector RAG + Bull/Bear Debate on ANY searched symbol."""
        now_ist = datetime.now(UTC).astimezone(IST)
        self.selected_chart_key = instrument_key
        col = self._make_collector(now_ist.date())
        if col is None:
            raise ValidationError("Live Upstox connection unavailable.")
        self.catalog.ensure_loaded(col, now_ist.date())
        rec = self.catalog.by_key.get(instrument_key)
        if rec is None:
            raise ValidationError(f"Unknown instrument_key: {instrument_key}")

        meta = {
            "instrument_key": rec.instrument_key,
            "security_id": rec.security_id,
            "venue": rec.venue,
            "segment": rec.segment,
            "symbol": rec.symbol,
            "issuer": rec.name,
            "sector": "Commodity" if rec.asset_class == "COMMODITY" else "Indian_Equity",
            "asset_class": rec.asset_class,
        }
        if self.secondary_brain is not None:
            self.secondary_brain.sync_live_market_knowledge(col, [meta], now_ist)
            d_bars = self.secondary_brain.fetch_cached_daily_candles(col, instrument_key, now_ist.date())
            i_bars = self.secondary_brain.fetch_cached_intraday_candles(col, instrument_key, now_ist.astimezone(UTC))
        else:
            d_bars, i_bars = [], []

        q_payload = col.request_json("GET", "/v2/market-quote/quotes", params={"instrument_key": instrument_key})
        cands = parse_upstox_full_quotes_to_candidates(
            q_payload,
            [meta],
            decision_ts=now_ist,
            daily_candles_by_key={instrument_key: d_bars},
            intraday_candles_by_key={instrument_key: i_bars},
            tech_out=self.tech_cache,
            stability_out=self.stability_cache,
            lgbm_model=self.lgbm_model,
            require_real_l2_depth=False,
        )
        if not cands:
            raise ValidationError(f"No live quote returned for {instrument_key}")

        row = cands[0]
        hook = self._make_bull_bear_critic_hook({rec.security_id: meta}, now_ist)
        hook(row, "swing_1_5d")
        return self.thesis_cards[0] if self.thesis_cards else {"instrument_key": instrument_key, "status": "analyzed"}

    def full_portfolio_payload(self) -> dict[str, Any]:
        summary = self.status_dict()
        top_radar = sorted(
            self.radar_pulse_map.values(),
            key=lambda p: (-p.turnover_cr, -abs(p.change_pct)),
        )[:24]
        return {
            "summary": summary,
            "radar_leaders": [asdict(r) for r in top_radar],
            "thesis_cards": self.thesis_cards[:12],
            "analysis_table": self.latest_analysis_table,
            "blotter": self.blotter[-100:],
            "shadow_scoreboard": self.shadow_stats,
            "playbook": {
                "version": self.active_playbook_version,
                "rules": self.active_playbook_rules,
            },
        }


def create_virtual_paper_app(
    *,
    operator_token: str,
    viewer_token: str,
    engine: LiveVirtualTradingEngine,
) -> FastAPI:
    """Create FastAPI app for Open-World Continuous Cognitive Virtual Trading."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        engine.start_background_workers()
        try:
            yield
        finally:
            engine.stop_background_workers()

    app = FastAPI(
        title="Open-World Cognitive Virtual Trading Worker",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    configure_local_api(app, operator_token)
    op_guard = bearer_guard(operator_token, viewer_token)
    ro_guard = bearer_guard(operator_token, viewer_token, read_only=True)

    @app.get("/health")
    def health() -> dict[str, Any]:
        st = engine.status_dict()
        return {
            "status": "alive",
            "mode": engine.mode,
            "paper_only": True,
            "live_orders_enabled": False,
            "lifecycle_state": st["lifecycle_state"],
            "radar_tick_count": st["radar_tick_count"],
            "market_feed": "ready" if engine.market_feed_ready() else "degraded_or_not_verified",
            "market_feed_ready": engine.market_feed_ready(),
            "market_open_scans_completed": st.get("market_open_scans_completed", 0),
            "source_health": st.get("source_health", {}),
        }

    @app.get("/ready")
    def ready() -> JSONResponse:
        st = engine.status_dict()
        feed_ready = engine.market_feed_ready()
        return JSONResponse(
            {"status": "ready" if feed_ready else "degraded", "paper_only": True, "live_orders_enabled": False, **st},
            status_code=200 if feed_ready else 503,
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/market/v2/status", dependencies=[Depends(ro_guard)])
    def read_status() -> Response:
        return Response(market_json(engine.status_dict()), media_type="application/json")

    @app.get("/market/v2/missions", dependencies=[Depends(ro_guard)])
    def get_missions() -> Response:
        st = engine.status_dict()
        return Response(market_json({"missions": [st], **st}), media_type="application/json")

    @app.post("/market/v2/missions", dependencies=[Depends(op_guard)])
    def post_missions(body: VirtualMissionActionBody) -> Response:
        try:
            updated = engine.apply_command(body)
        except ValidationError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ConnectionError as exc:
            raise HTTPException(503, f"Live market feed unreachable: {exc}") from exc
        return Response(market_json(updated), media_type="application/json")

    @app.get("/market/v2/virtual-portfolio", dependencies=[Depends(ro_guard)])
    def get_virtual_portfolio() -> Response:
        if not engine._lock.acquire(timeout=0.25):
            return Response(
                market_json({"summary": engine.status_dict(), "data_busy": True, "retryable": True}),
                status_code=503,
                media_type="application/json",
                headers={"Retry-After": "1", "Cache-Control": "no-store"},
            )
        try:
            payload = engine.full_portfolio_payload()
        finally:
            engine._lock.release()
        return Response(market_json(payload), media_type="application/json")

    @app.get("/market/v2/search", dependencies=[Depends(ro_guard)])
    def search_market(
        q: str = Query(default="", max_length=64),
        segment: str = Query(default="ALL", max_length=16),
        limit: int = Query(default=25, ge=1, le=50),
    ) -> Response:
        items = engine.search_instruments(q, segment=segment, limit=limit)
        return Response(market_json({"query": q, "count": len(items), "results": items}), media_type="application/json")

    @app.get("/market/v2/chart", dependencies=[Depends(ro_guard)])
    def get_chart(
        instrument_key: str = Query(min_length=3, max_length=64),
        interval: Literal["1m", "5m", "15m", "1D"] = Query(default="15m"),
    ) -> Response:
        bundle = engine.get_live_chart_bundle(instrument_key, interval=interval)
        status = 206 if bundle.get("stale") else 200
        return Response(
            market_json(bundle),
            status_code=status,
            media_type="application/json",
            headers={"Cache-Control": "no-store", "X-Market-Data-Stale": "true" if bundle.get("stale") else "false"},
        )

    @app.post("/market/v2/analyze-instrument", dependencies=[Depends(op_guard)])
    def post_analyze_instrument(body: AnalyzeInstrumentBody) -> Response:
        try:
            card = engine.analyze_single_instrument_on_demand(body.instrument_key)
        except ValidationError as exc:
            raise HTTPException(400, str(exc)) from exc
        except (ConnectionError, httpx.HTTPError, TimeoutError) as exc:
            raise HTTPException(503, "Market feed temporarily unavailable; existing paper positions were not changed.") from exc
        except Exception as exc:
            raise HTTPException(502, f"Analysis error: {type(exc).__name__}") from exc
        return Response(market_json(card), media_type="application/json")

    return app


def start_virtual_paper_api(rotate: Callable[[Path], str]) -> FastAPI:
    mode_env = os.getenv("MARKET_DATA_MODE", "forward_paper")
    mode: Literal["forward_paper", "shadow_live"] = (
        "shadow_live" if mode_env == "shadow_live" else "forward_paper"
    )
    operator_dir = Path("/run/market/operator")
    viewer_dir = Path("/run/market/viewer")
    op_tok = rotate(operator_dir / "token")
    vw_tok = rotate(viewer_dir / "viewer_token")

    upstox_tok = Path(os.getenv("UPSTOX_TOKEN_FILE", "/run/secrets/upstox_analytics_token"))
    reader_tok = Path(os.getenv("READER_API_KEY_FILE", "/run/secrets/omniroute_reader"))
    api_base = os.getenv("READER_API_BASE", "http://omniroute:20128/v1").rstrip("/")
    model_id = os.getenv("OMNIROUTE_READER_MODEL") or os.getenv("READER_MODEL", "vio/Default")
    ckpt = connection_dsn("RESEARCH_V2_CHECKPOINT") or None
    reader_dsn = connection_dsn("RESEARCH_V2_READER") or ckpt
    ingest_dsn = connection_dsn("RESEARCH_V2_INGEST") or None

    shared_tech_cache: dict[tuple[str, VenueCode], MultiBarTechnicals] = {}
    sec_brain = (
        LiveSecondaryBrain(
            ingest_dsn=ingest_dsn,
            reader_dsn=reader_dsn,
            experiment_id=f"live-{mode}",
            book_id="virtual-inr-100k",
            data_class=mode,
            authorization_id="owner-upstox-semantic-v1",
            embed_api_base=api_base,
            embed_api_key_path=reader_tok if reader_tok.is_file() else None,
        )
        if (ingest_dsn or reader_dsn)
        else None
    )
    ai_label = (
        f"omniroute -> {model_id} + Titan-1024D pgvector + LightGBM"
        if reader_tok.is_file()
        else "deterministic_only"
    )
    engine = LiveVirtualTradingEngine(
        mode=mode,
        secondary_brain=sec_brain,
        tech_cache=shared_tech_cache,
        ai_route_label=ai_label,
        checkpoint_dsn=ckpt,
        upstox_token_path=upstox_tok if upstox_tok.is_file() else None,
        reader_token_path=reader_tok if reader_tok.is_file() else None,
        omniroute_api_base=api_base,
        omniroute_model_id=model_id,
        enable_background_radar=upstox_tok.is_file(),
        quote_timeout_seconds=float(os.getenv("UPSTOX_REQUEST_TIMEOUT_SECONDS", "15")),
    )
    engine.start_background_workers()
    return create_virtual_paper_app(operator_token=op_tok, viewer_token=vw_tok, engine=engine)

