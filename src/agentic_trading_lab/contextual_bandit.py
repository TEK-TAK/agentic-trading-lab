"""Disposable contextual bandit over fixed research choices with delayed settled feedback only."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from random import Random
from statistics import fmean
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from .cpu_training import BudgetMonitor, TrainingBudget, run_bounded_cpu_job
from .market import market_digest
from .research_contracts import Digest, _Record
from .retrieval import session_cutoff_ist
from .simulator import PAISE, Balance, EntryIntent, Opening, ValidationError, simulate_portfolio_open

BanditArm = Literal[
    "hold_or_defensive_cash",
    "strict_buffer_single",
    "standard_research_single",
    "tight_notional_single",
]

ALLOWED_BANDIT_ARMS: tuple[BanditArm, ...] = (
    "hold_or_defensive_cash",
    "strict_buffer_single",
    "standard_research_single",
    "tight_notional_single",
)

ARM_SPECS: dict[BanditArm, dict[str, int | bool]] = {
    "hold_or_defensive_cash": {"entry_allowed": False, "buffer_inr": 0, "notional_inr": 0},
    "strict_buffer_single": {"entry_allowed": True, "buffer_inr": 220, "notional_inr": 6_000},
    "standard_research_single": {"entry_allowed": True, "buffer_inr": 100, "notional_inr": 6_000},
    "tight_notional_single": {"entry_allowed": True, "buffer_inr": 100, "notional_inr": 3_000},
}

CONTEXT_DIM = 5  # [bias, breadth_share, trend_5_pct, volatility_pct, settled_cash_share]


class BanditDecision(BaseModel):
    """Immutable paper allocation evidence saved with the entry fill."""

    model_config = ConfigDict(frozen=True, allow_inf_nan=False, extra="forbid")
    arm: BanditArm
    context: tuple[float, ...] = Field(min_length=CONTEXT_DIM, max_length=CONTEXT_DIM)


@dataclass(frozen=True)
class BanditSessionInput:
    session: str
    decision_cutoff: datetime
    open_at: datetime
    next_mark_at: datetime
    context: tuple[float, float, float, float, float]
    top_code: str
    top_venue: Literal["NSE", "BSE"]
    expected_net_inr: int
    est_cost_inr: Decimal
    open_quotes: dict[tuple[str, str], Opening]
    next_open_marks: dict[str, Decimal | None]


@dataclass(frozen=True)
class PendingOutcome:
    step_index: int
    session: str
    arm: BanditArm
    context: tuple[float, ...]
    ready_at: datetime
    equity_at_entry: Decimal | None
    shares_after_open: int
    cash_after_open: Decimal
    next_open_mark: Decimal | None
    peak_equity_before: Decimal


class SeededLinUCB:
    """Disjoint Ridge LinUCB over fixed research policy arms; never updates on unresolved outcomes."""

    def __init__(
        self,
        *,
        arms: tuple[BanditArm, ...] = ALLOWED_BANDIT_ARMS,
        alpha: float = 0.5,
        ridge_lambda: float = 1.0,
        seed: int = 0,
    ) -> None:
        if not arms or any(a not in ALLOWED_BANDIT_ARMS for a in arms) or len(set(arms)) != len(arms):
            raise ValidationError("Contextual bandit may only select unique arms from ALLOWED_BANDIT_ARMS.")
        if alpha < 0.0 or ridge_lambda <= 0.0:
            raise ValidationError("Invalid LinUCB exploration alpha or ridge regularization.")
        self.arms = arms
        self.alpha = float(alpha)
        self.rng = Random(seed)
        self._a_mat: dict[BanditArm, np.ndarray] = {
            arm: np.eye(CONTEXT_DIM, dtype=np.float64) * ridge_lambda for arm in arms
        }
        self._b_vec: dict[BanditArm, np.ndarray] = {
            arm: np.zeros(CONTEXT_DIM, dtype=np.float64) for arm in arms
        }
        self.updates_applied = 0
        self.unresolved_skipped = 0

    def snapshot_parameters(self) -> dict[BanditArm, tuple[np.ndarray, np.ndarray]]:
        return {
            arm: (self._a_mat[arm].copy(), self._b_vec[arm].copy())
            for arm in self.arms
        }

    def select_arm(self, context: tuple[float, ...]) -> BanditArm:
        if len(context) != CONTEXT_DIM:
            raise ValidationError(f"Expected {CONTEXT_DIM}-element pre-cutoff context.")
        x = np.asarray(context, dtype=np.float64)
        best_score = -float("inf")
        tied: list[BanditArm] = []
        for arm in self.arms:
            a_inv = np.linalg.inv(self._a_mat[arm])
            theta = a_inv @ self._b_vec[arm]
            mean_est = float(theta @ x)
            unc = float(self.alpha * np.sqrt(max(0.0, float(x @ a_inv @ x))))
            ucb = round(mean_est + unc, 12)
            if ucb > best_score:
                best_score = ucb
                tied = [arm]
            elif ucb == best_score:
                tied.append(arm)
        if len(tied) == 1:
            return tied[0]
        return self.rng.choice(tied)

    def update_settled(
        self,
        *,
        arm: BanditArm,
        context: tuple[float, ...],
        reward: float | None,
        ready_at: datetime,
        decision_cutoff: datetime,
    ) -> bool:
        """Apply a reward update ONLY if the outcome is strictly settled before decision_cutoff and non-null."""
        if arm not in self._a_mat:
            raise ValidationError(f"Unknown bandit arm: {arm}")
        if ready_at >= decision_cutoff or reward is None or not np.isfinite(reward):
            self.unresolved_skipped += 1
            return False
        x = np.asarray(context, dtype=np.float64)
        self._a_mat[arm] = self._a_mat[arm] + np.outer(x, x)
        self._b_vec[arm] = self._b_vec[arm] + float(reward) * x
        self.updates_applied += 1
        return True


class PolicyEpisodeSummary(_Record):
    policy_name: str
    seed: int
    steps: int
    arm_counts: dict[str, int]
    settled_updates: int
    unresolved_outcomes: int
    simulator_vetoes: int
    terminal_cash_inr: Decimal
    terminal_marked_equity_inr: Decimal | None
    total_settled_reward: float


class BanditComparisonReport(_Record):
    version: Literal["contextual-bandit-card.v1"] = "contextual-bandit-card.v1"
    data_class: Literal["fictional"] = "fictional"
    verdict: Literal["engineering only"] = "engineering only"
    report_id: Digest
    allowed_arms: tuple[BanditArm, ...]
    seeds: tuple[int, ...]
    fixed_standard: PolicyEpisodeSummary
    fixed_defensive_cash: PolicyEpisodeSummary
    bandit_runs: tuple[PolicyEpisodeSummary, ...]
    bandit_mean_settled_reward: float
    fixed_standard_settled_reward: float
    delayed_observation_verified: bool
    unresolved_non_update_verified: bool
    job_receipt: dict
    promoted: Literal[False] = False
    active_policy_changed: Literal[False] = False
    operational_book_writes: Literal[0] = 0
    decision: Literal["inconclusive_retain_fixed_selector"] = "inconclusive_retain_fixed_selector"


def build_fictional_bandit_episode() -> tuple[BanditSessionInput, ...]:
    """Construct a deterministic 12-session disposable fictional episode including an unpriced session."""
    rows: list[BanditSessionInput] = []
    start = datetime(2026, 11, 23, tzinfo=session_cutoff_ist("2026-12-17", "09:00").tzinfo)
    day_cursor = start.date()
    valid_days: list[str] = []
    while len(valid_days) < 13:
        if day_cursor.weekday() < 5:
            valid_days.append(day_cursor.isoformat())
        day_cursor += timedelta(days=1)

    b_prices: list[Decimal] = [Decimal("500.00")]
    d_prices: list[Decimal] = [Decimal("250.00")]
    for i in range(12):
        volatile_i = (i % 3 == 1)
        b_prices.append(b_prices[-1] + (Decimal("-8.00") if volatile_i else Decimal("9.00")))
        d_prices.append(d_prices[-1] + (Decimal("-5.00") if volatile_i else Decimal("6.00")))

    unpriced_open_idx = 10  # Session 10 opening is missing -> Session 9 next_open_marks are None!

    for i in range(12):
        d_str = valid_days[i]
        next_d_str = valid_days[i + 1]
        cutoff = session_cutoff_ist(d_str, "09:00")
        open_at = session_cutoff_ist(d_str, "09:16")
        next_mark_at = session_cutoff_ist(next_d_str, "09:16")

        # Alternate calm rising and volatile oil-shock fictional regimes and alternate candidate B / D
        volatile = (i % 3 == 1)
        breadth = 0.35 if volatile else 0.70
        trend5 = -1.4 if volatile else 1.6
        vol5 = 2.1 if volatile else 0.8
        exp_net = 150 if volatile else 260
        top_code = "B" if i % 2 == 0 else "D"
        top_venue: Literal["NSE", "BSE"] = "NSE" if top_code == "B" else "BSE"

        if i == unpriced_open_idx:
            quotes: dict[tuple[str, str], Opening] = {}
        else:
            quotes = {
                ("B", "NSE"): Opening(known_at=open_at, price=b_prices[i], capacity=100),
                ("D", "BSE"): Opening(known_at=open_at, price=d_prices[i], capacity=100),
            }

        if (i + 1) == unpriced_open_idx:
            next_marks: dict[str, Decimal | None] = {"B": None, "D": None}
        else:
            next_marks = {"B": b_prices[i + 1], "D": d_prices[i + 1]}

        rows.append(BanditSessionInput(
            session=d_str,
            decision_cutoff=cutoff,
            open_at=open_at,
            next_mark_at=next_mark_at,
            context=(1.0, breadth, trend5, vol5, 1.0),
            top_code=top_code,
            top_venue=top_venue,
            expected_net_inr=exp_net,
            est_cost_inr=Decimal("9.00"),
            open_quotes=quotes,
            next_open_marks=next_marks,
        ))
    return tuple(rows)


def validate_bandit_episode_parity(episode: tuple[BanditSessionInput, ...]) -> None:
    """Enforce single-instant price truth: step i next_open_marks MUST equal step i+1 open_quotes at the same 09:16 instant."""
    for i in range(len(episode) - 1):
        cur_step = episode[i]
        nxt_step = episode[i + 1]
        if cur_step.next_mark_at != nxt_step.open_at:
            continue
        seen_codes = set(cur_step.next_open_marks) | {code for code, _ in nxt_step.open_quotes}
        for code in sorted(seen_codes):
            nxt_quotes = [q.price for (c, _v), q in nxt_step.open_quotes.items() if c == code]
            expected = nxt_quotes[0] if nxt_quotes else None
            actual = cur_step.next_open_marks.get(code)
            if actual != expected:
                raise ValidationError(
                    f"Single-instant price mismatch at {nxt_step.open_at.isoformat()} for {code}: "
                    f"step[{i}].next_open_marks={actual} != step[{i + 1}].open_quotes={expected}"
                )


def _compute_net_reward(
    *,
    prev_equity: Decimal,
    next_equity: Decimal,
    initial_cash: Decimal,
    peak_equity: Decimal,
    drawdown_penalty_weight: float = 0.25,
) -> float:
    # Net equity ALREADY embeds simulator execution fees; never subtract charges a second time.
    net_delta = float((next_equity - prev_equity) / initial_cash)
    new_peak = max(peak_equity, next_equity)
    prev_dd = max(Decimal("0"), peak_equity - prev_equity)
    next_dd = max(Decimal("0"), new_peak - next_equity)
    inc_dd = float(max(Decimal("0"), next_dd - prev_dd) / initial_cash)
    return net_delta - drawdown_penalty_weight * inc_dd


def simulate_disposable_policy(
    episode: tuple[BanditSessionInput, ...],
    *,
    policy_kind: Literal["bandit", "fixed"],
    fixed_arm: BanditArm = "standard_research_single",
    seed: int = 0,
    alpha: float = 0.5,
    monitor: BudgetMonitor | None = None,
) -> tuple[PolicyEpisodeSummary, SeededLinUCB | None]:
    validate_bandit_episode_parity(episode)
    initial_cash = Decimal("100000.00")
    balance = Balance(cash=initial_cash, unsettled=Decimal("0.00"))
    peak_equity = initial_cash
    bandit = SeededLinUCB(alpha=alpha, seed=seed) if policy_kind == "bandit" else None

    pending_queue: list[PendingOutcome] = []
    arm_counts: dict[str, int] = {a: 0 for a in ALLOWED_BANDIT_ARMS}
    vetoes = 0
    settled_rewards: list[float] = []
    unresolved_total = 0

    for idx, step_in in enumerate(episode):
        if monitor is not None:
            monitor.check_step()

        # T+1 settlement releases prior unsettled sale proceeds at 09:00 cutoff
        balance = replace(balance, unsettled=Decimal("0.00"))

        # Process ONLY delayed outcomes whose ready_at < step_in.decision_cutoff
        still_pending: list[PendingOutcome] = []
        for item in pending_queue:
            if item.ready_at >= step_in.decision_cutoff:
                still_pending.append(item)
                continue
            if item.equity_at_entry is None or (item.shares_after_open > 0 and item.next_open_mark is None):
                unresolved_total += 1
                if bandit is not None:
                    bandit.update_settled(
                        arm=item.arm,
                        context=item.context,
                        reward=None,
                        ready_at=item.ready_at,
                        decision_cutoff=step_in.decision_cutoff,
                    )
                continue
            marked_eq = item.cash_after_open + (
                Decimal(item.shares_after_open) * (item.next_open_mark or Decimal("0"))
            )
            rew = _compute_net_reward(
                prev_equity=item.equity_at_entry,
                next_equity=marked_eq,
                initial_cash=initial_cash,
                peak_equity=item.peak_equity_before,
            )
            settled_rewards.append(rew)
            if bandit is not None:
                bandit.update_settled(
                    arm=item.arm,
                    context=item.context,
                    reward=rew,
                    ready_at=item.ready_at,
                    decision_cutoff=step_in.decision_cutoff,
                )
        pending_queue = still_pending

        settled_ratio = float((balance.cash - balance.unsettled) / initial_cash)
        ctx = (*step_in.context[:4], settled_ratio)
        chosen_arm = bandit.select_arm(ctx) if bandit is not None else fixed_arm
        arm_counts[chosen_arm] += 1
        spec = ARM_SPECS[chosen_arm]

        # Build entry intent only if the chosen arm allows entry, buffer passes, and target differs from held code
        intent: EntryIntent | None = None
        if bool(spec["entry_allowed"]) and step_in.expected_net_inr > int(spec["buffer_inr"]):
            notional = Decimal(int(spec["notional_inr"]))
            if step_in.top_code != balance.code and notional + step_in.est_cost_inr <= balance.cash:
                intent = EntryIntent(
                    code=step_in.top_code,
                    venue=step_in.top_venue,
                    notional=notional,
                    costs=step_in.est_cost_inr,
                )
            else:
                vetoes += 1

        entry_eq: Decimal | None = None
        if balance.shares == 0:
            entry_eq = balance.cash
        elif balance.code and balance.venue and (balance.code, balance.venue) in step_in.open_quotes:
            entry_eq = balance.cash + Decimal(balance.shares) * step_in.open_quotes[(balance.code, balance.venue)].price

        new_balance, fills, _ = simulate_portfolio_open(
            balance,
            intent,
            step_in.open_quotes,
            step_in.decision_cutoff,
            step_in.open_at,
        )
        balance = new_balance
        if intent is not None and not any(f.code == intent.code and f.step.quantity > 0 for f in fills):
            vetoes += 1

        if entry_eq is not None:
            peak_equity = max(peak_equity, entry_eq)

        held_next_mark = step_in.next_open_marks.get(balance.code) if balance.code else Decimal("0.00")
        pending_queue.append(PendingOutcome(
            step_index=idx,
            session=step_in.session,
            arm=chosen_arm,
            context=ctx,
            ready_at=step_in.next_mark_at,
            equity_at_entry=entry_eq,
            shares_after_open=balance.shares,
            cash_after_open=balance.cash,
            next_open_mark=held_next_mark,
            peak_equity_before=peak_equity,
        ))

    # Final terminal evaluation strictly after the episode ends
    final_cutoff = episode[-1].next_mark_at + timedelta(minutes=1)
    for item in pending_queue:
        if item.equity_at_entry is None or (item.shares_after_open > 0 and item.next_open_mark is None):
            unresolved_total += 1
            if bandit is not None:
                bandit.update_settled(
                    arm=item.arm,
                    context=item.context,
                    reward=None,
                    ready_at=item.ready_at,
                    decision_cutoff=final_cutoff,
                )
        else:
            marked_eq = item.cash_after_open + Decimal(item.shares_after_open) * (item.next_open_mark or Decimal("0"))
            rew = _compute_net_reward(
                prev_equity=item.equity_at_entry,
                next_equity=marked_eq,
                initial_cash=initial_cash,
                peak_equity=item.peak_equity_before,
            )
            settled_rewards.append(rew)
            if bandit is not None:
                bandit.update_settled(
                    arm=item.arm,
                    context=item.context,
                    reward=rew,
                    ready_at=item.ready_at,
                    decision_cutoff=final_cutoff,
                )

    last_held_mark = episode[-1].next_open_marks.get(balance.code) if balance.code else Decimal("0.00")
    term_eq = (
        (balance.cash + Decimal(balance.shares) * last_held_mark).quantize(PAISE)
        if balance.shares == 0 or last_held_mark is not None
        else None
    )
    if balance.shares == 0:
        term_eq = balance.cash.quantize(PAISE)

    summary = PolicyEpisodeSummary(
        policy_name=f"linucb_alpha_{alpha}" if policy_kind == "bandit" else f"fixed_{fixed_arm}",
        seed=seed,
        steps=len(episode),
        arm_counts=arm_counts,
        settled_updates=bandit.updates_applied if bandit is not None else len(settled_rewards),
        unresolved_outcomes=unresolved_total,
        simulator_vetoes=vetoes,
        terminal_cash_inr=balance.cash.quantize(PAISE),
        terminal_marked_equity_inr=term_eq,
        total_settled_reward=round(float(sum(settled_rewards)), 8),
    )
    return summary, bandit


def run_contextual_bandit_benchmark(
    *,
    seeds: tuple[int, ...] = (0, 1, 2),
    budget: TrainingBudget | None = None,
) -> BanditComparisonReport:
    episode = build_fictional_bandit_episode()
    holder: dict[str, object] = {}

    def _workload(monitor: BudgetMonitor, _torch) -> dict[str, float | int | str | None]:
        fixed_std, _ = simulate_disposable_policy(
            episode, policy_kind="fixed", fixed_arm="standard_research_single", seed=0, monitor=monitor,
        )
        fixed_cash, _ = simulate_disposable_policy(
            episode, policy_kind="fixed", fixed_arm="hold_or_defensive_cash", seed=0, monitor=monitor,
        )
        b_runs = [
            simulate_disposable_policy(episode, policy_kind="bandit", seed=s, monitor=monitor)[0]
            for s in seeds
        ]

        # 1. Verify unresolved / late outcomes CANNOT update LinUCB matrices
        probe = SeededLinUCB(seed=0)
        before_snap = probe.snapshot_parameters()
        cutoff_now = episode[0].decision_cutoff
        updated_null = probe.update_settled(
            arm="standard_research_single",
            context=episode[0].context,
            reward=None,
            ready_at=cutoff_now - timedelta(hours=1),
            decision_cutoff=cutoff_now,
        )
        updated_late = probe.update_settled(
            arm="standard_research_single",
            context=episode[0].context,
            reward=0.25,
            ready_at=cutoff_now,  # == cutoff (not strictly < cutoff!)
            decision_cutoff=cutoff_now,
        )
        after_snap = probe.snapshot_parameters()
        unres_ok = (
            not updated_null
            and not updated_late
            and probe.updates_applied == 0
            and probe.unresolved_skipped == 2
            and all(
                np.array_equal(before_snap[a][0], after_snap[a][0])
                and np.array_equal(before_snap[a][1], after_snap[a][1])
                for a in ALLOWED_BANDIT_ARMS
            )
        )

        # 2. Verify delayed observation: perturbing Day 0's outcome (ready at Day 1 09:16) cannot change Day 1 09:00's arm!
        ep_orig = episode[:2]
        pert_quotes_d1 = {
            k: Opening(known_at=q.known_at, price=Decimal("999.00"), capacity=q.capacity)
            for k, q in episode[1].open_quotes.items()
        }
        ep_pert = (
            BanditSessionInput(
                **{**episode[0].__dict__, "next_open_marks": {"B": Decimal("999.00"), "D": Decimal("999.00")}},
            ),
            BanditSessionInput(
                **{**episode[1].__dict__, "open_quotes": pert_quotes_d1},
            ),
        )
        _, b_orig = simulate_disposable_policy(ep_orig, policy_kind="bandit", seed=0)
        _, b_pert = simulate_disposable_policy(ep_pert, policy_kind="bandit", seed=0)
        # Before final post-episode flush, at Day 1 09:00 neither had settled Day 0!
        # Let's check arm_counts on 2-step prefix directly:
        s_orig, _ = simulate_disposable_policy(ep_orig, policy_kind="bandit", seed=0)
        s_pert, _ = simulate_disposable_policy(ep_pert, policy_kind="bandit", seed=0)
        delayed_ok = (s_orig.arm_counts == s_pert.arm_counts) and (b_orig is not None and b_pert is not None)

        holder["fixed_std"] = fixed_std
        holder["fixed_cash"] = fixed_cash
        holder["b_runs"] = tuple(b_runs)
        holder["unres_ok"] = unres_ok
        holder["delayed_ok"] = delayed_ok
        return {
            "bandit_mean_reward": round(float(fmean(r.total_settled_reward for r in b_runs)), 8),
            "fixed_std_reward": fixed_std.total_settled_reward,
        }

    receipt = run_bounded_cpu_job(
        job_id="contextual-bandit-v1",
        seed=seeds[0],
        budget=budget or TrainingBudget(max_steps=500),
        environ={},
        workload=_workload,
    )
    fixed_std: PolicyEpisodeSummary = holder["fixed_std"]  # type: ignore[assignment]
    fixed_cash: PolicyEpisodeSummary = holder["fixed_cash"]  # type: ignore[assignment]
    b_runs: tuple[PolicyEpisodeSummary, ...] = holder["b_runs"]  # type: ignore[assignment]
    mean_rew = round(float(fmean(r.total_settled_reward for r in b_runs)), 8)

    report_id = market_digest((
        "contextual-bandit-card.v1",
        seeds,
        fixed_std.model_dump(mode="json"),
        fixed_cash.model_dump(mode="json"),
        [r.model_dump(mode="json") for r in b_runs],
        receipt.receipt_id,
    ))
    return BanditComparisonReport(
        report_id=report_id,
        allowed_arms=ALLOWED_BANDIT_ARMS,
        seeds=seeds,
        fixed_standard=fixed_std,
        fixed_defensive_cash=fixed_cash,
        bandit_runs=b_runs,
        bandit_mean_settled_reward=mean_rew,
        fixed_standard_settled_reward=fixed_std.total_settled_reward,
        delayed_observation_verified=bool(holder["delayed_ok"]),
        unresolved_non_update_verified=bool(holder["unres_ok"]),
        job_receipt=receipt.model_dump(mode="json"),
    )
