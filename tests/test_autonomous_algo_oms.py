"""Unit & integration tests for the 5 Autonomous Algo Workflows and Staged Live Broker OMS."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx

from agentic_trading_lab.autonomous_workflows import (
    AutonomousSkillArenaWorkflow,
    CandidateMarketRow,
    ExecutedTradeOutcome,
    ExecutionRouterWorkflow,
    MarketClockScheduler,
    ModelArenaMetrics,
    PostMarketSettlementAndAttributionWorkflow,
    RollingSignalAndResearchWorkflow,
    revalidate_pending_action,
)
from agentic_trading_lab.broker_oms import (
    BrokerReconciler,
    OmsOrderEvent,
    persist_oms_order_event,
    L2BookTop,
    LiveGraduationGate,
    OrderIntent,
    OwnerRiskCeilings,
    PaperL2ExecutionAdapter,
    PortfolioRiskSnapshot,
    PreTradeHardRiskEngine,
    SlidingWindowOpsLimiter,
    UpstoxV3LiveBrokerOMSAdapter,
)
from agentic_trading_lab.market_records import IST


def _quote(
    sec_id: str,
    venue: str,
    price: str,
    ts: datetime,
    *,
    spread: str = "0.50",
    depth: int = 500,
) -> L2BookTop:
    ltp = Decimal(price)
    half = Decimal(spread) / Decimal("2")
    return L2BookTop(
        security_id=sec_id,
        venue=venue,  # type: ignore[arg-type]
        ltp=ltp,
        bid=ltp - half,
        ask=ltp + half,
        bid_qty=depth,
        ask_qty=depth,
        observed_at=ts,
    )


class AutonomousAlgoAndOmsTests(unittest.TestCase):
    def test_workflow1_market_clock_scheduler_phases_and_inert_unarmed(self) -> None:
        holiday = date(2026, 12, 25)
        sched = MarketClockScheduler(holidays=frozenset({holiday}))

        # Unarmed mission is always inert even during prime market hours
        open_ts = datetime(2026, 12, 23, 10, 30, tzinfo=IST)
        self.assertEqual(sched.resolve_phase(open_ts, lifecycle_state="unarmed"), "inert_unarmed")
        self.assertEqual(sched.resolve_phase(open_ts, lifecycle_state="paused"), "inert_unarmed")

        # Armed weekday transitions across all 5 operational windows
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 23, 8, 30, tzinfo=IST), lifecycle_state="armed"),
            "pre_market_sync",
        )
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 23, 11, 15, tzinfo=IST), lifecycle_state="armed"),
            "continuous_signal_loop",
        )
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 23, 15, 20, tzinfo=IST), lifecycle_state="armed"),
            "intraday_auto_square_off",
        )
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 23, 16, 30, tzinfo=IST), lifecycle_state="armed"),
            "post_market_settlement",
        )
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 23, 20, 15, tzinfo=IST), lifecycle_state="armed"),
            "nightly_skill_arena",
        )
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 24, 10, 30, tzinfo=IST), lifecycle_state="armed"),
            "continuous_signal_loop",
        )
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 25, 10, 30, tzinfo=IST), lifecycle_state="armed"),
            "holiday_or_weekend_standby",
        )
        self.assertEqual(
            sched.resolve_phase(datetime(2026, 12, 26, 10, 30, tzinfo=IST), lifecycle_state="armed"),
            "holiday_or_weekend_standby",
        )

    def test_workflow2_rolling_decision_ts_screens_dedupes_and_keeps_exits_alive_on_llm_outage(self) -> None:
        # Intraday rolling cutoff at 11:15 IST (not locked to 09:00 IST!)
        decision_ts = datetime(2026, 12, 23, 11, 15, 0, tzinfo=IST)
        fresh_ts = decision_ts - timedelta(seconds=10)
        future_ts = decision_ts + timedelta(seconds=5)

        universe = [
            # Dual-listed winner: NSE has higher ADV than BSE
            CandidateMarketRow(
                security_id="INE002A01018",
                venue="NSE",
                issuer="Reliance",
                sector="Energy",
                quote=_quote("INE002A01018", "NSE", "1250.00", fresh_ts),
                adv_turnover_inr=Decimal("500000000"),
                expected_gross_move_bps=Decimal("180"),
                ml_win_probability=Decimal("0.68"),
                catalyst_urgency="high",
            ),
            CandidateMarketRow(
                security_id="INE002A01018",
                venue="BSE",
                issuer="Reliance",
                sector="Energy",
                quote=_quote("INE002A01018", "BSE", "1250.00", fresh_ts),
                adv_turnover_inr=Decimal("40000000"),
                expected_gross_move_bps=Decimal("180"),
                ml_win_probability=Decimal("0.68"),
            ),
            # Future-leaked quote (> decision_ts) -> strictly rejected
            CandidateMarketRow(
                security_id="INE009A01021",
                venue="NSE",
                issuer="Infosys",
                sector="IT",
                quote=_quote("INE009A01021", "NSE", "1900.00", future_ts),
                adv_turnover_inr=Decimal("300000000"),
                expected_gross_move_bps=Decimal("200"),
                ml_win_probability=Decimal("0.75"),
            ),
            # ASM Stage 4 surveillance -> entry blocked
            CandidateMarketRow(
                security_id="INE999A01010",
                venue="NSE",
                issuer="RestrictedCo",
                sector="Metals",
                quote=_quote("INE999A01010", "NSE", "200.00", fresh_ts),
                adv_turnover_inr=Decimal("50000000"),
                expected_gross_move_bps=Decimal("250"),
                ml_win_probability=Decimal("0.70"),
                surveillance="ASM_STAGE_4",
            ),
            # Held position breaching stop-loss -> must exit even when LLM Critic crashes!
            CandidateMarketRow(
                security_id="INE040A01034",
                venue="NSE",
                issuer="HDFCBank",
                sector="Banking",
                quote=_quote("INE040A01034", "NSE", "1680.00", fresh_ts),
                adv_turnover_inr=Decimal("600000000"),
                expected_gross_move_bps=Decimal("-60"),
                ml_win_probability=Decimal("0.30"),
            ),
        ]

        wf2 = RollingSignalAndResearchWorkflow(target_order_notional_inr=Decimal("10000.00"))

        def failing_critic(_row: CandidateMarketRow, _horizon: str) -> tuple[bool, str]:
            raise RuntimeError("OmniRoute timeout")

        rows_outage, intents_outage = wf2.run_cycle(
            experiment_id="exp1",
            book_id="book1",
            data_class="forward_paper",
            decision_ts=decision_ts,
            universe=universe,
            held_positions={("INE040A01034", "NSE"): 6},
            held_stop_prices={("INE040A01034", "NSE"): Decimal("1690.00")},
            critic_hook=failing_critic,
        )
        # LLM timeout blocks new BUYs, while mandatory SELL exit on held position still emits!
        self.assertEqual([i.side for i in intents_outage], ["SELL"])
        self.assertEqual(intents_outage[0].security_id, "INE040A01034")

        by_key = {(r.security_id, r.venue): r for r in rows_outage}
        self.assertEqual(by_key[("INE002A01018", "BSE")].exclusion_reason, "deduplicated_lower_liquidity_than_NSE")
        self.assertEqual(by_key[("INE009A01021", "NSE")].exclusion_reason, "future_quote_after_decision_ts")
        self.assertEqual(by_key[("INE999A01010", "NSE")].exclusion_reason, "surveillance_restricted:ASM_STAGE_4")

        # When Critic approves, BUY intent is emitted with stop-loss and target
        _, intents_ok = wf2.run_cycle(
            experiment_id="exp1",
            book_id="book1",
            data_class="forward_paper",
            decision_ts=decision_ts,
            universe=universe,
            held_positions={("INE040A01034", "NSE"): 6},
            held_stop_prices={("INE040A01034", "NSE"): Decimal("1690.00")},
            critic_hook=lambda _r, _h: (True, "filing_verified"),
        )
        sides = {(i.security_id, i.side) for i in intents_ok}
        self.assertEqual(sides, {("INE040A01034", "SELL"), ("INE002A01018", "BUY")})

    def test_workflow3_exit_first_t1_unsettled_cash_lock_and_stale_revalidation(self) -> None:
        now = datetime(2026, 12, 23, 10, 0, 0, tzinfo=IST)
        q_sell = _quote("INE040A01034", "NSE", "1000.00", now - timedelta(seconds=5), spread="0.20")
        q_buy = _quote("INE002A01018", "NSE", "500.00", now - timedelta(seconds=5), spread="0.20")

        # Post-downtime closed market -> decline_stale
        closed_rev = revalidate_pending_action(
            mission_id="m1",
            action_key="k" * 64,
            queued_at=now - timedelta(minutes=40),
            decision_ts=now,
            market_status="closed",
            planned_price=Decimal("500.00"),
            live_quote=q_buy,
            horizon="intraday_15m",
        )
        self.assertEqual(closed_rev.verdict, "decline_stale")

        # Settled cash is ₹2,000 (with ₹1,000 buffer -> ₹1,000 spendable).
        # Selling 10 shares @ ₹1,000 generates ~₹9,970 unsettled T+1 cash, which CANNOT fund a ₹5,000 BUY today!
        portfolio = PortfolioRiskSnapshot(
            settled_cash_inr=Decimal("2000.00"),
            unsettled_t1_cash_inr=Decimal("0.00"),
            realized_today_pnl_inr=Decimal("0.00"),
            peak_equity_inr=Decimal("100000.00"),
            current_equity_inr=Decimal("99500.00"),
            held_shares={("INE040A01034", "NSE"): 10},
        )
        sell_intent = OrderIntent(
            client_order_id="sell-hdfc-1",
            experiment_id="exp1",
            book_id="book1",
            security_id="INE040A01034",
            venue="NSE",
            issuer="HDFCBank",
            sector="Banking",
            side="SELL",
            order_type="LIMIT",
            horizon="swing_1_5d",
            quantity=10,
            decision_ts=now,
            limit_price=q_sell.bid,
        )
        buy_intent = OrderIntent(
            client_order_id="buy-rel-1",
            experiment_id="exp1",
            book_id="book1",
            security_id="INE002A01018",
            venue="NSE",
            issuer="Reliance",
            sector="Energy",
            side="BUY",
            order_type="LIMIT",
            horizon="swing_1_5d",
            quantity=10,
            decision_ts=now,
            limit_price=q_buy.ask,
            expected_net_inr=Decimal("120.00"),
        )
        router = ExecutionRouterWorkflow(
            risk_engine=PreTradeHardRiskEngine(OwnerRiskCeilings()),
            execution_port=PaperL2ExecutionAdapter("forward_paper"),
            warmup_verified=True,
        )
        # Pass BUY first in input list to prove router still executes SELL first!
        next_state, events, _ = router.execute_batch(
            mission_id="m1",
            intents=[buy_intent, sell_intent],
            quotes={("INE040A01034", "NSE"): q_sell, ("INE002A01018", "NSE"): q_buy},
            portfolio=portfolio,
        )
        self.assertEqual(events[0].side, "SELL")
        self.assertEqual(events[0].status, "COMPLETE")
        self.assertEqual(events[1].side, "BUY")
        self.assertEqual(events[1].status, "BLOCKED_RISK")
        self.assertEqual(events[1].reason, "insufficient_t1_settled_cash")
        self.assertGreater(next_state.unsettled_t1_cash_inr, Decimal("9900.00"))
        self.assertEqual(next_state.settled_cash_inr, Decimal("2000.00"))
        self.assertNotIn("HDFCBank", next_state.issuer_exposure_inr)

    def test_rehydrate_accounts_for_open_positions_pending_sales_and_realized_pnl(self) -> None:
        import os
        import psycopg
        from psycopg import sql
        from agentic_trading_lab.migration_runner import migrate_research_database
        from agentic_trading_lab.virtual_market_runtime import LiveVirtualTradingEngine

        if os.getenv("R2P_MIGRATION_TEST") != "1":
            self.skipTest("Requires an isolated research database")
        db_name = "r2p_book_reconcile_test"
        admin = "host=/run/r2p-test dbname=postgres user=www-data"
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        dsn = f"host=/run/r2p-test dbname={db_name} user=www-data"
        try:
            migrate_research_database(dsn)
            start = datetime(2026, 12, 23, 10, 0, tzinfo=IST)
            q = _quote("INE111A01025", "NSE", "500.00", start - timedelta(seconds=2))
            events = [
                OmsOrderEvent(
                    oms_event_id=f"a{i}" * 32, experiment_id="live-forward_paper", book_id="virtual-inr-100k",
                    client_order_id=f"client-{i}", execution_mode="forward_paper", security_id="INE111A01025",
                    venue="NSE", side=side, order_type="LIMIT", horizon="swing_1_5d", quantity=qty,
                    filled_quantity=qty, limit_price=q.ask, trigger_price=None, average_fill_price=price,
                    charges_inr=fee, status="COMPLETE", broker_order_id=None, sebi_ops_count=0,
                    static_ip_verified=False, decision_ts=ts, reason="fixture_fill",
                    stop_loss_price=Decimal("480.00") if side == "BUY" else None,
                    target_price=Decimal("540.00") if side == "BUY" else None,
                )
                for i, (side, qty, price, fee, ts) in enumerate([
                    ("BUY", 10, Decimal("500.00"), Decimal("10.00"), start),
                    ("SELL", 4, Decimal("510.00"), Decimal("12.00"), start + timedelta(minutes=20)),
                ], start=1)
            ]
            for e in events:
                persist_oms_order_event(dsn, e)
            engine = LiveVirtualTradingEngine(quote_fetcher=lambda _w, _t: ("open", []), watchlist=())
            engine._checkpoint_dsn = dsn
            engine._rehydrate_from_db(now=start + timedelta(minutes=30))
            self.assertEqual(engine.portfolio.held_shares[("INE111A01025", "NSE")], 6)
            self.assertEqual(engine.portfolio.settled_cash_inr, Decimal("94990.00"))
            self.assertEqual(engine.portfolio.unsettled_t1_cash_inr, Decimal("2028.00"))
            self.assertEqual(engine.portfolio.current_equity_inr, Decimal("100018.00"))
            self.assertEqual(engine.portfolio.realized_today_pnl_inr, Decimal("38.00"))
            self.assertEqual(engine._position_issuers[("INE111A01025", "NSE")], "INE111A01025")
            self.assertEqual(engine._position_sectors[("INE111A01025", "NSE")], "Equity_INE111A0")
            self.assertEqual(engine.held_stop_prices[("INE111A01025", "NSE")], Decimal("480.00"))
            self.assertEqual(engine.held_target_prices[("INE111A01025", "NSE")], Decimal("540.00"))
        finally:
            with psycopg.connect(admin, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))

    def test_intraday_squareoff_flag_never_forces_swing_position_exit(self) -> None:
        decision_ts = datetime(2026, 12, 23, 15, 20, tzinfo=IST)
        quote = _quote("INE111A01025", "NSE", "500.00", decision_ts - timedelta(seconds=2))
        candidate = CandidateMarketRow(
            security_id="INE111A01025", venue="NSE", issuer="Issuer-A", sector="IT",
            quote=quote, adv_turnover_inr=Decimal("100000000"),
            expected_gross_move_bps=Decimal("100"), ml_win_probability=Decimal("0.7"),
        )
        wf = RollingSignalAndResearchWorkflow()
        _, intents = wf.run_cycle(
            experiment_id="exp", book_id="book", data_class="forward_paper", decision_ts=decision_ts,
            universe=[candidate], held_positions={(candidate.security_id, candidate.venue): 5},
            held_horizons={(candidate.security_id, candidate.venue): "swing_1_5d"},
            market_open_continuous=False, force_intraday_square_off=True,
        )
        self.assertFalse(any(i.side == "SELL" for i in intents))

    def test_mcx_candidates_are_visible_but_cannot_generate_equity_cash_orders(self) -> None:
        now = datetime(2026, 12, 23, 11, 0, tzinfo=IST)
        q = _quote("MCX_CRUDEOIL_2027", "MCX", "6500.00", now - timedelta(seconds=2))
        c = CandidateMarketRow(
            security_id="MCX_CRUDEOIL_2027", venue="MCX", issuer="Crude Oil", sector="Commodities",
            quote=q, adv_turnover_inr=Decimal("500000000"), expected_gross_move_bps=Decimal("250"),
            ml_win_probability=Decimal("0.8"), catalyst_urgency="high",
        )
        analysis, intents = RollingSignalAndResearchWorkflow().run_cycle(
            experiment_id="exp", book_id="book", data_class="forward_paper", decision_ts=now,
            universe=[c], held_positions={}, critic_hook=lambda *_: (True, "approved"),
        )
        self.assertEqual(intents, [])
        self.assertEqual(len(analysis), 1)
        self.assertFalse(analysis[0].eligible)
        self.assertEqual(analysis[0].proposal_action, "SKIP")
        self.assertIn("contract_aware", analysis[0].critic_note)


    def test_multi_buy_batch_reserves_cash_issuer_sector_and_open_slots(self) -> None:
        now = datetime(2026, 12, 23, 10, 20, tzinfo=IST)
        q1 = _quote("INE111A01025", "NSE", "500.00", now - timedelta(seconds=2))
        q2 = _quote("INE222A01011", "NSE", "500.00", now - timedelta(seconds=2))
        q3 = _quote("INE333A01013", "NSE", "500.00", now - timedelta(seconds=2))
        def buy(key: str, issuer: str, sector: str, q: L2BookTop, qty: int, suffix: str) -> OrderIntent:
            return OrderIntent(
                client_order_id=f"batch-{suffix}", experiment_id="exp1", book_id="book1",
                security_id=key, venue="NSE", issuer=issuer, sector=sector,
                side="BUY", order_type="LIMIT", horizon="swing_1_5d", quantity=qty,
                decision_ts=now, limit_price=q.ask, expected_net_inr=Decimal("200.00"),
            )
        portfolio = PortfolioRiskSnapshot(
            settled_cash_inr=Decimal("9000.00"), unsettled_t1_cash_inr=Decimal("0.00"),
            realized_today_pnl_inr=Decimal("0.00"), peak_equity_inr=Decimal("20000.00"),
            current_equity_inr=Decimal("20000.00"),
        )
        router = ExecutionRouterWorkflow(
            risk_engine=PreTradeHardRiskEngine(OwnerRiskCeilings(
                cash_buffer_inr=Decimal("1000.00"), max_per_order_inr=Decimal("10000.00"),
                max_issuer_inr=Decimal("6000.00"), max_sector_inr=Decimal("7000.00"),
            )), execution_port=PaperL2ExecutionAdapter("forward_paper"), max_open_positions=2,
        )
        intents = [
            buy("INE111A01025", "Issuer-A", "IT", q1, 10, "a"),
            buy("INE222A01011", "Issuer-A", "IT", q2, 10, "b"),
            buy("INE333A01013", "Issuer-C", "Banking", q3, 10, "c"),
        ]
        next_state, events, _ = router.execute_batch(
            mission_id="batch-risk", intents=intents,
            quotes={(q.security_id, q.venue): q for q in (q1, q2, q3)}, portfolio=portfolio,
        )
        self.assertEqual(events[0].status, "COMPLETE")
        self.assertEqual(events[1].status, "BLOCKED_RISK")
        self.assertIn(events[1].reason, {"issuer_batch_reservation_exceeded", "sector_batch_reservation_exceeded", "cash_reservation_exceeded", "insufficient_t1_settled_cash"})
        self.assertEqual(events[2].status, "BLOCKED_RISK")
        self.assertIn(events[2].reason, {"max_open_positions_exceeded", "cash_reservation_exceeded", "insufficient_t1_settled_cash"})
        self.assertLessEqual(next_state.settled_cash_inr, Decimal("9000.00"))
        self.assertEqual(sum(q > 0 for q in next_state.held_shares.values()), 1)

    def test_multi_sell_releases_the_correct_sector_and_factor_exposures(self) -> None:
        now = datetime(2026, 12, 23, 10, 25, tzinfo=IST)
        qa = _quote("INE111A01025", "NSE", "1000.00", now - timedelta(seconds=1))
        qb = _quote("INE222A01011", "NSE", "1000.00", now - timedelta(seconds=1))
        qc = _quote("INE333A01013", "NSE", "1000.00", now - timedelta(seconds=1))
        def make(key: str, issuer: str, sector: str, side: str, qty: int, q: L2BookTop, extra=None):
            return OrderIntent(
                client_order_id=f"{side}-{key}", experiment_id="exp1", book_id="book1",
                security_id=key, venue="NSE", issuer=issuer, sector=sector, side=side,
                order_type="LIMIT", horizon="swing_1_5d", quantity=qty, decision_ts=now,
                limit_price=q.ask if side == "BUY" else q.bid,
                expected_net_inr=Decimal("100"), factor_exposures=extra or {},
            )
        initial = PortfolioRiskSnapshot(
            settled_cash_inr=Decimal("50000"), unsettled_t1_cash_inr=Decimal("0"),
            realized_today_pnl_inr=Decimal("0"), peak_equity_inr=Decimal("80000"),
            current_equity_inr=Decimal("80000"),
        )
        router = ExecutionRouterWorkflow(execution_port=PaperL2ExecutionAdapter("forward_paper"))
        buys = [
            make("INE111A01025", "Issuer-A", "IT", "BUY", 10, qa, {"rates": Decimal("0.5")}),
            make("INE222A01011", "Issuer-B", "IT", "BUY", 10, qb, {"rates": Decimal("0.5")}),
            make("INE333A01013", "Issuer-C", "Banking", "BUY", 10, qc, {"oil": Decimal("0.25")}),
        ]
        state, _, _ = router.execute_batch(
            mission_id="m", intents=buys,
            quotes={(q.security_id, q.venue): q for q in (qa,qb,qc)}, portfolio=initial,
        )
        state = __import__("dataclasses").replace(
            state,
            held_shares={("INE111A01025", "NSE"): 10, ("INE222A01011", "NSE"): 10, ("INE333A01013", "NSE"): 10},
        )
        self.assertEqual(state.sector_exposure_inr["IT"], Decimal("10002.50"))
        self.assertEqual(state.factor_exposure_inr["rates"], Decimal("5001.25"))
        sell_one = make("INE111A01025", "Issuer-A", "IT", "SELL", 10, qa)
        after_one, events_one, _ = router.execute_batch(
            mission_id="m", intents=[sell_one], quotes={(qa.security_id, qa.venue): qa}, portfolio=state,
        )
        sell_two = make("INE222A01011", "Issuer-B", "IT", "SELL", 10, qb)
        after, events_two, _ = router.execute_batch(
            mission_id="m", intents=[sell_two], quotes={(qb.security_id, qb.venue): qb}, portfolio=after_one,
        )
        events = events_one + events_two
        self.assertTrue(all(e.status == "COMPLETE" for e in events), [(e.status, e.reason) for e in events])
        self.assertEqual(after.sector_exposure_inr.get("IT", Decimal("0.00")), Decimal("0.00"))
        self.assertNotIn("rates", after.factor_exposure_inr)
        self.assertNotIn("Issuer-A", after.issuer_exposure_inr)
        self.assertNotIn("Issuer-B", after.issuer_exposure_inr)

    def test_live_broker_oms_sebi_ops_limit_static_ip_gtt_and_30s_reconciliation(self) -> None:
        now = datetime(2026, 12, 23, 10, 5, 0, tzinfo=IST)
        quote = _quote("INE002A01018", "NSE", "1250.00", now - timedelta(seconds=2))
        intent = OrderIntent(
            client_order_id="live-ord-001",
            experiment_id="exp1",
            book_id="live1",
            security_id="INE002A01018",
            venue="NSE",
            issuer="Reliance",
            sector="Energy",
            side="BUY",
            order_type="LIMIT",
            horizon="swing_1_5d",
            quantity=5,
            decision_ts=now,
            limit_price=quote.ask,
            stop_loss_price=Decimal("1225.00"),
            target_price=Decimal("1300.00"),
            expected_net_inr=Decimal("140.00"),
        )

        # 1. Unverified static IP or ungraduated paper book fails closed before network socket
        ungrad_adapter = UpstoxV3LiveBrokerOMSAdapter(
            graduation=LiveGraduationGate(
                paper_graduation_passed=False,
                settled_paper_trades=12,
                static_ip_verified=True,
                registered_static_ip="203.0.113.10",
                live_execution_authorized=True,
            ),
            access_token="live-secret-token",
        )
        blocked_ev = ungrad_adapter.execute_order(intent, quote)
        self.assertEqual(blocked_ev.status, "BLOCKED_COMPLIANCE")
        self.assertEqual(blocked_ev.reason, "paper_graduation_kpis_not_met")

        # 2. Refuses read-only analytics token filename on live OMS
        with TemporaryDirectory() as tmp:
            bad_tok = Path(tmp) / "upstox_analytics_token"
            bad_tok.write_text("ro-tok", encoding="utf-8")
            bad_adapter = UpstoxV3LiveBrokerOMSAdapter(
                graduation=LiveGraduationGate(
                    paper_graduation_passed=True,
                    settled_paper_trades=35,
                    static_ip_verified=True,
                    registered_static_ip="203.0.113.10",
                    live_execution_authorized=True,
                ),
                token_path=bad_tok,
            )
            tok_ev = bad_adapter.execute_order(intent, quote)
            self.assertEqual(tok_ev.status, "BLOCKED_COMPLIANCE")
            self.assertIn("analytics token", tok_ev.reason)

        # 3. Graduated live order + automatic GTT OCO stop/target + <10 OPS limiter + reconciliation
        calls: list[str] = []

        def mock_upstox(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            self.assertEqual(request.headers.get("Authorization"), "Bearer dedicated-oms-token")
            if request.url.path == "/v3/order/place":
                self.assertEqual(request.headers.get("X-Algo-Static-IP"), "203.0.113.10")
                return httpx.Response(
                    200,
                    json={"status": "success", "data": {"order_ids": ["UPX-9001"], "filled_quantity": 5, "average_price": 1250.25}},
                )
            if request.url.path == "/v3/order/gtt/place":
                return httpx.Response(
                    200,
                    json={"status": "success", "data": {"gtt_order_ids": ["GTT-7001"]}},
                )
            if request.url.path == "/v2/portfolio/short-term-positions":
                return httpx.Response(
                    200,
                    json={"status": "success", "data": [{"isin": "INE002A01018", "exchange": "NSE", "quantity": 5}]},
                )
            if request.url.path == "/v2/user/get-funds-and-margin":
                return httpx.Response(
                    200,
                    json={"status": "success", "data": {"equity": {"available_margin": 93740.00}}},
                )
            return httpx.Response(404)

        mock_client = httpx.Client(transport=httpx.MockTransport(mock_upstox))
        try:
            live_oms = UpstoxV3LiveBrokerOMSAdapter(
                graduation=LiveGraduationGate(
                    paper_graduation_passed=True,
                    settled_paper_trades=40,
                    static_ip_verified=True,
                    registered_static_ip="203.0.113.10",
                    live_execution_authorized=True,
                ),
                access_token="dedicated-oms-token",
                ops_limiter=SlidingWindowOpsLimiter(max_ops_per_second=9),
                client=mock_client,
            )
            ok_ev = live_oms.execute_order(intent, quote)
            self.assertEqual(ok_ev.status, "COMPLETE")
            self.assertEqual(ok_ev.broker_order_id, "UPX-9001")
            self.assertEqual(ok_ev.protective_gtt_id, "GTT-7001")
            self.assertEqual(calls[:2], ["/v3/order/place", "/v3/order/gtt/place"])

            # Exhaust remaining 7 OPS slots in the same 1-second window -> 10th call must block!
            plain_intent = OrderIntent(
                client_order_id="burst",
                experiment_id="exp1",
                book_id="live1",
                security_id="INE002A01018",
                venue="NSE",
                issuer="Reliance",
                sector="Energy",
                side="BUY",
                order_type="LIMIT",
                horizon="intraday_15m",
                quantity=1,
                decision_ts=now,
                limit_price=quote.ask,
                expected_net_inr=Decimal("20.00"),
            )
            burst_results = [live_oms.execute_order(plain_intent, quote).status for _ in range(8)]
            self.assertEqual(burst_results[:7], ["COMPLETE"] * 7)
            self.assertEqual(burst_results[7], "BLOCKED_COMPLIANCE")

            # 30s BrokerReconciler: matching state vs drifted state
            obs_pos, obs_margin = live_oms.fetch_broker_positions_and_margin()
            reconciler = BrokerReconciler()
            clean_rec = reconciler.reconcile(
                experiment_id="exp1",
                book_id="live1",
                execution_mode="live_broker",
                checked_at=now,
                expected_positions={("INE002A01018", "NSE"): 5},
                observed_positions=obs_pos,
                expected_settled_cash_inr=Decimal("93740.00"),
                observed_margin_inr=obs_margin,
            )
            self.assertTrue(clean_rec.matched)
            self.assertFalse(clean_rec.protective_halt_triggered)

            drift_rec = reconciler.reconcile(
                experiment_id="exp1",
                book_id="live1",
                execution_mode="live_broker",
                checked_at=now + timedelta(seconds=30),
                expected_positions={("INE002A01018", "NSE"): 10},
                observed_positions=obs_pos,
                expected_settled_cash_inr=Decimal("93740.00"),
                observed_margin_inr=obs_margin,
            )
            self.assertFalse(drift_rec.matched)
            self.assertTrue(drift_rec.protective_halt_triggered)
            self.assertIn("INE002A01018@NSE:expected=10,observed=5", drift_rec.discrepancy_summary)
        finally:
            mock_client.close()

    def test_workflow4_and_workflow5_attribution_auto_promotion_and_auto_rollback(self) -> None:
        wf4 = PostMarketSettlementAndAttributionWorkflow()
        attr = wf4.evaluate_trade(
            ExecutedTradeOutcome(
                client_order_id="ord-1",
                security_id="INE002A01018",
                venue="NSE",
                horizon="swing_1_5d",
                regime="BULL",
                quantity=10,
                expected_entry_price=Decimal("1000.00"),
                actual_entry_price=Decimal("1001.00"),
                exit_price=Decimal("1035.00"),
                intraday_low_price=Decimal("995.00"),
                intraday_high_price=Decimal("1040.00"),
                predicted_win_prob=Decimal("0.75"),
                thesis_driver="margin_expansion_filing",
            )
        )
        self.assertTrue(attr.won)
        self.assertEqual(attr.entry_slippage_bps, Decimal("10.00"))
        self.assertGreater(attr.mfe_bps, attr.mae_bps)

        skip_loser = wf4.score_counterfactual_skip(
            security_id="INE999A01010",
            venue="NSE",
            horizon="swing_1_5d",
            rejection_source="critic_veto",
            notional_inr=Decimal("10000.00"),
            entry_price=Decimal("500.00"),
            settled_exit_price=Decimal("485.00"),
        )
        self.assertTrue(skip_loser.filter_helped)
        self.assertLess(skip_loser.hypothetical_net_pnl_inr, Decimal("0"))

        # Workflow 5: Bandit settled-only guard + Zero-Click Autonomous Promotion + Auto-Rollback
        arena = AutonomousSkillArenaWorkflow()
        self.assertFalse(
            arena.update_bandit_arm_from_settled(
                arm_name="momentum_breakout", net_return_bps=Decimal("45.0"), is_settled=False
            )
        )
        self.assertTrue(
            arena.update_bandit_arm_from_settled(
                arm_name="momentum_breakout", net_return_bps=Decimal("45.0"), is_settled=True
            )
        )

        champ_metrics = ModelArenaMetrics(
            version_id="lgbm-v1",
            trial_id="t-00",
            settled_trades=40,
            net_return_bps=Decimal("65.0"),
            brier_score=Decimal("0.195000"),
            deflated_sharpe=Decimal("0.90"),
            max_drawdown_bps=Decimal("180.0"),
        )
        binding0 = arena.bootstrap_champion(
            experiment_id="exp1",
            book_id="book1",
            initial_version="lgbm-v1",
            metrics=champ_metrics,
        )
        self.assertEqual(binding0.generation, 0)

        # Low-sample challenger (< 30 trades) is rejected automatically
        low_sample = ModelArenaMetrics(
            version_id="gru-v2",
            trial_id="t-01",
            settled_trades=18,
            net_return_bps=Decimal("120.0"),
            brier_score=Decimal("0.180000"),
            deflated_sharpe=Decimal("1.40"),
            max_drawdown_bps=Decimal("120.0"),
        )
        ok_low, reason_low, still0 = arena.evaluate_and_auto_promote(
            current_binding=binding0,
            champion_metrics=champ_metrics,
            challenger_metrics=low_sample,
        )
        self.assertFalse(ok_low)
        self.assertEqual(reason_low, "insufficient_settled_trades")
        self.assertEqual(still0.champion_version, "lgbm-v1")

        # Strong Challenger (>= 30 trades, +35 bps net edge, DSR 1.35, better Brier, low MDD) auto-promotes!
        strong_challenger = ModelArenaMetrics(
            version_id="lgbm-ppo-ensemble-v2",
            trial_id="t-02",
            settled_trades=36,
            net_return_bps=Decimal("100.0"),
            brier_score=Decimal("0.182000"),
            deflated_sharpe=Decimal("1.35"),
            max_drawdown_bps=Decimal("165.0"),
        )
        ok_prom, reason_prom, binding1 = arena.evaluate_and_auto_promote(
            current_binding=binding0,
            champion_metrics=champ_metrics,
            challenger_metrics=strong_challenger,
        )
        self.assertTrue(ok_prom)
        self.assertEqual(reason_prom, "auto_promoted")
        self.assertEqual(binding1.generation, 1)
        self.assertEqual(binding1.champion_version, "lgbm-ppo-ensemble-v2")
        self.assertEqual(binding1.previous_champion_version, "lgbm-v1")
        self.assertEqual(binding1.promotion_source, "objective_auto_gate")

        # Live rolling drawdown breach (380 bps >= 350 bps threshold) automatically rolls back to lgbm-v1!
        rolled_back, rb_reason, binding2 = arena.check_live_drift_and_auto_rollback(
            current_binding=binding1,
            rolling_live_drawdown_bps=Decimal("380.0"),
            rolling_live_slippage_bps=Decimal("12.0"),
        )
        self.assertTrue(rolled_back)
        self.assertIn("live_drawdown=380.0bps", rb_reason)
        self.assertEqual(binding2.generation, 2)
        self.assertEqual(binding2.champion_version, "lgbm-v1")
        self.assertEqual(binding2.promotion_source, "auto_drift_rollback")

    def test_autonomous_nodered_flow_json_is_valid_and_inert_on_boot(self) -> None:
        flow_path = Path(__file__).resolve().parents[1] / "node-red" / "autonomous-trading-flow.json"
        nodes = json.loads(flow_path.read_text(encoding="utf-8"))
        injects = [n for n in nodes if n.get("type") == "inject"]
        self.assertEqual(len(injects), 5)
        for node in injects:
            self.assertFalse(node.get("once", True), f"Inject node {node['id']} must not fire on startup")
            self.assertTrue(bool(node.get("crontab")), f"Inject node {node['id']} must define weekday crontab")

    def test_live_market_virtual_money_fastapi_runtime_executes_virtual_trades_on_real_quotes(self) -> None:
        from fastapi.testclient import TestClient
        from agentic_trading_lab.virtual_market_runtime import (
            DEFAULT_NSE_WATCHLIST,
            LiveVirtualTradingEngine,
            VirtualMissionActionBody,
            create_virtual_paper_app,
            parse_upstox_full_quotes_to_candidates,
        )

        # Real Upstox /v2/market-quote/quotes payload format
        upstox_payload = {
            "status": "success",
            "data": {
                "NSE_EQ:RELIANCE": {
                    "instrument_token": "NSE_EQ|INE002A01018",
                    "last_price": 1275.0,
                    "volume": 4200000,
                    "ohlc": {"open": 1250.0, "high": 1280.0, "low": 1248.0, "close": 1252.0},
                    "depth": {
                        "buy": [{"price": 1274.80, "quantity": 400}],
                        "sell": [{"price": 1275.00, "quantity": 400}],
                    },
                }
            },
        }
        market_ts = datetime(2026, 12, 23, 10, 0, 0, tzinfo=IST)

        def live_quote_stub(watchlist, ts):
            return "open", parse_upstox_full_quotes_to_candidates(upstox_payload, watchlist, decision_ts=ts)

        engine = LiveVirtualTradingEngine(
            mode="forward_paper",
            starting_cash_inr=Decimal("100000.00"),
            quote_fetcher=live_quote_stub,
            watchlist=DEFAULT_NSE_WATCHLIST[:1],
        )
        app = create_virtual_paper_app(
            operator_token="op-secret-123",
            viewer_token="vw-secret-456",
            engine=engine,
        )
        client = TestClient(app)

        # 1. Health shows virtual paper_only=True, live_orders_enabled=False, unarmed
        health_response = client.get("/health")
        self.assertEqual(health_response.status_code, 200)
        health = health_response.json()
        self.assertIn(health["market_feed"], {"ready", "degraded_or_not_verified"})
        self.assertEqual(health["market_open_scans_completed"], 0)
        self.assertTrue(health["paper_only"])
        self.assertFalse(health["live_orders_enabled"])
        self.assertEqual(health["lifecycle_state"], "unarmed")

        # 2. Viewer token can read, but gets HTTP 403 trying to arm!
        self.assertEqual(
            client.get("/market/v2/virtual-portfolio", headers={"Authorization": "Bearer vw-secret-456"}).status_code,
            200,
        )
        self.assertEqual(
            client.post(
                "/market/v2/missions",
                json={"action": "arm", "expected_generation": 0},
                headers={"Authorization": "Bearer vw-secret-456"},
            ).status_code,
            403,
        )

        # 3. Operator arms mission & triggers market-hours virtual cycle -> virtual INR BUY executes!
        armed = client.post(
            "/market/v2/missions",
            json={"action": "arm", "expected_generation": 0},
            headers={"Authorization": "Bearer op-secret-123"},
        )
        self.assertEqual(armed.status_code, 200)
        self.assertEqual(armed.json()["lifecycle_state"], "armed")

        cycle = engine.apply_command(
            VirtualMissionActionBody(action="refresh_session", expected_generation=1),
            now=market_ts,
        )
        self.assertTrue(cycle["cycle_executed"])
        self.assertEqual(cycle["held_positions"], {"INE002A01018@NSE": 4})
        self.assertIn("active_bandit_arm", cycle)
        self.assertLess(Decimal(cycle["settled_cash_inr"]), Decimal("100000.00"))

        port_response = client.get(
            "/market/v2/virtual-portfolio",
            headers={"Authorization": "Bearer vw-secret-456"},
        )
        self.assertEqual(port_response.status_code, 200)
        port = port_response.json()
        self.assertEqual(len(port["blotter"]), 1)
        self.assertEqual(port["blotter"][0]["status"], "COMPLETE")
        self.assertFalse(port["summary"]["live_orders_enabled"])

    @staticmethod
    def _bandit_quotes(_watchlist, ts):
        opening = ts.minute == 0
        return "open", [CandidateMarketRow(
            security_id="FICTION", venue="NSE", issuer="Fiction Ltd", sector="Test",
            quote=_quote("FICTION", "NSE", "500" if opening else "470", ts - timedelta(seconds=1)),
            adv_turnover_inr=Decimal("500000000"),
            expected_gross_move_bps=Decimal("250" if opening else "-100"),
            ml_win_probability=Decimal("0.75"), catalyst_urgency="high",
        )]

    def test_chart_market_feed_timeout_returns_stale_payload_not_unhandled_error(self) -> None:
        import httpx
        from unittest.mock import patch
        from agentic_trading_lab.open_world_scanner import InstrumentRecord
        from agentic_trading_lab.virtual_market_runtime import LiveVirtualTradingEngine

        engine = LiveVirtualTradingEngine(quote_fetcher=lambda _w, _t: ("open", []), watchlist=())
        key = "NSE_EQ|INE002A01018"
        engine.catalog.by_key[key] = InstrumentRecord(
            key, "INE002A01018", "NSE", "NSE_EQ", "RELIANCE", "Reliance Industries", "EQUITY", 1, 0.05, "EQ"
        )
        fake_now = datetime(2026, 12, 23, 10, 0, tzinfo=IST)
        with patch.object(engine, "_make_collector", side_effect=ConnectionError("Upstream Upstox request failed (ReadTimeout).")):
            first = engine.get_live_chart_bundle(key, "15m")
        self.assertTrue(first["stale"])
        self.assertEqual(first["source_error"], "ConnectionError")
        self.assertEqual(first["candles"], [])

        engine._chart_cache[(key, "15m")] = (
            0.0,
            {"instrument_key": key, "interval": "15m", "candles": [{"close": "1234"}], "instrument": {"symbol": "RELIANCE"}, "quote_depth": None, "active_position": None},
        )
        with patch.object(engine, "_make_collector", side_effect=httpx.ReadTimeout("timed out")):
            stale_cached = engine.get_live_chart_bundle(key, "15m")
        self.assertTrue(stale_cached["stale"])
        self.assertEqual(stale_cached["source_error"], "ReadTimeout")
        self.assertEqual(stale_cached["candles"], [{"close": "1234"}])
        self.assertIsNotNone(fake_now)

    def test_status_and_pause_stay_responsive_while_cycle_holds_state_lock(self) -> None:
        import time
        from agentic_trading_lab.virtual_market_runtime import LiveVirtualTradingEngine, VirtualMissionActionBody

        engine = LiveVirtualTradingEngine(quote_fetcher=lambda _w, _t: ("open", []), watchlist=())
        engine.apply_command(VirtualMissionActionBody(action="arm", expected_generation=0),
                             now=datetime(2026, 12, 23, 10, 0, tzinfo=IST))
        engine.status_dict()  # prime snapshot
        engine._lock.acquire()  # simulate a long trading cycle holding state
        try:
            t0 = time.monotonic()
            st = engine.status_dict()
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertTrue(st["status_snapshot_stale"])
            self.assertFalse(st["live_orders_enabled"])
            gen = st["generation"]
            t1 = time.monotonic()
            res = engine.apply_command(VirtualMissionActionBody(action="pause", expected_generation=gen))
            self.assertLess(time.monotonic() - t1, 4.0)
            self.assertEqual(res["halt_requested"], "pause")
            self.assertEqual(engine._halt_requested, "pause")
        finally:
            engine._lock.release()

    def test_live_cycle_feed_timeout_fails_closed_preserving_portfolio_state(self) -> None:
        from agentic_trading_lab.virtual_market_runtime import LiveVirtualTradingEngine, VirtualMissionActionBody

        def failing_fetcher(_watchlist, _now):
            raise ConnectionError("Upstream Upstox request failed (ReadTimeout).")

        engine = LiveVirtualTradingEngine(quote_fetcher=failing_fetcher)
        now = datetime(2026, 12, 23, 10, 15, tzinfo=IST)
        engine.apply_command(VirtualMissionActionBody(action="arm", expected_generation=0), now=now)
        before = engine.status_dict()
        result = engine.run_live_virtual_cycle(now=now)
        after = engine.status_dict()
        self.assertFalse(result["cycle_executed"])
        self.assertTrue(result["retryable"])
        self.assertEqual(result["feed_error"], "ConnectionError")
        self.assertEqual(after["settled_cash_inr"], before["settled_cash_inr"])
        self.assertEqual(after["held_positions"], before["held_positions"])
        self.assertEqual(after["blotter_count"], before["blotter_count"])

    def test_runtime_risk_gate_blocks_real_order_proposals_and_fixed_hard_limits(self) -> None:
        from agentic_trading_lab.virtual_market_runtime import LiveVirtualTradingEngine

        engine = LiveVirtualTradingEngine(quote_fetcher=lambda _w, _ts: ("open", []), watchlist=())
        self.assertEqual(engine.router.execution_port.mode, "forward_paper")
        self.assertFalse(hasattr(engine.router, "live_orders_enabled") and engine.router.live_orders_enabled)
        limits = engine.router.risk_engine.ceilings
        self.assertEqual(limits.max_capital_inr, Decimal("100000.00"))
        self.assertEqual(limits.max_per_order_inr, Decimal("15000.00"))
        self.assertEqual(limits.max_issuer_inr, Decimal("15000.00"))
        self.assertEqual(limits.max_sector_inr, Decimal("25000.00"))

    def test_linucb_credits_original_entry_once_after_paper_settlement(self) -> None:
        from unittest.mock import patch

        import numpy as np

        from agentic_trading_lab.open_world_scanner import InstrumentRecord
        from agentic_trading_lab.simulator import ValidationError
        from agentic_trading_lab.virtual_market_runtime import LiveVirtualTradingEngine, VirtualMissionActionBody

        start = datetime(2026, 12, 23, 10, tzinfo=IST)
        instrument = InstrumentRecord(
            "NSE_EQ|FICTION", "FICTION", "NSE", "NSE_EQ", "FICTION", "Fiction Ltd", "EQUITY", 1, 0.05, "EQ"
        )

        for instant in (False, True):
            with self.subTest(instant=instant):
                engine = LiveVirtualTradingEngine(quote_fetcher=self._bandit_quotes, watchlist=())
                engine.catalog.by_key[instrument.instrument_key] = instrument
                engine.apply_command(VirtualMissionActionBody(action="arm"), now=start)
                arm = "standard_research_single"
                with patch.object(engine.linucb, "select_arm", side_effect=[arm, "tight_notional_single"]) as select:
                    engine.run_live_virtual_cycle(now=start)
                    context = select.call_args.args[0]
                    self.assertTrue(engine.portfolio.held_shares)
                    if instant:
                        for minute, depth in ((1, 2), (2, 100)):
                            engine._check_instant_holding_trigger(
                                instrument.instrument_key,
                                {"last_price": 530, "depth": {"buy": [{"price": 530, "quantity": depth}]}},
                                start + timedelta(minutes=minute),
                            )
                            if minute == 1:
                                self.assertEqual(engine.status_dict()["linucb_pending_rewards"], 0)
                    else:
                        engine.run_live_virtual_cycle(now=start + timedelta(minutes=1))
                        self.assertNotEqual(engine.active_bandit_arm, arm)
                self.assertEqual(engine.status_dict()["linucb_pending_rewards"], 1)
                self.assertEqual(engine.linucb.updates_applied, 0)
                morning = (start + timedelta(days=1)).replace(hour=8, minute=15)
                if not instant:
                    with patch.object(engine.linucb, "update_settled", return_value=False):
                        with self.assertRaisesRegex(ValidationError, "LinUCB rejected"):
                            engine.run_live_virtual_cycle(now=morning)
                    self.assertEqual(engine.status_dict()["linucb_pending_rewards"], 1)
                engine.run_live_virtual_cycle(now=morning)
                engine.run_live_virtual_cycle(now=morning + timedelta(minutes=1))
                net = engine.portfolio.settled_cash_inr - Decimal("100000")
                self.assertEqual(net > 0, instant)
                self.assertEqual(engine.linucb.updates_applied, 1)
                self.assertEqual(engine.status_dict()["linucb_pending_rewards"], 0)
                _, reward_vector = engine.linucb.snapshot_parameters()[arm]
                np.testing.assert_allclose(reward_vector, np.array(context) * float(net / 100))
                engine.run_live_virtual_cycle(now=morning.replace(hour=20))
                engine.run_live_virtual_cycle(now=morning.replace(hour=20, minute=16))
                self.assertEqual(list(engine.arena.bandit_arms), [arm])
                self.assertEqual(engine.arena.bandit_arms[arm][0], 1)

    def _check_bandit_restart(self, dsn: str) -> None:
        from unittest.mock import patch

        import numpy as np

        from agentic_trading_lab.broker_oms import persist_oms_order_event
        from agentic_trading_lab.open_world_scanner import InstrumentRecord
        from agentic_trading_lab.virtual_market_runtime import LiveVirtualTradingEngine, VirtualMissionActionBody

        friday = datetime(2026, 12, 18, 10, tzinfo=IST)
        monday = datetime(2026, 12, 21, 8, 15, tzinfo=IST)
        instrument = InstrumentRecord(
            "NSE_EQ|FICTION", "FICTION", "NSE", "NSE_EQ", "FICTION", "Fiction Ltd", "EQUITY", 1, 0.05, "EQ"
        )

        def restart(at):
            engine = LiveVirtualTradingEngine(quote_fetcher=self._bandit_quotes, watchlist=())
            engine._checkpoint_dsn = dsn
            engine._rehydrate_from_db(now=at)
            engine.catalog.by_key[instrument.instrument_key] = instrument
            return engine

        engine = restart(friday)
        engine.apply_command(VirtualMissionActionBody(action="arm"), now=friday)
        arm = "tight_notional_single"
        with patch.object(engine.linucb, "select_arm", return_value=arm) as select:
            engine.run_live_virtual_cycle(now=friday)
        context = np.array(select.call_args.args[0])
        cost = Decimal("100000") - engine.portfolio.settled_cash_inr
        self.assertGreater(cost, 0)
        for minute, depth in ((1, 2), (2, 100)):
            ts = friday + timedelta(minutes=minute)
            engine = restart(ts)
            engine._check_instant_holding_trigger(
                instrument.instrument_key,
                {"last_price": 530, "depth": {"buy": [{"price": 530, "quantity": depth}]}},
                ts,
            )
            self.assertEqual(engine.status_dict()["linucb_pending_rewards"], int(minute == 2))

        proceeds = engine.portfolio.unsettled_t1_cash_inr
        for ts in (friday + timedelta(days=1), monday - timedelta(minutes=1)):
            engine = restart(ts)
            self.assertEqual(engine.portfolio.unsettled_t1_cash_inr, proceeds)
            self.assertEqual(engine.status_dict()["linucb_pending_rewards"], 1)
            self.assertEqual(engine.linucb.updates_applied, 0)
        engine.run_live_virtual_cycle(now=monday)
        expected = engine.linucb.snapshot_parameters()
        np.testing.assert_allclose(expected[arm][1], context * float((proceeds - cost) / 100))
        expected_bps = ((proceeds - cost) * 10000 / cost).quantize(Decimal("0.01"))
        for _ in range(2):
            engine = restart(monday + timedelta(minutes=1))
            engine._rehydrate_from_db(now=monday + timedelta(minutes=2))
            self.assertEqual(engine.linucb.updates_applied, 1)
            self.assertEqual(engine.status_dict()["linucb_pending_rewards"], 0)
            self.assertEqual(engine.arena.bandit_arms, {arm: (1, expected_bps)})
            for policy, params in engine.linucb.snapshot_parameters().items():
                for actual, original in zip(params, expected[policy], strict=True):
                    np.testing.assert_array_equal(actual, original)

        # Older fills still affect cash, but no current policy can claim their results.
        for minute, side in enumerate(("BUY", "SELL")):
            ts = monday.replace(hour=10, minute=minute)
            quote = _quote("LEGACY", "NSE", "400", ts)
            intent = OrderIntent(
                client_order_id=f"legacy-{minute}", experiment_id=engine.experiment_id, book_id=engine.book_id,
                security_id="LEGACY", venue="NSE", issuer="Legacy Ltd", sector="Test",
                side=side, order_type="LIMIT", horizon="swing_1_5d", quantity=2,
                decision_ts=ts, limit_price=quote.ask if side == "BUY" else quote.bid,
            )
            event = PaperL2ExecutionAdapter("forward_paper").execute_order(intent, quote)
            self.assertEqual(event.filled_quantity, 2)
            persist_oms_order_event(dsn, event)
        with self.assertLogs(level="WARNING") as logs:
            restored = restart(monday + timedelta(days=1))
        self.assertTrue(any("no entry context" in message for message in logs.output))
        self.assertLess(restored.portfolio.settled_cash_inr, engine.portfolio.settled_cash_inr)
        self.assertEqual(restored.linucb.updates_applied, 1)
        self.assertEqual(restored.arena.bandit_arms, {arm: (1, expected_bps)})

    def test_postgres_0023_live_oms_champion_bindings_and_append_only_triggers(self) -> None:
        import os
        import psycopg
        from psycopg import sql
        from agentic_trading_lab.migration_runner import migrate_research_database
        from agentic_trading_lab.broker_oms import persist_oms_order_event

        if os.getenv("R2P_MIGRATION_TEST") != "1":
            self.skipTest("Requires an isolated research database")
        db_name = "r2p_algo_0023_test"
        admin = "host=/run/r2p-test dbname=postgres user=www-data"
        with psycopg.connect(admin, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        dsn = f"host=/run/r2p-test dbname={db_name} user=www-data"
        try:
            applied = migrate_research_database(dsn)
            self.assertEqual(len(applied), 24)
            self.assertEqual(applied[-1], "0024_shadow_and_skill_intelligence.sql")
            self._check_bandit_restart(dsn)

            now = datetime(2026, 12, 23, 10, 15, 0, tzinfo=IST)
            quote = _quote("INE002A01018", "NSE", "1250.00", now - timedelta(seconds=2))
            paper_adapter = PaperL2ExecutionAdapter("forward_paper")
            ev = paper_adapter.execute_order(
                OrderIntent(
                    client_order_id="pg-ord-1",
                    experiment_id="exp1",
                    book_id="book1",
                    security_id="INE002A01018",
                    venue="NSE",
                    issuer="Reliance",
                    sector="Energy",
                    side="BUY",
                    order_type="LIMIT",
                    horizon="swing_1_5d",
                    quantity=4,
                    decision_ts=now,
                    limit_price=quote.ask,
                    stop_loss_price=Decimal("1225.00"),
                    target_price=Decimal("1300.00"),
                    expected_net_inr=Decimal("90.00"),
                ),
                quote,
            )
            persist_oms_order_event(dsn, ev)

            reconciler = BrokerReconciler()
            reconciler.reconcile(
                experiment_id="exp1",
                book_id="book1",
                execution_mode="forward_paper",
                checked_at=now,
                expected_positions={("INE002A01018", "NSE"): 4},
                observed_positions={("INE002A01018", "NSE"): 4},
                expected_settled_cash_inr=Decimal("94990.00"),
                observed_margin_inr=Decimal("94990.00"),
                db=dsn,
            )

            arena = AutonomousSkillArenaWorkflow()
            base_m = ModelArenaMetrics(
                version_id="champ-v1",
                trial_id="tr-0",
                settled_trades=35,
                net_return_bps=Decimal("55.0"),
                brier_score=Decimal("0.190000"),
                deflated_sharpe=Decimal("0.80"),
                max_drawdown_bps=Decimal("150.0"),
            )
            b0 = arena.bootstrap_champion(
                experiment_id="exp1", book_id="book1", initial_version="champ-v1", metrics=base_m, db=dsn
            )
            chall_m = ModelArenaMetrics(
                version_id="champ-v2",
                trial_id="tr-1",
                settled_trades=38,
                net_return_bps=Decimal("95.0"),
                brier_score=Decimal("0.175000"),
                deflated_sharpe=Decimal("1.40"),
                max_drawdown_bps=Decimal("140.0"),
            )
            ok, _, b1 = arena.evaluate_and_auto_promote(
                current_binding=b0, champion_metrics=base_m, challenger_metrics=chall_m, db=dsn
            )
            self.assertTrue(ok)
            rb, _, b2 = arena.check_live_drift_and_auto_rollback(
                current_binding=b1,
                rolling_live_drawdown_bps=Decimal("400.0"),
                rolling_live_slippage_bps=Decimal("10.0"),
                db=dsn,
            )
            self.assertTrue(rb)
            self.assertEqual(b2.champion_version, "champ-v1")

            with psycopg.connect(dsn) as conn:
                gens = conn.execute(
                    "SELECT generation, champion_version, promotion_source "
                    "FROM research_v1.active_champion_bindings ORDER BY generation"
                ).fetchall()
                self.assertEqual(
                    gens,
                    [
                        (0, "champ-v1", "bootstrap"),
                        (1, "champ-v2", "objective_auto_gate"),
                        (2, "champ-v1", "auto_drift_rollback"),
                    ],
                )
                with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState), conn.transaction():
                    conn.execute("DELETE FROM research_v1.oms_orders")
        finally:
            with psycopg.connect(admin, autocommit=True) as conn:
                conn.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(db_name)))

    def test_open_world_lgbm_stability_atr_scaling_mcx_ctt_and_strict_l2_depth(self) -> None:
        from agentic_trading_lab.autonomous_workflows import select_cost_aware_horizon
        from agentic_trading_lab.broker_oms import compute_indian_charges
        from agentic_trading_lab.open_world_scanner import (
            WalkForwardLightGBMModel,
            infer_indian_sector,
            profile_instrument_stability_and_quant,
        )
        from agentic_trading_lab.virtual_market_runtime import (
            DEFAULT_NSE_WATCHLIST,
            parse_upstox_full_quotes_to_candidates,
        )

        # 1. Walk-Forward LightGBM trains on 60-day bars across symbols and outputs calibrated probabilities
        histories = {}
        for s_idx in range(4):
            bars = []
            px = 500.0 + s_idx * 100.0
            for d in range(60):
                drift = 1.004 if (d + s_idx) % 3 != 0 else 0.996
                o = px
                c = round(px * drift, 2)
                h = round(max(o, c) * 1.006, 2)
                lo = round(min(o, c) * 0.994, 2)
                bars.append([f"2026-10-{(d % 28) + 1:02d}T00:00:00+05:30", o, h, lo, c, 250000 + d * 1000, 0])
                px = c
            histories[f"NSE_EQ|TEST{s_idx}"] = bars

        lgbm = WalkForwardLightGBMModel()
        ok, brier, n_samp, oos_stats = lgbm.fit_walk_forward(histories)
        self.assertTrue(ok)
        self.assertGreaterEqual(n_samp, 80)
        self.assertGreaterEqual(brier, 0.0)
        self.assertLessEqual(brier, 1.0)
        self.assertIn("deflated_sharpe", oos_stats)
        self.assertEqual(infer_indian_sector("HDFC BANK LTD", "HDFCBANK"), "Banking")
        self.assertEqual(infer_indian_sector("HINDUSTAN AERONAUTICS LTD", "HAL"), "Defence_Aero")

        prof = profile_instrument_stability_and_quant(
            instrument_key="NSE_EQ|TEST0",
            symbol="TEST0",
            daily_candles=histories["NSE_EQ|TEST0"],
            intraday_candles=[],
            live_ltp=Decimal(str(histories["NSE_EQ|TEST0"][-1][4] * 1.01)),
            live_open=Decimal(str(histories["NSE_EQ|TEST0"][-1][4])),
            lgbm_model=lgbm,
        )
        self.assertIn(
            prof.stability_regime,
            ("CLEAN_BREAKOUT", "STABLE_ACCUMULATION", "HEALTHY_PULLBACK", "VOLATILE_CHOP", "DISTRIBUTION_DOWNTREND"),
        )

        # 2. Sub-ATR move cannot masquerade as positional_5_20d
        h_choice, _, _, _ = select_cost_aware_horizon(
            venue="NSE",
            notional_inr=Decimal("10000.00"),
            expected_gross_move_bps=Decimal("45.0"),
            spread_bps=Decimal("2.0"),
            catalyst_urgency="medium",
            market_open_continuous=True,
            atr14_bps=Decimal("160.0"),
        )
        self.assertNotEqual(h_choice, "positional_5_20d")

        # 3. Strict L2 depth mode refuses to synthesize fake ±0.05 depth when depth is absent
        now_ts = datetime(2026, 12, 23, 11, 0, 0, tzinfo=IST)
        no_depth_payload = {
            "status": "success",
            "data": {
                "NSE_EQ:RELIANCE": {
                    "instrument_token": "NSE_EQ|INE002A01018",
                    "last_price": 1250.0,
                    "volume": 100000,
                    "ohlc": {"open": 1240.0},
                }
            },
        }
        strict_rows = parse_upstox_full_quotes_to_candidates(
            no_depth_payload,
            DEFAULT_NSE_WATCHLIST[:1],
            decision_ts=now_ts,
            require_real_l2_depth=True,
        )
        self.assertEqual(strict_rows[0].quote.ask_qty, 0)

        # 4. MCX Commodity CTT charges work cleanly
        mcx_sell = compute_indian_charges(
            turnover_inr=Decimal("50000.00"),
            venue="MCX",
            side="SELL",
            horizon="intraday_15m",
        )
        self.assertGreater(mcx_sell["stt"], Decimal("0.00"))
        self.assertEqual(mcx_sell["dp"], Decimal("0.00"))


if __name__ == "__main__":
    unittest.main()
