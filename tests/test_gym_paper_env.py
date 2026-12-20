"""Verify Gymnasium simulator wrapper: reset reproducibility, masks, T+1, missing marks, partial fills, vetoes, and exact net-equity reward."""

from decimal import Decimal
import importlib.util
import unittest
from unittest.mock import patch

import numpy as np

from agentic_trading_lab.gym_paper_env import (
    build_fictional_rl_episode,
    make_paper_trading_env,
)
from agentic_trading_lab.multi_position import INITIAL_CASH

HAS_GYM = importlib.util.find_spec("gymnasium") is not None


@unittest.skipUnless(HAS_GYM, "Run inside agentic-trading-lab-training image.")
class GymPaperEnvTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))

    def test_passes_gymnasium_env_checker_and_reset_is_reproducible(self):
        from gymnasium.utils.env_checker import check_env

        env = make_paper_trading_env()
        check_env(env.unwrapped, skip_render_check=True)

        obs_a, info_a = env.reset(seed=19)
        traj_a = []
        for act in (2, 2, 1, 4, 2, 0):
            o, r, term, trunc, inf = env.step(act)
            traj_a.append((o.tolist(), round(r, 10), term, trunc, inf["cash"], inf["equity"], inf["vetoes"]))

        obs_b, info_b = env.reset(seed=19)
        traj_b = []
        for act in (2, 2, 1, 4, 2, 0):
            o, r, term, trunc, inf = env.step(act)
            traj_b.append((o.tolist(), round(r, 10), term, trunc, inf["cash"], inf["equity"], inf["vetoes"]))

        self.assertTrue(np.array_equal(obs_a, obs_b))
        self.assertEqual(info_a["cash"], info_b["cash"])
        self.assertEqual(traj_a, traj_b)

    def test_enforces_action_masks_issuer_cap_veto_t1_unsettled_veto_partial_fills_and_missing_marks(self):
        ep = build_fictional_rl_episode(num_sessions=8, variant=0)
        env = make_paper_trading_env((ep,), drawdown_penalty_weight=0.0, concentration_penalty_weight=0.0)
        env.reset(seed=0)

        # Step 0: Buy full INR 10,000 of Baywing (B) -> verify exact net-equity reward WITHOUT double-counting charges/slippage!
        _, r0, _, _, info0 = env.step(2)
        self.assertEqual(len(info0["fills"]), 1)
        eq0 = Decimal(info0["equity"])
        # With penalty weights = 0.0, reward MUST equal exact (equity_after - INITIAL_CASH) / INITIAL_CASH!
        expected_r0 = float((eq0 - INITIAL_CASH) / INITIAL_CASH)
        self.assertAlmostEqual(r0, expected_r0, places=10)
        # Double-counting check: subtracting charges or slippage again would make r0 strictly smaller than expected_r0
        fill0 = info0["fills"][0]
        self.assertGreater(Decimal(fill0["charges"]), Decimal("0"))
        self.assertGreater(Decimal(fill0["slippage"]), Decimal("0"))

        # Step 1: Propose another INR 10,000 of Baywing -> breaches ISSUER_CAP (15,000)!
        # Verify action_mask[2] is False AND stepping with action=2 triggers independent simulator veto preserving cash & shares!
        mask1 = env.action_masks()
        self.assertFalse(mask1[2])
        cash_before_veto = env.balance.cash
        shares_before_veto = env.positions[0].shares
        _, _, _, _, info1 = env.step(2)
        self.assertTrue(any("Issuer cap" in v for v in info1["vetoes"]))
        self.assertEqual(env.balance.cash, cash_before_veto)
        self.assertEqual(env.positions[0].shares, shares_before_veto)

        # Step 2: Capacity is 6 shares on B -> action 1 (INR 5,000 ~ 9 shares) triggers PARTIAL BUY!
        _, _, _, _, info2 = env.step(1)
        self.assertEqual(info2["fills"][0]["action"], "PARTIAL BUY")
        self.assertEqual(info2["fills"][0]["quantity"], 6)

        # Step 3: Reduce half (creates T+1 unsettled sale proceeds)
        _, _, _, _, info3 = env.step(4)
        self.assertGreater(Decimal(info3["unsettled"]), Decimal("0"))

        # Step 4: Mandatory due_exit_codes exits remaining B
        _, _, _, _, info4 = env.step(0)
        self.assertEqual(len(env.positions), 0)

        # Step 5: Buy B (action 1), then at step 5 close B has end_marks['B'] = None -> equity is None,
        # reward_status == 'unresolved_unpriced', reward == 0.0, and next step's action_masks() blocks all buys!
        _, r5, _, _, info5 = env.step(1)
        self.assertIsNone(info5["equity"])
        self.assertEqual(info5["reward_status"], "unresolved_unpriced")
        self.assertEqual(r5, 0.0)
        mask6 = env.action_masks()
        self.assertTrue(mask6[0])
        self.assertFalse(mask6[1])
        self.assertFalse(mask6[2])
        self.assertFalse(mask6[3])
        self.assertTrue(mask6[4])

        # Dedicated T+1 unsettled funds veto check on a fresh reset:
        # Start with INR 12,000 total cash where INR 9,000 is unsettled from a same-day sale -> INR 10,000 buy MUST be vetoed!
        from agentic_trading_lab.multi_position import Balance as MultiBalance, Risk as MultiRisk
        env.reset(seed=0)
        env.balance = MultiBalance(cash=Decimal("12000.00"), unsettled=Decimal("9000.00"), fees=Decimal("0.00"))
        env.risk = MultiRisk(Decimal("12000.00"), Decimal("12000.00"), Decimal("0.00"), Decimal("0.00"))
        self.assertFalse(env.action_masks()[2])
        _, _, _, _, info_t1 = env.step(2, settle_prior_t1=False)
        self.assertIn("insufficient_settled_cash_or_t1_unsettled", info_t1["vetoes"])
        self.assertEqual(env.balance.cash, Decimal("12000.00"))


if __name__ == "__main__":
    unittest.main()
