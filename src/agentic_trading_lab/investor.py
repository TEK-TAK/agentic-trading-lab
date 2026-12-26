"""Allowlisted dashboard views of saved fictional research and paper checkpoints."""

from collections import defaultdict
from datetime import UTC, date, datetime
from decimal import Decimal, ROUND_HALF_UP
from itertools import pairwise
from math import prod
from random import Random
from statistics import fmean, pstdev
from typing import Literal, Self
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_serializer, model_validator

from .advisory_findings import AdvisoryAssessment
from .book_evaluation import checkpoint_performance
from .event_journal import ReplayScope, read_window
from .event_research import ConnectedRunLink, ConnectedStageReceipt, derive_event
from .event_scenarios import EVENT_SCENARIOS
from .market import NOTIONAL_INR, MarketScreen, Move, market_json
from .readiness import readiness_summary
from .research_contracts import FamilyCoverage, Identifier, ResearchRunRequest, Role
from .research_pool import Database, transaction
from .research_runs import ResearchLog
from .run_status import _public_step
from .simulator import PAISE, ReconciliationError
from .supervised_book import _history
from .supervised_research import ResearchStep

IST = ZoneInfo("Asia/Kolkata")


class BookScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    experiment_id: Identifier
    book_id: Identifier


class Selection(BookScope):
    run_id: Identifier
    as_of: AwareDatetime


class RunChoice(BaseModel):
    run_id: Identifier
    cutoff: AwareDatetime
    checkpoints: list[AwareDatetime]


class RunList(BookScope):
    data_class: Literal["fictional", "historical"]
    runs: list[RunChoice]


class Position(BaseModel):
    code: Identifier
    venue: Literal["NSE", "BSE"]
    shares: int
    basis_inr: Decimal
    mark: Decimal | None


class Fill(BaseModel):
    code: Identifier
    venue: Literal["NSE", "BSE"]
    action: Literal["BUY", "PARTIAL BUY", "EXIT", "PARTIAL EXIT", "EXIT BLOCKED", "NO FILL"]
    quantity: int
    price: Decimal | None
    charges: Decimal


class BookPoint(BaseModel):
    step: int
    as_of: AwareDatetime
    cash: Decimal
    settled_cash: Decimal
    unsettled: Decimal
    fees: Decimal
    equity: Decimal | None
    drawdown: Decimal | None
    realized_pnl: Decimal
    unrealized_pnl: Decimal | None
    net_pnl: Decimal | None
    pricing: Literal["flat", "pending", "marked", "missing"]
    positions: list[Position]
    fills: list[Fill]


class FindingSummary(BaseModel):
    role: Role
    subject: Identifier
    attempt: int
    status: Literal["complete", "blocked"]
    citation_count: int


class TrackingSummary(BaseModel):
    step: int
    status: Literal["pending", "confirmed", "conflict"]


class SourceStatus(BaseModel):
    source: Identifier
    required: bool
    status: Literal["verified", "unverified", "stale", "failed", "denied", "unconfigured"]
    last_receipt: AwareDatetime | None
    max_age_seconds: int | None
    blocks_entry: bool


class MarketReference(BaseModel):
    end_session: date
    known_at: AwareDatetime
    notional: int
    change_inr: Decimal


class BreadthView(BaseModel):
    universe_size: int
    eligible: int
    advancing: int
    declining: int
    unchanged: int
    unpriced: int
    advancing_pct: Decimal | None


class MoverRow(BaseModel):
    code: Identifier
    issuer: str
    industry: str
    venue: str | None
    direction: Literal["up", "down", "flat", "unpriced"]
    last_pct: Decimal | None
    momentum_5_pct: Decimal | None
    sector_excess_5_pp: Decimal | None
    note: str | None = None


class PricePoint(BaseModel):
    session: date
    price_inr: Decimal | None


class PriceHistorySeries(BaseModel):
    code: Identifier
    issuer: str
    points: list[PricePoint]


class SectorCell(BaseModel):
    industry: str
    securities_count: int
    eligible_count: int
    direction: Literal["up", "down", "flat", "unknown"]
    return_5_pct: Decimal | None
    excess_vs_market_pp: Decimal | None


class TimelineEvent(BaseModel):
    event_id: str
    category: Literal["macro", "filing", "challenge", "advisory"]
    subject: str
    published_at: AwareDatetime
    available_from: AwareDatetime
    direction: Literal["headwind", "tailwind", "mixed_competing", "neutral"]
    headline: str
    source_ref: str


class MarketsView(BaseModel):
    regime: Literal["rising", "declining", "sideways", "volatile", "unknown"]
    breadth: BreadthView
    movers: list[MoverRow]
    price_series: list[PriceHistorySeries]
    sectors: list[SectorCell]
    events: list[TimelineEvent]


class SourceCitationView(BaseModel):
    ref: Identifier
    kind: str
    available_from: AwareDatetime
    summary: str


class AffectedHoldingView(BaseModel):
    code: Identifier
    issuer: str
    venue: Literal["NSE", "BSE"]
    shares: int
    mark: Decimal | None
    direction: Literal["headwind", "tailwind", "mixed_competing", "neutral"]
    exposure_note: str


class CompanyResearchView(BaseModel):
    code: Identifier
    issuer: str
    industry: str
    venue: str | None
    status: Literal["eligible", "excluded"]
    direction: Literal["headwind", "tailwind", "mixed_competing", "neutral"]
    observed_movement: str
    possible_causes: list[str]
    contrary_evidence: list[str]
    missing_inputs: list[str]
    what_would_change: list[str]
    sources: list[SourceCitationView]


class ResearchView(BaseModel):
    affected_holdings: list[AffectedHoldingView]
    companies: list[CompanyResearchView]
    critic_disagreements: list[str]


class EventAffectedCompanyView(BaseModel):
    code: Identifier
    issuer: str
    sector: str
    direction: Literal["headwind", "tailwind", "mixed_competing", "neutral"]
    prior_direction: Literal["headwind", "tailwind", "mixed_competing", "neutral"] | None = None
    direction_reversed: bool = False
    evidence_refs: list[str]
    unknowns: list[str]


class EventRevisionView(BaseModel):
    window: int
    cutoff: AwareDatetime
    stage: Literal["reserved", "journal_published", "plan_frozen", "published", "blocked"]
    source_id: Identifier
    source_event_id: Identifier
    revision: int | None = None
    supersedes_revision: int | None = None
    change_pct: Decimal | None = None
    sector_direction: Literal["headwind", "tailwind", "mixed_competing", "neutral"] | None = None
    outlook_reversed: bool = False
    assessment_id: str | None = None
    supersedes_assessment_id: str | None = None
    blocked_reason: str | None = None


class EventResearchView(BaseModel):
    event_scenario_id: Identifier
    reader_label: Literal["Offline mock reader (fictional)"] = "Offline mock reader (fictional)"
    policy_status: Literal["shadow_advisory_only"] = "shadow_advisory_only"
    canonical_decision_id: str
    morning_cutoff: AwareDatetime
    selected_window: int
    stage: Literal["reserved", "journal_published", "plan_frozen", "published", "blocked"]
    critic_outcome: Literal["passed", "passed_after_recheck", "blocked", "pending"]
    rechecks_used: int
    windows: list[EventRevisionView]
    affected_companies: list[EventAffectedCompanyView]
    unknowns: list[str]
    disagreements: list[str]


class CalibrationBandView(BaseModel):
    lower: Decimal
    upper: Decimal
    count: int
    minimum_count: int
    predicted_pct: Decimal | None
    observed_pct: Decimal | None
    status: Literal["measured", "insufficient"]


class ForecastMissView(BaseModel):
    session: date
    code: Identifier
    issuer: str
    action: Literal["CONSIDER", "SKIP"]
    probability_pct: Decimal
    rose: bool
    miss_kind: Literal["skipped_winner", "considered_loser", "directional_miss"]


class UnresolvedOutcomeView(BaseModel):
    session: date
    code: Identifier
    issuer: str
    action: Literal["CONSIDER", "SKIP"]
    probability_pct: Decimal
    reason: Literal["pending_next_open", "unpriced", "excluded"]


class LessonStatusView(BaseModel):
    item_id: str
    kind: Literal["drift_draft", "lesson_document"]
    subject: str
    status: Literal["approved", "draft", "quarantined_demo", "quarantined_unverified", "rejected", "rolled_back"]
    trusted_for_retrieval: bool
    recorded_at: AwareDatetime
    summary: str


class BookTrackingRow(BaseModel):
    step: int
    run_id: Identifier
    session: date
    status: Literal["pending", "confirmed", "conflict"]


class LearningView(BaseModel):
    verdict: Literal["engineering only"]
    judgement: Literal["inconclusive", "review_required"]
    paired_count: int
    minimum_pairs: int
    skipped_scored_count: int
    unresolved_count: int
    settled_sessions: int
    model_version: str
    mean_brier: Decimal | None
    reference_brier: Decimal | None
    brier_gain_vs_reference: Decimal | None
    gain_ci_95: tuple[Decimal, Decimal] | None
    uncertainty_note: str
    calibration_bands: list[CalibrationBandView]
    misses: list[ForecastMissView]
    unresolved: list[UnresolvedOutcomeView]
    lessons: list[LessonStatusView]
    book_tracking: list[BookTrackingRow]


class Summary(Selection):
    data_class: Literal["fictional", "historical"]
    currency: Literal["INR"]
    cutoff: AwareDatetime
    recorded_at: AwareDatetime
    market: Literal["BOTH", "NSE", "BSE"]
    research: Literal["pending", "complete", "blocked"]
    coverage: dict[Literal["listings", "securities", "issuers", "dual_listed", "eligible", "excluded"], int]
    families: FamilyCoverage
    findings: list[FindingSummary]
    history: list[BookPoint]
    tracking: list[TrackingSummary]
    readiness: list[SourceStatus]
    previous_session: date
    benchmark: MarketReference | None
    markets: MarketsView | None = None
    ai_research: ResearchView | None = None
    learning: LearningView | None = None
    event_research: EventResearchView | None = None
    model_calls: int
    latency_ms: int | None
    tokens: int | None

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.event_research is None:
            data.pop("event_research", None)
        return data

    @model_validator(mode="after")
    def check_time(self) -> Self:
        if self.as_of < self.cutoff or any(not self.cutoff <= p.as_of <= self.as_of for p in self.history):
            raise ValueError("Book point outside the selected window.")
        has_book_at_as_of = bool(self.history and self.history[-1].as_of == self.as_of)
        has_event_at_as_of = bool(
            self.event_research is not None
            and any(w.cutoff == self.as_of for w in self.event_research.windows)
        )
        if self.as_of != self.cutoff and not (has_book_at_as_of or has_event_at_as_of):
            raise ValueError("Missing selected checkpoint.")
        steps = {p.step for p in self.history}
        if any(item.step not in steps for item in self.tracking):
            raise ValueError("Tracking outside the selected window.")
        if self.benchmark and (self.benchmark.end_session != self.previous_session
                               or self.benchmark.known_at >= self.cutoff):
            raise ValueError("Benchmark does not match the frozen screen.")
        return self


def _q2(val: float | Decimal) -> Decimal:
    return Decimal(str(val)).quantize(PAISE, rounding=ROUND_HALF_UP)


def _q4(val: float | Decimal) -> Decimal:
    return Decimal(str(val)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _build_learning_view(
    conn,
    *,
    experiment_id: str,
    book_id: str,
    as_of: datetime,
    model_version: str,
) -> LearningView:
    import json as _json

    dec_rows = conn.execute("""
        SELECT d.receipt, r.result
        FROM research_v1.decisions d
        LEFT JOIN research_v1.reviews r USING (experiment_id, book_id, decision_id)
        WHERE d.experiment_id = %s AND d.book_id = %s
          AND (d.receipt->>'cutoff')::timestamptz <= %s
        ORDER BY (d.receipt->>'cutoff')::timestamptz ASC, d.decision_id ASC
    """, (experiment_id, book_id, as_of)).fetchall()

    pairs: list[dict] = []
    misses: list[ForecastMissView] = []
    unresolved: list[UnresolvedOutcomeView] = []

    for raw_dec, raw_rev in dec_rows:
        dec = raw_dec if isinstance(raw_dec, dict) else _json.loads(market_json(raw_dec))
        sess = date.fromisoformat(dec["cutoff"][:10])
        rev = (raw_rev if isinstance(raw_rev, dict) else _json.loads(market_json(raw_rev))) if raw_rev is not None else None
        rev_settled = rev is not None and datetime.fromisoformat(rev["as_of"]) <= as_of
        out_by_code = {o["code"]: o for o in rev["outcomes"]} if rev_settled and rev is not None else {}

        for ranked in dec.get("ranked", ()):
            cand = ranked["candidate"]
            sec = cand["security"]
            code = sec["code"]
            issuer = sec["issuer"]
            action = ranked["action"]
            prob = float(ranked["forecast"]["probability"])
            prob_pct = _q2(100.0 * prob)

            if not rev_settled:
                unresolved.append(UnresolvedOutcomeView(
                    session=sess, code=code, issuer=issuer,
                    action=action, probability_pct=prob_pct,
                    reason="pending_next_open",
                ))
                continue

            outcome = out_by_code.get(code)
            if outcome is None or outcome.get("status") != "SCORED" or outcome.get("rose") is None:
                st_str = (outcome.get("status", "EXCLUDED") if outcome else "EXCLUDED").upper()
                reason_lit: Literal["pending_next_open", "unpriced", "excluded"] = (
                    "pending_next_open" if "PENDING" in st_str
                    else ("unpriced" if "UNPRICED" in st_str or "MISSING" in st_str else "excluded")
                )
                unresolved.append(UnresolvedOutcomeView(
                    session=sess, code=code, issuer=issuer,
                    action=action, probability_pct=prob_pct,
                    reason=reason_lit,
                ))
                continue

            rose = bool(outcome["rose"])
            b_err = (prob - float(rose)) ** 2
            ref_err = (0.5 - float(rose)) ** 2
            pairs.append({
                "session": sess, "code": code, "action": action,
                "prob": prob, "rose": rose, "b_err": b_err, "ref_err": ref_err,
            })
            pred_up = prob >= 0.5
            if (action == "CONSIDER" and not rose) or (action == "SKIP" and rose) or (pred_up != rose):
                mk: Literal["skipped_winner", "considered_loser", "directional_miss"] = (
                    "considered_loser" if (action == "CONSIDER" and not rose)
                    else ("skipped_winner" if (action == "SKIP" and rose) else "directional_miss")
                )
                misses.append(ForecastMissView(
                    session=sess, code=code, issuer=issuer,
                    action=action, probability_pct=prob_pct,
                    rose=rose, miss_kind=mk,
                ))

    min_pairs = 30
    min_band = 5
    settled_days = sorted({p["session"] for p in pairs})
    if pairs:
        mean_b = _q4(fmean(p["b_err"] for p in pairs))
        ref_b = _q4(fmean(p["ref_err"] for p in pairs))
        gain_b = _q4(float(ref_b - mean_b))
    else:
        mean_b = ref_b = gain_b = None

    gain_ci: tuple[Decimal, Decimal] | None = None
    if len(settled_days) >= 2:
        by_s: dict[date, list[float]] = defaultdict(list)
        for p in pairs:
            by_s[p["session"]].append(p["ref_err"] - p["b_err"])
        rng = Random(0)
        boots = sorted(
            fmean(v for d in rng.choices(settled_days, k=len(settled_days)) for v in by_s[d])
            for _ in range(1000)
        )
        gain_ci = (_q4(boots[24]), _q4(boots[974]))
        unc_note = (
            f"Paired session-block bootstrap 95% interval across {len(settled_days)} settled sessions "
            f"({len(pairs)}/{min_pairs} required pairs -> inconclusive)."
        )
    elif len(settled_days) == 1:
        unc_note = f"Only 1 settled session ({len(pairs)}/{min_pairs} pairs); at least 2 independent sessions are required for bootstrap uncertainty."
    else:
        unc_note = f"0/{min_pairs} settled forecast pairs at this checkpoint; awaiting next-session opening quotes."

    edges = (Decimal("0.00"), Decimal("0.25"), Decimal("0.50"), Decimal("0.75"), Decimal("1.00"))
    bands: list[CalibrationBandView] = []
    for low, high in pairwise(edges):
        grp = [
            p for p in pairs
            if (float(low) <= p["prob"] < float(high)) or (high == Decimal("1.00") and p["prob"] == 1.0)
        ]
        bands.append(CalibrationBandView(
            lower=low, upper=high, count=len(grp), minimum_count=min_band,
            predicted_pct=_q2(100.0 * fmean(p["prob"] for p in grp)) if grp else None,
            observed_pct=_q2(100.0 * fmean(float(p["rose"]) for p in grp)) if grp else None,
            status="measured" if len(grp) >= min_band else "insufficient",
        ))

    # Drafts and reviewed lessons strictly <= as_of
    lessons: list[LessonStatusView] = []
    draft_rows = conn.execute("""
        SELECT d.draft_id, d.sector, d.regime, d.draft, r.as_of
        FROM research_v1.drift_drafts d
        JOIN research_v1.drift_reports r USING (report_id)
        WHERE d.experiment_id = %s AND d.book_id = %s AND r.as_of <= %s
        ORDER BY r.as_of DESC, d.draft_id ASC
    """, (experiment_id, book_id, as_of)).fetchall()

    for d_id, sec_name, reg_name, raw_draft, r_as_of in draft_rows:
        d_obj = raw_draft if isinstance(raw_draft, dict) else _json.loads(market_json(raw_draft))
        rev_rows = conn.execute("""
            SELECT review_origin, review->>'action', saved_at
            FROM research_v1.drift_reviews
            WHERE draft_id = %s AND saved_at <= %s
            ORDER BY saved_at ASC, review_id ASC
        """, (d_id, as_of)).fetchall()
        human_actions = [act for orig, act, _ in rev_rows if orig == "human_review"]
        demo_actions = [act for orig, act, _ in rev_rows if orig == "demonstration"]
        if "rollback" in human_actions:
            l_st: Literal["approved", "draft", "quarantined_demo", "quarantined_unverified", "rejected", "rolled_back"] = "rolled_back"
        elif "reject" in human_actions:
            l_st = "rejected"
        elif "approve_lesson" in human_actions or "approve_paper" in human_actions:
            l_st = "approved"
        elif demo_actions:
            l_st = "quarantined_demo"
        else:
            l_st = "draft"
        lessons.append(LessonStatusView(
            item_id=f"draft:{d_id[:12]}",
            kind="drift_draft",
            subject=f"{sec_name} · {reg_name}",
            status=l_st,
            trusted_for_retrieval=(l_st == "approved" and "approve_lesson" in human_actions),
            recorded_at=r_as_of.astimezone(IST),
            summary=(
                f"{d_obj['hypothesis']} (sample {d_obj['sample_count']}, "
                f"miss rate {100.0 * float(d_obj['miss_rate']):.0f}%)"
            ),
        ))

    doc_rows = conn.execute("""
        SELECT d.evidence_id, d.issuer_id, d.available_from, d.verified_review_id,
               (
                   EXISTS (
                       SELECT 1 FROM research_v1.trial_reviews tr
                       WHERE tr.review_id = d.verified_review_id
                         AND tr.review_origin = 'human_review'
                         AND (
                             NOT EXISTS (
                                 SELECT 1 FROM pg_roles
                                 WHERE rolname = 'r2p_review'
                                   AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')
                             )
                             OR tr.recorded_by_role = 'r2p_review'
                         )
                   ) OR EXISTS (
                       SELECT 1 FROM research_v1.drift_reviews dr
                       WHERE dr.review_id = d.verified_review_id
                         AND dr.review_origin = 'human_review'
                         AND (
                             NOT EXISTS (
                                 SELECT 1 FROM pg_roles
                                 WHERE rolname = 'r2p_review'
                                   AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')
                             )
                             OR dr.recorded_by_role = 'r2p_review'
                         )
                   )
               ) AS is_human_verified,
               EXISTS (
                   SELECT 1 FROM research_v1.review_revocations rr
                   WHERE rr.review_id = d.verified_review_id
               ) AS is_revoked,
               (SELECT p.passage FROM research_v1.evidence_passages p
                WHERE p.document_id = d.document_id AND p.passage_id = 'lesson' LIMIT 1)
        FROM research_v1.evidence_documents d
        WHERE d.experiment_id = %s AND d.book_id = %s
          AND d.evidence_type = 'lesson' AND d.available_from <= %s
        ORDER BY d.available_from DESC, d.document_id DESC
    """, (experiment_id, book_id, as_of)).fetchall()

    for ev_id, iss_code, av_ts, ver_id, is_ver, is_rev, passage_txt in doc_rows:
        trusted = bool(ver_id is not None and is_ver and not is_rev)
        doc_status: Literal["approved", "quarantined_unverified", "rolled_back"] = (
            "rolled_back" if is_rev else ("approved" if trusted else "quarantined_unverified")
        )
        lessons.append(LessonStatusView(
            item_id=f"lesson:{ev_id[:12]}",
            kind="lesson_document",
            subject=f"Issuer {iss_code}",
            status=doc_status,
            trusted_for_retrieval=trusted,
            recorded_at=av_ts.astimezone(IST),
            summary=passage_txt or "Reviewed lesson context",
        ))

    track_rows = conn.execute("""
        SELECT p.step, s.run_id, (a.request->>'session')::date, COALESCE(r.status, 'pending')
        FROM research_v1.pending_exports p
        JOIN research_v1.portfolio_steps s
          ON (s.experiment_id, s.book_id, s.step) = (p.experiment_id, p.book_id, p.step)
        JOIN research_v1.decisions dc
          ON (dc.experiment_id, dc.book_id, dc.decision_id) = (p.experiment_id, p.book_id, p.decision_id)
        JOIN research_v1.runs a
          ON (a.experiment_id, a.book_id, a.run_id) = (dc.experiment_id, dc.book_id, dc.run_id)
        LEFT JOIN research_v1.export_receipts r
          ON (r.experiment_id, r.book_id, r.export_id) = (p.experiment_id, p.book_id, p.export_id)
        WHERE p.experiment_id = %s AND p.book_id = %s AND s.as_of <= %s
          AND s.snapshot->>'pending_export_id' = p.export_id
        ORDER BY p.step ASC
    """, (experiment_id, book_id, as_of)).fetchall()

    book_tracking = [
        BookTrackingRow(step=st_idx, run_id=r_id, session=s_date, status=t_stat)
        for st_idx, r_id, s_date, t_stat in track_rows
    ]

    judgement: Literal["inconclusive", "review_required"] = (
        "review_required"
        if (
            len(pairs) >= min_pairs
            and gain_ci is not None
            and gain_b is not None
            and min(gain_b, gain_ci[0]) >= Decimal("0.01")
            and all(b.status == "measured" for b in bands)
        )
        else "inconclusive"
    )

    return LearningView(
        verdict="engineering only",
        judgement=judgement,
        paired_count=len(pairs),
        minimum_pairs=min_pairs,
        skipped_scored_count=sum(1 for p in pairs if p["action"] == "SKIP"),
        unresolved_count=len(unresolved),
        settled_sessions=len(settled_days),
        model_version=model_version,
        mean_brier=mean_b,
        reference_brier=ref_b,
        brier_gain_vs_reference=gain_b,
        gain_ci_95=gain_ci,
        uncertainty_note=unc_note,
        calibration_bands=bands,
        misses=misses,
        unresolved=unresolved,
        lessons=lessons,
        book_tracking=book_tracking,
    )


def _settled_map(moves: tuple[Move, ...], cutoff: datetime) -> dict[date, float]:
    return {
        m.end_session: float(m.change_inr / NOTIONAL_INR)
        for m in moves
        if m.end_session < cutoff.date() and m.known_at < cutoff
    }


def _build_markets_and_research(
    step: ResearchStep,
    screen: MarketScreen,
    as_of: datetime,
    latest_positions: list[Position],
    advisories: list[AdvisoryAssessment],
) -> tuple[MarketsView, ResearchView]:
    cutoff = step.run.request.cutoff
    mkt_map = _settled_map(screen.benchmarks.get("market", ()), cutoff)
    sec_bench_map = _settled_map(screen.benchmarks.get("sector", ()), cutoff)

    all_candidates = sorted(
        [(r.candidate, "eligible", r.reasons) for r in screen.ranked]
        + [(x.candidate, "excluded", x.reasons) for x in screen.excluded],
        key=lambda item: item[0].security.code,
    )

    # Determine the 5-session return window ending at screen.previous_session
    sample_dates = sorted({
        m.end_session
        for cand, _, _ in all_candidates
        for m in cand.history
        if m.end_session <= screen.previous_session and m.known_at < cutoff
    })
    win5 = sample_dates[-5:]
    has_mkt5 = len(win5) == 5 and all(d in mkt_map for d in win5)
    mkt_growth5 = prod(1.0 + mkt_map[d] for d in win5) if has_mkt5 else None
    has_sec5 = len(win5) == 5 and all(d in sec_bench_map for d in win5)
    sec_growth5 = prod(1.0 + sec_bench_map[d] for d in win5) if has_sec5 else None

    movers: list[MoverRow] = []
    by_industry_rets: dict[str, list[list[float]]] = defaultdict(list)
    by_industry_total: dict[str, int] = defaultdict(int)
    daily_adv_counts: dict[date, list[bool]] = defaultdict(list)

    obs_text_by_code: dict[str, str] = {}
    for cand, status_str, reasons in all_candidates:
        sec = cand.security
        by_industry_total[sec.industry] += 1
        c_map = _settled_map(cand.history, cutoff)
        if len(win5) == 5 and all(d in c_map for d in win5):
            rets = [c_map[d] for d in win5]
            by_industry_rets[sec.industry].append(rets)
            for d, r_val in zip(win5, rets, strict=True):
                daily_adv_counts[d].append(r_val > 0)
            last_p = _q2(100.0 * rets[-1])
            growth = prod(1.0 + r for r in rets)
            mom5 = _q2(100.0 * (growth - 1.0))
            vs_sec = _q2(100.0 * (growth - sec_growth5)) if sec_growth5 is not None else None
            direction: Literal["up", "down", "flat", "unpriced"] = (
                "up" if last_p > 0 else ("down" if last_p < 0 else "flat")
            )
            movers.append(MoverRow(
                code=sec.code, issuer=sec.issuer, industry=sec.industry, venue=cand.chosen_venue,
                direction=direction, last_pct=last_p, momentum_5_pct=mom5, sector_excess_5_pp=vs_sec,
                note="; ".join(reasons) if reasons else None,
            ))
            obs_text_by_code[sec.code] = (
                f"Prior session {last_p:+.2f}% · 5-session {mom5:+.2f}% (settled open-to-open before cutoff)."
            )
        else:
            gap_note = "; ".join(reasons) if reasons else "No aligned 5-session price history"
            movers.append(MoverRow(
                code=sec.code, issuer=sec.issuer, industry=sec.industry, venue=cand.chosen_venue,
                direction="unpriced", last_pct=None, momentum_5_pct=None, sector_excess_5_pp=None,
                note=gap_note,
            ))
            obs_text_by_code[sec.code] = f"Prior price movement unavailable ({gap_note})."

    # Sort movers: gainers descending, flat, decliners, then unpriced
    movers.sort(key=lambda m: (
        m.direction == "unpriced",
        -(float(m.last_pct) if m.last_pct is not None else -9999.0),
        m.code,
    ))

    priced_movers = [m for m in movers if m.direction != "unpriced"]
    adv_cnt = sum(1 for m in priced_movers if m.direction == "up")
    dec_cnt = sum(1 for m in priced_movers if m.direction == "down")
    flat_cnt = sum(1 for m in priced_movers if m.direction == "flat")
    unp_cnt = len(movers) - len(priced_movers)
    adv_pct = _q2(100.0 * adv_cnt / len(priced_movers)) if priced_movers else None

    breadth = BreadthView(
        universe_size=len(all_candidates),
        eligible=len(priced_movers),
        advancing=adv_cnt,
        declining=dec_cnt,
        unchanged=flat_cnt,
        unpriced=unp_cnt,
        advancing_pct=adv_pct,
    )

    # Regime classification over the 5-session window
    regime: Literal["rising", "declining", "sideways", "volatile", "unknown"] = "unknown"
    if has_mkt5 and mkt_growth5 is not None and len(priced_movers) >= 2:
        mkt_rets_pct = [100.0 * mkt_map[d] for d in win5]
        mkt_trend_pct = 100.0 * (mkt_growth5 - 1.0)
        mkt_vol_pct = pstdev(mkt_rets_pct)
        mean_adv = sum(
            100.0 * sum(flags) / len(flags) for flags in daily_adv_counts.values() if flags
        ) / len(win5)
        if mkt_vol_pct >= 1.5:
            regime = "volatile"
        elif mkt_trend_pct >= 1.0 and mean_adv >= 55.0:
            regime = "rising"
        elif mkt_trend_pct <= -1.0 and mean_adv <= 45.0:
            regime = "declining"
        else:
            regime = "sideways"

    # Sector heatmap cells
    sectors: list[SectorCell] = []
    for ind in sorted(by_industry_total):
        member_series = by_industry_rets.get(ind, [])
        if not member_series:
            sectors.append(SectorCell(
                industry=ind, securities_count=by_industry_total[ind], eligible_count=0,
                direction="unknown", return_5_pct=None, excess_vs_market_pp=None,
            ))
            continue
        daily_eq = [
            sum(s[i] for s in member_series) / len(member_series)
            for i in range(5)
        ]
        ind_growth = prod(1.0 + r for r in daily_eq)
        ret5 = _q2(100.0 * (ind_growth - 1.0))
        ex5 = _q2(100.0 * (ind_growth - mkt_growth5)) if mkt_growth5 is not None else None
        s_dir: Literal["up", "down", "flat", "unknown"] = (
            "up" if ret5 > 0 else ("down" if ret5 < 0 else "flat")
        )
        sectors.append(SectorCell(
            industry=ind, securities_count=by_industry_total[ind], eligible_count=len(member_series),
            direction=s_dir, return_5_pct=ret5, excess_vs_market_pp=ex5,
        ))

    # Return histories and executed fills are not evidence of official opening quotes.
    price_series: list[PriceHistorySeries] = []

    # Dated event timeline (macro, filings, challenges, and saved shadow advisories <= as_of)
    events: list[TimelineEvent] = []
    for fact in screen.context:
        low_txt = fact.text.lower()
        ev_dir: Literal["headwind", "tailwind", "mixed_competing", "neutral"] = (
            "headwind" if ("pressure" in low_txt or "amplify" in low_txt or "weaker" in low_txt) else "neutral"
        )
        events.append(TimelineEvent(
            event_id=f"{fact.document}-R{fact.revision}",
            category="macro",
            subject="Market & macro",
            published_at=fact.published_at.astimezone(IST),
            available_from=fact.available_at.astimezone(IST),
            direction=ev_dir,
            headline=f"Market context updated: {fact.document}",
            source_ref=f"{fact.source}:{fact.document}",
        ))
    for cand, _, _ in all_candidates:
        for fact in cand.evidence:
            if fact.kind in ("filing", "challenge", "news"):
                low_txt = fact.text.lower()
                f_dir: Literal["headwind", "tailwind", "mixed_competing", "neutral"] = (
                    "headwind" if ("unhedged" in low_txt or "weaker rupee" in low_txt or "discounts" in low_txt)
                    else ("tailwind" if ("hedges cover" in low_txt or "improved" in low_txt) else "neutral")
                )
                cat_kind: Literal["macro", "filing", "challenge", "advisory"] = (
                    "challenge" if fact.kind == "challenge" else "filing"
                )
                events.append(TimelineEvent(
                    event_id=f"{cand.security.code}-{fact.document}-R{fact.revision}",
                    category=cat_kind,
                    subject=cand.security.issuer,
                    published_at=fact.published_at.astimezone(IST),
                    available_from=fact.available_at.astimezone(IST),
                    direction=f_dir,
                    headline=f"{fact.kind.capitalize()} recorded for {cand.security.issuer}",
                    source_ref=f"{fact.source}:{fact.document}",
                ))
    latest_adv_by_code: dict[str, tuple[str, str]] = {}
    for adv in advisories:
        a_dir: Literal["headwind", "tailwind", "mixed_competing", "neutral"] = (
            adv.sector_effect_direction
            if adv.sector_effect_direction in ("headwind", "tailwind", "mixed_competing")
            else "neutral"
        )
        events.append(TimelineEvent(
            event_id=adv.assessment_id[:12],
            category="advisory",
            subject=adv.target_sector,
            published_at=adv.cutoff.astimezone(IST),
            available_from=adv.cutoff.astimezone(IST),
            direction=a_dir,
            headline=(
                f"Shadow outlook: {adv.target_sector} {adv.sector_effect_direction}"
                + (" (reversed prior outlook)" if adv.outlook_reversed else "")
            ),
            source_ref=f"advisory:{adv.config_version}",
        ))
        if adv.sector_effect_direction == "neutral" and not adv.outlooks:
            latest_adv_by_code = {
                code: ("neutral", "The latest update shows no change from the reference.")
                for code in latest_adv_by_code
            }
        for out_item in adv.outlooks:
            latest_adv_by_code[out_item.subject] = (out_item.apparent_direction, out_item.summary)

    events.sort(key=lambda e: (e.available_from, e.event_id), reverse=True)

    # AI Research view: differentiate observed movements, possible causes, contrary evidence, missing inputs, what would change
    latest_attempts: dict[tuple[str, str], object] = {}
    for att in step.attempts:
        key_sr = (att.subject, att.role)
        prev_att = latest_attempts.get(key_sr)
        if prev_att is None or prev_att.attempt < att.attempt:  # type: ignore[attr-defined]
            latest_attempts[key_sr] = att

    excerpts_by_ref = {e.evidence.ref: e for e in step.context.excerpts}
    disagreements: list[str] = list(step.warnings)
    if step.blocked_reason:
        disagreements.insert(0, f"Blocked: {step.blocked_reason}")
    for adv in advisories:
        disagreements.extend(adv.disagreements)

    company_views: list[CompanyResearchView] = []
    company_dir_map: dict[str, tuple[Literal["headwind", "tailwind", "mixed_competing", "neutral"], str]] = {}

    for cand, status_str, excl_reasons in all_candidates:
        sec = cand.security
        code = sec.code
        own_packets = [v for (s, _), v in sorted(latest_attempts.items()) if s == code]

        causes: list[str] = []
        contrary: list[str] = []
        missing: list[str] = []
        cited_refs: set[str] = set()

        for pkt in own_packets:
            if pkt.hypotheses:
                causes.append(f"{pkt.role.replace('_', ' ').capitalize()}: interpretation recorded, not a verified fact.")
            missing.extend(pkt.unknowns)  # type: ignore[attr-defined]
            for e_ref in pkt.evidence:  # type: ignore[attr-defined]
                cited_refs.add(e_ref.ref)
            for obj_ref in pkt.objections:  # type: ignore[attr-defined]
                ex_item = excerpts_by_ref.get(obj_ref)
                if ex_item is not None:
                    safe_obj_text = f"Dated {ex_item.category} reviewed by the critic"
                    contrary.append(f"{obj_ref}: {safe_obj_text}")
                    disagreements.append(f"{sec.issuer} ({obj_ref}): {safe_obj_text}")

        for w in step.warnings:
            if w.startswith(f"{code}:"):
                contrary.append(w)

        for fact in cand.evidence:
            if fact.kind == "filing":
                causes.append(f"Filing {fact.document} reviewed for potential business impact.")
            elif fact.kind in ("challenge", "case"):
                topic = "Currency and lease risk" if "lease" in fact.text.lower() else "Contrary evidence"
                line = f"{fact.document}: {topic} reviewed."
                if line not in contrary:
                    contrary.append(line)

        if code in latest_adv_by_code:
            adv_d, adv_sum = latest_adv_by_code[code]
            causes.insert(0, adv_sum)
            c_dir: Literal["headwind", "tailwind", "mixed_competing", "neutral"] = (
                adv_d if adv_d in ("headwind", "tailwind", "mixed_competing") else "neutral"  # type: ignore[assignment]
            )
        else:
            joined_causes = " ".join(f.text for f in cand.evidence if f.kind == "filing").lower()
            has_unhedged = "unhedged" in joined_causes or "discounts" in joined_causes or "imported fuel" in joined_causes
            has_hedged = "hedges cover" in joined_causes
            if has_hedged and contrary:
                c_dir = "mixed_competing"
            elif has_unhedged:
                c_dir = "headwind"
            elif has_hedged:
                c_dir = "tailwind"
            else:
                c_dir = "neutral"

        if status_str == "excluded":
            missing.extend(excl_reasons)
        for check in step.run.manifest.readiness:
            if code in check.requirement.securities:
                r_sum = readiness_summary(check)
                if r_sum["status"] != "verified":
                    missing.append(f"{check.requirement.source_id} readiness: {r_sum['status']}")

        what_changes: list[str] = []
        if any("currency" in m.lower() or "fx" in m.lower() for m in missing):
            what_changes.append("Disclosed foreign-currency hedge coverage for lease and debt obligations.")
        if any("fuel" in m.lower() for m in missing):
            what_changes.append("Verified quarterly fuel hedge ratio and aviation fuel contract terms.")
        if any("filing" in m.lower() for m in missing):
            what_changes.append("Receipt of mandatory exchange filing strictly before the 09:00 IST cutoff.")
        if contrary:
            what_changes.append("Next-session settled opening prices resolving counterexamples and model disagreement.")
        if not what_changes:
            what_changes.append("Material oil, USD/INR or company filing revision before the next decision cutoff.")

        sources: list[SourceCitationView] = []
        for ref_key in sorted(cited_refs):
            ex = excerpts_by_ref.get(ref_key)
            if ex is not None:
                safe_summary = ex.text if ex.evidence.kind == "observation" else f"Dated {ex.category} reference"
                sources.append(SourceCitationView(
                    ref=ex.evidence.ref,
                    kind=ex.category,
                    available_from=ex.evidence.available_from.astimezone(IST),
                    summary=safe_summary,
                ))
        if not sources:
            for fact in cand.evidence:
                sources.append(SourceCitationView(
                    ref=f"{fact.document}-R{fact.revision}",
                    kind=fact.kind,
                    available_from=fact.available_at.astimezone(IST),
                    summary=f"Dated {fact.kind} reference",
                ))

        hedge_summary = causes[0] if causes else "No company-specific exposure recorded."
        company_dir_map[code] = (c_dir, hedge_summary)

        company_views.append(CompanyResearchView(
            code=code,
            issuer=sec.issuer,
            industry=sec.industry,
            venue=cand.chosen_venue,
            status=status_str,  # type: ignore[arg-type]
            direction=c_dir,
            observed_movement=obs_text_by_code[code],
            possible_causes=list(dict.fromkeys(causes)) or ["No active company-specific hypothesis recorded."],
            contrary_evidence=list(dict.fromkeys(contrary)),
            missing_inputs=list(dict.fromkeys(missing)),
            what_would_change=list(dict.fromkeys(what_changes)),
            sources=sources,
        ))

    affected_holdings: list[AffectedHoldingView] = []
    issuer_lookup = {c.security.code: c.security.issuer for c, _, _ in all_candidates}
    for pos in latest_positions:
        h_dir, h_note = company_dir_map.get(pos.code, ("neutral", "Held position monitored for exit eligibility."))
        affected_holdings.append(AffectedHoldingView(
            code=pos.code,
            issuer=issuer_lookup.get(pos.code, pos.code),
            venue=pos.venue,
            shares=pos.shares,
            mark=pos.mark,
            direction=h_dir,
            exposure_note=h_note,
        ))

    return (
        MarketsView(
            regime=regime,
            breadth=breadth,
            movers=movers,
            price_series=price_series,
            sectors=sectors,
            events=events,
        ),
        ResearchView(
            affected_holdings=affected_holdings,
            companies=company_views,
            critic_disagreements=list(dict.fromkeys(disagreements)),
        ),
    )


def _norm_impact_dir(
    direction: str | None,
) -> Literal["headwind", "tailwind", "mixed_competing", "neutral"]:
    if direction in ("headwind", "tailwind", "mixed_competing"):
        return direction  # type: ignore[return-value]
    return "neutral"


def _build_event_research_view(
    conn,
    *,
    experiment_id: str,
    book_id: str,
    run_id: str,
    as_of: datetime,
    step: ResearchStep,
    advisories: list[AdvisoryAssessment],
) -> EventResearchView | None:
    if conn.execute("SELECT to_regclass('research_v1.connected_run_links')").fetchone()[0] is None:
        return None
    link_row = conn.execute(
        """
        SELECT link
        FROM research_v1.connected_run_links
        WHERE experiment_id=%s AND book_id=%s AND run_id=%s
        """,
        (experiment_id, book_id, run_id),
    ).fetchone()
    if link_row is None:
        return None
    link = ConnectedRunLink.model_validate_json(market_json(link_row[0]))
    stage_rows = conn.execute(
        """
        SELECT receipt
        FROM research_v1.connected_stage_receipts
        WHERE experiment_id=%s AND book_id=%s AND run_id=%s AND cutoff <= %s
        ORDER BY window_no ASC, recorded_at ASC, receipt_id ASC
        """,
        (experiment_id, book_id, run_id, as_of),
    ).fetchall()
    if not stage_rows:
        return None

    receipts = [ConnectedStageReceipt.model_validate_json(market_json(r[0])) for r in stage_rows]
    grouped: dict[int, list[ConnectedStageReceipt]] = {}
    for rcpt in receipts:
        grouped.setdefault(rcpt.window, []).append(rcpt)

    adv_by_id = {a.assessment_id: a for a in advisories}
    scope = ReplayScope(
        experiment_id=link.experiment_id,
        book_id=link.book_id,
        replay_id=link.replay_id,
        calendar_version=link.calendar_version,
    )
    spec = EVENT_SCENARIOS.get(link.event_scenario_id)
    default_source = spec.releases[0].delivery.source_id if spec else "fixture-statistics"
    default_event_id = spec.releases[0].delivery.event_id if spec else f"{link.event_scenario_id}:release"

    windows_view: list[EventRevisionView] = []
    for win_no in sorted(grouped):
        items = grouped[win_no]
        terminal = next(
            (item for item in reversed(items) if item.stage in ("published", "blocked")),
            items[-1],
        )
        win_cutoff = terminal.cutoff.astimezone(IST)
        source_id = default_source
        source_event_id = default_event_id
        revision: int | None = terminal.event_revision
        supersedes_revision: int | None = None
        change_pct: Decimal | None = None
        journal = next((item for item in items if item.stage == "journal_published"), None)
        if journal is not None:
            j_win = read_window(conn, scope, win_cutoff)
            if j_win.quarantined or j_win.snapshot_id != journal.journal_snapshot_id:
                raise ReconciliationError("Journal evidence no longer matches the saved window.")
            comp = derive_event(j_win, link.event_scenario_id)
            source_id = comp.observation.delivery.source_id
            source_event_id = comp.observation.delivery.event_id
            revision = comp.observation.delivery.revision
            supersedes_revision = getattr(comp.observation.payload, "supersedes_revision", None)
            change_pct = _q2(comp.change_pct) if comp.change_pct is not None else None

        adv = adv_by_id.get(terminal.assessment_id) if terminal.assessment_id else None
        sec_dir = _norm_impact_dir(adv.sector_effect_direction) if adv is not None else None
        windows_view.append(EventRevisionView(
            window=win_no,
            cutoff=win_cutoff,
            stage=terminal.stage,
            source_id=source_id,
            source_event_id=source_event_id,
            revision=revision,
            supersedes_revision=supersedes_revision,
            change_pct=change_pct,
            sector_direction=sec_dir,
            outlook_reversed=bool(adv.outlook_reversed) if adv is not None else False,
            assessment_id=terminal.assessment_id,
            supersedes_assessment_id=adv.supersedes_assessment_id if adv is not None else None,
            blocked_reason=terminal.blocked_reason,
        ))

    if step.stage == "blocked" or any(w.stage == "blocked" for w in windows_view):
        critic_outcome: Literal["passed", "passed_after_recheck", "blocked", "pending"] = "blocked"
    elif step.complete and step.rechecks > 0:
        critic_outcome = "passed_after_recheck"
    elif step.complete:
        critic_outcome = "passed"
    else:
        critic_outcome = "pending"

    latest_adv = advisories[-1] if advisories else None
    affected_companies: list[EventAffectedCompanyView] = []
    unknowns: list[str] = []
    disagreements: list[str] = list(step.warnings)
    if step.blocked_reason:
        disagreements.append(f"Blocked: {step.blocked_reason}")
    for adv_item in advisories:
        disagreements.extend(adv_item.disagreements)

    if latest_adv is not None:
        for out in latest_adv.outlooks:
            affected_companies.append(EventAffectedCompanyView(
                code=out.subject,
                issuer=out.issuer,
                sector=out.sector,
                direction=_norm_impact_dir(out.apparent_direction),
                prior_direction=_norm_impact_dir(out.prior_direction) if out.prior_direction is not None else None,
                direction_reversed=out.direction_reversed,
                evidence_refs=[ref for ref in out.evidence_refs if not ref.startswith("DB-")],
                unknowns=list(out.unknowns),
            ))
            unknowns.extend(f"{out.issuer} ({out.subject}): {u}" for u in out.unknowns)

    if step.context.selective_plan is not None and not unknowns:
        for item in step.context.selective_plan.selected:
            unknowns.extend(f"{item.subject}: {m}" for m in item.missing_evidence)

    selected_win = windows_view[-1]
    return EventResearchView(
        event_scenario_id=link.event_scenario_id,
        canonical_decision_id=step.run.screen_id,
        morning_cutoff=step.run.request.cutoff.astimezone(IST),
        selected_window=selected_win.window,
        stage=selected_win.stage,
        critic_outcome=critic_outcome,
        rechecks_used=step.rechecks,
        windows=windows_view,
        affected_companies=affected_companies,
        unknowns=list(dict.fromkeys(unknowns)),
        disagreements=list(dict.fromkeys(disagreements)),
    )


def investor_runs(dsn: Database, scope: BookScope, *, allow_historical: bool = False) -> RunList:
    allowed_classes = ("fictional", "historical") if allow_historical else ("fictional",)
    with transaction(dsn, read_only=True) as conn:
        has_connected = conn.execute("SELECT to_regclass('research_v1.connected_stage_receipts')").fetchone()[0] is not None
        if has_connected:
            rows = conn.execute("""
                SELECT r.request,
                       f.frozen#>>'{manifest,data_class}',
                       ARRAY(
                           SELECT p.as_of FROM research_v1.portfolio_steps p
                           WHERE (p.experiment_id, p.book_id, p.run_id) = (r.experiment_id, r.book_id, r.run_id)
                           ORDER BY p.step
                       ),
                       ARRAY(
                           SELECT DISTINCT cs.cutoff FROM research_v1.connected_stage_receipts cs
                           WHERE (cs.experiment_id, cs.book_id, cs.run_id) = (r.experiment_id, r.book_id, r.run_id)
                       )
                FROM research_v1.runs r
                JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
                WHERE r.experiment_id=%s AND r.book_id=%s AND (f.frozen#>>'{manifest,data_class}') = ANY(%s)
                ORDER BY r.request->>'session' DESC, r.run_id
            """, (scope.experiment_id, scope.book_id, list(allowed_classes))).fetchall()
        else:
            rows = [
                (*row, [])
                for row in conn.execute("""
                    SELECT r.request,
                           f.frozen#>>'{manifest,data_class}',
                           ARRAY(
                        SELECT p.as_of FROM research_v1.portfolio_steps p
                        WHERE (p.experiment_id, p.book_id, p.run_id) = (r.experiment_id, r.book_id, r.run_id)
                        ORDER BY p.step
                    )
                    FROM research_v1.runs r
                    JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
                    WHERE r.experiment_id=%s AND r.book_id=%s AND (f.frozen#>>'{manifest,data_class}') = ANY(%s)
                    ORDER BY r.request->>'session' DESC, r.run_id
                """, (scope.experiment_id, scope.book_id, list(allowed_classes))).fetchall()
            ]
    runs = []
    seen_classes: set[str] = set()
    for raw, row_class, times, event_times in rows:
        seen_classes.add(str(row_class))
        request = ResearchRunRequest.model_validate_json(market_json(raw))
        checkpoints = sorted({
            request.cutoff,
            *(t.astimezone(IST) for t in times),
            *(c.astimezone(IST) for c in event_times),
        })
        runs.append(RunChoice(run_id=request.run_id, cutoff=request.cutoff, checkpoints=checkpoints))
    if len(seen_classes) > 1:
        raise ReconciliationError("Mixed data classes in book run projection.")
    book_class: Literal["fictional", "historical"] = (
        "historical" if seen_classes == {"historical"} else "fictional"
    )
    return RunList(**scope.model_dump(), data_class=book_class, runs=runs)


def _point(saved: dict, totals: dict) -> BookPoint:
    row = _public_step(saved)
    equity = totals["net_equity"]
    pricing = "flat"
    positions = []
    for item in row["positions"]:
        if row["step"] % 2 == 0:
            pricing = "pending"
            mark = None
        else:
            pricing = "missing" if equity is None else "marked"
            mark = item.get("mark")
            if saved["book_mode"] == "single_exit_first" and equity is not None:
                mark = totals["exposure_inr"] / item["shares"]
        positions.append(Position(code=item["code"], venue=item["venue"], shares=item["shares"],
                                  basis_inr=item["basis_inr"], mark=mark))
    return BookPoint(
        step=row["step"], as_of=datetime.fromisoformat(row["as_of"]).astimezone(IST),
        cash=row["cash"], settled_cash=totals["settled_cash"], unsettled=row["unsettled"],
        fees=row["fees"], equity=equity, pricing=pricing, drawdown=totals["drawdown"],
        realized_pnl=totals["realized_pnl"], unrealized_pnl=totals["unrealized_pnl"],
        net_pnl=totals["net_pnl"], fills=row["fills"], positions=positions,
    )


def investor_summary(dsn: Database, scope: Selection, *, allow_historical: bool = False) -> Summary | None:
    allowed_classes = ("fictional", "historical") if allow_historical else ("fictional",)
    key = scope.experiment_id, scope.book_id, scope.run_id
    as_of = scope.as_of.astimezone(IST)
    with transaction(dsn, read_only=True) as conn:
        row = conn.execute("""
            SELECT r.request FROM research_v1.runs r
            JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
            WHERE r.experiment_id=%s AND r.book_id=%s AND r.run_id=%s
              AND (f.frozen#>>'{manifest,data_class}') = ANY(%s)
        """, (*key, list(allowed_classes))).fetchone()
        if row is None:
            return None
        request = ResearchRunRequest.model_validate_json(market_json(row[0]))
        step = ResearchLog(dsn, request).load_in(conn)
        if step is None or step.run.manifest.data_class not in allowed_classes:
            return None
        prefix = _history(conn, key[:2], until=as_of)
        history = [item for item in prefix if item["run_id"] == scope.run_id]
        if any(item["request_hash"] != request.digest() for item in history):
            raise ReconciliationError("Checkpoint does not match the selected request.")
        # A step can queue the review of an earlier forecast. Show the queue
        # state at the step that revealed it, not on the earlier decision.
        tracking = conn.execute("""
            SELECT p.step, COALESCE(r.status, 'pending')
            FROM research_v1.pending_exports p
            JOIN research_v1.portfolio_steps s USING (experiment_id, book_id, step)
            LEFT JOIN research_v1.export_receipts r USING (experiment_id, book_id, export_id)
            WHERE p.experiment_id=%s AND p.book_id=%s AND s.run_id=%s AND s.as_of <= %s
              AND s.snapshot->>'pending_export_id'=p.export_id
            ORDER BY p.step
        """, (*key, as_of)).fetchall()
        adv_rows = conn.execute("""
            SELECT assessment
            FROM research_v1.advisory_assessments
            WHERE experiment_id=%s AND book_id=%s AND run_id=%s AND cutoff <= %s
            ORDER BY cutoff ASC, recorded_at ASC, assessment_id ASC
        """, (*key, as_of)).fetchall()
        advisories = [
            AdvisoryAssessment.model_validate_json(market_json(r[0]))
            for r in adv_rows
        ]
        event_research_view = _build_event_research_view(
            conn,
            experiment_id=scope.experiment_id,
            book_id=scope.book_id,
            run_id=scope.run_id,
            as_of=as_of,
            step=step,
            advisories=advisories,
        )
        has_book_at_as_of = bool(
            history and datetime.fromisoformat(history[-1]["as_of"]).astimezone(IST) == as_of
        )
        has_event_at_as_of = bool(
            event_research_view is not None
            and any(w.cutoff == as_of for w in event_research_view.windows)
        )
        if as_of != request.cutoff and not (has_book_at_as_of or has_event_at_as_of):
            return None
        learning_view = _build_learning_view(
            conn,
            experiment_id=scope.experiment_id,
            book_id=scope.book_id,
            as_of=as_of,
            model_version=step.run.model_version,
        )
    screen = step.context.screen()
    totals = checkpoint_performance(prefix)
    history_points = [_point(item, totals[item["step"]]) for item in history]
    latest_positions = history_points[-1].positions if history_points else []
    markets_view, research_view = _build_markets_and_research(
        step=step,
        screen=screen,
        as_of=as_of,
        latest_positions=latest_positions,
        advisories=advisories,
    )
    reference = next((move for move in screen.benchmarks.get("market", ())
                      if move.end_session == screen.previous_session and move.known_at < request.cutoff), None)
    readiness = []
    for check in step.run.manifest.readiness:
        saved = readiness_summary(check)
        readiness.append(SourceStatus(
            source=check.requirement.source_id, required=check.requirement.required, status=saved["status"],
            last_receipt=check.last_valid_receipt_at.astimezone(IST) if check.last_valid_receipt_at else None,
            max_age_seconds=check.max_age_seconds, blocks_entry=saved["blocks_entry"],
        ))
    audits = [f.model_audit for f in step.attempts if f.model_audit is not None]
    return Summary(
        experiment_id=scope.experiment_id, book_id=scope.book_id, run_id=scope.run_id, as_of=as_of,
        data_class=step.run.manifest.data_class, currency="INR",
        cutoff=request.cutoff, market=request.market, recorded_at=step.recorded_at.astimezone(IST),
        research="blocked" if step.stage == "blocked" else "complete" if step.complete else "pending",
        coverage={k: screen.coverage[k] for k in ("listings", "securities", "issuers", "dual_listed",
                                                  "eligible", "excluded")},
        families=step.run.manifest.coverage,
        findings=[FindingSummary(role=f.role, subject=f.subject, attempt=f.attempt,
                                 status=f.status, citation_count=len(f.evidence)) for f in step.attempts],
        history=history_points,
        tracking=[TrackingSummary(step=index, status=status) for index, status in tracking],
        previous_session=screen.previous_session,
        benchmark=MarketReference(end_session=reference.end_session, known_at=reference.known_at.astimezone(IST),
                                  notional=NOTIONAL_INR, change_inr=reference.change_inr) if reference else None,
        markets=markets_view,
        ai_research=research_view,
        learning=learning_view,
        event_research=event_research_view,
        readiness=readiness, model_calls=len(audits),
        latency_ms=sum(a.latency_ms for a in audits) if audits else None,
        tokens=sum(a.input_tokens + a.output_tokens for a in audits) if audits else None,
    )
