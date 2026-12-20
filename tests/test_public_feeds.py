"""Tests for point-in-time Federal Reserve macro.csv loading and allowlisted public feeds."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path
import tempfile
import unittest

import httpx

from agentic_trading_lab.public_feeds import (
    PublicIndianFeedClient,
    fed_h10_published_at,
    fed_h15_published_at,
    load_fed_macro_csv,
)
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import ValidationError


class PublicFeedsTests(unittest.TestCase):
    def test_friday_schedules_are_estimates_after_monday_0900_ist(self) -> None:
        fri_fx_pub = fed_h10_published_at(date(2025, 12, 19))
        mon_cutoff = session_cutoff_ist("2025-12-22", "09:00")
        tue_cutoff = session_cutoff_ist("2025-12-23", "09:00")
        self.assertGreater(fri_fx_pub, mon_cutoff)
        self.assertLess(fri_fx_pub, tue_cutoff)

        fri_y10_pub = fed_h15_published_at(date(2025, 12, 19))
        self.assertGreater(fri_y10_pub, mon_cutoff)
        self.assertLess(fri_y10_pub, tue_cutoff)

    def test_load_fed_macro_csv_preserves_missing_holidays_and_ranges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "macro.csv"
            p.write_text(
                "observation_date,inr_per_usd,us_treasury_10y_pct\n"
                "2025-12-24,89.62,4.15\n"
                "2025-12-25,,\n"
                "2025-12-26,89.70,4.17\n",
                encoding="utf-8",
            )
            rows = load_fed_macro_csv(p, start_date="2025-12-24", end_date="2025-12-25")
            self.assertEqual(len(rows), 4)
            for row in rows:
                self.assertNotIn("published_at", row)
                self.assertNotIn("received_at", row)
                self.assertIn("estimated_published_at", row)
                self.assertIn("estimated_received_at", row)
            dec25 = [r for r in rows if r["observation_date"] == "2025-12-25"]
            self.assertEqual([r["value"] for r in dec25], [None, None])

    def test_public_feed_client_blocks_disallowed_hosts_and_normalizes_nse_announcements(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/":
                return httpx.Response(200, text="ok")
            return httpx.Response(200, json=[
                {
                    "symbol": "INFY",
                    "seq_id": "1001",
                    "desc": "Press Release",
                    "attchmntText": "Infosys announces strategic cloud renewal.",
                    "an_dt": "15-Dec-2025 18:10:00",
                },
                {
                    "symbol": "OTHER",
                    "seq_id": "1002",
                    "desc": "Outcome of Board Meeting",
                    "attchmntText": "Dividend declared.",
                    "an_dt": "15-Dec-2025 19:00:00",
                },
            ])

        slept: list[float] = []
        now = [100.0]

        def clock() -> float:
            return now[0]

        def fake_sleep(sec: float) -> None:
            slept.append(sec)
            now[0] += sec

        client = PublicIndianFeedClient(
            min_interval_seconds=0.5,
            transport=httpx.MockTransport(handler),
            clock=clock,
            sleep=fake_sleep,
        )
        with self.assertRaises(ValidationError):
            client._check_url("https://huggingface.co/models")
        with self.assertRaises(ValidationError):
            client._check_url("http://www.nseindia.com/api/corporate-announcements")

        docs = client.fetch_nse_corporate_announcements(
            from_date="2025-12-15",
            to_date="2025-12-16",
            symbol_to_issuer={"INFY": "INFOSYS"},
            received_at=datetime(2025, 12, 15, 14, 0, tzinfo=UTC),
        )
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["issuer_id"], "INFOSYS")
        self.assertEqual(len(slept), 1)
