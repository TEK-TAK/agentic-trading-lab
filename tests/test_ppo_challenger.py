"""Verify bounded Stable-Baselines3 PPO challenger vs fixed and bandit baselines on held-out episodes."""

import importlib.util
import unittest
from unittest.mock import patch

from agentic_trading_lab.ppo_challenger import run_ppo_challenger_experiment

HAS_SB3 = all(
    importlib.util.find_spec(pkg) is not None for pkg in ("torch", "gymnasium", "stable_baselines3")
)


@unittest.skipUnless(HAS_SB3, "Run inside agentic-trading-lab-training image.")
class PpoChallengerTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_bounded_ppo_verifies_repeatable_eval_veto_logs_early_stop_uncertainty_and_zero_writes(self):
        report = run_ppo_challenger_experiment(
            seed=11,
            total_timesteps=256,
            eval_freq=64,
            patience=1,
        )
        self.assertEqual(report.version, "ppo-challenger-card.v1")
        self.assertEqual(report.verdict, "engineering only")
        self.assertTrue(report.repeatable_eval_verified)
        self.assertTrue(report.early_stopped)
        self.assertLess(report.actual_timesteps, report.requested_timesteps)

        # Verify held-out evaluation across all 4 policies and independent simulator veto logging
        self.assertEqual(report.heldout_episode_count, 4)
        self.assertEqual(len(report.ppo_challenger.episodes), 4)
        self.assertGreaterEqual(report.ppo_challenger.total_vetoes, 1)
        self.assertTrue(len(report.ppo_challenger.veto_reasons) >= 1)

        # Verify paired bootstrap uncertainty intervals and non-activating governance decision
        self.assertEqual(len(report.ppo_vs_fixed_rule_ci_95), 2)
        self.assertLessEqual(report.ppo_vs_fixed_rule_ci_95[0], report.ppo_vs_fixed_rule_ci_95[1])
        self.assertEqual(len(report.ppo_vs_bandit_ci_95), 2)
        self.assertIn(report.decision, ("retain_for_offline_research", "reject", "inconclusive"))
        self.assertFalse(report.activated)
        self.assertFalse(report.active_policy_changed)
        self.assertEqual(report.operational_book_writes, 0)

        # Re-running the entire experiment with the same seed reproduces the identical evaluation
        report_repeat = run_ppo_challenger_experiment(
            seed=11,
            total_timesteps=256,
            eval_freq=64,
            patience=1,
        )
        self.assertEqual(report.ppo_challenger, report_repeat.ppo_challenger)
        self.assertEqual(report.decision, report_repeat.decision)


if __name__ == "__main__":
    unittest.main()
