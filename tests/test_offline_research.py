from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict, replace
from datetime import timedelta
from importlib.resources import files
import io
import json
import unittest
from unittest.mock import patch

import httpx
from streamlit.testing.v1 import AppTest

from agentic_trading_lab.cli import main
from agentic_trading_lab.fictional_market import OPENINGS, _read_moves, market_day, verify_receipt
from agentic_trading_lab.market import market_json, scan_market
from agentic_trading_lab.offline_research import indicators, research_market, research_saved_plan
from agentic_trading_lab.research_reader import MODEL, dated_notes, read_role
from agentic_trading_lab.research_report import render_report
from agentic_trading_lab.retrieval import read_markdown_fixture, session_cutoff_ist
from agentic_trading_lab.simulator import ValidationError


class OfflineResearchTests(unittest.TestCase):
    def test_saved_plan_must_match_the_complete_cutoff_receipt_and_book(self):
        original = scan_market(market_day("2026-12-17"))
        saved = {"portfolio": "standard", "decision": json.loads(market_json(asdict(original)))}
        plan = {"decision_id": original.decision_id, "as_of": original.cutoff.isoformat()}
        report = research_saved_plan(plan, saved, market="BOTH", portfolio="standard")
        self.assertEqual(report, research_market("2026-12-17", "BOTH", "standard"))
        with patch("agentic_trading_lab.offline_research._research_decision", side_effect=AssertionError):
            for checkpoint, receipt, market, portfolio in [
                ({**plan, "decision_id": "0" * 64}, saved, "BOTH", "standard"),
                ({**plan, "as_of": "2026-12-17T09:16:00+05:30"}, saved, "BOTH", "standard"),
                (plan, {**saved, "review": {}}, "BOTH", "standard"),
                (plan, saved, "NSE", "standard"),
                (plan, saved, "BOTH", "low-cash"),
                (plan, {**saved, "portfolio": "low-cash"}, "BOTH", "low-cash"),
            ]:
                with self.assertRaises(ValidationError):
                    research_saved_plan(checkpoint, receipt, market=market, portfolio=portfolio)
            saved["decision"]["ranked"][0]["forecast"]["expected_net_inr"] = "999.00"
            with self.assertRaises(ValidationError):
                research_saved_plan(plan, saved, market="BOTH", portfolio="standard")

    def test_dashboard_runs_on_demand_for_plans_only_and_discards_stale_reports(self):
        decisions = [scan_market(market_day(date)) for date in ("2026-12-17", "2026-12-18")]
        rows = []
        for i, decision in enumerate(decisions):
            row = dict(step=2*i, as_of=decision.cutoff.isoformat(), decision_id=decision.decision_id,
                       cash="100000", fees="0", unsettled="0", shares=0, code=None, equity="100000",
                       status="Plan", fills=[])
            rows.extend([row, {**row, "step": 2*i + 1, "as_of": row["as_of"].replace("09:00", "09:16")}])
        rows.append({**rows[0], "step": 6, "decision_id": None, "as_of": "2026-12-22T09:00:00+05:30"})
        calls = []

        def post(url, *, json, **kwargs):
            calls.append(json)
            if json["stage"] == "book":
                data = {"book": {"market": json["market"], "portfolio": json["portfolio"],
                                 "starting_cash": "100000", "next_at": "2026-12-22T09:16:00+05:30",
                                 "history": rows if json["market"] == "BOTH" else []}}
            else:
                self.assertEqual(json["stage"], "reopen")
                self.assertEqual(json["checkpoint"], "scan")
                original = next(d for d in decisions if d.decision_id == json["decision_id"])
                data = {"portfolio": "standard", "decision": asdict(original), "recall": []}
            return httpx.Response(200, request=httpx.Request("POST", url), headers={"x-market-flow": "mock"},
                                  content=market_json(data))

        with patch.dict("os.environ", {"MARKET_MEMORY": "portfolio-research", "MARKET_DATA_MODE": "fixture-test"}), \
                patch("agentic_trading_lab.db_config.read_secret", return_value="test-only"), \
                patch("httpx.post", side_effect=post):
            path = files("agentic_trading_lab").joinpath("market_app.py")
            app = AppTest.from_file(str(path), default_timeout=15).run()
            self.assertFalse(app.exception)
            self.assertEqual([r["stage"] for r in calls], ["book"])
            self.assertEqual([b.label for b in app.button], ["Run offline research"])
            self.assertEqual(len(app.selectbox[2].options), 2)
            app.button[0].click().run()
            self.assertFalse(app.exception)
            self.assertEqual([tab.label for tab in app.tabs], ["Researcher", "Analyst", "Critic"])
            self.assertTrue(any("FIC-FUEL-R2" in c.value for c in app.caption))
            app.selectbox[2].select_index(1).run()
            self.assertFalse(app.tabs)
            app.button[0].click().run()
            self.assertTrue(any("FIC-FUEL-R1" in c.value for c in app.caption))
            self.assertFalse(any("FIC-FUEL-R2" in c.value for c in app.caption))
            with patch("agentic_trading_lab.research_reader._simulate", side_effect=httpx.ReadTimeout("offline")):
                app.button[0].click().run()
                self.assertTrue(app.error)
                self.assertFalse(app.tabs)
            app.selectbox[0].select("BSE").run()
            self.assertFalse(app.button)
            self.assertFalse(app.tabs)
            self.assertFalse(app.exception)

    def test_frozen_review_is_visible_without_rerunning_and_blocked_plans_are_explained(self):
        decision = scan_market(market_day("2026-12-17"))
        report = research_market("2026-12-17", "BOTH", "standard")
        row = dict(step=0, as_of=decision.cutoff.isoformat(), decision_id=decision.decision_id,
                   cash="100000", fees="0", unsettled="0", shares=0, code=None, equity="100000",
                   status="Plan", fills=[], pre_decision={
                       "status": "COMPLETE", "version": "coverage-v1", "prior_count": 0,
                       "stages": ["researcher", "analyst", "critic", "coverage", "rank", "portfolio"],
                       "sources": report["sources"], "findings": report["findings"],
                   })

        def book_only(url, *, json, **kwargs):
            self.assertEqual(json["stage"], "book")
            book = {"market": "BOTH", "portfolio": "standard", "starting_cash": "100000",
                    "next_at": "2026-12-17T09:16:00+05:30", "history": [row]}
            return httpx.Response(200, request=httpx.Request("POST", url), headers={"x-market-flow": "mock"},
                                  content=market_json({"book": book}))

        with patch.dict("os.environ", {"MARKET_MEMORY": "portfolio-research", "MARKET_DATA_MODE": "fixture-test"}), \
                patch("agentic_trading_lab.db_config.read_secret", return_value="test-only"), \
                patch("httpx.post", side_effect=book_only), \
                patch("agentic_trading_lab.research_reader._simulate", side_effect=AssertionError):
            app = AppTest.from_file(str(files("agentic_trading_lab").joinpath("market_app.py")),
                                    default_timeout=15).run()
            self.assertFalse(app.exception)
            self.assertEqual(len(app.tabs), 3)
            self.assertTrue(any("critic → coverage → rank" in caption.value for caption in app.caption))
            row.update(decision_id=None, status="No new entry", pre_decision={
                "status": "BLOCKED", "reason": "Missing analyst citation.", "stages": ["screen", "recall"],
            })
            app.run()
            self.assertFalse(app.exception)
            self.assertFalse(app.tabs)
            self.assertFalse(app.button)
            self.assertIn("Missing analyst citation", app.warning[0].value)

    def test_rejects_gaps_duplicate_rows_invalid_moves_and_missing_final_day(self):
        rows = files("agentic_trading_lab").joinpath("fictional_moves.csv").read_text().splitlines()
        for broken in [rows[:4] + rows[5:], rows[:4] + rows[3:], rows[:-1],
                       [rows[0], rows[1].replace("110", "NaN"), *rows[2:]]]:
            with self.assertRaises(ValidationError):
                _read_moves("\n".join(broken))

    def test_notes_filter_before_revision_selection_and_respect_scope(self):
        at = session_cutoff_ist("2026-12-17", "09:00")
        self.assertEqual([s.ref for s in dated_notes(at, {"B"})], ["FIC-FUEL-R1"])
        later = at + timedelta(days=1)
        self.assertEqual([s.ref for s in dated_notes(later, {"A"})], ["FIC-FUEL-R2"])
        for disallowed in ({"publication_status": "draft"}, {"access_roles": ["owner"]},
                           {"trading_horizon": "year"}, {"received_at": later.isoformat()}):
            def fixture(path):
                metadata, text, digest = read_markdown_fixture(path)
                if metadata["revision_id"] == "FIC-FUEL-R2":
                    metadata.update(disallowed)
                return metadata, text, digest

            with patch("agentic_trading_lab.research_reader.read_markdown_fixture", side_effect=fixture):
                self.assertEqual([s.ref for s in dated_notes(later, {"A"})], ["FIC-FUEL-R1"])

    def test_indicators_require_aligned_prior_data(self):
        decision = scan_market(market_day("2026-12-17"))
        moves = decision.ranked[0].candidate.history
        sector = decision.benchmarks["sector"]
        actual = indicators(moves, sector, decision.cutoff)
        self.assertAlmostEqual(actual.last_pct, -0.6)
        self.assertAlmostEqual(actual.momentum_5_pct, (1.016 * 0.992 * 1.014 * 0.996 * 0.994 - 1) * 100)
        future = replace(moves[-1], known_at=decision.cutoff, change_inr=-moves[-1].change_inr)
        self.assertEqual(indicators((*moves, future), sector, decision.cutoff), actual)
        with self.assertRaises(ValidationError):
            indicators(moves, sector[:-1], decision.cutoff)

    def test_fair_score_is_pending_at_0900_and_unaffected_by_future_prices(self):
        early = research_market("2026-12-18", "BOTH", "standard")
        self.assertEqual(early["comparison"]["unscored"], 3)
        self.assertIsNone(early["comparison"]["brier"])
        result = research_market("2026-12-21", "BOTH", "standard")
        comparison = result["comparison"]
        self.assertEqual((comparison["scored"], comparison["unscored"]), (3, 4))
        self.assertEqual({r["session"] for r in comparison["matched"]}, {"2026-12-17"})
        self.assertAlmostEqual(comparison["brier"]["frequency_20"], 0.985 / 3)
        self.assertAlmostEqual(comparison["brier"]["logistic"],
                               sum((r["logistic"] - r["rose"]) ** 2 for r in comparison["matched"]) / 3)
        with patch.dict(OPENINGS["2026-12-21"], {"D": 1, "B": 5000}):
            self.assertEqual(result, research_market("2026-12-21", "BOTH", "standard"))

    def test_roles_cite_only_available_evidence_and_do_not_override_cash_veto(self):
        result = research_market("2026-12-17", "BOTH", "low-cash")
        receipt = json.loads(market_json({"decision": result["decision"]}))
        self.assertEqual(verify_receipt(receipt).action, "NO TRADE")
        roles = {row["role"]: row["citations"] for row in result["findings"]}
        self.assertIn("FIC-FUEL-R1", roles["researcher"])
        self.assertIn("MODEL-B", roles["analyst"])
        self.assertIn("LIMIT-B", roles["critic"])
        self.assertNotIn("FIC-FUEL-R2", market_json(result))
        result["sources"][0]["text"] = "<script>untrusted</script>"
        self.assertNotIn("<script>", render_report(result))

    def test_simulated_reader_rejects_invented_references_and_actions(self):
        sources = dated_notes(session_cutoff_ist("2026-12-17", "09:00"), {"B"})
        for selection in ({"role": "researcher", "citations": ["FIC-FUEL-R2"]},
                          {"role": "researcher", "citations": ["FIC-FUEL-R1"], "order": "buy"},
                          {"role": "critic", "citations": ["FIC-FUEL-R1"]}):
            response = httpx.Response(200, json={"model": MODEL, "choices": [
                {"finish_reason": "stop", "message": {"role": "assistant", "content": json.dumps(selection)}}
            ]})
            with patch("agentic_trading_lab.research_reader._simulate", return_value=response):
                with self.assertRaises(ValidationError):
                    read_role("researcher", sources, [])

    def test_reader_outage_returns_cli_error_not_a_report(self):
        output, errors = io.StringIO(), io.StringIO()
        with patch("agentic_trading_lab.research_reader._simulate", side_effect=httpx.ReadTimeout("offline")):
            with redirect_stdout(output), redirect_stderr(errors), self.assertRaises(SystemExit) as failure:
                main(["research-market", "--html", "-"])
        self.assertEqual(failure.exception.code, 2)
        self.assertIn("unavailable", errors.getvalue())
        self.assertEqual(output.getvalue(), "")
