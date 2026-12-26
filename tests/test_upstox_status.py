from datetime import date, datetime
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from agentic_trading_lab import upstox_status


class UpstoxStatusTests(unittest.TestCase):
    def setUp(self):
        self.client = self.enterContext(TestClient(upstox_status.app, base_url="http://127.0.0.1"))
        root = self.enterContext(TemporaryDirectory())
        self.report = Path(root) / "upstox.json"
        self.enterContext(patch.object(upstox_status, "_REPORT", self.report))

    def test_missing_registry_never_suggests_broker_readiness(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertEqual(self.client.get("/health").status_code, 503)
            self.assertEqual(self.client.get("/").status_code, 503)

    @patch.object(upstox_status, "_grant_count", return_value=1)
    def test_report_only_changes_after_explicit_check_and_failed_attempt_clears_success(self, count):
        receipt = upstox_status.Delivery(
            source="upstox-analytics", venue="NSE", isin="INE100A01010", batch_id="test",
            session=date(2026, 2, 10), delivery="validated",
            candle_at=datetime.fromisoformat("2026-02-10T00:00:00+05:30"),
            received_at=datetime.fromisoformat("2026-02-11T09:00:00+05:30"),
            evidence_key="a" * 64, request_digest="b" * 64, stored=False,
            authentication="bearer_sent_not_independently_verified",
        )
        with patch.object(upstox_status.subprocess, "run") as run:
            self.assertIn("Not tested", self.client.get("/").text)
            self.assertEqual(self.client.post("/").status_code, 405)
            run.assert_not_called()
            run.return_value = CompletedProcess([], 0, receipt.model_dump_json().encode())
            self.assertEqual(upstox_status.check(["--confirm-fetch"]), 0)
            state = self.client.get("/health").json()
            self.assertEqual((state["delivery"], state["authentication"]), ("validated", "unverified"))
            self.assertNotIn("isin", state)
            self.assertIn("2026-02-10", self.client.get("/").text)
            run.return_value = CompletedProcess([], 2)
            self.assertEqual(upstox_status.check(["--confirm-fetch"]), 2)
            self.assertEqual(self.client.get("/health").json()["delivery"], "unconfirmed")
            self.report.write_text("private-error")
            error = self.client.get("/")
            self.assertEqual(error.status_code, 503)
            self.assertNotIn("private-error", error.text)

    @patch.object(upstox_status, "_grant_count", return_value=1)
    def test_verified_oauth_full_suite_renders_all_upstox_endpoints(self, count):
        receipt = upstox_status.Delivery(
            source="upstox-analytics",
            venue="NSE",
            isin="INE000F01019",
            batch_id="fictional-suite",
            session=date(2026, 2, 10),
            delivery="validated",
            candle_at=datetime.fromisoformat("2026-02-10T00:00:00+05:30"),
            received_at=datetime.fromisoformat("2026-02-11T09:00:00+05:30"),
            evidence_key="c" * 64,
            request_digest="d" * 64,
            stored=False,
            authentication="verified_oauth2",
            market_status="CLOSED",
            endpoints_verified=(
                "market_status_v2",
                "instruments_search_v2",
                "historical_candle_v3",
                "market_quote_ltp_v3",
                "fundamentals_key_ratios_v2",
                "fundamentals_share_holdings_v2",
                "news_v2",
                "fii_flows_v2",
                "dii_flows_v2",
            ),
            suite_counts=upstox_status.SuiteCounts(
                matched_instruments=1,
                ltp_quotes=1,
                key_ratios=4,
                shareholding_categories=4,
                news_items=2,
                fii_rows=3,
                dii_rows=3,
            ),
        )
        with patch.object(upstox_status.subprocess, "run") as run:
            run.return_value = CompletedProcess([], 0, receipt.model_dump_json().encode())
            self.assertEqual(upstox_status.check(["--confirm-fetch", "--full-suite"]), 0)
        state = self.client.get("/health").json()
        self.assertEqual(state["authentication"], "verified_oauth2")
        self.assertEqual(state["market_status"], "CLOSED")
        self.assertEqual(len(state["endpoints_verified"]), 9)
        self.assertEqual(state["suite_counts"]["key_ratios"], 4)
        self.assertNotIn("isin", state)
        page = self.client.get("/").text
        self.assertIn("Verified (OAuth2)", page)
        self.assertIn("Market Status V2 (OAuth2)", page)
        self.assertIn("Instruments Search V2 (OAuth2)", page)
        self.assertIn("Market Quote LTP V3 (OAuth2)", page)
        self.assertIn("Company Key Ratios V2 (OAuth2)", page)
        self.assertIn("Quarterly Shareholding V2 (OAuth2)", page)
        self.assertIn("FII Cash/FO Flows V2 (OAuth2)", page)
        self.assertNotIn("INE000F01019", page)

