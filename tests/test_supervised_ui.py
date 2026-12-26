"""Streamlit acceptance checks against a fictional, in-process relay only."""

from importlib.resources import files
import unittest
from unittest.mock import patch

import httpx
from streamlit.testing.v1 import AppTest


BASE = "http://node-red:1880/market/v2/"
APP = str(files("agentic_trading_lab").joinpath("market_app.py"))


def investigation(day=17):
    request = {
        "version": "r2p.v1", "run_id": f"trial-{day}", "experiment_id": "trial", "book_id": "standard",
        "market": "BOTH", "session": f"2026-12-{day}", "horizon": "next_session",
        "batch_id": f"candidate-market-{day}", "policy_version": "fictional-long-only-v1",
    }
    return {
        "run_id": request["run_id"], "request": request, "stage": "challenged", "stages": ["screened", "challenged"],
        "generation": 2, "control": "running", "error": None, "ready": True,
        "data_class": "fictional", "reader": "mock", "evaluation": "engineering only",
        "book": {"history": [], "next_step": 0}, "tracking": [],
        "research": {
            "snapshot_hash": "a" * 64, "reason": None, "warnings": ["Forecast disagreement"],
            "coverage": {"listings": 3, "securities": 2, "issuers": 2, "eligible": 1},
            "families": {"market": "complete", "company": "partial", "participants": "missing", "macro": "partial"},
            "candidates": [{"code": "B", "issuer": "Baywing", "venue": "BSE"}],
            "exclusions": [{"code": "C", "reasons": ["Surveillance restriction"]}],
            "findings": [{
                "subject": "B", "role": "macro_events", "attempt": 1, "status": "complete",
                "citations": [{"ref": "FUEL", "revision_id": "FUEL-R1", "available_from": "2026-12-17T03:10:00Z"}],
                "unknowns": ["FX hedge unknown"], "objections": ["Counterexample"],
            }],
        },
    }


def tracking(status):
    return {"export_id": f"export-{status}", "decision_id": "plan", "review_id": "review",
            "status": status, "scored": 3, "baseline_brier": "0.24", "recent_brier": "0.28"}


class SupervisedUITests(unittest.TestCase):
    def setUp(self):
        self.detail = investigation()
        self.scenarios = {}
        self.gets, self.posts = [], []
        self.replay = {"generation": 0, "next_step": 0, "control": "running", "history": []}
        self.headers = {"x-market-flow": "mock"}
        self.status = 200
        self.enterContext(patch.dict("os.environ", {"MARKET_MEMORY": "supervised", "MARKET_DATA_MODE": "fixture-test"}))
        self.secret = self.enterContext(patch("agentic_trading_lab.db_config.read_secret", return_value="mock-token"))
        self.enterContext(patch("httpx.get", side_effect=self.get))
        self.enterContext(patch("httpx.post", side_effect=self.post))
        self.enterContext(patch("psycopg.connect", side_effect=AssertionError("No database access from Streamlit")))

    def check_call(self, kwargs):
        self.assertEqual(kwargs, {"headers": {"Authorization": "Bearer mock-token"}, "timeout": 20, "trust_env": False})
        self.secret.assert_called_with("MARKET_TOKEN")
        self.assertEqual(self.secret.call_count, len(self.gets) + len(self.posts) + 1)

    def get(self, url, *, params, **kwargs):
        self.check_call(kwargs)
        if url == BASE + "replay":
            self.gets.append(params)
            return httpx.Response(200, headers=self.headers, request=httpx.Request("GET", url),
                                  json={**self.replay, "scope": {**params, "calendar_version": "dec-v1"}})
        self.assertEqual(url, BASE + "status")
        self.gets.append(params)
        if self.status != 200:
            body = {"detail": "sensitive backend message"}
        elif not params:
            body = {"runs": [] if not self.detail else [
                {key: self.detail[key] for key in ("run_id", "request", "stage", "control", "generation")}
            ]}
        elif "export" in params:
            self.assertEqual(params, {"run_id": self.detail["run_id"], "export": "true"})
            body = {"markdown": "# Verified fictional run", "filename": "run.md"}
        elif "readiness" in params:
            self.assertEqual(params, {"readiness": "true"})
            unverified = {"status": "unverified", "observed_at": None, "reason": "No verified observation."}
            body = {
                "recorded_at": "2026-12-19T20:00:00+00:00",
                "scenarios": self.scenarios,
                "rust_engine": {"available": True, "version": "0.1.0"},
                "reader_socket": {
                    **unverified, "configured": True,
                    "mode": "live_llm", "route_class": "omniroute", "model": "vio/Default",
                    "prompt_version": "r2p-specialist-v2", "live_packets": 45,
                    "avg_latency_ms": 1800, "total_tokens": 24000,
                },
                "embedding_socket": {
                    **unverified,
                    "configured": True, "model": "vio/amazon.titan-embed-text-v2:0",
                    "vector_version": "titan-embed-v2-1024",
                    "registered_models": [
                        {"vector_version": "d1-synthetic-v1", "dimensions": 3, "provider_mode": "synthetic"},
                        {"vector_version": "titan-embed-v2-1024", "dimensions": 1024, "provider_mode": "external_model"},
                    ],
                },
                "market_socket": {
                    "upstox_analytics": {"configured": False, "status": "unconfigured",
                                         "observed_at": None, "reason": "No token path configured."},
                    "public_macro_and_disclosures": {**unverified, "configured": None},
                    "authorizations_count": 1,
                },
                "storage": {
                    "books": 3, "runs": 7, "documents": 15, "passages": 16,
                    "embeddings": 14, "exports_confirmed": 2, "exports_pending": 0,
                },
            }
        else:
            self.assertEqual(params, {"run_id": self.detail["run_id"]})
            body = self.detail
        return httpx.Response(self.status, headers=self.headers, request=httpx.Request("GET", url), json=body)

    def post(self, url, *, json, **kwargs):
        self.check_call(kwargs)
        action = url.removeprefix(BASE)
        self.posts.append((action, json))
        body = {}
        if action == "replay":
            if json["action"] == "step":
                self.replay["next_step"] += 1
                self.replay["history"].append({
                    "kind": "plan", "action": "CONSIDER", "selected": "B", "snapshot_id": "abc",
                    "decision_id": "plan", "cutoff": "2026-12-17T09:00:00+05:30",
                    "updates": [{"available_from": "2026-12-17T03:15:00Z", "report": "Oil index 100"}],
                })
            else:
                self.replay["control"] = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[json["action"]]
                self.replay["generation"] += 1
                if json["action"] == "cancel":
                    self.replay["next_step"] = None
            body = self.replay
        elif action == "start":
            self.detail = investigation()
            self.detail.update(run_id=json["run_id"], request=json, stage="requested",
                               stages=["requested"], ready=False, research=None)
            body = {"run_id": json["run_id"], "stage": "requested"}
        elif action == "advance":
            self.detail["book"]["next_step"] = json["step"] + 1 if json["step"] < 7 else None
        elif action == "tracking-retry":
            self.detail["tracking"][0]["status"] = "confirmed"
        else:
            self.detail["control"] = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[action]
            self.detail["generation"] += 1
        return httpx.Response(202 if action == "start" else 200, headers=self.headers,
                              request=httpx.Request("POST", url), json=body)

    def open(self):
        app = AppTest.from_file(APP, default_timeout=15).run()
        self.assertFalse(app.exception)
        return app

    def click(self, app, label):
        next(b for b in app.button if b.label == label).click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)

    def test_unconfigured_worker_does_not_offer_a_sample_investigation(self):
        with patch.dict("os.environ", MARKET_DATA_MODE=""):
            app = AppTest.from_file(APP, default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertIn("No authorized market source", app.error[0].value)
        self.assertFalse(app.button)
        self.secret.assert_not_called()

    def test_empty_operator_starts_only_the_selected_scope_and_refreshes_without_work(self):
        self.detail = None
        app = self.open()
        self.assertEqual(self.gets, [{}])
        self.assertFalse(self.posts)
        self.assertFalse(app.number_input)
        app.selectbox[0].select("NSE")
        app.selectbox[1].select("2026-12-18")
        app.selectbox[2].select("multi_position_v1")
        app.text_input[0].input("challenger")
        app.text_input[1].input("fresh")
        self.click(app, "Start run")
        self.assertTrue(self.detail["run_id"])
        self.assertEqual(self.posts, [("start", {
            "version": "r2p.v1", "run_id": self.detail["run_id"], "experiment_id": "challenger",
            "book_id": "fresh", "market": "NSE", "session": "2026-12-18", "horizon": "next_session",
            "batch_id": "candidate-market-18", "policy_version": "multi_position_v1",
        })])
        self.assertFalse(any(b.label.startswith("Advance") for b in app.button))
        self.click(app, "Refresh status")
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.gets[-1], {"run_id": self.detail["run_id"]})

    def test_operator_selects_a_named_scenario_not_its_permissions_or_outcomes(self):
        self.detail = None
        app = self.open()
        next(box for box in app.selectbox if box.label == "Additional evidence checks").select("fuel-cost-v1")
        self.click(app, "Start run")
        action, request = self.posts[0]
        self.assertEqual((action, request["scenario"]), ("start", "fuel-cost-v1"))
        self.assertNotIn("readiness", request)
        self.assertNotIn("required", request)

    @patch.dict("os.environ", MARKET_REPLAY="oil-fx.v1")
    def test_manual_replay_needs_no_book_and_refresh_is_read_only(self):
        self.detail = None
        app = self.open()
        next(box for box in app.checkbox if "currency replay" in box.label).check().run()
        self.assertFalse(self.posts)
        self.click(app, "Freeze 09:00 plan")
        self.assertIn("08:45 IST", app.text[0].value)
        self.click(app, "Pause replay")
        self.assertFalse(any("Inspect 09:01" in button.label for button in app.button))
        self.click(app, "Resume replay")
        self.click(app, "Refresh status")
        self.click(app, "Cancel replay")
        self.assertEqual([body["action"] for route, body in self.posts if route == "replay"],
                         ["step", "pause", "resume", "cancel"])
        self.assertEqual([body["generation"] for _, body in self.posts], [0, 0, 1, 2])
        self.assertFalse(any("replay" in button.label for button in app.button))
        with patch.dict("os.environ", MARKET_MEMORY="supervised-viewer"):
            self.assertFalse(any("currency replay" in box.label for box in self.open().checkbox))

    def test_paused_run_resumes_and_controls_use_the_saved_generation(self):
        self.detail["control"] = "paused"
        app = self.open()
        self.assertFalse(any(b.label.startswith("Advance") for b in app.button))
        for label in ("Resume", "Pause", "Cancel"):
            self.click(app, label)
        self.assertEqual(self.posts, [
            (action, {"request": self.detail["request"], "generation": generation})
            for generation, action in enumerate(("resume", "pause", "cancel"), start=2)
        ])
        self.assertFalse({"Pause", "Resume", "Cancel"} & {b.label for b in app.button})

    def test_blocked_verdict_still_permits_one_step_and_never_crosses_sessions(self):
        self.detail["stage"] = "blocked"
        self.detail["research"]["reason"] = "Missing filing."
        self.detail["book"]["next_step"] = 1
        app = self.open()
        self.assertTrue(any("Missing filing" in w.value and "exit" in w.value for w in app.warning))
        self.click(app, "Advance to 2026-12-17 09:16 IST")
        self.assertEqual(self.posts, [("advance", {"request": self.detail["request"], "generation": 2, "step": 1})])
        self.assertFalse(any(b.label.startswith("Advance") for b in app.button))
        self.assertTrue(any("2026-12-18" in msg.value for msg in app.info))

    def test_exit_only_uses_the_final_research_session_and_stale_clicks_cannot_advance(self):
        self.detail = investigation(21)
        self.detail["book"]["next_step"] = 6
        app = self.open()
        self.detail["generation"] += 1
        self.click(app, "Advance to 2026-12-22 09:00 IST")
        self.assertFalse(self.posts)
        self.click(app, "Advance to 2026-12-22 09:00 IST")
        self.click(app, "Advance to 2026-12-22 09:16 IST")
        self.assertEqual(self.posts, [
            ("advance", {"request": self.detail["request"], "generation": 3, "step": step}) for step in (6, 7)
        ])
        self.assertFalse(any(b.label.startswith("Advance") for b in app.button))

    def test_complete_book_shows_original_evidence_fills_unpriced_positions_and_pending_retry(self):
        self.detail["stage"] = "evaluated"
        self.detail["book"] = {"next_step": None, "history": [{
            "step": 1, "as_of": "2026-12-17T09:16:00+05:30", "status": "B: PARTIAL BUY",
            "cash": "93991", "unsettled": "0", "fees": "9", "equity": "99991", "decision_id": "plan",
            "run_id": "trial-17", "pending_export_id": None,
            "positions": [{"code": "B", "venue": "BSE", "shares": 12, "basis_inr": "6000"}],
            "fills": [{"code": "B", "venue": "BSE", "action": "PARTIAL BUY", "quantity": 12,
                       "price": "500", "charges": "9"}],
        }, {
            "step": 3, "as_of": "2026-12-18T09:16:00+05:30", "status": "B: SELL",
            "cash": "100042", "unsettled": "6051", "fees": "18", "equity": "100042", "decision_id": "next",
            "run_id": "trial-18", "pending_export_id": "export-pending", "positions": [],
            "fills": [{"code": "B", "venue": "BSE", "action": "SELL", "quantity": 12,
                       "price": "505", "charges": "9"}],
        }, {
            "step": 7, "as_of": "2026-12-22T09:16:00+05:30", "status": "No opening price; still held",
            "cash": "90087", "unsettled": "0", "fees": "28", "equity": None, "decision_id": None,
            "run_id": "trial-21", "pending_export_id": None, "fills": [],
            "positions": [{"code": "D", "venue": "NSE", "shares": 39, "basis_inr": "9750"}],
        }]}
        self.detail["tracking"] = [tracking(s) for s in ("pending", "conflict", "confirmed")]
        app = self.open()
        self.assertFalse(self.posts)
        self.assertEqual({m.label: m.value for m in app.metric}["Equity"], "Unknown")
        tables = str([t.value.to_dict("records") for t in app.table])
        for value in ("Baywing", "Surveillance restriction", "FUEL-R1", "08:40", "FX hedge unknown",
                      "Counterexample", "₹9,750.00", "PARTIAL BUY", "₹500.00", "₹6,051.00"):
            self.assertIn(value, tables)
        captions = " ".join(c.value for c in app.caption)
        for value in ("engineering only", "Five branches", "Participants: missing", "2026-12-18 09:16 IST"):
            self.assertIn(value, captions)
        self.assertTrue(any("3 scored" in m.value and "0.24" in m.value for m in app.markdown))
        self.assertEqual([b.label for b in app.button].count("Retry pending export"), 1)
        self.click(app, "Retry pending export")
        self.assertEqual(self.posts, [("tracking-retry", {"run_id": "trial-17", "export_id": "export-pending"})])
        self.assertNotIn("Retry pending export", [b.label for b in app.button])

    @patch.dict("os.environ", {"MARKET_MEMORY": "supervised-viewer"})
    def test_viewer_has_no_mutations_and_only_explicitly_fetches_the_verified_report(self):
        self.detail["tracking"] = [tracking("pending")]
        app = self.open()
        self.assertFalse(app.text_input)
        self.assertEqual([b.label for b in app.button], ["Refresh status", "Prepare verified Markdown"])
        self.assertFalse(app.get("download_button"))
        self.click(app, "Refresh status")
        self.assertFalse(any("export" in query for query in self.gets))
        self.click(app, "Prepare verified Markdown")
        self.assertEqual(self.gets[-1], {"run_id": "trial-17", "export": "true"})
        self.assertEqual(len(app.get("download_button")), 1)
        self.assertFalse(self.posts)

    def test_readiness_refresh_does_not_infer_account_or_feed_health(self):
        self.detail = None
        for mode in ("supervised", "supervised-viewer"):
            with self.subTest(mode=mode), patch.dict("os.environ", MARKET_MEMORY=mode):
                start = len(self.gets)
                app = self.open()
                app.checkbox[0].check().run()
                self.click(app, "Refresh status")
                self.assertEqual(self.gets[start:], [{}, {}, {"readiness": "true"}, {}, {"readiness": "true"}])
                self.assertFalse(self.posts)
                self.assertTrue(any("vio/Default" in m.value for m in app.metric))
                rows = app.table[0].value.to_dict("records")
                statuses = {row["Source"]: row["Status"] for row in rows}
                self.assertEqual(statuses["Upstox"], "Unconfigured")
                for name in ("AI reader", "Embeddings", "Public macro and filings"):
                    self.assertEqual(statuses[name], "Unverified")
                self.assertTrue(all(row["Last observation (IST)"] == "None recorded" for row in rows))
                self.assertIn("No token path configured.", str(rows))
                self.assertNotIn("KYC", str(rows))
                captions = " ".join(c.value for c in app.caption)
                self.assertIn("Past reader activity across all runs: 45 packets", captions)
                self.assertIn("2026-12-20 01:30 IST", captions)
                self.assertNotIn("Mock reader", captions)
                self.assertNotIn("No live data, broker or AI provider", captions)

    @patch.dict("os.environ", {"MARKET_MEMORY": "supervised-viewer"})
    def test_current_failure_and_frozen_optional_gap_are_distinct(self):
        fuel = {
            "source_id": "fuel", "adapter_version": "v1", "data_class": "fictional", "purpose": "paper",
            "destination": "local", "securities": ["B"], "required": True, "blocks_entry": True,
            "status": "failed", "reason": "Check failed: timeout; Last valid receipt expired",
            "observed_at": "2026-12-19T19:59:45Z", "last_valid_receipt_at": "2026-12-19T19:58:00Z",
            "age_seconds": 120, "max_age_seconds": 120, "freshness": "stale", "configured": True,
            "permission": "permitted", "authentication": "not_required", "coverage": "missing",
        }
        self.scenarios = {"fuel-cost-v1": [fuel]}
        self.detail["request"]["scenario"] = "fuel-cost-v1"
        self.detail["research"]["readiness"] = [{
            **fuel, "source_id": "currency", "required": False, "blocks_entry": False,
            "observed_at": None, "last_valid_receipt_at": None, "age_seconds": None,
            "freshness": "unknown", "status": "unverified", "reason": "No observation recorded",
        }]
        app = self.open()
        app.checkbox[0].check().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        rows = [row for table in app.table for row in table.value.to_dict("records") if "Input" in row]
        self.assertEqual([row["Effect"] for row in rows], ["Blocks new entries", "Optional gap"])
        self.assertEqual(rows[0]["Observed (IST)"], "2026-12-20 01:29:45")
        self.assertEqual(rows[0]["Last valid receipt (IST)"], "2026-12-20 01:28:00")
        self.assertEqual(rows[0]["Age / limit"], "120s / 120s")
        self.assertIn("timeout", rows[0]["Reason"])
        self.assertEqual(rows[1]["Age / limit"], "Unknown")
        self.assertFalse(self.posts)

    def test_status_errors_are_sanitized_and_missing_relay_receipt_stops_the_page(self):
        for status in (403, 503):
            self.status = status
            app = self.open()
            self.assertIn(f"HTTP {status}", app.error[0].value)
            self.assertNotIn("sensitive", app.error[0].value)
        self.status, self.headers = 200, {}
        app = self.open()
        self.assertTrue(app.error)
        self.assertEqual([b.label for b in app.button], ["Refresh status"])
        self.assertFalse(self.posts)

    def test_mismatched_request_cannot_advance_or_offer_an_export(self):
        self.detail["request"]["run_id"] = "different-run"
        app = self.open()
        self.assertTrue(app.error)
        self.assertFalse(any(b.label.startswith(("Prepare", "Advance", "Pause", "Cancel")) for b in app.button))
        self.assertFalse(self.posts)

    @patch.dict("os.environ", {"MARKET_MEMORY": "portfolio-research"})
    def test_legacy_book_never_implies_a_retrospective_report_was_original(self):
        row = dict(step=0, as_of="2026-12-17T09:00:00+05:30", decision_id="plan", status="Saved plan",
                   cash="100000", fees="0", unsettled="0", equity="100000", shares=0, code=None, fills=[])

        def legacy(url, *, json, **kwargs):
            self.assertEqual(json, {"stage": "book", "market": "BOTH", "portfolio": "standard"})
            book = {"market": "BOTH", "portfolio": "standard", "starting_cash": "100000", "history": [row]}
            return httpx.Response(200, request=httpx.Request("POST", url), headers=self.headers, json={"book": book})

        with patch("httpx.post", side_effect=legacy):
            app = self.open()
            self.assertTrue(any("retrospective only" in c.value for c in app.caption))
            row.update(pre_decision={"stages": ["screen"], "status": "BLOCKED", "reason": "Incomplete."})
            app.run()
            self.assertFalse(app.exception)
            self.assertTrue(any("Original pre-decision" in c.value and "three simulated roles" in c.value
                                for c in app.caption))
            self.assertFalse(app.button)
        self.assertFalse(self.gets)
