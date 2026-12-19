from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agentic_trading_lab.cli import main
from agentic_trading_lab.fictional_market import OPENINGS, PORTFOLIOS, SESSIONS, market_day, opening_observations
from agentic_trading_lab.market import Policy, finalize_market, market_json, review_decision, scan_market, screen_market
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import ValidationError


class MarketDecisionTests(unittest.TestCase):
    def setUp(self):
        self.day = market_day("2026-12-17")
        self.scan = scan_market(self.day)
        self.quotes = opening_observations()
        self.reveal = session_cutoff_ist("2026-12-18", "09:16")

    def test_all_original_scanner_receipts_match_the_portable_baseline(self):
        receipts = [
            asdict(scan_market(market_day(session), market, PORTFOLIOS[portfolio]))
            for session in SESSIONS
            for market in ("BOTH", "NSE", "BSE")
            for portfolio in ("standard", "issuer-cap", "low-cash")
        ]
        self.assertEqual(len({row["decision_id"] for row in receipts}), 27)
        self.assertEqual(
            sha256(market_json(receipts).encode()).hexdigest(),
            "218caad434985aa6be211d40088613ead3f4bc78dfe305d5df5f1cc4b2cc5404",
        )

    def test_screen_has_only_unranked_observations_and_hard_constraints(self):
        screen = screen_market(self.day, policy=Policy(buffer_inr=0))
        self.assertFalse(hasattr(screen, "selected"))
        self.assertFalse(hasattr(screen, "action"))
        self.assertEqual([
            (r.candidate.security.code, r.forecast.expected_net_inr, r.reasons) for r in screen.ranked
        ], [
            ("A", 7, ()),
            ("B", 32, ()),
            ("C", -11, ("Expected net must exceed INR 0",)),
        ])
        for entry in screen.ranked:
            self.assertEqual((entry.rank, entry.action, entry.peers), (0, "PENDING", ()))

    def test_finalization_selects_once_without_changing_the_screen(self):
        screen = screen_market(self.day, policy=Policy(buffer_inr=0))
        before = asdict(screen)
        decision = finalize_market(screen)
        self.assertEqual(decision.decision_id, screen.decision_id)
        self.assertEqual(decision.selected, "B")
        self.assertEqual([(r.candidate.security.code, r.rank, r.action) for r in decision.ranked], [
            ("B", 1, "CONSIDER"), ("A", 2, "SKIP"), ("C", 3, "SKIP"),
        ])
        self.assertIn("higher-ranked", decision.ranked[1].reasons[0])
        decision.coverage.clear()
        decision.benchmarks.clear()
        self.assertEqual(asdict(screen), before)

    def test_coverage_venues_peer_counts_and_rejections(self):
        self.assertEqual(self.scan.coverage, {
            "NSE": 4, "BSE": 4, "listings": 8, "securities": 6, "issuers": 6,
            "dual_listed": 2, "eligible": 3, "excluded": 3,
        })
        self.assertEqual([
            (r.candidate.security.code, r.candidate.chosen_venue, len(r.peers),
             r.forecast.rises, r.forecast.expected_net_inr, r.action)
            for r in self.scan.ranked
        ], [
            ("B", "BSE", 2, 11, 32, "CONSIDER"),
            ("A", "NSE", 2, 13, 7, "SKIP"),
            ("C", "NSE", 2, 12, -11, "SKIP"),
        ])
        excluded = {r.candidate.security.code: r.reasons[0] for r in self.scan.excluded}
        self.assertIn("filing", excluded["D"])
        self.assertIn("suspended", excluded["E"])
        self.assertIn("stale", excluded["F"])
        single = scan_market(self.day, "NSE")
        self.assertEqual((single.coverage["listings"], single.ranked[0].candidate.chosen_venue), (4, "NSE"))

    def test_filter_before_venue_selection_and_stable_ties(self):
        listings = list(self.day.listings)
        listings[0] = replace(listings[0], liquidity=80)
        listings[3] = replace(listings[3], suspended=True)
        decision = scan_market(replace(self.day, listings=tuple(listings)))
        self.assertEqual([r.candidate.chosen_venue for r in decision.ranked], ["NSE", "BSE", "NSE"])
        reversed_day = replace(self.day, listings=tuple(reversed(listings)), facts=self.day.facts[::-1],
                               history=self.day.history[::-1])
        self.assertEqual(decision, scan_market(reversed_day))

    def test_rank_uses_history_not_a_preselected_stock(self):
        revised = tuple(replace(m, change_inr=Decimal(100)) if m.series == "A" else m for m in self.day.history)
        other = scan_market(replace(self.day, history=revised))
        self.assertEqual(other.selected, "A")
        self.assertNotEqual(self.scan.decision_id, other.decision_id)
        self.assertEqual(other.ranked[0].forecast.expected_net_inr, 70)

    def test_cash_cap_and_exact_buffer_veto_without_fallback(self):
        for policy in [PORTFOLIOS["issuer-cap"], PORTFOLIOS["low-cash"], Policy(buffer_inr=32)]:
            with self.subTest(policy=policy):
                result = scan_market(self.day, policy=policy)
                self.assertEqual((result.action, result.selected), ("NO TRADE", None))
                self.assertEqual(result.snapshot_hash, self.scan.snapshot_hash)
                self.assertNotEqual(result.decision_id, self.scan.decision_id)
                review = review_decision(result, self.quotes, self.reveal)
                self.assertEqual(review.scored, 3)
                self.assertEqual(review.paper_steps, ())

    def test_known_revision_only_and_duplicate_filing_counted_once(self):
        filings = [f for f in self.scan.ranked[1].candidate.evidence if f.kind == "filing"]
        self.assertEqual([f.revision for f in filings], [1])
        self.assertEqual({filings[0].source, filings[0].other_publications[0][0]}, {"NSE", "BSE"})
        next_scan = scan_market(market_day("2026-12-18"))
        self.assertEqual(next_scan.selected, "D")
        revisions = [f.revision for r in next_scan.ranked for f in r.candidate.evidence if f.document == "F-A"]
        self.assertEqual(revisions, [2])
        self.assertNotIn("Correction:", market_json(asdict(self.scan)))
        self.assertNotIn("Capacity expansion", market_json(asdict(self.scan)))

    def test_late_unapproved_unsettled_or_future_inputs_cannot_change_receipt(self):
        original = self.day.facts[0]
        when = self.scan.cutoff
        forbidden = (
            replace(original, revision=2, text="draft", approved=False),
            replace(original, revision=3, text="restricted", permitted=False),
            replace(original, revision=4, text="exact", published_at=when),
            replace(original, revision=5, text="late", received_at=when + timedelta(minutes=1)),
            replace(original, revision=6, text="not ready", available_at=when),
            replace(original, revision=7, kind="case", settled_at=None),
            replace(original, revision=8, kind="case", settled_at=when),
        )
        future = replace(self.day.history[0], known_at=when, change_inr=Decimal("-9999"))
        changed = replace(self.day, facts=self.day.facts + forbidden, history=self.day.history + (future,))
        self.assertEqual(self.scan, scan_market(changed))
        with patch.dict(OPENINGS["2026-12-18"], {"B": 300}):
            self.assertEqual(self.scan, scan_market(market_day("2026-12-17")))
            self.assertFalse(review_decision(self.scan, opening_observations(), self.reveal).outcomes[0].rose)

    def test_conflicting_filing_blocks_the_affected_candidate(self):
        filing = next(f for f in self.day.facts if f.document == "F-B")
        conflict = replace(filing, text="Incompatible filing", source="NSE")
        result = scan_market(replace(self.day, facts=self.day.facts + (conflict,)))
        self.assertEqual(result.action, "NO TRADE")
        self.assertTrue(any("conflict" in reason.lower() for r in result.excluded for reason in r.reasons))

    def test_clock_partial_fill_hold_exit_and_matched_forecasts(self):
        self.assertEqual(review_decision(self.scan, self.quotes, self.scan.cutoff).paper_steps, ())
        before = review_decision(self.scan, self.quotes, session_cutoff_ist("2026-12-18", "09:00"))
        self.assertEqual([s.action for s in before.paper_steps], ["PARTIAL BUY", "HOLD"])
        self.assertEqual(before.paper_steps[-1].shares, 12)
        self.assertIsNone(before.closed_window)
        self.assertEqual((before.scored, before.baseline_brier), (0, None))
        self.assertTrue(all(r.following_open is None and r.rose is None for r in before.outcomes))
        after = review_decision(self.scan, self.quotes, self.reveal)
        self.assertEqual(after.paper_steps[:2], before.paper_steps)
        self.assertEqual((after.paper_steps[-1].shares, after.paper_steps[-1].cash), (0, 100042))
        self.assertEqual([r.rose for r in after.outcomes], [True, False, False])
        self.assertEqual(after.scored, 3)
        self.assertEqual(after.observed_rise_rate, Decimal(1) / 3)
        self.assertEqual(after.baseline_mean_probability, Decimal("0.60"))
        self.assertEqual(after.closed_window.net_inr, 42)
        self.assertEqual(after.closed_window.double_cost_net_inr, 24)
        self.assertEqual(after.closed_window.observed_drawdown_inr, 9)
        self.assertEqual(after.baseline_brier, Decimal("0.985") / 3)
        self.assertEqual(after.recent_brier, Decimal("1.36") / 3)
        self.assertEqual(after, review_decision(self.scan, self.quotes, self.reveal))

    def test_no_fill_blocked_exit_and_missing_open_are_distinct(self):
        nse = review_decision(scan_market(self.day, "NSE"), self.quotes, self.reveal)
        self.assertEqual([(s.action, s.cash, s.shares) for s in nse.paper_steps], [("NO FILL", 100000, 0)])
        friday = scan_market(market_day("2026-12-18"))
        monday = session_cutoff_ist("2026-12-21", "09:16")
        blocked = review_decision(friday, self.quotes, monday)
        self.assertEqual((blocked.paper_steps[-1].action, blocked.paper_steps[-1].shares), ("EXIT BLOCKED", 39))
        self.assertEqual(blocked.paper_steps[-1].charges, 0)
        self.assertIsNone(blocked.closed_window)
        pending = review_decision(scan_market(market_day("2026-12-21")), self.quotes, monday + timedelta(days=1))
        self.assertEqual((pending.scored, pending.recent_brier), (0, None))
        self.assertTrue(all(row.status == "PENDING" for row in pending.outcomes))

    def test_incomparable_open_cannot_close_or_score_and_an_exit_cannot_oversell(self):
        key = (self.day.next_session, "B", "BSE")
        quote = self.quotes[key]
        self.quotes[key] = replace(quote, comparable=False)
        blocked = review_decision(self.scan, self.quotes, self.reveal)
        self.assertEqual((blocked.scored, blocked.outcomes[0].status), (2, "NOT COMPARABLE"))
        self.assertEqual(blocked.paper_steps[-1].shares, 12)
        self.quotes[key] = replace(quote, capacity=5)
        partial = review_decision(self.scan, self.quotes, self.reveal)
        self.assertEqual((partial.paper_steps[-1].action, partial.paper_steps[-1].shares), ("PARTIAL EXIT", 7))

    def test_cli_review_validates_the_original_decision_before_replaying_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "decision.json"
            with path.open("w", encoding="utf-8") as handle, redirect_stdout(handle):
                main(["scan-market", "--session", "2026-12-18", "--market", "NSE"])
            argv = ["review-market", str(path), "--as-of", "2026-12-21T09:16:00+05:30"]
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(main(argv), 0)
            original = json.loads(path.read_text(encoding="utf-8"))
            reviewed = json.loads(output.getvalue())
            self.assertEqual(reviewed["decision"], original["decision"])
            self.assertEqual(reviewed["review"]["decision_id"], original["decision"]["decision_id"])
            original["decision"]["ranked"][0]["forecast"]["expected_net_inr"] = "5000.00"
            path.write_text(json.dumps(original), encoding="utf-8")
            errors = io.StringIO()
            with redirect_stderr(errors), self.assertRaises(SystemExit) as failure:
                main(argv)
            self.assertEqual(failure.exception.code, 2)
            self.assertIn("Receipt differs", errors.getvalue())

    def test_reject_invalid_inputs_and_do_not_overwrite_saved_files(self):
        with self.assertRaises(ValidationError):
            review_decision(self.scan, self.quotes, self.reveal.replace(tzinfo=None))
        with self.assertRaises(ValidationError):
            scan_market(replace(self.day, listings=self.day.listings + self.day.listings[:1]))
        with self.assertRaises(ValidationError):
            scan_market(replace(self.day, history=self.day.history + self.day.history[:1]))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "review.html"
            path.write_text("existing", encoding="utf-8")
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(["scan-market", "--html", str(path)])
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(path.read_text(encoding="utf-8"), "existing")

    def test_cli_operates_offline_and_does_not_expose_results_before_reveal(self):
        output = io.StringIO()
        with patch("socket.socket", side_effect=AssertionError("unexpected network access")), redirect_stdout(output):
            self.assertEqual(main(["scan-market"]), 0)
        self.assertEqual(json.loads(output.getvalue()), {"decision": json.loads(market_json(asdict(self.scan)))})

    def test_stream_receipt_to_a_separate_read_only_review(self):
        receipt = io.StringIO()
        with redirect_stdout(receipt):
            main(["scan-market", "--portfolio", "issuer-cap"])
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(receipt.getvalue())), redirect_stdout(output):
            main(["review-market", "-", "--as-of", "2026-12-18T09:16:00+05:30"])
        reviewed = json.loads(output.getvalue())
        self.assertEqual(reviewed["decision"], json.loads(receipt.getvalue())["decision"])
        self.assertEqual(reviewed["review"]["scored"], 3)
        self.assertEqual(reviewed["review"]["paper_steps"], [])

    def test_html_stdout_is_identical_to_the_file_export(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "example.html"
            args = ["scan-market", "--market", "BSE", "--html"]
            with redirect_stdout(io.StringIO()):
                main([*args, str(path)])
            stream = io.StringIO()
            with redirect_stdout(stream):
                self.assertEqual(main([*args, "-"]), 0)
            self.assertEqual(stream.getvalue(), path.read_text(encoding="utf-8"))
