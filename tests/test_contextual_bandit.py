"""Verify disposable contextual bandit over fixed research choices, delayed feedback, and unresolved non-updates."""

from datetime import timedelta
import importlib.util
import unittest
from unittest.mock import patch

import numpy as np

from agentic_trading_lab.contextual_bandit import (
    ALLOWED_BANDIT_ARMS,
    BanditSessionInput,
    SeededLinUCB,
    build_fictional_bandit_episode,
    run_contextual_bandit_benchmark,
    simulate_disposable_policy,
    validate_bandit_episode_parity,
)
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import ValidationError

HAS_TRAINING_EXTRAS = all(
    importlib.util.find_spec(pkg) is not None for pkg in ("torch", "gymnasium", "stable_baselines3")
)


class ContextualBanditUnitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_rejects_unapproved_arms_and_unresolved_outcomes_never_update_parameters(self):
        with self.assertRaises(ValidationError):
            SeededLinUCB(arms=("leverage_2x",))  # type: ignore[arg-type]

        bandit = SeededLinUCB(seed=11)
        before = bandit.snapshot_parameters()
        cutoff = session_cutoff_ist("2026-12-18", "09:00")

        # 1. Missing mark / unresolved outcome (reward=None) -> False, matrices unchanged
        self.assertFalse(bandit.update_settled(
            arm="standard_research_single",
            context=(1.0, 0.5, 1.0, 1.0, 1.0),
            reward=None,
            ready_at=cutoff - timedelta(hours=2),
            decision_cutoff=cutoff,
        ))
        # 2. Delayed outcome arriving AT or AFTER 09:00 cutoff (e.g. 09:16 opening) -> False, matrices unchanged
        self.assertFalse(bandit.update_settled(
            arm="standard_research_single",
            context=(1.0, 0.5, 1.0, 1.0, 1.0),
            reward=0.05,
            ready_at=session_cutoff_ist("2026-12-18", "09:16"),
            decision_cutoff=cutoff,
        ))
        after_blocked = bandit.snapshot_parameters()
        for arm in ALLOWED_BANDIT_ARMS:
            self.assertTrue(np.array_equal(before[arm][0], after_blocked[arm][0]))
            self.assertTrue(np.array_equal(before[arm][1], after_blocked[arm][1]))
        self.assertEqual((bandit.updates_applied, bandit.unresolved_skipped), (0, 2))

        # 3. Strictly settled outcome (< next day 09:00 cutoff) updates ONLY the chosen arm
        next_cutoff = session_cutoff_ist("2026-12-21", "09:00")
        self.assertTrue(bandit.update_settled(
            arm="standard_research_single",
            context=(1.0, 0.5, 1.0, 1.0, 1.0),
            reward=0.02,
            ready_at=session_cutoff_ist("2026-12-18", "09:16"),
            decision_cutoff=next_cutoff,
        ))
        after_valid = bandit.snapshot_parameters()
        self.assertFalse(np.array_equal(before["standard_research_single"][0], after_valid["standard_research_single"][0]))
        self.assertTrue(np.array_equal(before["hold_or_defensive_cash"][0], after_valid["hold_or_defensive_cash"][0]))

    def test_matched_seeds_reproduce_identical_disposable_trajectories_and_single_instant_price_parity(self):
        ep = build_fictional_bandit_episode()
        validate_bandit_episode_parity(ep)
        run_a, _ = simulate_disposable_policy(ep, policy_kind="bandit", seed=42)
        run_b, _ = simulate_disposable_policy(ep, policy_kind="bandit", seed=42)
        hold_cash, _ = simulate_disposable_policy(ep, policy_kind="fixed", fixed_arm="hold_or_defensive_cash", seed=42)
        self.assertEqual(run_a, run_b)
        self.assertGreater(run_a.unresolved_outcomes, 0)
        self.assertEqual(hold_cash.policy_name, "fixed_hold_or_defensive_cash")

        # Divergent next_open_marks vs next session's 09:16 open_quotes MUST fail parity validation!
        from decimal import Decimal
        mismatched = (
            BanditSessionInput(
                **{**ep[0].__dict__, "next_open_marks": {"B": Decimal("777.00"), "D": Decimal("333.00")}},
            ),
            ep[1],
        )
        with self.assertRaises(ValidationError):
            simulate_disposable_policy(mismatched, policy_kind="bandit", seed=42)


@unittest.skipUnless(HAS_TRAINING_EXTRAS, "Run inside agentic-trading-lab-training image.")
class ContextualBanditHarnessTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_bandit_benchmark_against_fixed_selectors_in_isolated_harness(self):
        report = run_contextual_bandit_benchmark(seeds=(0, 1, 2))
        self.assertEqual(report.version, "contextual-bandit-card.v1")
        self.assertEqual(report.verdict, "engineering only")
        self.assertTrue(report.delayed_observation_verified)
        self.assertTrue(report.unresolved_non_update_verified)
        self.assertEqual(len(report.bandit_runs), 3)
        self.assertFalse(report.promoted)
        self.assertFalse(report.active_policy_changed)
        self.assertEqual(report.operational_book_writes, 0)


if __name__ == "__main__":
    unittest.main()
