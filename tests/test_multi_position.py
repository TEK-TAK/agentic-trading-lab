import json
import unittest
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from agentic_trading_lab import multi_position as simulator
from agentic_trading_lab.fictional_market import B, CALENDAR, market_day, opening_observations
from agentic_trading_lab.market import market_json, scan_market
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import Opening, ValidationError


def clock(step):
    return session_cutoff_ist(CALENDAR[1 + step // 2], "09:16" if step % 2 else "09:00")


def ranked(step, order, same_issuer=""):
    """Vary only fictional histories and share classes, then use the real finalizer."""
    day = market_day(clock(step).date().isoformat())
    gross = {code: 200 - 40 * i for i, code in enumerate(order)}
    history = tuple(replace(m, change_inr=Decimal(gross.get(m.series, 0))) for m in day.history)
    listings = tuple(replace(r, security=replace(r.security, issuer=B.issuer))
                     if r.security.code in same_issuer else r for r in day.listings)
    return scan_market(replace(day, history=history, listings=listings))


def quotes(step):
    return {(code, venue): q for (day, code, venue), q in opening_observations().items()
            if day == clock(step).date()}


def advance(step, previous=None, decision=None, *, prices=None, blocked=None):
    result = simulator.multi_step(
        step=step, at=clock(step), previous=previous, decision=decision, blocked_reason=blocked,
        quotes=quotes(step) if prices is None else prices,
    )
    return json.loads(market_json({"step": step, "as_of": clock(step), **result}))


class MultiPositionTests(unittest.TestCase):
    def setUp(self):
        self.first = scan_market(market_day("2026-12-17"))
        self.plan = advance(0, decision=self.first)
        self.bought = advance(1, self.plan)

    def test_frozen_rank_veto_and_final_exit_only_session(self):
        self.assertEqual(advance(0, decision=self.first, prices={}), self.plan)
        self.assertEqual([i["code"] for i in self.plan["reservations"]], ["B"])
        self.assertEqual(advance(1, self.plan, ranked(0, "AC")), self.bought)
        second = advance(2, self.bought, scan_market(market_day("2026-12-18")))
        self.assertEqual([(r["code"], r["action"]) for r in second["reviews"]], [("B", "REDUCE")])
        pair = advance(3, second)
        self.assertEqual([(p["code"], p["shares"]) for p in pair["positions"]], [("B", 6), ("D", 39)])
        third = advance(4, pair, scan_market(market_day("2026-12-21")))
        self.assertEqual([r["action"] for r in third["reviews"]], ["REDUCE", "HOLD"])
        final = advance(6, advance(5, third), self.first)
        self.assertEqual([r["action"] for r in final["reviews"]], ["EXIT", "EXIT"])
        self.assertFalse(final["reservations"])
        missing = advance(7, final)
        self.assertIsNone(missing["equity"])
        self.assertEqual(missing["fees"], final["fees"])
        closed = advance(7, final, self.first, prices={
            (code, "BSE"): Opening(clock(7), Decimal(400), 100) for code in ("B", "D")
        })
        self.assertFalse(closed["positions"])
        self.assertEqual([f["action"] for f in closed["fills"]], ["EXIT", "EXIT"])
        self.assertEqual([f["assessment"]["dp"] for f in closed["fills"]], ["13", "13"])

    def test_reserve_before_sale_in_rank_order_including_charges_and_buffer(self):
        prices = quotes(1)
        prices["A", "NSE"] = replace(prices["A", "NSE"], capacity=2)
        held = advance(1, advance(0, decision=ranked(0, "AB")), prices=prices)
        # A is held, B is due out. One paise short of 1,000 + 10,035 + 10,020.
        held.update(cash="21054.99", equity="27862.99", peak_equity="27862.99")
        decision = ranked(2, "ACD")
        plan = advance(2, held, decision)
        self.assertEqual(plan, advance(2, held, replace(decision, ranked=decision.ranked[::-1])))
        self.assertEqual([r["action"] for r in plan["reviews"]], ["HOLD", "EXIT"])
        self.assertEqual([r["code"] for r in plan["reservations"]], ["C"])
        self.assertIn("D: Insufficient settled cash", plan["status"])
        self.assertEqual(Decimal(plan["reserved_inr"]), 10035)
        enough = advance(2, {**held, "cash": "21055.00"}, decision)
        self.assertEqual([r["code"] for r in enough["reservations"]], ["C", "D"])
        seen = advance(3, plan)
        self.assertEqual([f["code"] for f in seen["fills"]], ["B", "C"])
        self.assertGreater(Decimal(seen["unsettled"]), 6000)
        self.assertLess(Decimal(seen["cash"]) - Decimal(seen["unsettled"]), 12000)
        settled = advance(4, seen, ranked(4, "D"))
        self.assertEqual((settled["unsettled"], settled["cash"]), ("0", seen["cash"]))
        self.assertEqual([r["code"] for r in settled["reservations"]], ["D"])

    def test_schedule_can_raise_reserve_but_displacement_cannot_waive_a_veto(self):
        flat = advance(1, advance(0))
        flat = advance(3, advance(2, flat))
        decision = ranked(4, "BA")
        leader, displaced, *others = decision.ranked
        vetoed = replace(displaced, reasons=(*displaced.reasons, "Issuer exposure cap reached"))
        plan = advance(4, flat, replace(decision, ranked=(leader, vetoed, *others)))
        self.assertEqual([r["code"] for r in plan["reservations"]], ["B"])
        # The new schedule's full-notional buy costs exceed the screen's INR 18 estimate.
        self.assertEqual(plan["reserved_inr"], "10020.23")

    def test_actual_sale_proceeds_cannot_restore_a_short_reservation_before_t_plus_one(self):
        one_each = {key: replace(q, capacity=1) for key, q in quotes(1).items()}
        held = advance(1, advance(0, decision=ranked(0, "AB")), prices=one_each)
        held.update(cash="11020", equity="11924", peak_equity="11924")
        plan = advance(2, held, ranked(2, "D"))
        self.assertEqual(Decimal(plan["reserved_inr"]), 10020)
        # B's tiny sale needs settled funds for DP. A's larger proceeds are still unavailable.
        prices = quotes(3)
        prices["B", "BSE"] = Opening(clock(3), Decimal("0.01"), 100)
        prices["D", "BSE"] = Opening(clock(3), Decimal("499.79"), 100)
        after = advance(3, plan, prices=prices)
        self.assertEqual([f["code"] for f in after["fills"]], ["A", "B"])
        self.assertIn("D: Insufficient reserved or settled cash", after["status"])
        self.assertGreater(Decimal(after["cash"]), 11020)
        self.assertLess(Decimal(after["cash"]) - Decimal(after["unsettled"]), 11020)
        with self.assertRaises(ValidationError):
            simulator.multi_step(step=4, at=clock(2) + timedelta(days=1), previous=after,
                                 decision=None, blocked_reason=None, quotes={})
        self.assertTrue(advance(4, after, ranked(4, "D"))["reservations"])

    def test_projected_and_reserved_caps_then_recheck_partial_or_blocked_exits(self):
        shared = advance(0, decision=ranked(0, "BA", same_issuer="A"))
        self.assertIn("A: Issuer cap", shared["status"])
        self.assertEqual(len(shared["reservations"]), 1)
        sector = advance(2, self.bought, ranked(2, "BDC"))
        self.assertIn("C: Sector cap", sector["status"])
        self.assertEqual([r["code"] for r in sector["reservations"]], ["D"])
        for same_issuer, reason, allowed in (("", "C: Sector cap", "D"), ("D", "D: Issuer cap", "C")):
            plan = advance(2, self.bought, ranked(2, "DC", same_issuer))
            self.assertEqual([r["code"] for r in plan["reservations"]], ["D", "C"])
            self.assertEqual([p["code"] for p in advance(3, plan)["positions"]], ["C", "D"])
            for capacity in (0, 1):
                with self.subTest(capacity=capacity, reason=reason):
                    prices = quotes(3)
                    prices["B", "BSE"] = replace(prices["B", "BSE"], capacity=capacity)
                    after = advance(3, plan, prices=prices)
                    self.assertIn(reason, after["status"])
                    self.assertEqual([p["code"] for p in after["positions"]], ["B", allowed])
                    self.assertEqual(after["positions"][0]["shares"], 12 - capacity)

    def test_missing_marks_freeze_new_risk_but_other_exits_continue(self):
        held = advance(1, advance(0, decision=ranked(0, "AB")))
        plan = advance(2, held, ranked(2, "D"))
        for quote in (Opening(clock(3) + timedelta(seconds=1), Decimal(410), 50),
                      Opening(clock(2), Decimal(410), 50),
                      Opening(clock(3), Decimal(410), 50, comparable=False)):
            after = advance(3, plan, prices={**quotes(3), ("A", "NSE"): quote})
            self.assertEqual([f["code"] for f in after["fills"]], ["B"])
            self.assertIsNone(after["equity"])
            self.assertIn("Missing holding mark", after["blocks"])
            retry = advance(4, after, ranked(4, "AD"))
            self.assertFalse(retry["reservations"])
            self.assertEqual(retry["reviews"][0]["action"], "EXIT")
            self.assertFalse(advance(5, retry)["positions"])

    def test_loss_and_drawdown_cancel_planned_entries_not_exits(self):
        plan = advance(2, self.bought, ranked(2, "D"))
        prices = {**quotes(3), ("B", "BSE"): Opening(clock(3), Decimal(300), 1)}
        after = advance(3, plan, prices=prices)
        self.assertEqual(after["blocks"], ["Daily loss limit"])
        self.assertEqual([f["action"] for f in after["fills"]], ["PARTIAL EXIT"])
        frozen = advance(4, after, ranked(4, "BD"))
        self.assertFalse(frozen["reservations"])
        self.assertFalse(advance(5, frozen)["positions"])

        hold = advance(2, self.bought, ranked(2, "B"))
        down = advance(3, hold, prices={("B", "BSE"): Opening(clock(3), Decimal(365), 100)})
        self.assertFalse(down["blocks"])
        plan = advance(4, down, ranked(4, "D"))
        prices = {**quotes(5), ("B", "BSE"): Opening(clock(5), Decimal(230), 100)}
        after = advance(5, plan, prices=prices)
        self.assertEqual(after["blocks"], ["Drawdown limit"])
        self.assertEqual([f["action"] for f in after["fills"]], ["EXIT"])
        self.assertFalse(after["positions"])

    def test_two_depths_sell_then_rate_change_retry_and_fees_reconcile(self):
        buy = self.bought["fills"][0]
        self.assertEqual((buy["quantity"], buy["price"], buy["turnover"], buy["slippage"]),
                         (12, "501.00", "6012.00", "12.00"))
        self.assertEqual(buy["assessment"], {
            "stt": "6", "exchange": "0.24", "sebi": "0.01", "stamp": "0.90",
            "brokerage": "3.01", "dp": "0", "gst_base": "3.26", "gst": "0.59",
        })
        self.assertEqual((buy["charges"], self.bought["cash"]), ("10.75", "93977.25"))
        sell = advance(2, self.bought, blocked="reader unavailable")
        prices = {("B", "BSE"): Opening(clock(3), Decimal(500), 7)}
        saved = market_json(sell)
        first = advance(3, sell, prices=prices)
        self.assertEqual([(f["quantity"], f["price"], f["charges"], f["assessment"]["dp"])
                          for f in first["fills"]], [(4, "499.43", "17.43", "12"), (3, "499.00", "1.96", "0")])
        self.assertEqual((first["unsettled"], first["fees"], first["cash"]), ("3475.33", "30.14", "97452.58"))
        self.assertEqual(first["positions"][0]["basis_inr"], "2509.48")
        with patch.object(simulator, "SCHEDULES", ()):
            self.assertEqual(advance(3, sell, prices=prices), first)
        self.assertEqual(market_json(sell), saved)
        second = advance(4, first, ranked(4, "B"))
        self.assertEqual(second["reviews"][0]["quantity"], 5)
        close = advance(5, second, prices={("B", "BSE"): Opening(clock(5), Decimal(500), 100)})
        self.assertEqual(close["fills"][0]["schedule_version"], "fictional-2")
        self.assertEqual(close["fills"][0]["assessment"], {
            "stt": "3", "exchange": "0.11", "sebi": "0.00", "stamp": "0.00",
            "brokerage": "1.50", "dp": "13", "gst_base": "14.61", "gst": "2.63",
        })
        self.assertEqual((close["unsettled"], close["fees"], close["cash"]), ("2479.51", "50.38", "99932.09"))
        self.assertFalse(close["positions"])

    def test_rounding_and_volume_impact_on_actual_turnover(self):
        plan = advance(0, decision=ranked(0, "A"))

        def buy(capacity):
            return advance(1, plan, prices={("A", "NSE"): Opening(clock(1), Decimal(499), capacity)})["fills"][0]

        one = buy(1)
        self.assertEqual(one["turnover"], "500.00")
        self.assertEqual(one["assessment"], {
            "stt": "1", "exchange": "0.02", "sebi": "0.00", "stamp": "0.08",
            "brokerage": "0.25", "dp": "0", "gst_base": "0.27", "gst": "0.05",
        })
        thin, deep = buy(20), buy(100)
        self.assertEqual(thin["quantity"], deep["quantity"])
        self.assertGreater(Decimal(thin["slippage"]), Decimal(deep["slippage"]))
        self.assertLessEqual(Decimal(thin["turnover"]), 10000)

    def test_depository_debit_follows_the_share_class_not_the_venue(self):
        b = self.bought["positions"][0]
        both = [{**b, "venue": "BSE", "basis_inr": "3011.38", "shares": 6},
                {**b, "venue": "NSE", "basis_inr": "3011.37", "shares": 6}]
        plan = advance(2, {**self.bought, "positions": both})
        sold = advance(3, plan)
        self.assertEqual([(f["venue"], f["assessment"]["dp"]) for f in sold["fills"]],
                         [("BSE", "12"), ("NSE", "0")])
        prices = quotes(3)
        prices["B", "BSE"] = replace(prices["B", "BSE"], capacity=0)
        partial = advance(3, plan, prices=prices)
        self.assertEqual([(f["venue"], f["assessment"]["dp"]) for f in partial["fills"]], [("NSE", "12")])

    def test_missing_or_ambiguous_costs_never_default_to_free_execution(self):
        schedules = simulator.SCHEDULES
        buy = self.plan["reservations"][0]["schedule"]
        exact = simulator.Schedule(**buy)
        for table in (tuple(s for s in schedules if s != exact), (*schedules, exact)):
            with patch.object(simulator, "SCHEDULES", table):
                plan = advance(0, decision=self.first)
                self.assertIn("unresolved buy schedule", plan["status"])
                self.assertFalse(plan["reservations"])
                self.assertFalse(advance(1, plan)["fills"])
        with patch.object(simulator, "SCHEDULES", tuple(s for s in schedules if s.side == "BUY")):
            blocked = advance(2, self.bought, ranked(2, "D"))
            self.assertFalse(blocked["reservations"])
            after = advance(3, blocked)
            self.assertIn("unresolved sell schedule", after["status"])
            self.assertFalse(after["fills"])
            self.assertEqual(after["fees"], self.bought["fees"])
            self.assertEqual(after["positions"][0]["shares"], 12)

    def test_no_legacy_conversion_or_out_of_sequence_reuse(self):
        for step, prior in ((0, self.bought), (1, None), (1, {"book_mode": "single_exit_first"}),
                            (1, self.bought), (4, self.bought)):
            with self.subTest(step=step), self.assertRaises(ValidationError):
                advance(step, prior)
