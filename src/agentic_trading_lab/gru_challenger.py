"""Seeded CPU-only PyTorch GRU sequence challenger compared against matched LightGBM walk-forward folds."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

import numpy as np
from sklearn.linear_model import LogisticRegression

from .cpu_training import (
    BudgetMonitor,
    TrainingBudget,
    TrainingJobReceipt,
    require_training_packages,
    run_bounded_cpu_job,
)
from .fictional_market import market_day
from .market import NOTIONAL_INR, MarketScreen, Move, Decision, Review, market_digest
from .research_contracts import Digest, Instant, _Record
from .retrieval import session_cutoff_ist
from .simulator import ValidationError
from .skill_scores import score_forecasts
from .walk_forward import TrialPlan, training_sample, walk_forward

SEQ_LEN = 5
SEQ_FEATURES = ("return_pct", "sector_return_pct", "sector_excess_pp", "abs_return_pct")


@dataclass(frozen=True)
class SequenceRow:
    session: date
    code: str
    window: tuple[tuple[float, float, float, float], ...]
    target_end: date
    known_at: datetime | None
    rose: bool | None


class GruExperimentReport(_Record):
    version: Literal["gru-challenger-card.v1"] = "gru-challenger-card.v1"
    data_class: Literal["fictional"] = "fictional"
    verdict: Literal["engineering only"] = "engineering only"
    report_id: Digest
    trial_id: str
    seed: int
    sequence_length: int
    hidden_size: int
    epochs: int
    parameter_count: int
    preregistered_determinism_atol: float
    observed_rerun_max_abs_diff: float
    deterministic_within_tolerance: bool
    leakage_check_passed: bool
    as_of: Instant
    paired_count: int
    minimum_pairs: int
    frequency_brier: float | None
    lightgbm_brier: float | None
    gru_brier: float | None
    gru_vs_lightgbm_brier_gain: float | None
    gru_vs_frequency_gain_ci_95: tuple[float, float] | None
    folds: list[dict]
    job_receipt: dict
    promoted: Literal[False] = False
    active_policy_changed: Literal[False] = False
    operational_book_writes: Literal[0] = 0
    decision: Literal["inconclusive_retain_lightgbm_incumbent"] = "inconclusive_retain_lightgbm_incumbent"


def _sequence_window_at_cutoff(
    moves: tuple[Move, ...],
    sector_moves: tuple[Move, ...],
    cutoff: datetime,
    *,
    seq_len: int = SEQ_LEN,
) -> tuple[tuple[float, float, float, float], ...]:
    eligible_own = [m for m in moves if m.end_session < cutoff.date() and m.known_at < cutoff]
    if len(eligible_own) < seq_len:
        raise ValidationError(f"Need at least {seq_len} settled observations strictly before {cutoff.isoformat()}.")
    sec_map = {
        m.end_session: 100.0 * float(m.change_inr / NOTIONAL_INR)
        for m in sector_moves
        if m.end_session < cutoff.date() and m.known_at < cutoff
    }
    tail = eligible_own[-seq_len:]
    steps: list[tuple[float, float, float, float]] = []
    for m in tail:
        if m.end_session not in sec_map:
            raise ValidationError(f"Missing settled sector benchmark for {m.end_session}.")
        own_pct = 100.0 * float(m.change_inr / NOTIONAL_INR)
        sec_pct = sec_map[m.end_session]
        steps.append((own_pct, sec_pct, own_pct - sec_pct, abs(own_pct)))
    return tuple(steps)


def build_sequence_samples(plan: TrialPlan, *, seq_len: int = SEQ_LEN) -> list[SequenceRow]:
    if plan.data_class != "fictional":
        raise ValidationError("GRU sequence experiment card requires fictional data_class.")
    history = market_day(plan.test_sessions[-1].isoformat()).history
    sector = tuple(m for m in history if m.series == "sector")
    by_code = {code: tuple(m for m in history if m.series == code) for code in plan.universe}

    rows: list[SequenceRow] = []
    for code in plan.universe:
        moves = by_code.get(code, ())
        for i in range(6, len(moves)):
            day = moves[i - 1].end_session
            if day < plan.training_start:
                continue
            cutoff = session_cutoff_ist(day.isoformat(), "09:00")
            win = _sequence_window_at_cutoff(moves[:i - 1], sector, cutoff, seq_len=seq_len)
            rows.append(SequenceRow(
                session=day,
                code=code,
                window=win,
                target_end=moves[i].end_session,
                known_at=moves[i].known_at,
                rose=moves[i].change_inr > 0,
            ))
    return rows


def walk_forward_gru(
    plan: TrialPlan,
    seq_rows: list[SequenceRow],
    screens: dict[date, MarketScreen],
    *,
    seed: int = 0,
    hidden_size: int = 8,
    epochs: int = 25,
    lr: float = 0.02,
    monitor: BudgetMonitor | None = None,
) -> tuple[list[dict], int]:
    """Fit a fresh seeded PyTorch GRU + later Platt sigmoid per preregistered test date."""
    torch, _, _ = require_training_packages()
    nn = torch.nn

    by_date: dict[date, list[SequenceRow]] = defaultdict(list)
    for row in sorted(seq_rows, key=lambda r: (r.session, r.code)):
        if row.code not in plan.universe or row.session < plan.training_start:
            continue
        if row.target_end <= row.session or (row.known_at and row.known_at.utcoffset() is None):
            raise ValidationError("Invalid sequence target horizon or label availability.")
        if any(other.code == row.code for other in by_date[row.session]):
            raise ValidationError("Duplicate sequence training observation.")
        by_date[row.session].append(row)

    def eligible(group: list[SequenceRow], boundary: date) -> bool:
        at = session_cutoff_ist(boundary.isoformat(), "09:00")
        return all(
            r.target_end < boundary and r.known_at is not None and r.known_at < at and r.rose is not None
            for r in group
        )

    class SmallSequenceGRU(nn.Module):
        def __init__(self, in_dim: int, hid_dim: int) -> None:
            super().__init__()
            self.gru = nn.GRU(input_size=in_dim, hidden_size=hid_dim, num_layers=1, batch_first=True)
            self.head = nn.Linear(hid_dim, 1)

        def forward(self, x):
            _, h_n = self.gru(x)
            return self.head(h_n[-1]).squeeze(-1)

    folds: list[dict] = []
    param_count = 0

    for fold_idx, day in enumerate(plan.test_sessions):
        screen = screens.get(day)
        if not screen or screen.cutoff != session_cutoff_ist(day.isoformat(), "09:00") or screen.market != plan.market:
            raise ValidationError("A matching frozen screen is required for every registered test date.")

        earlier = [d for d, grp in sorted(by_date.items()) if d < day and eligible(grp, day)]
        calibration = earlier[-plan.calibration_sessions:]
        fitting = [d for d in earlier[:-plan.calibration_sessions] if eligible(by_date[d], calibration[0])]
        train = [r for d in fitting for r in by_date[d]]
        calibrate = [r for d in calibration for r in by_date[d]]

        fold: dict = {
            "cutoff": screen.cutoff.isoformat(),
            "snapshot_hash": screen.snapshot_hash,
            "fit_dates": [d.isoformat() for d in fitting],
            "calibration_dates": [d.isoformat() for d in calibration],
            "purged_dates": sorted(d.isoformat() for d in by_date if d < day and d not in fitting + calibration),
            "predictions": {},
        }
        folds.append(fold)

        if len(calibration) != plan.calibration_sessions or any(
            {r.rose for r in grp} != {False, True} for grp in (train, calibrate)
        ):
            fold["reason"] = "insufficient settled training or calibration labels"
            continue

        # Standardize sequence features strictly on fit_dates
        x_train_np = np.asarray([r.window for r in train], dtype=np.float32)
        y_train_np = np.asarray([1.0 if r.rose else 0.0 for r in train], dtype=np.float32)
        feat_mean = x_train_np.mean(axis=(0, 1), keepdims=True)
        feat_std = np.where(x_train_np.std(axis=(0, 1), keepdims=True) > 1e-8, x_train_np.std(axis=(0, 1), keepdims=True), 1.0)

        x_train_scaled = (x_train_np - feat_mean) / feat_std
        x_cal_np = np.asarray([r.window for r in calibrate], dtype=np.float32)
        x_cal_scaled = (x_cal_np - feat_mean) / feat_std

        # Deterministic per-fold seed
        torch.manual_seed(seed * 100 + fold_idx)
        net = SmallSequenceGRU(len(SEQ_FEATURES), hidden_size)
        param_count = sum(int(p.numel()) for p in net.parameters())
        optimizer = torch.optim.AdamW(net.parameters(), lr=lr, weight_decay=1e-3)
        loss_fn = nn.BCEWithLogitsLoss()

        x_t = torch.from_numpy(x_train_scaled)
        y_t = torch.from_numpy(y_train_np)

        net.train()
        for _ in range(epochs):
            if monitor is not None:
                monitor.check_step()
            optimizer.zero_grad()
            logits = net(x_t)
            loss = loss_fn(logits, y_t)
            loss.backward()
            torch.nn.utils.clip_grad_norm_(net.parameters(), max_norm=1.0)
            optimizer.step()

        net.eval()
        with torch.no_grad():
            cal_logits = net(torch.from_numpy(x_cal_scaled)).numpy().reshape(-1, 1)
        sigmoid = LogisticRegression(solver="lbfgs", max_iter=500).fit(
            cal_logits, [bool(r.rose) for r in calibrate]
        )

        state_bytes = b"".join(
            p.detach().cpu().numpy().tobytes() for _, p in sorted(net.state_dict().items())
        )
        fitted = {
            "feature_version": "five-session-sequence-v1",
            "model_version": "pytorch-gru-sigmoid-v1",
            "seed": seed,
            "hidden_size": hidden_size,
            "epochs": epochs,
            "parameter_count": param_count,
            "training_cutoff": session_cutoff_ist(calibration[0].isoformat(), "09:00").isoformat(),
            "weights_sha256": market_digest(state_bytes.hex()),
            "calibration_slope": float(sigmoid.coef_[0, 0]),
            "calibration_intercept": float(sigmoid.intercept_[0]),
        }
        fold["fit"] = fitted
        fold["fit_id"] = market_digest(fitted)

        sector_bench = tuple(screen.benchmarks["sector"])
        for ranked in screen.ranked:
            cand = ranked.candidate
            if cand.security.code not in plan.universe:
                continue
            win = _sequence_window_at_cutoff(cand.history, sector_bench, screen.cutoff)
            win_np = np.asarray([win], dtype=np.float32)
            win_scaled = (win_np - feat_mean) / feat_std
            with torch.no_grad():
                raw_logit = net(torch.from_numpy(win_scaled)).numpy().reshape(-1, 1)
            prob = float(sigmoid.predict_proba(raw_logit)[0, 1])
            fold["predictions"][cand.security.code] = {
                "sequence_last_step": dict(zip(SEQ_FEATURES, win[-1], strict=True)),
                "venue": cand.chosen_venue,
                "baseline": float(ranked.forecast.probability),
                "candidate": prob,
            }

    return folds, param_count


def run_gru_vs_lightgbm_experiment(
    plan: TrialPlan,
    screens: dict[date, MarketScreen],
    reviews: list[tuple[Decision, Review | None]],
    *,
    as_of: datetime,
    seed: int = 7,
    hidden_size: int = 8,
    epochs: int = 25,
    determinism_atol: float = 1e-7,
    budget: TrainingBudget | None = None,
) -> GruExperimentReport:
    """Run seeded PyTorch GRU vs matched LightGBM baseline inside the bounded CPU training harness."""
    seq_rows = build_sequence_samples(plan)
    holder: dict[str, object] = {}

    def _workload(monitor: BudgetMonitor, _torch) -> dict[str, float | int | str | None]:
        folds_a, p_cnt = walk_forward_gru(
            plan, seq_rows, screens,
            seed=seed, hidden_size=hidden_size, epochs=epochs, monitor=monitor,
        )
        folds_b, _ = walk_forward_gru(
            plan, seq_rows, screens,
            seed=seed, hidden_size=hidden_size, epochs=epochs, monitor=monitor,
        )
        # Perturb all labels and sequence windows with target_end >= test_sessions[0] to prove zero future leakage
        t0_day = plan.test_sessions[0]
        perturbed_seq = [
            SequenceRow(
                session=r.session,
                code=r.code,
                window=tuple((a + 999.0, b - 999.0, c * -10.0, d + 500.0) for a, b, c, d in r.window),
                target_end=r.target_end,
                known_at=r.known_at,
                rose=(not r.rose if r.rose is not None else None),
            )
            if r.target_end >= t0_day else r
            for r in seq_rows
        ]
        folds_leak, _ = walk_forward_gru(
            plan, perturbed_seq[::-1], screens,
            seed=seed, hidden_size=hidden_size, epochs=epochs, monitor=monitor,
        )
        diffs = [
            abs(folds_a[i]["predictions"][c]["candidate"] - folds_b[i]["predictions"][c]["candidate"])
            for i in range(len(folds_a))
            for c in folds_a[i]["predictions"]
        ]
        max_diff = max(diffs) if diffs else 0.0
        leak_ok = (folds_a[0] == folds_leak[0])
        holder["folds"] = folds_a
        holder["param_count"] = p_cnt
        holder["max_diff"] = max_diff
        holder["leak_ok"] = leak_ok
        return {
            "parameter_count": p_cnt,
            "rerun_max_abs_diff": max_diff,
        }

    active_budget = budget or TrainingBudget(max_steps=max(500, epochs * len(plan.test_sessions) * 4))
    receipt: TrainingJobReceipt = run_bounded_cpu_job(
        job_id=f"gru-{plan.trial_id}-s{seed}",
        seed=seed,
        budget=active_budget,
        environ={},
        workload=_workload,
    )
    if receipt.status != "completed":
        raise ValidationError(f"GRU training did not complete within budget: {receipt.status} ({receipt.stop_reason})")

    gru_folds: list[dict] = holder["folds"]  # type: ignore[assignment]
    param_count = int(holder["param_count"])  # type: ignore[arg-type]
    max_diff = float(holder["max_diff"])  # type: ignore[arg-type]
    leak_ok = bool(holder["leak_ok"])

    # Matched LightGBM baseline on identical test_sessions and reviews
    lgbm_plan = plan.model_copy(update={"candidate": "lightgbm-sigmoid-v1"})
    lgbm_rows = training_sample(lgbm_plan)
    lgbm_folds = walk_forward(lgbm_plan, lgbm_rows, screens)

    gru_scored = score_forecasts(plan, gru_folds, reviews, as_of=as_of)
    lgbm_scored = score_forecasts(lgbm_plan, lgbm_folds, reviews, as_of=as_of)

    freq_brier = gru_scored["brier"]["baseline"]
    gru_brier = gru_scored["brier"]["candidate"]
    lgbm_brier = lgbm_scored["brier"]["candidate"]
    gain_vs_lgbm = (lgbm_brier - gru_brier) if (lgbm_brier is not None and gru_brier is not None) else None
    ci_raw = gru_scored["gain_interval_95"]
    ci_tuple = (float(ci_raw[0]), float(ci_raw[1])) if ci_raw is not None else None

    report_id = market_digest((
        "gru-challenger-card.v1",
        plan.digest(),
        seed,
        hidden_size,
        epochs,
        as_of.isoformat(),
        [f["fit_id"] for f in gru_folds if "fit_id" in f],
        receipt.receipt_id,
    ))
    return GruExperimentReport(
        report_id=report_id,
        trial_id=plan.trial_id,
        seed=seed,
        sequence_length=SEQ_LEN,
        hidden_size=hidden_size,
        epochs=epochs,
        parameter_count=param_count,
        preregistered_determinism_atol=determinism_atol,
        observed_rerun_max_abs_diff=max_diff,
        deterministic_within_tolerance=(max_diff <= determinism_atol),
        leakage_check_passed=leak_ok,
        as_of=as_of,
        paired_count=gru_scored["paired"],
        minimum_pairs=plan.minimum_pairs,
        frequency_brier=freq_brier,
        lightgbm_brier=lgbm_brier,
        gru_brier=gru_brier,
        gru_vs_lightgbm_brier_gain=gain_vs_lgbm,
        gru_vs_frequency_gain_ci_95=ci_tuple,
        folds=gru_folds,
        job_receipt=receipt.model_dump(mode="json"),
    )
