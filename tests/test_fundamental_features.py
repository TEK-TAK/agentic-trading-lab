from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError as SchemaError

from agentic_trading_lab.evidence_records import FictionalEvidence
from agentic_trading_lab.fundamental_features import (
    FundamentalMacroPack,
    FundamentalRevision,
    MacroSeriesRevision,
    OwnershipRevision,
    ParticipantFlowRevision,
    ReportedAmount,
    fundamental_event_features,
    normalize_macro_value,
    normalize_monetary_inr_crore,
    normalize_pct,
)
from agentic_trading_lab.market_snapshot import FictionalMarket, MarketSnapshotPort, read_snapshot
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.simulator import ValidationError

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


class FundamentalFeatureTests(unittest.TestCase):
    def setUp(self):
        sample = json.loads((EXAMPLES / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(sample["request"])
        self.port = FictionalMarket(self.request.session)
        self.at = self.request.cutoff
        self.snapshot = read_snapshot(self.request, self.port, at=self.at)
        self.pack = FundamentalMacroPack.model_validate_json((EXAMPLES / "fundamentals-macro-v1.json").read_bytes())
        self.evidence = FictionalEvidence.model_validate_json((EXAMPLES / "evidence-v1.json").read_bytes())

    def test_unit_normalization_across_monetary_rates_currency_commodity_and_flows(self):
        self.assertEqual(normalize_monetary_inr_crore(Decimal("10000000"), "INR"), (Decimal("1"), "INR_CRORE"))
        self.assertEqual(normalize_monetary_inr_crore(Decimal("10000"), "INR_THOUSAND"), (Decimal("1"), "INR_CRORE"))
        self.assertEqual(normalize_monetary_inr_crore(Decimal("100"), "INR lakh"), (Decimal("1"), "INR_CRORE"))
        self.assertEqual(normalize_monetary_inr_crore(Decimal("10"), "INR_MILLION"), (Decimal("1"), "INR_CRORE"))
        self.assertEqual(normalize_monetary_inr_crore(None, "INR_CRORE"), (None, "INR_CRORE"))

        self.assertEqual(normalize_pct(Decimal("4500"), "bps"), (Decimal("45"), "pct"))
        self.assertEqual(normalize_pct(Decimal("0.45"), "ratio"), (Decimal("45"), "pct"))
        self.assertEqual(normalize_pct(Decimal("6.80"), "percent_per_annum"), (Decimal("6.80"), "pct"))

        self.assertEqual(normalize_macro_value("currency", Decimal("8241"), "paise_per_USD"), (Decimal("82.41"), "INR_per_USD"))
        self.assertEqual(normalize_macro_value("commodity", Decimal("7450"), "cents_per_bbl"), (Decimal("74.50"), "USD_per_bbl"))
        self.assertEqual(normalize_macro_value("commodity", Decimal("0.95"), "INR_lakh_per_kl"), (Decimal("95000.00"), "INR_per_kl"))

        for fn, args in (
            (normalize_monetary_inr_crore, (Decimal("10"), "USD_MILLION")),
            (normalize_pct, (Decimal("5"), "INR_CRORE")),
            (normalize_macro_value, ("currency", Decimal("82"), "EUR_per_USD")),
            (normalize_macro_value, ("commodity", Decimal("70"), "tonnes")),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                fn(*args)

        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("psycopg.connect", side_effect=AssertionError("No database")):
            out = fundamental_event_features(self.snapshot, pack=self.pack, evidence=self.evidence)

        macro_by_id = {m.series_id: m for m in out.macro}
        fx = macro_by_id["USDINR"]
        self.assertEqual((fx.unit, fx.latest_value, fx.observations_count), ("INR_per_USD", 82.41, 6))
        self.assertAlmostEqual(fx.change_1_pct, 0.5)
        self.assertAlmostEqual(fx.change_5_pct, 3.0125)
        self.assertEqual((fx.provenance.raw_unit, fx.provenance.normalized_unit), ("paise/USD", "INR_per_USD"))

        oil = macro_by_id["BRENT_INR"]
        self.assertEqual((oil.unit, oil.latest_value), ("INR_per_bbl", 6300.0))
        self.assertAlmostEqual(oil.change_1_pct, 5.0)
        self.assertIsNone(oil.change_5_pct)
        self.assertIn("need 6 observations for 5-step change", oil.gaps)

        rate = macro_by_id["IN_GSEC_10Y"]
        self.assertEqual((rate.unit, rate.latest_value), ("pct", 6.95))
        self.assertAlmostEqual(rate.change_1_bps, 15.0)
        self.assertIsNone(rate.change_1_pct)
        self.assertEqual((rate.provenance.raw_unit, rate.provenance.normalized_unit), ("bps", "pct"))

        flows = {p.group: p for p in out.participants}
        self.assertEqual((flows["DII"].latest_status, flows["DII"].latest_net_inr_crore), ("final", 1250.0))
        self.assertEqual(flows["DII"].provenance.raw_unit, "INR_LAKH")
        self.assertEqual((flows["FII_FPI"].latest_status, flows["FII_FPI"].latest_net_inr_crore), ("provisional", 1850.0))

        rows = {r.code: r for r in out.rows}
        # Cloud Finch: 800,000,000 INR = 80 crore; -40,000 INR_THOUSAND = -4 crore (-5% margin)
        self.assertEqual((rows["C"].revenue_inr_crore, rows["C"].operating_profit_inr_crore, rows["C"].operating_margin_pct),
                         (80.0, -4.0, -5.0))

    def test_announcement_surprises_use_known_baselines_and_reject_post_announcement_estimates(self):
        out = fundamental_event_features(self.snapshot, pack=self.pack, evidence=self.evidence)
        rows = {r.code: r for r in out.rows}

        # Aster Air compares Q2 (115 cr, 13.8 cr = 12%, KPI 82.5%) vs prior reported Q1 (100 cr, 10 cr = 10%, KPI 80%)
        a = rows["A"]
        self.assertEqual(a.surprise_basis, "prior_period")
        self.assertAlmostEqual(a.revenue_surprise_inr_crore, 15.0)
        self.assertAlmostEqual(a.revenue_surprise_pct, 15.0)
        self.assertAlmostEqual(a.operating_profit_surprise_pct, 38.0)
        self.assertAlmostEqual(a.operating_margin_surprise_pp, 2.0)
        self.assertAlmostEqual(a.operating_kpi_surprise_pp, 2.5)
        self.assertEqual(a.provenance["surprise_baseline"].origin_id, "aster-fy27-q1")

        # Baywing compares Q2 rev 1 (220 cr, 33 cr = 15%, KPI 86.5%) vs pre-announcement reference (200 cr, 24 cr = 12%, KPI 84%)
        b = rows["B"]
        self.assertEqual(b.surprise_basis, "pre_announcement_reference")
        self.assertAlmostEqual(b.revenue_surprise_inr_crore, 20.0)
        self.assertAlmostEqual(b.revenue_surprise_pct, 10.0)
        self.assertAlmostEqual(b.operating_profit_surprise_pct, 37.5)
        self.assertAlmostEqual(b.operating_margin_surprise_pp, 3.0)
        self.assertAlmostEqual(b.operating_kpi_surprise_pp, 2.5)
        self.assertEqual(b.provenance["surprise_baseline"].origin_id, "baywing-fy27-q2-ref")

        # Cloud Finch has one period and no reference: surprise is None, never 0.
        self.assertIsNone(rows["C"].surprise_basis)
        self.assertIsNone(rows["C"].revenue_surprise_pct)
        self.assertIn("missing surprise baseline", rows["C"].gaps)

        # A reference published/available at or after the actual report is quarantined, not used.
        ref = next(f for f in self.pack.fundamentals if f.event_id == "baywing-q2-ref")
        actual = next(f for f in self.pack.fundamentals if f.event_id == "baywing-q2" and f.revision == 1)
        leaked_ref = ref.model_copy(update={
            "published_at": actual.published_at,
            "received_at": actual.published_at,
            "available_from": actual.published_at,
            "revenue": ReportedAmount(value=Decimal("220"), unit="INR_CRORE"),
        })
        leaked_pack = self.pack.model_copy(update={
            "fundamentals": tuple(leaked_ref if f.event_id == "baywing-q2-ref" else f for f in self.pack.fundamentals),
        })
        leaked_out = fundamental_event_features(self.snapshot, pack=leaked_pack, evidence=self.evidence)
        b_leaked = next(r for r in leaked_out.rows if r.code == "B")
        self.assertIsNone(b_leaked.surprise_basis)
        self.assertIsNone(b_leaked.revenue_surprise_pct)
        self.assertEqual(b_leaked.revenue_inr_crore, 220.0)
        self.assertTrue(b_leaked.has_quarantined_evidence)
        self.assertTrue(any(q.reason == "post_announcement_reference_excluded" for q in leaked_out.quarantined))

        # Zero baseline guards percentage division while preserving INR crore difference.
        zero_base = FundamentalRevision(
            source_id="fixture-guidance", event_id="cf-ref", origin_id="cf-fy27-q2-ref",
            issuer="Cloud Finch", period_end=date(2026, 9, 30), kind="reference", revision=1,
            published_at=self.at - timedelta(days=20), received_at=self.at - timedelta(days=20),
            available_from=self.at - timedelta(days=20),
            revenue=ReportedAmount(value=Decimal("0"), unit="INR_CRORE"),
            operating_profit=ReportedAmount(value=Decimal("-8"), unit="INR_CRORE"),
        )
        zero_out = fundamental_event_features(
            self.snapshot,
            pack=self.pack.model_copy(update={"fundamentals": (*self.pack.fundamentals, zero_base)}),
        )
        cf = next(r for r in zero_out.rows if r.code == "C")
        self.assertEqual(cf.revenue_surprise_inr_crore, 80.0)
        self.assertIsNone(cf.revenue_surprise_pct)
        self.assertIn("zero revenue surprise baseline", cf.gaps)
        # Improving from -8 crore to -4 crore is +50% against abs(-8)
        self.assertAlmostEqual(cf.operating_profit_surprise_pct, 50.0)

    def test_unknown_vs_zero_exposures_and_ownership_missingness(self):
        out = fundamental_event_features(self.snapshot, pack=self.pack, evidence=self.evidence)
        rows = {r.code: r for r in out.rows}

        # Aster Air explicitly disclosed 0% fuel hedge, 0 bps FX hedge, 0% commodity revenue, 0% pledge.
        a = rows["A"]
        self.assertEqual(a.fuel_hedge_pct, 0.0)
        self.assertEqual(a.fx_hedge_pct, 0.0)
        self.assertEqual(a.commodity_revenue_share_pct, 0.0)
        self.assertEqual(a.pledged_promoter_pct, 0.0)
        self.assertEqual(a.fx_debt_share_pct, 50.0)
        self.assertAlmostEqual(a.net_debt_to_revenue, (66.0 - 20.0) / 115.0)
        for present in ("missing fuel_hedge", "missing fx_hedge", "missing commodity_revenue_share", "missing pledged_promoter"):
            self.assertNotIn(present, a.gaps)
        self.assertIn("fuel_hedge", a.provenance)
        self.assertIn("pledged_promoter", a.provenance)

        # Baywing has 45% fuel hedge, 0.0 net debt, and NO FX hedge disclosure: fuel hedge never implies FX hedge.
        b = rows["B"]
        self.assertEqual(b.fuel_hedge_pct, 45.0)
        self.assertEqual(b.net_debt_to_revenue, 0.0)
        self.assertIsNone(b.fx_hedge_pct)
        self.assertIsNone(b.commodity_revenue_share_pct)
        self.assertIsNone(b.pledged_promoter_pct)
        self.assertAlmostEqual(b.institutional_stake_pct, 33.5)
        self.assertAlmostEqual(b.institutional_change_pp, 2.5)
        self.assertIn("missing fx_hedge", b.gaps)
        self.assertIn("missing pledged_promoter", b.gaps)

        # Dawn Skies has no disclosures: all exposures and stakes stay None, never 0.0.
        d = rows["D"]
        for val in (d.fuel_hedge_pct, d.fx_hedge_pct, d.fx_debt_share_pct, d.commodity_revenue_share_pct,
                    d.promoter_stake_pct, d.institutional_stake_pct, d.pledged_promoter_pct):
            self.assertIsNone(val)
        self.assertIn("missing fundamentals", d.gaps)
        self.assertIn("missing fuel_hedge", d.gaps)
        self.assertIn("missing ownership", d.gaps)

        # Without structured OwnershipRevision, EvidenceWindow holder disclosures supply dated stake without inventing promoter/pledge.
        ev_only = fundamental_event_features(self.snapshot, evidence=self.evidence)
        b_ev = next(r for r in ev_only.rows if r.code == "B")
        self.assertAlmostEqual(b_ev.institutional_stake_pct, 4.25)
        self.assertIsNone(b_ev.promoter_stake_pct)
        self.assertIsNone(b_ev.pledged_promoter_pct)
        # Syndicated 3-publisher story counts as 1 news event in the 24h window.
        self.assertEqual(b_ev.news_count_window, 1)
        self.assertEqual(b_ev.filing_count_window, 1)

    def test_unavailable_revisions_cutoffs_quarantine_and_input_order_invariance(self):
        morning = fundamental_event_features(self.snapshot, pack=self.pack, evidence=self.evidence)

        # Shuffled inputs, duplicate deliveries, and future rows cannot alter morning features or feature_id.
        dup_f = self.pack.fundamentals[0].model_copy(update={
            "received_at": self.at - timedelta(minutes=1),
            "available_from": self.at - timedelta(minutes=1),
        })
        future_m = MacroSeriesRevision(
            category="currency", source_id="fixture-fbil", event_id="usdinr-17",
            origin_id="usdinr-2026-12-17", series_id="USDINR", observation_date=date(2026, 12, 17),
            revision=1, published_at=self.at, received_at=self.at, available_from=self.at,
            value=Decimal("90.00"), unit="INR/USD",
        )
        shuffled_pack = FundamentalMacroPack(
            fundamentals=(dup_f, *reversed(self.pack.fundamentals)),
            ownership=tuple(reversed(self.pack.ownership)),
            macro=(future_m, *reversed(self.pack.macro)),
            participants=tuple(reversed(self.pack.participants)),
        )
        shuffled_ev = self.evidence.model_copy(update={"records": tuple(reversed(self.evidence.records))})
        replayed = fundamental_event_features(self.snapshot, pack=shuffled_pack, evidence=shuffled_ev)
        self.assertEqual(replayed, morning)
        self.assertEqual(replayed.feature_id, morning.feature_id)

        # Stepping replay time reveals: 09:01 final FII_FPI (1810 cr), 09:06 Baywing Q2 rev 2 (210 cr, +5% surprise), 11:31 DEMO-FX rev 2 (82.6).
        at_0901 = fundamental_event_features(self.snapshot, pack=self.pack, evidence=self.evidence, at=self.at + timedelta(minutes=1))
        fii_0901 = next(p for p in at_0901.participants if p.group == "FII_FPI")
        self.assertEqual((fii_0901.latest_status, fii_0901.latest_net_inr_crore), ("final", 1810.0))
        self.assertEqual(next(r for r in at_0901.rows if r.code == "B").revenue_inr_crore, 220.0)

        at_0906 = fundamental_event_features(self.snapshot, pack=self.pack, evidence=self.evidence, at=self.at + timedelta(minutes=6))
        b_0906 = next(r for r in at_0906.rows if r.code == "B")
        self.assertEqual(b_0906.revenue_inr_crore, 210.0)
        self.assertAlmostEqual(b_0906.revenue_surprise_pct, 5.0)
        self.assertEqual(b_0906.provenance["revenue"].revision, 2)
        self.assertEqual(b_0906.provenance["revenue"].supersedes_revision, 1)
        self.assertEqual(b_0906.correction_count_window, 2)
        self.assertEqual(next(m for m in at_0906.macro if m.series_id == "DEMO-FX").latest_value, 82.4)

        at_1131 = fundamental_event_features(self.snapshot, pack=self.pack, evidence=self.evidence, at=self.at + timedelta(minutes=151))
        self.assertEqual(next(m for m in at_1131.macro if m.series_id == "DEMO-FX").latest_value, 82.6)
        # Pre-materialized EvidenceWindow agrees identically with FictionalEvidence at the same cutoff.
        at_1131_win = fundamental_event_features(
            self.snapshot, pack=self.pack, evidence=self.evidence.at(self.at + timedelta(minutes=151)),
            at=self.at + timedelta(minutes=151),
        )
        self.assertEqual(at_1131_win, at_1131)

        # Unverified estimated-only macro vintage, holiday null observation, orphan correction, and cross-unit commodity conflict.
        estimated_rate = MacroSeriesRevision(
            category="rate", source_id="fixture-rbi", event_id="est-repo", origin_id="repo-est",
            series_id="RBI_REPO", observation_date=date(2026, 12, 16), revision=None,
            estimated_published_at=self.at - timedelta(hours=12),
            estimated_received_at=self.at - timedelta(hours=11),
            value=Decimal("6.50"), unit="pct",
        )
        holiday_fx = MacroSeriesRevision(
            category="currency", source_id="fixture-fbil", event_id="usdinr-hol",
            origin_id="usdinr-2026-12-12", series_id="USDINR", observation_date=date(2026, 12, 12),
            revision=1, published_at=self.at - timedelta(days=4), received_at=self.at - timedelta(days=4),
            available_from=self.at - timedelta(days=4), value=None, unit="INR/USD",
        )
        mixed_oil = MacroSeriesRevision(
            category="commodity", source_id="fixture-commodity", event_id="brent-usd",
            origin_id="brent-2026-12-14", series_id="BRENT_INR", observation_date=date(2026, 12, 14),
            revision=1, published_at=self.at - timedelta(days=2), received_at=self.at - timedelta(days=2),
            available_from=self.at - timedelta(days=2), value=Decimal("75.00"), unit="USD_per_bbl",
        )
        orphan_own = OwnershipRevision(
            source_id="fixture-shareholding", event_id="cf-own-r2", origin_id="cf-own-q2",
            issuer="Cloud Finch", period_end=date(2026, 9, 30), revision=2, supersedes_revision=1,
            published_at=self.at - timedelta(days=5), received_at=self.at - timedelta(days=5),
            available_from=self.at - timedelta(days=5),
            promoter_stake=ReportedAmount(value=Decimal("60"), unit="pct"),
        )
        bad_pack = self.pack.model_copy(update={
            "macro": (*self.pack.macro, estimated_rate, holiday_fx, mixed_oil),
            "ownership": (*self.pack.ownership, orphan_own),
        })
        quarantined_out = fundamental_event_features(self.snapshot, pack=bad_pack)
        reasons = {(q.subject, q.reason) for q in quarantined_out.quarantined}
        self.assertIn(("RBI_REPO", "unverified_vintage"), reasons)
        self.assertIn(("USDINR", "null_observation"), reasons)
        self.assertIn(("BRENT_INR", "inconsistent_series_unit"), reasons)
        self.assertIn(("Cloud Finch", "broken_revision_lineage"), reasons)

        # Disputed BRENT_INR fails closed to None rather than falling back to one unit; holiday null does not poison USDINR.
        m_map = {m.series_id: m for m in quarantined_out.macro}
        self.assertIsNone(m_map["BRENT_INR"].latest_value)
        self.assertIn("inconsistent series unit", m_map["BRENT_INR"].gaps)
        self.assertEqual(m_map["USDINR"].latest_value, 82.41)
        cf_row = next(r for r in quarantined_out.rows if r.code == "C")
        self.assertIsNone(cf_row.promoter_stake_pct)
        self.assertTrue(cf_row.has_quarantined_evidence)

    def test_fictional_gate_and_cutoff_guards_fail_closed(self):
        with self.assertRaisesRegex(ValidationError, "precede"):
            fundamental_event_features(self.snapshot, at=self.at - timedelta(seconds=1))
        with self.assertRaisesRegex(ValidationError, "timezone"):
            fundamental_event_features(self.snapshot, at=self.at.replace(tzinfo=None))

        batch = self.port.read(self.request.session)
        hist_source = replace(
            self.port.source, data_class="historical", authorization_id="upstox-analytics-v1",
            permitted_uses=("paper", "replay"), expires_at=self.at + timedelta(days=30),
        )
        port = Mock(spec=MarketSnapshotPort, source=hist_source)
        port.read.return_value = batch
        hist_snapshot = read_snapshot(self.request, port, at=self.at, allow_historical=True)
        with self.assertRaisesRegex(ValidationError, "fictional"):
            fundamental_event_features(hist_snapshot, pack=self.pack)
        with self.assertRaises(SchemaError):
            FundamentalMacroPack.model_validate({"data_class": "historical"})
