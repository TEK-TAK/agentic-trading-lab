"""Group settled forecast errors by regime and sector into frozen reports and deduplicated drafts."""

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from random import Random
from statistics import fmean
from typing import Literal, Self

from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from .market import market_digest, market_json
from .research_contracts import Digest, Identifier, Instant, Probability, Text, _Record
from .research_pool import Database, transaction
from .simulator import IdempotencyConflictError, ValidationError

RegimeSlice = Literal["rising", "declining", "sideways", "volatile", "unknown", "all"]


def _session_bootstrap_ci(session_values: dict[date, list[float]]) -> tuple[float, float] | None:
    if len(session_values) < 2:
        return None
    rng = Random(0)
    days = sorted(session_values)
    samples = sorted(
        fmean(v for d in rng.choices(days, k=len(days)) for v in session_values[d])
        for _ in range(1000)
    )
    return float(samples[24]), float(samples[974])


class DriftRuleConfig(_Record):
    rule_version: Identifier = "drift-diagnostics.v1"
    window_start: date
    window_end: date
    minimum_overall_pairs: int = Field(default=30, gt=0)
    minimum_slice_count: int = Field(default=8, gt=0)
    max_miss_rate: Probability = Decimal("0.55")
    max_brier_degradation: Probability = Decimal("0.03")
    min_brier_gain: Probability = Decimal("0.01")
    reserved_holdouts: tuple[date, ...] = ()

    @model_validator(mode="after")
    def validate_window(self) -> Self:
        if self.window_end < self.window_start:
            raise ValueError("window_end must not precede window_start.")
        if float(self.max_miss_rate) <= 0 or float(self.max_brier_degradation) <= 0:
            raise ValueError("Drift thresholds must be strictly positive.")
        return self


class OutcomeObservation(_Record):
    session: date
    code: Identifier
    issuer: Text
    sector: Text
    regime: Literal["rising", "declining", "sideways", "volatile", "unknown"]
    decision_id: Digest
    review_id: Digest | None = None
    status: Literal["SCORED", "PENDING", "UNPRICED", "EXCLUDED"] = "SCORED"
    settled_at: Instant | None = None
    rose: bool | None = None
    action: Literal["CONSIDER", "SKIP"] = "SKIP"
    baseline_prob: float = Field(ge=0.0, le=1.0)
    candidate_prob: float = Field(ge=0.0, le=1.0)
    baseline_version: Identifier = "fictional-frequency-20-v1"
    model_version: Identifier = "scaled-logistic-sigmoid-v1"
    feature_version: Identifier = "five-session-indicators-v1"


class ExcludedOutcomeRef(_Record):
    session: date
    code: Identifier
    decision_id: Digest
    reason: Literal["outside_window", "unsettled_at_cutoff", "unscored_or_missing_label", "duplicate_pair"]


class AffectedCaseRef(_Record):
    session: date
    code: Identifier
    issuer: Text
    decision_id: Digest
    review_id: Digest
    action: Literal["CONSIDER", "SKIP"]
    rose: bool
    baseline_prob: float
    candidate_prob: float
    miss_kind: Literal["skipped_winner", "considered_loser", "directional_miss"]


class ErrorSliceSummary(_Record):
    sector: Text
    regime: RegimeSlice
    sample_count: int = Field(ge=0)
    distinct_sessions: int = Field(ge=0)
    miss_count: int = Field(ge=0)
    skipped_winners: int = Field(ge=0)
    considered_losers: int = Field(ge=0)
    miss_rate: float
    mean_baseline_brier: float
    mean_candidate_brier: float
    mean_excess_brier: float
    excess_brier_ci_95: tuple[float, float] | None
    status: Literal["insufficient_sample", "within_threshold", "drift_alert"]
    affected_cases: tuple[AffectedCaseRef, ...]


class DraftHypothesis(_Record):
    version: Literal["drift-draft.v1"] = "drift-draft.v1"
    policy_status: Literal["draft_proposal_only"] = "draft_proposal_only"
    draft_id: Digest
    report_id: Digest
    experiment_id: Identifier
    book_id: Identifier
    data_class: Literal["fictional", "historical"]
    window_start: date
    window_end: date
    sector: Text
    regime: RegimeSlice
    rule_version: Identifier
    baseline_version: Identifier
    model_version: Identifier
    feature_version: Identifier
    sample_count: int = Field(gt=0)
    miss_count: int = Field(ge=0)
    miss_rate: float
    mean_excess_brier: float
    excess_brier_ci_95: tuple[float, float] | None
    proposed_shadow_family: Literal[
        "market_breadth_v1", "fundamental_exposure_v1", "exposure_graph_v1", "regime_anomaly_v1"
    ]
    hypothesis: Text
    earliest_unseen_evaluation_start: date
    activates_change: Literal[False] = False
    reuses_reserved_holdouts: Literal[False] = False
    affected_cases: tuple[AffectedCaseRef, ...] = Field(min_length=1)


class DriftReport(_Record):
    version: Literal["drift-report.v1"] = "drift-report.v1"
    report_id: Digest
    experiment_id: Identifier
    book_id: Identifier
    data_class: Literal["fictional", "historical"]
    verdict: Literal["engineering only", "historical paper"]
    overall_judgement: Literal["inconclusive", "within_bounds", "drift_detected", "review_required"]
    incumbent_retained: Literal[True] = True
    reader_attributed: Literal[False] = False
    attribution: Text
    as_of: Instant
    window_start: date
    window_end: date
    rule_version: Identifier
    config: DriftRuleConfig
    baseline_version: Identifier
    model_version: Identifier
    feature_version: Identifier
    eligible_count: int = Field(ge=0)
    excluded_count: int = Field(ge=0)
    overall_baseline_brier: float | None
    overall_candidate_brier: float | None
    overall_brier_gain: float | None
    overall_gain_ci_95: tuple[float, float] | None
    exclusions: tuple[ExcludedOutcomeRef, ...]
    slices: tuple[ErrorSliceSummary, ...]
    drafts: tuple[DraftHypothesis, ...]


def _propose_family(sector: str, regime: RegimeSlice) -> tuple[
    Literal["market_breadth_v1", "fundamental_exposure_v1", "exposure_graph_v1", "regime_anomaly_v1"],
    str,
]:
    low = sector.lower()
    if regime in ("volatile", "declining"):
        return (
            "regime_anomaly_v1",
            f"Test pre-spike anomaly and cross-sectional dispersion features on unseen sessions after the {sector} ({regime}) drift window.",
        )
    if "airline" in low or "cargo" in low or "energy" in low:
        return (
            "exposure_graph_v1",
            f"Test dated commodity and currency exposure-graph sensitivity on unseen {sector} ({regime}) sessions without retuning holdouts.",
        )
    return (
        "fundamental_exposure_v1",
        f"Test point-in-time fundamental disclosure and surprise features on unseen {sector} ({regime}) sessions.",
    )


def analyze_recurring_errors(
    *,
    experiment_id: str,
    book_id: str,
    data_class: Literal["fictional", "historical"] = "fictional",
    as_of: datetime,
    config: DriftRuleConfig,
    observations: tuple[OutcomeObservation, ...] | list[OutcomeObservation],
) -> DriftReport:
    """Measure settled forecast misses by (sector, regime) and emit deduplicated draft proposals."""
    if as_of.utcoffset() is None:
        raise ValidationError("Drift analysis as_of cutoff requires a timezone.")

    eligible: list[OutcomeObservation] = []
    exclusions: list[ExcludedOutcomeRef] = []
    seen_pairs: set[tuple[date, str]] = set()

    for obs in sorted(observations, key=lambda r: (r.session, r.code, r.decision_id)):
        if not (config.window_start <= obs.session <= config.window_end):
            exclusions.append(ExcludedOutcomeRef(
                session=obs.session, code=obs.code, decision_id=obs.decision_id,
                reason="outside_window",
            ))
            continue
        if (obs.session, obs.code) in seen_pairs:
            exclusions.append(ExcludedOutcomeRef(
                session=obs.session, code=obs.code, decision_id=obs.decision_id,
                reason="duplicate_pair",
            ))
            continue
        if obs.status != "SCORED" or obs.rose is None or obs.review_id is None or obs.settled_at is None:
            exclusions.append(ExcludedOutcomeRef(
                session=obs.session, code=obs.code, decision_id=obs.decision_id,
                reason="unscored_or_missing_label",
            ))
            continue
        if obs.settled_at >= as_of:
            exclusions.append(ExcludedOutcomeRef(
                session=obs.session, code=obs.code, decision_id=obs.decision_id,
                reason="unsettled_at_cutoff",
            ))
            continue
        seen_pairs.add((obs.session, obs.code))
        eligible.append(obs)

    verdict: Literal["engineering only", "historical paper"] = (
        "historical paper" if data_class == "historical" else "engineering only"
    )
    baseline_ver = eligible[0].baseline_version if eligible else "fictional-frequency-20-v1"
    model_ver = eligible[0].model_version if eligible else "scaled-logistic-sigmoid-v1"
    feat_ver = eligible[0].feature_version if eligible else "five-session-indicators-v1"

    if eligible:
        base_brier = float(fmean((o.baseline_prob - float(o.rose)) ** 2 for o in eligible))
        cand_brier = float(fmean((o.candidate_prob - float(o.rose)) ** 2 for o in eligible))
        gain = float(base_brier - cand_brier)
        gain_by_day: dict[date, list[float]] = defaultdict(list)
        for o in eligible:
            b_err = (o.baseline_prob - float(o.rose)) ** 2
            c_err = (o.candidate_prob - float(o.rose)) ** 2
            gain_by_day[o.session].append(b_err - c_err)
        gain_ci = _session_bootstrap_ci(gain_by_day)
    else:
        base_brier = cand_brier = gain = None
        gain_ci = None

    # Group by (sector, regime) AND sector rollup (sector, 'all')
    grouped: dict[tuple[str, RegimeSlice], list[OutcomeObservation]] = defaultdict(list)
    for o in eligible:
        grouped[(o.sector, o.regime)].append(o)
        grouped[(o.sector, "all")].append(o)

    slices: list[ErrorSliceSummary] = []
    alert_slices: list[ErrorSliceSummary] = []

    for (sector, regime), items in sorted(grouped.items(), key=lambda kv: (kv[0][0], kv[0][1])):
        s_count = len(items)
        s_days = len({i.session for i in items})
        skipped_w = 0
        considered_l = 0
        affected: list[AffectedCaseRef] = []
        excess_by_day: dict[date, list[float]] = defaultdict(list)
        b_errs: list[float] = []
        c_errs: list[float] = []

        for i in items:
            assert i.rose is not None and i.review_id is not None
            b_e = (i.baseline_prob - float(i.rose)) ** 2
            c_e = (i.candidate_prob - float(i.rose)) ** 2
            b_errs.append(b_e)
            c_errs.append(c_e)
            excess_by_day[i.session].append(c_e - b_e)

            pred_up = i.candidate_prob >= 0.5
            is_miss = pred_up != i.rose
            if i.action == "SKIP" and i.rose:
                skipped_w += 1
            if i.action == "CONSIDER" and not i.rose:
                considered_l += 1

            if is_miss or (i.action == "SKIP" and i.rose) or (i.action == "CONSIDER" and not i.rose):
                kind: Literal["skipped_winner", "considered_loser", "directional_miss"] = (
                    "considered_loser" if (i.action == "CONSIDER" and not i.rose)
                    else ("skipped_winner" if (i.action == "SKIP" and i.rose and is_miss) else "directional_miss")
                )
                if is_miss or kind == "considered_loser":
                    affected.append(AffectedCaseRef(
                        session=i.session, code=i.code, issuer=i.issuer,
                        decision_id=i.decision_id, review_id=i.review_id,
                        action=i.action, rose=i.rose,
                        baseline_prob=i.baseline_prob, candidate_prob=i.candidate_prob,
                        miss_kind=kind,
                    ))

        miss_cnt = sum(1 for i in items if (i.candidate_prob >= 0.5) != i.rose)
        miss_rate = float(miss_cnt / s_count)
        mean_b = float(fmean(b_errs))
        mean_c = float(fmean(c_errs))
        mean_ex = float(mean_c - mean_b)
        ex_ci = _session_bootstrap_ci(excess_by_day)

        if s_count < config.minimum_slice_count:
            st: Literal["insufficient_sample", "within_threshold", "drift_alert"] = "insufficient_sample"
        elif (miss_rate >= float(config.max_miss_rate) or mean_ex >= float(config.max_brier_degradation)) and affected:
            st = "drift_alert"
        else:
            st = "within_threshold"

        summary = ErrorSliceSummary(
            sector=sector, regime=regime, sample_count=s_count, distinct_sessions=s_days,
            miss_count=miss_cnt, skipped_winners=skipped_w, considered_losers=considered_l,
            miss_rate=miss_rate, mean_baseline_brier=mean_b, mean_candidate_brier=mean_c,
            mean_excess_brier=mean_ex, excess_brier_ci_95=ex_ci, status=st,
            affected_cases=tuple(affected),
        )
        slices.append(summary)
        if st == "drift_alert":
            alert_slices.append(summary)

    # Prefer specific (sector, regime) alerts; emit ('all') rollup draft only if no specific regime in that sector alerted
    specific_alert_sectors = {s.sector for s in alert_slices if s.regime != "all"}
    dedup_alerts = [
        s for s in alert_slices
        if s.regime != "all" or s.sector not in specific_alert_sectors
    ]

    report_id = market_digest((
        "drift-report-id.v1",
        experiment_id,
        book_id,
        data_class,
        config.model_dump(mode="json"),
        as_of.astimezone(UTC).isoformat(),
        [o.model_dump(mode="json") for o in eligible],
        [x.model_dump(mode="json") for x in exclusions],
    ))

    latest_reserved = max((config.window_end, *config.reserved_holdouts))
    next_eval_start = latest_reserved + timedelta(days=1)

    drafts: list[DraftHypothesis] = []
    for alert in dedup_alerts:
        draft_id = market_digest((
            "drift-draft-id.v1",
            experiment_id,
            book_id,
            config.window_start.isoformat(),
            config.window_end.isoformat(),
            alert.sector,
            alert.regime,
            config.rule_version,
        ))
        fam, hyp_text = _propose_family(alert.sector, alert.regime)
        drafts.append(DraftHypothesis(
            draft_id=draft_id,
            report_id=report_id,
            experiment_id=experiment_id,
            book_id=book_id,
            data_class=data_class,
            window_start=config.window_start,
            window_end=config.window_end,
            sector=alert.sector,
            regime=alert.regime,
            rule_version=config.rule_version,
            baseline_version=baseline_ver,
            model_version=model_ver,
            feature_version=feat_ver,
            sample_count=alert.sample_count,
            miss_count=alert.miss_count,
            miss_rate=alert.miss_rate,
            mean_excess_brier=alert.mean_excess_brier,
            excess_brier_ci_95=alert.excess_brier_ci_95,
            proposed_shadow_family=fam,
            hypothesis=hyp_text,
            earliest_unseen_evaluation_start=next_eval_start,
            affected_cases=alert.affected_cases,
        ))

    if drafts:
        overall_judgement: Literal["inconclusive", "within_bounds", "drift_detected", "review_required"] = "drift_detected"
    elif len(eligible) < config.minimum_overall_pairs or gain_ci is None:
        overall_judgement = "inconclusive"
    elif gain is not None and min(gain, gain_ci[0]) >= float(config.min_brier_gain):
        overall_judgement = "review_required"
    else:
        overall_judgement = "within_bounds"

    return DriftReport(
        report_id=report_id,
        experiment_id=experiment_id,
        book_id=book_id,
        data_class=data_class,
        verdict=verdict,
        overall_judgement=overall_judgement,
        attribution=(
            "Forecast diagnostics only; incumbent remains active and neither the reader nor a draft selected simulated fills."
        ),
        as_of=as_of,
        window_start=config.window_start,
        window_end=config.window_end,
        rule_version=config.rule_version,
        config=config,
        baseline_version=baseline_ver,
        model_version=model_ver,
        feature_version=feat_ver,
        eligible_count=len(eligible),
        excluded_count=len(exclusions),
        overall_baseline_brier=base_brier,
        overall_candidate_brier=cand_brier,
        overall_brier_gain=gain,
        overall_gain_ci_95=gain_ci,
        exclusions=tuple(exclusions),
        slices=tuple(slices),
        drafts=tuple(drafts),
    )


def save_drift_report(dsn: Database, report: DriftReport) -> dict:
    """Persist an immutable drift report and deduplicate draft hypotheses per (scope, window, slice, rule_version)."""
    verified = DriftReport.model_validate_json(report.model_dump_json())
    lock_key = f"drift:{verified.experiment_id}:{verified.book_id}:{verified.window_start}:{verified.window_end}:{verified.rule_version}"
    inserted_drafts: list[str] = []
    deduplicated_drafts: list[str] = []

    with transaction(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (lock_key,))
        existing = conn.execute("""
            SELECT report_id, report FROM research_v1.drift_reports
            WHERE experiment_id = %s AND book_id = %s
              AND window_start = %s AND window_end = %s
              AND as_of = %s AND rule_version = %s
        """, (
            verified.experiment_id, verified.book_id,
            verified.window_start, verified.window_end,
            verified.as_of, verified.rule_version,
        )).fetchone()
        if existing is not None:
            if existing[0] != verified.report_id or DriftReport.model_validate_json(market_json(existing[1])) != verified:
                raise IdempotencyConflictError("A frozen drift report at this cutoff cannot be changed.")
            report_status = "duplicate"
        else:
            conn.execute("""
                INSERT INTO research_v1.drift_reports (
                    report_id, experiment_id, book_id, window_start, window_end,
                    as_of, rule_version, data_class, report
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                verified.report_id, verified.experiment_id, verified.book_id,
                verified.window_start, verified.window_end, verified.as_of,
                verified.rule_version, verified.data_class,
                Jsonb(verified.model_dump(mode="json")),
            ))
            report_status = "inserted"

        for draft in verified.drafts:
            row = conn.execute("""
                INSERT INTO research_v1.drift_drafts (
                    draft_id, report_id, experiment_id, book_id, window_start, window_end,
                    sector, regime, rule_version, data_class, draft
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (experiment_id, book_id, window_start, window_end, sector, regime, rule_version)
                DO NOTHING
                RETURNING draft_id
            """, (
                draft.draft_id, verified.report_id, draft.experiment_id, draft.book_id,
                draft.window_start, draft.window_end, draft.sector, draft.regime,
                draft.rule_version, draft.data_class,
                Jsonb(draft.model_dump(mode="json")),
            )).fetchone()
            if row is not None:
                inserted_drafts.append(row[0])
            else:
                deduplicated_drafts.append(draft.draft_id)

    return {
        "report_id": verified.report_id,
        "report_status": report_status,
        "inserted_draft_ids": tuple(inserted_drafts),
        "deduplicated_draft_ids": tuple(deduplicated_drafts),
    }


def read_drift_report(dsn: Database, report_id: str) -> DriftReport | None:
    with transaction(dsn, read_only=True) as conn:
        row = conn.execute(
            "SELECT report FROM research_v1.drift_reports WHERE report_id = %s",
            (report_id,),
        ).fetchone()
    if row is None:
        return None
    return DriftReport.model_validate_json(market_json(row[0]))


def list_drift_drafts(
    dsn: Database,
    *,
    experiment_id: str,
    book_id: str,
    until: datetime | None = None,
) -> tuple[DraftHypothesis, ...]:
    if until is not None and until.utcoffset() is None:
        raise ValidationError("list_drift_drafts until cutoff requires a timezone.")
    with transaction(dsn, read_only=True) as conn:
        if until is None:
            rows = conn.execute("""
                SELECT d.draft
                FROM research_v1.drift_drafts d
                JOIN research_v1.drift_reports r USING (report_id)
                WHERE d.experiment_id = %s AND d.book_id = %s
                ORDER BY r.as_of ASC, d.recorded_at ASC, d.draft_id ASC
            """, (experiment_id, book_id)).fetchall()
        else:
            rows = conn.execute("""
                SELECT d.draft
                FROM research_v1.drift_drafts d
                JOIN research_v1.drift_reports r USING (report_id)
                WHERE d.experiment_id = %s AND d.book_id = %s AND r.as_of <= %s
                ORDER BY r.as_of ASC, d.recorded_at ASC, d.draft_id ASC
            """, (experiment_id, book_id, until)).fetchall()
    return tuple(DraftHypothesis.model_validate_json(market_json(r[0])) for r in rows)


class CounterfactualCandidate(_Record):
    session: date
    code: Identifier
    issuer: Text
    sector: Text
    regime: Literal["rising", "declining", "sideways", "volatile", "unknown"]
    disposition: Literal["executed", "rejected", "deferred"]
    decision_id: Digest
    review_id: Digest
    settled_at: Instant
    entry_open: Decimal = Field(gt=0)
    exit_open: Decimal = Field(gt=0)
    notional_inr: Decimal = Field(default=Decimal(6000), gt=0)
    round_trip_cost_inr: Decimal = Field(ge=0)
    buffer_inr: Decimal = Field(default=Decimal(15), ge=0)
    baseline_prob: float = Field(ge=0.0, le=1.0)
    candidate_prob: float = Field(ge=0.0, le=1.0)
    linked_lead_id: Identifier | None = None


class CounterfactualSummary(_Record):
    settled_scored_count: int = Field(ge=0)
    rejected_missed_winners: int = Field(ge=0)
    deferred_missed_winners: int = Field(ge=0)
    mean_counterfactual_net_inr: float | None
    counterfactual_net_ci_95: tuple[float, float] | None
    linked_lead_ids: tuple[Identifier, ...] = ()
    ledger_fills_created: Literal[0] = 0
    activates_change: Literal[False] = False
    report_id: Digest
    inserted_draft_ids: tuple[Digest, ...]
    deduplicated_draft_ids: tuple[Digest, ...]


def evaluate_settled_counterfactuals(
    dsn: Database,
    *,
    experiment_id: str,
    book_id: str,
    as_of: datetime,
    config: DriftRuleConfig,
    candidates: tuple[CounterfactualCandidate, ...] | list[CounterfactualCandidate],
    data_class: Literal["fictional", "historical"] = "fictional",
) -> CounterfactualSummary:
    """Score settled rejected/deferred candidates net of simulated costs once without creating fills."""
    if as_of.utcoffset() is None:
        raise ValidationError("Counterfactual evaluation as_of cutoff requires a timezone.")

    seen_keys: set[tuple[date, str]] = set()
    observations: list[OutcomeObservation] = []
    net_by_day: dict[date, list[float]] = defaultdict(list)
    net_vals: list[float] = []
    rej_misses = 0
    def_misses = 0
    lead_ids: list[str] = []

    for cand in sorted(candidates, key=lambda c: (c.session, c.code, c.decision_id)):
        if cand.settled_at >= as_of or not (config.window_start <= cand.session <= config.window_end):
            continue
        if (cand.session, cand.code) in seen_keys:
            continue
        seen_keys.add((cand.session, cand.code))

        shares = int(cand.notional_inr // cand.entry_open)
        gross_pnl = Decimal(shares) * (cand.exit_open - cand.entry_open)
        net_after_cost = gross_pnl - cand.round_trip_cost_inr
        rose_net = net_after_cost > cand.buffer_inr

        if cand.disposition in ("rejected", "deferred"):
            net_f = float(net_after_cost)
            net_vals.append(net_f)
            net_by_day[cand.session].append(net_f)
            if rose_net:
                if cand.disposition == "rejected":
                    rej_misses += 1
                else:
                    def_misses += 1
                if cand.linked_lead_id and cand.linked_lead_id not in lead_ids:
                    lead_ids.append(cand.linked_lead_id)

        act_label: Literal["CONSIDER", "SKIP"] = "CONSIDER" if cand.disposition == "executed" else "SKIP"
        observations.append(OutcomeObservation(
            session=cand.session,
            code=cand.code,
            issuer=cand.issuer,
            sector=cand.sector,
            regime=cand.regime,
            decision_id=cand.decision_id,
            review_id=cand.review_id,
            status="SCORED",
            settled_at=cand.settled_at,
            rose=rose_net,
            action=act_label,
            baseline_prob=cand.baseline_prob,
            candidate_prob=cand.candidate_prob,
        ))

    report = analyze_recurring_errors(
        experiment_id=experiment_id,
        book_id=book_id,
        data_class=data_class,
        as_of=as_of,
        config=config,
        observations=observations,
    )
    saved = save_drift_report(dsn, report)
    mean_net = round(float(fmean(net_vals)), 6) if net_vals else None
    net_ci = _session_bootstrap_ci(net_by_day)

    return CounterfactualSummary(
        settled_scored_count=len(observations),
        rejected_missed_winners=rej_misses,
        deferred_missed_winners=def_misses,
        mean_counterfactual_net_inr=mean_net,
        counterfactual_net_ci_95=net_ci,
        linked_lead_ids=tuple(lead_ids),
        report_id=saved["report_id"],
        inserted_draft_ids=saved["inserted_draft_ids"],
        deduplicated_draft_ids=saved["deduplicated_draft_ids"],
    )

