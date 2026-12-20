"""Verify seeded PyTorch GRU sequence challenger vs matched LightGBM baseline in isolated CPU training target."""

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

from agentic_trading_lab.fictional_market import market_day, opening_observations, review_times
from agentic_trading_lab.gru_challenger import run_gru_vs_lightgbm_experiment
from agentic_trading_lab.market import finalize_market, review_decision, screen_market
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.walk_forward import TrialPlan

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"
HAS_TORCH = importlib.util.find_spec("torch") is not None


@unittest.skipUnless(HAS_TORCH, "Run inside agentic-trading-lab-training image.")
class GruChallengerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        self.plan = TrialPlan.model_validate_json((EXAMPLES / "evaluation-plan.json").read_bytes())
        self.screens = {d: screen_market(market_day(d.isoformat())) for d in self.plan.test_sessions}
        self.reviews = []
        for day, screen in self.screens.items():
            decision = finalize_market(screen)
            when = review_times(market_day(day.isoformat()))["next"]
            self.reviews.append((decision, review_decision(decision, opening_observations(), when)))

    def test_seeded_gru_matches_split_boundaries_determinism_memory_reporting_and_no_promotion(self):
        as_of = session_cutoff_ist("2026-12-22", "09:17")
        report = run_gru_vs_lightgbm_experiment(
            self.plan,
            self.screens,
            self.reviews,
            as_of=as_of,
            seed=7,
            hidden_size=8,
            epochs=25,
            determinism_atol=1e-7,
        )
        self.assertEqual(report.version, "gru-challenger-card.v1")
        self.assertEqual(report.verdict, "engineering only")
        self.assertTrue(report.deterministic_within_tolerance)
        self.assertLessEqual(report.observed_rerun_max_abs_diff, 1e-7)
        self.assertTrue(report.leakage_check_passed)

        # Verify exact split boundaries across all 3 walk-forward folds
        self.assertEqual(len(report.folds), 3)
        for fold in report.folds:
            self.assertLess(max(fold["fit_dates"]), min(fold["calibration_dates"]))
            self.assertTrue(set(fold["fit_dates"]).isdisjoint(fold["calibration_dates"]))
            self.assertTrue(fold["purged_dates"])

        # Verify matched sample counts, Brier metrics, and resource reporting
        self.assertEqual(report.paired_count, 7)
        self.assertEqual(report.minimum_pairs, 30)
        self.assertIsNotNone(report.frequency_brier)
        self.assertIsNotNone(report.lightgbm_brier)
        self.assertIsNotNone(report.gru_brier)
        self.assertGreater(report.parameter_count, 0)
        self.assertEqual(report.job_receipt["cpu_threads_configured"], 2)
        self.assertGreater(report.job_receipt["peak_resources"]["process_rss_bytes"], 0)
        self.assertLessEqual(
            report.job_receipt["peak_resources"]["process_rss_bytes"],
            report.job_receipt["budget"]["memory_limit_bytes"],
        )

        # Verify strict governance: zero automatic promotion, zero operational writes
        self.assertFalse(report.promoted)
        self.assertFalse(report.active_policy_changed)
        self.assertEqual(report.operational_book_writes, 0)
        self.assertEqual(report.decision, "inconclusive_retain_lightgbm_incumbent")


if __name__ == "__main__":
    unittest.main()
