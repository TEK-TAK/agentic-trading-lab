"""Task 1.4 [MEM-001, RES-001]: Two-way Obsidian Secondary Brain bridge verification."""

from __future__ import annotations

import asyncio
from datetime import date, timedelta
from decimal import Decimal
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from agentic_trading_lab.advisory_findings import append_advisory_assessment, build_advisory_assessment
from agentic_trading_lab.error_drift import (
    DriftRuleConfig,
    OutcomeObservation,
    analyze_recurring_errors,
    save_drift_report,
)
from agentic_trading_lab.exposure_graph import EventShock, RelationshipPack, explain_event_exposure
from agentic_trading_lab.fundamental_features import FundamentalMacroPack
from agentic_trading_lab.market import market_digest
from agentic_trading_lab.market_snapshot import FictionalMarket, read_snapshot
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.obsidian_bridge import (
    export_approved_lesson,
    export_assessment_briefs,
    ingest_human_vault_notes,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import ResearchLog, book_policy, research_run
from agentic_trading_lab.retrieval import _research_passages, session_cutoff_ist
from agentic_trading_lab.simulator import ValidationError
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.trial_store import DriftReview, record_drift_review, revoke_review

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class ObsidianBridgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"obsidian_{uuid4().hex[:12]}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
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

    @staticmethod
    def _drop_db(socket: str, db_name: str) -> None:
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))

    def role_dsn(self, role: str) -> str:
        return f"{self.owner_dsn} options='-c role={role}'"

    def test_two_way_obsidian_bridge_rejects_traversal_symlinks_and_unapproved_lessons(self) -> None:
        with TemporaryDirectory() as tmp:
            vault = Path(tmp) / "vault"
            human_dir = vault / "human-notes"
            human_dir.mkdir(parents=True)
            outside = Path(tmp) / "outside-secret.md"
            outside.write_text("# Secret\nDo not read.", encoding="utf-8")

            thesis = human_dir / "cargo-tariff-thesis.md"
            original_content = "# Cargo Tariff Thesis\n\nCheck air-cargo customs tariff exposure on Baywing.\n"
            thesis.write_text(original_content, encoding="utf-8")
            original_stat = thesis.stat()

            sym_note = human_dir / "linked.md"
            sym_note.symlink_to(outside)

            cutoff = session_cutoff_ist("2026-12-17", "09:00")

            # 1) Reject path traversal, subdirectories, hidden files, and symlinks
            for bad_name in ("../outside-secret.md", "sub/note.md", ".hidden.md", "linked.md"):
                with self.assertRaises(ValidationError):
                    ingest_human_vault_notes(
                        self.role_dsn("r2p_checkpoint"),
                        vault_root=vault,
                        selected_notes=[bad_name],
                        as_of=cutoff,
                        reader_dsn=self.role_dsn("r2p_reader"),
                    )

            # 2) Ingest selected human note: source file untouched, idempotent retry, never enters evidence_documents
            first_ing = ingest_human_vault_notes(
                self.role_dsn("r2p_checkpoint"),
                vault_root=vault,
                selected_notes=["cargo-tariff-thesis.md"],
                as_of=cutoff,
                target_issuers=("B",),
                reader_dsn=self.role_dsn("r2p_reader"),
            )
            self.assertEqual((first_ing["inserted"], first_ing["reused"]), (1, 0))
            self.assertEqual(thesis.read_text(encoding="utf-8"), original_content)
            self.assertEqual(thesis.stat().st_mtime_ns, original_stat.st_mtime_ns)

            retry_ing = ingest_human_vault_notes(
                self.role_dsn("r2p_checkpoint"),
                vault_root=vault,
                selected_notes=["cargo-tariff-thesis.md"],
                as_of=cutoff,
                target_issuers=("B",),
                reader_dsn=self.role_dsn("r2p_reader"),
            )
            self.assertEqual((retry_ing["inserted"], retry_ing["reused"]), (0, 1))

            with psycopg.connect(self.role_dsn("r2p_reader")) as rconn:
                self.assertEqual(
                    rconn.execute("SELECT count(*) FROM research_v1.evidence_documents").fetchone(),
                    (0,),
                )
                self.assertEqual(
                    rconn.execute("SELECT count(*) FROM research_v1.human_leads WHERE origin = 'obsidian_vault'").fetchone(),
                    (1,),
                )

            # 3) Run 2 sessions, publish an AdvisoryAssessment, and verify assessment export + digest check + idempotent retry
            relationships = RelationshipPack.model_validate_json((EXAMPLES / "exposure-relationships-v1.json").read_bytes())
            fundamentals = FundamentalMacroPack.model_validate_json((EXAMPLES / "fundamentals-macro-v1.json").read_bytes())
            adv_id = None
            for idx, day_str in enumerate(("2026-12-17", "2026-12-18")):
                req = ResearchRunRequest(
                    version="r2p.v1",
                    experiment_id="obs-exp",
                    book_id="obs-book",
                    run_id=f"obs-{day_str[-2:]}",
                    market="BOTH",
                    session=day_str,
                    horizon="next_session",
                    batch_id=f"candidate-market-{day_str[-2:]}",
                    policy_version="fictional-long-only-v1",
                )
                port = FictionalMarket(req.session)
                asyncio.run(
                    research_run(
                        req,
                        port=port,
                        reader=MockReader(),
                        reader_dsn=self.role_dsn("r2p_reader"),
                        checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
                    )
                )
                if day_str == "2026-12-17":
                    loaded = ResearchLog(self.role_dsn("r2p_reader"), req).load()
                    assert loaded is not None
                    snap = read_snapshot(req, port, at=req.cutoff, policy=book_policy(req.policy_version), readiness=loaded.run.manifest.readiness)
                    shock_ts = req.cutoff - timedelta(minutes=15)
                    shock = EventShock(
                        factor_id="oil", direction="up", magnitude_pct=7.5,
                        source_id="fixture-statistics", event_id="oil-obs-17", revision=1,
                        published_at=shock_ts, received_at=shock_ts, available_from=shock_ts,
                    )
                    exp_rep = explain_event_exposure(snap, relationships=relationships, shock=shock, fundamentals_pack=fundamentals)
                    adv = build_advisory_assessment(loaded.run, exposure_report=exp_rep)
                    append_advisory_assessment(self.role_dsn("r2p_checkpoint"), adv)
                    adv_id = adv.assessment_id
                for step_num in (idx * 2, idx * 2 + 1):
                    advance_book(
                        self.role_dsn("r2p_checkpoint"),
                        AdvanceRequest(request=req, generation=0, step=step_num),
                        reader_dsn=self.role_dsn("r2p_reader"),
                    )

            assert adv_id is not None
            exp1 = export_assessment_briefs(self.role_dsn("r2p_reader"), vault_root=vault, assessment_id=adv_id)
            self.assertGreaterEqual(len(exp1["written"]), 2)
            self.assertEqual(exp1["unchanged"], [])

            # Idempotent retry writes 0 changed files
            exp2 = export_assessment_briefs(self.role_dsn("r2p_reader"), vault_root=vault, assessment_id=adv_id)
            self.assertEqual(exp2["written"], [])
            self.assertEqual(set(exp2["unchanged"]), set(exp1["written"]))

            event_brief_text = (vault / "agent-knowledge" / "events" / f"assessment-{adv_id[:16]}.md").read_text(encoding="utf-8")
            self.assertIn(f"assessment_id: {adv_id}", event_brief_text)
            self.assertIn("primary_evidence: false", event_brief_text)
            self.assertIn("[[companies/", event_brief_text)

            # Exported agent briefs cannot be ingested as human notes
            with self.assertRaises(ValidationError):
                ingest_human_vault_notes(
                    self.role_dsn("r2p_checkpoint"),
                    vault_root=vault,
                    selected_notes=[f"../agent-knowledge/events/assessment-{adv_id[:16]}.md"],
                    as_of=cutoff,
                    reader_dsn=self.role_dsn("r2p_reader"),
                )

            # Tampered assessment digest in DB is rejected by export_assessment_briefs
            bad_adv_id = "f" * 64
            with psycopg.connect(self.owner_dsn) as conn:
                raw_good, = conn.execute(
                    "SELECT assessment FROM research_v1.advisory_assessments WHERE assessment_id = %s",
                    (adv_id,),
                ).fetchone()
                tampered = {**raw_good, "assessment_id": bad_adv_id, "config_version": "tampered-cfg"}
                conn.execute(
                    """
                    INSERT INTO research_v1.advisory_assessments (
                        assessment_id, experiment_id, book_id, run_id, cutoff,
                        snapshot_hash, canonical_decision_id, config_version, model_version,
                        evidence_digest, assessment
                    ) VALUES (%s, 'obs-exp', 'obs-book', 'obs-17', %s, %s, %s, 'tampered-cfg', %s, %s, %s)
                    """,
                    (
                        bad_adv_id,
                        raw_good["cutoff"],
                        raw_good["snapshot_hash"],
                        raw_good["canonical_decision_id"],
                        raw_good["model_version"],
                        raw_good["evidence_digest"],
                        Jsonb(tampered),
                    ),
                )
            with self.assertRaisesRegex(ValidationError, "digest"):
                export_assessment_briefs(self.role_dsn("r2p_reader"), vault_root=vault, assessment_id=bad_adv_id)

            # 4) Lesson export: demonstration/unapproved rejected; r2p_review-approved exported; revoked rejected!
            with psycopg.connect(self.role_dsn("r2p_reader")) as rconn:
                dec_id, rev_id = rconn.execute(
                    "SELECT decision_id, review_id FROM research_v1.reviews WHERE experiment_id = 'obs-exp' AND book_id = 'obs-book'"
                ).fetchone()
            settled_when = session_cutoff_ist("2026-12-18", "09:16")
            cfg = DriftRuleConfig(
                window_start=date(2026, 12, 1), window_end=date(2026, 12, 17),
                minimum_overall_pairs=30, minimum_slice_count=8, max_miss_rate=Decimal("0.55"),
            )
            obs = []
            for idx_d, d_str in enumerate(("2026-12-10", "2026-12-11", "2026-12-14", "2026-12-17")):
                for code, issuer in (("A", "Aster Air"), ("B", "Baywing")):
                    obs.append(OutcomeObservation(
                        session=date.fromisoformat(d_str), code=code, issuer=issuer,
                        sector="Passenger airlines", regime="volatile",
                        decision_id=dec_id if d_str == "2026-12-17" else market_digest(("od", d_str, code)),
                        review_id=rev_id if d_str == "2026-12-17" else market_digest(("or", d_str, code)),
                        status="SCORED", settled_at=settled_when, rose=False,
                        action="CONSIDER" if idx_d < 3 or d_str == "2026-12-17" else "SKIP",
                        baseline_prob=0.45, candidate_prob=0.85 if idx_d < 3 or d_str == "2026-12-17" else 0.25,
                    ))
            rep = analyze_recurring_errors(
                experiment_id="obs-exp", book_id="obs-book",
                as_of=settled_when + timedelta(minutes=2), config=cfg, observations=obs,
            )
            saved_rep = save_drift_report(self.role_dsn("r2p_trial"), rep)
            draft_id = saved_rep["inserted_draft_ids"][0]

            demo_rev = record_drift_review(
                self.role_dsn("r2p_review"),
                DriftReview(
                    report_id=rep.report_id, draft_id=draft_id, action="approve_lesson",
                    review_origin="demonstration", reason="Demo only",
                    issuer="B", supporting_review=rev_id, target_batch="candidate-market-21",
                    lesson="Demo lesson", questions=("Demo question?",),
                ),
            )
            with self.assertRaises(PermissionError):
                export_approved_lesson(self.role_dsn("r2p_reader"), vault_root=vault, review_id=demo_rev)

            approved_rev = record_drift_review(
                self.role_dsn("r2p_review"),
                DriftReview(
                    report_id=rep.report_id, draft_id=draft_id, action="approve_lesson",
                    review_origin="human_review", reason="Verified human review",
                    issuer="B", supporting_review=rev_id, target_batch="candidate-market-21",
                    lesson="Check USD lease hedges alongside fuel hedges.",
                    questions=("What share of leases is USD-denominated?",),
                ),
            )
            lexp1 = export_approved_lesson(self.role_dsn("r2p_reader"), vault_root=vault, review_id=approved_rev)
            self.assertEqual(len(lexp1["written"]), 1)
            lesson_text = (vault / "agent-knowledge" / "lessons" / f"lesson-{approved_rev[:16]}.md").read_text(encoding="utf-8")
            self.assertIn(f"verified_review_id: {approved_rev}", lesson_text)
            self.assertIn("recorded_by_role: r2p_review", lesson_text)
            self.assertIn("[[companies/B]]", lesson_text)

            # Once revoked, export_approved_lesson rejects exporting the lesson!
            revoke_review(self.role_dsn("r2p_review"), review_id=approved_rev, reason="Revoked after Q4 audit")
            with self.assertRaises(PermissionError):
                export_approved_lesson(self.role_dsn("r2p_reader"), vault_root=vault, review_id=approved_rev)


if __name__ == "__main__":
    unittest.main()
