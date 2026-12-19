from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from agentic_trading_lab.market_observations import Bar, BarSeries, Release, Split, Vintage, check_series
from agentic_trading_lab.market_snapshot import (
    FictionalMarket, MarketSnapshotPort, Surveillance, preflight, read_snapshot,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.simulator import HoldingBasis, IdempotencyConflictError, ValidationError


EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


class MarketSnapshotTests(unittest.TestCase):
    def setUp(self):
        self.example = json.loads((EXAMPLES / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(self.example["request"])
        self.port = FictionalMarket(self.request.session)
        self.at = self.request.cutoff

    def snapshot(self, batch):
        port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        port.read.return_value = batch
        return read_snapshot(self.request, port, at=self.at)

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
