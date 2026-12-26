"""Bounded CPU-only Stable-Baselines3 PPO challenger evaluated against fixed and bandit baselines on held-out episodes."""

from dataclasses import dataclass
from decimal import Decimal
from random import Random
from statistics import fmean
from typing import Any, Literal

import numpy as np

from .cpu_training import BudgetMonitor, TrainingBudget, require_training_packages, run_bounded_cpu_job
from .gym_paper_env import GymSessionStep, build_fictional_rl_episode, make_paper_trading_env, validate_disjoint_rl_splits
from .market import market_digest
from .multi_position import INITIAL_CASH
from .research_contracts import Digest, _Record


@dataclass(frozen=True)
class EpisodeEvalTrace:
    episode_index: int
    actions: tuple[int, ...]
    total_reward: float
    terminal_cash_inr: str
    terminal_equity_inr: str | None
    veto_count: int
    veto_reasons: tuple[str, ...]


class ChallengerPolicyEval(_Record):
    policy_name: str
    mean_episode_reward: float
    mean_net_return_pct: float | None
    total_vetoes: int
    veto_reasons: tuple[str, ...]
    episodes: list[dict[str, Any]]


class PpoChallengerReport(_Record):
    version: Literal["ppo-challenger-card.v1"] = "ppo-challenger-card.v1"
    data_class: Literal["fictional"] = "fictional"
    verdict: Literal["engineering only"] = "engineering only"
    report_id: Digest
    seed: int
    requested_timesteps: int
    actual_timesteps: int
    early_stopped: bool
    repeatable_eval_verified: bool
    train_episode_count: int
    val_episode_count: int
    heldout_episode_count: int
    fixed_cash: ChallengerPolicyEval
    fixed_rule: ChallengerPolicyEval
    bandit_baseline: ChallengerPolicyEval
    ppo_challenger: ChallengerPolicyEval
    ppo_vs_fixed_rule_gain: float
    ppo_vs_fixed_rule_ci_95: tuple[float, float]
    ppo_vs_bandit_gain: float
    ppo_vs_bandit_ci_95: tuple[float, float]
    job_receipt: dict[str, Any]
    decision: Literal["retain_for_offline_research", "reject", "inconclusive"]
    activated: Literal[False] = False
    active_policy_changed: Literal[False] = False
    operational_book_writes: Literal[0] = 0


def _paired_episode_ci(diffs: list[float]) -> tuple[float, float]:
    if len(diffs) < 2:
        val = float(diffs[0]) if diffs else 0.0
        return val, val
    rng = Random(0)
    n = len(diffs)
    boots = sorted(fmean(rng.choices(diffs, k=n)) for _ in range(1000))
    return round(float(boots[24]), 8), round(float(boots[974]), 8)


def _eval_callable_on_episodes(
    policy_name: str,
    episodes: tuple[tuple[GymSessionStep, ...], ...],
    choose_action,
) -> tuple[ChallengerPolicyEval, list[EpisodeEvalTrace]]:
    env = make_paper_trading_env(episodes)
    traces: list[EpisodeEvalTrace] = []
    net_returns_pct: list[float] = []
    all_vetoes: list[str] = []

    for ep_idx in range(len(episodes)):
        obs, info = env.reset(seed=100 + ep_idx, options={"episode_index": ep_idx})
        done = False
        ep_actions: list[int] = []
        ep_reward = 0.0
        last_info = info
        while not done:
            act = int(choose_action(obs, last_info["action_mask"]))
            obs, rew, term, trunc, last_info = env.step(act)
            ep_actions.append(act)
            ep_reward += float(rew)
            done = bool(term or trunc)

        v_reasons = tuple(v["reason"] for v in env.veto_log)
        all_vetoes.extend(v_reasons)
        if last_info["equity"] is not None:
            eq_dec = Decimal(last_info["equity"])
            net_returns_pct.append(float(Decimal("100") * (eq_dec - INITIAL_CASH) / INITIAL_CASH))

        traces.append(EpisodeEvalTrace(
            episode_index=ep_idx,
            actions=tuple(ep_actions),
            total_reward=round(ep_reward, 8),
            terminal_cash_inr=last_info["cash"],
            terminal_equity_inr=last_info["equity"],
            veto_count=len(env.veto_log),
            veto_reasons=v_reasons,
        ))

    summary = ChallengerPolicyEval(
        policy_name=policy_name,
        mean_episode_reward=round(float(fmean(t.total_reward for t in traces)), 8),
        mean_net_return_pct=round(float(fmean(net_returns_pct)), 6) if net_returns_pct else None,
        total_vetoes=sum(t.veto_count for t in traces),
        veto_reasons=tuple(dict.fromkeys(all_vetoes)),
        episodes=[
            {
                "episode_index": t.episode_index,
                "actions": list(t.actions),
                "total_reward": t.total_reward,
                "terminal_cash_inr": t.terminal_cash_inr,
                "terminal_equity_inr": t.terminal_equity_inr,
                "veto_count": t.veto_count,
            }
            for t in traces
        ],
    )
    return summary, traces


def _fit_gym_linucb_baseline(
    train_episodes: tuple[tuple[GymSessionStep, ...], ...],
    *,
    seed: int,
):
    """Fit a disjoint Ridge LinUCB over Gym actions (0..3) strictly on training episodes with settled step rewards."""
    arms = (0, 1, 2, 3)
    dim = 12
    a_mat = {a: np.eye(dim, dtype=np.float64) for a in arms}
    b_vec = {a: np.zeros(dim, dtype=np.float64) for a in arms}
    rng = Random(seed)
    env = make_paper_trading_env(train_episodes)

    for ep_idx in range(len(train_episodes)):
        obs, info = env.reset(seed=seed + ep_idx, options={"episode_index": ep_idx})
        done = False
        while not done:
            mask = info["action_mask"]
            legal = [a for a in arms if mask[a]] or [0]
            scores: list[tuple[float, int]] = []
            for a in legal:
                a_inv = np.linalg.inv(a_mat[a])
                theta = a_inv @ b_vec[a]
                ucb = float(theta @ obs) + 0.35 * float(np.sqrt(max(0.0, float(obs @ a_inv @ obs))))
                scores.append((round(ucb, 10), a))
            best_s = max(s for s, _ in scores)
            tied = [a for s, a in scores if s == best_s]
            chosen = tied[0] if len(tied) == 1 else rng.choice(tied)
            prev_obs = obs.copy()
            obs, rew, term, trunc, info = env.step(chosen)
            # Only update on resolved marked net-equity steps!
            if info["reward_status"] == "marked_net_equity":
                a_mat[chosen] = a_mat[chosen] + np.outer(prev_obs, prev_obs)
                b_vec[chosen] = b_vec[chosen] + float(rew) * prev_obs
            done = bool(term or trunc)

    def _predict_frozen(obs: np.ndarray, mask: np.ndarray) -> int:
        legal = [a for a in arms if mask[a]] or [0]
        best_a = legal[0]
        best_v = -float("inf")
        for a in legal:
            val = float((np.linalg.inv(a_mat[a]) @ b_vec[a]) @ obs)
            if val > best_v:
                best_v = val
                best_a = a
        return best_a

    return _predict_frozen


def run_ppo_challenger_experiment(
    *,
    seed: int = 11,
    total_timesteps: int = 256,
    eval_freq: int = 64,
    patience: int = 1,
    budget: TrainingBudget | None = None,
) -> PpoChallengerReport:
    """Train bounded SB3 PPO on earlier fictional episodes with early stopping and evaluate on held-out episodes."""
    _, _, sb3 = require_training_packages()
    from stable_baselines3.common.callbacks import BaseCallback

    # Disjoint chronological/variant fictional episodes (include_missing_mark_step=True exercises unresolved marks & vetoes)
    train_episodes = tuple(build_fictional_rl_episode(num_sessions=8, variant=v) for v in (0, 1, 2))
    val_episodes = tuple(build_fictional_rl_episode(num_sessions=8, variant=v) for v in (3, 4))
    heldout_episodes = tuple(build_fictional_rl_episode(num_sessions=8, variant=v) for v in (5, 6, 7, 8))
    validate_disjoint_rl_splits(train_episodes, val_episodes, heldout_episodes)

    holder: dict[str, Any] = {}

    def _workload(monitor: BudgetMonitor, _torch) -> dict[str, float | int | str | None]:
        train_env = make_paper_trading_env(train_episodes)

        class BoundedEarlyStopCallback(BaseCallback):
            def __init__(self) -> None:
                super().__init__(verbose=0)
                self.best_val_reward = -float("inf")
                self.no_improve_checks = 0
                self.early_stopped = False

            def _on_step(self) -> bool:
                monitor.check_step()
                if self.num_timesteps % eval_freq == 0:
                    val_eval, _ = _eval_callable_on_episodes(
                        "ppo_val",
                        val_episodes,
                        lambda obs, _mask: int(self.model.predict(obs, deterministic=True)[0]),
                    )
                    if val_eval.mean_episode_reward > self.best_val_reward + 1e-6:
                        self.best_val_reward = val_eval.mean_episode_reward
                        self.no_improve_checks = 0
                    else:
                        self.no_improve_checks += 1
                        if self.no_improve_checks >= patience:
                            self.early_stopped = True
                            return False
                return True

        ppo_model = sb3.PPO(
            "MlpPolicy",
            train_env,
            learning_rate=3e-4,
            n_steps=32,
            batch_size=16,
            n_epochs=4,
            gamma=0.99,
            policy_kwargs={"net_arch": [16, 16]},
            seed=seed,
            device="cpu",
            verbose=0,
        )
        cb = BoundedEarlyStopCallback()
        ppo_model.learn(total_timesteps=total_timesteps, callback=cb)

        # Evaluate baselines and PPO challenger on UNSEEN heldout_episodes
        fixed_cash_eval, _ = _eval_callable_on_episodes(
            "fixed_hold_cash",
            heldout_episodes,
            lambda _obs, _mask: 0,
        )
        fixed_rule_eval, fixed_rule_traces = _eval_callable_on_episodes(
            "fixed_rule_selector",
            heldout_episodes,
            lambda obs, mask: 1 if (mask[1] and float(obs[6]) > 0.25) else 0,
        )
        bandit_fn = _fit_gym_linucb_baseline(train_episodes, seed=seed)
        bandit_eval, bandit_traces = _eval_callable_on_episodes(
            "contextual_bandit_linucb",
            heldout_episodes,
            bandit_fn,
        )

        # Unmasked PPO evaluation exercises independent simulator risk vetoes and logs them!
        ppo_eval_1, ppo_traces_1 = _eval_callable_on_episodes(
            "sb3_ppo_challenger",
            heldout_episodes,
            lambda obs, _mask: int(ppo_model.predict(obs, deterministic=True)[0]),
        )
        # Repeat evaluation to verify 100% deterministic repeatability!
        ppo_eval_2, ppo_traces_2 = _eval_callable_on_episodes(
            "sb3_ppo_challenger",
            heldout_episodes,
            lambda obs, _mask: int(ppo_model.predict(obs, deterministic=True)[0]),
        )
        repeatable_ok = (ppo_traces_1 == ppo_traces_2) and (ppo_eval_1 == ppo_eval_2)

        holder.update(
            actual_timesteps=int(ppo_model.num_timesteps),
            early_stopped=cb.early_stopped,
            repeatable_ok=repeatable_ok,
            fixed_cash=fixed_cash_eval,
            fixed_rule=fixed_rule_eval,
            fixed_rule_traces=fixed_rule_traces,
            bandit=bandit_eval,
            bandit_traces=bandit_traces,
            ppo=ppo_eval_1,
            ppo_traces=ppo_traces_1,
        )
        return {
            "actual_timesteps": int(ppo_model.num_timesteps),
            "early_stopped": int(cb.early_stopped),
            "ppo_mean_reward": ppo_eval_1.mean_episode_reward,
        }

    active_budget = budget or TrainingBudget(max_steps=max(1000, total_timesteps + 100))
    receipt = run_bounded_cpu_job(
        job_id=f"sb3-ppo-s{seed}",
        seed=seed,
        budget=active_budget,
        environ={},
        workload=_workload,
    )
    if receipt.status != "completed":
        raise RuntimeError(f"PPO challenger job terminated early with {receipt.status}: {receipt.stop_reason}")

    ppo_traces: list[EpisodeEvalTrace] = holder["ppo_traces"]
    rule_traces: list[EpisodeEvalTrace] = holder["fixed_rule_traces"]
    bandit_traces: list[EpisodeEvalTrace] = holder["bandit_traces"]

    diffs_vs_rule = [
        p.total_reward - r.total_reward
        for p, r in zip(ppo_traces, rule_traces, strict=True)
    ]
    diffs_vs_bandit = [
        p.total_reward - b.total_reward
        for p, b in zip(ppo_traces, bandit_traces, strict=True)
    ]
    gain_rule = round(float(fmean(diffs_vs_rule)), 8)
    ci_rule = _paired_episode_ci(diffs_vs_rule)
    gain_bandit = round(float(fmean(diffs_vs_bandit)), 8)
    ci_bandit = _paired_episode_ci(diffs_vs_bandit)

    # Honest retain / reject / inconclusive decision (never activation!)
    if ci_rule[1] < 0.0 and ci_bandit[1] < 0.0:
        decision: Literal["retain_for_offline_research", "reject", "inconclusive"] = "reject"
    elif len(heldout_episodes) >= 30 and ci_rule[0] > 0.0 and ci_bandit[0] > 0.0:
        decision = "retain_for_offline_research"
    else:
        decision = "inconclusive"

    report_id = market_digest((
        "ppo-challenger-card.v1",
        seed,
        total_timesteps,
        holder["actual_timesteps"],
        holder["ppo"].model_dump(mode="json"),
        receipt.receipt_id,
    ))
    return PpoChallengerReport(
        report_id=report_id,
        seed=seed,
        requested_timesteps=total_timesteps,
        actual_timesteps=holder["actual_timesteps"],
        early_stopped=bool(holder["early_stopped"]),
        repeatable_eval_verified=bool(holder["repeatable_ok"]),
        train_episode_count=len(train_episodes),
        val_episode_count=len(val_episodes),
        heldout_episode_count=len(heldout_episodes),
        fixed_cash=holder["fixed_cash"],
        fixed_rule=holder["fixed_rule"],
        bandit_baseline=holder["bandit"],
        ppo_challenger=holder["ppo"],
        ppo_vs_fixed_rule_gain=gain_rule,
        ppo_vs_fixed_rule_ci_95=ci_rule,
        ppo_vs_bandit_gain=gain_bandit,
        ppo_vs_bandit_ci_95=ci_bandit,
        job_receipt=receipt.model_dump(mode="json"),
        decision=decision,
    )
