from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import json
import unittest
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import httpx
from mlflow.exceptions import MlflowException
import psycopg

from agentic_trading_lab.connected_market import ExperimentLog, create_fixture_market_app as create_market_app, start_private_api
from agentic_trading_lab.fictional_market import PORTFOLIOS, market_day, opening_observations, review_times, verify_receipt
from agentic_trading_lab.market import market_json, review_decision, scan_market
from agentic_trading_lab.portfolio import CLOCK, _BALANCE, _advance, plan_entry
from agentic_trading_lab.pre_decision import prepare_plan
from agentic_trading_lab.research_memory import ResearchMemory, settled_cases
from agentic_trading_lab.research_reader import Selection, read_role
from agentic_trading_lab.simulator import (
    Balance, IdempotencyConflictError, ValidationError, simulate_portfolio_open,
)


class ConnectedMarketTests(unittest.TestCase):
    def test_current_mode_rejects_mock_or_missing_mission_before_storage(self):
        from tests.test_llm_reader import GATEWAY, RUNTIME

        config = {**RUNTIME, "READER_API_BASE": GATEWAY, "READER_MODEL": "vio/analyst",
                  "MARKET_MEMORY": "supervised", "MARKET_DATA_MODE": "current-research"}
        with patch.dict("os.environ", config, clear=True), \
                patch("agentic_trading_lab.connected_market._rotate_token", side_effect=AssertionError), \
                patch("psycopg.connect", side_effect=AssertionError):
            with patch.dict("os.environ", MARKET_READER="mock"), self.assertRaisesRegex(RuntimeError, "reader"):
                start_private_api()
            with patch.dict("os.environ", MARKET_READER="live_llm"), self.assertRaisesRegex(RuntimeError, "configuration"):
                start_private_api()

    def test_fixture_mode_cannot_implicitly_select_a_reader(self):
        for reader in ("", "live_llm"):
            with patch.dict("os.environ", MARKET_DATA_MODE="fixture-test", MARKET_READER=reader), \
                    self.assertRaisesRegex(RuntimeError, "explicit mock reader"):
                start_private_api()

    def test_unconfigured_deployment_does_not_start_a_demo_or_consume_credentials(self):
        with patch.dict("os.environ", {"MARKET_MEMORY": "supervised"}, clear=True), \
                patch("agentic_trading_lab.connected_market._rotate_token", side_effect=AssertionError), \
                patch("psycopg.connect", side_effect=AssertionError), \
                TestClient(start_private_api()) as client:
            health = client.get("/health").json()
            self.assertEqual(client.get("/ready").status_code, 503)
            self.assertFalse(health["data_ready"])
            self.assertFalse(health["llm_enabled"])
            for path in ("/market", "/market/v2/start", "/market/v2/collections/preview",
                         "/market/v2/event-research", "/market/v2/advance"):
                response = client.post(path, json=self.scenario)
                self.assertEqual(response.status_code, 503)
                self.assertIn("source", response.json()["detail"])
            self.assertEqual(client.get("/market/v2/investor/runs").status_code, 503)

    def setUp(self):
        self.tracker = Mock(spec=ExperimentLog)
        self.tracker.record.return_value = "fictional-run"
        self.client = TestClient(create_market_app(token="test", experiments=self.tracker))
        self.scenario = {"session": "2026-12-17", "market": "BOTH", "portfolio": "standard"}

    def post(self, **kwargs):
        return self.client.post("/market", json={**self.scenario, **kwargs},
                                headers={"Authorization": "Bearer test"})

    def test_rejects_unauthenticated_or_prescribed_trades_and_mismatched_reviews(self):
        self.assertEqual(self.client.post("/market", json=self.scenario).status_code, 401)
        self.assertEqual(self.client.post("/runs", json={}).status_code, 404)
        self.assertEqual(self.post(buy_fill="100").status_code, 422)
        self.assertEqual(self.post(stage="first").status_code, 422)
        decision_id = self.post().json()["decision"]["decision_id"]
        self.assertEqual(self.post(stage="next", portfolio="low-cash", decision_id=decision_id).status_code, 409)
        self.tracker.record.assert_not_called()

    def test_graph_separates_ranking_from_timed_reveal_and_preserves_cli_receipt(self):
        scan = self.post().json()
        self.assertNotIn("review", scan)
        decision = verify_receipt({"decision": scan["decision"]})
        self.assertEqual(scan["stages"], ["prepare", "rank"])
        for stage, actions in [("first", ["PARTIAL BUY"]), ("hold", ["PARTIAL BUY", "HOLD"])]:
            response = self.post(stage=stage, decision_id=decision.decision_id).json()
            self.assertEqual(response["decision"], scan["decision"])
            self.assertEqual(response["review"]["scored"], 0)
            self.assertEqual([s["action"] for s in response["review"]["paper_steps"]], actions)
        self.tracker.record.assert_not_called()
        final = self.post(stage="next", decision_id=decision.decision_id).json()
        self.assertEqual(final["stages"], ["prepare", "rank", "reveal"])
        self.assertEqual(final["review"]["paper_steps"][-1]["cash"], "100042.00")
        self.assertEqual(final["review"]["scored"], 3)
        self.tracker.record.assert_called_once()
        self.assertEqual(final["mlflow_run_id"], "fictional-run")

    def test_tracking_failure_is_not_success_and_missing_prices_do_not_create_runs(self):
        session = "2026-12-21"
        missing = self.post(session=session).json()["decision"]
        pending = self.post(session=session, stage="next", decision_id=missing["decision_id"]).json()
        self.assertNotIn("mlflow_run_id", pending)
        self.tracker.record.assert_not_called()
        self.tracker.record.side_effect = MlflowException("tracking unavailable")
        decision_id = self.post().json()["decision"]["decision_id"]
        self.assertEqual(self.post(stage="next", decision_id=decision_id).status_code, 503)

    def test_history_requires_auth_and_reopens_only_stored_results_without_recomputing(self):
        decision = self.post().json()["decision"]
        headers = {"Authorization": "Bearer test"}
        listing = {"stage": "history"}
        self.assertEqual(self.client.post("/market", json=listing, headers=headers).status_code, 404)
        memory = Mock(spec=ResearchMemory, recall=False)
        memory.history.return_value = [{"decision_id": decision["decision_id"], "checkpoints": []}]
        client = TestClient(create_market_app(token="test", experiments=self.tracker, memory=memory))
        self.assertEqual(client.post("/market", json=listing).status_code, 401)
        memory.history.assert_not_called()
        with patch("agentic_trading_lab.connected_market.scan_market", side_effect=AssertionError):
            self.assertEqual(client.post("/market", json=listing, headers=headers).json()["history"],
                             memory.history.return_value)
            payload = {"stage": "reopen", "decision_id": decision["decision_id"]}
            memory.reopen.return_value = {"decision": decision}
            saved = client.post("/market", json=payload, headers=headers).json()
            self.assertEqual(saved, {"decision": decision})
            memory.reopen.assert_called_once_with(decision["decision_id"], "scan")
            memory.reopen.return_value = None
            self.assertEqual(client.post("/market", json={**payload, "checkpoint": "next"},
                                         headers=headers).status_code, 404)
        self.tracker.record.assert_not_called()

    def test_unconfirmed_receipt_blocks_tracking_and_storage_errors_are_not_success(self):
        memory = Mock(spec=ResearchMemory, recall=False)
        memory.confirm_decision.return_value = None
        self.client = TestClient(create_market_app(token="test", experiments=self.tracker, memory=memory))
        scan = self.post().json()
        self.assertTrue(scan["stored"])
        decision = verify_receipt({"decision": scan["decision"]})
        memory.confirm_decision.assert_called_once_with(decision, "standard", insert=True)
        memory.confirm_decision.side_effect = IdempotencyConflictError("changed")
        self.assertEqual(self.post(stage="next", decision_id=decision.decision_id).status_code, 409)
        self.tracker.record.assert_not_called()
        memory.save_review.assert_not_called()
        memory.confirm_decision.side_effect = None
        memory.save_review.side_effect = psycopg.OperationalError("internal details")
        failed = self.post(stage="first", decision_id=decision.decision_id)
        self.assertEqual(failed.status_code, 503)
        self.assertNotIn("internal details", failed.text)
        self.assertNotIn("stored", failed.json())


class ResearchRecallTests(unittest.TestCase):
    def setUp(self):
        day = market_day("2026-12-17")
        prior = scan_market(day)
        review = review_decision(prior, opening_observations(), review_times(day)["next"])
        self.receipt = json.loads(market_json(asdict(prior)))
        self.review = json.loads(market_json(asdict(review)))
        self.current = scan_market(market_day("2026-12-21"))

    def test_only_settled_and_strictly_earlier_matching_forecasts(self):
        next_day = scan_market(market_day("2026-12-18"))
        exact = replace(next_day, cutoff=next_day.cutoff + timedelta(minutes=16))
        for early in (next_day, exact, replace(self.current, market="NSE")):
            self.assertEqual(settled_cases(early, self.receipt, self.review), [])
        self.review["closed_window"] = None
        self.review["outcomes"][1]["status"] = "NOT COMPARABLE"
        self.review["outcomes"][2]["status"] = "PENDING"
        self.assertEqual(settled_cases(self.current, self.receipt, self.review), [])

    def test_scored_skips_challenge_the_prior_direction_with_traceable_sources(self):
        cases = settled_cases(self.current, self.receipt, self.review)
        self.assertEqual([(c["code"], c["action"], c["comparison"]) for c in cases], [
            ("B", "CONSIDER", "Consistent"), ("A", "SKIP", "Counterexample"),
            ("C", "SKIP", "Counterexample"),
        ])
        self.assertIn("F-A v1", cases[1]["citations"])
        self.assertNotIn("F-A v2", cases[1]["citations"])
        self.assertEqual(cases[0]["source_id"], self.receipt["decision_id"])

    def test_recall_is_visible_but_never_alters_the_decision_or_reveals_new_prices(self):
        memory = Mock(spec=ResearchMemory, recall=True)
        memory.confirm_decision.return_value = settled_cases(self.current, self.receipt, self.review)
        client = TestClient(create_market_app(token="test", experiments=Mock(spec=ExperimentLog), memory=memory))
        result = client.post("/market", headers={"Authorization": "Bearer test"},
                             json={"session": "2026-12-21", "market": "BOTH", "portfolio": "standard"}).json()
        self.assertEqual(result["stages"], ["prepare", "rank", "recall"])
        self.assertEqual(verify_receipt({"decision": result["decision"]}), self.current)
        self.assertEqual(result["recall"], memory.confirm_decision.return_value)
        self.assertNotIn("review", result)


class PreDecisionTests(unittest.TestCase):
    def setUp(self):
        self.memory = Mock(spec=ResearchMemory, recall=True)
        self.memory.cases_before_selection.return_value = []
        self.memory.confirm_decision.return_value = []
        self.start = Balance(Decimal(100000))

    def prepare(self, session):
        return prepare_plan(session, "BOTH", "standard", self.memory)

    def test_three_role_histories_match_the_isolated_postgres_baseline(self):
        expected = {
            ("BOTH", "standard"): "0021322d2ba0a58d3567ddf4cbea6c4ad6427702ef88d360515a2365ba53914f",
            ("BOTH", "issuer-cap"): "7b318b1f4e1828bd32dd199de7716b0fa28327fbbd25f7953fdcf63bb345408b",
            ("BOTH", "low-cash"): "b727d6f3233b009646c9860f7e144ceff3bd88ea668084d9fe8f659b48f56429",
            ("NSE", "standard"): "d50a6af650e80ab8eb3dbc1387bfeafd9fa70264e811ca4eeb28b3a1cfe54750",
            ("NSE", "issuer-cap"): "8b3b14e62ae086ad4e2d3c661f1a9ed50c14382ac11b21154954d6ad323d6029",
            ("NSE", "low-cash"): "82e236456a5d3ddd143a37bbc4ad0ed0ed021b15eb855dfc0f474fc652ad6f0d",
            ("BSE", "standard"): "5f3e5d474b031f392b4ce7869d4951bddaf0aa9d734d3df78c635fd2b0a8361d",
            ("BSE", "issuer-cap"): "e29efb3d89c517b540756f2bb1984af7cde4174690e5354268c05e041f576e0f",
            ("BSE", "low-cash"): "84f083907d5e5869ea1d7b9c6712b5b9c94102d7c89e29799a493c2939b7dd1e",
        }
        for (market, portfolio), digest in expected.items():
            with self.subTest(market=market, portfolio=portfolio):
                history = self._replay_book(market, portfolio)
                self.assertEqual(len(history), 8)
                # Keep the cited forecasts but not platform-dependent solver precision.
                for row in history:
                    if row.get("pre_decision"):
                        self.assertTrue(row["pre_decision"].pop("estimates"))
                self.assertEqual(sha256(market_json(history).encode()).hexdigest(), digest)

    def _replay_book(self, market, portfolio):
        decisions = {}
        reviews = []

        def recall(screen, name, **kwargs):
            return [case for receipt, review in reviews for case in settled_cases(screen, receipt, review)]

        self.memory.cases_before_selection.side_effect = recall
        self.memory.confirm_decision.side_effect = recall

        def research(session):
            plan = prepare_plan(session, market, portfolio, self.memory)
            self.assertIsNotNone(plan.decision)
            decisions[plan.decision.decision_id] = plan.decision
            return plan

        def score(session, decision_id):
            decision = decisions[decision_id]
            at = review_times(market_day(session))["next"]
            review = review_decision(decision, opening_observations(), at)
            if review.scored:
                reviews.append(json.loads(market_json([asdict(decision), asdict(review)])))
                return "fictional-run"
            return None

        history = []
        balance = Balance(Decimal(PORTFOLIOS[portfolio].cash_inr))
        for step in range(len(CLOCK)):
            snapshot = _advance(step, history, balance, research, score)
            history.append(json.loads(market_json(snapshot)))
            balance = _BALANCE.validate_python(history[-1])
        return history

    def test_input_cutoff_and_critic_precede_final_selection_and_entry(self):
        from agentic_trading_lab.market import finalize_market

        events = []

        def recall(screen, portfolio):
            self.assertFalse(hasattr(screen, "selected"))
            events.append("recall")
            return []

        def reader(role, sources, previous):
            events.append(role)
            return read_role(role, sources, previous)

        def rank(screen):
            events.append("rank")
            return finalize_market(screen)

        self.memory.cases_before_selection.side_effect = recall
        with patch("agentic_trading_lab.offline_research.read_role", side_effect=reader), \
                patch("agentic_trading_lab.pre_decision.finalize_market", side_effect=rank), \
                patch("agentic_trading_lab.offline_research.opening_observations", side_effect=AssertionError):
            row = _advance(0, [], self.start, self.prepare, Mock(side_effect=AssertionError))
        self.assertEqual(events, ["recall", "researcher", "analyst", "critic", "rank"])
        self.assertEqual(row["intent"]["code"], "B")
        self.assertFalse(row["fills"])
        audit = row["pre_decision"]
        refs = {source["ref"] for source in audit["sources"]}
        self.assertIn("FIC-FUEL-R1", refs)
        self.assertTrue(refs.isdisjoint({"FIC-FUEL-R2", "FIC-BAY-R1", "F-D-R1", "R-C-R1"}))
        self.assertIn("CHECK-A", audit["findings"][-1]["citations"])
        self.assertEqual(audit["stages"][-3:], ["coverage", "rank", "portfolio"])

    def test_critic_receives_settled_counterexamples_before_selection(self):
        day = market_day("2026-12-17")
        earlier = scan_market(day)
        review = review_decision(earlier, opening_observations(), review_times(day)["next"])
        cases = settled_cases(scan_market(market_day("2026-12-21")),
                              json.loads(market_json(asdict(earlier))), json.loads(market_json(asdict(review))))
        self.memory.cases_before_selection.return_value = cases
        self.memory.confirm_decision.return_value = cases
        result = self.prepare("2026-12-21")
        self.assertEqual(result.audit["prior_count"], 3)
        refs = {item["role"]: item["citations"] for item in result.audit["findings"]}
        self.assertIn(f"PRIOR-{earlier.decision_id}-A", refs["critic"])
        self.assertIn(f"PRIOR-{earlier.decision_id}-B", refs["researcher"])
        self.memory.cases_before_selection.return_value = [dict(cases[0], known_at=result.decision.cutoff.isoformat())]
        late = self.prepare("2026-12-21")
        self.assertIsNone(late.decision)
        self.assertEqual(late.audit["status"], "BLOCKED")

    def test_incomplete_criticism_prevents_entry_but_does_not_trap_a_holding(self):
        def omit_objections(role, sources, previous):
            if role == "critic":
                return Selection(role=role, citations=["M-FX-R1"])
            return read_role(role, sources, previous)

        held = Balance(Decimal(93991), fees=Decimal(9), shares=12, code="B", venue="BSE", exit_fee=Decimal(9))
        with patch("agentic_trading_lab.offline_research.read_role", side_effect=omit_objections), \
                patch("agentic_trading_lab.pre_decision.finalize_market", side_effect=AssertionError):
            plan = _advance(2, [], held, self.prepare, Mock(side_effect=AssertionError))
        self.assertIsNone(plan["intent"])
        self.assertIsNone(plan["decision_id"])
        self.assertIn("critic", plan["status"])
        self.memory.confirm_decision.assert_not_called()
        opening = _advance(3, [{"decision_id": None}, {}, plan], held, self.prepare, Mock(side_effect=AssertionError))
        self.assertEqual((opening["cash"], opening["shares"], opening["fees"]), (100042, 0, 18))
        self.assertEqual([f["step"]["action"] for f in opening["fills"]], ["EXIT"])

    def test_missing_notes_and_reader_outage_block_without_persistence_or_ranking(self):
        with patch("agentic_trading_lab.offline_research.dated_notes", return_value=[]):
            empty = self.prepare("2026-12-17")
        with patch("agentic_trading_lab.research_reader._simulate", side_effect=httpx.ReadTimeout("offline")):
            unavailable = self.prepare("2026-12-17")
        for result in (empty, unavailable):
            self.assertIsNone(result.decision)
            self.assertEqual(result.audit["status"], "BLOCKED")
            self.assertNotIn("rank", result.audit["stages"])
        self.memory.confirm_decision.assert_not_called()

    def test_complete_review_never_overrides_a_veto_or_changed_memory(self):
        for portfolio in ("issuer-cap", "low-cash"):
            result = prepare_plan("2026-12-17", "BOTH", portfolio, self.memory)
            self.assertEqual(result.decision.action, "NO TRADE")
            self.assertEqual(result.audit["status"], "COMPLETE")
        self.memory.confirm_decision.return_value = [{"unexpected": "new case"}]
        with self.assertRaises(IdempotencyConflictError):
            self.prepare("2026-12-17")

    def test_disagreement_on_the_winner_is_cited_not_a_new_trading_rule(self):
        from agentic_trading_lab.offline_research import estimate

        def contrary(screen):
            return [replace(e, logistic=0.2) if e.code == "B" else e for e in estimate(screen)]

        with patch("agentic_trading_lab.offline_research.estimate", side_effect=contrary):
            result = self.prepare("2026-12-17")
        self.assertEqual(result.decision.selected, "B")
        self.assertIn("CHECK-B", result.audit["findings"][-1]["citations"])


class PortfolioContinuityTests(unittest.TestCase):
    def setUp(self):
        day = market_day("2026-12-18")
        self.signal = scan_market(day)
        self.at = review_times(day)["first"]
        self.start = Balance(Decimal(93991), fees=Decimal(9), shares=12,
                             code="B", venue="BSE", exit_fee=Decimal(9))
        self.quotes = {(code, venue): q for (d, code, venue), q in opening_observations().items()
                       if d == day.session}
        self.intent, _ = plan_entry(self.start, self.signal)

    def test_different_position_requires_flat_book_and_cash_before_sale(self):
        end, fills, equity = simulate_portfolio_open(
            self.start, self.intent, self.quotes, self.signal.cutoff, self.at)
        self.assertEqual([(f.code, f.step.action, f.step.cash) for f in fills],
                         [("B", "EXIT", 100042), ("D", "BUY", 90087)])
        self.assertEqual((end.code, end.shares, end.fees, end.unsettled, equity),
                         ("D", 39, 28, 6051, 100032))
        self.assertIsNone(plan_entry(end, self.signal)[0])
        short = replace(self.start, cash=Decimal(10019))
        self.assertIsNone(plan_entry(short, self.signal)[0])
        with self.assertRaises(ValidationError):
            simulate_portfolio_open(short, self.intent, self.quotes, self.signal.cutoff, self.at)

    def test_partial_exit_cancels_purchase_and_retry_charges_exit_fee_only_once(self):
        quote = self.quotes["B", "BSE"]
        self.quotes["B", "BSE"] = replace(quote, capacity=5)
        partial, fills, _ = simulate_portfolio_open(
            self.start, self.intent, self.quotes, self.signal.cutoff, self.at)
        self.assertEqual([f.step.action for f in fills], ["PARTIAL EXIT"])
        self.assertEqual((partial.cash, partial.shares, partial.unsettled, partial.exit_fee), (96507, 7, 2516, 0))
        next_day = self.at + timedelta(days=3)
        closed, fills, _ = simulate_portfolio_open(
            replace(partial, unsettled=Decimal(0)), None, {("B", "BSE"): replace(quote, known_at=next_day)},
            self.signal.cutoff + timedelta(days=3), next_day)
        self.assertEqual((closed.shares, closed.cash, closed.fees, fills[0].step.charges), (0, 100042, 18, 0))

    def test_missing_late_or_blocked_open_keeps_old_position(self):
        quote = self.quotes["B", "BSE"]
        for replacement in (None, replace(quote, known_at=self.at + timedelta(minutes=1)),
                            replace(quote, capacity=0), replace(quote, comparable=False)):
            with self.subTest(quote=replacement):
                if replacement is None:
                    self.quotes.pop(("B", "BSE"))
                else:
                    self.quotes["B", "BSE"] = replacement
                end, fills, equity = simulate_portfolio_open(
                    self.start, self.intent, self.quotes, self.signal.cutoff, self.at)
                self.assertEqual(end, self.start)
                self.assertFalse(any(f.code == "D" for f in fills))
                if not replacement or replacement.known_at > self.at or not replacement.comparable:
                    self.assertIsNone(equity)

    def test_portfolio_requests_are_private_strict_and_opt_in(self):
        client = TestClient(create_market_app(token="test", experiments=Mock(spec=ExperimentLog)))
        request = {"stage": "advance", "market": "BOTH", "portfolio": "standard", "step": 0}
        self.assertEqual(client.post("/market", json=request).status_code, 401)
        client.headers["Authorization"] = "Bearer test"
        self.assertEqual(client.post("/market", json=request).status_code, 404)
        for extra in ({"step": True}, {"stage": "book"}, {"cash": 1}, {"selected": "A"}):
            self.assertEqual(client.post("/market", json={**request, **extra}).status_code, 422)
