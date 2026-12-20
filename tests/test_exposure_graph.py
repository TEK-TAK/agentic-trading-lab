from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.event_journal import MarketEvent, ReplayScope
from agentic_trading_lab.evidence_records import Economic, EvidenceRevision
from agentic_trading_lab.exposure_graph import (
    EventShock,
    HeldPosition,
    NodeRef,
    RelationshipPack,
    RelationshipRevision,
    append_relationship,
    build_exposure_graph,
    explain_event_exposure,
    read_relationship_pack,
)
from agentic_trading_lab.fundamental_features import (
    FundamentalMacroPack,
    FundamentalRevision,
    ReportedAmount,
)
from agentic_trading_lab.market import Fact, Listing, Security
from agentic_trading_lab.market_snapshot import (
    FictionalMarket,
    ListingPeriod,
    MarketSnapshotPort,
    read_snapshot,
)
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.simulator import ValidationError

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"
SCOPE = ReplayScope(experiment_id="demo", book_id="paper", replay_id="exposure", calendar_version="dec-v1")


class _ExposureFixtureMixin:
    def init_fixtures(self):
        sample = json.loads((EXAMPLES / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(sample["request"])
        self.port = FictionalMarket(self.request.session)
        self.at = self.request.cutoff
        self.fundamentals = FundamentalMacroPack.model_validate_json(
            (EXAMPLES / "fundamentals-macro-v1.json").read_bytes()
        )
        self.relationships = RelationshipPack.model_validate_json(
            (EXAMPLES / "exposure-relationships-v1.json").read_bytes()
        )
        self.snapshot = self._snapshot_with_producer()

    def _snapshot_with_producer(self):
        batch = self.port.read(self.request.session)
        producer = Security("G", "Gale Energy", "Oil & gas production", 20)
        obs_time = batch.day.listings[0].observed_at
        g_listing = Listing(producer, "NSE", 110, obs_time)
        g_filing = Fact(
            "Gale Energy", "F-G", 1, "filing", "Crude realization remained benchmark-linked.",
            "NSE", obs_time, obs_time, obs_time,
        )
        g_moves = tuple(replace(m, series="G", change_inr=Decimal("85")) for m in batch.day.history if m.series == "A")
        day = replace(
            batch.day,
            listings=(*batch.day.listings, g_listing),
            facts=(*batch.day.facts, g_filing),
            history=(*batch.day.history, *g_moves),
        )
        universe = replace(
            batch.universe,
            listings=(*batch.universe.listings, ListingPeriod(g_listing, "GALE", "EQ", batch.universe.sessions[0])),
        )
        port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        port.read.return_value = replace(batch, day=day, universe=universe)
        return read_snapshot(self.request, port, at=self.at)

    def _oil_shock(self, direction="up", clock_offset_minutes=-15):
        stamp = self.at + timedelta(minutes=clock_offset_minutes)
        event = MarketEvent(
            version="market-event.v1",
            data_class="fictional",
            observed_at=stamp - timedelta(minutes=5),
            affected_ids=("fuel", "transport"),
            payload=EvidenceRevision(
                source_id="fixture-statistics",
                event_id="oil-shock-17",
                origin_id="oil-index",
                revision=1,
                observation_date=stamp.date(),
                published_at=stamp,
                received_at=stamp,
                available_from=stamp,
                data=Economic(family="economic", issuer="GLOBAL", series_id="oil", value=Decimal("108"), unit="index_points"),
            ),
        )
        return EventShock.from_market_event(event, direction=direction, magnitude_pct=8.0)


class ExposureGraphTests(_ExposureFixtureMixin, unittest.TestCase):
    def setUp(self):
        self.init_fixtures()

    def test_oil_shock_across_differently_hedged_airlines_missing_hedge_and_opposing_producer(self):
        holdings = (HeldPosition(code="B", venue="BSE", shares=12),)
        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("psycopg.connect", side_effect=AssertionError("No database")):
            report = explain_event_exposure(
                self.snapshot,
                relationships=self.relationships,
                shock=self._oil_shock("up"),
                fundamentals_pack=self.fundamentals,
                holdings=holdings,
            )

        self.assertEqual(report.calculation_version, "exposure-graph.v1")
        self.assertEqual(report.relationship_version, "exposure-rel.v1")
        self.assertEqual(report.snapshot_hash, self.snapshot.screen.snapshot_hash)
        self.assertEqual((report.coverage.universe_securities, report.coverage.linked_securities), (7, 4))
        self.assertEqual((report.coverage.held_positions_count, report.coverage.affected_holdings_count), (1, 1))
        self.assertEqual([h.code for h in report.held_impacts], ["B"])
        self.assertIn("F", report.unlinked_codes)

        by_code = {imp.code: imp for imp in report.impacts}

        # Aster Air (unhedged 0%) vs Baywing (45% hedged): both face cost headwind, B has lower unhedged sensitivity.
        a = by_code["A"]
        b = by_code["B"]
        c = by_code["C"]
        g = by_code["G"]

        self.assertEqual(a.hypothesis.net_direction, "headwind")
        self.assertEqual((a.hypothesis.hedge_status, a.hypothesis.mitigation_pct, a.hypothesis.unhedged_exposure_pct),
                         ("unhedged_zero", 0.0, 100.0))
        self.assertEqual(b.hypothesis.net_direction, "headwind")
        self.assertEqual((b.hypothesis.hedge_status, b.hypothesis.mitigation_pct, b.hypothesis.unhedged_exposure_pct),
                         ("partially_hedged", 45.0, 55.0))
        self.assertLess(b.hypothesis.unhedged_exposure_pct, a.hypothesis.unhedged_exposure_pct)
        self.assertTrue(b.is_held)
        self.assertEqual(b.held_shares, 12)

        # Cloud Finch has no hedge disclosure: unknown (None), never 0% or 100%.
        self.assertEqual(c.hypothesis.net_direction, "headwind")
        self.assertEqual(c.hypothesis.hedge_status, "unknown")
        self.assertIsNone(c.hypothesis.mitigation_pct)
        self.assertIsNone(c.hypothesis.unhedged_exposure_pct)
        self.assertIn("missing fuel_hedge", c.unknowns)
        self.assertIn("C:missing fuel_hedge", report.unknown_evidence)

        # Gale Energy (producer) has opposing revenue tailwind with distinct sources.
        self.assertEqual(g.hypothesis.net_direction, "tailwind")
        self.assertEqual(g.hypothesis.revenue_exposure_pct, 72.0)
        self.assertTrue(any(e.channel == "revenue" for p in g.direct_and_sector_pathways for e in p.edges))
        self.assertTrue(any(e.channel == "input_cost" for p in a.direct_and_sector_pathways for e in p.edges))
        self.assertTrue(set(a.unique_evidence_refs).isdisjoint(set(g.unique_evidence_refs)))

        # Observed movements are strictly historical settled returns, distinct from structural hypotheses.
        self.assertEqual(a.observed.basis, "settled_prior_sessions")
        self.assertEqual(a.observed.last_pct, 1.0)
        self.assertEqual(a.hypothesis.status, "hypothesis_not_prediction")

    def test_currency_shock_does_not_treat_fuel_hedge_as_fx_protection(self):
        stamp = self.at - timedelta(minutes=30)
        fx_shock = EventShock(
            factor_id="usdinr",
            direction="up",
            magnitude_pct=0.5,
            source_id="fixture-fbil",
            event_id="fx-shock-17",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
        )
        # Add Gale Energy to passenger-airlines fx_liability test via direct fx_liability edge to verify 0% FX debt share.
        zero_fx_debt_edge = RelationshipRevision(
            source_id="fixture-xbrl",
            event_id="rel-fx-g",
            origin_id="usdinr-to-gale",
            revision=1,
            published_at=stamp - timedelta(days=5),
            received_at=stamp - timedelta(days=5),
            available_from=stamp - timedelta(days=5),
            source_node=NodeRef(kind="factor", node_id="usdinr", label="USD/INR"),
            target_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            channel="fx_liability",
            direction="negative",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.20"),
            uncertainty="low",
            evidence_ref="DOC-G-ZERO-FX-DEBT",
            rationale="Check foreign debt exposure.",
        )
        pack = self.relationships.model_copy(
            update={"relationships": (*self.relationships.relationships, zero_fx_debt_edge)}
        )
        report = explain_event_exposure(
            self.snapshot, relationships=pack, shock=fx_shock, fundamentals_pack=self.fundamentals,
        )
        by_code = {imp.code: imp for imp in report.impacts}

        # Aster Air explicitly disclosed 0 bps fx_hedge and 50% fx_debt_share -> unhedged_zero (100% unhedged).
        self.assertEqual(by_code["A"].hypothesis.hedge_status, "unhedged_zero")
        self.assertEqual((by_code["A"].hypothesis.mitigation_pct, by_code["A"].hypothesis.unhedged_exposure_pct),
                         (0.0, 100.0))

        # Baywing has 45% fuel_hedge and 25% fx_debt_share, but NO fx_hedge -> unknown, never 45%!
        b = by_code["B"]
        self.assertEqual(b.hypothesis.fx_debt_share_pct, 25.0)
        self.assertEqual(b.hypothesis.hedge_status, "unknown")
        self.assertIsNone(b.hypothesis.mitigation_pct)
        self.assertIsNone(b.hypothesis.unhedged_exposure_pct)
        self.assertIn("missing fx_hedge", b.unknowns)

        # Gale Energy explicitly disclosed 0% fx_debt_share -> no_fx_debt_disclosed_zero (0% unhedged).
        self.assertEqual(by_code["G"].hypothesis.hedge_status, "no_fx_debt_disclosed_zero")
        self.assertEqual(by_code["G"].hypothesis.unhedged_exposure_pct, 0.0)

    def test_contrary_pathways_cycles_and_evidence_non_multiplication(self):
        stamp = self.at - timedelta(days=10)
        # 1. Contrary tailwind pathway on A (fuel surcharge pass-through)
        surcharge = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-surcharge-a",
            origin_id="oil-surcharge-a",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            source_node=NodeRef(kind="factor", node_id="oil", label="Crude oil"),
            target_node=NodeRef(kind="company", node_id="A", label="Aster Air"),
            channel="pass_through",
            direction="positive",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.35"),
            uncertainty="medium",
            evidence_ref="DOC-SURCHARGE-A",
            rationale="Contractual cargo charter fuel surcharge offsets part of oil spike.",
        )
        # 2. Cycle G -> A -> G plus self-loop G -> G
        g_to_a = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-ga",
            origin_id="supplier-g-to-a",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            source_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            target_node=NodeRef(kind="company", node_id="A", label="Aster Air"),
            channel="supply_chain",
            direction="negative",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.50"),
            uncertainty="medium",
            evidence_ref="DOC-GA-SUPPLY",
            rationale="Fuel supply pricing linked to crude benchmark.",
        )
        a_to_g = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-ag",
            origin_id="charter-a-to-g",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            source_node=NodeRef(kind="company", node_id="A", label="Aster Air"),
            target_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            channel="supply_chain",
            direction="positive",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.20"),
            uncertainty="high",
            evidence_ref="DOC-AG-CHARTER",
            rationale="Crew transport charter from Aster Air to Gale Energy.",
        )
        g_self = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-gg",
            origin_id="internal-g-loop",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            source_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            target_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            channel="supply_chain",
            direction="positive",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.50"),
            uncertainty="low",
            evidence_ref="DOC-G-CRUDE-REALIZATION",
            rationale="Internal transfer pricing.",
        )
        # 3. Duplicate path to B citing the exact same evidence_ref DOC-SECTOR-B
        dup_path_b = RelationshipRevision(
            source_id="fixture-exchange",
            event_id="rel-oil-b-same-ev",
            origin_id="oil-direct-b-same-doc",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            source_node=NodeRef(kind="factor", node_id="oil", label="Crude oil"),
            target_node=NodeRef(kind="company", node_id="B", label="Baywing"),
            channel="input_cost",
            direction="negative",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.72"),
            uncertainty="low",
            evidence_ref="DOC-SECTOR-B",
            rationale="Repeated link citing the same filing.",
        )

        pack = self.relationships.model_copy(update={
            "relationships": (*self.relationships.relationships, surcharge, g_to_a, a_to_g, g_self, dup_path_b),
        })
        report = explain_event_exposure(
            self.snapshot, relationships=pack, shock=self._oil_shock("up"),
            fundamentals_pack=self.fundamentals, max_hops=3,
        )
        self.assertTrue(report.suppressed_cycles)
        self.assertIn(("company:A", "company:G", "company:A"), report.suppressed_cycles)
        self.assertIn(("company:G", "company:G"), report.suppressed_cycles)

        by_code = {imp.code: imp for imp in report.impacts}
        a = by_code["A"]
        self.assertEqual(a.hypothesis.net_direction, "mixed_competing")
        self.assertTrue(a.hypothesis.contrary_pathways)
        self.assertIn("competing_pathways:A", a.conflicts)
        self.assertIn("competing_pathways:A", report.conflicting_evidence)
        # Indirect supplier path oil -> G -> A is separated from direct/sector pathways.
        self.assertTrue(a.direct_and_sector_pathways)
        self.assertTrue(a.indirect_pathways)
        self.assertTrue(all(p.is_indirect for p in a.indirect_pathways))

        # Shared evidence DOC-SECTOR-B appears once in unique_evidence_refs and strength is not summed above 0.72.
        b = by_code["B"]
        self.assertEqual(len(b.direct_and_sector_pathways), 2)
        self.assertEqual(sum("DOC-SECTOR-B" in ref for ref in b.unique_evidence_refs), 1)
        self.assertAlmostEqual(b.hypothesis.max_pathway_strength, 0.72)

    def test_late_supplier_link_and_effective_intervals_preserve_prior_assessments(self):
        morning = explain_event_exposure(
            self.snapshot, relationships=self.relationships, shock=self._oil_shock("up"),
            fundamentals_pack=self.fundamentals,
        )
        self.assertIn("F", morning.unlinked_codes)

        # Expired contract, duplicate delivery, and shuffled relationship order leave morning report & hash unchanged.
        stamp = self.at - timedelta(days=20)
        expired = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-expired-d",
            origin_id="expired-link-d",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            source_node=NodeRef(kind="factor", node_id="oil", label="Crude oil"),
            target_node=NodeRef(kind="company", node_id="D", label="Dawn Skies"),
            channel="input_cost",
            direction="negative",
            effective_from=date(2026, 4, 1),
            effective_until=date(2026, 12, 1),
            strength=Decimal("0.50"),
            uncertainty="low",
            evidence_ref="DOC-EXPIRED-D",
            rationale="Expired charter fuel clause.",
        )
        dup_first = self.relationships.relationships[0].model_copy(update={
            "received_at": self.at - timedelta(minutes=2),
            "available_from": self.at - timedelta(minutes=2),
        })
        shuffled = RelationshipPack(
            relationships=(expired, dup_first, *reversed(self.relationships.relationships)),
        )
        replayed = explain_event_exposure(
            self.snapshot, relationships=shuffled, shock=self._oil_shock("up"),
            fundamentals_pack=self.fundamentals,
        )
        self.assertEqual(replayed.impacts, morning.impacts)
        self.assertEqual(replayed.coverage.inactive_relationships, 1)

        # Stepping to 18 Dec 11:15 IST activates the late supplier link G -> F as an indirect supply-chain headwind.
        later_cutoff = self.at + timedelta(days=1, hours=2, minutes=15)
        later = explain_event_exposure(
            self.snapshot, relationships=self.relationships, shock=self._oil_shock("up"),
            fundamentals_pack=self.fundamentals, at=later_cutoff,
        )
        self.assertNotIn("F", later.unlinked_codes)
        f_imp = next(imp for imp in later.impacts if imp.code == "F")
        self.assertFalse(f_imp.direct_and_sector_pathways)
        self.assertEqual(len(f_imp.indirect_pathways), 1)
        self.assertEqual(f_imp.indirect_pathways[0].pathway_kind, "indirect_supply_chain")
        self.assertEqual(f_imp.indirect_pathways[0].via_labels, ("Gale Energy",))
        self.assertEqual(f_imp.hypothesis.net_direction, "headwind")

        # Re-running at the original 17 Dec 09:00 IST cutoff still returns the exact morning report_id.
        self.assertEqual(
            explain_event_exposure(
                self.snapshot, relationships=self.relationships, shock=self._oil_shock("up"),
                fundamentals_pack=self.fundamentals,
            ).report_id,
            morning.report_id,
        )

        # Conflicting revision and unregistered source are quarantined and surfaced in conflicting_evidence.
        conflict = self.relationships.relationships[1].model_copy(update={"direction": "negative"})
        unreg = expired.model_copy(update={"source_id": "proposed-blog", "effective_until": None})
        bad_pack = RelationshipPack(relationships=(*self.relationships.relationships, conflict, unreg))
        q_report = explain_event_exposure(
            self.snapshot, relationships=bad_pack, shock=self._oil_shock("up"),
            fundamentals_pack=self.fundamentals,
        )
        self.assertIn("A", q_report.unlinked_codes)
        self.assertTrue(any("conflicting_revision" in c for c in q_report.conflicting_evidence))
        self.assertTrue(any("unregistered_source" in c for c in q_report.conflicting_evidence))

        with self.assertRaisesRegex(ValidationError, "strictly before"):
            explain_event_exposure(
                self.snapshot, relationships=self.relationships, shock=self._oil_shock("up", clock_offset_minutes=0),
            )
        with self.assertRaisesRegex(ValidationError, "timezone"):
            build_exposure_graph(self.relationships, self.at.replace(tzinfo=None))


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class ExposureRelationshipStoreTests(_ExposureFixtureMixin, unittest.TestCase):
    def setUp(self):
        self.init_fixtures()
        socket = "host=/run/r2p-test connect_timeout=3"
        name = f"exposure_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
            ).fetchone(), ("r2p-migration-test", "", True))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        self.dsn = f"{socket} dbname={name}"
        migrate_research_database(self.dsn)
        self.conn = self.enterContext(psycopg.connect(self.dsn, autocommit=True))

    def test_persisted_relationships_are_scoped_append_only_and_match_in_memory_replay(self):
        with patch("socket.socket.connect", side_effect=AssertionError("No upstream network")):
            receipts = [append_relationship(self.conn, SCOPE, rel) for rel in self.relationships.relationships]
            self.assertTrue(all(r.status == "inserted" for r in receipts))

            first = self.relationships.relationships[0]
            retry = first.model_copy(update={
                "received_at": self.at - timedelta(minutes=1),
                "available_from": self.at - timedelta(minutes=1),
            })
            self.assertEqual(append_relationship(self.conn, SCOPE, retry).status, "duplicate")

            persisted = read_relationship_pack(self.conn, SCOPE, self.at)
            # The late supplier link (18 Dec) is excluded at 17 Dec 09:00 IST.
            self.assertEqual(len(persisted.relationships), len(self.relationships.relationships) - 1)

            db_report = explain_event_exposure(
                self.snapshot, relationships=persisted, shock=self._oil_shock("up"),
                fundamentals_pack=self.fundamentals,
            )
            mem_report = explain_event_exposure(
                self.snapshot, relationships=self.relationships, shock=self._oil_shock("up"),
                fundamentals_pack=self.fundamentals,
            )
            self.assertEqual(db_report, mem_report)
            self.assertEqual(db_report.report_id, mem_report.report_id)

            # Another ReplayScope is completely isolated.
            other_scope = SCOPE.model_copy(update={"replay_id": "other"})
            self.assertFalse(read_relationship_pack(self.conn, other_scope, self.at).relationships)

            # Conflicting payload under the same relationship identity is retained and quarantined on read.
            disputed = first.model_copy(update={"direction": "positive"})
            self.assertEqual(append_relationship(self.conn, SCOPE, disputed).status, "conflict")
            disputed_pack = read_relationship_pack(self.conn, SCOPE, self.at)
            self.assertTrue(build_exposure_graph(disputed_pack, self.at).quarantined)

            for stmt in (
                "UPDATE research_v1.exposure_relationships SET revision = 2",
                "DELETE FROM research_v1.exposure_relationships",
                "TRUNCATE research_v1.exposure_relationships",
            ):
                with self.assertRaisesRegex(psycopg.errors.ObjectNotInPrerequisiteState, "append-only"):
                    self.conn.execute(stmt)
