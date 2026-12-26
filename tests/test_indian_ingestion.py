"""Offline transport, DuckDB/Parquet, and PostgreSQL tests for Indian market ingestion (Tasks 2.1–2.3)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time as clock_time, timedelta
from decimal import Decimal
import gzip
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import duckdb
import httpx
import psycopg
from psycopg import sql
from upstox_fixtures import candle_evidence, instrument_file, opening_capture

from agentic_trading_lab.cli import main
from agentic_trading_lab.mission_control import SessionRefresh
from agentic_trading_lab.session_acquisition import SessionFeed
from agentic_trading_lab.historical_market import (
    HistoricalMarket,
    HistoricalCandleCollector,
    PARQUET_FILES,
    RateLimiter,
    UpstoxAnalyticsCollector,
    market_evidence_key,
    merge_batch_notices,
    split_candle_windows,
)
from agentic_trading_lab.indian_ingestion import (
    EmbeddingBatchSpec,
    ExchangeDisclosureCollector,
    MacroReleaseCollector,
    ParticipantFlowCollector,
    ResearchEvidenceWriter,
    chunk_document,
)
from agentic_trading_lab.llm_reader import HttpEmbeddingAdapter
from agentic_trading_lab.market import Fact, finalize_market, market_digest, market_json, review_decision
from agentic_trading_lab.market_observations import eligible_releases
from agentic_trading_lab.market_snapshot import FamilyCoverage, SourcePolicy, read_snapshot
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.public_feeds import load_fed_macro_csv
from agentic_trading_lab.research_context import Excerpt, freeze_research
from agentic_trading_lab.research_contracts import EvidenceRef, FrozenRun, ResearchRunRequest
from agentic_trading_lab.research_memory import read_research_memory
from agentic_trading_lab.retrieval import _research_passages, session_cutoff_ist
from agentic_trading_lab.simulator import HoldingBasis, IdempotencyConflictError, ValidationError
from agentic_trading_lab.specialists import Claim, PurchaseDisclosure, claim_error

IST = ZoneInfo("Asia/Kolkata")


class _FakeClock:
    def __init__(self, start: float = 1_000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, duration: float) -> None:
        self.sleeps.append(duration)
        self.now += duration


def _make_weekdays(start: date, count: int) -> tuple[date, ...]:
    days: list[date] = []
    cur = start
    while len(days) < count:
        if cur.weekday() < 5:
            days.append(cur)
        cur += timedelta(days=1)
    return tuple(days)


def _historical_policy(
    *,
    source_id: str = "upstox-analytics",
    batch_id: str = "hist-batch-2026q1",
    authorization_id: str | None = "auth-upstox-2026",
    permitted_uses: tuple[str, ...] = ("paper", "replay"),
    prohibited_uses: tuple[str, ...] = (),
    expires_at: datetime | None = datetime(2027, 6, 1, 0, 0, tzinfo=UTC),
) -> SourcePolicy:
    return SourcePolicy(
        source_id=source_id,
        batch_id=batch_id,
        data_class="historical",
        coverage=FamilyCoverage(
            market="complete",
            company="complete",
            participants="complete",
            macro="complete",
        ),
        permitted_uses=permitted_uses,
        prohibited_uses=prohibited_uses,
        expires_at=expires_at,
        universe="fixed sample: two dual-listed Indian equities",
        authorization_id=authorization_id,
    )


class MacroVintageTests(unittest.TestCase):
    def test_csv_lag_and_import_time_cannot_supply_missing_evidence(self):
        imported = datetime(2026, 2, 12, 10, tzinfo=UTC)
        collector = MacroReleaseCollector(
            _historical_policy(permitted_uses=("paper", "training")), requested_uses=("paper", "training"),
            clock=lambda: imported,
        )
        with patch("socket.socket.connect", side_effect=AssertionError("No network")):
            result = collector.parse_csv_series(
                "observation_date,value,revision,published_at,received_at\n"
                "2026-02-02,11,1,,2026-02-03T15:00Z\n"
                "2026-02-03,12,1,2026-02-04T14:00Z,\n"
                "2026-02-04,13,,2026-02-05T14:00Z,2026-02-05T14:01Z\n"
                "2026-02-05,ND,1,2026-02-06T14:00Z,2026-02-06T14:01Z\n"
                "2026-02-04,14,2,2026-02-09T14:00Z,2026-02-09T14:01Z\n",
                series_id="DEMO", provider="US_EIA", unit="fixture",
            )
        self.assertEqual((result.documents, result.releases), ((), ()))
        self.assertEqual(result.imported_at, imported)
        self.assertIsNone(result.observations[0].published_at)
        self.assertIsNone(result.observations[1].received_at)
        self.assertIsNone(result.observations[3].value)
        self.assertTrue(all(row.available_from is None for row in result.observations))
        report = result.quality_report(imported + timedelta(days=30))
        self.assertEqual([row["reasons"] for row in report["excluded"]], [
            ("estimated_publication",), ("missing_receipt",), ("unknown_vintage",), ("missing_value",),
            ("missing_predecessor",),
        ])
        with self.assertRaisesRegex(ValidationError, "explicit timezone"):
            result.quality_report(datetime(2026, 2, 12))

    def test_declared_delay_and_later_availability_also_apply_to_research_documents(self):
        cutoff = session_cutoff_ist("2026-02-11", "09:00")
        collector = MacroReleaseCollector(_historical_policy(), declared_delay=timedelta(minutes=10),
                                          clock=lambda: cutoff + timedelta(days=1))
        row = {"series_id": "DEMO", "provider": "FBIL", "unit": "fixture", "revision": 1,
               "observation_date": "2026-02-10", "value": "0", "published_at": cutoff - timedelta(minutes=10),
               "received_at": cutoff - timedelta(minutes=8)}
        for lag in (0, 5):
            available = cutoff + timedelta(minutes=lag)
            result = collector.collect_releases([{**row, "available_from": available}] if lag else [row])
            self.assertEqual(result.observations[0].value, Decimal(0))
            self.assertEqual(result.documents[0].available_from, available)
            self.assertEqual(result.releases[0].vintage.available_from, available)
            self.assertEqual(result.quality_report(available)["eligible_at_cutoff"], 0)
            self.assertEqual(result.quality_report(available + timedelta(microseconds=1))["eligible_at_cutoff"], 1)


class Task21HistoricalMarketTests(unittest.TestCase):
    def test_session_acquisition_uses_grant_checked_read_only_collector(self):
        now = datetime(2026, 2, 10, 11, tzinfo=IST)
        opening = int(now.replace(hour=9, minute=15).timestamp() * 1000)
        closing = int(now.replace(hour=15, minute=30).timestamp() * 1000)
        venues = ("NSE", "BSE")
        rows = [{"exchange": v, "start_time": opening, "end_time": closing} for v in venues]
        replies = [rows, *({"exchange": v, "last_updated": opening, "status": "NORMAL_OPEN"} for v in venues)]
        send = Mock(side_effect=[httpx.Response(200, json={"status": "success", "data": data}) for data in replies])
        grant = Mock()
        collector = UpstoxAnalyticsCollector(
            _historical_policy(), token="fictional", check_grant=grant, clock=lambda: now,
            transport=httpx.MockTransport(send),
        )
        feed = SessionFeed("morning", "nse-bse-v1", collector.source_policy.data_class, collector.request_json)
        command = SessionRefresh(action="refresh_session", mission_id="morning", expected_generation=1)
        tick = feed.observe(command, now)
        self.assertEqual(tick.next_activity(now), "monitor_market")
        self.assertEqual(grant.call_count, 3)
        self.assertEqual([(c.args[0].method, c.args[0].url.path) for c in send.call_args_list], [
            ("GET", "/v2/market/timings/2026-02-10"),
            ("GET", "/v2/market/status/NSE"),
            ("GET", "/v2/market/status/BSE"),
        ])

    def test_daily_check_refuses_bad_delivery_or_alternate_origin(self):
        policy = _historical_policy(expires_at=None)
        with self.assertRaisesRegex(ValidationError, "origin"):
            UpstoxAnalyticsCollector(policy, check_grant=Mock(), base_url="https://other.invalid")
        bar = ["2026-02-10T00:00:00+05:30", 10, 12, 9, 11, 5]
        for response, reason in (
            (httpx.Response(401, text="private"), "401"),
            (httpx.Response(403), "403"),
            (httpx.Response(429), "429"),
            (httpx.Response(302, headers={"Location": "https://other.invalid"}), "302"),
            (httpx.Response(200, text="<html>Login</html>"), "JSON"),
            ([], "exactly one"), ([bar, bar], "exactly one"),
            ([[bar[0], 10, 12, 9, 14, 5]], "OHLC"),
            ([[*bar[:-1], -1]], "volume"),
            ([["2026-02-11T00:00:00+05:30", *bar[1:]]], "outside"),
        ):
            reply = (response if isinstance(response, httpx.Response)
                     else httpx.Response(200, json={"status": "success", "data": {"candles": response}}))
            send = Mock(return_value=reply)
            collector = UpstoxAnalyticsCollector(policy, check_grant=Mock(), token="fictional",
                                                 transport=httpx.MockTransport(send))
            with self.subTest(reason=reason), self.assertRaisesRegex(ValidationError, reason):
                collector.check_daily_delivery("BSE", "INE100A01010", date(2026, 2, 10))
            send.assert_called_once()

    def test_broker_neutral_candles_share_economics_not_evidence(self):
        bar = ["2026-02-10T09:15:00+05:30", 100, 105, 98, 102, 50]
        proof = {"revision": 1, "published_at": "2026-02-10T09:20:00+05:30",
                 "received_at": "2026-02-10T09:20:01+05:30"}
        isin = "INE100A01010"
        query = dict(code="A", venue="NSE", isin=isin, start_date="2026-02-10", end_date="2026-02-10",
                     interval="5m")
        upstox = Mock(return_value={"status": "success", "data": {"candles": [bar]}})
        angel = Mock(return_value={"status": True, "errorcode": "", "data": [bar]})
        evidence = {market_evidence_key("candle:5m", f"NSE_EQ|{isin}", bar): proof}
        with patch("socket.socket.connect", side_effect=AssertionError("offline only")):
            rows = HistoricalCandleCollector(
                _historical_policy(expires_at=None), broker="upstox", send=upstox,
                check_grant=Mock(), evidence=evidence,
            ).fetch_candles(f"NSE_EQ|{isin}", **query)
            upstox.assert_called_once_with(
                "GET", f"/v3/historical-candle/NSE_EQ%7C{isin}/minutes/5/2026-02-10/2026-02-10", None,
            )
            policy = _historical_policy(source_id="angel-one", authorization_id="angel-test", expires_at=None)
            collector = HistoricalCandleCollector(
                policy, broker="angel-one", send=angel, check_grant=Mock(), evidence=evidence,
            )
            with self.assertRaisesRegex(ValidationError, "missing independent"):
                collector.fetch_candles("1234", **query)
            evidence[market_evidence_key("candle:5m", f"NSE:{isin}:1234", bar, broker="angel-one")] = proof
            result = collector.fetch_candles("1234", **query)
        angel.assert_called_with("POST", "/rest/secure/angelbroking/historical/v1/getCandleData", {
            "exchange": "NSE", "symboltoken": "1234", "interval": "FIVE_MINUTE",
            "fromdate": "2026-02-10 00:00", "todate": "2026-02-10 23:59",
        })
        self.assertEqual(result, [{**rows[0], "source": "angel-one"}])
        with self.assertRaisesRegex(ValidationError, "missing independent"):
            collector.fetch_candles("1234", **{**query, "venue": "BSE"})

    def test_angel_windowing_and_fail_closed_dispatch(self):
        policy = _historical_policy(source_id="angel-one", authorization_id="angel-test", expires_at=None)
        send = Mock(return_value={"status": True, "data": []})
        grant = Mock()
        collector = HistoricalCandleCollector(policy, broker="angel-one", send=send, check_grant=grant, evidence={})
        query = dict(code="B", venue="BSE", isin="INE100A01010", start_date="2026-01-01", end_date="2026-01-31")
        with self.assertRaises(ValidationError):
            collector.fetch_candles("BSE_EQ|INE100A01010", **query)
        with self.assertRaises(ValidationError):
            collector.fetch_candles("1234", interval="2h", **query)
        with self.assertRaises(ValidationError):
            HistoricalCandleCollector(policy, broker="unknown", send=send, check_grant=grant, evidence={})
        with self.assertRaisesRegex(ValidationError, "dedicated"):
            HistoricalCandleCollector(_historical_policy(expires_at=None), broker="angel-one",
                                      send=send, check_grant=grant, evidence={})
        send.assert_not_called()
        grant.side_effect = [None, ValidationError("revoked")]
        with self.assertRaisesRegex(ValidationError, "revoked"):
            collector.fetch_candles("1234", interval="1m", **query)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[2]["todate"], "2026-01-30 23:59")
        grant.side_effect = None
        with TemporaryDirectory() as tmp:
            collector.fetch_candles("1234", interval="1m", staging_dir=Path(tmp), **query)
            self.assertEqual(send.call_args.args[2]["fromdate"], "2026-01-31 00:00")
            self.assertEqual(len(list(Path(tmp).glob("*.json"))), 2)
            send.reset_mock()
            collector.fetch_candles("1234", interval="1m", staging_dir=Path(tmp), **query)
            send.assert_not_called()
            collector.fetch_candles("1235", interval="1m", staging_dir=Path(tmp), **query)
            self.assertEqual(send.call_count, 2)
        send.return_value = {"status": False, "errorcode": "AG8001", "data": []}
        with self.assertRaisesRegex(ValidationError, "Angel"):
            collector.fetch_candles("1234", **query)

    def test_v3_quotes_only_accept_dated_official_opens_and_not_ltp_or_previous_session(self):
        day = "2026-02-10"
        now = session_cutoff_ist(day, "09:20")
        key = "NSE_EQ|INE100A01010"
        listings = [{"instrument_key": key, "isin": "INE100A01010", "venue": "NSE", "code": "A",
                     "valid_from": date(2026, 1, 1), "valid_until": None}]
        evidence = {}
        capture = opening_capture(evidence, day, [("NSE_EQ:ALPHA", key, 252, 40)])
        calls = []

        def handler(request):
            calls.append(request)
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.path, "/v3/market-quote/ohlc")
            self.assertEqual(dict(request.url.params), {"instrument_key": key, "interval": "1d"})
            return httpx.Response(200, json=capture)

        collector = UpstoxAnalyticsCollector(
            _historical_policy(), token="fixture", check_grant=Mock(return_value=None), clock=lambda: now,
            transport=httpx.MockTransport(handler), evidence=evidence,
        )
        with self.assertRaisesRegex(ValidationError, "current only"):
            collector.fetch_openings(["2026-02-09"], listings)
        self.assertEqual(calls, [])
        row, = collector.fetch_openings([day], listings)
        self.assertEqual((row["price"], row["capacity"], row["venue"]), ("252", 40, "NSE"))
        self.assertEqual(row["available_from"], session_cutoff_ist(day, "09:16"))
        proof, = evidence.values()
        proof["opening_basis"] = "first_trade"
        with self.assertRaisesRegex(ValidationError, "unknown opening"):
            collector.fetch_openings([day], listings)
        raw = capture["data"]["NSE_EQ:ALPHA"]
        raw["live_ohlc"]["ts"] -= 86_400_000
        with self.assertRaisesRegex(ValidationError, "another session"):
            collector.fetch_openings([day], listings)
        del raw["live_ohlc"]
        with self.assertRaisesRegex(ValidationError, "without live OHLC"):
            collector.fetch_openings([day], listings)

    def test_split_requires_independent_direction_and_applies_to_both_venues_once(self):
        isin = "INE100A01010"
        listings = [{"isin": isin, "code": "A", "venue": venue} for venue in ("BSE", "NSE")]
        action = {"name": "Split", "expiry_date": "10 Feb 2026", "ratio": "2:1",
                  "event_details": [{"name": "Announcement date", "value": "02 Feb 2026"}]}
        proof = {"published_at": "2026-02-02T04:00Z", "received_at": "2026-02-02T04:01Z",
                 "effective_at": "2026-02-10T09:15+05:30", "action_id": "split-1", "revision": 1}
        requests = []

        def handler(request):
            requests.append((request.method, request.url.path))
            return httpx.Response(200, json={"status": "success", "data": [action]})

        collector = UpstoxAnalyticsCollector(
            _historical_policy(expires_at=None), token="fixture", check_grant=Mock(return_value=None),
            transport=httpx.MockTransport(handler), evidence={market_evidence_key("split", isin, action): proof},
        )
        with self.assertRaisesRegex(ValidationError, "unresolved split"):
            collector.fetch_corporate_actions(listings)
        proof["ratio_basis"] = "new:old"
        rows = collector.fetch_corporate_actions(listings)
        self.assertEqual(requests, [("GET", "/v2/fundamentals/INE100A01010/corporate-actions")] * 2)
        self.assertEqual([(r["venue"], r["source"], r["factor"]) for r in rows],
                         [("BSE", "split-1", 2), ("NSE", "split-1", 2)])
        action["name"] = "Bonus"
        with self.assertRaisesRegex(ValidationError, "unsupported corporate action"):
            collector.fetch_corporate_actions(listings)

    def test_hourly_v3_paths_short_quarter_and_rejected_response_not_cached(self):
        paths = []
        replies = [
            httpx.Response(200, json={"status": "success", "data": {"candles": []}}),
            httpx.Response(429),
            httpx.Response(200, json={"status": "success", "data": {"candles": [["2026-05-02T09:15:00+05:30",
                                                                              30, 31, 29, 30, 10, 0]]}}),
            httpx.Response(200, json={"status": "success", "data": {"candles": []}}),
        ]

        def handler(request):
            self.assertEqual(request.method, "GET")
            paths.append(request.url.raw_path)
            return replies.pop(0)

        collector = UpstoxAnalyticsCollector(
            _historical_policy(expires_at=None), token="fixture", check_grant=Mock(return_value=None),
            transport=httpx.MockTransport(handler),
        )
        with TemporaryDirectory() as tmp:
            def collect():
                return collector.fetch_candles(
                    "NSE_EQ|INE100A01010", code="A", venue="NSE", isin="INE100A01010",
                    start_date="2026-02-01", end_date="2026-05-01", interval="2h", staging_dir=Path(tmp),
                )

            with self.assertRaisesRegex(ValidationError, "429"):
                collect()
            with self.assertRaisesRegex(ValidationError, "outside requested window"):
                collect()
            self.assertEqual(collect(), [])
            self.assertEqual(paths, [
                b"/v3/historical-candle/NSE_EQ%7CINE100A01010/hours/2/2026-04-30/2026-02-01",
                *[b"/v3/historical-candle/NSE_EQ%7CINE100A01010/hours/2/2026-05-01/2026-05-01"] * 3,
            ])
            staged = next(Path(tmp).glob("*.json"))
            staged.write_text('{"payload": {}, "checksum": "wrong"}')
            with self.assertRaisesRegex(ValidationError, "checksum"):
                collect()

    def test_rate_limiter_enforces_per_second_per_minute_and_per_30_min_ceilings(self) -> None:
        clock = _FakeClock()
        limiter = RateLimiter(
            per_second=3,
            per_minute=5,
            per_30_minutes=7,
            clock=clock,
            sleep=clock.sleep,
        )
        # First 3 calls fit within 1s without sleeping
        for _ in range(3):
            self.assertEqual(limiter.acquire(), 0.0)
        # 4th call hits the 3/s ceiling and sleeps 1.0s
        waited_4 = limiter.acquire()
        self.assertAlmostEqual(waited_4, 1.0)
        # 5th call fits in the next second
        self.assertEqual(limiter.acquire(), 0.0)
        # 6th call hits the 5/min ceiling (5 calls since t=1000.0, currently t=1001.0 -> sleeps 59.0s)
        waited_6 = limiter.acquire()
        self.assertAlmostEqual(waited_6, 59.0)
        # 7th call fits at t=1060.0
        self.assertEqual(limiter.acquire(), 0.0)
        # 8th call hits the 7/30min ceiling (7 calls since t=1000.0, currently t=1060.0 -> sleeps 1740.0s)
        waited_8 = limiter.acquire()
        self.assertAlmostEqual(waited_8, 1740.0)
        self.assertEqual(limiter.total_calls, 8)

        # Also verify non-advancing sleep spy still progresses deterministically without hanging
        spy_sleeps: list[float] = []
        static_limiter = RateLimiter(
            per_second=2,
            per_minute=10,
            per_30_minutes=20,
            clock=lambda: 0.0,
            sleep=spy_sleeps.append,
        )
        static_limiter.acquire()
        static_limiter.acquire()
        static_limiter.acquire()
        self.assertEqual(len(spy_sleeps), 1)
        self.assertAlmostEqual(spy_sleeps[0], 1.0)

        standard_clock = _FakeClock(0)
        default_limiter = RateLimiter(clock=standard_clock, sleep=standard_clock.sleep)
        sent = []
        for _ in range(2001):
            default_limiter.acquire()
            sent.append(standard_clock())
        self.assertEqual((sent[49], sent[50], sent[500], sent[2000]), (0, 1, 60, 1800))

    def test_split_candle_windows_enforces_upstox_interval_limits(self) -> None:
        for interval in ("1m", "5m", "15m"):
            wins = split_candle_windows(date(2026, 1, 1), date(2026, 3, 15), interval)
            self.assertEqual(wins[0][0], date(2026, 1, 1))
            self.assertEqual(wins[-1][1], date(2026, 3, 15))
            for idx, (w_start, w_end) in enumerate(wins):
                self.assertLessEqual((w_end - w_start).days + 1, 30)
                if idx > 0:
                    self.assertEqual(w_start, wins[idx - 1][1] + timedelta(days=1))

        for interval in ("30m", "60m"):
            wins_90 = split_candle_windows(date(2026, 1, 1), date(2026, 8, 1), interval)
            self.assertGreater(len(wins_90), 2)
            for w_start, w_end in wins_90:
                self.assertLessEqual((w_end - w_start).days + 1, 90)

        wins_daily = split_candle_windows(date(2005, 1, 1), date(2026, 1, 1), "1d")
        self.assertEqual(len(wins_daily), 3)
        for w_start, w_end in wins_daily:
            self.assertLessEqual((w_end - w_start).days + 1, 3650)

        with self.assertRaises(ValidationError):
            split_candle_windows(date(2026, 2, 1), date(2026, 1, 1), "1d")
        self.assertEqual(split_candle_windows("2026-02-01", "2026-03-01", "15m"), (
            (date(2026, 2, 1), date(2026, 2, 28)), (date(2026, 3, 1), date(2026, 3, 1)),
        ))
        self.assertEqual(split_candle_windows("2026-02-01", "2026-05-01", "2h")[0][1], date(2026, 4, 30))
        for interval in ("6h", "301m", "0m", "2d"):
            with self.assertRaises(ValidationError):
                split_candle_windows("2026-01-01", "2026-01-05", interval)
        with self.assertRaisesRegex(ValidationError, "availability"):
            split_candle_windows("2021-12-31", "2022-01-01", "5m")

    def test_prohibited_feeds_expired_licences_and_order_paths_fail_before_network_or_token_read(self) -> None:
        now_utc = datetime(2026, 2, 10, 2, 0, tzinfo=UTC)
        with TemporaryDirectory() as tmp:
            secret_file = Path(tmp) / "analytics.token"
            secret_file.write_text("SUPER-SECRET-READONLY-TOKEN-999", encoding="utf-8")

            def forbid_network(request: httpx.Request) -> httpx.Response:
                raise AssertionError(f"Unexpected HTTP call: {request.method} {request.url}")

            transport = httpx.MockTransport(forbid_network)

            with patch.object(Path, "read_text", side_effect=AssertionError("Token file must not be read")):
                # 1. FYERS / Zerodha feed marked virtual_trading_prohibited
                fyers = _historical_policy(
                    source_id="fyers-feed",
                    authorization_id="auth-fyers",
                    prohibited_uses=("virtual_trading_prohibited",),
                )
                with self.assertRaisesRegex(ValidationError, "virtual_trading_prohibited"):
                    UpstoxAnalyticsCollector(fyers, token_path=secret_file, transport=transport, at=now_utc)

                # 2. Missing "paper" permission
                no_paper = _historical_policy(permitted_uses=("replay",))
                with self.assertRaisesRegex(ValidationError, "Missing permission: paper"):
                    UpstoxAnalyticsCollector(no_paper, token_path=secret_file, transport=transport, at=now_utc)

                # 3. Expired licence
                expired = _historical_policy(expires_at=now_utc)
                with self.assertRaisesRegex(ValidationError, "expired"):
                    UpstoxAnalyticsCollector(expired, token_path=secret_file, transport=transport, at=now_utc)

                # 4. Order/portfolio credential scopes
                valid_policy = _historical_policy()
                for bad_scope in ("orders", "place_order", "portfolio_write", "trading"):
                    with self.assertRaisesRegex(ValidationError, "Forbidden order/portfolio"):
                        UpstoxAnalyticsCollector(
                            valid_policy,
                            token_path=secret_file,
                            scopes=("read_only_analytics", bad_scope),
                            transport=transport,
                            at=now_utc,
                        )

                # 5. Order/portfolio URLs or non-GET methods on a valid collector
                with self.assertRaisesRegex(ValidationError, "grant check"):
                    UpstoxAnalyticsCollector(valid_policy, token_path=secret_file, transport=transport, at=now_utc)
                collector = UpstoxAnalyticsCollector(
                    valid_policy,
                    check_grant=Mock(side_effect=ValidationError("grant revoked")),
                    token_path=secret_file,
                    transport=transport,
                    clock=lambda: now_utc,
                    at=now_utc,
                )
                self.assertNotIn("SUPER-SECRET", repr(collector))
                with self.assertRaisesRegex(ValidationError, "grant revoked"):
                    collector.fetch_instruments()
                for method, bad_path in (
                    ("POST", "/v2/order/place"),
                    ("GET", "/v2/order/retrieve-all"),
                    ("GET", "/v2/portfolio/long-term-holdings"),
                    ("DELETE", "/v2/historical-candle/NSE_EQ|INE001A01036/1d/2026-01-10/2026-01-01"),
                ):
                    with self.assertRaises(ValidationError):
                        collector.request_json(method, bad_path)

                # 6. JSON token file embedding an order scope is rejected before any HTTP call
                bad_token_file = Path(tmp) / "order_scoped.json"
                bad_token_file.write_text(
                    json.dumps({"access_token": "SECRET-ORDER-TOK", "scopes": ["read_only_analytics", "orders"]}),
                    encoding="utf-8",
                )

            order_tok_collector = UpstoxAnalyticsCollector(
                valid_policy,
                check_grant=Mock(return_value=None),
                token_path=bad_token_file,
                transport=transport,
                clock=lambda: now_utc,
                at=now_utc,
            )
            with self.assertRaisesRegex(ValidationError, "Forbidden order/portfolio"):
                order_tok_collector.request_json("GET", "/v3/market-quote/ohlc")

    def test_multi_window_collection_resume_idempotency_cutoff_splits_and_quarantine(self) -> None:
        # 24 weekday sessions across > 30 calendar days:
        # sessions[0..21] = 22 prior sessions before decision session sessions[22], next = sessions[23].
        sessions = _make_weekdays(date(2026, 1, 1), 24)
        decision_session = sessions[22]
        prev_session = sessions[21]
        split_session = sessions[10]
        gap_session = sessions[15]

        fetch_clock = datetime.combine(decision_session, clock_time(8, 15), tzinfo=IST).astimezone(UTC)
        policy = replace(_historical_policy(batch_id="upstox-q1-batch"), permitted_destinations=("local",))

        instruments_nse = [
            {
                "segment": "NSE_EQ",
                "isin": "INE100A01010",
                "code": "INE100A01010",
                "trading_symbol": "ALPHA",
                "name": "Alpha Aviation Ltd",
                "industry": "Airlines",
                "instrument_key": "NSE_EQ|INE100A01010",
                "series": "EQ",
                "cost_inr": 15,
                "liquidity": 250_000,
                "valid_from": "2020-01-01",
                "published_at": "2026-01-01T02:00:00Z",
            },
            {
                "segment": "NSE_EQ",
                "isin": "INE200B01020",
                "code": "INE200B01020",
                "trading_symbol": "BETA",
                "name": "Beta Logistics Ltd",
                "industry": "Airlines",
                "instrument_key": "NSE_EQ|INE200B01020",
                "series": "EQ",
                "cost_inr": 18,
                "liquidity": 180_000,
                "valid_from": "2020-01-01",
                "published_at": "2026-01-01T02:00:00Z",
            },
        ]
        instruments_bse = [
            {
                "segment": "BSE_EQ",
                "isin": "INE200B01020",
                "code": "INE200B01020",
                "trading_symbol": "BETA",
                "name": "Beta Logistics Ltd",
                "industry": "Airlines",
                "instrument_key": "BSE_EQ|INE200B01020",
                "series": "A",
                "cost_inr": 18,
                "liquidity": 220_000,
                "valid_from": "2020-01-01",
                "published_at": "2026-01-01T02:00:00Z",
            },
        ]

        def build_candles(inst_key: str, interval: str, w_start: date, w_end: date) -> list:
            rows = []
            for idx, day in enumerate(sessions):
                if not (w_start <= day <= w_end):
                    continue
                # Deliberately omit one daily bar on NSE for BETA to test gap quarantine,
                # while keeping BSE for BETA complete!
                if inst_key == "NSE_EQ|INE200B01020" and interval == "1d" and day == gap_session:
                    continue
                # ALPHA undergoes a 2:1 split effective at split_session 09:00 IST:
                # Pre-split price rises steadily around 500+, post-split halves cleanly so split-adjusted
                # open-to-open return on split_session is positive rather than a fake -50% crash!
                if "INE100A01010" in inst_key:
                    adj_open = Decimal("250") + Decimal(idx * 2)
                    raw_open = adj_open * 2 if day < split_session else adj_open
                else:
                    raw_open = Decimal("300") + Decimal(idx * 2)
                ts_ist = datetime.combine(day, clock_time(9, 15), tzinfo=IST)
                rows.append([
                    ts_ist.isoformat(),
                    str(raw_open),
                    str(raw_open + Decimal("5")),
                    str(raw_open - Decimal("3")),
                    str(raw_open + Decimal("2")),
                    120_000 + idx * 100,
                    0,
                ])
            return rows

        requested_urls: list[str] = []
        fail_state = {"drop_second_15m_window_once": True}
        evidence = {}
        master = {
            "NSE": instrument_file(instruments_nse, evidence),
            "BSE": instrument_file(instruments_bse, evidence),
        }
        captures = {
            day.isoformat(): opening_capture(evidence, day.isoformat(), [
                ("NSE_EQ:ALPHA", "NSE_EQ|INE100A01010", 296, 500),
                ("BSE_EQ:BETA", "BSE_EQ|INE200B01020", 348, 400),
            ]) for day in (decision_session, sessions[23])
        }
        effects = (
            (split_session, "split-alpha-2for1", 2, "09:00", "08:15"),
            (decision_session, "split-alpha-late", 3, "09:05", "09:05"),
        )
        actions = []
        for day, action_id, factor, effective, published in effects:
            raw = {"name": "Split", "expiry_date": day.strftime("%d %b %Y"), "ratio": f"1:{factor}",
                   "amount": None, "event_details": [{"name": "Record date", "value": day.strftime("%d %b %Y")}]}
            actions.append(raw)
            publication = session_cutoff_ist(day.isoformat(), published)
            evidence[market_evidence_key("split", "INE100A01010", raw)] = {
                "action_id": action_id, "revision": 1, "ratio_basis": "old:new",
                "effective_at": session_cutoff_ist(day.isoformat(), effective),
                "published_at": publication, "received_at": publication,
            }
        for items in master.values():
            for item in items:
                key = item["instrument_key"]
                for interval in ("1d", "15m"):
                    candle_evidence(evidence, key, interval, build_candles(key, interval, sessions[0], sessions[-1]))

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.method, "GET")
            url_str = str(request.url)
            self.assertNotIn("/order", url_str.lower())
            self.assertNotIn("/portfolio", url_str.lower())
            requested_urls.append(url_str)

            path = request.url.path
            if request.url.host == "assets.upstox.com":
                self.assertNotIn("authorization", request.headers)
                venue = path.split("/")[-1].split(".")[0]
                self.assertEqual(path, f"/market-quote/instruments/exchange/{venue}.json.gz")
                rows = [*master[venue], {"segment": "NSE_FO", "instrument_type": "FUT"}]
                return httpx.Response(200, content=gzip.compress(json.dumps(rows).encode()))
            self.assertEqual(request.url.host, "api.upstox.com")
            self.assertIn("authorization", request.headers)
            if path.startswith("/v3/historical-candle/"):
                _, _, _, inst_key, unit, count, to_s, from_s = path.split("/")
                interval = {("days", "1"): "1d", ("minutes", "15"): "15m"}[unit, count]
                self.assertIn(b"%7C", request.url.raw_path)
                w_start = date.fromisoformat(from_s)
                w_end = date.fromisoformat(to_s)
                if interval == "15m":
                    self.assertLessEqual((w_end - w_start).days + 1, 30)
                    if fail_state["drop_second_15m_window_once"] and w_start > sessions[0]:
                        fail_state["drop_second_15m_window_once"] = False
                        raise httpx.ConnectError("Simulated mid-batch disconnect", request=request)
                candles = build_candles(inst_key, interval, w_start, w_end)
                return httpx.Response(200, json={"status": "success", "data": {"candles": candles}})

            if path == "/v2/fundamentals/INE100A01010/corporate-actions":
                return httpx.Response(200, json={"status": "success", "data": actions})
            if path == "/v2/fundamentals/INE200B01020/corporate-actions":
                return httpx.Response(200, json={"status": "success", "data": []})

            return httpx.Response(404, json={"status": "error"})

        fake_clock = _FakeClock()
        limiter = RateLimiter(per_second=4, per_minute=50, per_30_minutes=200, clock=fake_clock, sleep=fake_clock.sleep)

        def new_collector():
            return UpstoxAnalyticsCollector(
                policy, check_grant=Mock(return_value=None), token="readonly-analytics-token",
                evidence=evidence, declared_delay=timedelta(minutes=5), rate_limiter=limiter,
                transport=httpx.MockTransport(handler), clock=lambda: fetch_clock, at=fetch_clock,
            )

        with TemporaryDirectory() as tmp:
            resumed_dir = Path(tmp) / "resumed_batch"
            clean_dir = Path(tmp) / "clean_batch"

            # Attempt 1 interrupts mid-batch during the second 15m window; active manifest must not exist yet
            with self.assertRaises(ConnectionError):
                new_collector().collect_batch(
                    resumed_dir,
                    start_date=sessions[0],
                    end_date=sessions[-1],
                    sessions=sessions,
                    intervals=("1d", "15m"),
                    opening_sessions=(decision_session, sessions[23]),
                    opening_captures=captures,
                    received_at=fetch_clock,
                )
            self.assertFalse((resumed_dir / "manifest.json").exists())
            completed_windows = [url for url in requested_urls if "historical-candle" in url][:-1]
            self.assertTrue(completed_windows)
            unrelated = resumed_dir / ".staging" / "other-batch.json"
            unrelated.write_text("{}")

            # Attempt 2 resumes and completes cleanly
            collector = new_collector()
            manifest_resumed = collector.collect_batch(
                resumed_dir,
                start_date=sessions[0],
                end_date=sessions[-1],
                sessions=sessions,
                intervals=("1d", "15m"),
                opening_sessions=(decision_session, sessions[23]),
                opening_captures=captures,
                received_at=fetch_clock,
            )
            self.assertTrue(all(requested_urls.count(url) == 1 for url in completed_windows))
            self.assertEqual(list(unrelated.parent.iterdir()), [unrelated])
            self.assertEqual(sum("/INE200B01020/corporate-actions" in url for url in requested_urls), 1)
            for fname in PARQUET_FILES:
                self.assertTrue((resumed_dir / fname).exists())

            # Re-running full collection over resumed_dir AND a fresh clean_dir yields identical content hashes
            manifest_rerun = collector.collect_batch(
                resumed_dir,
                start_date=sessions[0],
                end_date=sessions[-1],
                sessions=sessions,
                intervals=("1d", "15m"),
                opening_sessions=(decision_session, sessions[23]),
                opening_captures=captures,
                received_at=fetch_clock + timedelta(minutes=2),
            )
            manifest_clean = collector.collect_batch(
                clean_dir,
                start_date=sessions[0],
                end_date=sessions[-1],
                sessions=sessions,
                intervals=("1d", "15m"),
                opening_sessions=(decision_session, sessions[23]),
                opening_captures=captures,
                received_at=fetch_clock,
            )
            self.assertEqual(manifest_resumed["content_hash"], manifest_rerun["content_hash"])
            self.assertEqual(manifest_resumed["content_hash"], manifest_clean["content_hash"])
            self.assertGreater(len(fake_clock.sleeps), 0)
            self.assertEqual(limiter.total_calls, len(requested_urls))

            # Verify zero duplicate (code, venue, interval, session, revision) rows in bars.parquet
            con = duckdb.connect(":memory:")
            dup_count = con.execute(
                """
                SELECT count(*) FROM (
                    SELECT code, venue, interval, session, candle_at, revision, count(*) AS c
                    FROM read_parquet(?)
                    GROUP BY ALL
                    HAVING count(*) > 1
                )
                """,
                [str(resumed_dir / "bars.parquet")],
            ).fetchone()[0]
            self.assertEqual(dup_count, 0)
            con.close()

            # Verify malformed upstream response leaves committed Parquet snapshot untouched
            prior_bytes = (resumed_dir / "bars.parquet").read_bytes()
            bad_collector = UpstoxAnalyticsCollector(
                policy,
                check_grant=Mock(return_value=None),
                token="readonly-analytics-token",
                transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"{truncated-json")),
                clock=lambda: fetch_clock,
                at=fetch_clock,
            )
            with self.assertRaises(ValidationError):
                bad_collector.collect_batch(
                    resumed_dir,
                    start_date=sessions[0],
                    end_date=sessions[-1],
                    sessions=sessions,
                )
            self.assertEqual((resumed_dir / "bars.parquet").read_bytes(), prior_bytes)

            # Verify HistoricalMarket + read_snapshot cutoff (< 09:00 IST), split restatement, and gap quarantine
            cutoff_t = session_cutoff_ist(decision_session.isoformat(), "09:00")
            early_fact_time = cutoff_t - timedelta(hours=1)
            late_fact_time = cutoff_t + timedelta(minutes=5)
            company_facts = (
                Fact("Alpha Aviation Ltd", "F-ALPHA", 1, "filing", "Quarterly passenger yield expanded.", "NSE",
                     early_fact_time, early_fact_time, early_fact_time),
                Fact("Alpha Aviation Ltd", "F-ALPHA", 2, "filing", "Post-cutoff 09:05 IST amendment.", "NSE",
                     late_fact_time, late_fact_time, late_fact_time),
                Fact("Beta Logistics Ltd", "F-BETA", 1, "filing", "Cargo tonnage grew steadily.", "BSE",
                     early_fact_time, early_fact_time, early_fact_time),
            )
            port = HistoricalMarket(resumed_dir, facts=company_facts)
            self.assertEqual(port.source.permitted_destinations, ("local",))
            request = ResearchRunRequest(
                version="r2p.v1",
                experiment_id="exp-hist",
                book_id="book-hist",
                run_id="run-hist-1",
                market="BOTH",
                session=decision_session.isoformat(),
                horizon="next_session",
                batch_id=policy.batch_id,
                policy_version="fictional-long-only-v1",
            )
            snapshot = read_snapshot(request, port, at=cutoff_t, allow_historical=True)
            self.assertTrue(snapshot.readiness.historical_ready)

            by_listing = {(s.code, s.venue): s for s in snapshot.series}
            # 1) ALPHA on NSE: 22 bars < 09:00 IST (sessions[0..21]; sessions[22..23] strictly excluded!)
            alpha_series = by_listing[("INE100A01010", "NSE")]
            self.assertEqual(len(alpha_series.raw), 22)
            self.assertEqual(alpha_series.raw[-1].session, prev_session)
            self.assertFalse(alpha_series.issues)
            self.assertEqual(len(alpha_series.splits), 1)
            self.assertEqual(alpha_series.splits[0].factor, 2)
            # Pre-split raw open was 500, split-adjusted open is 250!
            self.assertEqual(alpha_series.raw[0].opening, Decimal("500"))
            self.assertEqual(alpha_series.adjusted_opens[0], Decimal("250"))
            basis = alpha_series.restate_holding(
                HoldingBasis(10, Decimal("5000")),
                datetime.combine(sessions[0], clock_time(10, 0), tzinfo=IST),
            )
            self.assertEqual((basis.shares, basis.total_inr), (20, Decimal("5000")))

            # 2) BETA on NSE has a missing bar on gap_session -> quarantined with "unexplained gap",
            # while BETA on BSE is complete and selected as BETA's chosen venue!
            beta_nse = by_listing[("INE200B01020", "NSE")]
            self.assertEqual(len(beta_nse.issues), 1)
            self.assertEqual(beta_nse.issues[0].session, gap_session)
            self.assertIn("unexplained gap", beta_nse.issues[0].reason)
            self.assertTrue(any("unexplained gap" in exc for exc in snapshot.manifest.exceptions))

            ranked_by_code = {r.candidate.security.code: r for r in snapshot.screen.ranked}
            self.assertIn("INE100A01010", ranked_by_code)
            self.assertIn("INE200B01020", ranked_by_code)
            self.assertEqual(ranked_by_code["INE200B01020"].candidate.chosen_venue, "BSE")
            # Post-cutoff 09:05 IST revision 2 of F-ALPHA must NOT leak into candidate evidence
            alpha_revs = {f.revision for f in ranked_by_code["INE100A01010"].candidate.evidence}
            self.assertEqual(alpha_revs, {1})

            # 3) Verify opening_quotes(session), declared_delay gating (09:16 + 5m = 09:21 IST), and review_decision()
            day_openings = port.opening_quotes(decision_session)
            self.assertEqual(day_openings[("INE100A01010", "NSE")].price, Decimal("296"))
            self.assertEqual(
                port.opening_quotes(decision_session, as_of=cutoff_t),
                {},  # Not yet revealed at 09:00 IST!
            )
            decision = finalize_market(snapshot.screen)
            before_delay = session_cutoff_ist(sessions[23].isoformat(), "09:20")
            self.assertEqual(
                review_decision(decision, port.all_opening_quotes(as_of=before_delay), before_delay).scored,
                0,
            )
            review_at = session_cutoff_ist(sessions[23].isoformat(), "09:22")
            review = review_decision(decision, port.all_opening_quotes(as_of=review_at), review_at)
            self.assertEqual(review.scored, 2)

            # 4) Verify Parquet checksum verification fails closed if a batch file is truncated/corrupted
            (clean_dir / "bars.parquet").write_bytes(b"corrupted-parquet")
            with self.assertRaisesRegex(ValidationError, "checksum"):
                HistoricalMarket(clean_dir).read(decision_session.isoformat())


class Task25HistoricalCandleSelectionTests(unittest.TestCase):
    def test_explicit_angel_first_and_upstox_selection_mapping_cursors_and_switch_overlap(self):
        from pydantic import ValidationError as SchemaError
        from agentic_trading_lab.historical_market import (
            CandleSourceSelection,
            CorporateActionBinding,
            DatedInstrumentBinding,
            InstrumentMappingBook,
            collect_selected_candles,
            reconcile_provider_switch,
        )

        isin = "INE100A01010"
        s1, s2, s3 = date(2026, 2, 9), date(2026, 2, 10), date(2026, 2, 11)
        bar1 = ["2026-02-09T09:15:00+05:30", 500, 510, 495, 505, 1200]
        bar2 = ["2026-02-10T09:15:00+05:30", 252, 260, 250, 258, 2400]
        bar3 = ["2026-02-11T09:15:00+05:30", 259, 265, 255, 262, 1900]
        split_action = CorporateActionBinding(action_id="split-2for1-feb10", effective_session=s2, factor=2)

        # 1. Exercise Angel One FIRST with dated symboltoken rotation (3045 -> 13045 on 2026-02-10) + split action.
        angel_policy = _historical_policy(
            source_id="angel-one",
            batch_id="angel-candles-202602",
            authorization_id="auth-angel-2026",
            expires_at=datetime(2027, 1, 1, tzinfo=UTC),
        )
        angel_selection = CandleSourceSelection(
            broker="angel-one",
            source_id="angel-one",
            authorization_id="auth-angel-2026",
            batch_id="angel-candles-202602",
        )
        angel_book = InstrumentMappingBook(
            broker="angel-one",
            bindings=(
                DatedInstrumentBinding(
                    broker="angel-one",
                    code="SBIN",
                    isin=isin,
                    venue="NSE",
                    symbol="SBIN-EQ",
                    provider_key="3045",
                    valid_from=date(2026, 1, 1),
                    valid_until=s2,
                    corporate_actions_status="verified_none",
                ),
                DatedInstrumentBinding(
                    broker="angel-one",
                    code="SBIN",
                    isin=isin,
                    venue="NSE",
                    symbol="SBIN-EQ",
                    provider_key="13045",
                    valid_from=s2,
                    valid_until=None,
                    corporate_actions_status="verified_splits",
                    corporate_actions=(split_action,),
                ),
            ),
        )
        angel_evidence = {
            market_evidence_key("candle:1d", f"NSE:{isin}:3045", bar1, broker="angel-one"): {
                "revision": 1,
                "opening_basis": "official_open",
                "published_at": "2026-02-09T16:00:00+05:30",
                "received_at": "2026-02-09T16:01:00+05:30",
            },
            market_evidence_key("candle:1d", f"NSE:{isin}:13045", bar2, broker="angel-one"): {
                "revision": 1,
                "opening_basis": "official_open",
                "published_at": "2026-02-10T16:00:00+05:30",
                "received_at": "2026-02-10T16:01:00+05:30",
            },
        }
        angel_calls: list[tuple[str, str, dict | None]] = []

        def angel_send(method: str, path: str, body: dict | None) -> dict:
            angel_calls.append((method, path, body))
            assert body is not None
            if body["symboltoken"] == "3045":
                return {"status": True, "errorcode": "", "data": [bar1]}
            # Simulate delivery gap on s3 (only s2 delivered in 2026-02-10..2026-02-11 window)
            return {"status": True, "errorcode": "", "data": [bar2]}

        upstox_guard = Mock(side_effect=AssertionError("Must never auto-fallback to Upstox"))
        now = datetime(2026, 2, 12, 3, 0, tzinfo=UTC)
        with patch("socket.socket.connect", side_effect=AssertionError("offline only")):
            angel_batch = collect_selected_candles(
                angel_selection,
                angel_policy,
                mappings=angel_book,
                send=angel_send,
                check_grant=lambda: None,
                evidence=angel_evidence,
                venue="NSE",
                isin=isin,
                start_date=s1,
                end_date=s3,
                sessions=(s1, s2, s3),
                interval="1d",
                clock=lambda: now,
            )
        upstox_guard.assert_not_called()
        self.assertEqual(len(angel_calls), 2)
        self.assertEqual([c[2]["symboltoken"] for c in angel_calls if c[2]], ["3045", "13045"])
        self.assertEqual([b["session"] for b in angel_batch.bars], [s1, s2])
        self.assertEqual([b["corporate_action_factor"] for b in angel_batch.bars], [None, 2])
        self.assertEqual(angel_batch.missing_sessions, (s3,))
        self.assertEqual(angel_batch.cursor.last_completed_session, s2)
        self.assertEqual(angel_batch.cursor.missing_sessions, (s3,))

        # Transport failure on retry preserves prior Angel cursor untouched and never triggers fallback.
        saved_cursor = angel_batch.cursor
        with self.assertRaisesRegex(ValidationError, "Angel"):
            collect_selected_candles(
                angel_selection,
                angel_policy,
                mappings=angel_book,
                send=lambda *_: {"status": False, "errorcode": "AB1004", "data": []},
                check_grant=lambda: None,
                evidence=angel_evidence,
                venue="NSE",
                isin=isin,
                start_date=s3,
                end_date=s3,
                sessions=(s3,),
                interval="1d",
                prior_cursor=saved_cursor,
                clock=lambda: now,
            )
        self.assertEqual(saved_cursor.last_completed_session, s2)

        # 2. Exercise Upstox SEPARATELY in a distinct batch covering s1..s3, then reconcile overlap!
        upstox_policy = _historical_policy(
            source_id="upstox-analytics",
            batch_id="upstox-candles-202602",
            authorization_id="auth-upstox-2026",
            expires_at=datetime(2027, 1, 1, tzinfo=UTC),
        )
        upstox_selection = CandleSourceSelection(
            broker="upstox",
            source_id="upstox-analytics",
            authorization_id="auth-upstox-2026",
            batch_id="upstox-candles-202602",
        )
        upstox_key = f"NSE_EQ|{isin}"
        upstox_book = InstrumentMappingBook(
            broker="upstox",
            bindings=(
                DatedInstrumentBinding(
                    broker="upstox",
                    code="SBIN",
                    isin=isin,
                    venue="NSE",
                    symbol="SBIN",
                    provider_key=upstox_key,
                    valid_from=date(2026, 1, 1),
                    valid_until=None,
                    corporate_actions_status="verified_splits",
                    corporate_actions=(split_action,),
                ),
            ),
        )
        upstox_evidence = {
            market_evidence_key("candle:1d", upstox_key, row): {
                "revision": 2,
                "opening_basis": "official_open",
                "published_at": f"{day}T17:00:00+05:30",
                "received_at": f"{day}T17:05:00+05:30",
            }
            for day, row in ((s1, bar1 + [0]), (s2, bar2 + [0]), (s3, bar3 + [0]))
        }
        upstox_send = Mock(return_value={
            "status": "success",
            "data": {"candles": [bar1 + [0], bar2 + [0], bar3 + [0]]},
        })
        upstox_batch = collect_selected_candles(
            upstox_selection,
            upstox_policy,
            mappings=upstox_book,
            send=upstox_send,
            check_grant=lambda: None,
            evidence=upstox_evidence,
            venue="NSE",
            isin=isin,
            start_date=s1,
            end_date=s3,
            sessions=(s1, s2, s3),
            interval="1d",
            clock=lambda: now,
        )
        upstox_send.assert_called_once_with(
            "GET", f"/v3/historical-candle/NSE_EQ%7C{isin}/days/1/2026-02-11/2026-02-09", None,
        )
        self.assertNotEqual(angel_batch.cursor, upstox_batch.cursor)
        self.assertEqual(upstox_batch.missing_sessions, ())
        self.assertEqual(upstox_batch.cursor.last_completed_session, s3)

        # Comparable economics on s1 & s2, distinct provenance, s3 gap classified without turning into 0.
        overlap_ok = reconcile_provider_switch(angel_batch, upstox_batch)
        self.assertEqual(overlap_ok.status, "reconciled")
        self.assertTrue(overlap_ok.admitted)
        self.assertEqual(overlap_ok.overlapping_sessions, (s1, s2))
        self.assertEqual(overlap_ok.matched_bars, 2)
        self.assertEqual(overlap_ok.missing_in_primary, (s3,))
        self.assertEqual(overlap_ok.missing_in_alternate, ())
        self.assertEqual(overlap_ok.conflicts, ())
        self.assertEqual(overlap_ok.primary_cursor, angel_batch.cursor)
        self.assertEqual(overlap_ok.alternate_cursor, upstox_batch.cursor)

        # Conflicting overlap (e.g. unadjusted 2x OHLC / 0.5x volume on s2) is quarantined and blocked from admission.
        bad_bar2 = ["2026-02-10T09:15:00+05:30", 504, 520, 500, 516, 1200, 0]
        conflict_evidence = {
            **upstox_evidence,
            market_evidence_key("candle:1d", upstox_key, bad_bar2): upstox_evidence[
                market_evidence_key("candle:1d", upstox_key, bar2 + [0])
            ],
        }
        conflicted_upstox = collect_selected_candles(
            upstox_selection,
            upstox_policy,
            mappings=upstox_book,
            send=lambda *_: {"status": "success", "data": {"candles": [bar1 + [0], bad_bar2, bar3 + [0]]}},
            check_grant=lambda: None,
            evidence=conflict_evidence,
            venue="NSE",
            isin=isin,
            start_date=s1,
            end_date=s3,
            sessions=(s1, s2, s3),
            interval="1d",
            clock=lambda: now,
        )
        conflict_report = reconcile_provider_switch(angel_batch, conflicted_upstox)
        self.assertEqual(conflict_report.status, "quarantined_conflict")
        self.assertFalse(conflict_report.admitted)
        self.assertEqual(len(conflict_report.conflicts), 1)
        self.assertIn("close", conflict_report.conflicts[0]["fields"])

        # Disjoint windows (zero overlap) remain unverified and blocked from automatic join.
        disjoint_upstox = collect_selected_candles(
            upstox_selection,
            upstox_policy,
            mappings=upstox_book,
            send=lambda *_: {"status": "success", "data": {"candles": [bar3 + [0]]}},
            check_grant=lambda: None,
            evidence=upstox_evidence,
            venue="NSE",
            isin=isin,
            start_date=s3,
            end_date=s3,
            sessions=(s3,),
            interval="1d",
            clock=lambda: now,
        )
        no_overlap = reconcile_provider_switch(angel_batch, disjoint_upstox)
        self.assertEqual(no_overlap.status, "unverified_no_overlap")
        self.assertFalse(no_overlap.admitted)

        # 3. Reject mismatched grants, cross-broker cursors, ambiguous mappings, missing action data, & symbol-only joins.
        never_send = Mock(side_effect=AssertionError("Must fail before transport"))
        with self.assertRaises(ValidationError):
            collect_selected_candles(
                angel_selection,
                upstox_policy,
                mappings=angel_book,
                send=never_send,
                check_grant=lambda: None,
                evidence={},
                venue="NSE",
                isin=isin,
                start_date=s1,
                end_date=s1,
                sessions=(s1,),
                clock=lambda: now,
            )
        with self.assertRaises(ValidationError):
            collect_selected_candles(
                angel_selection,
                angel_policy,
                mappings=angel_book,
                send=never_send,
                check_grant=lambda: None,
                evidence={},
                venue="NSE",
                isin=isin,
                start_date=s1,
                end_date=s1,
                sessions=(s1,),
                prior_cursor=upstox_batch.cursor,
                clock=lambda: now,
            )
        # Missing corporate action list when status='verified_splits'
        with self.assertRaises((SchemaError, ValidationError)):
            DatedInstrumentBinding(
                broker="angel-one",
                code="SBIN",
                isin=isin,
                venue="NSE",
                symbol="SBIN-EQ",
                provider_key="3045",
                valid_from=date(2026, 1, 1),
                corporate_actions_status="verified_splits",
                corporate_actions=(),
            )
        # Ambiguous overlapping symboltoken across two ISINs
        with self.assertRaises((SchemaError, ValidationError)):
            InstrumentMappingBook(
                broker="angel-one",
                bindings=(
                    DatedInstrumentBinding(
                        broker="angel-one",
                        code="SBIN",
                        isin=isin,
                        venue="NSE",
                        symbol="SBIN-EQ",
                        provider_key="3045",
                        valid_from=date(2026, 1, 1),
                        corporate_actions_status="verified_none",
                    ),
                    DatedInstrumentBinding(
                        broker="angel-one",
                        code="OTHER",
                        isin="INE200B01020",
                        venue="NSE",
                        symbol="OTHER-EQ",
                        provider_key="3045",
                        valid_from=date(2026, 2, 1),
                        corporate_actions_status="verified_none",
                    ),
                ),
            )
        # Uncovered session date in mapping book
        gap_book = InstrumentMappingBook(
            broker="angel-one",
            bindings=(
                DatedInstrumentBinding(
                    broker="angel-one",
                    code="SBIN",
                    isin=isin,
                    venue="NSE",
                    symbol="SBIN-EQ",
                    provider_key="3045",
                    valid_from=date(2026, 1, 1),
                    valid_until=s2,
                    corporate_actions_status="verified_none",
                ),
            ),
        )
        with self.assertRaisesRegex(ValidationError, "mapping"):
            collect_selected_candles(
                angel_selection,
                angel_policy,
                mappings=gap_book,
                send=never_send,
                check_grant=lambda: None,
                evidence={},
                venue="NSE",
                isin=isin,
                start_date=s1,
                end_date=s2,
                sessions=(s1, s2),
                clock=lambda: now,
            )
        # Reject joining two batches that share symbol/code 'SBIN' but have different ISINs!
        other_isin = "INE999Z01019"
        other_key = f"NSE_EQ|{other_isin}"
        other_book = InstrumentMappingBook(
            broker="upstox",
            bindings=(
                DatedInstrumentBinding(
                    broker="upstox",
                    code="SBIN",
                    isin=other_isin,
                    venue="NSE",
                    symbol="SBIN",
                    provider_key=other_key,
                    valid_from=date(2026, 1, 1),
                    corporate_actions_status="verified_none",
                ),
            ),
        )
        other_batch = collect_selected_candles(
            upstox_selection,
            upstox_policy,
            mappings=other_book,
            send=lambda *_: {"status": "success", "data": {"candles": [bar1 + [0]]}},
            check_grant=lambda: None,
            evidence={
                market_evidence_key("candle:1d", other_key, bar1 + [0]): {
                    "revision": 1,
                    "opening_basis": "official_open",
                    "published_at": "2026-02-09T17:00:00+05:30",
                    "received_at": "2026-02-09T17:05:00+05:30",
                }
            },
            venue="NSE",
            isin=other_isin,
            start_date=s1,
            end_date=s1,
            sessions=(s1,),
            interval="1d",
            clock=lambda: now,
        )
        with self.assertRaisesRegex(ValidationError, "ISIN"):
            reconcile_provider_switch(angel_batch, other_batch)
        never_send.assert_not_called()

    def test_ingest_market_bars_rejects_angel_one_policy_without_upstox_fallback(self):
        angel_policy = _historical_policy(
            source_id="angel-one",
            batch_id="angel-candles-202602",
            authorization_id="auth-angel-2026",
            expires_at=None,
        )
        spec = market_json({
            "source_policy": {**vars(angel_policy), "coverage": angel_policy.coverage.model_dump()},
            "terms_sha256": "a" * 64,
            "start_date": "2026-02-09",
            "end_date": "2026-02-10",
            "sessions": ["2026-02-09", "2026-02-10"],
            "evidence": {"dummy": {"revision": 1}},
        })
        with TemporaryDirectory() as tmp, \
                patch.dict(os.environ, {"RESEARCH_INGEST_URL": "host=/run/r2p-test dbname=unused"}, clear=True), \
                patch("agentic_trading_lab.research_pool.transaction") as tx_mock, \
                patch("agentic_trading_lab.indian_ingestion.require_ingestion_grants", return_value=None), \
                patch("agentic_trading_lab.historical_market.UpstoxAnalyticsCollector",
                      side_effect=AssertionError("Must never instantiate Upstox collector for angel-one")), \
                patch("sys.stdin", StringIO(spec)), \
                patch("sys.stderr", new_callable=StringIO) as err, \
                self.assertRaises(SystemExit) as exit_info:
            tx_mock.return_value.__enter__.return_value = Mock()
            tx_mock.return_value.__exit__.return_value = False
            main(["ingest-market", "bars", "--batch-dir", tmp])
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertEqual(exit_info.exception.code, 2)
        self.assertIn("no broker fallback", err.getvalue())


class Task23MultiSourceIngestionTests(unittest.TestCase):
    def test_bundle_cannot_expand_source_destinations_or_relabel_another_sources_documents(self):
        from agentic_trading_lab.indian_ingestion import SourceIngestionBundle, assemble_ingested_evidence

        cutoff = session_cutoff_ist("2026-02-12", "09:00")
        policy = replace(_historical_policy(permitted_uses=("paper", "external_model")),
                         permitted_destinations=("local",))
        stamp = cutoff - timedelta(minutes=1)
        docs = ExchangeDisclosureCollector(policy, clock=lambda: cutoff).collect_corporate_announcements([
            {"venue": "BSE", "issuer_id": "A", "evidence_id": "notice", "title": "Test filing",
             "body": "Fictional release", "published_at": stamp, "received_at": stamp}
        ])
        destination = "a" * 64
        bundle = SourceIngestionBundle(policy, ("local", destination), documents=docs)

        def assemble(item, target="local"):
            return assemble_ingested_evidence(
                (item,), combined_source_id="joined", combined_batch_id="batch",
                combined_authorization_id="approval", cutoff=cutoff, at=cutoff,
                sessions=(cutoff.date(),), requested_destination=target,
            )

        self.assertEqual(assemble(bundle).permitted_destinations, ("local",))
        with self.assertRaisesRegex(ValidationError, "destination"):
            assemble(bundle, destination)
        with self.assertRaisesRegex(ValidationError, "source policy"):
            assemble(replace(bundle, source_policy=replace(policy, authorization_id="different")))

    def test_multi_source_ingestion_intersects_destinations_and_rejects_stale_conflicting_future_and_exact_cutoff(self):
        from agentic_trading_lab.indian_ingestion import (
            SourceIngestionBundle,
            assemble_ingested_evidence,
        )

        vio_dest = "e" * 64
        cutoff = session_cutoff_ist("2026-02-12", "09:00")
        tue, wed_holiday, thu = date(2026, 2, 10), date(2026, 2, 11), date(2026, 2, 12)

        bse_policy = _historical_policy(
            source_id="bse-corporate-announcements",
            batch_id="bse-batch-12",
            authorization_id="auth-bse-12",
            permitted_uses=("paper", "external_model"),
            expires_at=cutoff + timedelta(days=10),
        )
        rbi_policy = _historical_policy(
            source_id="rbi-dbie",
            batch_id="rbi-batch-12",
            authorization_id="auth-rbi-12",
            permitted_uses=("paper", "external_model"),
            expires_at=cutoff + timedelta(days=10),
        )
        local_flow_policy = _historical_policy(
            source_id="nsdl-fpi-flows",
            batch_id="nsdl-batch-12",
            authorization_id="auth-nsdl-12",
            permitted_uses=("paper",),
            prohibited_uses=("external_model",),
            expires_at=cutoff + timedelta(days=10),
        )

        exch = ExchangeDisclosureCollector(
            bse_policy,
            declared_delay=timedelta(minutes=5),
            clock=lambda: cutoff,
        )
        docs = exch.collect_corporate_announcements([
            {
                "venue": "BSE",
                "evidence_id": "bse-filing-1",
                "revision_id": "rev-1",
                "issuer_id": "BAYWING",
                "title": "Early Q3 Notice",
                "body": "Initial passenger load 84%.",
                "source_path": "bse://ann/1-r1",
                "published_at": "2026-02-12T08:00:00+05:30",
                "received_at": "2026-02-12T08:01:00+05:30",
            },
            {
                "venue": "BSE",
                "evidence_id": "bse-filing-1",
                "revision_id": "rev-2",
                "supersedes_revision_id": "rev-1",
                "issuer_id": "BAYWING",
                "title": "Corrected Q3 Notice",
                "body": "Corrected passenger load 86%.",
                "source_path": "bse://ann/1-r2",
                "published_at": "2026-02-12T08:30:00+05:30",
                "received_at": "2026-02-12T08:32:00+05:30",  # declared_delay=5m -> available_from 08:35 IST (300s delay)
            },
            {
                "venue": "BSE",
                "evidence_id": "bse-filing-1",
                "revision_id": "rev-3",
                "supersedes_revision_id": "rev-2",
                "issuer_id": "BAYWING",
                "title": "Exact Cutoff Update",
                "body": "Arrives at 09:00:00 IST due to 5m delay; must be excluded.",
                "source_path": "bse://ann/1-r3",
                "published_at": "2026-02-12T08:55:00+05:30",
                "received_at": "2026-02-12T08:56:00+05:30",  # available_from == 09:00:00 IST!
            },
        ])

        macro = MacroReleaseCollector(rbi_policy, clock=lambda: cutoff).collect_releases([
            {
                "provider": "RBI_DBIE",
                "series_id": "IN_REPO_RATE",
                "observation_date": "2026-02-10",
                "value": "6.50",
                "unit": "pct",
                "revision": 1,
                "published_at": "2026-02-12T08:15:00+05:30",
                "received_at": "2026-02-12T08:16:00+05:30",
            },
            {
                "provider": "RBI_DBIE",
                "series_id": "IN_REPO_RATE",
                "observation_date": "2026-02-10",
                "value": "6.25",
                "unit": "pct",
                "revision": 2,
                "supersedes_revision_id": "rev-1",
                "published_at": "2026-02-12T09:00:00+05:30",
                "received_at": "2026-02-12T09:00:00+05:30",  # exact 09:00:00 IST cutoff!
            },
        ])

        flows = ParticipantFlowCollector(local_flow_policy, clock=lambda: cutoff).collect_flows([
            {
                "participant": "FPI",
                "status": "final",
                "observation_date": "2026-02-10",
                "gross_buy_crore": "2500.50",
                "gross_sell_crore": "1260.00",
                "net_flow_crore": "1240.50",
                "evidence_id": "nsdl-fpi-20260210",
                "revision_id": "rev-1",
                "source_path": "nsdl://fpi/2026-02-10",
                "published_at": "2026-02-11T18:00:00+05:30",
                "received_at": "2026-02-11T18:05:00+05:30",
            }
        ])

        bundles = (
            SourceIngestionBundle(
                source_policy=bse_policy,
                permitted_destinations=("local", vio_dest),
                documents=docs,
                last_receipt_at=cutoff - timedelta(minutes=4),
                max_age_seconds=3600,
            ),
            SourceIngestionBundle(
                source_policy=rbi_policy,
                permitted_destinations=("local", vio_dest),
                documents=macro.documents,
                releases=macro.releases,
                last_receipt_at=cutoff - timedelta(minutes=44),
                max_age_seconds=7200,
            ),
            SourceIngestionBundle(
                source_policy=local_flow_policy,
                permitted_destinations=("local",),
                documents=flows,
                last_receipt_at=cutoff - timedelta(hours=14, minutes=55),
                max_age_seconds=86400,
            ),
        )

        # 1. Local destination succeeds; single local-only source restricts combined policy to local-only.
        report = assemble_ingested_evidence(
            bundles,
            combined_source_id="india-morning-12",
            combined_batch_id="morning-batch-12",
            combined_authorization_id="auth-morning-12",
            cutoff=cutoff,
            at=cutoff,
            sessions=(tue, thu),
            holidays=(wed_holiday,),
            requested_destination="local",
        )
        self.assertEqual(report.combined_policy.permitted_uses, ("paper",))
        self.assertEqual(report.permitted_destinations, ("local",))
        self.assertEqual(len(report.constituent_grants), 3)
        before_late_update = replace(bundles[0], documents=docs[:2])
        self.assertEqual(report.constituent_grants[0].revision_digest, before_late_update.revision_digest())
        self.assertEqual(report.holiday_non_sessions, (wed_holiday,))
        self.assertEqual(report.superseded_corrections, 1)
        self.assertEqual(report.exact_cutoff_excluded, 3)  # bse rev-3 + macro doc rev-2 + macro release rev-2
        self.assertGreaterEqual(report.max_delivery_delay_seconds, 300.0)
        bse_admitted = [d for d in report.eligible_documents if d.evidence_id == "bse-filing-1"]
        self.assertEqual([d.revision_id for d in bse_admitted], ["rev-2"])
        self.assertEqual([r.revision for r in report.eligible_releases], [1])

        # 2. Requesting external OmniRoute/VIO destination fails closed because nsdl-fpi-flows is local-only!
        with self.assertRaisesRegex(ValidationError, "destination|external_model"):
            assemble_ingested_evidence(
                bundles,
                combined_source_id="india-morning-12",
                combined_batch_id="morning-batch-12",
                combined_authorization_id="auth-morning-12",
                cutoff=cutoff,
                at=cutoff,
                sessions=(tue, thu),
                holidays=(wed_holiday,),
                requested_destination=vio_dest,
            )

        # 3. Stale source, conflicting duplicate revision, future receipt (> at), and holiday/session overlap fail closed!
        stale_bundle = replace(bundles[0], max_age_seconds=60)  # 4m old >= 60s
        with self.assertRaisesRegex(ValidationError, "Stale"):
            assemble_ingested_evidence(
                (stale_bundle, *bundles[1:]),
                combined_source_id="india-morning-12",
                combined_batch_id="morning-batch-12",
                combined_authorization_id="auth-morning-12",
                cutoff=cutoff,
                at=cutoff,
                sessions=(tue, thu),
            )

        conflicting_doc = replace(docs[0], document_sha256="f" * 64)
        conflict_bundle = replace(bundles[0], documents=(*docs, conflicting_doc))
        with self.assertRaisesRegex(ValidationError, "Conflicting"):
            assemble_ingested_evidence(
                (conflict_bundle, *bundles[1:]),
                combined_source_id="india-morning-12",
                combined_batch_id="morning-batch-12",
                combined_authorization_id="auth-morning-12",
                cutoff=cutoff,
                at=cutoff,
                sessions=(tue, thu),
            )

        future_doc = replace(docs[0], received_at=cutoff + timedelta(minutes=5), available_from=cutoff + timedelta(minutes=5))
        future_bundle = replace(bundles[0], documents=(future_doc,))
        with self.assertRaisesRegex(ValidationError, "Future"):
            assemble_ingested_evidence(
                (future_bundle, *bundles[1:]),
                combined_source_id="india-morning-12",
                combined_batch_id="morning-batch-12",
                combined_authorization_id="auth-morning-12",
                cutoff=cutoff,
                at=cutoff,
                sessions=(tue, thu),
            )

        with self.assertRaisesRegex(ValidationError, "holiday"):
            assemble_ingested_evidence(
                bundles,
                combined_source_id="india-morning-12",
                combined_batch_id="morning-batch-12",
                combined_authorization_id="auth-morning-12",
                cutoff=cutoff,
                at=cutoff,
                sessions=(tue, wed_holiday, thu),
                holidays=(wed_holiday,),
            )


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable socket PostgreSQL cluster.")
class Task22And23IngestionPostgresTests(unittest.TestCase):
    def setUp(self) -> None:
        socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"ingest_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(
                owner.execute("SELECT current_setting('cluster_name'), current_setting('listen_addresses')").fetchone(),
                ("r2p-migration-test", ""),
            )
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
        self.dsn = f"{socket} dbname={self.db_name}"
        migrate_research_database(self.dsn)
        self.terms_sha = sha256(b"authorized-exchange-and-macro-terms-v1").hexdigest()

    def _approve(self, policy, docs, *, destination="local", expires=None):
        with psycopg.connect(self.dsn) as owner:
            owner.execute("""
                INSERT INTO research_v1.source_authorizations
                    (authorization_id, source_id, data_class, permitted_uses, prohibited_uses,
                     expires_at, terms_sha256, recorded_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,'2025-01-01 00:00:00+00') ON CONFLICT DO NOTHING
            """, (policy.authorization_id, policy.source_id, policy.data_class, list(policy.permitted_uses),
                  list(policy.prohibited_uses), policy.expires_at, self.terms_sha))
            for doc in docs:
                owner.execute("""
                    INSERT INTO research_v1.ingestion_grants
                        (authorization_id, batch_id, revision_sha256, purpose, destination, granted_at, expires_at)
                    VALUES (%s,%s,%s,%s,%s,'2025-01-01 00:00:00+00',%s)
                """, (policy.authorization_id, policy.batch_id, doc.revision_digest(),
                      "paper" if destination == "local" else "external_model", destination, expires))

    def test_upstox_check_cli_requires_exact_grant_and_never_prints_token_or_prices(self):
        policy = _historical_policy(expires_at=None)
        args = ["ingest-market", "upstox-check", "--venue", "NSE", "--isin", "INE100A01010",
                "--session", "2026-02-10", "--batch-id", policy.batch_id,
                "--authorization-id", policy.authorization_id]
        with patch.dict(os.environ, {}, clear=True), patch("sys.stdout", new_callable=StringIO) as out:
            self.assertEqual(main(args), 0)
            preview = json.loads(out.getvalue())
        self.assertEqual(preview["delivery"], "not_tested")
        args.append("--confirm-fetch")
        env = {"RESEARCH_INGEST_URL": self.dsn, "UPSTOX_TOKEN_FILE": "/run/secrets/test-only"}
        with patch.dict(os.environ, env, clear=True), patch.object(Path, "read_text", return_value="fictional-key") as read, \
                patch("httpx.Client.send") as send, patch("sys.stderr", new_callable=StringIO) as err:
            with self.assertRaises(SystemExit):
                main(args)
            self.assertIn("authorization", err.getvalue())
            read.assert_not_called()
            send.assert_not_called()
            self._approve(policy, [Mock(revision_digest=Mock(return_value=preview["request_digest"]))])
            with self.assertRaises(SystemExit):
                main(["BSE" if arg == "NSE" else arg for arg in args])
            read.assert_not_called()
            send.assert_not_called()
            bar = ["2026-02-10T00:00:00+05:30", 500, 510, 495, 505, 1200]
            send.return_value = httpx.Response(200, json={"status": "success", "data": {"candles": [bar]}})
            with TemporaryDirectory() as tmp, patch("sys.stdout", new_callable=StringIO) as out:
                path = Path(tmp) / "delivery.html"
                self.assertEqual(main([*args, "--report-html", str(path)]), 0)
                html = path.read_bytes().decode()
                self.assertIn("validated", html)
                self.assertIn("Authentication not independently verified", html)
                self.assertNotIn("fictional-key", html)
                self.assertNotIn("fictional-key", out.getvalue())
                with self.assertRaises(SystemExit):
                    main([*args, "--report-html", str(path)])
                send.assert_called_once()
            request = send.call_args.args[0]
            self.assertEqual(request.headers["Authorization"], "Bearer fictional-key")
            self.assertEqual(str(request.url), "https://api.upstox.com/v3/historical-candle/"
                                               "NSE_EQ%7CINE100A01010/days/1/2026-02-10/2026-02-10")
            report = json.loads(out.getvalue())
            self.assertEqual(report["delivery"], "validated")
            self.assertFalse(report["stored"])
            self.assertEqual(report["evidence_key"], market_evidence_key("candle:1d", "NSE_EQ|INE100A01010", bar))
            self.assertNotIn("fictional-key", out.getvalue() + err.getvalue())
            self.assertNotIn("close", report)

    def test_upstox_full_suite_verifies_oauth2_and_all_read_only_endpoints(self):
        policy = _historical_policy(expires_at=None)
        isin = "INE000F01019"
        symbol = "SYNTH01"
        base_args = [
            "ingest-market", "upstox-check", "--venue", "NSE", "--isin", isin, "--symbol", symbol,
            "--session", "2026-02-10", "--batch-id", policy.batch_id,
            "--authorization-id", policy.authorization_id, "--full-suite",
        ]
        with patch.dict(os.environ, {}, clear=True), patch("sys.stdout", new_callable=StringIO) as out:
            self.assertEqual(main(base_args), 0)
            preview = json.loads(out.getvalue())
        self._approve(policy, [Mock(revision_digest=Mock(return_value=preview["request_digest"]))])
        bar = ["2026-02-10T00:00:00+05:30", 1200.0, 1224.5, 1192.0, 1218.25, 84500]

        def fictional_upstox(request: httpx.Request) -> httpx.Response:
            if request.headers.get("Authorization") != "Bearer fictional-analytics-token":
                return httpx.Response(
                    401,
                    json={"status": "error", "errors": [{"errorCode": "UDAPI100050", "message": "Invalid token"}]},
                )
            path = request.url.path
            if path == "/v2/market/status/NSE":
                return httpx.Response(200, json={"status": "success", "data": {"exchange": "NSE", "status": "CLOSED"}})
            if path == "/v2/instruments/search":
                return httpx.Response(200, json={"status": "success", "data": [{
                    "isin": isin, "trading_symbol": symbol, "exchange": "NSE",
                    "segment": "EQ", "instrument_key": f"NSE_EQ|{isin}",
                }]})
            if path.startswith("/v3/historical-candle/"):
                return httpx.Response(200, json={"status": "success", "data": {"candles": [bar]}})
            if path == "/v3/market-quote/ltp":
                return httpx.Response(200, json={"status": "success", "data": {
                    f"NSE_EQ:{symbol}": {"instrument_token": f"NSE_EQ|{isin}", "last_price": 1218.25, "cp": 1201.0},
                }})
            if path == f"/v2/fundamentals/{isin}/key-ratios":
                return httpx.Response(200, json={"status": "success", "data": [
                    {"name": "P/E", "company_value": 19.4, "sector_value": 22.1},
                    {"name": "ROE", "company_value": 18.2, "sector_value": 14.5},
                ]})
            if path == f"/v2/fundamentals/{isin}/share-holdings":
                return httpx.Response(200, json={"status": "success", "data": [
                    {"category": "Promoter", "history": [{"period": "Q3FY26", "value": 51.2}]},
                    {"category": "FII", "history": [{"period": "Q3FY26", "value": 21.8}]},
                ]})
            if path == "/v2/news":
                return httpx.Response(200, json={"status": "success", "data": [
                    {"heading": "Fictional Synth Corp expands capacity", "published_time": "2026-02-10T10:00:00Z"},
                ]})
            if path == "/v2/market/fii":
                return httpx.Response(200, json={"status": "success", "data": {
                    "NSE_EQ|CASH": [{"date": "2026-02-10", "buy_amount": 9500.0, "sell_amount": 8800.0}],
                }})
            if path == "/v2/market/dii":
                return httpx.Response(200, json={"status": "success", "data": [
                    {"date": "2026-02-10", "buy_amount": 10200.0, "sell_amount": 9100.0},
                ]})
            return httpx.Response(404, json={"status": "error"})

        env = {"RESEARCH_INGEST_URL": self.dsn, "UPSTOX_TOKEN_FILE": "/run/secrets/test-only"}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(Path, "read_text", return_value="bad-token"), \
                patch("httpx.Client.send", side_effect=lambda req, **kw: fictional_upstox(req)), \
                patch("sys.stderr", new_callable=StringIO) as err:
            with self.assertRaises(SystemExit):
                main([*base_args, "--confirm-fetch"])
            self.assertIn("UDAPI100050", err.getvalue())

        with patch.dict(os.environ, env, clear=True), \
                patch.object(Path, "read_text", return_value="fictional-analytics-token"), \
                patch("httpx.Client.send", side_effect=lambda req, **kw: fictional_upstox(req)), \
                TemporaryDirectory() as tmp, patch("sys.stdout", new_callable=StringIO) as out:
            html_path = Path(tmp) / "suite.html"
            self.assertEqual(main([*base_args, "--confirm-fetch", "--report-html", str(html_path)]), 0)
            report = json.loads(out.getvalue())
            html = html_path.read_bytes().decode("utf-8")
        self.assertEqual(report["authentication"], "verified_oauth2")
        self.assertEqual(report["market_status"], "CLOSED")
        self.assertEqual(len(report["endpoints_verified"]), 9)
        self.assertEqual(report["suite_counts"]["key_ratios"], 2)
        self.assertEqual(report["suite_counts"]["fii_rows"], 1)
        self.assertIn("Token authentication verified via Upstox OAuth2", html)
        self.assertNotIn("fictional-analytics-token", html + out.getvalue())

    def test_each_revision_requires_local_and_exact_destination_grants_before_dispatch(self):
        at = datetime(2026, 2, 10, 3, tzinfo=UTC)
        policy = _historical_policy(source_id="fictional-filings", permitted_uses=("paper", "external_model"))
        docs = ExchangeDisclosureCollector(policy, clock=lambda: at).collect_corporate_announcements([
            {"venue": "NSE", "issuer_id": "A", "evidence_id": name, "title": "Fictional release",
             "body": name, "published_at": at, "received_at": at} for name in ("first", "second")
        ])
        callback = Mock(side_effect=AssertionError("No unauthorized embeddings"))
        spec = EmbeddingBatchSpec("demo-4d", 4, "external_model", "demo", callback, destination="b" * 64)
        writer = ResearchEvidenceWriter(self.dsn)

        def denied(reason, *, source=policy, embedding=spec, records=docs):
            with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                    self.assertRaisesRegex(ValidationError, reason):
                writer.write(source_policy=source, terms_sha256=self.terms_sha, documents=records,
                             embedding_spec=embedding, at=at)
            callback.assert_not_called()
            with psycopg.connect(self.dsn) as conn:
                self.assertEqual(conn.execute("""
                    SELECT (SELECT count(*) FROM research_v1.evidence_documents),
                           (SELECT count(*) FROM research_v1.evidence_passages),
                           (SELECT count(*) FROM research_v1.passage_embeddings),
                           (SELECT count(*) FROM research_v1.vector_models WHERE vector_version='demo-4d')
                """).fetchone(), (0, 0, 0, 0))

        denied("authorization")
        self._approve(policy, docs[:1])
        denied("paper", embedding=None)
        self._approve(policy, docs[1:])
        denied("external_model")
        self._approve(policy, docs[:1], destination=spec.destination)
        denied("destination", source=replace(policy, permitted_destinations=("local",)), records=docs[:1])
        denied("external_model")
        self._approve(policy, docs[1:], destination=spec.destination, expires=at)
        denied("expired")
        denied("destination", embedding=replace(spec, destination="c" * 64), records=docs[:1])
        denied("Prohibited", source=replace(policy, prohibited_uses=("external_model",)))
        denied("authorization", source=replace(policy, source_id="other-source"))
        denied("conflict", source=replace(policy, permitted_uses=(*policy.permitted_uses, "training")))
        denied("duplicate", records=(docs[0], docs[0]))
        altered = replace(docs[0], chunks=(replace(docs[0].chunks[0], passage="changed text"),))
        denied("revision", records=(altered,))
        with psycopg.connect(self.dsn) as owner:
            owner.execute("""
                INSERT INTO research_v1.ingestion_revocations (grant_id, revoked_at)
                SELECT grant_id, %s FROM research_v1.ingestion_grants WHERE purpose='external_model'
            """, (at,))
        denied("revoked", records=docs[:1])
        local = writer.write(source_policy=policy, terms_sha256=self.terms_sha, documents=docs, at=at)
        self.assertEqual((local.inserted_documents, local.inserted_embeddings), (2, 0))

    def test_revocation_during_embedding_rolls_back_without_local_writes(self):
        at = datetime(2026, 2, 10, 3, tzinfo=UTC)
        policy = _historical_policy(permitted_uses=("paper", "external_model"))
        docs = ExchangeDisclosureCollector(policy, clock=lambda: at).collect_corporate_announcements([
            {"venue": "BSE", "issuer_id": "B", "evidence_id": "demo", "title": "Fictional",
             "body": "Fictional release", "published_at": at, "received_at": at}
        ])
        self._approve(policy, docs)
        self._approve(policy, docs, destination="d" * 64)

        def revoke(texts):
            with psycopg.connect(self.dsn) as owner:
                owner.execute("""
                    INSERT INTO research_v1.ingestion_revocations (grant_id, revoked_at)
                    SELECT grant_id, %s FROM research_v1.ingestion_grants WHERE purpose='external_model'
                """, (at,))
            return [[1.0, 0.0] for _ in texts]

        with self.assertRaisesRegex(ValidationError, "revoked"):
            ResearchEvidenceWriter(self.dsn).write(
                source_policy=policy, terms_sha256=self.terms_sha, documents=docs, at=at,
                embedding_spec=EmbeddingBatchSpec("demo-2d", 2, "external_model", "demo", revoke, "d" * 64),
            )
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.evidence_documents").fetchone(), (0,))
            self.assertIsNone(conn.execute(
                "SELECT 1 FROM research_v1.vector_models WHERE vector_version='demo-2d'"
            ).fetchone())

    def test_ingestion_cli_flags_cannot_self_authorize_or_write_a_batch(self):
        policy = _historical_policy(permitted_uses=("paper", "external_model"))
        spec = market_json({"source_policy": {**vars(policy), "coverage": policy.coverage.model_dump()},
                            "terms_sha256": self.terms_sha, "macro_releases": [{"provider": "FED_BOARD"}]})
        env = {
            "RESEARCH_INGEST_URL": self.dsn,
            "EMBEDDING_MODEL": "vio/demo",
            "EMBEDDING_API_BASE": "https://omniroute-runtime:20128/v1",
            "EMBEDDING_VECTOR_VERSION": "fixture-v1",
            "OMNIROUTE_EMBEDDING_MODEL": "vio/demo",
            "EMBEDDING_API_KEY_FILE": "/run/secrets/omniroute_embedding",
        }
        with TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True), \
                patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("agentic_trading_lab.llm_reader.read_secret", side_effect=AssertionError("No credentials")), \
                patch("agentic_trading_lab.public_feeds.load_fed_macro_csv", side_effect=AssertionError("No CSV")):
            for action in (
                ["macro-csv", "--start-date", "2026-02-10", "--end-date", "2026-02-11",
                 "--authorization-id", "not-approved", "--embed-from-env"],
                ["evidence", "--embed-from-env"], ["bars"],
            ):
                with self.subTest(action=action), patch("sys.stdin", StringIO(spec)), \
                        patch("sys.stderr", new_callable=StringIO) as err, self.assertRaises(SystemExit) as exit_info:
                    main(["ingest-market", *action, "--batch-dir", tmp])
                self.assertEqual(exit_info.exception.code, 2)
                self.assertIn("authorization", err.getvalue())
                self.assertEqual(list(Path(tmp).iterdir()), [])
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.source_authorizations").fetchone(), (0,))

    def test_macro_csv_needs_approved_read_scope_and_cannot_expand_local_rights(self):
        policy = _historical_policy(source_id="fed-board-h10-h15", permitted_uses=("paper",), expires_at=None)
        day = "2026-02-10"
        env = {"RESEARCH_INGEST_URL": self.dsn, "EMBEDDING_MODEL": "vio/demo",
               "EMBEDDING_API_BASE": "https://omniroute-runtime:20128/v1", "EMBEDDING_VECTOR_VERSION": "demo-v1",
               "OMNIROUTE_EMBEDDING_MODEL": "vio/demo", "EMBEDDING_API_KEY_FILE": "/run/secrets/omniroute_embedding"}
        with TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True), \
                patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("agentic_trading_lab.llm_reader.read_secret", side_effect=AssertionError("No credentials")):
            path = Path(tmp) / "fictional.csv"
            path.write_text(f"observation_date,inr_per_usd,us_treasury_10y_pct\n{day},1.25,2.50\n")
            self._approve(policy, ())
            command = ["ingest-market", "macro-csv", "--path", str(path), "--start-date", day, "--end-date", day,
                       "--authorization-id", policy.authorization_id, "--batch-id", policy.batch_id]
            with patch("agentic_trading_lab.public_feeds.load_fed_macro_csv", side_effect=AssertionError("No CSV")), \
                    patch("sys.stderr", new_callable=StringIO) as err, self.assertRaises(SystemExit):
                main(command)
            self.assertIn("paper grant", err.getvalue())
            with psycopg.connect(self.dsn) as owner:
                owner.execute("""
                    INSERT INTO research_v1.ingestion_grants
                        (authorization_id, batch_id, revision_sha256, purpose, destination)
                    VALUES (%s,%s,%s,'paper','local')
                """, (policy.authorization_id, policy.batch_id, market_digest({"macro-csv": [str(path), day, day]})))
            with patch("sys.stderr", new_callable=StringIO) as err, self.assertRaises(SystemExit):
                main([*command, "--embed-from-env"])
            self.assertIn("external_model", err.getvalue())
            with patch("sys.stdout", new_callable=StringIO) as out:
                self.assertEqual(main([*command, "--macro-cutoff", "2026-02-18T09:00:00+05:30",
                                       "--batch-dir", tmp]), 0)
            receipt = json.loads(out.getvalue())
            self.assertEqual(receipt["inserted_documents"], 0)
            report = receipt["macro_quality"]
            self.assertEqual((report["observations"], report["verified_releases"], report["eligible_at_cutoff"]),
                             (2, 0, 0))
            self.assertEqual(len(report["excluded"]), 2)
            for row in report["excluded"]:
                self.assertEqual(row["reasons"], ["unknown_vintage", "estimated_publication", "estimated_receipt"])
                self.assertTrue(row["exploratory"])
                self.assertIsNone(row["received_at"])
                self.assertIsNone(row["available_from"])
            self.assertEqual(list(Path(tmp).iterdir()), [path])
            with psycopg.connect(self.dsn) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.evidence_documents").fetchone(), (0,))

    def test_holiday_delay_and_exact_cutoff_revision_match_retrieval_and_quality_report(self):
        policy = _historical_policy(source_id="fictional-weekly")
        collector = MacroReleaseCollector(policy, clock=lambda: datetime(2026, 1, 23, tzinfo=UTC))
        with TemporaryDirectory() as tmp, patch("socket.socket.connect", side_effect=AssertionError("No network")):
            path = Path(tmp) / "fixture.csv"
            path.write_text("observation_date,inr_per_usd,us_treasury_10y_pct\n2026-01-16,99.90,\n")
            scheduled = load_fed_macro_csv(path)
            original = {
                "series_id": "RXI_N.B.IN", "provider": "FED_BOARD", "unit": "INR_per_USD",
                "observation_date": "2026-01-16", "value": "11.25", "revision": 1,
                "published_at": "2026-01-20T21:15:00Z", "received_at": "2026-01-20T21:16:00Z",
            }
            correction = {
                **original, "value": "12.50", "revision": 2,
                "supersedes_revision_id": "macro-RXI_N.B.IN-2026-01-16-r1",
                "published_at": "2026-01-21T08:58:00+05:30", "received_at": "2026-01-21T09:00:00+05:30",
            }
            result = collector.collect_releases([*scheduled, correction, original])
        self.assertEqual((len(result.observations), len(result.releases), len(result.documents)), (4, 2, 2))
        self.assertIsNone(result.observations[1].value)
        self.assertTrue(all("99.90" not in r.text for r in result.releases))
        self._approve(policy, result.documents)
        ResearchEvidenceWriter(self.dsn).write(source_policy=policy, terms_sha256=self.terms_sha,
                                               documents=result.documents)
        with psycopg.connect(self.dsn) as conn:
            for session, revision, excluded in (
                ("2026-01-20", None, ["at_or_after_cutoff", "at_or_after_cutoff"]),
                ("2026-01-21", 1, ["at_or_after_cutoff"]),
                ("2026-01-22", 2, ["superseded"]),
            ):
                request = self._run_request(session, policy.batch_id)
                report = result.quality_report(request.cutoff)
                self.assertLess(report["excluded"][0]["estimated_received_at"], request.cutoff)
                self.assertEqual([r["reasons"][0] for r in report["excluded"] if not r["exploratory"]], excluded)
                self.assertEqual(report["eligible_at_cutoff"], int(revision is not None))
                facts = eligible_releases(result.releases, request.cutoff)
                hits = _research_passages(conn, request, [], "FED_BOARD", None, 10, data_class="historical")
                if revision is None:
                    self.assertEqual((facts, hits), ((), []))
                else:
                    self.assertEqual([fact.revision for fact in facts], [revision])
                    self.assertEqual([hit["revision_id"] for hit in hits], [f"macro-RXI_N.B.IN-2026-01-16-r{revision}"])
                    self.assertIn("11.25" if revision == 1 else "12.5", facts[0].text)

    def test_cli_mixed_revisions_leave_parquet_and_database_untouched_until_approved(self):
        policy = _historical_policy(permitted_uses=("paper", "external_model"), expires_at=None)
        manifest = {**vars(policy), "coverage": policy.coverage.model_dump(), "sessions": [], "files": {}}
        rows = [
            {"provider": "FBIL", "series_id": series, "observation_date": "2026-02-10", "revision": 1,
             "value": "1.25", "unit": "fixture", "published_at": "2026-02-10T04:00:00Z",
             "received_at": "2026-02-10T04:05:00Z"} for series in ("demo-a", "demo-b")
        ]
        spec = market_json({"source_policy": manifest, "terms_sha256": self.terms_sha, "macro_releases": rows})
        documents = MacroReleaseCollector(policy).collect_releases(rows).documents
        adapter = HttpEmbeddingAdapter(api_base="https://omniroute-runtime:20128/v1", model_id="vio/model",
                                       vector_version="demo-v1", dimensions=2)
        self._approve(policy, documents)
        self._approve(policy, documents[:1], destination=adapter.destination)
        env = {"RESEARCH_INGEST_URL": self.dsn, "OMNIROUTE_EMBEDDING_MODEL": "vio/model",
               "EMBEDDING_API_KEY_FILE": "/run/secrets/omniroute_embedding"}
        with TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True), \
                patch("agentic_trading_lab.llm_reader.read_secret", return_value="fixture"), \
                patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch.object(HttpEmbeddingAdapter, "from_env", return_value=adapter), \
                patch.object(httpx.Client, "send") as send:
            target = Path(tmp) / "manifest.json"
            original = market_json(manifest)
            target.write_text(original)
            command = ["ingest-market", "evidence", "--embed-from-env"]
            with patch("sys.stdin", StringIO(spec)), patch("sys.stderr", new_callable=StringIO) as err, \
                    self.assertRaises(SystemExit):
                main([*command, "--batch-dir", tmp])
            self.assertIn("external_model grant", err.getvalue())
            send.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [target])
            self.assertEqual(target.read_text(), original)
            with psycopg.connect(self.dsn) as conn:
                self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.evidence_documents").fetchone(), (0,))

            self._approve(policy, documents[1:], destination=adapter.destination)
            send.return_value = httpx.Response(200, request=httpx.Request("POST", "https://fixture.invalid"),
                                               json={"data": [{"index": i, "embedding": [1, 0]} for i in range(2)]})
            with patch("sys.stdin", StringIO(spec)), patch("sys.stdout", new_callable=StringIO) as out:
                self.assertEqual(main(command), 0)
            send.assert_called_once()
            self.assertEqual(str(send.call_args.args[0].url), "https://omniroute-runtime:20128/v1/embeddings")
            self.assertEqual(json.loads(out.getvalue())["inserted_embeddings"], 2)

    def _run_request(self, session_str: str, batch_id: str) -> ResearchRunRequest:
        return ResearchRunRequest(
            version="r2p.v1",
            experiment_id="hist-exp",
            book_id="hist-book",
            run_id=f"run-{session_str}",
            market="BOTH",
            session=session_str,
            horizon="next_session",
            batch_id=batch_id,
            policy_version="fictional-long-only-v1",
        )

    def test_chunk_document_is_deterministic_and_preserves_sections_and_tables(self) -> None:
        doc_text = (
            "# Quarterly Financial Highlights\n\n"
            "Revenue rose 14.2% YoY to INR 4,250 Crore in Q3 FY26.\n\n"
            "| Segment | Revenue (INR Cr) |\n| --- | --- |\n| Passenger | 3800 |\n| Cargo | 450 |\n\n"
            "## Risk Notes\n\n"
            + ("Fuel costs and foreign currency lease obligations remain sensitive to Brent crude. " * 20).strip()
        )
        first = chunk_document(doc_text, max_chars=300)
        second = chunk_document(doc_text, max_chars=300)
        self.assertEqual(first, second)
        self.assertGreaterEqual(len(first), 3)
        self.assertEqual(first[0].heading, "Quarterly Financial Highlights")
        self.assertTrue(any("| Passenger | 3800 |" in c.passage for c in first))
        self.assertTrue(all(len(c.passage) <= 300 for c in first))

    def test_disclosures_deals_xbrl_surveillance_cutoff_and_idempotent_postgres_writes(self) -> None:
        session_t = "2026-02-10"
        session_t1 = "2026-02-11"
        policy = _historical_policy(
            source_id="nse-bse-filings",
            batch_id="filings-batch-feb",
            authorization_id="auth-exchange-feb",
            permitted_uses=("paper", "replay"),
        )
        collector = ExchangeDisclosureCollector(
            policy,
            at=datetime(2026, 2, 10, 3, 0, tzinfo=UTC),
            clock=lambda: datetime(2026, 2, 10, 4, 0, tzinfo=UTC),
        )

        # 1) 09:05 IST announcement ingested at 09:06 IST on session T -> must be excluded at 09:00 IST on T
        #    and eligible at 09:00 IST on T+1!
        pub_0905 = session_cutoff_ist(session_t, "09:05")
        rec_0906 = session_cutoff_ist(session_t, "09:06")
        corp_docs = collector.collect_corporate_announcements([
            {
                "venue": "NSE",
                "issuer_id": "INE100A01010",
                "evidence_id": "ann-orderbook-q3",
                "revision_id": "ann-orderbook-q3-r1",
                "title": "Order Book Update",
                "body": "Confirmed fleet maintenance savings and order backlog of INR 9,400 Crore.",
                "published_at": pub_0905,
                "received_at": rec_0906,
            }
        ])
        self.assertEqual(corp_docs[0].available_from, rec_0906.astimezone(UTC))

        # 2) Pre-cutoff XBRL financial result (08:10 IST on session T) + XXE / malformed XML rejection
        early_0810 = session_cutoff_ist(session_t, "08:10")
        xbrl_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <xbrl>
            <RevenueFromOperations contextRef="Q3FY26" unitRef="INR_Crore">4250.50</RevenueFromOperations>
            <ProfitAfterTax contextRef="Q3FY26" unitRef="INR_Crore">612.25</ProfitAfterTax>
        </xbrl>
        """
        xbrl_docs = collector.collect_xbrl_financials([
            {
                "venue": "BSE",
                "issuer_id": "INE100A01010",
                "evidence_id": "xbrl-q3fy26",
                "revision_id": "xbrl-q3fy26-r1",
                "period_start": "2025-10-01",
                "period_end": "2025-12-31",
                "audited": True,
                "xbrl_xml": xbrl_xml,
                "published_at": early_0810,
                "received_at": early_0810 + timedelta(minutes=1),
            }
        ])
        self.assertEqual(xbrl_docs[0].granularity, "xbrl_financial")
        with self.assertRaisesRegex(ValidationError, "DTD and XML entity"):
            collector.collect_xbrl_financials([{
                "venue": "NSE",
                "issuer_id": "INE100A01010",
                "evidence_id": "xbrl-xxe",
                "period_end": "2025-12-31",
                "xbrl_xml": "<!DOCTYPE foo [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><xbrl/>",
                "published_at": early_0810,
                "received_at": early_0810,
            }])

        # 3) Shareholding promoter-pledge ('ownership_disclosure') vs Bulk/Block ('bulk_block_deal') & SAST ('sast_disclosure')
        ownership_docs = collector.collect_shareholding_disclosures([
            {
                "venue": "NSE",
                "issuer_id": "INE100A01010",
                "evidence_id": "pledge-q3fy26",
                "revision_id": "pledge-q3fy26-r1",
                "period": "2025-12-31",
                "party": "Founder Promoter Trust",
                "side": "pledge_release",
                "quantity": 1_250_000,
                "promoter_pct": "54.20",
                "pledged_pct_of_promoter": "3.50",
                "published_at": early_0810,
                "received_at": early_0810 + timedelta(minutes=2),
            }
        ])
        self.assertEqual(ownership_docs[0].granularity, "ownership_disclosure")
        self.assertIn("Founder Promoter Trust", ownership_docs[0].chunks[0].passage)
        self.assertIn("1250000 shares", ownership_docs[0].chunks[0].passage)

        deal_docs = collector.collect_deal_disclosures([
            {
                "venue": "NSE",
                "granularity": "bulk_block_deal",
                "issuer_id": "INE100A01010",
                "evidence_id": "bulk-buy-1",
                "revision_id": "bulk-buy-1-r1",
                "party": " Bharat Domestic Mutual Fund ",
                "party_id": "Bharat-MF",
                "party_type": "institution",
                "side": "buy",
                "quantity": 850_000,
                "price": "288.50",
                "period": "2026-02-09",
                "published_at": early_0810,
                "received_at": early_0810 + timedelta(minutes=2),
            },
            {
                "venue": "BSE",
                "granularity": "sast_disclosure",
                "issuer_id": "INE100A01010",
                "evidence_id": "sast-acq-1",
                "revision_id": "sast-acq-1-r1",
                "party": "Sovereign Pension Fund",
                "party_type": "institution",
                "side": "buy",
                "quantity": 2_000_000,
                "period": "2026-02-09",
                "published_at": early_0810,
                "received_at": early_0810 + timedelta(minutes=2),
            },
        ])
        self.assertEqual((deal_docs[0].granularity, deal_docs[1].granularity), ("bulk_block_deal", "sast_disclosure"))
        # Verify PurchaseDisclosure JSON compatibility with specialists.claim_error!
        parsed_purchase = PurchaseDisclosure.model_validate_json(deal_docs[0].chunks[0].passage)
        self.assertEqual(parsed_purchase.party, "Bharat-MF")
        ref = EvidenceRef(
            ref="DB-test-deal",
            revision_id=deal_docs[0].revision_id,
            source_hash=deal_docs[0].document_sha256,
            kind="passage",
            published_at=deal_docs[0].published_at,
            received_at=deal_docs[0].received_at,
            available_from=deal_docs[0].available_from,
        )
        excerpt = Excerpt(
            evidence=ref,
            subject="INE100A01010",
            category="note",
            granularity="bulk_block_deal",
            text=deal_docs[0].chunks[0].passage,
        )
        valid_claim = Claim(
            subject="INE100A01010",
            predicate="institutional_buying",
            statement=deal_docs[0].chunks[0].passage,
            direction="reported",
            uncertainty="reported",
            citation="DB-test-deal",
            purchase=parsed_purchase,
        )
        self.assertIsNone(claim_error(valid_claim, excerpt))

        # 4) ASM/GSM surveillance circular
        surv_res = collector.collect_surveillance_circulars([
            {
                "venue": "NSE",
                "issuer_id": "INE200B01020",
                "stage": "ASM_STAGE_4",
                "circular": "NSE/SURV/2026/042",
                "text": "Security placed under Long-Term ASM Stage 4 surveillance framework.",
                "published_at": early_0810,
                "received_at": early_0810 + timedelta(minutes=1),
            }
        ])
        self.assertEqual(len(surv_res.notices), 1)
        self.assertEqual(surv_res.notices[0].stage, "ASM_STAGE_4")
        self.assertEqual(surv_res.documents[0].granularity, "surveillance_circular")

        all_docs = (*corp_docs, *xbrl_docs, *ownership_docs, *deal_docs, *surv_res.documents)
        self._approve(policy, all_docs)
        writer = ResearchEvidenceWriter(self.dsn)

        # External-model embedding callback must be blocked BEFORE calling embed_fn when external_model is not permitted
        embed_spy_called = False

        def forbidden_embed(texts):
            nonlocal embed_spy_called
            embed_spy_called = True
            return [[0.1] * 8 for _ in texts]

        with self.assertRaisesRegex(ValidationError, "external_model"):
            writer.write(
                source_policy=policy,
                terms_sha256=self.terms_sha,
                documents=all_docs,
                embedding_spec=EmbeddingBatchSpec(
                    vector_version="ext-8d",
                    dimensions=8,
                    provider_mode="external_model",
                    model_id="ext-v1",
                    embed_fn=forbidden_embed,
                ),
                at=early_0810,
            )
        self.assertFalse(embed_spy_called)

        # Approved local deterministic embedding callback succeeds and writes passage_embeddings
        local_embed = EmbeddingBatchSpec(
            vector_version="local-det-4d",
            dimensions=4,
            provider_mode="local_approved",
            model_id="hash-4d-v1",
            embed_fn=lambda texts: [[1.0, 0.5, 0.25, float(len(t) % 7)] for t in texts],
        )
        receipt1 = writer.write(
            source_policy=policy,
            terms_sha256=self.terms_sha,
            documents=all_docs,
            embedding_spec=local_embed,
            at=early_0810,
        )
        self.assertEqual(receipt1.inserted_documents, len(all_docs))
        self.assertGreater(receipt1.inserted_passages, len(all_docs))
        self.assertEqual(receipt1.inserted_embeddings, receipt1.inserted_passages)

        # Re-ingesting the exact same files writes ZERO duplicate documents, passages, or embeddings
        receipt2 = writer.write(
            source_policy=policy,
            terms_sha256=self.terms_sha,
            documents=all_docs,
            embedding_spec=local_embed,
            at=early_0810,
        )
        self.assertEqual(receipt2.inserted_documents, 0)
        self.assertEqual(receipt2.inserted_passages, 0)
        self.assertEqual(receipt2.inserted_embeddings, 0)
        self.assertEqual(receipt2.skipped_documents, len(all_docs))

        # Mutating an existing revision_id fails closed with IdempotencyConflictError
        tampered = replace(corp_docs[0], document_sha256="f" * 64)
        self._approve(policy, [tampered])
        with self.assertRaises(IdempotencyConflictError):
            writer.write(source_policy=policy, terms_sha256=self.terms_sha, documents=(tampered,), at=early_0810)

        # Verify point-in-time retrieval at 09:00 IST on session T vs 09:00 IST on session T+1
        with psycopg.connect(self.dsn) as conn:
            req_t = self._run_request(session_t, policy.batch_id)
            hits_t = _research_passages(
                conn,
                req_t,
                ["INE100A01010", "INE200B01020"],
                "backlog Revenue Promoter Bharat surveillance",
                [1.0, 0.5, 0.25, 1.0],
                20,
                data_class="historical",
                vector_version="local-det-4d",
                vector_model_id="hash-4d-v1",
            )
            revs_t = {row["revision_id"] for row in hits_t}
            self.assertNotIn("ann-orderbook-q3-r1", revs_t)  # 09:05 IST filing excluded at 09:00 IST on T!
            self.assertIn("xbrl-q3fy26-r1", revs_t)
            self.assertIn("pledge-q3fy26-r1", revs_t)
            self.assertIn("bulk-buy-1-r1", revs_t)

            req_t1 = self._run_request(session_t1, policy.batch_id)
            hits_t1 = _research_passages(
                conn,
                req_t1,
                ["INE100A01010", "INE200B01020"],
                "backlog Revenue Promoter Bharat surveillance",
                [1.0, 0.5, 0.25, 1.0],
                20,
                data_class="historical",
                vector_version="local-det-4d",
                vector_model_id="hash-4d-v1",
            )
            revs_t1 = {row["revision_id"] for row in hits_t1}
            self.assertIn("ann-orderbook-q3-r1", revs_t1)  # Eligible at 09:00 IST on T+1!
            hit = next(row for row in hits_t1 if row["revision_id"] == "ann-orderbook-q3-r1")
            self.assertEqual((hit["source_id"], hit["authorization_id"]), (policy.source_id, policy.authorization_id))
            conn.execute("""
                INSERT INTO research_v1.ingestion_revocations (grant_id)
                SELECT grant_id FROM research_v1.ingestion_grants WHERE revision_sha256=%s AND purpose='paper'
            """, (hit["ingestion_revision_sha256"],))
            remaining = _research_passages(
                conn, req_t1, ["INE100A01010", "INE200B01020"], "backlog Revenue Promoter Bharat surveillance",
                [1.0, 0.5, 0.25, 1.0], 20, data_class="historical",
                vector_version="local-det-4d", vector_model_id="hash-4d-v1",
            )
            self.assertEqual({row["revision_id"] for row in remaining}, revs_t1 - {"ann-orderbook-q3-r1"})

    def test_participant_flows_and_macro_releases_respect_clocks_revisions_holidays_and_fred_guard(self) -> None:
        session_t = "2026-02-10"
        session_t1 = "2026-02-11"
        session_t2 = "2026-02-12"
        policy = _historical_policy(
            source_id="macro-and-flows",
            batch_id="macro-flow-feb",
            authorization_id="auth-macro-feb",
            permitted_uses=("paper", "replay", "training"),
        )

        # 1) Participant flows: enforce GLOBAL + market + exchange_aggregate and provisional->revised supersession
        flow_collector = ParticipantFlowCollector(
            policy,
            at=datetime(2026, 2, 10, 3, 0, tzinfo=UTC),
            clock=lambda: datetime(2026, 2, 11, 2, 0, tzinfo=UTC),
        )
        with self.assertRaisesRegex(ValidationError, "GLOBAL"):
            flow_collector.collect_flows([{
                "issuer_id": "INE100A01010",
                "observation_date": session_t,
                "participant": "FII_FPI",
                "segment": "cash",
                "gross_buy_crore": "12000",
                "gross_sell_crore": "10500",
                "published_at": session_cutoff_ist(session_t, "18:30"),
                "received_at": session_cutoff_ist(session_t, "18:35"),
            }])

        prov_pub = session_cutoff_ist(session_t, "18:30")
        prov_rec = session_cutoff_ist(session_t, "18:40")
        final_pub = session_cutoff_ist(session_t1, "11:15")
        final_rec = session_cutoff_ist(session_t1, "11:20")
        flow_docs = flow_collector.collect_flows([
            {
                "observation_date": session_t,
                "participant": "FII_FPI",
                "segment": "cash",
                "status": "provisional",
                "evidence_id": "fii-cash-2026-02-10",
                "revision_id": "fii-cash-2026-02-10-prov",
                "revision": 1,
                "gross_buy_crore": "14500.25",
                "gross_sell_crore": "13200.00",
                "net_flow_crore": "1300.25",
                "published_at": prov_pub,
                "received_at": prov_rec,
            },
            {
                "observation_date": session_t,
                "participant": "FII_FPI",
                "segment": "cash",
                "status": "final",
                "evidence_id": "fii-cash-2026-02-10",
                "revision_id": "fii-cash-2026-02-10-final",
                "supersedes_revision_id": "fii-cash-2026-02-10-prov",
                "revision": 2,
                "gross_buy_crore": "14620.00",
                "gross_sell_crore": "13200.00",
                "net_flow_crore": "1420.00",
                "published_at": final_pub,
                "received_at": final_rec,
            },
        ])
        for doc in flow_docs:
            self.assertEqual(doc.issuer_id, "GLOBAL")
            self.assertEqual(doc.scope_level, "market")
            self.assertEqual(doc.granularity, "exchange_aggregate")

        # 2) Macro collector: FRED intermediary rejected when training is requested without training rights
        fred_policy = _historical_policy(
            source_id="fred-intermediary",
            batch_id="fred-batch",
            authorization_id="auth-fred",
            permitted_uses=("paper",),
        )
        with self.assertRaisesRegex(ValidationError, "training"):
            MacroReleaseCollector(
                fred_policy,
                requested_uses=("paper", "training"),
                at=datetime(2026, 2, 10, 3, 0, tzinfo=UTC),
            )

        macro_collector = MacroReleaseCollector(
            policy,
            requested_uses=("paper", "training"),
            at=datetime(2026, 2, 10, 3, 0, tzinfo=UTC),
            clock=lambda: datetime(2026, 2, 10, 9, 0, tzinfo=UTC),
        )
        with self.assertRaisesRegex(ValidationError, "FRED intermediary"):
            macro_collector.collect_releases([
                {
                    "provider": "FRED",
                    "permitted_uses": ["training"],
                    "series_id": "DGS10",
                    "observation_date": session_t,
                    "value": "4.25",
                    "unit": "%",
                    "published_at": session_cutoff_ist(session_t, "20:00"),
                }
            ])

        # Direct RBI DBIE, FBIL afternoon USD/INR (13:30 IST on session T), Fed Board US10Y, EIA Brent + holiday None
        fbil_afternoon = session_cutoff_ist(session_t, "13:30")
        rbi_afternoon = session_cutoff_ist(session_t, "14:00")
        fed_prev_night = session_cutoff_ist(session_t, "02:30")
        macro_res = macro_collector.collect_releases([
            {
                "provider": "FBIL",
                "series_id": "FBIL_USDINR",
                "revision": 1,
                "title": "FBIL Reference Rate USD/INR",
                "observation_date": session_t,
                "value": "87.4250",
                "unit": "INR/USD",
                "published_at": fbil_afternoon,
                "received_at": fbil_afternoon + timedelta(minutes=2),
            },
            {
                "provider": "RBI_DBIE",
                "series_id": "RBI_REPO",
                "revision": 1,
                "title": "RBI Policy Repo Rate",
                "observation_date": session_t,
                "value": "6.25",
                "unit": "%",
                "published_at": rbi_afternoon,
                "received_at": rbi_afternoon + timedelta(minutes=5),
            },
            {
                "provider": "RBI_DBIE",
                "series_id": "INDIA_CPI_YOY",
                "revision": 1,
                "title": "India CPI Combined Inflation YoY",
                "observation_date": "2026-01-31",
                "value": "4.65",
                "unit": "%",
                "published_at": session_cutoff_ist(session_t, "17:30"),
                "received_at": session_cutoff_ist(session_t, "17:35"),
            },
            {
                "provider": "FED_BOARD",
                "series_id": "US10Y",
                "revision": 1,
                "title": "US 10Y Treasury Constant Maturity Yield",
                "observation_date": "2026-02-09",
                "value": "4.18",
                "unit": "%",
                "published_at": fed_prev_night,
                "received_at": fed_prev_night + timedelta(minutes=5),
            },
            # Holiday on US / crude series: "ND" and None must stay None (never 0) and emit no fabricated release!
            {
                "provider": "US_EIA",
                "series_id": "EIA_BRENT",
                "title": "Europe Brent Spot Price FOB",
                "observation_date": "2026-02-09",
                "value": "ND",
                "unit": "USD/bbl",
            },
            {
                "provider": "FBIL",
                "series_id": "FBIL_USDINR",
                "observation_date": "2026-01-26",  # Republic Day holiday
                "value": None,
                "unit": "INR/USD",
            },
        ])
        self.assertEqual(len(macro_res.observations), 6)
        holiday_obs = [o for o in macro_res.observations if o.observation_date in (date(2026, 2, 9), date(2026, 1, 26)) and o.series_id in ("EIA_BRENT", "FBIL_USDINR")]
        self.assertEqual(len(holiday_obs), 2)
        for obs in holiday_obs:
            self.assertIsNone(obs.value)
        # Only the 4 observed releases emit Release / IngestedDocument rows (no fabricated holiday release!)
        self.assertEqual(len(macro_res.releases), 4)
        self.assertEqual(len(macro_res.documents), 4)

        csv_res = macro_collector.parse_csv_series(
            "observation_date,value,published_at,revision\n"
            "2026-02-05,74.80,2026-02-05T19:00:00Z,1\n"
            "2026-02-06,ND,,\n"
            "2026-02-09,,,\n",
            series_id="EIA_BRENT_CSV",
            provider="US_EIA",
            unit="USD/bbl",
            received_at=datetime(2026, 2, 10, 2, 0, tzinfo=UTC),
        )
        self.assertEqual([o.value for o in csv_res.observations], [Decimal("74.80"), None, None])
        self.assertEqual(len(csv_res.releases), 1)

        self._approve(policy, (*flow_docs, *macro_res.documents))
        writer = ResearchEvidenceWriter(self.dsn)
        receipt = writer.write(
            source_policy=policy,
            terms_sha256=self.terms_sha,
            documents=(*flow_docs, *macro_res.documents),
            at=datetime(2026, 2, 10, 3, 0, tzinfo=UTC),
        )
        self.assertEqual(receipt.inserted_documents, 6)

        with psycopg.connect(self.dsn) as conn:
            # At 09:00 IST on session T:
            # - US10Y (published 02:30 IST on T) IS eligible
            # - FBIL USD/INR (13:30 IST on T), RBI Repo (14:00 IST on T), and evening FII flow (18:30 IST on T) are EXCLUDED!
            hits_t = _research_passages(
                conn,
                self._run_request(session_t, policy.batch_id),
                ["INE100A01010"],
                "2026",
                None,
                20,
                data_class="historical",
            )
            revs_t = {r["revision_id"] for r in hits_t}
            self.assertIn("macro-US10Y-2026-02-09-r1", revs_t)
            self.assertNotIn("macro-FBIL_USDINR-2026-02-10-r1", revs_t)
            self.assertNotIn("macro-RBI_REPO-2026-02-10-r1", revs_t)
            self.assertNotIn("macro-INDIA_CPI_YOY-2026-01-31-r1", revs_t)
            self.assertNotIn("fii-cash-2026-02-10-prov", revs_t)

            # At 09:00 IST on session T+1:
            # - FBIL USD/INR, RBI Repo, and evening provisional FII flow ARE eligible
            # - Final FII revision (published 11:15 IST on T+1) is still excluded, so provisional remains active!
            hits_t1 = _research_passages(
                conn,
                self._run_request(session_t1, policy.batch_id),
                ["INE100A01010"],
                "2026",
                None,
                20,
                data_class="historical",
            )
            revs_t1 = {r["revision_id"] for r in hits_t1}
            self.assertIn("macro-US10Y-2026-02-09-r1", revs_t1)
            self.assertIn("macro-FBIL_USDINR-2026-02-10-r1", revs_t1)
            self.assertIn("macro-RBI_REPO-2026-02-10-r1", revs_t1)
            self.assertIn("macro-INDIA_CPI_YOY-2026-01-31-r1", revs_t1)
            self.assertIn("fii-cash-2026-02-10-prov", revs_t1)
            self.assertNotIn("fii-cash-2026-02-10-final", revs_t1)
            for row in hits_t1:
                self.assertEqual(row["issuer_id"], "GLOBAL")

            # At 09:00 IST on session T+2:
            # - Final FII revision (11:15 IST on T+1 < 09:00 IST on T+2) supersedes provisional!
            hits_t2 = _research_passages(
                conn,
                self._run_request(session_t2, policy.batch_id),
                ["INE100A01010"],
                "2026",
                None,
                20,
                data_class="historical",
            )
            revs_t2 = {r["revision_id"] for r in hits_t2}
            self.assertIn("fii-cash-2026-02-10-final", revs_t2)
            self.assertNotIn("fii-cash-2026-02-10-prov", revs_t2)

    def test_end_to_end_historical_snapshot_and_freeze_research_with_r2p_ingest_role(self) -> None:
        # Prove restricted role r2p_ingest can write evidence without book access, and freeze_research()
        # materializes a complete < 09:00 IST FrozenResearchContext over HistoricalMarket + PostgreSQL!
        sessions = _make_weekdays(date(2026, 1, 1), 24)
        decision_session = sessions[22]
        next_session = sessions[23]
        cutoff_t = session_cutoff_ist(decision_session.isoformat(), "09:00")
        fetch_time = cutoff_t - timedelta(minutes=30)

        policy = _historical_policy(
            source_id="integrated-india",
            batch_id="india-e2e-batch",
            authorization_id="auth-india-e2e",
            permitted_uses=("paper", "replay"),
        )

        # Grant r2p_ingest on this test database and verify ResearchEvidenceWriter works under r2p_ingest
        with psycopg.connect("host=/run/r2p-test connect_timeout=3 dbname=postgres", autocommit=True) as owner:
            owner.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_ingest') THEN
                        CREATE ROLE r2p_ingest LOGIN NOINHERIT;
                    END IF;
                END
                $$;
                """
            )
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO r2p_ingest").format(sql.Identifier(self.db_name)))
            conn.execute("GRANT USAGE ON SCHEMA public, research_v1 TO r2p_ingest")
            conn.execute("""
                GRANT SELECT ON research_v1.source_authorizations, research_v1.ingestion_grants,
                    research_v1.ingestion_revocations TO r2p_ingest
            """)
            conn.execute(
                """
                GRANT SELECT, INSERT ON
                    research_v1.evidence_documents,
                    research_v1.evidence_passages, research_v1.vector_models, research_v1.passage_embeddings
                TO r2p_ingest
                """
            )

        ex_collector = ExchangeDisclosureCollector(policy, at=fetch_time, clock=lambda: fetch_time)
        flow_collector = ParticipantFlowCollector(policy, at=fetch_time, clock=lambda: fetch_time)
        macro_collector = MacroReleaseCollector(policy, at=fetch_time, clock=lambda: fetch_time)

        docs = (
            *ex_collector.collect_corporate_announcements([
                {
                    "venue": "NSE",
                    "issuer_id": "INE100A01010",
                    "evidence_id": "alpha-fuel-note",
                    "revision_id": "alpha-fuel-note-r1",
                    "title": "2026 Q3 Fuel Cost & Currency Update",
                    "body": "In 2026 fuel hedges cover 40% of aviation turbine fuel exposure; currency leases reviewed.",
                    "published_at": fetch_time - timedelta(hours=2),
                    "received_at": fetch_time - timedelta(hours=1),
                }
            ]),
            *flow_collector.collect_flows([
                {
                    "observation_date": sessions[21],
                    "participant": "DII",
                    "segment": "cash",
                    "status": "provisional",
                    "gross_buy_crore": "9800",
                    "gross_sell_crore": "8600",
                    "published_at": session_cutoff_ist(sessions[21].isoformat(), "18:30"),
                    "received_at": session_cutoff_ist(sessions[21].isoformat(), "18:45"),
                }
            ]),
        )
        macro_res = macro_collector.collect_releases([
            {
                "provider": "FBIL",
                "series_id": "FBIL_USDINR",
                "revision": 1,
                "title": "FBIL USD/INR currency reference",
                "observation_date": sessions[21],
                "value": "87.10",
                "unit": "INR/USD",
                "published_at": session_cutoff_ist(sessions[21].isoformat(), "13:30"),
                "received_at": session_cutoff_ist(sessions[21].isoformat(), "13:35"),
            },
            # Same-day afternoon FBIL release on decision_session (13:30 IST >= 09:00 IST) must be excluded!
            {
                "provider": "FBIL",
                "series_id": "FBIL_USDINR",
                "revision": 1,
                "title": "FBIL USD/INR currency reference",
                "observation_date": decision_session,
                "value": "87.95",
                "unit": "INR/USD",
                "published_at": session_cutoff_ist(decision_session.isoformat(), "13:30"),
                "received_at": session_cutoff_ist(decision_session.isoformat(), "13:35"),
            },
        ])

        self._approve(policy, (*docs, *macro_res.documents))
        with psycopg.connect(self.dsn) as role_conn:
            role_conn.execute("SET ROLE r2p_ingest")
            writer = ResearchEvidenceWriter(role_conn)
            receipt = writer.write(
                source_policy=policy,
                terms_sha256=self.terms_sha,
                documents=(*docs, *macro_res.documents),
                at=fetch_time,
            )
            self.assertEqual(receipt.inserted_documents, 4)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), role_conn.transaction():
                role_conn.execute("INSERT INTO research_v1.books VALUES ('x','y','v1','single_exit_first')")

        # Build Parquet market batch and freeze research context end-to-end
        evidence = {}
        instruments = instrument_file([{
            "segment": "NSE_EQ", "isin": "INE100A01010", "code": "INE100A01010",
            "trading_symbol": "ALPHA", "name": "Alpha Aviation Ltd", "industry": "Airlines",
            "instrument_key": "NSE_EQ|INE100A01010", "series": "EQ", "cost_inr": 12, "liquidity": 300_000,
            "valid_from": "2020-01-01", "published_at": "2026-01-01T02:00:00Z",
        }], evidence)
        candles = [
            [datetime.combine(d, clock_time(9, 15), tzinfo=IST).isoformat(),
             200 + i * 3, 205 + i * 3, 198 + i * 3, 202 + i * 3, 150_000, 0]
            for i, d in enumerate(sessions)
        ]
        candle_evidence(evidence, "NSE_EQ|INE100A01010", "1d", candles)

        def mock_upstox(request: httpx.Request) -> httpx.Response:
            if request.url.path.endswith(".json.gz"):
                return httpx.Response(200, json=instruments if request.url.path.endswith("NSE.json.gz") else [])
            if request.url.path.startswith("/v3/historical-candle/"):
                return httpx.Response(200, json={"status": "success", "data": {"candles": candles}})
            if request.url.path == "/v2/fundamentals/INE100A01010/corporate-actions":
                return httpx.Response(200, json={"status": "success", "data": []})
            raise AssertionError("Unexpected market request")

        with TemporaryDirectory() as tmp:
            batch_dir = Path(tmp) / "india_e2e"
            upstox = UpstoxAnalyticsCollector(
                policy,
                check_grant=Mock(return_value=None),
                token="readonly-token",
                evidence=evidence,
                transport=httpx.MockTransport(mock_upstox),
                clock=lambda: fetch_time,
                at=fetch_time,
            )
            upstox.collect_batch(
                batch_dir,
                start_date=sessions[0],
                end_date=next_session,
                sessions=sessions,
                releases=macro_res.releases,
                received_at=fetch_time,
            )

            filing_fact = Fact(
                "Alpha Aviation Ltd",
                "F-ALPHA",
                1,
                "filing",
                "Passenger load factor improved.",
                "NSE",
                fetch_time - timedelta(hours=2),
                fetch_time - timedelta(hours=2),
                fetch_time - timedelta(hours=2),
            )
            # Benchmark sector moves so technical_liquidity / sector_peers indicators compute cleanly
            from agentic_trading_lab.market import Move
            bench_moves = tuple(
                Move("sector", d, session_cutoff_ist(d.isoformat(), "16:00"), Decimal("25.00"))
                for d in sessions[1:22]
            )
            # Also merge a post-cutoff ASM notice (09:05 IST on decision_session) into notices.parquet
            # and verify it does NOT block decision_session at 09:00 IST!
            late = ex_collector.collect_surveillance_circulars(
                [{
                    "venue": "NSE",
                    "issuer_id": "INE100A01010",
                    "stage": "ASM_STAGE_4",
                    "circular": "NSE/SURV/LATE-0905",
                    "published_at": cutoff_t + timedelta(minutes=5),
                    "received_at": cutoff_t + timedelta(minutes=6),
                }],
            )
            self._approve(policy, late.documents)
            ResearchEvidenceWriter(self.dsn).write(
                source_policy=policy, terms_sha256=self.terms_sha, documents=late.documents, at=fetch_time,
            )
            merge_batch_notices(batch_dir, late.notices)
            port = HistoricalMarket(batch_dir, facts=(filing_fact,), benchmarks=bench_moves)
            request = ResearchRunRequest(
                version="r2p.v1",
                experiment_id="hist-exp",
                book_id="hist-book",
                run_id="hist-e2e-run",
                market="BOTH",
                session=decision_session.isoformat(),
                horizon="next_session",
                batch_id=policy.batch_id,
                policy_version="fictional-long-only-v1",
            )
            snapshot = read_snapshot(request, port, at=cutoff_t, allow_historical=True)
            # Verify prior day's FBIL release entered MarketScreen.context while same-day 13:30 IST release did not!
            context_docs = {f.document for f in snapshot.screen.context}
            self.assertIn(f"FBIL_USDINR-{sessions[21].isoformat()}", context_docs)
            self.assertNotIn(f"FBIL_USDINR-{decision_session.isoformat()}", context_docs)

            frozen_ctx = freeze_research(
                request,
                snapshot,
                self.dsn,
                query="2026",
                allow_historical=True,
            )
            excerpt_revs = {e.evidence.revision_id for e in frozen_ctx.excerpts}
            self.assertIn("alpha-fuel-note-r1", excerpt_revs)
            self.assertIn(f"macro-FBIL_USDINR-{sessions[21].isoformat()}-r1", excerpt_revs)
            self.assertIn(f"flow-dii-cash-{sessions[21].isoformat()}-provisional-r1", excerpt_revs)
            self.assertNotIn(f"macro-FBIL_USDINR-{decision_session.isoformat()}-r1", excerpt_revs)

            company_q, = frozen_ctx.questions("company_ownership")
            self.assertIn("alpha-fuel-note-r1", {e.evidence.revision_id for e in company_q.excerpts})
            macro_q, = frozen_ctx.questions("macro_events")
            macro_q_revs = {e.evidence.revision_id for e in macro_q.excerpts}
            self.assertIn(f"macro-FBIL_USDINR-{sessions[21].isoformat()}-r1", macro_q_revs)
            self.assertIn(f"flow-dii-cash-{sessions[21].isoformat()}-provisional-r1", macro_q_revs)

    def test_wired_bse_upstox_and_macro_normalizers_persist_cutoff_safe_evidence(self) -> None:
        from agentic_trading_lab.indian_ingestion import (
            collect_wired_indian_evidence,
            normalize_bse_announcements,
            normalize_public_macro_releases,
            normalize_upstox_company_and_flows,
        )

        policy = _historical_policy(
            source_id="wired-indian-suite",
            batch_id="wired-feb-01",
            authorization_id="auth-wired-01",
            permitted_uses=("paper", "replay"),
        )
        early = session_cutoff_ist("2026-02-10", "08:15")
        late = session_cutoff_ist("2026-02-10", "09:10")
        bse_rows = normalize_bse_announcements(
            [
                {
                    "NEWSID": "99001",
                    "SCRIP_CD": "500999",
                    "HEADLINE": "Fictional Synth Corp Q3 Order Intake",
                    "MORE": "Order intake rose 14% YoY across domestic infrastructure.",
                    "NEWS_DT": "2026-02-10T08:05:00+05:30",
                },
                {
                    "NEWSID": "99002",
                    "SCRIP_CD": "500999",
                    "HEADLINE": "Post-open board update",
                    "MORE": "Announced after 09:00 IST cutoff.",
                    "NEWS_DT": "2026-02-10T09:05:00+05:30",
                },
            ],
            received_at=late,
            issuer_by_scrip={"500999": "INE000F01019"},
        )
        # Override first BSE row received_at to pre-cutoff so we verify pre- vs post-cutoff separation
        bse_rows[0]["received_at"] = early

        upstox_bundle = normalize_upstox_company_and_flows(
            venue="NSE",
            issuer_id="INE000F01019",
            period_end="2025-12-31",
            published_at=early - timedelta(hours=1),
            received_at=early,
            key_ratios=[{"name": "ROE", "company_value": "18.5", "sector_value": "14.2"}],
            share_holdings=[
                {"category": "Promoter", "history": [{"period": "Q3FY26", "value": "52.4"}]},
                {"category": "FII", "history": [{"period": "Q3FY26", "value": "20.1"}]},
            ],
            news_items=[{"heading": "Synth Corp Commissions Solar Line", "published_time": "2026-02-10T02:00:00Z"}],
            fii_rows=[{"date": "2026-02-09", "buy_amount": "9400", "sell_amount": "8700", "segment": "NSE_EQ|CASH"}],
            dii_rows=[{"date": "2026-02-09", "buy_amount": "10100", "sell_amount": "9300", "segment": "NSE_EQ|CASH"}],
        )
        macro_rows = normalize_public_macro_releases(
            [{
                "series_id": "RBI_REPO",
                "observation_date": "2026-02-09",
                "published_at": "2026-02-09T14:00:00+05:30",
                "value": "6.25",
                "unit": "%",
                "revision": 1,
            }],
            provider="RBI_DBIE",
            received_at=early,
        )

        docs = collect_wired_indian_evidence(
            source_policy=policy,
            bse_announcements=bse_rows,
            upstox_bundle=upstox_bundle,
            macro_releases=macro_rows,
            clock=lambda: late,
        )
        self.assertEqual(len(docs), 8)
        self._approve(policy, docs)
        receipt = ResearchEvidenceWriter(self.dsn).write(
            source_policy=policy, terms_sha256=self.terms_sha, documents=docs, at=late,
        )
        self.assertEqual(receipt.inserted_documents, 8)

        with psycopg.connect(self.dsn) as conn:
            req_t = self._run_request("2026-02-10", policy.batch_id)
            hits_company = _research_passages(
                conn, req_t, ["INE000F01019"], "Exchange", None, 30, data_class="historical",
            )
            hits_global = _research_passages(
                conn, req_t, ["INE000F01019"], "2026", None, 30, data_class="historical",
            )
            revs_t = {r["revision_id"] for r in (*hits_company, *hits_global)}
            self.assertIn("bse-ann-99001-r1", revs_t)
            self.assertNotIn("bse-ann-99002-r1", revs_t)  # Post-09:00 IST excluded!
            self.assertIn("upstox-ratios-ine000f01019-2025-12-31-r1", revs_t)
            self.assertIn("upstox-sh-ine000f01019-2025-12-31-r1", revs_t)
            self.assertIn("macro-RBI_REPO-2026-02-09-r1", revs_t)



if __name__ == "__main__":
    unittest.main()
