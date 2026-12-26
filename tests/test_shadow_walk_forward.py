"""Verify single-family shadow walk-forward, separate forecast ladder, and single MLflow receipt on retry."""

import asyncio
from dataclasses import replace
from datetime import timedelta
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from mlflow.exceptions import MlflowException
from mlflow.tracking import MlflowClient
import psycopg
from psycopg import sql
from pydantic import ValidationError as PydanticValidationError

from agentic_trading_lab.evaluation import evaluate_trial
from agentic_trading_lab.exposure_graph import RelationshipPack
from agentic_trading_lab.fictional_market import market_day, opening_observations, review_times
from agentic_trading_lab.fundamental_features import FundamentalMacroPack
from agentic_trading_lab.market import finalize_market, review_decision, screen_market
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import research_run
from agentic_trading_lab.market_snapshot import FictionalMarket
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError
from agentic_trading_lab.skill_scores import compare_forecast_models
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab import tracking_exports
from agentic_trading_lab.tracking_exports import reconcile_export, reconcile_trial_export
from agentic_trading_lab.trial_store import inspect_trial, register_trial, save_result
from agentic_trading_lab.walk_forward import (
    SHADOW_FEATURE_FAMILIES,
    TrialPlan,
    shadow_features_at_cutoff,
    training_sample,
    walk_forward,
)

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "fixtures" / "research-to-paper"


def _base_plan() -> TrialPlan:
    return TrialPlan.model_validate_json((EXAMPLES / "evaluation-plan.json").read_bytes())


class ShadowWalkForwardUnitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        self.plan = _base_plan()
        self.fundamentals = FundamentalMacroPack.model_validate_json(
            (EXAMPLES / "fundamentals-macro-v1.json").read_bytes()
        )
        self.relationships = RelationshipPack.model_validate_json(
            (EXAMPLES / "exposure-relationships-v1.json").read_bytes()
        )
        self.screens = {d: screen_market(market_day(d.isoformat())) for d in self.plan.test_sessions}

    def test_exposure_graph_uses_only_membership_known_before_cutoff(self):
        screen = self.screens[self.plan.test_sessions[0]]  # 2026-12-17
        histories = {
            item.candidate.security.code: item.candidate.history
            for item in (*screen.ranked, *screen.excluded)
        }
        edges = {r.event_id: r for r in self.relationships.relationships}
        histories["G"] = tuple(replace(move, series="G") for move in histories["A"])

        def sensitivities(code, *relationships):
            features = dict(shadow_features_at_cutoff(
                "exposure_graph_v1", code=code, moves=histories[code],
                universe_moves=histories, market_moves=(), cutoff=screen.cutoff,
                relationships=self.relationships.model_copy(update={"relationships": relationships}),
            ))
            return features["direct_oil_sensitivity"], features["direct_fx_sensitivity"]

        factors = edges["rel-oil-airlines-1"], edges["rel-fx-airlines-1"]
        member = edges["rel-airlines-a"]
        oil, fx = sensitivities("A", *factors, member)
        self.assertAlmostEqual(oil, -0.80 * 0.90)
        self.assertAlmostEqual(fx, -0.75 * 0.90)
        self.assertEqual(sensitivities("G", edges["rel-oil-g-direct"]), (0.80, 0.0))
        self.assertEqual(sensitivities("A", *factors), (0.0, 0.0))
        late = member.model_copy(update={"available_from": screen.cutoff})
        self.assertEqual(sensitivities("A", *factors, late), (0.0, 0.0))

    def test_enforces_at_most_one_shadow_feature_family_and_preserves_base_digest(self):
        raw_bytes = (EXAMPLES / "evaluation-plan.json").read_bytes()
        self.assertEqual(TrialPlan.model_validate_json(raw_bytes).digest(), self.plan.digest())
        raw = self.plan.model_dump(mode="json")
        import json as _json
        for multi in (
            {**raw, "shadow_feature_families": ["market_breadth_v1", "exposure_graph_v1"]},
            {**raw, "shadow_feature_family": "market_breadth_v1,exposure_graph_v1"},
            {**raw, "shadow_feature_family": ["market_breadth_v1"]},
        ):
            with self.assertRaises(PydanticValidationError):
                TrialPlan.model_validate_json(_json.dumps(multi))

        single = TrialPlan.model_validate_json(_json.dumps({**raw, "shadow_feature_family": "exposure_graph_v1"}))
        self.assertEqual(single.shadow_feature_family, "exposure_graph_v1")
        self.assertNotEqual(single.digest(), self.plan.digest())

    def test_each_shadow_family_respects_settled_labels_date_grouping_and_overlap_purging(self):
        for family in SHADOW_FEATURE_FAMILIES:
            with self.subTest(family=family):
                plan = self.plan.model_copy(update={
                    "trial_id": f"shadow-{family}",
                    "shadow_feature_family": family,
                })
                rows = training_sample(
                    plan,
                    fundamentals_pack=self.fundamentals,
                    relationships=self.relationships,
                )
                self.assertTrue(all(len(r.shadow_features) >= 2 for r in rows))
                folds = walk_forward(
                    plan, rows, self.screens,
                    fundamentals_pack=self.fundamentals,
                    relationships=self.relationships,
                )
                first_fit = folds[0]["fit"]
                self.assertEqual(first_fit["shadow_feature_family"], family)
                self.assertEqual(first_fit["random_seed"], 0)
                self.assertIn("scikit_learn", first_fit["dependency_versions"])
                self.assertEqual(len(first_fit["feature_hash"]), 64)

                # Perturbing future labels and post-cutoff disclosures cannot alter fold 0
                test_day = plan.test_sessions[0]
                cutoff_0 = self.screens[test_day].cutoff
                perturbed_rows = [
                    replace(
                        r,
                        rose=not r.rose,
                        shadow_features=tuple((k, v + 999.0) for k, v in r.shadow_features),
                    )
                    if r.target_end >= test_day else r
                    for r in rows
                ]
                late_fund = self.fundamentals.fundamentals[0].model_copy(update={
                    "event_id": "late-f-leak",
                    "published_at": cutoff_0,
                    "received_at": cutoff_0,
                    "available_from": cutoff_0,
                })
                late_pack = self.fundamentals.model_copy(update={
                    "fundamentals": (*self.fundamentals.fundamentals, late_fund),
                })
                replay = walk_forward(
                    plan, perturbed_rows[::-1], self.screens,
                    fundamentals_pack=late_pack,
                    relationships=self.relationships,
                )
                self.assertEqual(folds[0], replay[0])

                # One unresolved/late label on an earlier date purges the ENTIRE date group
                target_row = rows[0]
                contaminated = [replace(target_row, known_at=cutoff_0), *rows[1:]]
                purged_fold = walk_forward(
                    plan, contaminated, self.screens,
                    fundamentals_pack=self.fundamentals,
                    relationships=self.relationships,
                )[0]
                self.assertIn(target_row.session.isoformat(), purged_fold["purged_dates"])
                self.assertNotIn(target_row.session.isoformat(), purged_fold["fit_dates"])
                self.assertNotIn(target_row.session.isoformat(), purged_fold["calibration_dates"])

    def test_compares_frequency_logistic_and_lightgbm_forecasts_separately_from_book_returns(self):
        reviews = []
        for day, screen in self.screens.items():
            decision = finalize_market(screen)
            when = review_times(market_day(day.isoformat()))["next"]
            reviews.append((decision, review_decision(decision, opening_observations(), when)))

        ladder = compare_forecast_models(
            self.plan,
            self.screens,
            reviews,
            as_of=session_cutoff_ist("2026-12-22", "09:17"),
            shadow_feature_family="fundamental_exposure_v1",
            fundamentals_pack=self.fundamentals,
            relationships=self.relationships,
        )
        self.assertFalse(ladder["book_fills_used"])
        self.assertEqual(ladder["shadow_feature_family"], "fundamental_exposure_v1")
        self.assertEqual(
            set(ladder["models"]),
            {"fictional-frequency-20-v1", "scaled-logistic-sigmoid-v1", "lightgbm-sigmoid-v1"},
        )
        for model_name, metrics in ladder["models"].items():
            self.assertEqual(metrics["paired"], 7, model_name)
            self.assertGreater(metrics["skipped_scored"], 0, model_name)
            self.assertIsNotNone(metrics["brier"], model_name)
            # 7 < 30 minimum_pairs -> inconclusive, engineering only
            self.assertEqual(metrics["judgement"], "inconclusive", model_name)
            self.assertEqual(metrics["verdict"], "engineering only", model_name)

    def test_strategy_spec_declines_high_prob_negative_net_preserves_abstention_and_attributes_inputs(self):
        from decimal import Decimal
        from agentic_trading_lab.market import StrategySpec, compare_strategy_specs, evaluate_strategy_on_screen
        from agentic_trading_lab.walk_forward import leave_one_input_out_attribution

        screen = self.screens[self.plan.test_sessions[0]]
        inc_spec = StrategySpec(
            strategy_id="baseline-long",
            version="v1",
            min_probability=Decimal("0.55"),
            min_expected_net_inr=Decimal("15"),
            cost_multiplier=Decimal("1.0"),
        )
        high_cost_spec = StrategySpec(
            strategy_id="high-cost-guard",
            version="v2",
            min_probability=Decimal("0.55"),
            min_expected_net_inr=Decimal("15"),
            cost_multiplier=Decimal("80.0"),
        )
        high_probs = {r.candidate.security.code: Decimal("0.80") for r in screen.ranked}
        declined = evaluate_strategy_on_screen(screen, high_cost_spec, probability_overrides=high_probs)
        self.assertIsNone(declined.selected)
        self.assertEqual(declined.action, "NO TRADE")
        for r in declined.ranked:
            self.assertEqual(r.action, "SKIP")
            self.assertLess(r.forecast.expected_net_inr, Decimal(0))
            self.assertTrue(any("Expected net INR" in reason for reason in r.reasons))

        comp = compare_strategy_specs(
            screen,
            inc_spec,
            high_cost_spec,
            incumbent_probabilities=high_probs,
            challenger_probabilities=high_probs,
        )
        self.assertFalse(comp["incumbent_abstained"])
        self.assertTrue(comp["challenger_abstained"])
        self.assertTrue(comp["selection_changed"])

        plan = self.plan.model_copy(update={
            "trial_id": "loo-attr-01",
            "shadow_feature_family": "exposure_graph_v1",
        })
        attr1 = leave_one_input_out_attribution(
            plan, fundamentals_pack=self.fundamentals, relationships=self.relationships,
        )
        attr2 = leave_one_input_out_attribution(
            plan, fundamentals_pack=self.fundamentals, relationships=self.relationships,
        )
        self.assertEqual(attr1, attr2)
        self.assertGreaterEqual(len(attr1["inputs"]), 5)
        self.assertTrue(any(item["mean_abs_probability_delta"] > 0 for item in attr1["inputs"]))


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class ShadowTrialStoreAndMlflowTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        database = f"shadow_wf_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
            ).fetchone(), ("r2p-migration-test", "", True))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{socket} dbname={database}"
        migrate_research_database(self.dsn)
        self.plan = _base_plan().model_copy(update={
            "trial_id": "shadow-exp-graph-01",
            "candidate": "lightgbm-sigmoid-v1",
            "shadow_feature_family": "exposure_graph_v1",
        })
        self.relationships = RelationshipPack.model_validate_json(
            (EXAMPLES / "exposure-relationships-v1.json").read_bytes()
        )

    def test_no_holdout_tuning_no_refit_inspection_and_single_mlflow_receipt_on_retry(self):
        plan_hash = register_trial(self.dsn, self.plan)
        self.assertEqual(register_trial(self.dsn, self.plan), plan_hash)

        # Attempting holdout tuning (different shadow family, candidate, or trial_id on reserved test_sessions) fails
        for tuned in (
            self.plan.model_copy(update={"shadow_feature_family": "market_breadth_v1"}),
            self.plan.model_copy(update={"trial_id": "retuned-family", "shadow_feature_family": "regime_anomaly_v1"}),
            self.plan.model_copy(update={"trial_id": "retuned-model", "candidate": "scaled-logistic-sigmoid-v1"}),
        ):
            with self.assertRaises(IdempotencyConflictError):
                register_trial(self.dsn, tuned)

        # Run both books through the first two sessions so we also get a book pending_export + trial evaluation
        two_day_plan = _base_plan().model_copy(update={
            "trial_id": "shadow-two-day-01",
            "candidate": "lightgbm-sigmoid-v1",
            "shadow_feature_family": "exposure_graph_v1",
            "test_sessions": (session_cutoff_ist("2026-12-21", "09:00").date(),),
        })
        # Use a dedicated DB for the full 2-session end-to-end book + trial + MLflow retry check
        socket = "host=/run/r2p-test connect_timeout=3"
        e2e_db = f"shadow_e2e_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(e2e_db)))
        e2e_dsn = f"{socket} dbname={e2e_db}"
        migrate_research_database(e2e_dsn)

        e2e_plan = self.plan.model_copy(update={"test_sessions": self.plan.test_sessions[:2]})
        register_trial(e2e_dsn, e2e_plan)
        pending_export_pair = None
        for scope in (e2e_plan.incumbent, e2e_plan.challenger):
            for idx, day in enumerate(e2e_plan.test_sessions):
                req = ResearchRunRequest(
                    version=e2e_plan.version, **scope.model_dump(),
                    run_id=f"{scope.experiment_id}-{day.day}",
                    market=e2e_plan.market, session=day.isoformat(),
                    horizon="next_session", batch_id=f"candidate-market-{day.day}",
                    policy_version="fictional-long-only-v1",
                )
                asyncio.run(research_run(req, reader_dsn=e2e_dsn, checkpoint_dsn=e2e_dsn,
                                         port=FictionalMarket(req.session), reader=MockReader()))
                for step_num in (idx * 2, idx * 2 + 1):
                    saved_step = advance_book(e2e_dsn, AdvanceRequest(request=req, generation=0, step=step_num))
                    if saved_step.get("pending_export_id") and pending_export_pair is None:
                        prior_day = e2e_plan.test_sessions[idx - 1]
                        pending_export_pair = (f"{scope.experiment_id}-{prior_day.day}", saved_step["pending_export_id"])

        result = evaluate_trial(e2e_dsn, e2e_plan.trial_id, relationships=self.relationships)
        self.assertEqual(result["shadow_feature_family"], "exposure_graph_v1")
        self.assertEqual(result["verdict"], "engineering only")

        # No-refit inspection: inspect_trial and repeat evaluate_trial never fit LightGBM, LogisticRegression, or walk_forward
        from lightgbm import LGBMClassifier
        from sklearn.linear_model import LogisticRegression
        with patch.object(LGBMClassifier, "fit", side_effect=AssertionError("Refit LightGBM")), \
                patch.object(LogisticRegression, "fit", side_effect=AssertionError("Refit Logistic")), \
                patch("agentic_trading_lab.evaluation.walk_forward", side_effect=AssertionError("Re-ran walk_forward")):
            inspected_plan, inspected_res = inspect_trial(e2e_dsn, e2e_plan.trial_id)
            self.assertEqual(inspected_plan, e2e_plan)
            self.assertEqual(inspected_res, result)
            self.assertEqual(evaluate_trial(e2e_dsn, e2e_plan.trial_id), result)

        # Single MLflow receipt on retry for BOTH trial export and book review export
        with TemporaryDirectory() as ml_dir, patch.dict(os.environ, {"MLFLOW_ALLOW_FILE_STORE": "true", "MLFLOW_ENABLE_TELEMETRY": "false"}):
            client = MlflowClient(tracking_uri=f"file://{Path(ml_dir) / 'mlruns'}")
            real_log_batch = client.log_batch

            def partial_log_batch(run_id, *, metrics=(), params=(), tags=(), synchronous=True):
                real_log_batch(run_id, metrics=list(metrics)[:1], params=list(params)[:1], synchronous=synchronous)
                raise MlflowException("Simulated mid-batch disconnect")

            # 1) Trial MLflow export: partial log_batch -> interrupted receipt save -> clean retry -> repeat retry
            with patch.object(client, "log_batch", side_effect=partial_log_batch), \
                    self.assertRaises(MlflowException):
                reconcile_trial_export(e2e_dsn, e2e_plan.trial_id, client=client)

            with patch.object(tracking_exports, "_save_trial_receipt", side_effect=InterruptedError("Crash before receipt")), \
                    self.assertRaises(InterruptedError):
                reconcile_trial_export(e2e_dsn, e2e_plan.trial_id, client=client)

            first_receipt = reconcile_trial_export(e2e_dsn, e2e_plan.trial_id, client=client)
            second_receipt = reconcile_trial_export(e2e_dsn, e2e_plan.trial_id, client=client)
            self.assertEqual(first_receipt, second_receipt)
            self.assertEqual(first_receipt["status"], "confirmed")

            trial_runs = client.search_runs(["0"], filter_string=f"tags.trial_id = '{e2e_plan.trial_id}'")
            self.assertEqual(len(trial_runs), 1)
            for m_key in trial_runs[0].data.metrics:
                self.assertEqual(len(client.get_metric_history(trial_runs[0].info.run_id, m_key)), 1)

            with psycopg.connect(e2e_dsn) as conn:
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM research_v1.trial_export_receipts").fetchone(),
                    (1,),
                )
                with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState), conn.transaction():
                    conn.execute("DELETE FROM research_v1.trial_export_receipts")

            # 2) Book forecast export: partial log_batch -> clean retry -> repeat retry -> 1 receipt & 1 MLflow run
            self.assertIsNotNone(pending_export_pair)
            orig_run_id, export_id = pending_export_pair
            with patch.object(client, "log_batch", side_effect=partial_log_batch), \
                    self.assertRaises(MlflowException):
                reconcile_export(e2e_dsn, orig_run_id, export_id, client=client)
            exp_1 = reconcile_export(e2e_dsn, orig_run_id, export_id, client=client)
            exp_2 = reconcile_export(e2e_dsn, orig_run_id, export_id, client=client)
            self.assertEqual(exp_1, exp_2)
            book_runs = client.search_runs(["0"], filter_string=f"tags.export_id = '{export_id}'")
            self.assertEqual(len(book_runs), 1)
            with psycopg.connect(e2e_dsn) as conn:
                self.assertEqual(
                    conn.execute("SELECT count(*) FROM research_v1.export_receipts").fetchone(),
                    (1,),
                )


if __name__ == "__main__":
    unittest.main()
