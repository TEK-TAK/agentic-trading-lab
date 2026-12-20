"""Verify Optuna, River, and SHAP benchmarks in the isolated research-diagnostics build, and clean exclusion from worker."""

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

from agentic_trading_lab.diagnostics_benchmark import (
    _require_diagnostics_packages,
    run_diagnostics_benchmark,
)
from agentic_trading_lab.walk_forward import TrialPlan

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"
HAS_DIAGNOSTICS_EXTRAS = all(
    importlib.util.find_spec(pkg) is not None for pkg in ("optuna", "river", "shap")
)


class DiagnosticsIsolationTests(unittest.TestCase):
    def test_missing_extras_fail_closed_with_isolated_target_guidance(self):
        with patch.dict("sys.modules", {"optuna": None}):
            with self.assertRaisesRegex(RuntimeError, "isolated research-diagnostics"):
                _require_diagnostics_packages()


@unittest.skipUnless(HAS_DIAGNOSTICS_EXTRAS, "Run inside agentic-trading-lab-diagnostics image.")
class DiagnosticsBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        self.plan = TrialPlan.model_validate_json((EXAMPLES / "evaluation-plan.json").read_bytes())

    def test_optuna_river_and_shap_benchmark_against_simple_baselines_without_leakage(self):
        report = run_diagnostics_benchmark(self.plan)
        self.assertEqual(report.version, "diagnostics-benchmark.v1")
        self.assertEqual(report.data_class, "fictional")
        self.assertEqual(report.verdict, "engineering only")
        self.assertTrue(report.default_worker_excluded)

        # 1. Optuna vs Fixed Grid
        ps = report.parameter_search
        self.assertEqual(ps.grid_trials, 9)
        self.assertEqual(ps.optuna_trials, 9)
        self.assertTrue(ps.leakage_check_passed)
        self.assertEqual(ps.decision, "defer_prefer_simple_baseline")
        self.assertGreater(ps.grid_wall_ms, 0.0)
        self.assertGreater(ps.optuna_wall_ms, 0.0)

        # 2. River ADWIN / PageHinkley vs Simple Rolling Thresholds
        dd = report.drift_detection
        self.assertEqual(dd.stream_length, 80)
        self.assertEqual(dd.shift_index, 40)
        self.assertTrue(dd.determinism_verified)
        self.assertTrue(dd.leakage_check_passed)
        self.assertIsNotNone(dd.simple_detection_delay)
        self.assertEqual(dd.decision, "defer_prefer_simple_baseline")

        # 3. SHAP TreeExplainer vs Feature Removal Ablation
        fa = report.feature_attribution
        self.assertEqual(len(fa.feature_names), 4)
        self.assertTrue(fa.leakage_check_passed)
        self.assertLess(fa.shap_additivity_max_error, 1e-6)
        self.assertEqual(fa.shap_repeat_max_diff, 0.0)
        self.assertGreaterEqual(fa.top_2_overlap_count, 1)
        self.assertEqual(fa.decision, "retain_in_isolated_diagnostics_only")


if __name__ == "__main__":
    unittest.main()
