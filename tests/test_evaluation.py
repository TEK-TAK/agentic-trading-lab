import asyncio
from dataclasses import replace
from datetime import timedelta
import json
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.evaluation import assess_trial, evaluate_trial
from agentic_trading_lab.fictional_market import market_day, opening_observations, review_times
from agentic_trading_lab.market import finalize_market, market_digest, review_decision, screen_market
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import ResearchLog, research_run
from agentic_trading_lab.market_snapshot import FictionalMarket
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.retrieval import _research_passages, session_cutoff_ist
from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError
from agentic_trading_lab.skill_scores import score_evidence, score_forecasts
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.trial_store import (
    LessonDraft, TrialReview, inspect_trial, record_review, register_trial, save_result, trial_receipt,
)
from agentic_trading_lab.walk_forward import TrialPlan, training_sample, walk_forward


def example_plan():
    path = Path(__file__).resolve().parents[1] / "fixtures/research-to-paper/evaluation-plan.json"
    return TrialPlan.model_validate_json(path.read_bytes())


class WalkForwardTests(unittest.TestCase):
    def setUp(self):
        self.plan = example_plan()
        self.rows = training_sample(self.plan)
        self.screens = {d: screen_market(market_day(d.isoformat())) for d in self.plan.test_sessions}

    def test_later_labels_cannot_change_scaling_fitting_or_calibration(self):
        original = walk_forward(self.plan, self.rows, self.screens)
        test_date = self.plan.test_sessions[0]
        changed = [replace(row, features=replace(row.features, last_pct=9999), rose=not row.rose)
                   if row.target_end >= test_date else row for row in self.rows]
        replay = walk_forward(self.plan, changed[::-1], self.screens)
        self.assertEqual(original[0], replay[0])
        self.assertEqual(len(original[0]["predictions"]), 3)
        self.assertNotEqual(original[-1]["fit_id"], replay[-1]["fit_id"])
        for fold in original:
            self.assertLess(max(fold["fit_dates"]), min(fold["calibration_dates"]))
            self.assertTrue(set(fold["fit_dates"]).isdisjoint(fold["calibration_dates"]))
            self.assertTrue(fold["purged_dates"])

    def test_late_or_missing_label_purges_its_whole_date(self):
        cutoff = self.screens[self.plan.test_sessions[0]].cutoff
        first = self.rows[0]
        for bad in (replace(first, known_at=cutoff), replace(first, rose=None),
                    replace(first, target_end=cutoff.date() + timedelta(days=1))):
            fold = walk_forward(self.plan, [bad, *self.rows[1:]], self.screens)[0]
            self.assertIn(first.session.isoformat(), fold["purged_dates"])
        self.assertIn("insufficient", walk_forward(self.plan, [], self.screens)[0]["reason"])

    def test_strict_matched_outcomes_include_skips_and_empty_bands_are_not_perfect(self):
        folds = walk_forward(self.plan, self.rows, self.screens)
        reviews = []
        for day, screen in self.screens.items():
            decision = finalize_market(screen)
            when = review_times(market_day(day.isoformat()))["next"]
            reviews.append((decision, review_decision(decision, opening_observations(), when)))
        for time in ("09:00", "09:16"):
            early = score_forecasts(self.plan, folds, reviews, as_of=session_cutoff_ist("2026-12-18", time))
            self.assertEqual(early["paired"], 0)
            self.assertIsNone(early["brier"]["baseline"])
        at = session_cutoff_ist("2026-12-21", "09:00")
        report = score_forecasts(self.plan, folds, reviews, as_of=at)
        self.assertEqual((report["paired"], report["skipped_scored"], len(report["excluded"])), (3, 2, 4))
        self.assertAlmostEqual(report["brier"]["baseline"], 0.985 / 3)
        self.assertAlmostEqual(report["coverage"], 3 / 7)
        self.assertIsNone(report["gain_interval_95"])
        for bands in report["bands"].values():
            self.assertEqual(sum(b["count"] for b in bands), 3)
            self.assertTrue(all(b["status"] == "insufficient" for b in bands))
            self.assertTrue(all(b["observed"] is None for b in bands if not b["count"]))
        with self.assertRaisesRegex(ValidationError, "only be paired once"):
            score_forecasts(self.plan, folds, reviews + reviews, as_of=at)
        later = score_forecasts(self.plan, folds, reviews, as_of=session_cutoff_ist("2026-12-22", "09:17"))
        self.assertIsNotNone(later["gain_interval_95"])
        self.assertEqual(later["paired"], 7)


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs a disposable migration cluster.")
class TrialStoreTests(unittest.TestCase):
    def setUp(self):
        socket = "host=/run/r2p-test connect_timeout=3"
        database = f"trial_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses')"
            ).fetchone(), ("r2p-migration-test", ""))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{socket} dbname={database}"
        migrate_research_database(self.dsn)
        self.plan = example_plan()

    def test_inconclusive_trial_retains_rejection_and_only_later_scoped_review_context(self):
        plan = self.plan.model_copy(update={"test_sessions": self.plan.test_sessions[:2]})
        register_trial(self.dsn, plan)
        for scope in (plan.incumbent, plan.challenger):
            for i, day in enumerate(plan.test_sessions):
                request = ResearchRunRequest(
                    version=plan.version, **scope.model_dump(), run_id=f"{scope.experiment_id}-{day.day}",
                    market=plan.market, session=day.isoformat(), horizon="next_session",
                    batch_id=f"candidate-market-{day.day}", policy_version="fictional-long-only-v1",
                )
                asyncio.run(research_run(request, reader_dsn=self.dsn, checkpoint_dsn=self.dsn,
                                         port=FictionalMarket(request.session), reader=MockReader()))
                for step in (i * 2, i * 2 + 1):
                    advance_book(self.dsn, AdvanceRequest(request=request, generation=0, step=step))
        result = evaluate_trial(self.dsn, plan.trial_id)
        self.assertEqual((result["judgement"], result["verdict"]), ("inconclusive", "engineering only"))
        self.assertEqual(result["forecasts"]["paired"], 3)
        self.assertTrue(result["errors"]["execution"])
        source = result["evidence"]["challenger"]["2026-12-17"]
        meta = dict(version=plan.version, trial_id=plan.trial_id, result_hash=market_digest(result))
        with self.assertRaisesRegex(ValidationError, "inconclusive"):
            record_review(self.dsn, TrialReview(**meta, action="approve_paper", reason="Higher score"))
        rejected = record_review(self.dsn, TrialReview(**meta, action="reject", reason="Too few cases"))

        draft = LessonDraft(issuer="B", supporting_review=source["review_id"], target_batch="candidate-market-21",
                            lesson="Fuel hedges need independent currency checks.", questions=("What was hedged?",))
        proposal = TrialReview(**meta, action="draft", reason="Check exposure", draft=draft)
        with self.assertRaisesRegex(ValidationError, "matched"):
            record_review(self.dsn, proposal.model_copy(update={"draft": draft.model_copy(update={"issuer": "D"})}))
        key = record_review(self.dsn, proposal)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.evidence_documents").fetchone(), (0,))
        approval = TrialReview(**meta, action="approve_lesson", reason="Context only", reference=key)
        approved = record_review(self.dsn, approval)
        self.assertEqual(record_review(self.dsn, approval), approved)
        with patch("agentic_trading_lab.evaluation.walk_forward", side_effect=AssertionError):
            self.assertEqual(evaluate_trial(self.dsn, plan.trial_id), result)
            receipt = trial_receipt(self.dsn, plan.trial_id)
        self.assertEqual(set(receipt["reviews"]), {rejected, key, approved})
        with psycopg.connect(self.dsn) as conn:
            available, = conn.execute("SELECT available_from FROM research_v1.evidence_documents").fetchone()
            self.assertGreaterEqual(available, receipt["reviews"][approved]["saved_at"])
            target = request.model_copy(update={"batch_id": draft.target_batch, "session": "2026-12-21"})

            def search(cutoff, **changes):
                with patch("agentic_trading_lab.research_contracts.session_cutoff_ist", return_value=cutoff):
                    return _research_passages(conn, target.model_copy(update=changes), ["B"], "fuel", None, 10)

            self.assertEqual(search(available), [])
            later = available + timedelta(microseconds=1)
            self.assertEqual(search(later, experiment_id=plan.incumbent.experiment_id), [])
            self.assertEqual(search(later, book_id="other"), [])
            self.assertEqual(search(later, batch_id="other"), [])
            self.assertEqual({p["passage"] for p in search(later)}, {draft.lesson, *draft.questions})
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (8,))

        unsafe = result["books"]
        unsafe["challenger"].update(net_return="0.20", drawdown_limit_breached=True)
        source["cutoff_violations"] = 1
        assessment = assess_trial(plan, unsafe, result["forecasts"], result["evidence"], result["blocked"])
        self.assertEqual(assessment["judgement"], "rejected")
        self.assertEqual(len(assessment["rejection_reasons"]), 2)

    def test_paper_approval_and_rollback_reference_exact_versions_without_activating_them(self):
        register_trial(self.dsn, self.plan)
        result = save_result(self.dsn, self.plan, {"judgement": "review required"})
        meta = dict(version=self.plan.version, trial_id=self.plan.trial_id, result_hash=market_digest(result))
        approve = TrialReview(**meta, action="approve_paper", reason="Reviewed for a separate paper trial")
        with self.assertRaises(IdempotencyConflictError):
            record_review(self.dsn, approve.model_copy(update={"result_hash": "a" * 64}))
        key = record_review(self.dsn, approve)
        rollback = TrialReview(**meta, action="rollback", reference=key, reason="Restore previous paper version")
        with self.assertRaises(ValidationError):
            record_review(self.dsn, rollback.model_copy(update={"reference": "0" * 64}))
        reverted = record_review(self.dsn, rollback)
        self.assertEqual(record_review(self.dsn, rollback), reverted)
        saved = trial_receipt(self.dsn, self.plan.trial_id)
        self.assertEqual(saved["result"], result)
        self.assertEqual(saved["reviews"][key]["candidate_version"], self.plan.candidate)
        self.assertEqual(saved["reviews"][reverted]["previous_version"], self.plan.baseline)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.books").fetchone(), (0,))

    def test_relevant_citation_with_an_unsupported_claim_loses_credit(self):
        request = ResearchRunRequest.model_validate(json.loads(
            Path("fixtures/research-to-paper/five-branch-v2.json").read_text()
        )["request"])
        asyncio.run(research_run(request, reader_dsn=self.dsn, checkpoint_dsn=self.dsn,
                                 port=FictionalMarket(request.session), reader=MockReader()))
        step = ResearchLog(self.dsn, request).load()
        good = score_evidence(step)
        self.assertEqual((good["claim_precision"], good["citation_coverage"]), (1, 1))
        attempts = list(step.attempts)
        i = next(i for i, row in enumerate(attempts) if (row.subject, row.role) == ("B", "company_ownership"))
        claims = tuple(c.model_copy(update={"statement": "not supported"}) if c.citation == "F-B-R1" else c
                       for c in attempts[i].claims)
        attempts[i] = attempts[i].model_copy(update={"claims": claims})
        bad = score_evidence(step.model_copy(update={"attempts": tuple(attempts)}))
        self.assertEqual(bad["unsupported"], 1)
        self.assertLess(bad["citation_coverage"], good["citation_coverage"])
        self.assertEqual(bad["recall_at_5"], good["recall_at_5"])

    def test_no_preregistration_no_result_and_no_holdout_reuse(self):
        with self.assertRaisesRegex(ValidationError, "no registered"):
            save_result(self.dsn, self.plan, {})
        digest = register_trial(self.dsn, self.plan)
        self.assertEqual(register_trial(self.dsn, self.plan), digest)
        for change in ({"minimum_pairs": 1}, {"trial_id": "retuned"}):
            with self.assertRaises(IdempotencyConflictError):
                register_trial(self.dsn, self.plan.model_copy(update=change))
        screens = {d: screen_market(market_day(d.isoformat())) for d in self.plan.test_sessions}
        folds = walk_forward(self.plan, training_sample(self.plan), screens)
        result = save_result(self.dsn, self.plan, {"folds": folds})
        with patch("sklearn.linear_model.LogisticRegression.fit", side_effect=AssertionError):
            self.assertEqual(inspect_trial(self.dsn, self.plan.trial_id), (self.plan, result))
        self.assertEqual(result["verdict"], "engineering only")
        with self.assertRaisesRegex(IdempotencyConflictError, "already been evaluated"):
            save_result(self.dsn, self.plan, {"folds": []})

    def test_lightgbm_walk_forward_is_deterministic_and_single_threaded(self):
        lgbm_plan = self.plan.model_copy(update={
            "trial_id": "lgbm-trial-01",
            "candidate": "lightgbm-sigmoid-v1",
        })
        screens = {d: screen_market(market_day(d.isoformat())) for d in lgbm_plan.test_sessions}
        rows = training_sample(lgbm_plan)
        folds_a = walk_forward(lgbm_plan, rows, screens)
        folds_b = walk_forward(lgbm_plan, rows, screens)
        self.assertEqual(folds_a, folds_b)
        self.assertEqual(folds_a[0]["fit"]["model_version"], "lightgbm-sigmoid-v1")
        self.assertEqual(len(folds_a[0]["fit"]["booster_sha256"]), 64)

    def test_historical_trial_verdict_prompt_attribution_and_mixed_class_rejection(self):
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute("""
                INSERT INTO research_v1.source_authorizations (
                    authorization_id, source_id, data_class, permitted_uses, terms_sha256
                ) VALUES ('auth-upstox-eval-01', 'upstox-bars-v1', 'historical',
                          ARRAY['paper_trading', 'external_model'], repeat('e', 64))
            """)
            conn.execute(
                "INSERT INTO research_v1.books VALUES ('exp-fict-1', 'book-fict-1', 'multi-position-v1', 'multi_position_v1')"
            )
        hist_plan = self.plan.model_copy(update={
            "trial_id": "hist-prompt-trial-01",
            "data_class": "historical",
            "authorization_id": "auth-upstox-eval-01",
            "candidate": "lightgbm-sigmoid-v1",
            "reader_mode": "live_llm",
            "incumbent_prompt": "specialist-v1",
            "challenger_prompt": "specialist-v2",
        })
        mixed = hist_plan.model_copy(update={
            "incumbent": self.plan.incumbent.model_copy(update={"experiment_id": "exp-fict-1", "book_id": "book-fict-1"}),
        })
        with self.assertRaisesRegex(IdempotencyConflictError, "conflicts with an existing book"):
            register_trial(self.dsn, mixed)

        register_trial(self.dsn, hist_plan)
        result = save_result(self.dsn, hist_plan, {"judgement": "review required"})
        self.assertEqual(result["verdict"], "historical paper")
        self.assertEqual(result["data_class"], "historical")
        meta = dict(version=hist_plan.version, trial_id=hist_plan.trial_id, result_hash=market_digest(result))
        approve = TrialReview(**meta, action="approve_paper", reason="Historical prompt review")
        key = record_review(self.dsn, approve)
        saved = trial_receipt(self.dsn, hist_plan.trial_id)
        self.assertEqual(saved["reviews"][key]["previous_prompt_version"], "specialist-v1")
        self.assertEqual(saved["reviews"][key]["candidate_prompt_version"], "specialist-v2")

