"""Chronological, fictional policy trials. No fitted model is installed in the worker."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, Self

from pydantic import Field, model_serializer, model_validator
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from .fictional_market import SESSIONS, market_day
from .market import MarketScreen, market_digest
from .offline_research import Indicators, indicators
from .research_contracts import Identifier, Probability, Text, _Contract, _Record
from .retrieval import session_cutoff_ist
from .simulator import ValidationError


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
        for key in ("authorization_id", "reader_mode", "incumbent_prompt", "challenger_prompt"):
            if getattr(self, key) is None:
                data.pop(key, None)
        return data


@dataclass(frozen=True)
class TrainingRow:
    session: date
    code: str
    features: Indicators
    target_end: date
    known_at: datetime | None
    rose: bool | None


def training_sample(
    plan: TrialPlan, *, screens: dict[date, MarketScreen] | None = None,
) -> list[TrainingRow]:
    """A label ending at open i cannot contribute to features at the preceding 09:00."""
    if plan.data_class == "fictional":
        history = market_day(plan.test_sessions[-1].isoformat()).history
        sector = tuple(m for m in history if m.series == "sector")
        by_code = {code: tuple(m for m in history if m.series == code) for code in plan.universe}
    else:
        if not screens:
            raise ValidationError("Historical training_sample requires frozen screens.")
        latest_screen = screens[plan.test_sessions[-1]]
        sector = tuple(latest_screen.benchmarks.get("sector", ()))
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
            rows.append(TrainingRow(day, code, indicators(moves[:i - 1], sector, cutoff),
                                    moves[i].end_session, moves[i].known_at, moves[i].change_inr > 0))
    return rows


def _values(features: Indicators) -> list[float]:
    return list(asdict(features).values())


def walk_forward(plan: TrialPlan, rows: list[TrainingRow], screens: dict[date, MarketScreen]) -> list[dict]:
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
        x = scale.fit_transform([_values(r.features) for r in train])
        cal_x = scale.transform([_values(r.features) for r in calibrate])
        if plan.candidate == "lightgbm-sigmoid-v1":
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
        fold["fit"] = fitted
        fold["fit_id"] = market_digest(fitted)
        for ranked in screen.ranked:
            candidate = ranked.candidate
            if candidate.security.code not in plan.universe:
                continue
            features = indicators(candidate.history, screen.benchmarks["sector"], screen.cutoff)
            scaled_feat = scale.transform([_values(features)])
            if plan.candidate == "lightgbm-sigmoid-v1":
                raw = model.predict(scaled_feat, raw_score=True).reshape(-1, 1)
            else:
                raw = model.decision_function(scaled_feat).reshape(-1, 1)
            fold["predictions"][candidate.security.code] = {
                "features": asdict(features), "venue": candidate.chosen_venue,
                "baseline": float(ranked.forecast.probability),
                "candidate": float(sigmoid.predict_proba(raw)[0, 1]),
            }
    return folds
