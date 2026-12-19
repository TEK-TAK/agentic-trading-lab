import json
import unittest
from dataclasses import asdict, replace
from decimal import Decimal

from agentic_trading_lab.book_evaluation import compare_books
from agentic_trading_lab.fictional_market import CALENDAR, SESSIONS, market_day, opening_observations
from agentic_trading_lab.market import market_json, review_decision, scan_market
from agentic_trading_lab.multi_position import multi_step
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import (
    Balance, EntryIntent, ReconciliationError, ValidationError, simulate_portfolio_open,
)


def history(name, length=4, *, multi=False, capacity=100):
    """Normalize actual simulator outputs like supervised_book, without opening a store."""
    result = []
    balance = Balance(Decimal(100_000))
    basis = None
    mode = "multi_position_v1" if multi else "single_exit_first"
    policy = mode if multi else "fictional-long-only-v1"
    for step in range(length):
        day = CALENDAR[1 + step // 2]
        cutoff = session_cutoff_ist(day, "09:00")
        at = session_cutoff_ist(day, "09:16") if step % 2 else cutoff
        quotes = {(c, v): q for (d, c, v), q in opening_observations().items() if d == at.date()}
        if day == SESSIONS[1]:
            quotes["B", "BSE"] = replace(quotes["B", "BSE"], capacity=capacity)
        decision = scan_market(market_day(day)) if day in SESSIONS and at == cutoff else None
        audit = None
        if decision:
            audit = {
                "reader": "mock", "snapshot_hash": decision.snapshot_hash, "data_class": "fictional",
                "request": {"horizon": "next_session", "market": "BOTH", "session": day,
                            "batch_id": day, "policy_version": policy, "book_id": name},
                "manifest": {"content_hash": decision.snapshot_hash, "batch_id": day, "data_class": "fictional",
                             "permitted_uses": ["paper"], "retrieved_at": at.isoformat()},
                "attempts": [{"role": "macro_events", "subject": "B", "evidence": [{"ref": "FX-R1"}]}],
            }
        if multi:
            row = multi_step(step=step, at=at, previous=result[-1] if result else None,
                             decision=decision, blocked_reason=None, quotes=quotes)
        else:
            if at == cutoff:
                balance = replace(balance, unsettled=Decimal(0))
                fills = []
                equity = None if balance.shares else balance.cash
                intent = None
                if decision and decision.selected and decision.selected != balance.code:
                    selected = next(r.candidate for r in decision.ranked if r.action == "CONSIDER")
                    intent = EntryIntent(decision.selected, selected.chosen_venue,
                                         Decimal(decision.policy.notional_inr), Decimal(selected.security.cost_inr))
            else:
                balance, fills, equity = simulate_portfolio_open(balance, intent, quotes, cutoff, at)
                for fill in fills:
                    if "BUY" in fill.step.action:
                        basis = fill.step.price
            row = {
                **asdict(balance), "fills": [asdict(f) for f in fills], "equity": equity,
                "intent": asdict(intent) if at == cutoff and intent else None,
                "positions": [{"code": balance.code, "venue": balance.venue, "shares": balance.shares,
                               "basis_inr": basis * balance.shares}] if balance.shares else [],
            }
        for i, fill in enumerate(row["fills"]):
            if fill.get("step", fill)["quantity"]:
                fill["event_id"] = f"{name}-{step}-{i}"
        row.update(step=step, as_of=at, experiment_id="paper", book_id=name, book_mode=mode,
                   market="BOTH", policy_version=policy, pre_decision=audit)
        result.append(json.loads(market_json(row)))
    return result


def compare(left, right, **overrides):
    options = dict(cash_start=Decimal(100_000), holding_code="B", holding_venue="BSE",
                   stress_multipliers=(Decimal(1), Decimal(2)), max_drawdown=Decimal("0.001"))
    return compare_books(left, right, **{**options, **overrides})


class BookEvaluationTests(unittest.TestCase):
    def test_continuous_cash_not_forecast_windows_and_one_buy_and_hold(self):
        left, right = history("a"), history("b")
        review = review_decision(scan_market(market_day(SESSIONS[0])), opening_observations(),
                                 session_cutoff_ist(SESSIONS[1], "09:16"))
        left[-1]["forecast_window"] = asdict(review.closed_window)
        original = market_json(left)
        result = compare(left, right)
        self.assertTrue(result["comparable"], result["limitations"])
        self.assertEqual(result["verdict"], "engineering only")
        self.assertEqual(market_json(left), original)
        self.assertEqual(json.loads(json.dumps(result)), result)
        book = result["incumbent"]
        self.assertEqual(Decimal(book["cash"]), 90087)
        self.assertEqual(Decimal(book["unsettled"]), 6051)
        self.assertEqual(Decimal(book["settled_cash"]), 84036)
        self.assertEqual(Decimal(book["turnover"]), 22005)
        self.assertEqual(Decimal(book["exposure"]), Decimal(9945) / 100032)
        self.assertEqual(Decimal(book["realized_pnl"]), 60)
        self.assertEqual(Decimal(book["unrealized_pnl"]), 0)
        self.assertEqual(Decimal(book["fees"]), 28)
        self.assertEqual(Decimal(book["net_equity"]), 100032)
        self.assertEqual(Decimal(book["net_return"]), Decimal("0.00032"))
        self.assertEqual(Decimal(book["max_drawdown"]), Decimal("0.00009"))
        self.assertEqual(Decimal(book["stress"][1]["net_pnl"]), 4)
        self.assertEqual(book["unfilled_intents"][0]["unfilled_quantity"], 8)
        self.assertEqual(Decimal(result["cash"]["net_return"]), 0)
        holding = result["holding"]
        self.assertEqual(holding["positions"][0]["shares"], 12)
        self.assertEqual(Decimal(holding["net_equity"]), 100051)
        self.assertEqual(Decimal(holding["fees"]), 9)
        self.assertEqual(Decimal(holding["sell_turnover"]), 0)

        left[-1]["cash"] = str(Decimal(left[-1]["cash"]) + review.closed_window.net_inr)
        with self.assertRaisesRegex(ReconciliationError, "cash"):
            compare(left, right)

    def test_blocked_sale_is_marked_then_missing_opening_is_not_carried_forward(self):
        left, right = history("a", 8), history("b", 8)
        known = compare(left[:6], right[:6])["incumbent"]
        self.assertEqual(Decimal(known["unrealized_pnl"]), -195)
        self.assertEqual(Decimal(known["max_drawdown"]), Decimal(195) / 100032)
        self.assertTrue(known["drawdown_limit_breached"])
        self.assertEqual(known["unfilled_intents"][-1]["unfilled_quantity"], 39)
        result = compare(left, right)
        self.assertFalse(result["comparable"])
        self.assertEqual(result["incumbent"]["unresolved_holdings"][0]["shares"], 39)
        for key in ("incumbent", "challenger", "holding"):
            book = result[key]
            for field in ("net_equity", "net_return", "max_drawdown", "unrealized_pnl", "exposure"):
                self.assertIsNone(book[field])
            self.assertIsNone(book["stress"][1]["net_return"])
        self.assertEqual(Decimal(result["incumbent"]["fees"]), 28)
        self.assertEqual(Decimal(result["cash"]["net_equity"]), 100000)

    def test_multi_position_fees_and_embedded_impact_are_each_counted_once(self):
        result = compare(history("a", multi=True), history("b", multi=True))
        self.assertTrue(result["comparable"], result["limitations"])
        book = result["challenger"]
        self.assertEqual(book["fees"], "47.68")
        self.assertEqual(book["slippage"], "20.16")
        self.assertEqual(Decimal(book["realized_pnl"]), Decimal("23.64"))
        self.assertEqual(Decimal(book["unrealized_pnl"]), Decimal("16.20"))
        self.assertEqual(book["net_equity"], "99992.16")
        self.assertEqual(book["stress"][0]["net_equity"], book["net_equity"])
        self.assertEqual(book["stress"][1]["net_equity"], "99924.32")
        self.assertEqual(result["holding"]["net_equity"], "100037.25")
        self.assertEqual(result["holding"]["slippage"], "12.00")

    def test_two_depth_partial_sale_and_unpriced_remainder(self):
        left, right = history("a", multi=True, capacity=5), history("b", multi=True, capacity=5)
        left[-1]["positions"][0]["mark"] = left[-1]["equity"] = None
        result = compare(left, right)
        self.assertFalse(result["comparable"])
        book = result["incumbent"]
        self.assertEqual(book["unresolved_holdings"][0]["shares"], 7)
        self.assertIsNone(book["net_return"])
        miss = book["unfilled_intents"][-1]
        self.assertEqual((miss["side"], miss["filled_quantity"], miss["unfilled_quantity"]), ("SELL", 5, 1))
        self.assertEqual(book["fees"], left[-1]["fees"])
        self.assertEqual(book["cash"], left[-1]["cash"])
        left[-1]["fills"][1]["event_id"] = left[-1]["fills"][0]["event_id"]
        with self.assertRaisesRegex(ReconciliationError, "Duplicate"):
            compare(left, right)

    def test_policy_cost_and_information_differences_prevent_attribution(self):
        result = compare(history("a"), history("b", multi=True))
        self.assertFalse(result["comparable"])
        self.assertIn("policies", " ".join(result["limitations"]))
        self.assertIn("cost", " ".join(result["limitations"]))
        for change in ("scope", "dates", "batch", "horizon", "evidence", "costs", "balance"):
            with self.subTest(change=change):
                left, right = history("a"), history("b")
                options = {}
                if change == "scope":
                    right = left
                elif change == "dates":
                    right = right[:2]
                elif change == "batch":
                    right[0]["pre_decision"]["manifest"]["content_hash"] = "changed"
                elif change == "horizon":
                    right[2]["pre_decision"]["request"]["horizon"] = "later"
                elif change == "evidence":
                    right[0]["pre_decision"]["attempts"][0]["evidence"][0]["ref"] = "FX-R2"
                elif change == "costs":
                    right[0]["intent"]["costs"] = "20"
                else:
                    options["cash_start"] = Decimal(50000)
                report = compare(left, right, **options)
                self.assertFalse(report["comparable"])
                self.assertTrue(report["limitations"])
                self.assertEqual(report["verdict"], "engineering only")

    def test_plans_are_pending_and_an_uninvestable_benchmark_is_not_cash(self):
        left, right = history("a"), history("b")
        pending = compare(left[:1], right[:1])
        self.assertFalse(pending["comparable"])
        self.assertTrue(pending["incumbent"]["pending_opening"])
        self.assertFalse(pending["incumbent"]["unfilled_intents"])
        self.assertFalse(pending["holding"]["investable"])
        for code, venue in (("B", "NSE"), ("C", "BSE")):
            result = compare(left, right, holding_code=code, holding_venue=venue)
            self.assertFalse(result["comparable"])
            self.assertFalse(result["holding"]["investable"])
            self.assertIsNone(result["holding"]["net_return"])
            self.assertEqual(Decimal(result["holding"]["fees"]), 0)
        with self.assertRaises(ValidationError):
            compare(left, right, max_drawdown=Decimal(5))
