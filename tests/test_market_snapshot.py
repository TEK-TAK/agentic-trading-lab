from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError as SchemaError

from agentic_trading_lab.evidence_records import FictionalEvidence, SourceSuggestion
from agentic_trading_lab.market import Move
from agentic_trading_lab.market_features import market_features
from agentic_trading_lab.market_observations import Bar, BarSeries, Release, Split, Vintage, check_series
from agentic_trading_lab.market_records import FixtureMarket
from agentic_trading_lab.market_snapshot import (
    FictionalMarket, MarketSnapshotPort, Surveillance, preflight, read_snapshot,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.simulator import HoldingBasis, IdempotencyConflictError, ValidationError


EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


class AcquisitionPreviewTests(unittest.TestCase):
    def test_offline_preview_is_scoped_repeatable_and_operator_only(self):
        from fastapi.testclient import TestClient
        from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app

        path = "/market/v2/collections/preview"
        body = {"adapter": "evidence-v1", "cutoff": "2026-12-17T09:00:00+05:30"}
        app = create_market_app(token="operator", viewer_token="viewer",
                                supervised_dsn="host=/run/r2p-test dbname=unused")
        client = TestClient(app)
        self.addCleanup(client.close)
        self.addCleanup(app.state.manual_runs.executor.shutdown)
        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("psycopg.connect", side_effect=AssertionError("No database")):
            self.assertEqual(client.post(path, json=body).status_code, 401)
            client.headers["Authorization"] = "Bearer viewer"
            self.assertEqual(client.post(path, json=body).status_code, 403)
            client.headers["Authorization"] = "Bearer operator"
            for invalid in ({"adapter": "../other"}, {"url": "https://example.invalid"},
                            {"cutoff": "2026-12-17T09:00:00"}, {"data_class": "historical"}):
                self.assertEqual(client.post(path, json={**body, **invalid}).status_code, 422)
            result = client.post(path, json=body)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertNotIn("Baywing", result.text)
            self.assertEqual(sum(result.json()["counts"].values()), 5)
            self.assertFalse(result.json()["stored"])
            self.assertEqual(client.post(path, json=body).json(), result.json())
            early = client.post(path, json={**body, "cutoff": "2020-01-01T00:00:00Z"})
            self.assertEqual(early.json()["status"], "empty")
            markets = [client.post(path, json={**body, "adapter": name}).json()
                       for name in ("generic-v1", "upstox-shaped-v1")]
            self.assertEqual(markets[0]["counts"], markets[1]["counts"])
            self.assertGreater(markets[0]["counts"]["listing"], 0)
            self.assertNotEqual(markets[0]["digest"], markets[1]["digest"])
            with patch.object(Path, "read_bytes", side_effect=FileNotFoundError("private")):
                self.assertEqual(client.post(path, json=body).status_code, 503)
            with patch.object(Path, "read_bytes", return_value=b"{}"):
                self.assertEqual(client.post(path, json=body).status_code, 422)


class MarketSnapshotTests(unittest.TestCase):
    def test_unpriced_research_keeps_filings_but_never_ranks_or_relaxes_permissions(self):
        batch = self.port.read(self.request.session)
        source = self.port.source
        port = Mock(spec=MarketSnapshotPort, source=replace(
            source, coverage=source.coverage.model_copy(update={"market": "missing"}),
        ))
        port.read.return_value = batch
        with self.assertRaisesRegex(ValidationError, "Missing required coverage: market"):
            read_snapshot(self.request, port, at=self.at)
        port.read.assert_not_called()
        snapshot = read_snapshot(self.request, port, at=self.at, purpose="research_only")
        self.assertFalse(snapshot.screen.ranked)
        self.assertTrue(snapshot.research_candidates)
        self.assertTrue(all(not c.history for c in snapshot.research_candidates))
        self.assertIn("prices unavailable", snapshot.manifest.exceptions)
        port.source = replace(port.source, permitted_uses=("view",))
        with self.assertRaisesRegex(ValidationError, "Missing permission"):
            read_snapshot(self.request, port, at=self.at, purpose="research_only")
        port.read.assert_called_once()
        port.source = source
        port.read.return_value = replace(batch, day=replace(batch.day, history=()))
        with self.assertRaisesRegex(ValidationError, "price history"):
            read_snapshot(self.request, port, at=self.at)

    def setUp(self):
        self.example = json.loads((EXAMPLES / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(self.example["request"])
        self.port = FictionalMarket(self.request.session)
        self.at = self.request.cutoff

    def snapshot(self, batch):
        port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        port.read.return_value = batch
        return read_snapshot(self.request, port, at=self.at)

    def feature_batch(self):
        batch = self.port.read(self.request.session)
        sessions = tuple(date(2026, 12, d) for d in (9, 10, 11, 14, 15, 16))
        universe = replace(batch.universe, sessions=sessions + batch.universe.sessions[1:],
                           listings=tuple(replace(p, valid_from=sessions[0]) for p in batch.universe.listings))

        def series(code, venue, prices, volumes):
            bars = []
            for day, opening, volume in zip(sessions, prices, volumes, strict=True):
                stamp = self.at.replace(day=day.day, hour=16)
                vintage = Vintage("daily", 1, stamp, stamp, stamp)
                price = Decimal(opening)
                bars.append(Bar(day, vintage, price, price, price, price, volume))
            return BarSeries(code, venue, sessions[0], sessions[-1], tuple(bars))

        a = series("A", "NSE", [200] * 5 + [110], [50] * 5 + [150])
        split = Split(replace(a.bars[-1].vintage, source="split-A"), self.at - timedelta(days=1), 2)
        b = series("B", "BSE", [100, 90, 90, 90, 90, 81], [100] * 5 + [0])
        c = series("C", "NSE", [100] * 6, [0] * 5 + [80])
        history = tuple(
            Move(name, day, self.at.replace(day=day.day, hour=16), Decimal(amount if day == sessions[-1] else 0))
            for name, amount in (("sector", 200), ("market", -100)) for day in sessions[1:]
        )
        return replace(batch, day=replace(batch.day, history=history), universe=universe,
                       bars=(replace(a, splits=(split,)), b, c))

    def test_market_features_split_adjusted_price_volume_breadth_and_matched_strength(self):
        snapshot = self.snapshot(self.feature_batch())
        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("psycopg.connect", side_effect=AssertionError("No database access")):
            result = market_features(snapshot)
        self.assertEqual(result.snapshot_hash, snapshot.screen.snapshot_hash)
        self.assertEqual([d.day for d in result.sessions], [10, 11, 14, 15, 16])
        self.assertEqual([(r.code, r.venue) for r in result.rows], [("A", "NSE"), ("B", "BSE"), ("C", "NSE")])
        a, b, c = result.rows
        # The split restates 200 INR and 50 shares to 100 INR and 100 shares.
        self.assertEqual((a.last_open_inr, a.last_pct, a.volume_shares, a.relative_volume_5x), (110, 10, 150, 1.5))
        self.assertAlmostEqual(a.momentum_5_pct, 10)
        self.assertAlmostEqual(a.volatility_5_pct, 4)
        self.assertAlmostEqual(a.sector_excess_5_pp, 8)
        self.assertAlmostEqual(a.market_excess_5_pp, 11)
        self.assertAlmostEqual(b.momentum_5_pct, -19)
        self.assertAlmostEqual(b.volatility_5_pct, 24 ** 0.5)
        self.assertEqual(b.relative_volume_5x, 0)
        self.assertIsNone(c.relative_volume_5x)
        self.assertIn("zero prior volume", c.gaps)
        breadth = result.breadth
        self.assertEqual((breadth.universe_size, breadth.eligible), (6, 3))
        self.assertEqual((breadth.advancing, breadth.declining, breadth.unchanged), (1, 1, 1))
        self.assertAlmostEqual(breadth.advancing_pct, 100 / 3)
        self.assertEqual([x.code for x in result.exclusions], ["D", "E", "F"])

    def test_market_features_do_not_pad_warm_up_or_shift_a_missing_benchmark(self):
        batch = self.feature_batch()
        a, b, c = batch.bars
        short = replace(a, start=a.bars[1].session, bars=a.bars[1:])
        early = market_features(self.snapshot(replace(batch, bars=(short,))))
        self.assertFalse(early.rows)
        self.assertIsNone(early.breadth.advancing_pct)
        self.assertIn("five aligned", early.exclusions[0].reason)
        history = tuple(m for m in batch.day.history if not (m.series == "sector" and m.end_session.day == 11))
        gap = market_features(self.snapshot(replace(batch, day=replace(batch.day, history=history), bars=(short, b, c))))
        self.assertEqual([r.code for r in gap.rows], ["B", "C"])
        self.assertIsNone(gap.rows[0].sector_excess_5_pp)
        self.assertIn("incomplete sector benchmark", gap.rows[0].gaps)
        self.assertAlmostEqual(gap.rows[0].market_excess_5_pp, -18)

        tape = self.port.read(self.request.session)
        baseline = market_features(self.snapshot(tape))
        self.assertIsNone(baseline.rows[0].volume_shares)
        history = tuple(m for m in tape.day.history if not (m.series == "market" and m.end_session.day == 11))
        missing = market_features(self.snapshot(replace(tape, day=replace(tape.day, history=history))))
        self.assertEqual(missing.sessions, baseline.sessions)
        self.assertIsNone(missing.rows[0].market_excess_5_pp)
        self.assertEqual(missing.rows[0].momentum_5_pct, baseline.rows[0].momentum_5_pct)

    def test_market_features_are_invariant_to_order_and_unavailable_revisions(self):
        batch = self.feature_batch()
        expected = market_features(self.snapshot(batch))
        a, b, c = batch.bars
        last = a.bars[-1]
        late = replace(last, volume=9999, vintage=replace(last.vintage, revision=2, available_from=self.at))
        future = replace(last, session=batch.day.session, vintage=replace(
            last.vintage, available_from=self.at + timedelta(hours=7)))
        later_split = replace(a.splits[0], effective_at=self.at, factor=10,
                              vintage=replace(a.splits[0].vintage, source="another-split"))
        changed = replace(a, bars=(future, late, *a.bars[::-1]), splits=(later_split, *a.splits))
        extra = (replace(batch.day.history[-1], known_at=self.at, change_inr=Decimal(5000)),
                 replace(batch.day.history[-1], end_session=batch.day.next_session, change_inr=Decimal(-5000)))
        day = replace(batch.day, history=extra + batch.day.history[::-1])
        universe = replace(batch.universe, listings=batch.universe.listings[::-1])
        actual = market_features(self.snapshot(replace(batch, day=day, universe=universe, bars=(c, b, changed))))
        self.assertEqual(actual, expected)
        self.assertEqual(actual.feature_id, expected.feature_id)
        on_time = replace(late, vintage=replace(late.vintage, available_from=self.at - timedelta(microseconds=1)))
        revised = market_features(self.snapshot(replace(batch, bars=(replace(a, bars=(*a.bars, on_time)), b, c))))
        self.assertNotEqual(revised.feature_id, expected.feature_id)
        self.assertEqual(revised.rows[0].volume_shares, 9999)

    def test_fictional_evidence_revisions_respect_cutoff_and_keep_one_story(self):
        pack = FictionalEvidence.model_validate_json((EXAMPLES / "evidence-v1.json").read_bytes())
        morning = pack.at(self.at)
        self.assertEqual(morning.coverage, {"filing": 1, "news": 1, "ownership": 1, "participant": 1, "economic": 1})
        self.assertFalse(morning.quarantined)
        self.assertEqual(morning, pack.model_copy(update={"records": pack.records[::-1] + pack.records}).at(self.at))
        early = pack.model_copy(update={"records": tuple(row for row in pack.records if row.revision == 1)})
        self.assertEqual(morning, early.at(self.at))
        port = FixtureMarket(EXAMPLES / "generic-v1.json", "generic-v1", evidence=morning)
        request = self.request.model_copy(update={"batch_id": port.source.batch_id})
        snapshot = read_snapshot(request, port, at=self.at)
        self.assertEqual(snapshot.manifest.coverage.participants, "partial")
        excluded, = snapshot.screen.excluded
        company = excluded.candidate
        news, = [f for f in company.evidence if f.kind == "news"]
        self.assertEqual(news.text, "Baywing revisits fuel contracts")
        self.assertEqual({news.source, *(source for source, _ in news.other_publications)}, {
            "fixture-wire:wire-7", "fixture-daily:daily-2", "fixture-report:report-5",
        })
        self.assertEqual({f.kind for f in company.evidence}, {"news", "ownership", "filing"})
        self.assertEqual({f.kind for f in snapshot.screen.context}, {"participant", "macro"})
        self.assertTrue(all(f.issuer == "GLOBAL" for f in snapshot.screen.context))
        for minutes, expected in ((0, (1, 1, 1)), (1, (1, 2, 1)), (5, (1, 2, 1)),
                                  (6, (2, 2, 1)), (150, (2, 2, 1)), (151, (2, 2, 2))):
            window = pack.at(self.at + timedelta(minutes=minutes))
            revisions = {group[0].data.family: group[0].revision for group in window.reports}
            self.assertEqual((revisions["filing"], revisions["participant"], revisions["economic"]), expected)
        self.assertEqual(read_snapshot(request, port, at=self.at), snapshot)
        with self.assertRaisesRegex(ValidationError, "decision cutoff"):
            port.read("2026-12-18")

    def test_conflicting_copy_and_proposed_source_cannot_add_evidence_or_activate_collection(self):
        pack = FictionalEvidence.model_validate_json((EXAMPLES / "evidence-v1.json").read_bytes())
        copy = next(r for r in pack.records if r.source_id == "fixture-report")
        conflict = copy.model_copy(update={"data": copy.data.model_copy(update={"headline": "Changed report"})})
        proposed = copy.model_copy(update={"source_id": "proposed-local-paper", "origin_id": "new-story"})
        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("httpx.Client.get", side_effect=AssertionError("No collection")), \
                patch("psycopg.connect", side_effect=AssertionError("No grants or writes")):
            result = pack.model_copy(update={"records": (*pack.records, conflict, proposed)}).at(self.at)
            self.assertEqual(result.coverage["news"], 1)
            self.assertEqual({r.content_hash for r in result.quarantined}, {copy.content_hash, conflict.content_hash})
            self.assertEqual(result.suggestions, pack.suggestions)
            port = FixtureMarket(EXAMPLES / "generic-v1.json", "generic-v1", evidence=result)
            request = self.request.model_copy(update={"batch_id": port.source.batch_id})
            exceptions = read_snapshot(request, port, at=self.at).manifest.exceptions
            self.assertIn("news: quarantined evidence", exceptions)
            self.assertIn("news: suggested source proposed-local-paper not enabled", exceptions)
            self.assertTrue(all("proposed" not in f.source for f in result.publications))
            self.assertEqual(pack.model_copy(update={"records": (proposed,)}).at(self.at).coverage["news"], 0)
            with self.assertRaises(SchemaError):
                SourceSuggestion.model_validate({"family": "news", "source_id": "other", "enabled": True})
        raw = json.loads((EXAMPLES / "evidence-v1.json").read_text())
        flow = next(row for row in raw["records"] if row["data"]["family"] == "participant")
        flow["data"]["issuer"] = "Baywing"
        with self.assertRaises(SchemaError):
            FictionalEvidence.model_validate_json(json.dumps(raw))

    def test_fixture_adapters_agree_on_economics_without_sharing_source_identity(self):
        facts = self.port.read(self.request.session).day.facts
        providers = (
            FixtureMarket(EXAMPLES / "generic-v1.json", "generic-v1", facts),
            FixtureMarket(EXAMPLES / "upstox-shaped-v1.json", "upstox-shaped-v1", facts),
        )
        paired = []
        with patch("socket.socket.connect", side_effect=AssertionError("Offline fixtures only")):
            for port in providers:
                snapshots = []
                for session in ("2026-12-17", "2026-12-18", "2026-12-21"):
                    request = self.request.model_copy(update={"session": session, "batch_id": port.source.batch_id})
                    snapshots.append(read_snapshot(request, port, at=request.cutoff))
                before, after, delisted = snapshots
                self.assertEqual(before.screen.coverage["securities"], 1)
                self.assertEqual(before.screen.coverage["dual_listed"], 1)
                self.assertEqual([(p.listing.venue, p.symbol) for p in before.membership.listings],
                                 [("BSE", "WING"), ("NSE", "WING")])
                self.assertEqual([(p.listing.venue, p.symbol) for p in after.membership.listings],
                                 [("BSE", "WING"), ("NSE", "BAYWING")])
                self.assertEqual([p.listing.venue for p in delisted.membership.listings], ["NSE"])
                self.assertEqual(delisted.membership.listings[0].listing.security.code, "INE000X01011")
                self.assertFalse(any(s.splits for s in before.series))
                nse = next(s for s in after.series if s.venue == "NSE")
                self.assertEqual([b.opening for b in nse.raw], [500, 250])
                self.assertEqual(nse.adjusted_opens, (250, 250))
                self.assertEqual(nse.moves()[0].change_inr, 0)
                self.assertTrue(next(s for s in after.series if s.venue == "BSE").issues)
                self.assertFalse(port.window(self.at).opening_quotes(self.at.date()))
                window = port.window(self.at + timedelta(days=1))
                self.assertEqual(window.quarantined, ())
                quotes = window.opening_quotes(self.at.date())
                self.assertEqual(set(quotes), {("INE000X01011", "NSE")})
                self.assertEqual(quotes["INE000X01011", "NSE"].price, 250)
                paired.append({r.economics: r.provenance for r in window.records})
        left, right = paired
        self.assertEqual(len(left), 7)
        self.assertEqual(left.keys(), right.keys())
        for item, source in left.items():
            self.assertNotEqual(source.source_id, right[item].source_id)
            self.assertNotEqual(source.provider_key, right[item].provider_key)
            self.assertNotEqual(source.payload_hash, right[item].payload_hash)
            self.assertEqual(source.published_at, right[item].published_at)
            self.assertNotEqual(source.received_at, right[item].received_at)

    def test_fixture_retry_preserves_first_receipt_and_conflicts_fail_closed(self):
        port = FixtureMarket(EXAMPLES / "generic-v1.json", "generic-v1")
        cutoff = self.at + timedelta(days=1)
        expected = port.window(cutoff)
        payload = json.loads(port.path.read_text())
        rows = payload["records"]
        retry = [dict(row, received_at="2026-12-17T12:00:00Z", available_from="2026-12-17T12:00:00Z")
                 for row in rows]
        with TemporaryDirectory() as tmp:
            replay = replace(port, path=Path(tmp) / "retry.json")
            payload["records"] = retry + rows[::-1]
            replay.path.write_text(json.dumps(payload))
            self.assertEqual(replay.window(cutoff), expected)
            retry[-1]["data"] = {**retry[-1]["data"], "price": "999"}
            replay.path.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValidationError, "Conflicting source event"):
                replay.window(cutoff)
            retry[-1]["revision"] = 2
            replay.path.write_text(json.dumps(payload))
            self.assertEqual(replay.window(self.at + timedelta(hours=3)).opening_quotes(self.at.date())[
                "INE000X01011", "NSE"].price, 250)
            self.assertEqual(replay.window(cutoff).opening_quotes(self.at.date())["INE000X01011", "NSE"].price, 999)

    def test_fixture_quarantine_never_substitutes_candle_or_guesses_an_open(self):
        original = json.loads((EXAMPLES / "upstox-shaped-v1.json").read_text())
        cutoff = self.at + timedelta(days=1)
        with TemporaryDirectory() as tmp:
            port = FixtureMarket(Path(tmp) / "invalid.json", "upstox-shaped-v1")
            for field, value in (("opening_basis", "last_price"), ("ohlc", []),
                                 ("instrument_key", "NSE_EQ|UNKNOWN"), ("currency", "USD")):
                with self.subTest(field=field):
                    quote = original["records"][-1]
                    changed = {**quote, "data": {**quote["data"], field: value}}
                    payload = {**original, "records": [*original["records"][:-1], changed]}
                    port.path.write_text(json.dumps(payload))
                    window = port.window(cutoff)
                    self.assertEqual(len(window.quarantined), 1)
                    self.assertFalse(any(r.economics.kind == "opening" for r in window.records))
                    with self.assertRaisesRegex(ValidationError, "quarantined"):
                        window.opening_quotes(self.at.date())
            quote = original["records"][-1]
            quote["available_from"] = cutoff.isoformat()
            port.path.write_text(json.dumps(original))
            self.assertEqual(port.window(cutoff).opening_quotes(self.at.date()), {})
            self.assertTrue(port.window(cutoff + timedelta(microseconds=1)).opening_quotes(self.at.date()))
            earlier = port.read("2026-12-18")
            quote["data"]["ohlc"] = []
            port.path.write_text(json.dumps(original))
            self.assertEqual(port.read("2026-12-18"), earlier)
            self.assertTrue(port.window(cutoff + timedelta(microseconds=1)).quarantined)
            quote["data"]["ohlc"] = {"open": 250}
            del quote["received_at"]
            port.path.write_text(json.dumps(original))
            self.assertTrue(port.window(cutoff).quarantined)

    def test_provider_key_must_match_the_period_and_issuer(self):
        with TemporaryDirectory() as tmp:
            port = FixtureMarket(Path(tmp) / "dated.json", "generic-v1")
            data = json.loads((EXAMPLES / "generic-v1.json").read_text())
            opening = data["records"][-1]["data"]
            opening["provider_key"] = "N-539"  # Key is not valid until the rename on the 18th.
            port.path.write_text(json.dumps(data))
            window = port.window(self.at + timedelta(days=1))
            self.assertIn("no unique dated listing", window.quarantined[0])
            data["records"][2]["data"]["issuer_id"] = "other"
            port.path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValidationError, "Inconsistent issuer"):
                port.window(self.at + timedelta(days=1))

    def test_preflight_precedes_payload_and_rejects_even_authorized_history(self):
        port = Mock(spec=MarketSnapshotPort)
        with patch("socket.socket.connect", side_effect=AssertionError), \
                patch("agentic_trading_lab.market_snapshot.market_day", side_effect=AssertionError):
            for changes, kwargs, reason in (
                ({"data_class": "historical", "authorization_id": "auth-1",
                  "permitted_uses": ("paper", "training", "retention")}, {}, "disabled"),
                ({"data_class": "historical", "permitted_uses": ("paper",)},
                 {"allow_historical": True}, "authorization_id"),
                ({"data_class": "historical", "authorization_id": "fyers-1",
                  "permitted_uses": ("paper",), "prohibited_uses": ("virtual_trading_prohibited",)},
                 {"allow_historical": True}, "Prohibited use"),
                ({"data_class": "historical", "authorization_id": "upstox-1",
                  "permitted_uses": ("paper", "replay")},
                 {"allow_historical": True, "require_external_model": True}, "external_model"),
                ({"permitted_uses": ("view",)}, {}, "Missing permission"),
                ({"expires_at": self.at}, {}, "expired"),
                ({"batch_id": "another-batch"}, {}, "substitution"),
            ):
                port.source = replace(self.port.source, **changes)
                with self.subTest(changes=changes), self.assertRaisesRegex(ValidationError, reason):
                    read_snapshot(self.request, port, at=self.at, **kwargs)
        port.read.assert_not_called()

    def test_authorized_historical_snapshot_is_admitted_only_when_explicitly_enabled(self):
        batch = self.port.read(self.request.session)
        hist_source = replace(
            self.port.source, data_class="historical", authorization_id="upstox-analytics-v1",
            permitted_uses=("paper", "replay", "external_model"),
            expires_at=self.at + timedelta(days=30),
        )
        port = Mock(spec=MarketSnapshotPort, source=hist_source)
        port.read.return_value = batch
        snapshot = read_snapshot(
            self.request, port, at=self.at, allow_historical=True, require_external_model=True,
        )
        self.assertTrue(snapshot.readiness.historical_ready)
        self.assertEqual(snapshot.manifest.data_class, "historical")
        self.assertEqual(snapshot.manifest.authorization_id, "upstox-analytics-v1")
        with self.assertRaisesRegex(ValidationError, "fictional"):
            market_features(snapshot)

    def test_readiness_exposes_limits_and_both_versions_match_their_frozen_screens(self):
        for graph, name in (("predecision-v1", "original"), ("five-branch-v2", "candidate")):
            sample = json.loads((EXAMPLES / f"{graph}.json").read_text())
            request = ResearchRunRequest.model_validate(sample["request"])
            snapshot = read_snapshot(request, FictionalMarket(request.session, name), at=self.at)
            self.assertEqual(snapshot.screen.snapshot_hash, sample["expected"]["snapshot_hash"])
            self.assertEqual(snapshot.screen.decision_id, sample["expected"]["decision_id"])
            self.assertFalse(snapshot.readiness.historical_ready)
            self.assertEqual(snapshot.readiness.purpose, "paper")
            self.assertEqual(snapshot.manifest.coverage.model_dump(), {
                "market": "partial", "company": "partial", "participants": "missing", "macro": "partial",
            })
            self.assertIn("fixed sample", snapshot.manifest.universe)
        report = preflight(self.port.source, purpose="external_processing", at=self.at)
        self.assertFalse(report.allowed)
        self.assertIn("external_processing", report.reasons[0])

    def test_membership_preserves_dual_listings_classes_and_as_of_symbols(self):
        batch = self.port.read(self.request.session)
        first, *others = batch.universe.listings
        tomorrow = date(2026, 12, 18)
        renamed = replace(first, symbol="NEW", valid_from=tomorrow)
        old = replace(first, symbol="OLD", valid_until=tomorrow)
        other_class = replace(first, symbol="PREF", series="P1", listing=replace(
            first.listing, security=replace(first.listing.security, code="A-PREF"),
        ))
        inactive = replace(other_class, symbol="INACTIVE", valid_until=batch.day.session)
        members = (old, renamed, other_class, inactive, *others)
        universe = replace(batch.universe, listings=members, expected_listings=20)
        result = self.snapshot(replace(batch, universe=universe))
        self.assertIn("9/20", result.manifest.universe)
        self.assertIn("fixed sample", result.manifest.universe)
        self.assertEqual((result.screen.coverage["securities"], result.screen.coverage["issuers"],
                          result.screen.coverage["dual_listed"]), (7, 6, 2))
        self.assertEqual({x.symbol for x in result.membership.listings if x.listing.security.code == "A"},
                         {"OLD", "A"})
        later = self.snapshot_on_18th(universe)
        self.assertIn("NEW", {x.symbol for x in later.listings})
        self.assertNotIn("OLD", {x.symbol for x in later.listings})
        for invalid in (replace(universe, listings=members + (old,)),
                        replace(universe, sessions=universe.sessions[1:]),
                        replace(universe, listings=(replace(first, listing=replace(first.listing, venue="X")),))):
            with self.assertRaises(ValidationError):
                self.snapshot(replace(batch, universe=invalid))

    def snapshot_on_18th(self, universe):
        day = FictionalMarket("2026-12-18").read("2026-12-18").day
        return universe.resolve(day, "BOTH")

    def test_surveillance_asm_restricts_entry_only_and_never_uses_later_notice(self):
        batch = self.port.read(self.request.session)
        notices = (
            Surveillance("B", "BSE", "ASM_STAGE_4", "asm", self.at - timedelta(minutes=45)),
            Surveillance("B", "NSE", "GSM", "gsm", self.at - timedelta(minutes=45)),
            Surveillance("B", "BSE", "NONE", "late", self.at),
        )
        result = self.snapshot(replace(batch, universe=replace(batch.universe, notices=notices)))
        rejected = {row.candidate.security.code: row.reasons for row in result.screen.excluded}
        self.assertIn("BSE: surveillance restriction", rejected["B"])
        self.assertEqual(rejected["E"][0], "NSE: suspended")
        self.assertIsNone(result.membership.exit_restriction("B", "BSE"))
        self.assertEqual(result.membership.exit_restriction("E", "NSE"), "suspended")
        self.assertIn("review holding", result.membership.exit_restriction("X", "BSE"))
        alternate = self.snapshot(replace(batch, universe=replace(batch.universe, notices=notices[:1])))
        self.assertEqual(next(r.candidate.chosen_venue for r in alternate.screen.ranked
                              if r.candidate.security.code == "B"), "NSE")

    def test_late_fx_release_and_revision_cannot_change_the_original_decision(self):
        published = self.at + timedelta(hours=4, minutes=30)
        fx = Release(date(2026, 12, 16), Vintage("USDINR", 1, published, published, published),
                     "Fictional exchange rate for the prior day")
        batch = self.port.read(self.request.session)
        self.assertEqual(self.snapshot(batch), self.snapshot(replace(batch, releases=(fx,))))
        self.port = FictionalMarket("2026-12-18")
        self.request = ResearchRunRequest.model_validate({
            **self.example["request"], "session": self.port.session, "batch_id": self.port.source.batch_id,
        })
        batch = replace(self.port.read(self.port.session), releases=(fx,))
        frozen = self.snapshot(batch)
        self.assertIn("USDINR-2026-12-16", {item.document for item in frozen.screen.context})
        late = replace(fx, text="Later correction", vintage=replace(
            fx.vintage, revision=2, available_from=self.request.cutoff,
        ))
        self.assertEqual(frozen, self.snapshot(replace(batch, releases=(late, fx))))
        self.assertNotEqual(frozen.screen.snapshot_hash, self.snapshot(replace(
            batch, releases=(fx, replace(late, vintage=replace(fx.vintage, revision=2))),
        )).screen.snapshot_hash)

    def test_corporate_action_split_changes_units_not_basis_or_returns(self):
        before = date(2026, 12, 15)
        after = date(2026, 12, 16)
        stamp = self.at - timedelta(hours=14)
        vintage = Vintage("daily", 1, stamp, stamp, stamp)
        bars = tuple(Bar(day, vintage, price, price, price, price, 150)
                     for day, price in ((before, Decimal(500)), (after, Decimal(250))))
        split = Split(replace(vintage, source="split-1"), self.at - timedelta(days=1), 2)
        series = BarSeries("B", "BSE", before, after, bars, (split, split))
        batch = self.port.read(self.request.session)
        universe = replace(batch.universe, sessions=(before, *batch.universe.sessions))
        snapshot = self.snapshot(replace(batch, universe=universe, bars=(series,)))
        checked = snapshot.series[0]
        self.assertEqual([bar.opening for bar in checked.raw], [500, 250])
        self.assertEqual(checked.adjusted_opens, (250, 250))
        row = next(row for row in snapshot.screen.ranked if row.candidate.security.code == "B")
        self.assertEqual(row.candidate.history[-1].change_inr, 0)
        self.assertEqual(snapshot, self.snapshot(replace(
            batch, universe=universe, bars=(replace(series, bars=bars[::-1], splits=(split,)),),
        )))
        original = HoldingBasis(10, Decimal("5000"))
        held_since = stamp - timedelta(days=2)
        adjusted = checked.restate_holding(original, held_since)
        self.assertEqual((adjusted.shares, adjusted.per_share_inr, adjusted.total_inr), (20, 250, 5000))
        self.assertEqual(checked.restate_holding(adjusted, held_since), adjusted)
        self.assertEqual(checked.restate_holding(original, stamp), original)
        with self.assertRaises(IdempotencyConflictError):
            adjusted.apply_split("split-1", 3)
        unknown = replace(series, splits=(replace(split, factor=None),))
        blocked = self.snapshot(replace(batch, universe=universe, bars=(unknown,)))
        self.assertFalse(blocked.series[0].adjusted_opens)
        self.assertIn("unresolved corporate action", blocked.manifest.exceptions[-1])
        remaining = next(r for r in blocked.screen.ranked if r.candidate.security.code == "B")
        self.assertEqual(remaining.candidate.chosen_venue, "NSE")

    def test_bar_quarantine_separates_closed_sessions_from_missing_and_invalid_quotes(self):
        friday, monday = date(2026, 12, 11), date(2026, 12, 14)
        t = self.at - timedelta(days=1)
        v = Vintage("official", 1, t, t, t)
        a = Bar(friday, v, Decimal(10), Decimal(11), Decimal(9), Decimal(10), 20)
        b = replace(a, session=monday)
        series = BarSeries("A", "NSE", friday, monday, (a, b))
        sessions = (friday, monday)
        self.assertFalse(check_series(series, sessions, self.at).issues)
        for bars, problem in (
            ((a, b, b), "duplicate"), ((a,), "gap"), ((a, replace(b, opening=None)), "missing opening"),
            ((a, replace(b, volume=-1)), "volume"), ((a, replace(b, high=Decimal(8))), "OHLC"),
            ((a, b, replace(b, session=friday + timedelta(days=1))), "outside"),
        ):
            with self.subTest(problem=problem):
                bad = check_series(replace(series, bars=bars), sessions, self.at)
                self.assertIn(problem, bad.issues[0].reason)
                with self.assertRaises(ValidationError):
                    bad.moves()


class MultiSourceSnapshotQualityTests(unittest.TestCase):
    def setUp(self):
        self.example = json.loads((EXAMPLES / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(self.example["request"])
        self.port = FictionalMarket(self.request.session)
        self.at = self.request.cutoff

    def test_source_policy_caps_grant_and_survives_frozen_question_round_trip(self):
        from agentic_trading_lab.llm_reader import LiveLLMReader, ReaderPermissionError
        from agentic_trading_lab.market_snapshot import ConstituentSourceGrant, assemble_multi_source_snapshot
        from agentic_trading_lab.research_context import FrozenResearchContext, freeze_research

        reader = LiveLLMReader(api_base="https://omniroute-runtime:20128/v1",
                               model_id="vio/Default", deep_model_id="vio/Default")
        routes = ("local", reader.destination, reader.deep_destination)
        source = replace(self.port.source, permitted_uses=("paper", "external_model"))
        grant = ConstituentSourceGrant(source, "1" * 64, routes)

        def assemble(destinations):
            other = replace(source, source_id="other", batch_id="other", permitted_destinations=destinations)
            return assemble_multi_source_snapshot(
                self.request, batch=self.port.read(self.request.session), at=self.at,
                grants=(grant, ConstituentSourceGrant(other, "2" * 64, routes)),
                combined_source_id="combined",
            )

        for invalid in ((), (reader.destination,)):
            with self.subTest(destinations=invalid), self.assertRaisesRegex(ValidationError, "local"):
                assemble(invalid)
        local = assemble(("local",))
        self.assertEqual(local.permitted_destinations, ("local",))
        self.assertNotIn("external_model", local.permitted_uses)
        limited = assemble(("local", reader.destination))
        self.assertNotEqual(limited.pinned_revision_digest, local.pinned_revision_digest)
        self.assertNotEqual(limited.snapshot.screen.snapshot_hash, local.snapshot.screen.snapshot_hash)
        with patch("agentic_trading_lab.research_memory.read_research_memory", return_value=([], [])):
            ctx = freeze_research(self.request, limited.snapshot, "fixture")
        restored = FrozenResearchContext.model_validate_json(ctx.model_dump_json())
        questions = restored.questions("company_ownership")
        self.assertTrue(questions)
        with patch.object(reader, "_check_grants") as check, \
                patch("agentic_trading_lab.llm_reader.read_secret", side_effect=AssertionError("No key access")):
            reader.validate_questions(questions)
            check.assert_called_once()
            with self.assertRaisesRegex(ReaderPermissionError, "destination"):
                reader.validate_questions(questions, deep=True)
            check.assert_called_once()
        self.assertEqual(reader.budget.requests_used, 0)

    def test_one_local_only_source_blocks_external_dispatch_and_pins_every_revision(self):
        from agentic_trading_lab.llm_reader import LiveLLMReader, ReaderPermissionError
        from agentic_trading_lab.market_snapshot import (
            ConstituentSourceGrant,
            SourcePolicy,
            assemble_multi_source_snapshot,
        )
        from agentic_trading_lab.research_context import freeze_research
        from agentic_trading_lab.research_contracts import FamilyCoverage

        vio_dest = "d" * 64
        rev_a = "1" * 64
        rev_b = "2" * 64
        rev_c = "3" * 64

        grant_a = ConstituentSourceGrant(
            source=SourcePolicy(
                source_id="bse-corporate-announcements",
                batch_id="batch-bse-01",
                data_class="historical",
                coverage=FamilyCoverage(market="missing", company="complete", participants="missing", macro="missing"),
                permitted_uses=("paper", "external_model"),
                expires_at=self.at + timedelta(days=10),
                universe="indian equities",
                authorization_id="auth-bse-01",
            ),
            revision_digest=rev_a,
            permitted_destinations=("local", vio_dest),
            last_receipt_at=self.at - timedelta(minutes=10),
            max_age_seconds=3600,
        )
        grant_b = ConstituentSourceGrant(
            source=SourcePolicy(
                source_id="rbi-dbie",
                batch_id="batch-rbi-01",
                data_class="historical",
                coverage=FamilyCoverage(market="missing", company="missing", participants="missing", macro="complete"),
                permitted_uses=("paper", "external_model"),
                expires_at=self.at + timedelta(days=5),
                universe="domestic macro",
                authorization_id="auth-rbi-01",
            ),
            revision_digest=rev_b,
            permitted_destinations=("local", vio_dest),
            last_receipt_at=self.at - timedelta(minutes=20),
            max_age_seconds=3600,
        )
        grant_c_local_only = ConstituentSourceGrant(
            source=SourcePolicy(
                source_id="fbil-reference-rates",
                batch_id="batch-fbil-01",
                data_class="historical",
                coverage=FamilyCoverage(market="missing", company="missing", participants="missing", macro="partial"),
                permitted_uses=("paper",),
                prohibited_uses=("external_model",),
                expires_at=self.at + timedelta(days=2),
                universe="domestic fx",
                authorization_id="auth-fbil-01",
            ),
            revision_digest=rev_c,
            permitted_destinations=("local",),
            last_receipt_at=self.at - timedelta(minutes=5),
            max_age_seconds=1800,
        )

        batch = self.port.read(self.request.session)
        request = self.request.model_copy(update={"batch_id": "combined-batch-17"})

        # Local deterministic research_only assembly succeeds and pins all three revision digests.
        assembled = assemble_multi_source_snapshot(
            request,
            batch=batch,
            grants=(grant_a, grant_b, grant_c_local_only),
            combined_source_id="multi-source-17",
            combined_authorization_id="auth-combined-17",
            at=self.at,
            purpose="research_only",
            allow_historical=True,
            destination="local",
        )
        self.assertEqual(assembled.permitted_uses, ("paper",))
        self.assertEqual(assembled.permitted_destinations, ("local",))
        self.assertTrue(assembled.allows_destination("local"))
        self.assertFalse(assembled.allows_destination(vio_dest))
        self.assertEqual(
            [g.revision_digest for g in assembled.constituent_grants],
            [rev_a, rev_b, rev_c],
        )
        self.assertEqual(assembled.snapshot.manifest.expires_at, self.at + timedelta(days=2))
        self.assertEqual(assembled.snapshot.manifest.permitted_uses, ("paper",))

        # Requesting external_model or non-local destination on the combined snapshot fails closed!
        with self.assertRaisesRegex(ValidationError, "external_model"):
            assemble_multi_source_snapshot(
                request,
                batch=batch,
                grants=(grant_a, grant_b, grant_c_local_only),
                combined_source_id="multi-source-17",
                combined_authorization_id="auth-combined-17",
                at=self.at,
                purpose="research_only",
                allow_historical=True,
                require_external_model=True,
            )
        with self.assertRaisesRegex(ValidationError, "destination"):
            assemble_multi_source_snapshot(
                request,
                batch=batch,
                grants=(grant_a, grant_b, grant_c_local_only),
                combined_source_id="multi-source-17",
                combined_authorization_id="auth-combined-17",
                at=self.at,
                purpose="research_only",
                allow_historical=True,
                destination=vio_dest,
            )

        # Downstream LiveLLMReader also blocks questions derived from the restricted combined snapshot.
        with patch("agentic_trading_lab.research_memory.read_research_memory", return_value=([], [])):
            ctx = freeze_research(request, assembled.snapshot, "fixture", allow_historical=True)
        reader = LiveLLMReader(
            api_base="https://omniroute-runtime:20128/v1",
            model_id="vio/analyst",
            deep_model_id="vio/critic",
        )
        with self.assertRaisesRegex(ReaderPermissionError, "external_model"):
            reader.validate_questions(ctx.questions("company_ownership"))

    def test_holiday_non_session_delayed_filing_superseded_and_cutoff_exclusions_without_prices(self):
        from agentic_trading_lab.market import Fact
        from agentic_trading_lab.market_snapshot import (
            ConstituentSourceGrant,
            SourcePolicy,
            assemble_multi_source_snapshot,
        )
        from agentic_trading_lab.research_contracts import FamilyCoverage
        from agentic_trading_lab.retrieval import session_cutoff_ist

        # Declare Dec 16 as an exchange holiday between Dec 15 (previous_session) and Dec 17 (decision session),
        # with Dec 18 as next_session, and zero price history / bars.
        base_batch = self.port.read("2026-12-17")
        tue, wed_holiday, thu_session, fri_next = (
            date(2026, 12, 15),
            date(2026, 12, 16),
            date(2026, 12, 17),
            date(2026, 12, 18),
        )
        cutoff = session_cutoff_ist("2026-12-17", "09:00")
        pub_early = cutoff - timedelta(minutes=30)
        avail_delayed = cutoff - timedelta(minutes=13)  # 17-minute (1020s) delivery delay

        rev1 = Fact(
            issuer="Baywing",
            kind="filing",
            source="bse:ann-1",
            document="baywing-q3",
            revision=1,
            published_at=pub_early - timedelta(minutes=10),
            received_at=pub_early - timedelta(minutes=9),
            available_at=pub_early - timedelta(minutes=9),
            text="Initial Q3 capacity update.",
        )
        rev2_delayed = Fact(
            issuer="Baywing",
            kind="filing",
            source="bse:ann-1",
            document="baywing-q3",
            revision=2,
            published_at=pub_early,
            received_at=pub_early + timedelta(minutes=1),
            available_at=avail_delayed,
            text="Revised Q3 capacity update (+6%).",
        )
        exact_0900 = Fact(
            issuer="Baywing",
            kind="filing",
            source="bse:ann-2",
            document="baywing-exact-cutoff",
            revision=1,
            published_at=cutoff - timedelta(minutes=1),
            received_at=cutoff,
            available_at=cutoff,
            text="Arrived at 09:00:00 IST sharp; must be excluded.",
        )
        future_0915 = Fact(
            issuer="Baywing",
            kind="filing",
            source="bse:ann-3",
            document="baywing-future",
            revision=1,
            published_at=cutoff + timedelta(minutes=10),
            received_at=cutoff + timedelta(minutes=11),
            available_at=cutoff + timedelta(minutes=15),
            text="Future arrival after cutoff.",
        )
        macro_ok = Fact(
            issuer="GLOBAL",
            kind="macro",
            source="rbi:rate-1",
            document="rbi-repo",
            revision=1,
            published_at=cutoff - timedelta(hours=2),
            received_at=cutoff - timedelta(hours=2),
            available_at=cutoff - timedelta(hours=2),
            text="Repo rate unchanged.",
        )

        listings = tuple(
            replace(lp, valid_from=tue) for lp in base_batch.universe.listings
        )
        universe = replace(
            base_batch.universe,
            sessions=(tue, thu_session, fri_next),
            listings=listings,
            holidays=(wed_holiday,),
        )
        day = replace(
            base_batch.day,
            previous_session=tue,
            session=thu_session,
            next_session=fri_next,
            history=(),
            facts=(rev1, rev2_delayed, exact_0900, future_0915, macro_ok),
        )
        unpriced_batch = replace(base_batch, day=day, universe=universe, bars=(), warmup_sessions=())
        grant = ConstituentSourceGrant(
            source=SourcePolicy(
                source_id="bse-corporate-announcements",
                batch_id="unpriced-holiday-batch",
                data_class="historical",
                coverage=FamilyCoverage(market="missing", company="complete", participants="missing", macro="complete"),
                permitted_uses=("paper",),
                expires_at=cutoff + timedelta(days=7),
                universe="indian equities",
                authorization_id="auth-bse-research",
            ),
            revision_digest="a" * 64,
            permitted_destinations=("local",),
        )
        request = self.request.model_copy(update={"batch_id": "unpriced-holiday-batch"})

        # Paper-book mode must still block when prices are missing.
        with self.assertRaisesRegex(ValidationError, "Missing required coverage: market"):
            assemble_multi_source_snapshot(
                request,
                batch=unpriced_batch,
                grants=(grant,),
                combined_source_id="bse-corporate-announcements",
                combined_authorization_id="auth-bse-research",
                at=cutoff,
                purpose="paper_book",
                allow_historical=True,
            )

        # Research-only mode classifies Dec 16 as a holiday non-session, records delivery delay,
        # excludes 09:00:00 IST & future arrivals, admits pre-cutoff disclosures, and blocks trade screening.
        assembled = assemble_multi_source_snapshot(
            request,
            batch=unpriced_batch,
            grants=(grant,),
            combined_source_id="bse-corporate-announcements",
            combined_authorization_id="auth-bse-research",
            at=cutoff,
            purpose="research_only",
            allow_historical=True,
        )
        q = assembled.quality
        self.assertEqual(q.holiday_non_sessions, (wed_holiday,))
        self.assertFalse(q.prices_available)
        self.assertTrue(q.trade_screening_blocked)
        self.assertEqual(assembled.snapshot.screen.ranked, ())
        self.assertTrue(assembled.snapshot.research_candidates)
        self.assertEqual(q.superseded_corrections, 1)
        self.assertEqual(q.exact_cutoff_excluded, 1)
        self.assertEqual(q.future_excluded, 1)
        self.assertEqual(q.max_delivery_delay_seconds, 1020.0)
        baywing_cand = next(c for c in assembled.snapshot.research_candidates if c.security.code == "B")
        self.assertEqual([f.text for f in baywing_cand.evidence], ["Revised Q3 capacity update (+6%)."])
