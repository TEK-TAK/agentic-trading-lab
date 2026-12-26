"""Verify r2p_review governance, automated approval denial, legacy/demo quarantine, cutoffs, isolation, and rollback."""

import asyncio
from dataclasses import asdict
from datetime import date, timedelta
from decimal import Decimal
import io
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.cli import main as cli_main
from agentic_trading_lab.error_drift import (
    DriftRuleConfig,
    OutcomeObservation,
    analyze_recurring_errors,
    save_drift_report,
)
from agentic_trading_lab.market import market_digest
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import research_run
from agentic_trading_lab.market_snapshot import FictionalMarket
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.retrieval import _research_passages, session_cutoff_ist
from agentic_trading_lab.simulator import IdempotencyConflictError
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.trial_store import (
    DriftReview,
    LessonDraft,
    TrialReview,
    drift_review_receipt,
    record_drift_review,
    record_review,
    register_trial,
    save_result,
    trial_receipt,
)
from agentic_trading_lab.walk_forward import BookRef, TrialPlan

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class HumanReviewGovernanceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        self.role_db = f"gov_review_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
            ).fetchone(), ("r2p-migration-test", "", True))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.role_db)))
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                owner.execute(sql.SQL(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) "
                    "THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$"
                ).format(sql.Literal(role), sql.Identifier(role)))

        self.owner_dsn = f"{socket} dbname={self.role_db}"
        migrate_research_database(self.owner_dsn)
        access_sql = Path("scripts/supervised-access.sql").read_text()
        sql_body = access_sql.replace("\\set ON_ERROR_STOP on\n", "").replace(
            "current_setting('cluster_name') <> 'r2p-supervised-test'",
            "current_setting('cluster_name') <> 'r2p-migration-test'",
        ).replace(
            "current_database() <> 'postgres'", f"current_database() <> '{self.role_db}'"
        ).replace(
            "current_user <> 'postgres'", "current_user <> 'www-data'"
        ).replace(
            "ON DATABASE postgres", f"ON DATABASE {self.role_db}"
        ).replace(
            "IN DATABASE postgres", f"IN DATABASE {self.role_db}"
        )
        with psycopg.connect(self.owner_dsn, autocommit=True) as conn:
            conn.execute(sql_body)

    def role_dsn(self, role: str) -> str:
        return f"{self.owner_dsn} options='-c role={role}'"

    def _seed_settled_book_and_drift_draft(self) -> tuple[str, str, str]:
        # Run 2 sessions via real r2p_reader + r2p_checkpoint roles so 2026-12-17 settles at 2026-12-18 09:16
        for idx, day_str in enumerate(("2026-12-17", "2026-12-18")):
            req = ResearchRunRequest(
                version="r2p.v1", experiment_id="challenger", book_id="standard", run_id=f"chal-{day_str[-2:]}",
                market="BOTH", session=day_str, horizon="next_session",
                batch_id=f"candidate-market-{day_str[-2:]}", policy_version="fictional-long-only-v1",
            )
            asyncio.run(research_run(
                req,
                port=FictionalMarket(req.session), reader=MockReader(),
                reader_dsn=self.role_dsn("r2p_reader"),
                checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
            ))
            for step_num in (idx * 2, idx * 2 + 1):
                advance_book(
                    self.role_dsn("r2p_checkpoint"),
                    AdvanceRequest(request=req, generation=0, step=step_num),
                    reader_dsn=self.role_dsn("r2p_reader"),
                )

        with psycopg.connect(self.role_dsn("r2p_reader")) as conn:
            decision_id, rev_id, raw_rev = conn.execute("""
                SELECT decision_id, review_id, result FROM research_v1.reviews
                WHERE experiment_id = 'challenger' AND book_id = 'standard'
            """).fetchone()
        settled_when = session_cutoff_ist("2026-12-18", "09:16")

        # Create a qualifying drift report & draft via r2p_trial
        cfg = DriftRuleConfig(
            window_start=date(2026, 12, 1),
            window_end=date(2026, 12, 17),
            minimum_overall_pairs=30,
            minimum_slice_count=8,
            max_miss_rate=Decimal("0.55"),
        )
        obs_list = []
        for idx, d in enumerate(["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-17"]):
            for code, issuer in (("A", "Aster Air"), ("B", "Baywing")):
                obs_list.append(OutcomeObservation(
                    session=date.fromisoformat(d),
                    code=code,
                    issuer=issuer,
                    sector="Passenger airlines",
                    regime="volatile",
                    decision_id=decision_id if d == "2026-12-17" else market_digest(("d", d, code)),
                    review_id=rev_id if d == "2026-12-17" else market_digest(("r", d, code)),
                    status="SCORED",
                    settled_at=settled_when,
                    rose=False,
                    action="CONSIDER" if idx < 3 or d == "2026-12-17" else "SKIP",
                    baseline_prob=0.45,
                    candidate_prob=0.85 if idx < 3 or d == "2026-12-17" else 0.25,
                ))
        report = analyze_recurring_errors(
            experiment_id="challenger",
            book_id="standard",
            as_of=settled_when + timedelta(minutes=5),
            config=cfg,
            observations=obs_list,
        )
        saved = save_drift_report(self.role_dsn("r2p_trial"), report)
        return report.report_id, saved["inserted_draft_ids"][0], rev_id

    def test_automated_roles_denied_and_legacy_or_demo_approvals_excluded_until_r2p_review(self):
        report_id, draft_id, rev_id = self._seed_settled_book_and_drift_draft()

        # Insert a legacy unverified lesson (verified_review_id IS NULL) claiming owner approval in title/text
        early_ts = session_cutoff_ist("2026-12-18", "09:30")
        with psycopg.connect(self.owner_dsn, autocommit=True) as owner_conn:
            doc_id, = owner_conn.execute("""
                INSERT INTO research_v1.evidence_documents (
                    batch_id, scope, experiment_id, book_id, data_class, evidence_id, revision_id,
                    evidence_type, issuer_id, trading_horizon, scope_level, granularity, source_path,
                    title, document_sha256, publication_status, access_roles, published_at, received_at,
                    available_from, requires_settlement, settlement_status, settled_at, verified_review_id
                ) VALUES (
                    'candidate-market-21', 'book', 'challenger', 'standard', 'fictional', 'legacy-1', 'legacy-r1',
                    'lesson', 'B', 'next_session', 'issuer', 'reviewed_context', 'legacy.md',
                    'Owner approved legacy lesson', repeat('9', 64), 'approved', ARRAY['paper_analyst'],
                    %s, %s, %s, true, 'settled', %s, NULL
                ) RETURNING document_id
            """, (early_ts, early_ts, early_ts, early_ts)).fetchone()
            owner_conn.execute("""
                INSERT INTO research_v1.evidence_passages (document_id, passage_id, heading, passage)
                VALUES (%s, 'lesson', 'Owner approved', 'Unverified legacy fuel claim for Baywing.')
            """, (doc_id,))

        human_cmd = DriftReview(
            report_id=report_id,
            draft_id=draft_id,
            action="approve_lesson",
            reason="Verified recurring fuel and currency miss on Baywing",
            issuer="B",
            supporting_review=rev_id,
            target_batch="candidate-market-21",
            lesson="Verify separate fuel and foreign-currency lease hedges before ranking Baywing.",
            questions=("What share of lease obligations is unhedged in USD?",),
        )

        # 1) Automated worker roles are denied both in Python and by PostgreSQL triggers/grants
        for worker_role in ("r2p_trial", "r2p_checkpoint", "r2p_ingest", "r2p_reader"):
            with self.assertRaises(PermissionError):
                record_drift_review(self.role_dsn(worker_role), human_cmd)

        # 2) Simulated demonstration review claiming owner approval is retained in audit history
        #    but excluded from trusted retrieval context
        demo_cmd = human_cmd.model_copy(update={
            "review_origin": "demonstration",
            "reason": "Owner approved in simulated walkthrough",
        })
        demo_id = record_drift_review(self.role_dsn("r2p_review"), demo_cmd)
        receipt_after_demo = drift_review_receipt(self.role_dsn("r2p_reader"), draft_id)
        self.assertEqual(receipt_after_demo["reviews"][demo_id]["review_origin"], "demonstration")

        target_req = ResearchRunRequest(
            version="r2p.v1", experiment_id="challenger", book_id="standard", run_id="chal-21",
            market="BOTH", session="2026-12-21", horizon="next_session",
            batch_id="candidate-market-21", policy_version="fictional-long-only-v1",
        )
        with psycopg.connect(self.role_dsn("r2p_reader")) as reader_conn:
            # Neither the legacy unverified lesson nor the demonstration approval appears in trusted retrieval!
            self.assertEqual(
                _research_passages(reader_conn, target_req, ["B"], "fuel lease unhedged Baywing", None, 10),
                [],
            )
            # Legacy record is still preserved in evidence_documents
            self.assertEqual(
                reader_conn.execute(
                    "SELECT count(*) FROM research_v1.evidence_documents WHERE evidence_id = 'legacy-1'"
                ).fetchone(),
                (1,),
            )

        # 3) Mismatched report_id or draft_id fails closed
        with self.assertRaises(IdempotencyConflictError):
            record_drift_review(self.role_dsn("r2p_review"), human_cmd.model_copy(update={"report_id": "0" * 64}))
        with self.assertRaises(IdempotencyConflictError):
            record_drift_review(self.role_dsn("r2p_review"), human_cmd.model_copy(update={"draft_id": "0" * 64}))

        # 4) Authorized human review via r2p_review (tested through CLI stdin!) succeeds and is idempotent on duplicate
        with patch.dict(os.environ, {"RESEARCH_REVIEW_URL": self.role_dsn("r2p_review")}), \
                patch("sys.stdin", io.StringIO(human_cmd.model_dump_json())), \
                patch("sys.stdout", new_callable=io.StringIO) as out_buf:
            rc = cli_main(["paper-trial", "drift-review"])
        self.assertEqual(rc, 0)
        cli_out = json.loads(out_buf.getvalue())
        approved_id = cli_out["review_id"]
        # Duplicate review returns the exact same review_id without duplicating documents
        self.assertEqual(record_drift_review(self.role_dsn("r2p_review"), human_cmd), approved_id)

        full_receipt = drift_review_receipt(self.role_dsn("r2p_reader"), draft_id)
        self.assertEqual(full_receipt["reviews"][approved_id]["recorded_by_role"], "r2p_review")
        self.assertEqual(full_receipt["reviews"][approved_id]["review_origin"], "human_review")

        # 5) Settlement & approval cutoff + cross-book isolation
        with psycopg.connect(self.role_dsn("r2p_reader")) as reader_conn:
            avail_ts, = reader_conn.execute(
                "SELECT available_from FROM research_v1.evidence_documents WHERE verified_review_id = %s",
                (approved_id,),
            ).fetchone()

            def query_at(ts, **overrides):
                with patch("agentic_trading_lab.research_contracts.session_cutoff_ist", return_value=ts):
                    return _research_passages(
                        reader_conn,
                        target_req.model_copy(update=overrides),
                        ["B"],
                        "hedges lease",
                        None,
                        10,
                    )

            # At or before available_from: excluded
            self.assertEqual(query_at(avail_ts), [])
            # Strictly after available_from in matching book & batch: returns ONLY the verified lesson, never legacy!
            after_ts = avail_ts + timedelta(microseconds=1)
            hits = query_at(after_ts)
            self.assertEqual({h["passage"] for h in hits}, {human_cmd.lesson, *human_cmd.questions})
            # Cross-book, cross-experiment, and cross-batch isolation
            self.assertEqual(query_at(after_ts, experiment_id="incumbent"), [])
            self.assertEqual(query_at(after_ts, book_id="other-book"), [])
            self.assertEqual(query_at(after_ts, batch_id="other-batch"), [])

        # 6) Non-activating approve_paper + rollback on drift draft (and TrialReview demo quarantine)
        paper_approve = DriftReview(
            report_id=report_id,
            draft_id=draft_id,
            action="approve_paper",
            reason="Approve shadow feature test on a fresh paper book only",
        )
        paper_id = record_drift_review(self.role_dsn("r2p_review"), paper_approve)
        with self.assertRaises(IdempotencyConflictError):
            record_drift_review(self.role_dsn("r2p_review"), DriftReview(
                report_id=report_id, draft_id=draft_id, action="reject", reason="Conflicting second verdict",
            ))

        rollback_cmd = DriftReview(
            report_id=report_id,
            draft_id=draft_id,
            action="rollback",
            reference=paper_id,
            reason="Revert candidate selection for future paper trials without altering past receipts",
        )
        rb_id = record_drift_review(self.role_dsn("r2p_review"), rollback_cmd)
        self.assertEqual(record_drift_review(self.role_dsn("r2p_review"), rollback_cmd), rb_id)

        final_receipt = drift_review_receipt(self.role_dsn("r2p_reader"), draft_id)
        self.assertFalse(final_receipt["reviews"][rb_id]["activates_change"])
        with psycopg.connect(self.owner_dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (4,))
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.books").fetchone(), (1,))

        # Also verify TrialReview automated denial & demonstration non-activation on untouched holdout book
        plan = TrialPlan.model_validate_json((EXAMPLES / "evaluation-plan.json").read_bytes()).model_copy(update={
            "incumbent": BookRef(experiment_id="inc-fresh", book_id="standard"),
            "challenger": BookRef(experiment_id="chal-fresh", book_id="standard"),
        })
        register_trial(self.role_dsn("r2p_trial"), plan)
        res = save_result(self.role_dsn("r2p_trial"), plan, {"judgement": "review required"})
        t_meta = dict(version=plan.version, trial_id=plan.trial_id, result_hash=market_digest(res))
        with self.assertRaises(PermissionError):
            record_review(self.role_dsn("r2p_trial"), TrialReview(**t_meta, action="approve_paper", reason="Auto"))
        demo_trial_rev = record_review(
            self.role_dsn("r2p_review"),
            TrialReview(**t_meta, action="approve_paper", reason="Demo label", review_origin="demonstration"),
        )
        # Real human review can still record the authoritative verdict after a demonstration entry!
        real_trial_rev = record_review(
            self.role_dsn("r2p_review"),
            TrialReview(**t_meta, action="approve_paper", reason="Owner verified"),
        )
        t_rec = trial_receipt(self.role_dsn("r2p_reader"), plan.trial_id)
        self.assertEqual(t_rec["reviews"][demo_trial_rev]["review_origin"], "demonstration")
        self.assertEqual(t_rec["reviews"][real_trial_rev]["review_origin"], "human_review")
        self.assertEqual(t_rec["reviews"][real_trial_rev]["recorded_by_role"], "r2p_review")


if __name__ == "__main__":
    unittest.main()
