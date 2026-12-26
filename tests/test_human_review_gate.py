"""Task 6.1 [GOV-002]: Positive r2p_review identity, clock_timestamp() enforcement, and lesson revocation."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from agentic_trading_lab.error_drift import (
    DriftRuleConfig,
    OutcomeObservation,
    analyze_recurring_errors,
    save_drift_report,
)
from agentic_trading_lab.investor import Selection, investor_summary
from agentic_trading_lab.market import market_digest
from agentic_trading_lab.market_snapshot import FictionalMarket
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import research_run
from agentic_trading_lab.retrieval import _research_passages, session_cutoff_ist
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.trial_store import (
    DriftReview,
    record_drift_review,
    revoke_review,
)


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class PositiveHumanReviewGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"pos_gov_{uuid4().hex[:12]}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
            for role in (
                "r2p_reader", "r2p_checkpoint", "r2p_tracking",
                "r2p_ingest", "r2p_trial", "r2p_review", "r2p_rogue",
            ):
                owner.execute(sql.SQL(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) "
                    "THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$"
                ).format(sql.Literal(role), sql.Identifier(role)))
        self.addCleanup(self._drop_db, socket, self.db_name)

        self.owner_dsn = f"{socket} dbname={self.db_name}"
        migrate_research_database(self.owner_dsn)
        access_sql = Path("scripts/supervised-access.sql").read_text()
        sql_body = (
            access_sql.replace("\\set ON_ERROR_STOP on\n", "")
            .replace("current_setting('cluster_name') <> 'r2p-supervised-test'", "current_setting('cluster_name') <> 'r2p-migration-test'")
            .replace("current_database() <> 'postgres'", f"current_database() <> '{self.db_name}'")
            .replace("current_user <> 'postgres'", "current_user <> 'www-data'")
            .replace("ON DATABASE postgres", f"ON DATABASE {self.db_name}")
            .replace("IN DATABASE postgres", f"IN DATABASE {self.db_name}")
        )
        with psycopg.connect(self.owner_dsn, autocommit=True) as conn:
            conn.execute(sql_body)
            conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO r2p_rogue").format(sql.Identifier(self.db_name)))
            conn.execute("GRANT USAGE ON SCHEMA research_v1 TO r2p_rogue")

    @staticmethod
    def _drop_db(socket: str, db_name: str) -> None:
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))

    def role_dsn(self, role: str) -> str:
        return f"{self.owner_dsn} options='-c role={role}'"

    def test_workers_unrelated_roles_and_schema_owner_rejected_spoof_ignored_and_revocation_disqualifies(self) -> None:
        # Seed 2 sessions so 2026-12-17 settles at 2026-12-18 09:16 IST
        last_saved = None
        for idx, day_str in enumerate(("2026-12-17", "2026-12-18")):
            req = ResearchRunRequest(
                version="r2p.v1",
                experiment_id="gov-exp",
                book_id="gov-book",
                run_id=f"gov-{day_str[-2:]}",
                market="BOTH",
                session=day_str,
                horizon="next_session",
                batch_id=f"candidate-market-{day_str[-2:]}",
                policy_version="fictional-long-only-v1",
            )
            asyncio.run(
                research_run(
                    req,
                    port=FictionalMarket(req.session),
                    reader=MockReader(),
                    reader_dsn=self.role_dsn("r2p_reader"),
                    checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
                )
            )
            for step_num in (idx * 2, idx * 2 + 1):
                last_saved = advance_book(
                    self.role_dsn("r2p_checkpoint"),
                    AdvanceRequest(request=req, generation=0, step=step_num),
                    reader_dsn=self.role_dsn("r2p_reader"),
                )

        with psycopg.connect(self.role_dsn("r2p_reader")) as conn:
            dec_id, rev_id = conn.execute(
                "SELECT decision_id, review_id FROM research_v1.reviews WHERE experiment_id = 'gov-exp' AND book_id = 'gov-book'"
            ).fetchone()

        settled_when = session_cutoff_ist("2026-12-18", "09:16")
        cfg = DriftRuleConfig(
            window_start=date(2026, 12, 1),
            window_end=date(2026, 12, 17),
            minimum_overall_pairs=30,
            minimum_slice_count=8,
            max_miss_rate=Decimal("0.55"),
        )
        obs = []
        for idx, d_str in enumerate(("2026-12-10", "2026-12-11", "2026-12-14", "2026-12-17")):
            for code, issuer in (("A", "Aster Air"), ("B", "Baywing")):
                obs.append(OutcomeObservation(
                    session=date.fromisoformat(d_str),
                    code=code,
                    issuer=issuer,
                    sector="Passenger airlines",
                    regime="volatile",
                    decision_id=dec_id if d_str == "2026-12-17" else market_digest(("d", d_str, code)),
                    review_id=rev_id if d_str == "2026-12-17" else market_digest(("r", d_str, code)),
                    status="SCORED",
                    settled_at=settled_when,
                    rose=False,
                    action="CONSIDER" if idx < 3 or d_str == "2026-12-17" else "SKIP",
                    baseline_prob=0.45,
                    candidate_prob=0.85 if idx < 3 or d_str == "2026-12-17" else 0.25,
                ))
        report = analyze_recurring_errors(
            experiment_id="gov-exp",
            book_id="gov-book",
            as_of=settled_when + timedelta(minutes=2),
            config=cfg,
            observations=obs,
        )
        saved_rep = save_drift_report(self.role_dsn("r2p_trial"), report)
        draft_id = saved_rep["inserted_draft_ids"][0]

        spoofed_past = datetime(2020, 1, 1, 0, 0, tzinfo=timezone.utc)
        cmd = DriftReview(
            report_id=report.report_id,
            draft_id=draft_id,
            action="approve_lesson",
            reason="Verified hedge check on Baywing",
            issuer="B",
            supporting_review=rev_id,
            target_batch="candidate-market-21",
            lesson="Check USD lease hedges alongside fuel hedges on Baywing.",
            questions=("What share of Baywing leases are unhedged USD?",),
            reviewed_at=spoofed_past,
        )

        # 1) Automated workers, unrelated role (r2p_rogue), AND schema owner (self.owner_dsn = www-data) are ALL rejected!
        for bad_dsn in (
            self.role_dsn("r2p_trial"),
            self.role_dsn("r2p_checkpoint"),
            self.role_dsn("r2p_ingest"),
            self.role_dsn("r2p_reader"),
            self.role_dsn("r2p_rogue"),
            self.owner_dsn,
        ):
            with self.assertRaises(PermissionError):
                record_drift_review(bad_dsn, cmd)

        # Even a direct raw SQL INSERT by the schema owner (www-data) is rejected by the PostgreSQL trigger!
        with psycopg.connect(self.owner_dsn) as owner_conn:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                owner_conn.execute(
                    """
                    INSERT INTO research_v1.drift_reviews (draft_id, report_id, review_id, recorded_by_role, review_origin, review, saved_at)
                    VALUES (%s, %s, %s, 'r2p_review', 'human_review', %s, %s)
                    """,
                    (
                        draft_id,
                        report.report_id,
                        "e" * 64,
                        Jsonb({"version": "drift-review.v1", "draft_id": draft_id, "report_id": report.report_id, "paper_only": True, "activates_change": False}),
                        spoofed_past,
                    ),
                )

        # 2) Positive r2p_review succeeds AND caller timestamp spoofing (2020-01-01) is overwritten by DB clock_timestamp()!
        before_db_now = datetime.now(timezone.utc) - timedelta(seconds=5)
        approved_id = record_drift_review(self.role_dsn("r2p_review"), cmd)
        with psycopg.connect(self.role_dsn("r2p_reader")) as rconn:
            saved_at, rec_role, avail_from = rconn.execute(
                """
                SELECT dr.saved_at, dr.recorded_by_role, d.available_from
                FROM research_v1.drift_reviews dr
                JOIN research_v1.evidence_documents d ON d.verified_review_id = dr.review_id
                WHERE dr.review_id = %s
                """,
                (approved_id,),
            ).fetchone()
        self.assertEqual(rec_role, "r2p_review")
        self.assertGreater(saved_at, before_db_now)

        # Lesson IS eligible after available_from
        target_req = ResearchRunRequest(
            version="r2p.v1",
            experiment_id="gov-exp",
            book_id="gov-book",
            run_id="gov-21",
            market="BOTH",
            session="2026-12-21",
            horizon="next_session",
            batch_id="candidate-market-21",
            policy_version="fictional-long-only-v1",
        )
        after_avail = avail_from + timedelta(seconds=1)
        with psycopg.connect(self.role_dsn("r2p_reader")) as rconn, \
                patch("agentic_trading_lab.research_contracts.session_cutoff_ist", return_value=after_avail):
            hits_before = _research_passages(rconn, target_req, ["B"], "hedges Baywing", None, 10)
        self.assertTrue(hits_before)

        # 3) Revocation by non-reviewer fails; revocation by r2p_review immediately disqualifies the lesson from retrieval!
        with self.assertRaises(PermissionError):
            revoke_review(self.owner_dsn, review_id=approved_id, reason="Owner cannot revoke directly")
        revoke_review(self.role_dsn("r2p_review"), review_id=approved_id, reason="Superseded by audited Q4 filing")

        with psycopg.connect(self.role_dsn("r2p_reader")) as rconn, \
                patch("agentic_trading_lab.research_contracts.session_cutoff_ist", return_value=after_avail):
            hits_after = _research_passages(rconn, target_req, ["B"], "hedges Baywing", None, 10)
        self.assertEqual(hits_after, [])

        # Investor learning view reflects rolled_back / trusted_for_retrieval=False when queried after avail_from
        from agentic_trading_lab.investor import _build_learning_view

        with psycopg.connect(self.role_dsn("r2p_reader")) as rconn:
            lview = _build_learning_view(
                rconn,
                experiment_id="gov-exp",
                book_id="gov-book",
                as_of=after_avail,
                model_version="mock",
            )
        lesson_docs = [item for item in lview.lessons if item.kind == "lesson_document"]
        self.assertEqual(len(lesson_docs), 1)
        self.assertEqual(lesson_docs[0].status, "rolled_back")
        self.assertFalse(lesson_docs[0].trusted_for_retrieval)


if __name__ == "__main__":
    unittest.main()
