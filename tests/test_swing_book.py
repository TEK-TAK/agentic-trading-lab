"""Swing plan, risk sizing and paper book tests. All shares and prices are fictional."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal as D
import unittest

from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError
from agentic_trading_lab.swing_book import BookNotFoundError, DailyBar, SwingBookService
from agentic_trading_lab.swing_example import run_swing_example
from agentic_trading_lab.swing_storage import SQLiteTestSwingStore, SwingEvent
from agentic_trading_lab.trade_plan import RiskPolicy, TradePlan, size_plan

DAY0 = date(2026, 1, 5)
FREE = RiskPolicy(max_position=D(1), charge_rate=D(0), charge_fixed=D(0), exit_slippage=D(0))


def day(offset: int) -> date:
    return DAY0 + timedelta(days=offset)


def plan(plan_id: str = "p1", symbol: str = "FICTION", **changes) -> TradePlan:
    base = TradePlan(
        plan_id=plan_id, exchange="NSE", symbol=symbol, decided_on=DAY0,
        entry_valid_until=day(3), exit_by=day(20), entry_limit=D(500),
        stop_loss=D(490), target=D(530), reason="Test plan.",
    )
    return replace(base, **changes)


def bar(open_, high, low, close, volume=1000) -> DailyBar:
    return DailyBar(D(str(open_)), D(str(high)), D(str(low)), D(str(close)), volume)


class TradePlanTests(unittest.TestCase):
    def test_round_trips_through_plain_data(self) -> None:
        self.assertEqual(TradePlan.from_dict(plan().to_dict()), plan())
        self.assertEqual(RiskPolicy.from_dict(RiskPolicy().to_dict()), RiskPolicy())

    def test_bad_or_incomplete_plans_are_rejected(self) -> None:
        good = plan().to_dict()
        bad = [
            {**good, "stop_loss": "500"},
            {**good, "target": "499"},
            {**good, "entry_limit": 500.1},
            {**good, "entry_limit": "NaN"},
            {**good, "entry_limit": "500.001"},
            {**good, "stop_loss": "-1"},
            {**good, "exchange": "NYSE"},
            {**good, "reason": " "},
            {**good, "decided_on": "05-01-2026"},
            {**good, "entry_valid_until": good["decided_on"]},
            {**good, "exit_by": good["entry_valid_until"]},
            {**good, "quantity": 1000},
            {key: value for key, value in good.items() if key != "stop_loss"},
            "buy now",
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ValidationError):
                TradePlan.from_dict(data)


class SizingTests(unittest.TestCase):
    def size(self, policy: RiskPolicy, cash: str = "100000", **changes):
        return size_plan(plan(**changes), policy, equity=D(100000), cash_available=D(cash))

    def test_one_percent_risk_gives_one_hundred_shares(self) -> None:
        decision = self.size(FREE)
        self.assertEqual((decision.quantity, decision.planned_loss), (100, D(1000)))

    def test_position_and_cash_limits_reduce_the_share_count(self) -> None:
        self.assertEqual(self.size(replace(FREE, max_position=D("0.25"))).quantity, 50)
        self.assertEqual(self.size(FREE, cash="10499").quantity, 20)

    def test_quantity_is_the_largest_that_fits_after_costs(self) -> None:
        policy = replace(RiskPolicy(), max_position=D(1))
        decision = self.size(policy)
        self.assertLessEqual(decision.planned_loss, D(1000))
        self.assertGreater(policy.planned_loss(plan(), decision.quantity + 1), D(1000))
        self.assertLess(decision.quantity, 100)

    def test_no_share_fits_or_target_below_charges_is_rejected(self) -> None:
        self.assertFalse(self.size(FREE, cash="499").accepted)
        decision = self.size(RiskPolicy(), target=D("500.05"))
        self.assertIn("charges", decision.rejection)


class SwingBookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.store = SQLiteTestSwingStore()
        self.addCleanup(self.store.close)
        self.service = SwingBookService(self.store)
        self.service.open_book("b", D(100000), FREE)

    def run_day(self, offset: int, *prices, symbol: str = "FICTION", **options):
        return self.service.process_session(
            "b", day(offset), {f"NSE:{symbol}": bar(*prices, **options)}
        )

    def enter(self) -> None:
        self.service.submit_plan("b", plan())
        self.run_day(1, 500, 505, 498, 502)
        self.assertIn("NSE:FICTION", self.service.state("b").positions)

    def exit_of(self, events: list[SwingEvent]) -> tuple[str, str]:
        found = [e.payload for e in events if e.event_type == "EXIT_FILLED"]
        self.assertEqual(len(found), 1)
        return found[0]["reason"], found[0]["price"]

    def test_position_stays_open_and_is_marked_at_the_close(self) -> None:
        self.enter()
        state = self.service.state("b")
        self.assertEqual((state.cash, state.equity), (D(50000), D(100200)))

    def test_stop_hit(self) -> None:
        self.enter()
        self.assertEqual(self.exit_of(self.run_day(2, 498, 499, 489, 495)), ("STOP", "490.00"))
        self.assertEqual(self.service.state("b").cash, D(99000))

    def test_target_hit(self) -> None:
        self.enter()
        self.assertEqual(self.exit_of(self.run_day(2, 510, 531, 508, 529)), ("TARGET", "530.00"))
        self.assertEqual(self.service.state("b").cash, D(103000))

    def test_touching_the_target_is_not_a_fill(self) -> None:
        self.enter()
        self.run_day(2, 510, 530, 508, 529)
        self.assertIn("NSE:FICTION", self.service.state("b").positions)

    def test_gap_below_stop_loses_more_than_planned(self) -> None:
        self.enter()
        self.assertEqual(self.exit_of(self.run_day(2, 470, 475, 465, 472)), ("STOP_GAP", "470.00"))
        self.assertEqual(self.service.state("b").closed_net_pnl, D(-3000))

    def test_gap_above_target_sells_at_the_open(self) -> None:
        self.enter()
        self.assertEqual(self.exit_of(self.run_day(2, 540, 545, 480, 500)), ("TARGET", "540.00"))

    def test_stop_wins_when_one_bar_reaches_both(self) -> None:
        self.enter()
        self.assertEqual(self.exit_of(self.run_day(2, 500, 540, 485, 535))[0], "STOP")

    def test_time_exit_uses_the_close(self) -> None:
        self.enter()
        self.assertEqual(self.exit_of(self.run_day(20, 505, 510, 500, 507)), ("TIME", "507.00"))

    def test_stop_can_hit_on_the_entry_day(self) -> None:
        self.service.submit_plan("b", plan())
        self.assertEqual(self.exit_of(self.run_day(1, 505, 506, 485, 488))[0], "STOP")

    def test_open_below_the_stop_enters_and_leaves_at_the_open(self) -> None:
        self.service.submit_plan("b", plan())
        self.assertEqual(self.exit_of(self.run_day(1, 480, 495, 478, 492)), ("STOP_GAP", "480.00"))
        self.assertEqual(self.service.state("b").cash, D(100000))

    def test_entry_day_target_counts_only_after_an_open_fill(self) -> None:
        self.service.submit_plan("b", plan())
        self.run_day(1, 510, 535, 495, 520)
        self.assertIn("NSE:FICTION", self.service.state("b").positions)
        self.service.open_book("b2", D(100000), FREE)
        self.service.submit_plan("b2", plan())
        events = self.service.process_session("b2", day(1), {"NSE:FICTION": bar(499, 535, 495, 520)})
        self.assertEqual(self.exit_of(events), ("TARGET", "530.00"))

    def test_untouched_and_touched_limits_do_not_fill_and_then_expire(self) -> None:
        self.service.submit_plan("b", plan())
        self.run_day(1, 510, 512, 505, 508)
        self.run_day(2, 508, 509, 500, 505)
        self.assertEqual(self.service.state("b").cash_available, D(50000))
        events = self.run_day(3, 508, 509, 502, 505)
        self.assertEqual(events[0].payload["reason"], "EXPIRED")
        self.assertEqual(self.service.state("b").cash_available, D(100000))

    def test_an_order_past_its_last_day_never_fills(self) -> None:
        self.service.submit_plan("b", plan())
        events = self.run_day(4, 500, 505, 498, 502)
        self.assertEqual([e.event_type for e in events], ["ORDER_CANCELLED", "SESSION_CLOSED"])

    def test_no_fill_on_the_decision_day_or_without_volume(self) -> None:
        self.service.submit_plan("b", plan())
        self.run_day(0, 500, 505, 498, 502)
        self.run_day(1, 480, 480, 480, 480, volume=0)
        state = self.service.state("b")
        self.assertEqual((len(state.orders), len(state.positions)), (1, 0))

    def test_balance_carries_over_and_the_same_share_can_trade_again(self) -> None:
        self.enter()
        self.run_day(2, 498, 499, 489, 495)
        event = self.service.submit_plan(
            "b", plan("p2", decided_on=day(2), entry_valid_until=day(5))
        )
        self.assertEqual(event.payload["quantity"], 99)
        self.run_day(3, 500, 505, 498, 502)
        self.assertEqual(self.service.state("b").cash, D(99000 - 99 * 500))

    def test_waiting_orders_reserve_cash(self) -> None:
        for number in (1, 2):
            self.assertEqual(
                self.service.submit_plan("b", plan(f"p{number}", f"S{number}")).payload["quantity"], 100
            )
        self.assertEqual(self.service.submit_plan("b", plan("p3", "S3")).event_type, "PLAN_REJECTED")

    def test_duplicate_share_stale_plan_and_trade_count_are_rejected(self) -> None:
        self.service.submit_plan("b", plan())
        self.assertIn("already", self.service.submit_plan("b", plan("p2")).payload["rejection"])
        self.run_day(1, 510, 512, 505, 508)
        self.assertIn("before", self.service.submit_plan("b", plan("p3", "S3")).payload["rejection"])
        self.service.open_book("small", D(100000), replace(FREE, max_open_trades=1))
        self.service.submit_plan("small", plan())
        rejected = self.service.submit_plan("small", plan("p2", "S2"))
        self.assertIn("largest allowed number", rejected.payload["rejection"])

    def test_large_fall_halts_the_book_and_cancels_waiting_orders(self) -> None:
        self.enter()
        self.service.submit_plan("b", plan("p2", "WAIT", decided_on=day(1), entry_limit=D(100),
                                           stop_loss=D(90), target=D(130), entry_valid_until=day(9)))
        events = self.service.process_session("b", day(2), {
            "NSE:FICTION": bar(390, 395, 380, 385), "NSE:WAIT": bar(110, 112, 108, 111),
        })
        self.assertIn("BOOK_HALTED", [e.payload.get("reason") for e in events])
        state = self.service.state("b")
        self.assertEqual((state.halted, state.orders), (True, {}))
        rejected = self.service.submit_plan("b", plan("p3", "S3", decided_on=day(2), entry_valid_until=day(5)))
        self.assertIn("halted", rejected.payload["rejection"])

    def test_missing_price_saves_nothing(self) -> None:
        self.enter()
        before = self.service.events("b")
        with self.assertRaises(ValidationError):
            self.service.process_session("b", day(2), {})
        self.assertEqual(self.service.events("b"), before)

    def test_retries_are_safe_and_changes_are_conflicts(self) -> None:
        first = self.service.submit_plan("b", plan())
        self.assertEqual(self.service.submit_plan("b", plan()), first)
        filled = self.run_day(1, 500, 505, 498, 502)
        self.assertEqual(self.run_day(1, 500, 505, 498, 502), filled)
        self.assertEqual(self.service.submit_plan("b", plan()), first)
        count = len(self.service.events("b"))
        with self.assertRaises(IdempotencyConflictError):
            self.service.submit_plan("b", plan(target=D(540)))
        with self.assertRaises(IdempotencyConflictError):
            self.run_day(1, 500, 505, 498, 503)
        with self.assertRaises(IdempotencyConflictError):
            self.service.open_book("b", D(100000), RiskPolicy())
        with self.assertRaises(ValidationError):
            self.run_day(0, 500, 505, 498, 502)
        self.assertEqual(len(self.service.events("b")), count)

    def test_clashing_write_saves_none_of_its_events(self) -> None:
        with self.assertRaises(IdempotencyConflictError):
            self.store.append("b", [SwingEvent(2, "X", "new", {}), SwingEvent(1, "X", "clash", {})])
        self.assertEqual(len(self.store.load("b")), 1)

    def test_unknown_book_and_bad_bar_are_refused(self) -> None:
        with self.assertRaises(BookNotFoundError):
            self.service.state("missing")
        with self.assertRaises(ValidationError):
            bar(500, 499, 490, 495)

    def test_example_cash_matches_its_fills(self) -> None:
        store = SQLiteTestSwingStore()
        self.addCleanup(store.close)
        result = run_swing_example(store, "example")
        cash = D(100000)
        for event in result["events"]:
            if event["type"] in ("ENTRY_FILLED", "EXIT_FILLED"):
                sign = -1 if event["type"] == "ENTRY_FILLED" else 1
                cash += sign * D(event["price"]) * event["quantity"] - D(event["charges"])
                self.assertEqual(D(event["cash_after"]), cash)
        self.assertEqual(D(result["final_cash"]), cash)
        self.assertEqual(D(result["closed_net_pnl"]), cash - D(100000))
        reasons = [e["reason"] for e in result["events"] if "reason" in e]
        self.assertEqual(reasons, ["STOP_GAP", "STOP", "TARGET", "EXPIRED"])


if __name__ == "__main__":
    unittest.main()
