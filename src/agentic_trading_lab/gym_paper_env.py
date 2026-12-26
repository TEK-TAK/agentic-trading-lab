"""Gymnasium paper-trading environment wrapping the multi-position simulator and risk vetoes."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
import math
from typing import Any, Literal

import numpy as np

from .cpu_training import require_training_packages
from .multi_position import (
    CASH_BUFFER,
    DAILY_LOSS,
    DRAWDOWN,
    INITIAL_CASH,
    ISSUER_CAP,
    SECTOR_CAP,
    Balance,
    Fill,
    Position,
    Risk,
    Schedule,
    _assess,
    _cap,
    _fill,
    _price,
    _reconcile,
    _risk,
)
from .retrieval import session_cutoff_ist
from .simulator import Opening, ReconciliationError, ValidationError, _q2

ACTION_NAMES = (
    "HOLD_OR_SETTLE",
    "BUY_CAND0_HALF",
    "BUY_CAND0_FULL",
    "BUY_CAND1_HALF",
    "REDUCE_HALF_OR_EXIT",
)

# Dedicated fictional delivery schedule covering synthetic multi-session RL episodes
RL_BUY_SCHEDULE = Schedule(
    version="fictional-rl-1",
    start="2026-01-01",
    until="2027-01-01",
    venue="NSE",
    side="BUY",
    stt=1000,
    exchange=30,
    sebi=1,
    stamp=150,
    brokerage=500,
    gst_percent=18,
    dp_inr=0,
)
RL_SELL_SCHEDULE = Schedule(
    version="fictional-rl-1",
    start="2026-01-01",
    until="2027-01-01",
    venue="NSE",
    side="SELL",
    stt=1000,
    exchange=30,
    sebi=1,
    stamp=0,
    brokerage=500,
    gst_percent=18,
    dp_inr=12,
)


@dataclass(frozen=True)
class CandidateSlot:
    code: str
    issuer: str
    sector: str
    venue: Literal["NSE", "BSE"]
    expected_net_inr: int
    momentum_5_pct: float
    est_cost_inr: Decimal


@dataclass(frozen=True)
class GymSessionStep:
    session: str
    cutoff: datetime
    open_at: datetime
    breadth_share: float
    candidates: tuple[CandidateSlot, CandidateSlot]
    open_quotes: dict[tuple[str, str], Opening]
    end_marks: dict[str, Decimal | None]
    due_exit_codes: frozenset[str] = frozenset()


def build_fictional_rl_episode(
    *,
    num_sessions: int = 10,
    variant: int = 0,
    include_missing_mark_step: bool = True,
    include_partial_fill_step: bool = True,
) -> tuple[GymSessionStep, ...]:
    """Construct a deterministic fictional multi-session episode with disjoint dates and paths per variant."""
    tz = session_cutoff_ist("2026-12-17", "09:00").tzinfo
    stride_days = math.ceil(num_sessions * 7 / 5) + 7
    day = datetime(2026, 11, 2, tzinfo=tz).date() + timedelta(days=variant * stride_days)
    sessions: list[str] = []
    while len(sessions) < num_sessions:
        if day.weekday() < 5:
            sessions.append(day.isoformat())
        day += timedelta(days=1)

    b_base = Decimal("500.00") + Decimal(variant * 17)
    e_base = Decimal("250.00") + Decimal(variant * 9)
    b_slope = 3 + (variant % 3)
    e_slope = 2 + (variant % 2)

    steps: list[GymSessionStep] = []
    for idx, s_day in enumerate(sessions):
        cutoff = session_cutoff_ist(s_day, "09:00")
        open_at = session_cutoff_ist(s_day, "09:16")
        shock = ((idx + variant) % 4 == 2)

        c0 = CandidateSlot(
            code="B",
            issuer="Baywing",
            sector="Passenger airlines",
            venue="NSE",
            expected_net_inr=90 if shock else (240 + variant * 5),
            momentum_5_pct=-1.2 if shock else 1.8,
            est_cost_inr=Decimal("18.00"),
        )
        c1 = CandidateSlot(
            code="E",
            issuer="Elm Freight",
            sector="Air cargo",
            venue="NSE",
            expected_net_inr=180 if shock else (160 + variant * 3),
            momentum_5_pct=0.9 if shock else 1.1,
            est_cost_inr=Decimal("20.00"),
        )

        b_open = b_base + Decimal(idx * b_slope)
        e_open = e_base + Decimal(idx * e_slope)
        # Step 2 has constrained liquidity (capacity=6 shares) to exercise partial fills!
        b_cap = 6 if (include_partial_fill_step and idx == 2) else 200
        e_cap = 8 if (include_partial_fill_step and idx == 2) else 200

        quotes = {
            ("B", "NSE"): Opening(known_at=open_at, price=b_open, capacity=b_cap),
            ("E", "NSE"): Opening(known_at=open_at, price=e_open, capacity=e_cap),
        }

        if include_missing_mark_step and idx == 5:
            # Missing mark at step 5: equity becomes None, no fabricated reward!
            end_marks: dict[str, Decimal | None] = {"B": None, "E": e_open + Decimal("2.00")}
        elif shock:
            end_marks = {"B": b_open - Decimal("7.00"), "E": e_open + Decimal("3.00")}
        else:
            end_marks = {"B": b_open + Decimal("8.00"), "E": e_open + Decimal("4.00")}

        due_out = frozenset({"B"}) if idx == 4 else frozenset()
        steps.append(GymSessionStep(
            session=s_day,
            cutoff=cutoff,
            open_at=open_at,
            breadth_share=0.35 if shock else 0.72,
            candidates=(c0, c1),
            open_quotes=quotes,
            end_marks=end_marks,
            due_exit_codes=due_out,
        ))
    return tuple(steps)


def validate_disjoint_rl_splits(
    *splits: Sequence[tuple[GymSessionStep, ...]],
) -> None:
    """Reject RL evaluation splits that share session dates or candidate price trajectories."""
    seen_dates: set[str] = set()
    seen_paths: set[tuple] = set()
    for split_idx, episodes in enumerate(splits):
        for ep in episodes:
            ep_dates = {step.session for step in ep}
            overlap = seen_dates & ep_dates
            if overlap:
                raise ValidationError(
                    f"RL split {split_idx} shares session dates with an earlier split: {sorted(overlap)[:3]}"
                )
            seen_dates.update(ep_dates)

            path_sig = tuple(
                tuple((k, str(q.price)) for k, q in sorted(step.open_quotes.items()))
                for step in ep
            )
            if path_sig in seen_paths:
                raise ValidationError(f"RL split {split_idx} duplicates an identical candidate price path.")
            seen_paths.add(path_sig)


def make_paper_trading_env(
    episodes: tuple[tuple[GymSessionStep, ...], ...] | None = None,
    *,
    drawdown_penalty_weight: float = 0.20,
    concentration_penalty_weight: float = 0.10,
    max_episode_steps: int | None = None,
):
    """Factory returning a Gymnasium Env subclass without importing gymnasium at module load."""
    _, gymnasium, _ = require_training_packages()
    spaces = gymnasium.spaces

    episode_bank = episodes or (build_fictional_rl_episode(num_sessions=10, variant=0),)

    class PaperTradingGymEnv(gymnasium.Env):
        metadata = {"render_modes": []}

        def __init__(self) -> None:
            super().__init__()
            self.episodes = episode_bank
            self.drawdown_penalty_weight = float(drawdown_penalty_weight)
            self.concentration_penalty_weight = float(concentration_penalty_weight)
            self.max_episode_steps = max_episode_steps

            self.action_space = spaces.Discrete(len(ACTION_NAMES))
            self.observation_space = spaces.Box(
                low=-10.0,
                high=10.0,
                shape=(12,),
                dtype=np.float32,
            )

            self._episode: tuple[GymSessionStep, ...] = self.episodes[0]
            self._step_idx = 0
            self.balance = Balance()
            self.positions: list[Position] = []
            self.risk = Risk(INITIAL_CASH, INITIAL_CASH, Decimal("0.00"), Decimal("0.00"))
            self.last_marked_equity: Decimal = INITIAL_CASH
            self.last_drawdown_inr: Decimal = Decimal("0.00")
            self.veto_log: list[dict[str, Any]] = []
            self.fill_log: list[Fill] = []

        def _current_step(self) -> GymSessionStep:
            return self._episode[min(self._step_idx, len(self._episode) - 1)]

        def _observation(self) -> np.ndarray:
            settled_ratio = float((self.balance.cash - self.balance.unsettled) / INITIAL_CASH)
            unsettled_ratio = float(self.balance.unsettled / INITIAL_CASH)
            missing_mark = any(p.mark is None for p in self.positions)
            marked_exp = sum(
                (p.shares * p.mark for p in self.positions if p.mark is not None),
                Decimal("0.00"),
            )
            exp_ratio = 0.0 if missing_mark else float(marked_exp / INITIAL_CASH)
            dd_ratio = 0.0 if self.risk.drawdown is None else min(2.0, float(self.risk.drawdown / DRAWDOWN))
            blocked_flag = 1.0 if self.risk.blocks else 0.0

            if self._step_idx < len(self._episode):
                cur = self._episode[self._step_idx]
                c0, c1 = cur.candidates
                rem = (len(self._episode) - self._step_idx) / max(1, len(self._episode))
                obs = [
                    settled_ratio,
                    unsettled_ratio,
                    exp_ratio,
                    1.0 if missing_mark else 0.0,
                    dd_ratio,
                    blocked_flag,
                    c0.expected_net_inr / 500.0,
                    c0.momentum_5_pct / 5.0,
                    c1.expected_net_inr / 500.0,
                    c1.momentum_5_pct / 5.0,
                    cur.breadth_share,
                    rem,
                ]
            else:
                obs = [
                    settled_ratio, unsettled_ratio, exp_ratio,
                    1.0 if missing_mark else 0.0, dd_ratio, blocked_flag,
                    0.0, 0.0, 0.0, 0.0, 0.5, 0.0,
                ]
            return np.clip(np.asarray(obs, dtype=np.float32), -10.0, 10.0)

        def action_masks(self) -> np.ndarray:
            """Boolean feasibility mask at the 09:00 IST planning cutoff."""
            mask = np.zeros(len(ACTION_NAMES), dtype=bool)
            mask[0] = True  # HOLD_OR_SETTLE is always legal
            if self._step_idx >= len(self._episode):
                return mask

            if self.positions:
                mask[4] = True

            # Settle prior day's unsettled proceeds ONLY when checking next cutoff's pre-open budget,
            # unless force_intraday_unsettled was left on self.balance before cutoff.
            avail = self.balance.available
            if self.risk.blocks or any(p.mark is None for p in self.positions):
                return mask

            cur = self._episode[self._step_idx]
            exp_tuples = [
                (p.code, p.issuer, p.sector, p.shares * p.mark)
                for p in self.positions if p.mark is not None
            ]
            for act_id, slot_idx, notional in (
                (1, 0, Decimal("5000")),
                (2, 0, Decimal("10000")),
                (3, 1, Decimal("5000")),
            ):
                cand = cur.candidates[slot_idx]
                est_fee = _assess(RL_BUY_SCHEDULE, notional).total
                needed = notional + max(cand.est_cost_inr, est_fee)
                cap_err = _cap(exp_tuples, cand.code, cand.issuer, cand.sector, notional)
                if needed <= avail and cap_err is None:
                    mask[act_id] = True
            return mask

        def reset(
            self,
            *,
            seed: int | None = None,
            options: dict[str, Any] | None = None,
        ) -> tuple[np.ndarray, dict[str, Any]]:
            super().reset(seed=seed)
            ep_idx = 0
            if options and "episode_index" in options:
                ep_idx = int(options["episode_index"]) % len(self.episodes)
            elif len(self.episodes) > 1 and seed is not None:
                ep_idx = int(self.np_random.integers(0, len(self.episodes)))
            self._episode = self.episodes[ep_idx]
            self._step_idx = 0
            self.balance = Balance()
            self.positions = []
            self.risk = Risk(INITIAL_CASH, INITIAL_CASH, Decimal("0.00"), Decimal("0.00"))
            self.last_marked_equity = INITIAL_CASH
            self.last_drawdown_inr = Decimal("0.00")
            self.veto_log = []
            self.fill_log = []
            return self._observation(), {
                "action_mask": self.action_masks(),
                "cash": str(self.balance.cash),
                "unsettled": str(self.balance.unsettled),
                "equity": str(INITIAL_CASH),
                "vetoes": [],
            }

        def step(
            self,
            action: int | np.integer,
            *,
            settle_prior_t1: bool = True,
        ) -> tuple[np.ndarray, float, bool, bool, dict[str, Any]]:
            act = int(action)
            if not (0 <= act < len(ACTION_NAMES)):
                raise ValueError(f"Invalid action index: {act}")
            if self._step_idx >= len(self._episode):
                raise RuntimeError("Call reset() before stepping a finished episode.")

            cur = self._episode[self._step_idx]
            # At 09:00 IST cutoff, prior session's T+1 sale proceeds settle unless testing same-day unsettled spend
            if settle_prior_t1 and self.balance.unsettled > 0:
                self.balance = Balance(self.balance.cash, Decimal("0.00"), self.balance.fees)

            start_balance = self.balance
            start_positions = list(self.positions)
            start_eq = self.risk.equity
            step_vetoes: list[str] = []
            step_fills: list[Fill] = []
            debited_dp: set[str] = set()

            # 1. Execute mandatory due exits STRICTLY FIRST before partial reductions (action 4) or entries!
            #    Note: proceeds from today's 09:16 sale enter `unsettled` (T+1) and CANNOT fund today's buy!
            survivors: list[Position] = []
            for pos in start_positions:
                if pos.code in cur.due_exit_codes:
                    wanted_sell = pos.shares
                elif act == 4:
                    wanted_sell = max(pos.due, (pos.shares + 1) // 2)
                else:
                    wanted_sell = pos.due

                quote = cur.open_quotes.get(pos.key)
                sold = 0
                if wanted_sell > 0 and quote is not None and quote.capacity > 0 and cur.cutoff < quote.known_at <= cur.open_at:
                    qty = min(wanted_sell, quote.capacity)
                    first_leg = min(qty, (quote.capacity + 1) // 2)
                    for leg_sz in (first_leg, qty - first_leg):
                        if not leg_sz:
                            continue
                        sold += leg_sz
                        f_act = "EXIT" if sold == pos.shares else "PARTIAL EXIT"
                        exec_px = _price(quote, sold, False)
                        fill = _fill(
                            pos.code,
                            RL_SELL_SCHEDULE,
                            f_act,
                            leg_sz,
                            exec_px,
                            quote.price,
                            pos.code not in debited_dp,
                        )
                        self.balance = self.balance.apply(fill)
                        debited_dp.add(pos.code)
                        step_fills.append(fill)

                if sold < pos.shares:
                    rem_shares = pos.shares - sold
                    new_due = max(0, wanted_sell - sold)
                    new_basis = _q2(pos.basis_inr * rem_shares / pos.shares)
                    open_mark = quote.price if quote is not None else pos.mark
                    survivors.append(replace(
                        pos,
                        shares=rem_shares,
                        due=new_due,
                        basis_inr=new_basis,
                        mark=open_mark,
                    ))

            # 2. Evaluate and independently veto/execute buy actions (1, 2, 3)
            open_risk = _risk(self.balance.cash, survivors, start_eq, self.risk.peak_equity)
            has_prior_missing_mark = any(p.mark is None for p in start_positions) or any(p.mark is None for p in survivors)
            if act in (1, 2, 3):
                slot_idx = 0 if act in (1, 2) else 1
                notional = Decimal("5000") if act in (1, 3) else Decimal("10000")
                cand = cur.candidates[slot_idx]
                est_fee = _assess(RL_BUY_SCHEDULE, notional).total
                reserve_needed = notional + max(cand.est_cost_inr, est_fee)

                exp_before = [
                    (p.code, p.issuer, p.sector, p.shares * p.mark)
                    for p in survivors if p.mark is not None
                ]
                if open_risk.blocks or has_prior_missing_mark:
                    reasons = open_risk.blocks or ["Missing holding mark"]
                    step_vetoes.append(f"risk_block:{','.join(reasons)}")
                elif reserve_needed > self.balance.available:
                    step_vetoes.append("insufficient_settled_cash_or_t1_unsettled")
                else:
                    cap_veto = _cap(exp_before, cand.code, cand.issuer, cand.sector, notional)
                    if cap_veto is not None:
                        step_vetoes.append(f"limit_veto:{cap_veto}")
                    else:
                        quote = cur.open_quotes.get((cand.code, cand.venue))
                        if quote is None or quote.capacity <= 0 or not (cur.cutoff < quote.known_at <= cur.open_at):
                            step_vetoes.append("no_executable_opening_quote")
                        else:
                            wanted_qty = int(notional // quote.price)
                            qty = min(quote.capacity, wanted_qty)
                            if qty > 0:
                                qty = min(qty, int(notional // _price(quote, qty, True)))
                            if qty <= 0:
                                step_vetoes.append("zero_affordable_shares")
                            else:
                                exec_px = _price(quote, qty, True)
                                buy_act = "BUY" if qty == wanted_qty else "PARTIAL BUY"
                                fill = _fill(cand.code, RL_BUY_SCHEDULE, buy_act, qty, exec_px, quote.price)
                                total_cost = fill.turnover + fill.charges
                                post_cap = _cap(exp_before, cand.code, cand.issuer, cand.sector, fill.turnover)
                                if post_cap is not None:
                                    step_vetoes.append(f"limit_veto:{post_cap}")
                                elif total_cost > self.balance.available:
                                    step_vetoes.append("insufficient_settled_cash_after_charges")
                                else:
                                    # Merge into existing same-(code, venue) survivor or append new Position
                                    merged: list[Position] = []
                                    found = False
                                    for p in survivors:
                                        if p.key == (cand.code, cand.venue):
                                            merged.append(replace(
                                                p,
                                                shares=p.shares + qty,
                                                basis_inr=p.basis_inr + total_cost,
                                                mark=quote.price,
                                            ))
                                            found = True
                                        else:
                                            merged.append(p)
                                    if not found:
                                        merged.append(Position(
                                            cand.code, cand.venue, cand.issuer, cand.sector,
                                            qty, total_cost, quote.price,
                                        ))
                                    proj_risk = _risk(self.balance.cash - total_cost, merged, start_eq, open_risk.peak_equity)
                                    if proj_risk.blocks:
                                        step_vetoes.append(f"projected_risk_veto:{','.join(proj_risk.blocks)}")
                                    else:
                                        self.balance = self.balance.apply(fill)
                                        survivors = merged
                                        step_fills.append(fill)

            # Reconcile cash, fees, unsettled proceeds, and share quantities independently!
            _reconcile(start_balance, start_positions, self.balance, survivors, step_fills)

            # 3. Mark survivors at session end_marks (leaving missing marks as None, NEVER zero!)
            marked_positions = [
                replace(p, mark=cur.end_marks.get(p.code))
                for p in survivors
            ]
            self.positions = marked_positions
            self.risk = _risk(self.balance.cash, self.positions, start_eq, self.risk.peak_equity)

            for v_reason in step_vetoes:
                self.veto_log.append({
                    "step": self._step_idx,
                    "session": cur.session,
                    "action": ACTION_NAMES[act],
                    "reason": v_reason,
                })
            self.fill_log.extend(step_fills)

            # 4. Compute reward strictly from marked net equity change (fees & slippage already in cash/price!)
            if self.risk.equity is None:
                reward = 0.0
                reward_status = "unresolved_unpriced"
                dd_pen = 0.0
                conc_pen = 0.0
            else:
                # Net equity change ALREADY reflects exact fill.charges and execution slippage; never subtract again!
                net_eq_delta_inr = self.risk.equity - self.last_marked_equity
                cur_dd_inr = self.risk.drawdown or Decimal("0.00")
                inc_dd_inr = max(Decimal("0.00"), cur_dd_inr - self.last_drawdown_inr)

                by_issuer: dict[str, Decimal] = {}
                for p in self.positions:
                    assert p.mark is not None
                    by_issuer[p.issuer] = by_issuer.get(p.issuer, Decimal("0.00")) + p.shares * p.mark
                max_iss = max(by_issuer.values(), default=Decimal("0.00"))
                soft_conc_excess = max(Decimal("0.00"), max_iss - Decimal("12000.00"))

                dd_pen = self.drawdown_penalty_weight * float(inc_dd_inr / INITIAL_CASH)
                conc_pen = self.concentration_penalty_weight * float(soft_conc_excess / INITIAL_CASH)
                reward = float(net_eq_delta_inr / INITIAL_CASH) - dd_pen - conc_pen
                reward_status = "marked_net_equity"
                self.last_marked_equity = self.risk.equity
                self.last_drawdown_inr = cur_dd_inr

            self._step_idx += 1
            terminated = self._step_idx >= len(self._episode)
            truncated = bool(
                not terminated
                and self.max_episode_steps is not None
                and self._step_idx >= self.max_episode_steps
            )

            info = {
                "session": cur.session,
                "action_name": ACTION_NAMES[act],
                "action_mask": self.action_masks(),
                "cash": str(self.balance.cash),
                "unsettled": str(self.balance.unsettled),
                "fees": str(self.balance.fees),
                "equity": str(self.risk.equity) if self.risk.equity is not None else None,
                "reward_status": reward_status,
                "drawdown_penalty": dd_pen,
                "concentration_penalty": conc_pen,
                "fills": [
                    {
                        "code": f.code,
                        "action": f.action,
                        "quantity": f.quantity,
                        "price": str(f.price),
                        "charges": str(f.charges),
                        "slippage": str(f.slippage),
                    }
                    for f in step_fills
                ],
                "vetoes": step_vetoes,
            }
            return self._observation(), float(reward), terminated, truncated, info

    return PaperTradingGymEnv()
