from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError as SchemaError

from agentic_trading_lab.exposure_graph import (
    EventShock,
    HeldPosition,
    NodeRef,
    RelationshipPack,
    RelationshipRevision,
)
from agentic_trading_lab.fundamental_features import (
    FundamentalMacroPack,
    FundamentalRevision,
    ReportedAmount,
)
from agentic_trading_lab.market import Fact, Listing, Move, Security
from agentic_trading_lab.market_snapshot import (
    FictionalMarket,
    ListingPeriod,
    MarketBatch,
    MarketSnapshotPort,
    Surveillance,
    Universe,
    read_snapshot,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_worklist import WorklistConfig, build_research_worklist
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import ValidationError

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


class ResearchWorklistTests(unittest.TestCase):
    def setUp(self):
        sample = json.loads((EXAMPLES / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(sample["request"])
        self.port = FictionalMarket(self.request.session)
        self.at = self.request.cutoff

    def _weekdays_ending(self, count: int) -> list[date]:
        cur = date(2026, 12, 16)
        out = [cur]
        while len(out) < count:
            cur -= timedelta(days=1)
            if cur.weekday() < 5:
                out.append(cur)
        return list(reversed(out))

    def _currency_shock_scenario(self, *, drop_bench_date: bool = False):
        """Build a 31-security universe (>20 eligible) hit by a USD/INR currency shock."""
        days20 = self._weekdays_ending(20)
        decision_day = date(2026, 12, 17)
        next_day = date(2026, 12, 18)
        obs_time = session_cutoff_ist(days20[-1].isoformat(), "15:30")
        rel_time = self.at - timedelta(days=15)

        listings: list[Listing] = []
        periods: list[ListingPeriod] = []
        facts: list[Fact] = []
        moves: list[Move] = []
        notices: list[Surveillance] = []
        fundamentals: list[FundamentalRevision] = []

        relationships: list[RelationshipRevision] = [
            RelationshipRevision(
                source_id="fixture-research",
                event_id="rel-fx-sector",
                origin_id="usdinr-to-airlines",
                revision=1,
                published_at=rel_time,
                received_at=rel_time,
                available_from=rel_time,
                source_node=NodeRef(kind="factor", node_id="usdinr", label="USD/INR"),
                target_node=NodeRef(kind="sector", node_id="airlines", label="Passenger airlines"),
                channel="fx_liability",
                direction="negative",
                effective_from=date(2026, 4, 1),
                strength=Decimal("0.80"),
                uncertainty="medium",
                evidence_ref="DOC-FX-AIRLINES",
                rationale="Weaker rupee raises USD aircraft lease obligations.",
            )
        ]

        # 26 eligible non-held securities S01..S26:
        # - S01..S05 are dual-listed on NSE and BSE (NSE higher liquidity -> chosen_venue='NSE').
        # - S01..S17 get monotonically decreasing unhedged FX exposure (fx_hedge = 0%..80%).
        # - S18..S23 ALL get identical inputs (fx_hedge = 85%, identical moves) -> exact score tie across ranks 18..23!
        # - S24..S26 are unlinked to the FX shock (Cargo services), with S25 having a fresh window filing for audit flags.
        for idx in range(1, 27):
            code = f"S{idx:02d}"
            issuer = f"Carrier-{idx:02d}"
            industry = "Cargo services" if idx >= 24 else "Passenger airlines"
            sec = Security(code, issuer, industry, 18)

            nse_lst = Listing(sec, "NSE", 120, obs_time)
            listings.append(nse_lst)
            periods.append(ListingPeriod(nse_lst, f"NSE{code}", "EQ", days20[0]))
            if idx <= 5:
                bse_lst = Listing(sec, "BSE", 85, obs_time)
                listings.append(bse_lst)
                periods.append(ListingPeriod(bse_lst, f"BSE{code}", "A", days20[0]))

            filing_time = self.at - timedelta(hours=2) if idx == 25 else obs_time - timedelta(days=5)
            facts.append(Fact(
                issuer, f"FIL-{code}", 1, "filing", "Operational filing.",
                "NSE", filing_time, filing_time, filing_time,
            ))

            for d in days20:
                moves.append(Move(code, d, session_cutoff_ist(d.isoformat(), "09:16"), Decimal("45")))

            if idx <= 23:
                relationships.append(RelationshipRevision(
                    source_id="fixture-exchange",
                    event_id=f"rel-sec-{code}",
                    origin_id=f"member-{code}",
                    revision=1,
                    published_at=rel_time,
                    received_at=rel_time,
                    available_from=rel_time,
                    source_node=NodeRef(kind="sector", node_id="airlines", label="Passenger airlines"),
                    target_node=NodeRef(kind="company", node_id=code, label=issuer),
                    channel="sector_membership",
                    direction="positive",
                    effective_from=date(2026, 4, 1),
                    strength=Decimal("0.90"),
                    uncertainty="low",
                    evidence_ref=f"DOC-MEM-{code}",
                    rationale="Airline sector member.",
                ))
                hedge_pct = Decimal(str((idx - 1) * 4)) if idx <= 17 else Decimal("85")
                fundamentals.append(FundamentalRevision(
                    source_id="fixture-xbrl",
                    event_id=f"fund-{code}",
                    origin_id=f"fund-q2-{code}",
                    issuer=issuer,
                    period_end=date(2026, 9, 30),
                    revision=1,
                    published_at=rel_time,
                    received_at=rel_time,
                    available_from=rel_time,
                    revenue=ReportedAmount(value=Decimal("100"), unit="INR_CRORE"),
                    fx_debt_share=ReportedAmount(value=Decimal("40"), unit="pct"),
                    fx_hedge=ReportedAmount(value=hedge_pct, unit="pct"),
                ))
            elif idx == 25:
                # Fresh filing inside the 24h event window on deferred S25 so audit sample flags missed activity.
                fundamentals.append(FundamentalRevision(
                    source_id="fixture-xbrl",
                    event_id="fund-S25",
                    origin_id="fund-q2-S25",
                    issuer=issuer,
                    period_end=date(2026, 9, 30),
                    revision=1,
                    published_at=self.at - timedelta(hours=3),
                    received_at=self.at - timedelta(hours=3),
                    available_from=self.at - timedelta(hours=3),
                    revenue=ReportedAmount(value=Decimal("90"), unit="INR_CRORE"),
                ))

        # 2 held securities inside universe:
        # - H_SUSP: suspended on NSE (cannot exit, retained in held_risk_review without promising fill)
        # - H_ACT: dual-listed on NSE and BSE, with BSE under ASM_STAGE_4 (entry block, NOT an exit block!)
        h_susp = Security("H_SUSP", "Suspended Air", "Passenger airlines", 20)
        h_susp_lst = Listing(h_susp, "NSE", 90, obs_time, suspended=True)
        listings.append(h_susp_lst)
        periods.append(ListingPeriod(h_susp_lst, "HSUSP", "EQ", days20[0]))
        facts.append(Fact(h_susp.issuer, "FIL-HSUSP", 1, "filing", "Suspended notice.", "NSE", obs_time, obs_time, obs_time))

        h_act = Security("H_ACT", "Active Carrier", "Passenger airlines", 20)
        for venue, liq in (("NSE", 100), ("BSE", 95)):
            lst = Listing(h_act, venue, liq, obs_time)
            listings.append(lst)
            periods.append(ListingPeriod(lst, f"HACT{venue}", "EQ", days20[0]))
        notices.append(Surveillance("H_ACT", "BSE", "ASM_STAGE_4", "CIRC-ASM-1", self.at - timedelta(hours=2)))
        facts.append(Fact(h_act.issuer, "FIL-HACT", 1, "filing", "Quarterly report.", "NSE", obs_time, obs_time, obs_time))
        for d in days20:
            moves.append(Move("H_ACT", d, session_cutoff_ist(d.isoformat(), "09:16"), Decimal("50")))
            moves.append(Move("H_SUSP", d, session_cutoff_ist(d.isoformat(), "09:16"), Decimal("-20")))
        relationships.append(RelationshipRevision(
            source_id="fixture-exchange",
            event_id="rel-sec-hact",
            origin_id="member-hact",
            revision=1,
            published_at=rel_time,
            received_at=rel_time,
            available_from=rel_time,
            source_node=NodeRef(kind="sector", node_id="airlines", label="Passenger airlines"),
            target_node=NodeRef(kind="company", node_id="H_ACT", label=h_act.issuer),
            channel="sector_membership",
            direction="positive",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.90"),
            uncertainty="low",
            evidence_ref="DOC-MEM-HACT",
            rationale="Held airline.",
        ))

        # 3 non-held excluded securities: X_SUSP (suspended), X_GSM (GSM surveillance), X_NOFIL (missing filing)
        x_susp = Security("X_SUSP", "Grounded Jet", "Passenger airlines", 20)
        x_gsm = Security("X_GSM", "Surveillance Air", "Passenger airlines", 20)
        x_nofil = Security("X_NOFIL", "Silent Cargo", "Cargo services", 20)
        for sec, susp in ((x_susp, True), (x_gsm, False), (x_nofil, False)):
            lst = Listing(sec, "NSE", 75, obs_time, suspended=susp)
            listings.append(lst)
            periods.append(ListingPeriod(lst, f"SYM{sec.code}", "EQ", days20[0]))
            for d in days20:
                moves.append(Move(sec.code, d, session_cutoff_ist(d.isoformat(), "09:16"), Decimal("40")))
        notices.append(Surveillance("X_GSM", "NSE", "GSM", "CIRC-GSM-9", self.at - timedelta(hours=3)))
        facts.append(Fact(x_susp.issuer, "FIL-XSUSP", 1, "filing", "Filing.", "NSE", obs_time, obs_time, obs_time))
        facts.append(Fact(x_gsm.issuer, "FIL-XGSM", 1, "filing", "Filing.", "NSE", obs_time, obs_time, obs_time))

        # Benchmarks
        for idx, d in enumerate(days20):
            known = session_cutoff_ist(d.isoformat(), "09:16")
            moves.append(Move("sector", d, known, Decimal("20")))
            if not (drop_bench_date and idx == len(days20) - 2):
                moves.append(Move("market", d, known, Decimal("30")))

        base_day = self.port.read(self.request.session).day
        day = replace(
            base_day,
            session=decision_day,
            previous_session=days20[-1],
            next_session=next_day,
            listings=tuple(listings),
            facts=tuple(facts),
            history=tuple(moves),
        )
        universe = Universe(
            "dec-v1",
            (days20[-1], decision_day, next_day),
            tuple(periods),
            notices=tuple(notices),
            expected_listings=45,
        )
        batch = MarketBatch(day, universe, warmup_sessions=tuple(days20[:-1]))

        holdings = (
            HeldPosition(code="H_SUSP", venue="NSE", shares=15),
            HeldPosition(code="H_ACT", venue="NSE", shares=10),
            HeldPosition(code="H_ACT", venue="BSE", shares=5),
            HeldPosition(code="H_DELIST", venue="BSE", shares=8),
        )
        shock_ts = self.at - timedelta(minutes=20)
        shock = EventShock(
            factor_id="usdinr",
            direction="up",
            magnitude_pct=0.8,
            source_id="fixture-fbil",
            event_id="fx-shock-17",
            revision=1,
            published_at=shock_ts,
            received_at=shock_ts,
            available_from=shock_ts,
        )
        return (
            batch,
            holdings,
            RelationshipPack(relationships=tuple(relationships)),
            FundamentalMacroPack(fundamentals=tuple(fundamentals)),
            shock,
        )

    def test_twenty_name_cap_ties_dual_listings_suspended_holdings_and_audit_sample(self):
        batch, holdings, rel_pack, fund_pack, shock = self._currency_shock_scenario()
        port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        port.read.return_value = batch
        snap = read_snapshot(self.request, port, at=self.at)

        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("psycopg.connect", side_effect=AssertionError("No database")):
            wl = build_research_worklist(
                snap,
                holdings=holdings,
                relationships=rel_pack,
                shock=shock,
                fundamentals_pack=fund_pack,
            )

        # Denominator and budget accounting
        self.assertEqual(wl.policy_status, "shadow_worklist_only")
        self.assertEqual(wl.budget.expected_listings, 45)
        # 26 S-names (5 dual = +5) + H_SUSP (1) + H_ACT (2) + 3 X-names = 37 active listings across 31 universe securities
        self.assertEqual((wl.budget.active_listings, wl.budget.dual_listed_securities, wl.budget.universe_securities),
                         (37, 6, 31))
        self.assertEqual((wl.budget.held_securities_count, wl.budget.excluded_securities_count, wl.budget.eligible_candidates_count),
                         (3, 3, 26))
        self.assertEqual((wl.budget.shortlist_cap, wl.budget.shortlisted_count, wl.budget.deferred_count),
                         (20, 20, 6))

        # 20-name cap and single slot per dual-listed security
        short_codes = [s.code for s in wl.shortlist]
        self.assertEqual(len(short_codes), 20)
        self.assertEqual(len(set(short_codes)), 20)
        self.assertEqual(short_codes, [f"S{i:02d}" for i in range(1, 21)])
        s01 = wl.shortlist[0]
        self.assertEqual((s01.chosen_venue, s01.available_venues), ("NSE", ("BSE", "NSE")))

        # Exact score ties across S18..S23 break deterministically by ascending security ID (S18, S19, S20 in; S21, S22, S23 deferred)
        s18, s19, s20 = wl.shortlist[17], wl.shortlist[18], wl.shortlist[19]
        d21, d22, d23 = wl.deferred[0], wl.deferred[1], wl.deferred[2]
        self.assertEqual(
            {s18.scores.priority_score, s19.scores.priority_score, s20.scores.priority_score,
             d21.scores.priority_score, d22.scores.priority_score, d23.scores.priority_score},
            {s20.scores.priority_score},
        )
        self.assertEqual([d.code for d in wl.deferred], ["S21", "S22", "S23", "S25", "S24", "S26"])
        self.assertIn("tied", d21.deferral_reason)
        self.assertIn("S20", d21.deferral_reason)
        self.assertIn("below rank-20 cutoff", wl.deferred[-1].deferral_reason)

        # Held positions are reviewed outside the 20-name shortlist cap and never promise a fill
        held_map = {h.code: h for h in wl.held_risk_review}
        self.assertEqual(set(held_map), {"H_ACT", "H_DELIST", "H_SUSP"})
        self.assertFalse(set(held_map) & set(short_codes))

        h_susp = held_map["H_SUSP"]
        self.assertEqual(h_susp.total_shares, 15)
        self.assertEqual(h_susp.exit_restrictions, {"NSE": "suspended"})
        self.assertEqual(h_susp.tradable_exit_venues, ())
        self.assertFalse(h_susp.fill_promised)
        self.assertIn("no fill is promised", h_susp.execution_note)

        h_act = held_map["H_ACT"]
        self.assertEqual(h_act.total_shares, 15)
        self.assertEqual(h_act.tradable_exit_venues, ("BSE", "NSE"))
        self.assertEqual(h_act.exposure_direction, "headwind")
        self.assertFalse(h_act.fill_promised)

        h_delist = held_map["H_DELIST"]
        self.assertEqual(h_delist.tradable_exit_venues, ())
        self.assertIn("review holding separately", h_delist.exit_restrictions["BSE"])

        # Hard exclusions explain each rejected non-held security
        excl_map = {x.code: x.reasons for x in wl.exclusions}
        self.assertEqual(set(excl_map), {"X_GSM", "X_NOFIL", "X_SUSP"})
        self.assertTrue(any("suspended" in r for r in excl_map["X_SUSP"]))
        self.assertTrue(any("surveillance" in r for r in excl_map["X_GSM"]))
        self.assertTrue(any("filing" in r for r in excl_map["X_NOFIL"]))

        # Deterministic deferred audit sample selects 3 deferred names and flags missed events/exposures
        self.assertEqual(wl.budget.audit_sample_count, 3)
        self.assertEqual(len(wl.deferred_audit_sample), 3)
        deferred_set = {d.code for d in wl.deferred}
        self.assertTrue(all(a.code in deferred_set and a.original_rank >= 21 for a in wl.deferred_audit_sample))

        # Audit sample with larger cap covering all 6 deferred names flags S21..S23 shock pathway and S25 window filing
        full_audit = build_research_worklist(
            snap,
            holdings=holdings,
            relationships=rel_pack,
            shock=shock,
            fundamentals_pack=fund_pack,
            config=WorklistConfig(audit_sample_size=6),
        )
        audit_by_code = {a.code: a for a in full_audit.deferred_audit_sample}
        self.assertIn("has_shock_pathway:headwind", audit_by_code["S21"].missed_event_flags)
        self.assertIn("has_window_filing", audit_by_code["S25"].missed_event_flags)

    def test_shuffled_inputs_produce_identical_worklist_and_insufficient_benchmark_yields_unknown_regime(self):
        batch, holdings, rel_pack, fund_pack, shock = self._currency_shock_scenario()
        port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        port.read.return_value = batch
        expected = build_research_worklist(
            read_snapshot(self.request, port, at=self.at),
            holdings=holdings,
            relationships=rel_pack,
            shock=shock,
            fundamentals_pack=fund_pack,
        )

        # Reverse all input collections, split held shares across duplicate entries, and inject unavailable future moves.
        future_moves = (
            replace(batch.day.history[-1], known_at=self.at, change_inr=Decimal("3000")),
            replace(batch.day.history[-1], end_session=batch.day.next_session, change_inr=Decimal("-3000")),
        )
        shuffled_batch = replace(
            batch,
            day=replace(
                batch.day,
                listings=batch.day.listings[::-1],
                facts=batch.day.facts[::-1],
                history=future_moves + batch.day.history[::-1],
            ),
            universe=replace(
                batch.universe,
                listings=batch.universe.listings[::-1],
                notices=batch.universe.notices[::-1],
            ),
        )
        split_holdings = (
            HeldPosition(code="H_DELIST", venue="BSE", shares=8),
            HeldPosition(code="H_ACT", venue="BSE", shares=5),
            HeldPosition(code="H_SUSP", venue="NSE", shares=7),
            HeldPosition(code="H_ACT", venue="NSE", shares=10),
            HeldPosition(code="H_SUSP", venue="NSE", shares=8),
        )
        shuffled_port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        shuffled_port.read.return_value = shuffled_batch
        actual = build_research_worklist(
            read_snapshot(self.request, shuffled_port, at=self.at),
            holdings=split_holdings,
            relationships=RelationshipPack(relationships=rel_pack.relationships[::-1]),
            shock=shock,
            fundamentals_pack=FundamentalMacroPack(fundamentals=fund_pack.fundamentals[::-1]),
        )
        self.assertEqual(actual, expected)
        self.assertEqual(actual.worklist_id, expected.worklist_id)

        # Missing benchmark observation yields unknown regime while preserving bounded shortlist and held-risk review.
        gap_batch, gap_holdings, gap_rels, gap_funds, gap_shock = self._currency_shock_scenario(drop_bench_date=True)
        gap_port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        gap_port.read.return_value = gap_batch
        gap_wl = build_research_worklist(
            read_snapshot(self.request, gap_port, at=self.at),
            holdings=gap_holdings,
            relationships=gap_rels,
            shock=gap_shock,
            fundamentals_pack=gap_funds,
        )
        self.assertEqual(gap_wl.regime, "unknown")
        self.assertEqual(gap_wl.budget.regime_label, "unknown")
        self.assertEqual(len(gap_wl.shortlist), 20)
        self.assertEqual([h.code for h in gap_wl.held_risk_review], ["H_ACT", "H_DELIST", "H_SUSP"])

        # Validation guards
        with self.assertRaises(SchemaError):
            WorklistConfig(event_weight=Decimal("0.50"))
        with self.assertRaisesRegex(ValidationError, "together"):
            build_research_worklist(read_snapshot(self.request, port, at=self.at), shock=shock)
