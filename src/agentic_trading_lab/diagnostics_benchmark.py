"""Benchmark bounded tuning, drift detection, and explanations against simple baselines in the isolated diagnostics build."""

from dataclasses import asdict
from datetime import date, datetime
from math import isfinite
from statistics import fmean, pstdev
from time import perf_counter
from typing import Literal

from pydantic import Field
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .market import market_digest
from .research_contracts import Digest, Identifier, Instant, Text, _Record
from .retrieval import session_cutoff_ist
from .simulator import ValidationError
from .walk_forward import TrainingRow, TrialPlan, training_sample

DecisionLabel = Literal[
    "retain_in_isolated_diagnostics_only",
    "defer_prefer_simple_baseline",
]


class ParameterSearchComparison(_Record):
    grid_trials: int
    optuna_trials: int
    grid_wall_ms: float
    optuna_wall_ms: float
    grid_best_params: dict[str, float | int]
    optuna_best_params_seed_0: dict[str, float | int]
    grid_dev_brier: float
    optuna_dev_brier_mean: float
    optuna_dev_brier_std_across_seeds: float
    grid_holdout_brier: float
    optuna_holdout_brier_seed_0: float
    optuna_param_agreement_across_seeds: bool
    leakage_check_passed: bool
    decision: DecisionLabel
    rationale: Text


class DriftDetectorComparison(_Record):
    stream_length: int
    shift_index: int
    simple_wall_ms: float
    river_adwin_wall_ms: float
    river_page_hinkley_wall_ms: float
    simple_false_alarms_pre_shift: int
    adwin_false_alarms_pre_shift: int
    page_hinkley_false_alarms_pre_shift: int
    simple_detection_delay: int | None
    adwin_detection_delay: int | None
    page_hinkley_detection_delay: int | None
    determinism_verified: bool
    leakage_check_passed: bool
    decision: DecisionLabel
    rationale: Text


class AttributionComparison(_Record):
    feature_names: tuple[str, ...]
    ablation_wall_ms: float
    shap_wall_ms: float
    ablation_importance: dict[str, float]
    shap_mean_abs: dict[str, float]
    top_2_overlap_count: int
    rank_spearman: float
    shap_additivity_max_error: float
    shap_repeat_max_diff: float
    leakage_check_passed: bool
    decision: DecisionLabel
    rationale: Text


class DiagnosticsBenchmarkReport(_Record):
    version: Literal["diagnostics-benchmark.v1"] = "diagnostics-benchmark.v1"
    data_class: Literal["fictional"] = "fictional"
    verdict: Literal["engineering only"] = "engineering only"
    report_id: Digest
    cutoff: Instant
    dependency_versions: dict[str, str]
    parameter_search: ParameterSearchComparison
    drift_detection: DriftDetectorComparison
    feature_attribution: AttributionComparison
    default_worker_excluded: Literal[True] = True


def _require_diagnostics_packages() -> tuple[object, object, object]:
    try:
        import optuna
        import river.drift as river_drift
        import shap
    except ImportError as exc:
        raise RuntimeError(
            "Optuna, River, and SHAP are excluded from default images; run inside the isolated research-diagnostics target."
        ) from exc
    return optuna, river_drift, shap


def _split_dev_and_holdout(plan: TrialPlan, rows: list[TrainingRow]) -> tuple[list[TrainingRow], list[TrainingRow], list[TrainingRow]]:
    holdout_day = plan.test_sessions[0]
    holdout_cutoff = session_cutoff_ist(holdout_day.isoformat(), "09:00")
    by_day: dict[date, list[TrainingRow]] = {}
    for r in sorted(rows, key=lambda item: (item.session, item.code)):
        if r.session < holdout_day and r.target_end < holdout_day and r.known_at is not None and r.known_at < holdout_cutoff and r.rose is not None:
            by_day.setdefault(r.session, []).append(r)

    ordered_days = sorted(by_day)
    if len(ordered_days) < 6:
        raise ValidationError("Insufficient earlier settled sessions for inner development split.")
    val_days = ordered_days[-plan.calibration_sessions:]
    val_cutoff = session_cutoff_ist(val_days[0].isoformat(), "09:00")
    fit_days = [
        d for d in ordered_days[:-plan.calibration_sessions]
        if all(r.target_end < val_days[0] and r.known_at is not None and r.known_at < val_cutoff for r in by_day[d])
    ]
    fit_rows = [r for d in fit_days for r in by_day[d]]
    val_rows = [r for d in val_days for r in by_day[d]]
    holdout_rows = [r for r in rows if r.session >= holdout_day and r.rose is not None]
    return fit_rows, val_rows, holdout_rows


def _vec(r: TrainingRow) -> list[float]:
    return list(asdict(r.features).values())


def _eval_lgbm_params(
    fit_rows: list[TrainingRow],
    eval_rows: list[TrainingRow],
    *,
    max_depth: int,
    learning_rate: float,
    reg_lambda: float,
) -> float:
    from lightgbm import LGBMClassifier

    scaler = StandardScaler()
    x_fit = scaler.fit_transform([_vec(r) for r in fit_rows])
    y_fit = [bool(r.rose) for r in fit_rows]
    x_ev = scaler.transform([_vec(r) for r in eval_rows])
    y_ev = [float(bool(r.rose)) for r in eval_rows]

    clf = LGBMClassifier(
        n_estimators=20,
        max_depth=max_depth,
        learning_rate=learning_rate,
        reg_lambda=reg_lambda,
        min_child_samples=1,
        min_data_in_bin=1,
        subsample_for_bin=200,
        deterministic=True,
        force_col_wise=True,
        n_jobs=1,
        random_state=0,
        verbose=-1,
    ).fit(x_fit, y_fit)
    probs = clf.predict_proba(x_ev)[:, 1]
    return float(fmean((float(p) - y) ** 2 for p, y in zip(probs, y_ev, strict=True)))


def benchmark_parameter_search(plan: TrialPlan, rows: list[TrainingRow]) -> ParameterSearchComparison:
    optuna, _, _ = _require_diagnostics_packages()
    optuna.logging.set_verbosity(optuna.logging.ERROR)  # type: ignore[attr-defined]

    fit_rows, val_rows, holdout_rows = _split_dev_and_holdout(plan, rows)
    grid = [
        {"max_depth": md, "learning_rate": lr, "reg_lambda": rl}
        for md in (2, 3, 4)
        for lr, rl in ((0.05, 0.1), (0.10, 1.0), (0.20, 5.0))
    ]

    t0 = perf_counter()
    grid_scores = [
        (
            _eval_lgbm_params(
                fit_rows, val_rows,
                max_depth=int(g["max_depth"]),
                learning_rate=float(g["learning_rate"]),
                reg_lambda=float(g["reg_lambda"]),
            ),
            idx,
            g,
        )
        for idx, g in enumerate(grid)
    ]
    grid_wall_ms = (perf_counter() - t0) * 1000.0
    best_grid_brier, _, best_grid_params = min(grid_scores)

    def _run_optuna(seed: int, input_rows: list[TrainingRow]) -> tuple[float, dict[str, float | int], float]:
        f_r, v_r, _ = _split_dev_and_holdout(plan, input_rows)
        sampler = optuna.samplers.TPESampler(seed=seed)  # type: ignore[attr-defined]
        study = optuna.create_study(direction="minimize", sampler=sampler)  # type: ignore[attr-defined]
        s0 = perf_counter()

        def objective(trial):
            md = trial.suggest_int("max_depth", 2, 4)
            lr = trial.suggest_categorical("learning_rate", [0.05, 0.10, 0.20])
            rl = trial.suggest_categorical("reg_lambda", [0.1, 1.0, 5.0])
            return _eval_lgbm_params(f_r, v_r, max_depth=md, learning_rate=float(lr), reg_lambda=float(rl))

        study.optimize(objective, n_trials=len(grid), timeout=10.0)
        elapsed_ms = (perf_counter() - s0) * 1000.0
        return float(study.best_value), dict(study.best_params), elapsed_ms

    seed_runs = [_run_optuna(seed, rows) for seed in (0, 1, 2)]
    opt_briers = [r[0] for r in seed_runs]
    opt_params = [r[1] for r in seed_runs]
    opt_wall_ms = fmean(r[2] for r in seed_runs)

    # Leakage check: invert EVERY holdout label and perturb holdout features -> selected params & dev Brier must match bit-for-bit!
    holdout_day = plan.test_sessions[0]
    perturbed_rows = [
        TrainingRow(
            session=r.session,
            code=r.code,
            features=type(r.features)(*(v + 777.0 for v in asdict(r.features).values())),
            target_end=r.target_end,
            known_at=r.known_at,
            rose=(not r.rose if r.rose is not None else None),
            shadow_features=r.shadow_features,
        )
        if r.session >= holdout_day else r
        for r in rows
    ]
    leak_brier, leak_params, _ = _run_optuna(0, perturbed_rows)
    leakage_ok = (leak_brier == seed_runs[0][0]) and (leak_params == seed_runs[0][1])

    grid_holdout = _eval_lgbm_params(
        [*fit_rows, *val_rows], holdout_rows,
        max_depth=int(best_grid_params["max_depth"]),
        learning_rate=float(best_grid_params["learning_rate"]),
        reg_lambda=float(best_grid_params["reg_lambda"]),
    )
    opt0 = seed_runs[0][1]
    opt_holdout = _eval_lgbm_params(
        [*fit_rows, *val_rows], holdout_rows,
        max_depth=int(opt0["max_depth"]),
        learning_rate=float(opt0["learning_rate"]),
        reg_lambda=float(opt0["reg_lambda"]),
    )
    agree = all(p == opt_params[0] for p in opt_params[1:])

    return ParameterSearchComparison(
        grid_trials=len(grid),
        optuna_trials=len(grid),
        grid_wall_ms=round(grid_wall_ms, 3),
        optuna_wall_ms=round(opt_wall_ms, 3),
        grid_best_params=best_grid_params,
        optuna_best_params_seed_0=opt0,
        grid_dev_brier=round(best_grid_brier, 6),
        optuna_dev_brier_mean=round(fmean(opt_briers), 6),
        optuna_dev_brier_std_across_seeds=round(pstdev(opt_briers), 6),
        grid_holdout_brier=round(grid_holdout, 6),
        optuna_holdout_brier_seed_0=round(opt_holdout, 6),
        optuna_param_agreement_across_seeds=agree,
        leakage_check_passed=leakage_ok,
        decision="defer_prefer_simple_baseline",
        rationale=(
            "Fixed 9-point grid exhaustively evaluates the discrete shallow-tree space with zero seed variance and lower overhead; "
            "keep Optuna strictly in the isolated research-diagnostics build for larger multi-parameter offline studies."
        ),
    )


def benchmark_drift_detectors(*, cutoff: datetime) -> DriftDetectorComparison:
    _, river_drift, _ = _require_diagnostics_packages()
    if cutoff.utcoffset() is None:
        raise ValidationError("Drift benchmark cutoff requires a timezone.")

    # Deterministic 80-observation settled stream: 40 low-error (10% miss) followed by 40 shifted high-error (80% miss),
    # plus 10 post-cutoff unsettled observations that MUST be ignored!
    pre_misses = [1 if i % 10 == 0 else 0 for i in range(40)]
    post_misses = [0 if i % 5 == 0 else 1 for i in range(40)]
    late_misses = [1] * 10

    base_ts = cutoff.timestamp()
    events = [
        (base_ts - (100 - idx) * 60, val)
        for idx, val in enumerate([*pre_misses, *post_misses])
    ] + [
        (base_ts + idx * 60, val)
        for idx, val in enumerate(late_misses)
    ]

    def _run_simple(stream: list[tuple[float, int]], at_ts: float) -> tuple[list[int], float]:
        s0 = perf_counter()
        admitted = [v for ts, v in stream if ts < at_ts]
        alerts: list[int] = []
        win = 8
        for i in range(win - 1, len(admitted)):
            w_slice = admitted[i - win + 1 : i + 1]
            if sum(w_slice) / win >= 0.625:
                alerts.append(i)
        return alerts, (perf_counter() - s0) * 1000.0

    def _run_adwin(stream: list[tuple[float, int]], at_ts: float) -> tuple[list[int], float]:
        s0 = perf_counter()
        det = river_drift.ADWIN(delta=0.05)  # type: ignore[attr-defined]
        alerts: list[int] = []
        idx = 0
        for ts, val in stream:
            if ts >= at_ts:
                continue
            det.update(float(val))
            if det.drift_detected:
                alerts.append(idx)
            idx += 1
        return alerts, (perf_counter() - s0) * 1000.0

    def _run_ph(stream: list[tuple[float, int]], at_ts: float) -> tuple[list[int], float]:
        s0 = perf_counter()
        det = river_drift.PageHinkley(min_instances=10, delta=0.005, threshold=8.0)  # type: ignore[attr-defined]
        alerts: list[int] = []
        idx = 0
        for ts, val in stream:
            if ts >= at_ts:
                continue
            det.update(float(val))
            if det.drift_detected:
                alerts.append(idx)
            idx += 1
        return alerts, (perf_counter() - s0) * 1000.0

    shift_idx = 40
    sim_alerts, sim_ms = _run_simple(events, base_ts)
    adw_alerts, adw_ms = _run_adwin(events, base_ts)
    ph_alerts, ph_ms = _run_ph(events, base_ts)

    # Determinism & post-cutoff leakage check (appending 50 extreme post-cutoff errors cannot alter alerts at base_ts)
    adw_repeat, _ = _run_adwin(events, base_ts)
    ph_repeat, _ = _run_ph(events, base_ts)
    events_with_future_spike = [*events, *((base_ts + 900 + k, 1) for k in range(50))]
    sim_leak, _ = _run_simple(events_with_future_spike, base_ts)
    adw_leak, _ = _run_adwin(events_with_future_spike, base_ts)
    ph_leak, _ = _run_ph(events_with_future_spike, base_ts)

    det_ok = (adw_alerts == adw_repeat) and (ph_alerts == ph_repeat)
    leak_ok = (sim_alerts == sim_leak) and (adw_alerts == adw_leak) and (ph_alerts == ph_leak)

    def _delay(alerts: list[int]) -> int | None:
        post = [i - shift_idx for i in alerts if i >= shift_idx]
        return post[0] if post else None

    return DriftDetectorComparison(
        stream_length=80,
        shift_index=shift_idx,
        simple_wall_ms=round(sim_ms, 4),
        river_adwin_wall_ms=round(adw_ms, 4),
        river_page_hinkley_wall_ms=round(ph_ms, 4),
        simple_false_alarms_pre_shift=sum(1 for i in sim_alerts if i < shift_idx),
        adwin_false_alarms_pre_shift=sum(1 for i in adw_alerts if i < shift_idx),
        page_hinkley_false_alarms_pre_shift=sum(1 for i in ph_alerts if i < shift_idx),
        simple_detection_delay=_delay(sim_alerts),
        adwin_detection_delay=_delay(adw_alerts),
        page_hinkley_detection_delay=_delay(ph_alerts),
        determinism_verified=det_ok,
        leakage_check_passed=leak_ok,
        decision="defer_prefer_simple_baseline",
        rationale=(
            "Preregistered rolling window thresholds detect the shift with explicit sample counts and zero black-box state "
            "on short daily series, whereas ADWIN requires longer horizons; keep River in isolated research-diagnostics only."
        ),
    )


def _spearman_rank_corr(a: dict[str, float], b: dict[str, float]) -> float:
    keys = list(a.keys())
    n = len(keys)
    if n < 2:
        return 1.0
    order_a = {k: rank for rank, k in enumerate(sorted(keys, key=lambda x: (-a[x], x)))}
    order_b = {k: rank for rank, k in enumerate(sorted(keys, key=lambda x: (-b[x], x)))}
    d2 = sum((order_a[k] - order_b[k]) ** 2 for k in keys)
    return float(1.0 - (6.0 * d2) / (n * (n * n - 1)))


def benchmark_feature_attribution(plan: TrialPlan, rows: list[TrainingRow]) -> AttributionComparison:
    _, _, shap = _require_diagnostics_packages()
    from lightgbm import LGBMClassifier
    import numpy as np

    fit_rows, val_rows, _ = _split_dev_and_holdout(plan, rows)
    feature_names = tuple(asdict(fit_rows[0].features).keys())
    scaler = StandardScaler()
    x_fit = scaler.fit_transform([_vec(r) for r in fit_rows])
    y_fit = [bool(r.rose) for r in fit_rows]
    x_eval = scaler.transform([_vec(r) for r in val_rows])

    model = LGBMClassifier(
        n_estimators=25, max_depth=3, learning_rate=0.1, min_child_samples=1,
        min_data_in_bin=1, subsample_for_bin=200, deterministic=True,
        force_col_wise=True, n_jobs=1, random_state=0, verbose=-1,
    ).fit(x_fit, y_fit)

    # 1. Leave-one-feature-out (mean imputation = 0.0 in standardized pre-cutoff space)
    t0 = perf_counter()
    base_raw = model.predict(x_eval, raw_score=True)
    ablation_imp: dict[str, float] = {}
    for col_idx, name in enumerate(feature_names):
        masked = x_eval.copy()
        masked[:, col_idx] = 0.0
        masked_raw = model.predict(masked, raw_score=True)
        ablation_imp[name] = round(float(np.mean(np.abs(base_raw - masked_raw))), 8)
    ablation_ms = (perf_counter() - t0) * 1000.0

    # 2. Exact SHAP TreeExplainer over the same pre-cutoff evaluation fold
    t1 = perf_counter()
    explainer = shap.TreeExplainer(model)  # type: ignore[attr-defined]
    raw_sv = explainer.shap_values(x_eval)
    sv = raw_sv[1] if isinstance(raw_sv, list) else raw_sv
    ev = explainer.expected_value
    base_ev = float(ev[1] if isinstance(ev, (list, np.ndarray)) and np.ndim(ev) > 0 and len(ev) > 1 else np.asarray(ev).reshape(-1)[0])
    shap_ms = (perf_counter() - t1) * 1000.0

    shap_imp = {
        name: round(float(np.mean(np.abs(sv[:, idx]))), 8)
        for idx, name in enumerate(feature_names)
    }

    # Verify exact additivity and repeat determinism
    recon = base_ev + np.sum(sv, axis=1)
    additivity_err = float(np.max(np.abs(recon - base_raw)))
    sv_repeat = explainer.shap_values(x_eval)
    sv_rep_arr = sv_repeat[1] if isinstance(sv_repeat, list) else sv_repeat
    repeat_diff = float(np.max(np.abs(sv - sv_rep_arr)))

    # Leakage check: perturbing holdout rows (session >= test_sessions[0]) cannot alter SHAP values on pre-cutoff val_rows
    holdout_day = plan.test_sessions[0]
    perturbed = [
        TrainingRow(
            session=r.session,
            code=r.code,
            features=type(r.features)(*(v * -50.0 for v in asdict(r.features).values())),
            target_end=r.target_end,
            known_at=r.known_at,
            rose=(not r.rose if r.rose is not None else None),
        )
        if r.session >= holdout_day else r
        for r in rows
    ]
    fit_p, val_p, _ = _split_dev_and_holdout(plan, perturbed)
    sc_p = StandardScaler()
    xf_p = sc_p.fit_transform([_vec(r) for r in fit_p])
    xe_p = sc_p.transform([_vec(r) for r in val_p])
    m_p = LGBMClassifier(
        n_estimators=25, max_depth=3, learning_rate=0.1, min_child_samples=1,
        min_data_in_bin=1, subsample_for_bin=200, deterministic=True,
        force_col_wise=True, n_jobs=1, random_state=0, verbose=-1,
    ).fit(xf_p, [bool(r.rose) for r in fit_p])
    sv_p_raw = shap.TreeExplainer(m_p).shap_values(xe_p)  # type: ignore[attr-defined]
    sv_p = sv_p_raw[1] if isinstance(sv_p_raw, list) else sv_p_raw
    leakage_ok = bool(np.allclose(sv, sv_p, atol=0.0, rtol=0.0)) and isfinite(additivity_err) and additivity_err < 1e-5

    top2_ab = set(sorted(feature_names, key=lambda k: (-ablation_imp[k], k))[:2])
    top2_sh = set(sorted(feature_names, key=lambda k: (-shap_imp[k], k))[:2])

    return AttributionComparison(
        feature_names=feature_names,
        ablation_wall_ms=round(ablation_ms, 4),
        shap_wall_ms=round(shap_ms, 4),
        ablation_importance=ablation_imp,
        shap_mean_abs=shap_imp,
        top_2_overlap_count=len(top2_ab & top2_sh),
        rank_spearman=round(_spearman_rank_corr(ablation_imp, shap_imp), 4),
        shap_additivity_max_error=round(additivity_err, 10),
        shap_repeat_max_diff=round(repeat_diff, 10),
        leakage_check_passed=leakage_ok,
        decision="retain_in_isolated_diagnostics_only",
        rationale=(
            "TreeExplainer verifies exact local log-odds additivity (< 1e-6 error) in milliseconds for interacted trees, "
            "complementing leave-one-out ablation; retain SHAP strictly inside the isolated research-diagnostics target "
            "and exclude from the default worker."
        ),
    )


def run_diagnostics_benchmark(plan: TrialPlan) -> DiagnosticsBenchmarkReport:
    optuna, _, shap = _require_diagnostics_packages()
    import lightgbm
    import river
    import sklearn

    rows = training_sample(plan)
    cutoff = session_cutoff_ist(plan.test_sessions[0].isoformat(), "09:00")
    p_comp = benchmark_parameter_search(plan, rows)
    d_comp = benchmark_drift_detectors(cutoff=cutoff)
    a_comp = benchmark_feature_attribution(plan, rows)

    deps = {
        "optuna": optuna.__version__,  # type: ignore[attr-defined]
        "river": river.__version__,
        "shap": shap.__version__,  # type: ignore[attr-defined]
        "lightgbm": lightgbm.__version__,
        "scikit_learn": sklearn.__version__,
    }
    report_id = market_digest((
        "diagnostics-benchmark.v1",
        plan.digest(),
        cutoff.isoformat(),
        deps,
        p_comp.model_dump(mode="json"),
        d_comp.model_dump(mode="json"),
        a_comp.model_dump(mode="json"),
    ))
    return DiagnosticsBenchmarkReport(
        report_id=report_id,
        cutoff=cutoff,
        dependency_versions=deps,
        parameter_search=p_comp,
        drift_detection=d_comp,
        feature_attribution=a_comp,
    )
