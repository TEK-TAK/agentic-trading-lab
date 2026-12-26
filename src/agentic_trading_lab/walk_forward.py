"""Chronological, fictional policy trials. No fitted model is installed in the worker."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from math import prod
from statistics import fmean, pstdev
from typing import Literal, Self

import sklearn
from pydantic import Field, model_serializer, model_validator
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .exposure_graph import RelationshipPack, build_exposure_graph
from .fictional_market import A, B, C, D, E, F, SESSIONS, market_day
from .fundamental_features import FundamentalMacroPack, normalize_pct
from .market import NOTIONAL_INR, MarketScreen, Move, market_digest, screen_market
from .offline_research import Indicators, indicators
from .research_contracts import Identifier, Probability, Text, _Contract, _Record
from .retrieval import session_cutoff_ist
from .simulator import ValidationError

SHADOW_FEATURE_FAMILIES = (
    "market_breadth_v1",
    "fundamental_exposure_v1",
    "exposure_graph_v1",
    "regime_anomaly_v1",
)
ShadowFeatureFamily = Literal[
    "market_breadth_v1",
    "fundamental_exposure_v1",
    "exposure_graph_v1",
    "regime_anomaly_v1",
]
_SECURITIES = (A, B, C, D, E, F)
ISSUER_BY_CODE = {sec.code: sec.issuer for sec in _SECURITIES}


class BookRef(_Record):
    experiment_id: Identifier
    book_id: Identifier


class TrialPlan(_Contract):
    trial_id: Identifier
    hypothesis: Text
    data_class: Literal["fictional", "historical"]
    universe: tuple[Identifier, ...] = Field(min_length=1)
    market: Literal["BOTH", "NSE", "BSE"]
    incumbent: BookRef
    challenger: BookRef
    baseline: Literal["fictional-frequency-20-v1"]
    candidate: Literal["scaled-logistic-sigmoid-v1", "lightgbm-sigmoid-v1"]
    features: Literal["five-session-indicators-v1"]
    shadow_feature_family: ShadowFeatureFamily | None = None
    training_start: date
    calibration_sessions: int = Field(ge=1)
    test_sessions: tuple[date, ...] = Field(min_length=1)
    minimum_pairs: int = Field(gt=0)
    minimum_band_count: int = Field(gt=0)
    bands: tuple[Probability, ...] = Field(min_length=2)
    uncertainty: Literal["paired-session-bootstrap"]
    max_drawdown: Probability
    min_brier_gain: Probability
    cash_start: Decimal = Field(gt=0)
    holding_code: Identifier
    holding_venue: Literal["NSE", "BSE"]
    cost_assumptions: Text
    stress_multipliers: tuple[Decimal, ...] = Field(min_length=1)
    authorization_id: Identifier | None = None
    reader_mode: Literal["mock", "live_llm"] | None = None
    incumbent_prompt: Identifier | None = None
    challenger_prompt: Identifier | None = None

    @model_validator(mode="after")
    def validate_comparison(self) -> Self:
        if self.incumbent == self.challenger or len(set(self.universe)) != len(self.universe):
            raise ValueError("Use different books and a unique eligible universe.")
        if (self.data_class == "historical") != (self.authorization_id is not None):
            raise ValueError("Historical trials require authorization_id; fictional trials must omit it.")
        if self.data_class == "fictional":
            if any(code not in {"A", "B", "C", "D"} for code in self.universe):
                raise ValueError("Fictional trials must use the fictional A-D universe.")
            if any(day.isoformat() not in SESSIONS for day in self.test_sessions):
                raise ValueError("Use ordered fictional test sessions after training.")
        if (self.training_start >= self.test_sessions[0]
                or self.test_sessions != tuple(sorted(set(self.test_sessions)))):
            raise ValueError("Use ordered test sessions after training.")
        if (self.incumbent_prompt is None) != (self.challenger_prompt is None):
            raise ValueError("Specify both incumbent_prompt and challenger_prompt or neither.")
        if self.bands != tuple(sorted(set(self.bands))) or self.bands[0] != 0 or self.bands[-1] != 1:
            raise ValueError("Probability bands must increase from zero to one.")
        if any(cost < 1 for cost in self.stress_multipliers) or max(self.stress_multipliers) <= 1:
            raise ValueError("Include a higher-cost stress, not a discount.")
        if self.holding_code not in self.universe or self.market not in ("BOTH", self.holding_venue):
            raise ValueError("Holding benchmark is outside the eligible scope.")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        for key in (
            "authorization_id",
            "reader_mode",
            "incumbent_prompt",
            "challenger_prompt",
            "shadow_feature_family",
        ):
            if getattr(self, key) is None:
                data.pop(key, None)
        return data


def shadow_features_at_cutoff(
    family: ShadowFeatureFamily | None,
    *,
    code: str,
    moves: tuple[Move, ...],
    universe_moves: dict[str, tuple[Move, ...]],
    market_moves: tuple[Move, ...],
    cutoff: datetime,
    fundamentals_pack: FundamentalMacroPack | None = None,
    relationships: RelationshipPack | None = None,
) -> tuple[tuple[str, float], ...]:
    """Compute a single leak-free shadow feature family strictly before cutoff."""
    if family is None:
        return ()

    eligible_own = [m for m in moves if m.end_session < cutoff.date() and m.known_at < cutoff]
    if not eligible_own:
        raise ValidationError(f"No settled moves strictly before cutoff for {code}.")
    prev_day = eligible_own[-1].end_session

    if family == "market_breadth_v1":
        prior_signs: list[bool] = []
        for series_moves in universe_moves.values():
            m_last = next(
                (m for m in reversed(series_moves) if m.end_session == prev_day and m.known_at < cutoff),
                None,
            )
            if m_last is not None:
                prior_signs.append(m_last.change_inr > 0)
        breadth_share = sum(prior_signs) / len(prior_signs) if prior_signs else 0.0

        win5 = [m.end_session for m in eligible_own[-5:]]
        mkt_map = {
            m.end_session: float(m.change_inr / NOTIONAL_INR)
            for m in market_moves
            if m.end_session < cutoff.date() and m.known_at < cutoff
        }
        if len(win5) == 5 and all(d in mkt_map for d in win5):
            own_g = prod(1.0 + float(m.change_inr / NOTIONAL_INR) for m in eligible_own[-5:])
            mkt_g = prod(1.0 + mkt_map[d] for d in win5)
            mkt_known = 1.0
            mkt_excess = 100.0 * (own_g - mkt_g)
        else:
            mkt_known = 0.0
            mkt_excess = 0.0
        return (
            ("breadth_advancing_share", float(breadth_share)),
            ("market_benchmark_known", mkt_known),
            ("market_excess_5_pct", float(mkt_excess)),
        )

    if family == "fundamental_exposure_v1":
        issuer = ISSUER_BY_CODE.get(code, code)
        fuel_known = 0.0
        fuel_ratio = 0.0
        fx_known = 0.0
        if fundamentals_pack is not None:
            admitted = [
                f for f in fundamentals_pack.fundamentals
                if f.issuer == issuer and f.kind == "reported"
                and f.published_at < cutoff and f.received_at < cutoff and f.available_from < cutoff
            ]
            if admitted:
                admitted.sort(key=lambda r: (r.period_end, r.revision, r.available_from))
                latest_f = admitted[-1]
                if latest_f.fuel_hedge is not None and latest_f.fuel_hedge.value is not None:
                    fh, _ = normalize_pct(latest_f.fuel_hedge.value, latest_f.fuel_hedge.unit)
                    if fh is not None and Decimal("0") <= fh <= Decimal("100"):
                        fuel_known = 1.0
                        fuel_ratio = float(fh) / 100.0
                if latest_f.fx_hedge is not None and latest_f.fx_hedge.value is not None:
                    fxh, _ = normalize_pct(latest_f.fx_hedge.value, latest_f.fx_hedge.unit)
                    if fxh is not None and Decimal("0") <= fxh <= Decimal("100"):
                        fx_known = 1.0
        return (
            ("fuel_hedge_known", fuel_known),
            ("fuel_hedge_ratio", fuel_ratio),
            ("fx_hedge_known", fx_known),
        )

    if family == "exposure_graph_v1":
        graph = build_exposure_graph(relationships, cutoff) if relationships is not None else None
        return (
            ("direct_oil_sensitivity", graph.factor_sensitivity("oil", code) if graph else 0.0),
            ("direct_fx_sensitivity", graph.factor_sensitivity("usdinr", code) if graph else 0.0),
        )

    if family == "regime_anomaly_v1":
        recent5 = [100.0 * float(m.change_inr / NOTIONAL_INR) for m in eligible_own[-5:]]
        if len(recent5) >= 5:
            base4 = recent5[:-1]
            sigma = pstdev(base4)
            z_val = (recent5[-1] - fmean(base4)) / sigma if sigma > 1e-12 else 0.0
        else:
            z_val = 0.0
        cross_rets: list[float] = []
        for series_moves in universe_moves.values():
            m_last = next(
                (m for m in reversed(series_moves) if m.end_session == prev_day and m.known_at < cutoff),
                None,
            )
            if m_last is not None:
                cross_rets.append(100.0 * float(m_last.change_inr / NOTIONAL_INR))
        disp = pstdev(cross_rets) if len(cross_rets) >= 2 else 0.0
        return (
            ("pre_spike_return_zscore", float(z_val)),
            ("cross_sectional_dispersion_pct", float(disp)),
        )

    raise ValidationError(f"Unsupported shadow_feature_family: {family}")


@dataclass(frozen=True)
class TrainingRow:
    session: date
    code: str
    features: Indicators
    target_end: date
    known_at: datetime | None
    rose: bool | None
    shadow_features: tuple[tuple[str, float], ...] = ()


def training_sample(
    plan: TrialPlan,
    *,
    screens: dict[date, MarketScreen] | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    relationships: RelationshipPack | None = None,
) -> list[TrainingRow]:
    """A label ending at open i cannot contribute to features at the preceding 09:00."""
    if plan.data_class == "fictional":
        history = market_day(plan.test_sessions[-1].isoformat()).history
        sector = tuple(m for m in history if m.series == "sector")
        market_bench = tuple(m for m in history if m.series == "market")
        by_code = {code: tuple(m for m in history if m.series == code) for code in plan.universe}
    else:
        if not screens:
            raise ValidationError("Historical training_sample requires frozen screens.")
        latest_screen = screens[plan.test_sessions[-1]]
        sector = tuple(latest_screen.benchmarks.get("sector", ()))
        market_bench = tuple(latest_screen.benchmarks.get("market", ()))
        by_code = {}
        for row in (*latest_screen.ranked, *latest_screen.excluded):
            code = row.candidate.security.code
            if code in plan.universe:
                by_code[code] = tuple(row.candidate.history)
    rows = []
    for code in plan.universe:
        moves = by_code.get(code, ())
        for i in range(6, len(moves)):
            day = moves[i - 1].end_session
            if day < plan.training_start:
                continue
            cutoff = session_cutoff_ist(day.isoformat(), "09:00")
            prefix_universe = {
                other: tuple(m for m in u_moves if m.end_session < day and m.known_at < cutoff)
                for other, u_moves in by_code.items()
            }
            shadow = shadow_features_at_cutoff(
                plan.shadow_feature_family,
                code=code,
                moves=moves[:i - 1],
                universe_moves=prefix_universe,
                market_moves=market_bench,
                cutoff=cutoff,
                fundamentals_pack=fundamentals_pack,
                relationships=relationships,
            )
            rows.append(TrainingRow(day, code, indicators(moves[:i - 1], sector, cutoff),
                                    moves[i].end_session, moves[i].known_at, moves[i].change_inr > 0, shadow))
    return rows


def _values(features: Indicators, shadow: tuple[tuple[str, float], ...] = ()) -> list[float]:
    return [*asdict(features).values(), *(val for _, val in shadow)]


def _feature_names(features: Indicators, shadow: tuple[tuple[str, float], ...] = ()) -> list[str]:
    return [*asdict(features).keys(), *(name for name, _ in shadow)]


def walk_forward(
    plan: TrialPlan,
    rows: list[TrainingRow],
    screens: dict[date, MarketScreen],
    *,
    fundamentals_pack: FundamentalMacroPack | None = None,
    relationships: RelationshipPack | None = None,
) -> list[dict]:
    """Fit a fresh scaler, model and later sigmoid for each preregistered test date."""
    by_date: dict[date, list[TrainingRow]] = defaultdict(list)
    for row in sorted(rows, key=lambda r: (r.session, r.code)):
        if row.code not in plan.universe or row.session < plan.training_start:
            continue
        if row.target_end <= row.session or (row.known_at and row.known_at.utcoffset() is None):
            raise ValidationError("Invalid target horizon or label availability.")
        if any(other.code == row.code for other in by_date[row.session]):
            raise ValidationError("Duplicate training observation.")
        by_date[row.session].append(row)

    def eligible(group: list[TrainingRow], boundary: date) -> bool:
        at = session_cutoff_ist(boundary.isoformat(), "09:00")
        return all(row.target_end < boundary and row.known_at is not None and row.known_at < at
                   and row.rose is not None for row in group)

    folds = []
    for day in plan.test_sessions:
        screen = screens.get(day)
        if not screen or screen.cutoff != session_cutoff_ist(day.isoformat(), "09:00") or screen.market != plan.market:
            raise ValidationError("A matching frozen screen is required for every registered test date.")
        if screen.model != plan.baseline:
            raise ValidationError("Unexpected baseline forecast version.")
        earlier = [d for d, group in by_date.items() if d < day and eligible(group, day)]
        calibration = earlier[-plan.calibration_sessions:]
        fitting = [d for d in earlier[:-plan.calibration_sessions] if eligible(by_date[d], calibration[0])]
        train = [r for d in fitting for r in by_date[d]]
        calibrate = [r for d in calibration for r in by_date[d]]
        fold = {
            "cutoff": screen.cutoff.isoformat(), "snapshot_hash": screen.snapshot_hash,
            "fit_dates": [d.isoformat() for d in fitting],
            "calibration_dates": [d.isoformat() for d in calibration],
            "purged_dates": sorted(d.isoformat() for d in by_date if d < day and d not in fitting + calibration),
            "predictions": {},
        }
        folds.append(fold)
        if (len(calibration) != plan.calibration_sessions
                or any({r.rose for r in group} != {False, True} for group in (train, calibrate))):
            fold["reason"] = "insufficient settled training or calibration labels"
            continue
        scale = StandardScaler()
        x = scale.fit_transform([_values(r.features, r.shadow_features) for r in train])
        cal_x = scale.transform([_values(r.features, r.shadow_features) for r in calibrate])
        f_names = _feature_names(train[0].features, train[0].shadow_features)
        if plan.candidate == "lightgbm-sigmoid-v1":
            import lightgbm
            from lightgbm import LGBMClassifier

            model = LGBMClassifier(
                n_estimators=25, max_depth=3, learning_rate=0.1, min_child_samples=1,
                min_data_in_bin=1, subsample_for_bin=200, deterministic=True,
                force_col_wise=True, n_jobs=1, random_state=0, verbose=-1,
            ).fit(x, [r.rose for r in train])
            scores = model.predict(cal_x, raw_score=True).reshape(-1, 1)
            sigmoid = LogisticRegression(solver="lbfgs", max_iter=500).fit(scores, [r.rose for r in calibrate])
            fitted = {
                "feature_version": plan.features, "model_version": plan.candidate,
                "training_cutoff": session_cutoff_ist(calibration[0].isoformat(), "09:00").isoformat(),
                "mean": scale.mean_.tolist(), "scale": scale.scale_.tolist(),
                "feature_importances": [int(v) for v in model.feature_importances_.tolist()],
                "booster_sha256": market_digest(model.booster_.model_to_string()),
                "calibration_slope": float(sigmoid.coef_[0, 0]),
                "calibration_intercept": float(sigmoid.intercept_[0]),
            }
            dep_versions = {"scikit_learn": sklearn.__version__, "lightgbm": lightgbm.__version__}
        else:
            model = LogisticRegression(solver="lbfgs", max_iter=500).fit(x, [r.rose for r in train])
            scores = model.decision_function(cal_x).reshape(-1, 1)
            sigmoid = LogisticRegression(solver="lbfgs", max_iter=500).fit(scores, [r.rose for r in calibrate])
            fitted = {
                "feature_version": plan.features, "model_version": plan.candidate,
                "training_cutoff": session_cutoff_ist(calibration[0].isoformat(), "09:00").isoformat(),
                "mean": scale.mean_.tolist(), "scale": scale.scale_.tolist(),
                "coefficients": model.coef_[0].tolist(), "intercept": float(model.intercept_[0]),
                "calibration_slope": float(sigmoid.coef_[0, 0]), "calibration_intercept": float(sigmoid.intercept_[0]),
            }
            dep_versions = {"scikit_learn": sklearn.__version__}
        if plan.shadow_feature_family is not None:
            fitted["shadow_feature_family"] = plan.shadow_feature_family
            fitted["feature_names"] = f_names
            fitted["feature_hash"] = market_digest((plan.features, plan.shadow_feature_family, f_names))
            fitted["random_seed"] = 0
            fitted["dependency_versions"] = dep_versions
        fold["fit"] = fitted
        fold["fit_id"] = market_digest(fitted)
        screen_universe_moves = {
            item.candidate.security.code: item.candidate.history
            for item in (*screen.ranked, *screen.excluded)
            if item.candidate.security.code in plan.universe
        }
        screen_market_moves = tuple(screen.benchmarks.get("market", ()))
        for ranked in screen.ranked:
            candidate = ranked.candidate
            if candidate.security.code not in plan.universe:
                continue
            features = indicators(candidate.history, screen.benchmarks["sector"], screen.cutoff)
            shadow = shadow_features_at_cutoff(
                plan.shadow_feature_family,
                code=candidate.security.code,
                moves=candidate.history,
                universe_moves=screen_universe_moves,
                market_moves=screen_market_moves,
                cutoff=screen.cutoff,
                fundamentals_pack=fundamentals_pack,
                relationships=relationships,
            )
            scaled_feat = scale.transform([_values(features, shadow)])
            if plan.candidate == "lightgbm-sigmoid-v1":
                raw = model.predict(scaled_feat, raw_score=True).reshape(-1, 1)
            else:
                raw = model.decision_function(scaled_feat).reshape(-1, 1)
            pred_features = {**asdict(features), **dict(shadow)}
            fold["predictions"][candidate.security.code] = {
                "features": pred_features, "venue": candidate.chosen_venue,
                "baseline": float(ranked.forecast.probability),
                "candidate": float(sigmoid.predict_proba(raw)[0, 1]),
            }
    return folds


def leave_one_input_out_attribution(
    plan: TrialPlan,
    *,
    fundamentals_pack: FundamentalMacroPack | None = None,
    relationships: RelationshipPack | None = None,
) -> dict[str, object]:
    """Deterministically attribute candidate score and Brier deltas by removing one input at a time."""
    samples = training_sample(plan, fundamentals_pack=fundamentals_pack, relationships=relationships)
    if not samples:
        raise ValidationError("Insufficient training samples for leave-one-input-out attribution.")
    f_names = _feature_names(samples[0].features, samples[0].shadow_features)
    by_date: dict[date, list] = defaultdict(list)
    for row in samples:
        by_date[row.session].append(row)

    def _eligible_group(group: list[TrainingRow], boundary: date) -> bool:
        at = session_cutoff_ist(boundary.isoformat(), "09:00")
        return all(
            row.target_end < boundary and row.known_at is not None and row.known_at < at and row.rose is not None
            for row in group
        )

    def _fit_and_predict_masked(drop_idx: int | None) -> dict[tuple[str, str], tuple[float, bool | None]]:
        preds: dict[tuple[str, str], tuple[float, bool | None]] = {}
        for day in plan.test_sessions:
            screen = screen_market(market_day(day.isoformat()), plan.market)
            earlier = sorted(d for d in by_date if d < day and _eligible_group(by_date[d], day))
            if len(earlier) <= plan.calibration_sessions:
                continue
            calibration = earlier[-plan.calibration_sessions:]
            fitting = [d for d in earlier[:-plan.calibration_sessions] if _eligible_group(by_date[d], calibration[0])]
            train = [r for d in fitting for r in by_date[d]]
            calibrate = [r for d in calibration for r in by_date[d]]
            if len(calibration) != plan.calibration_sessions or any({r.rose for r in g} != {False, True} for g in (train, calibrate)):
                continue

            def _vec(r_feat, r_shad) -> list[float]:
                vals = list(_values(r_feat, r_shad))
                if drop_idx is not None:
                    vals.pop(drop_idx)
                return vals

            scale = StandardScaler()
            x_tr = scale.fit_transform([_vec(r.features, r.shadow_features) for r in train])
            x_cal = scale.transform([_vec(r.features, r.shadow_features) for r in calibrate])
            if plan.candidate == "lightgbm-sigmoid-v1":
                from lightgbm import LGBMClassifier

                clf = LGBMClassifier(
                    n_estimators=25, max_depth=3, learning_rate=0.1, min_child_samples=1,
                    min_data_in_bin=1, subsample_for_bin=200, deterministic=True,
                    force_col_wise=True, n_jobs=1, random_state=0, verbose=-1,
                ).fit(x_tr, [r.rose for r in train])
                cal_raw = clf.predict(x_cal, raw_score=True).reshape(-1, 1)
            else:
                clf = LogisticRegression(solver="lbfgs", max_iter=500).fit(x_tr, [r.rose for r in train])
                cal_raw = clf.decision_function(x_cal).reshape(-1, 1)
            sig = LogisticRegression(solver="lbfgs", max_iter=500).fit(cal_raw, [r.rose for r in calibrate])

            settled_lookup = {r.code: r.rose for r in by_date.get(day, ())}
            u_moves = {
                item.candidate.security.code: item.candidate.history
                for item in (*screen.ranked, *screen.excluded)
                if item.candidate.security.code in plan.universe
            }
            m_moves = tuple(screen.benchmarks.get("market", ()))
            for ranked in screen.ranked:
                cand = ranked.candidate
                if cand.security.code not in plan.universe:
                    continue
                feats = indicators(cand.history, screen.benchmarks["sector"], screen.cutoff)
                shad = shadow_features_at_cutoff(
                    plan.shadow_feature_family,
                    code=cand.security.code,
                    moves=cand.history,
                    universe_moves=u_moves,
                    market_moves=m_moves,
                    cutoff=screen.cutoff,
                    fundamentals_pack=fundamentals_pack,
                    relationships=relationships,
                )
                x_te = scale.transform([_vec(feats, shad)])
                raw = (
                    clf.predict(x_te, raw_score=True).reshape(-1, 1)
                    if plan.candidate == "lightgbm-sigmoid-v1"
                    else clf.decision_function(x_te).reshape(-1, 1)
                )
                prob = float(sig.predict_proba(raw)[0, 1])
                preds[(day.isoformat(), cand.security.code)] = (prob, settled_lookup.get(cand.security.code))
        return preds

    full_preds = _fit_and_predict_masked(None)
    matched_keys = sorted(full_preds)
    if not matched_keys:
        raise ValidationError("No matched fold predictions produced for leave-one-out attribution.")

    full_scored = [(p, r) for p, r in (full_preds[k] for k in matched_keys) if r is not None]
    full_brier = fmean((p - float(r)) ** 2 for p, r in full_scored) if full_scored else None

    attributions: list[dict[str, object]] = []
    for idx, name in enumerate(f_names):
        ablated = _fit_and_predict_masked(idx)
        shared = [k for k in matched_keys if k in ablated]
        prob_deltas = [full_preds[k][0] - ablated[k][0] for k in shared]
        mean_abs_delta = fmean(abs(d) for d in prob_deltas) if prob_deltas else 0.0
        mean_signed_delta = fmean(prob_deltas) if prob_deltas else 0.0
        ablated_scored = [(ablated[k][0], full_preds[k][1]) for k in shared if full_preds[k][1] is not None]
        ablated_brier = fmean((p - float(r)) ** 2 for p, r in ablated_scored) if ablated_scored else None
        brier_contribution = (
            (ablated_brier - full_brier)
            if (ablated_brier is not None and full_brier is not None)
            else None
        )
        attributions.append({
            "input_name": name,
            "matched_pairs": len(shared),
            "mean_signed_probability_delta": round(mean_signed_delta, 8),
            "mean_abs_probability_delta": round(mean_abs_delta, 8),
            "brier_without_input": round(ablated_brier, 8) if ablated_brier is not None else None,
            "brier_improvement_from_input": round(brier_contribution, 8) if brier_contribution is not None else None,
        })

    return {
        "trial_id": plan.trial_id,
        "candidate": plan.candidate,
        "shadow_feature_family": plan.shadow_feature_family,
        "matched_pairs": len(matched_keys),
        "full_model_brier": round(full_brier, 8) if full_brier is not None else None,
        "inputs": attributions,
    }


def validate_unseen_draft_trial(plan: TrialPlan, *, earliest_unseen_start: date, reserved_holdouts: Sequence[date] = ()) -> TrialPlan:
    """Enforce that a trial derived from a drift draft evaluates strictly on unseen post-window sessions."""
    if plan.test_sessions[0] < earliest_unseen_start:
        raise ValidationError(
            f"Draft trial test_sessions[0] ({plan.test_sessions[0]}) precedes earliest_unseen_evaluation_start ({earliest_unseen_start})."
        )
    overlap = set(plan.test_sessions) & set(reserved_holdouts)
    if overlap:
        raise ValidationError(f"Draft trial reuses reserved holdout dates: {sorted(d.isoformat() for d in overlap)}.")
    return plan


