import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.advisory_findings import (
    append_advisory_assessment,
    build_advisory_assessment,
    read_advisory_assessments,
)
from agentic_trading_lab.exposure_graph import EventShock, HeldPosition, RelationshipPack, explain_event_exposure
from agentic_trading_lab.fundamental_features import FundamentalMacroPack
from agentic_trading_lab.market_snapshot import FictionalMarket, read_snapshot
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_context import SUPPLEMENTAL_BRANCHES, freeze_research
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import ResearchLog, research_run
from agentic_trading_lab.research_worklist import attach_selective_plan
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.supervised_research import ResearchStep, supervise

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class AdvisoryFindingsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No external network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        name = f"advisory_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
            ).fetchone(), ("r2p-migration-test", "", True))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        self.dsn = f"{socket} dbname={name}"
        migrate_research_database(self.dsn)
        self.relationships = RelationshipPack.model_validate_json(
            (EXAMPLES / "exposure-relationships-v1.json").read_bytes()
        )
        self.fundamentals = FundamentalMacroPack.model_validate_json(
            (EXAMPLES / "fundamentals-macro-v1.json").read_bytes()
        )

    def _table_digest(self, conn: psycopg.Connection) -> tuple:
        return (
            conn.execute("SELECT run_id, input_hash, frozen::text FROM research_v1.frozen_runs ORDER BY run_id").fetchall(),
            conn.execute("SELECT run_id, decision_id, receipt::text FROM research_v1.decisions ORDER BY run_id").fetchall(),
            conn.execute(
                "SELECT step, decision_id, cash, unsettled, snapshot::text FROM research_v1.portfolio_steps ORDER BY step"
            ).fetchall(),
            conn.execute(
                "SELECT step, security_id, venue, shares, basis_inr FROM research_v1.positions ORDER BY step, security_id"
            ).fetchall(),
        )

    def test_reversing_later_event_appends_shadow_explanation_without_changing_hashes_cash_orders_or_fees(self):
        req_17 = ResearchRunRequest(
            version="r2p.v1", experiment_id="adv-exp", book_id="adv-book", run_id="adv-17",
            market="BOTH", session="2026-12-17", horizon="next_session",
            batch_id="candidate-market-17", policy_version="fictional-long-only-v1",
        )
        port_17 = FictionalMarket("2026-12-17")
        snap_17 = read_snapshot(req_17, port_17, at=req_17.cutoff)
        base_ctx = freeze_research(req_17, snap_17, self.dsn)

        morning_ts = req_17.cutoff - timedelta(minutes=15)
        morning_shock = EventShock(
            factor_id="oil", direction="up", magnitude_pct=7.5,
            source_id="fixture-statistics", event_id="oil-17", revision=1,
            published_at=morning_ts, received_at=morning_ts, available_from=morning_ts,
        )
        sel_ctx = attach_selective_plan(
            base_ctx, snap_17, relationships=self.relationships, shock=morning_shock,
            fundamentals_pack=self.fundamentals,
        )
        log = ResearchLog(self.dsn, req_17)
        step = ResearchStep.start(sel_ctx, datetime.now(UTC), timedelta(seconds=30))
        completed = asyncio.run(supervise(step, MockReader(), log.save))
        self.assertEqual(completed.stage, "challenged")

        # Advance canonical 17 Dec plan (09:00) and opening fill (09:16: buy 12 B @ 500 = 6000 + 9 fee -> 93,991 cash).
        plan_cp = advance_book(self.dsn, AdvanceRequest(request=req_17, step=0, generation=0), reader_dsn=self.dsn)
        open_cp = advance_book(self.dsn, AdvanceRequest(request=req_17, step=1, generation=0), reader_dsn=self.dsn)
        self.assertEqual((open_cp["cash"], open_cp["unsettled"], open_cp["shares"]), ("93991.00", "0", 12))
        self.assertEqual(Decimal(open_cp["fills"][0]["step"]["charges"]), Decimal("9"))

        # Persist morning shadow advisory assessment (headwind on Passenger airlines).
        morning_exp = explain_event_exposure(
            snap_17, relationships=self.relationships, shock=morning_shock, fundamentals_pack=self.fundamentals,
        )
        supp_packets = tuple(a for a in completed.attempts if a.role in SUPPLEMENTAL_BRANCHES)
        first_adv = build_advisory_assessment(
            completed.run, exposure_report=morning_exp, supplemental_findings=supp_packets,
        )
        self.assertEqual(first_adv.sector_effect_direction, "headwind")
        self.assertFalse(first_adv.outlook_reversed)
        _, status_1 = append_advisory_assessment(self.dsn, first_adv)
        self.assertEqual(status_1, "inserted")

        with psycopg.connect(self.dsn) as conn:
            canonical_before = self._table_digest(conn)

        # Later at 11:31 IST, a corrected oil release reverses the move downward -> airline cost relief (tailwind)!
        corr_ts = req_17.cutoff + timedelta(hours=2, minutes=30)
        later_cutoff = req_17.cutoff + timedelta(hours=2, minutes=31)
        reversing_shock = EventShock(
            factor_id="oil", direction="down", magnitude_pct=4.0,
            source_id="fixture-statistics", event_id="oil-17", revision=2,
            published_at=corr_ts, received_at=corr_ts, available_from=corr_ts,
        )
        later_exp = explain_event_exposure(
            snap_17, relationships=self.relationships, shock=reversing_shock,
            fundamentals_pack=self.fundamentals, holdings=(HeldPosition(code="B", venue="BSE", shares=12),),
            at=later_cutoff,
        )
        second_adv = build_advisory_assessment(
            completed.run, exposure_report=later_exp, supplemental_findings=supp_packets,
            prior_assessment=first_adv,
        )
        self.assertEqual(second_adv.prior_sector_direction, "headwind")
        self.assertEqual(second_adv.sector_effect_direction, "tailwind")
        self.assertTrue(second_adv.outlook_reversed)
        self.assertEqual(second_adv.supersedes_assessment_id, first_adv.assessment_id)
        self.assertEqual(second_adv.canonical_decision_id, plan_cp["decision_id"])
        self.assertTrue(any("reversed from headwind" in d for d in second_adv.disagreements))

        _, status_2 = append_advisory_assessment(self.dsn, second_adv)
        self.assertEqual(status_2, "inserted")
        # Repeating the exact correction is idempotent and creates no extra assessment.
        _, status_dup = append_advisory_assessment(self.dsn, second_adv)
        self.assertEqual(status_dup, "duplicate")

        with psycopg.connect(self.dsn, autocommit=True) as conn:
            # Canonical hashes, decisions, cash, orders, shares, and fees are 100% untouched!
            self.assertEqual(self._table_digest(conn), canonical_before)
            for stmt in (
                "UPDATE research_v1.advisory_assessments SET config_version = 'mutated'",
                "DELETE FROM research_v1.advisory_assessments",
                "TRUNCATE research_v1.advisory_assessments",
            ):
                with self.assertRaisesRegex(psycopg.errors.ObjectNotInPrerequisiteState, "append-only"):
                    conn.execute(stmt)

        # As-of reads preserve morning-only view at 09:00 IST and show both assessments at 11:31 IST.
        morning_only = read_advisory_assessments(
            self.dsn, experiment_id="adv-exp", book_id="adv-book", until=req_17.cutoff,
        )
        self.assertEqual(morning_only, (first_adv,))
        all_saved = read_advisory_assessments(self.dsn, experiment_id="adv-exp", book_id="adv-book")
        self.assertEqual(all_saved, (first_adv, second_adv))

        # Walkthrough verification: blocked 18 Dec run blocks new entries while executing eligible exit of 12 B @ 505!
        req_18 = ResearchRunRequest(
            version="r2p.v1", experiment_id="adv-exp", book_id="adv-book", run_id="adv-18",
            market="BOTH", session="2026-12-18", horizon="next_session",
            batch_id="candidate-market-18", policy_version="fictional-long-only-v1",
        )

        class UnresolvedChallengeReader(MockReader):
            async def read(self, question, *, objection):
                reading = await super().read(question, objection=objection)
                return reading.model_copy(update={"addressed": ()})

        verdict_18 = asyncio.run(research_run(
            req_18, reader_dsn=self.dsn, checkpoint_dsn=self.dsn, reader=UnresolvedChallengeReader(),
            port=FictionalMarket(req_18.session),
        ))
        self.assertIsNone(verdict_18.decision)
        plan_18 = advance_book(self.dsn, AdvanceRequest(request=req_18, step=2, generation=0), reader_dsn=self.dsn)
        self.assertIsNone(plan_18["decision_id"])
        exit_18 = advance_book(self.dsn, AdvanceRequest(request=req_18, step=3, generation=0), reader_dsn=self.dsn)
        self.assertEqual(
            (Decimal(exit_18["cash"]), Decimal(exit_18["unsettled"]), exit_18["shares"]),
            (Decimal("100042"), Decimal("6051"), 0),
        )
        self.assertEqual(exit_18["fills"][0]["step"]["action"], "EXIT")
        self.assertEqual(Decimal(exit_18["fills"][0]["step"]["charges"]), Decimal("9"))
