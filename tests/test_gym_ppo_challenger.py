"""Verify disjoint RL split validation (F4), mandatory-exit-first & missing-mark buy vetoes (F5), and PPO challenger."""

from decimal import Decimal
import importlib.util
import unittest
from unittest.mock import patch

from agentic_trading_lab.gym_paper_env import (
    build_fictional_rl_episode,
    make_paper_trading_env,
    validate_disjoint_rl_splits,
)
from agentic_trading_lab.multi_position import Position
from agentic_trading_lab.ppo_challenger import run_ppo_challenger_experiment
from agentic_trading_lab.simulator import ValidationError

HAS_GYM = importlib.util.find_spec("gymnasium") is not None
HAS_SB3 = all(
    importlib.util.find_spec(pkg) is not None for pkg in ("torch", "gymnasium", "stable_baselines3")
)


class DisjointRlSplitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_variants_are_pairwise_disjoint_in_dates_and_price_paths_and_overlaps_fail(self):
        train = tuple(build_fictional_rl_episode(num_sessions=10, variant=v) for v in (0, 1, 2))
        val = tuple(build_fictional_rl_episode(num_sessions=10, variant=v) for v in (3, 4))
        heldout = tuple(build_fictional_rl_episode(num_sessions=10, variant=v) for v in (5, 6))
        validate_disjoint_rl_splits(train, val, heldout)

        # Overlapping date/path split MUST raise ValidationError
        with self.assertRaises(ValidationError):
            validate_disjoint_rl_splits(train, (train[0],))


@unittest.skipUnless(HAS_GYM, "Run inside agentic-trading-lab-training image.")
class GymMandatoryExitAndMissingMarkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_mandatory_due_exit_executes_full_shares_even_when_partial_action_4_is_chosen(self):
        ep = build_fictional_rl_episode(num_sessions=8, variant=0)
        env = make_paper_trading_env((ep,))
        env.reset(seed=0)
        # Step 0..3: build holding in B so step 4 has due_exit_codes=('B',)
        env.step(1)  # Step 0: buy 9 shares of B
        env.step(0)  # Step 1
        env.step(0)  # Step 2
        env.step(0)  # Step 3
        self.assertEqual(len(env.positions), 1)
        held_shares = env.positions[0].shares
        self.assertGreater(held_shares, 1)

        # Step 4 has due_exit_codes=('B',): choosing action 4 (50% reduction) MUST still exit 100% of shares!
        _, _, _, _, info4 = env.step(4)
        self.assertEqual(len(env.positions), 0)
        self.assertEqual(info4["fills"][0]["quantity"], held_shares)

    def test_missing_holding_mark_blocks_buy_masks_and_vetoes_direct_buy_step(self):
        ep = build_fictional_rl_episode(num_sessions=8, variant=0)
        env = make_paper_trading_env((ep,))
        env.reset(seed=0)
        env.positions = [Position(
            code="B",
            venue="NSE",
            issuer="Baywing",
            sector="Passenger airlines",
            shares=5,
            basis_inr=Decimal("2500.00"),
            mark=None,
            due=0,
        )]
        mask = env.action_masks()
        self.assertFalse(mask[1])
        self.assertFalse(mask[2])
        self.assertFalse(mask[3])

        cash_before = env.balance.cash
        _, _, _, _, info = env.step(1)
        self.assertTrue(any("Missing holding mark" in v for v in info["vetoes"]))
        self.assertEqual(env.balance.cash, cash_before)


@unittest.skipUnless(HAS_SB3, "Run inside agentic-trading-lab-training image.")
class PpoChallengerCombinedTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_ppo_challenger_evaluates_against_hold_cash_and_bandit_without_activating(self):
        report = run_ppo_challenger_experiment(seed=11, total_timesteps=256, eval_freq=64, patience=1)
        self.assertEqual(report.fixed_cash.policy_name, "fixed_hold_cash")
        self.assertEqual(report.bandit_baseline.policy_name, "contextual_bandit_linucb")
        self.assertTrue(report.repeatable_eval_verified)
        self.assertFalse(report.activated)
        self.assertEqual(report.operational_book_writes, 0)


if __name__ == "__main__":
    unittest.main()
