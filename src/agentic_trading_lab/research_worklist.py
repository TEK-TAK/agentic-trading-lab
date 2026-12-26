"""Bounded research shortlist, separate held-risk review and deferred-name audit (`research-worklist.v1`).

Prioritization directs limited research attention only; it never overrides scanner vetoes,
risk limits or simulator fill rules, and never promises an exit fill on a held share.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import TYPE_CHECKING, Literal, Self

from pydantic import Field, model_validator

from .evidence_records import EvidenceWindow, FictionalEvidence
from .exposure_graph import (
    CompanyExposure,
    EventShock,
    ExposureReport,
    HeldPosition,
    RelationshipPack,
    build_exposure_graph,
    explain_event_exposure,
)
from .fundamental_features import (
    FundamentalEventFeatures,
    FundamentalMacroPack,
    SecurityFundamentalFeatures,
    fundamental_event_features,
)
from .market import Candidate, market_digest
from .market_features import MarketFeatures, SecurityFeatures, market_features
from .market_regimes import (
    ConditionConfig,
    MarketConditions,
    RegimeLabel,
    SecurityAnomalyRow,
    market_conditions,
)
from .market_snapshot import MarketSnapshot
from .research_context import (
    BRANCHES,
    CompanyResearchPlan,
    DeferredWorkItem,
    Excerpt,
    FrozenResearchContext,
    HeldRiskItem,
    ResearchSource,
    SelectiveResearchPlan,
    SupplementalBranch,
    SupplementalRoleAssignment,
)
from .research_contracts import Digest, EvidenceRef, Identifier, Text, _Record
from .simulator import ValidationError

if TYPE_CHECKING:
    from .supervised_research import ResearchStep

_SCORE_QUANT = Decimal("0.000001")
_ONE = Decimal("1")
_ZERO = Decimal("0")


def _q6(value: Decimal) -> Decimal:
    clamped = min(_ONE, max(_ZERO, value))
    return clamped.quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)


class WorklistConfig(_Record):
    """Versioned shortlist budget, audit sample size and priority weights."""

    rules_version: Literal["worklist-rules.v1"] = "worklist-rules.v1"
    shortlist_cap: int = Field(default=20, ge=1, le=20)
    audit_sample_size: int = Field(default=3, ge=0, le=20)
    event_weight: Decimal = Field(default=Decimal("0.35"), ge=0, le=1)
    exposure_weight: Decimal = Field(default=Decimal("0.30"), ge=0, le=1)
    novelty_weight: Decimal = Field(default=Decimal("0.20"), ge=0, le=1)
    movement_weight: Decimal = Field(default=Decimal("0.15"), ge=0, le=1)

    @model_validator(mode="after")
    def check_weights(self) -> Self:
        total = self.event_weight + self.exposure_weight + self.novelty_weight + self.movement_weight
        if total != _ONE:
            raise ValueError("Worklist priority weights must sum to 1.")
        return self


class WorklistExclusion(_Record):
    code: Identifier
    issuer: Text
    industry: Text
    available_venues: tuple[str, ...]
    chosen_venue: str | None
    reasons: tuple[str, ...]


class PriorityBreakdown(_Record):
    priority_score: Decimal
    event_relevance: Decimal
    exposure_score: Decimal
    novelty_score: Decimal
    unusual_movement: Decimal


class ShortlistEntry(_Record):
    rank: int = Field(ge=1)
    code: Identifier
    issuer: Text
    industry: Text
    chosen_venue: str
    available_venues: tuple[str, ...]
    scores: PriorityBreakdown
    selection_reasons: tuple[str, ...]
    scanner_vetoes: tuple[str, ...]
    missing_inputs: tuple[str, ...]


class DeferredEntry(_Record):
    rank: int = Field(ge=1)
    code: Identifier
    issuer: Text
    industry: Text
    chosen_venue: str
    available_venues: tuple[str, ...]
    scores: PriorityBreakdown
    deferral_reason: Text
    missing_inputs: tuple[str, ...]


class DeferredAuditEntry(_Record):
    code: Identifier
    issuer: Text
    original_rank: int = Field(ge=1)
    audit_key: Digest
    priority_score: Decimal
    missed_event_flags: tuple[str, ...]


class WorklistBudget(_Record):
    rules_version: Identifier
    regime_label: RegimeLabel
    expected_listings: int | None
    active_listings: int
    dual_listed_securities: int
    universe_securities: int
    held_securities_count: int
    excluded_securities_count: int
    eligible_candidates_count: int
    shortlist_cap: int
    shortlisted_count: int
    deferred_count: int
    audit_sample_cap: int
    audit_sample_count: int


class ResearchWorklist(_Record):
    version: Literal["research-worklist.v1"] = "research-worklist.v1"
    data_class: Literal["fictional"] = "fictional"
    policy_status: Literal["shadow_worklist_only"] = "shadow_worklist_only"
    config: WorklistConfig
    cutoff: datetime
    snapshot_hash: Digest
    regime: RegimeLabel
    budget: WorklistBudget
    held_risk_review: tuple[HeldRiskItem, ...]
    shortlist: tuple[ShortlistEntry, ...]
    deferred: tuple[DeferredEntry, ...]
    deferred_audit_sample: tuple[DeferredAuditEntry, ...]
    exclusions: tuple[WorklistExclusion, ...]

    @property
    def worklist_id(self) -> str:
        return market_digest(self.model_dump(mode="json"))


def _score_candidate(
    *,
    code: str,
    config: WorklistConfig,
    event_window_hours: int,
    f_row: SecurityFundamentalFeatures | None,
    exp_row: CompanyExposure | None,
    anom_row: SecurityAnomalyRow | None,
) -> tuple[PriorityBreakdown, tuple[str, ...], tuple[str, ...]]:
    reasons: list[str] = []
    missing: list[str] = []

    if f_row is not None:
        missing.extend(f_row.gaps)
    if exp_row is not None:
        missing.extend(exp_row.unknowns)
    if anom_row is not None:
        missing.extend(anom_row.gaps)

    # 1. Event relevance
    ev_rel = _ZERO
    if exp_row is not None:
        if exp_row.direct_and_sector_pathways:
            strength = exp_row.hypothesis.max_pathway_strength
            ev_rel = Decimal("0.60") + (Decimal(str(strength)) * Decimal("0.40") if strength is not None else Decimal("0.20"))
            reasons.append(f"linked to shock via direct/sector pathway ({exp_row.hypothesis.net_direction})")
        elif exp_row.indirect_pathways:
            strength = exp_row.hypothesis.max_pathway_strength
            ev_rel = Decimal("0.50") + (Decimal(str(strength)) * Decimal("0.30") if strength is not None else Decimal("0.15"))
            reasons.append(f"linked to shock via indirect supply-chain pathway ({exp_row.hypothesis.net_direction})")
    if f_row is not None and ((f_row.filing_count_window or 0) > 0 or (f_row.news_count_window or 0) > 0):
        ev_rel += Decimal("0.20")
        reasons.append("issuer event in window")
    ev_rel = _q6(ev_rel)

    # 2. Structural exposure magnitude
    exp_score = _ZERO
    if exp_row is not None:
        hyp = exp_row.hypothesis
        if hyp.unhedged_exposure_pct is not None:
            exp_score = Decimal(str(hyp.unhedged_exposure_pct)) / Decimal("100")
            reasons.append(f"unhedged exposure {hyp.unhedged_exposure_pct:.1f}%")
        elif hyp.hedge_status == "unknown":
            exp_score = Decimal("0.75")
            reasons.append("exposed with unknown hedge protection")
        elif hyp.revenue_exposure_pct is not None:
            exp_score = Decimal(str(hyp.revenue_exposure_pct)) / Decimal("100")
            reasons.append(f"commodity revenue exposure {hyp.revenue_exposure_pct:.1f}%")
        else:
            exp_score = Decimal("0.50")
        if hyp.contrary_pathways:
            exp_score += Decimal("0.15")
            reasons.append("competing exposure pathways")
    elif f_row is not None and f_row.fx_debt_share_pct is not None and f_row.fx_debt_share_pct > 0:
        exp_score = Decimal(str(f_row.fx_debt_share_pct)) / Decimal("100")
    exp_score = _q6(exp_score)

    # 3. Information novelty
    nov_score = _ZERO
    if f_row is not None:
        if f_row.hours_since_last_event is not None and f_row.hours_since_last_event <= event_window_hours:
            freshness = max(0.0, 1.0 - (f_row.hours_since_last_event / float(event_window_hours)))
            nov_score += Decimal(str(freshness)) * Decimal("0.50")
        if (f_row.correction_count_window or 0) > 0:
            nov_score += Decimal("0.25")
            reasons.append("recent revision correction")
        if (f_row.revenue_surprise_pct is not None and abs(f_row.revenue_surprise_pct) >= 5.0) or (
            f_row.operating_kpi_surprise_pp is not None and abs(f_row.operating_kpi_surprise_pp) >= 1.0
        ):
            nov_score += Decimal("0.25")
            reasons.append("material announcement surprise")
    nov_score = _q6(nov_score)

    # 4. Unusual movement
    mov_score = _ZERO
    if anom_row is not None and anom_row.severity_ratio is not None and anom_row.severity_ratio > 0:
        mov_score = _q6(Decimal(str(anom_row.severity_ratio)) / Decimal("2"))
        if anom_row.triggered_flags:
            reasons.append("anomaly flags: " + ", ".join(anom_row.triggered_flags))

    composite = (
        config.event_weight * ev_rel
        + config.exposure_weight * exp_score
        + config.novelty_weight * nov_score
        + config.movement_weight * mov_score
    ).quantize(_SCORE_QUANT, rounding=ROUND_HALF_UP)

    if not reasons:
        reasons.append("eligible baseline candidate")

    return (
        PriorityBreakdown(
            priority_score=composite,
            event_relevance=ev_rel,
            exposure_score=exp_score,
            novelty_score=nov_score,
            unusual_movement=mov_score,
        ),
        tuple(dict.fromkeys(reasons)),
        tuple(dict.fromkeys(missing)),
    )


def build_research_worklist(
    snapshot: MarketSnapshot,
    *,
    holdings: tuple[HeldPosition, ...] = (),
    relationships: RelationshipPack | None = None,
    shock: EventShock | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    evidence: FictionalEvidence | EvidenceWindow | None = None,
    config: WorklistConfig | None = None,
    condition_config: ConditionConfig | None = None,
    at: datetime | None = None,
    event_window_hours: int = 24,
) -> ResearchWorklist:
    """Build a deterministic research shortlist, separate held-risk review and deferred audit sample."""
    manifest, screen = snapshot.manifest, snapshot.screen
    if (manifest.data_class != "fictional" or snapshot.readiness.source.data_class != "fictional"
            or not snapshot.readiness.allowed or snapshot.readiness.purpose != "paper"
            or "paper" not in manifest.permitted_uses):
        raise ValidationError("Research worklist requires an admitted fictional paper snapshot.")
    if (shock is None) != (relationships is None):
        raise ValidationError("Provide both shock and relationships together, or omit both.")

    cfg = config or WorklistConfig()
    cutoff = screen.cutoff if at is None else at
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValidationError("Worklist cutoff requires an explicit timezone.")
    if cutoff < screen.cutoff:
        raise ValidationError("Worklist cutoff cannot precede the admitted snapshot cutoff.")

    m_features: MarketFeatures = market_features(snapshot)
    f_features: FundamentalEventFeatures = fundamental_event_features(
        snapshot, pack=fundamentals_pack, evidence=evidence, at=cutoff, event_window_hours=event_window_hours,
    )
    conditions: MarketConditions = market_conditions(snapshot, config=condition_config)
    exposure_report: ExposureReport | None = None
    if shock is not None and relationships is not None:
        exposure_report = explain_event_exposure(
            snapshot,
            relationships=relationships,
            shock=shock,
            fundamentals_pack=fundamentals_pack,
            evidence=evidence,
            holdings=holdings,
            at=cutoff,
        )

    f_by_code: dict[str, SecurityFundamentalFeatures] = {r.code: r for r in f_features.rows}
    exp_by_code: dict[str, CompanyExposure] = (
        {imp.code: imp for imp in exposure_report.impacts} if exposure_report is not None else {}
    )
    anom_by_code: dict[str, SecurityAnomalyRow] = {a.code: a for a in conditions.anomalies}
    m_excl_by_code: dict[str, str] = {x.code: x.reason for x in m_features.exclusions}

    # Canonicalize holdings by security code regardless of caller submission order.
    held_by_code: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for pos in holdings:
        held_by_code[pos.code][pos.venue] += pos.shares

    candidates_by_code: dict[str, Candidate] = {}
    ranked_by_code = {r.candidate.security.code: r for r in screen.ranked}
    research_codes = {c.security.code for c in snapshot.research_candidates}
    excluded_by_code = {x.candidate.security.code: x for x in screen.excluded}
    for cand in [r.candidate for r in (*screen.ranked, *screen.excluded)]:
        candidates_by_code[cand.security.code] = cand

    # 1. Separate Held-Risk Review (outside shortlist_cap; retains suspended/delisted holdings without promising fills)
    held_review: list[HeldRiskItem] = []
    for code in sorted(held_by_code):
        venue_shares = held_by_code[code]
        venues_sorted = tuple(sorted(venue_shares))
        total_sh = sum(venue_shares.values())
        cand_opt = candidates_by_code.get(code)
        issuer = cand_opt.security.issuer if cand_opt is not None else "unknown_delisted_issuer"
        industry = cand_opt.security.industry if cand_opt is not None else "unknown"

        restrictions: dict[str, str | None] = {
            v: snapshot.membership.exit_restriction(code, v) for v in venues_sorted
        }
        tradable = tuple(v for v in venues_sorted if restrictions[v] is None)
        exp_item = exp_by_code.get(code)
        anom_item = anom_by_code.get(code)
        f_item = f_by_code.get(code)

        rev_reasons: list[str] = ["existing holding requires mandatory risk review"]
        for v, rest in restrictions.items():
            if rest is not None:
                rev_reasons.append(f"{v}: {rest}")
        if code in excluded_by_code:
            rev_reasons.extend(excluded_by_code[code].reasons)
        if exp_item is not None:
            rev_reasons.append(f"shock exposure: {exp_item.hypothesis.net_direction} ({exp_item.hypothesis.hedge_status})")
        if anom_item is not None and anom_item.triggered_flags:
            rev_reasons.append("anomalies: " + ", ".join(anom_item.triggered_flags))

        unknowns: list[str] = []
        if exp_item is not None:
            unknowns.extend(exp_item.unknowns)
        elif f_item is not None:
            unknowns.extend(f_item.gaps)
        if code in m_excl_by_code:
            unknowns.append(m_excl_by_code[code])

        if not tradable:
            exec_note = (
                "Held position retained for risk monitoring only; exit is restricted "
                "and no fill is promised or executable."
            )
        else:
            exec_note = (
                "Held position eligible for risk and exit review; no fill is promised without "
                "a verified opening quote and positive simulator capacity."
            )

        held_review.append(HeldRiskItem(
            code=code,
            issuer=issuer,
            industry=industry,
            held_venues=venues_sorted,
            total_shares=total_sh,
            exit_restrictions=restrictions,
            tradable_exit_venues=tradable,
            exposure_direction=exp_item.hypothesis.net_direction if exp_item is not None else None,
            hedge_status=exp_item.hypothesis.hedge_status if exp_item is not None else None,
            anomaly_flags=anom_item.triggered_flags if anom_item is not None else (),
            unknowns=tuple(dict.fromkeys(unknowns)),
            review_reasons=tuple(dict.fromkeys(rev_reasons)),
            execution_note=exec_note,
        ))

    # 2. Exclusions vs Eligible Non-Held Shortlist Candidates
    exclusions: list[WorklistExclusion] = []
    scored_pool: list[tuple[Decimal, str, Candidate, PriorityBreakdown, tuple[str, ...], tuple[str, ...], tuple[str, ...]]] = []

    for code in sorted(candidates_by_code):
        cand = candidates_by_code[code]
        avail_venues = tuple(sorted({v.venue for v in cand.venues}))
        if code in held_by_code:
            # Held positions are reviewed in held_risk_review outside the 20-name shortlist cap.
            continue
        if code not in research_codes or cand.chosen_venue is None:
            reasons = excluded_by_code[code].reasons if code in excluded_by_code else ("no eligible venue",)
            exclusions.append(WorklistExclusion(
                code=code,
                issuer=cand.security.issuer,
                industry=cand.security.industry,
                available_venues=avail_venues,
                chosen_venue=cand.chosen_venue,
                reasons=reasons,
            ))
            continue

        entry = ranked_by_code.get(code) or excluded_by_code[code]
        breakdown, sel_reasons, miss_inputs = _score_candidate(
            code=code,
            config=cfg,
            event_window_hours=event_window_hours,
            f_row=f_by_code.get(code),
            exp_row=exp_by_code.get(code),
            anom_row=anom_by_code.get(code),
        )
        scored_pool.append((
            breakdown.priority_score,
            code,
            cand,
            breakdown,
            sel_reasons,
            entry.reasons,
            miss_inputs + (("prices unavailable",) if code not in ranked_by_code else ()),
        ))

    # Stable ranking: descending quantized Decimal score, then ascending stable security ID (`code`).
    scored_pool.sort(key=lambda item: (-item[0], item[1]))

    shortlist: list[ShortlistEntry] = []
    deferred: list[DeferredEntry] = []
    cutoff_score = scored_pool[cfg.shortlist_cap - 1][0] if len(scored_pool) >= cfg.shortlist_cap else None
    cutoff_code = scored_pool[cfg.shortlist_cap - 1][1] if len(scored_pool) >= cfg.shortlist_cap else None

    for rank, (_, code, cand, breakdown, sel_reasons, vetoes, miss_inputs) in enumerate(scored_pool, start=1):
        avail_venues = tuple(sorted({v.venue for v in cand.venues}))
        assert cand.chosen_venue is not None
        if rank <= cfg.shortlist_cap:
            shortlist.append(ShortlistEntry(
                rank=rank,
                code=code,
                issuer=cand.security.issuer,
                industry=cand.security.industry,
                chosen_venue=cand.chosen_venue,
                available_venues=avail_venues,
                scores=breakdown,
                selection_reasons=sel_reasons,
                scanner_vetoes=vetoes,
                missing_inputs=miss_inputs,
            ))
        else:
            tie_note = (
                f"tied at {breakdown.priority_score} behind {cutoff_code} by stable ID tie-breaker"
                if breakdown.priority_score == cutoff_score
                else f"priority score {breakdown.priority_score} below rank-{cfg.shortlist_cap} cutoff {cutoff_score} ({cutoff_code})"
            )
            deferred.append(DeferredEntry(
                rank=rank,
                code=code,
                issuer=cand.security.issuer,
                industry=cand.security.industry,
                chosen_venue=cand.chosen_venue,
                available_venues=avail_venues,
                scores=breakdown,
                deferral_reason=f"Deferred beyond shortlist budget {cfg.shortlist_cap}: {tie_note}.",
                missing_inputs=miss_inputs,
            ))

    # 3. Deterministic Audit Sample of Deferred Names (hash-seeded across the deferred tail)
    shock_sig = (
        f"{shock.source_id}:{shock.event_id}:{shock.revision}:{shock.factor_id}:{shock.direction}"
        if shock is not None else "no_shock"
    )
    audit_candidates: list[DeferredAuditEntry] = []
    for d_entry in deferred:
        code = d_entry.code
        a_key = market_digest((
            "deferred-audit.v1",
            screen.snapshot_hash,
            shock_sig,
            cfg.rules_version,
            code,
        ))
        missed_flags: list[str] = []
        f_item = f_by_code.get(code)
        exp_item = exp_by_code.get(code)
        anom_item = anom_by_code.get(code)
        if f_item is not None and (f_item.filing_count_window or 0) > 0:
            missed_flags.append("has_window_filing")
        if f_item is not None and (f_item.news_count_window or 0) > 0:
            missed_flags.append("has_window_news")
        if exp_item is not None:
            missed_flags.append(f"has_shock_pathway:{exp_item.hypothesis.net_direction}")
            if exp_item.hypothesis.hedge_status == "unknown":
                missed_flags.append("has_unknown_hedge")
        if anom_item is not None and anom_item.triggered_flags:
            missed_flags.append("has_anomaly_flag")
        audit_candidates.append(DeferredAuditEntry(
            code=code,
            issuer=d_entry.issuer,
            original_rank=d_entry.rank,
            audit_key=a_key,
            priority_score=d_entry.scores.priority_score,
            missed_event_flags=tuple(dict.fromkeys(missed_flags)),
        ))

    audit_candidates.sort(key=lambda item: (item.audit_key, item.code))
    audit_sample = tuple(audit_candidates[:cfg.audit_sample_size])

    active_listings = len(snapshot.membership.listings)
    dual_listed = sum(len({v.venue for v in c.venues}) > 1 for c in candidates_by_code.values())
    held_in_universe = sum(1 for c in held_by_code if c in candidates_by_code)

    budget = WorklistBudget(
        rules_version=cfg.rules_version,
        regime_label=conditions.regime.label,
        expected_listings=snapshot.membership.expected_listings,
        active_listings=active_listings,
        dual_listed_securities=dual_listed,
        universe_securities=len(candidates_by_code),
        held_securities_count=len(held_by_code),
        excluded_securities_count=len(exclusions),
        eligible_candidates_count=len(scored_pool),
        shortlist_cap=cfg.shortlist_cap,
        shortlisted_count=len(shortlist),
        deferred_count=len(deferred),
        audit_sample_cap=cfg.audit_sample_size,
        audit_sample_count=len(audit_sample),
    )
    if held_in_universe + len(exclusions) + len(scored_pool) != len(candidates_by_code):
        raise ValidationError("Worklist universe partition failed reconciliation.")

    return ResearchWorklist(
        config=cfg,
        cutoff=cutoff,
        snapshot_hash=screen.snapshot_hash,
        regime=conditions.regime.label,
        budget=budget,
        held_risk_review=tuple(held_review),
        shortlist=tuple(shortlist),
        deferred=tuple(deferred),
        deferred_audit_sample=audit_sample,
        exclusions=tuple(exclusions),
    )


def attach_selective_plan(
    context: FrozenResearchContext,
    snapshot: MarketSnapshot,
    *,
    worklist: ResearchWorklist | None = None,
    holdings: tuple[HeldPosition, ...] = (),
    relationships: RelationshipPack | None = None,
    shock: EventShock | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    evidence: FictionalEvidence | EvidenceWindow | None = None,
    prior_steps: Sequence["ResearchStep"] = (),
    config: WorklistConfig | None = None,
    event_window_hours: int = 24,
) -> FrozenResearchContext:
    """Attach a selective role-routing plan and frozen supplemental citations to `context`."""
    cutoff = context.run.request.cutoff
    if snapshot.screen.snapshot_hash != context.run.snapshot_hash or snapshot.screen.cutoff != cutoff:
        raise ValidationError("Snapshot must match the frozen context's snapshot_hash and cutoff.")
    if (shock is None) != (relationships is None):
        raise ValidationError("Provide both shock and relationships together, or omit both.")

    wl = worklist or build_research_worklist(
        snapshot,
        holdings=holdings,
        relationships=relationships,
        shock=shock,
        fundamentals_pack=fundamentals_pack,
        evidence=evidence,
        config=config,
        at=cutoff,
        event_window_hours=event_window_hours,
    )
    if wl.snapshot_hash != context.run.snapshot_hash or wl.cutoff != cutoff:
        raise ValidationError("Worklist must match the frozen context's snapshot_hash and cutoff.")

    f_features = fundamental_event_features(
        snapshot, pack=fundamentals_pack, evidence=evidence, at=cutoff, event_window_hours=event_window_hours,
    )
    f_by_code = {r.code: r for r in f_features.rows}

    exp_by_code: dict[str, CompanyExposure] = {}
    rel_by_origin: dict[str, object] = {}
    supply_edges_by_code: dict[str, list] = defaultdict(list)
    if shock is not None and relationships is not None:
        dated_graph = build_exposure_graph(relationships, cutoff)
        rel_by_origin = {r.origin_id: r for r in dated_graph.active}
        for r in dated_graph.active:
            if r.channel == "supply_chain":
                if r.target_node.kind == "company":
                    supply_edges_by_code[r.target_node.node_id].append(r)
                if r.source_node.kind == "company":
                    supply_edges_by_code[r.source_node.node_id].append(r)
        exp_report = explain_event_exposure(
            snapshot,
            relationships=relationships,
            shock=shock,
            fundamentals_pack=fundamentals_pack,
            evidence=evidence,
            holdings=holdings,
            at=cutoff,
        )
        exp_by_code = {imp.code: imp for imp in exp_report.impacts}

    notices_by_code: dict[str, list] = defaultdict(list)
    for notice in snapshot.membership.notices:
        if notice.stage != "NONE" and notice.available_at < cutoff:
            notices_by_code[notice.code].append(notice)

    manifest = context.run.manifest
    extra_excerpts: dict[str, Excerpt] = {}

    def _add_excerpt(
        *,
        subject: str,
        category: str,
        granularity: str,
        tag: str,
        text: str,
        published_at: datetime,
        received_at: datetime,
        available_from: datetime,
        source_hash: str,
        origin_source: str,
    ) -> None:
        if available_from >= cutoff:
            return
        short_hash = market_digest((subject, category, tag, source_hash, text))[:16]
        ref_id = f"SUP-{subject}-{category[:4].upper()}-{short_hash}"
        if any(e.evidence.ref == ref_id for e in context.excerpts) or ref_id in extra_excerpts:
            return
        ref = EvidenceRef(
            ref=ref_id,
            revision_id=ref_id,
            source_hash=source_hash,
            kind="passage",
            published_at=published_at,
            received_at=received_at,
            available_from=available_from,
        )
        extra_excerpts[ref_id] = Excerpt(
            evidence=ref,
            subject=subject,
            category=category,
            granularity=granularity,
            text=text,
            source=ResearchSource.from_manifest(manifest, origin_source),
        )

    ranked_codes = {c.security.code for c in snapshot.research_candidates}
    draft_selected: list[CompanyResearchPlan] = []

    for entry in wl.shortlist:
        code = entry.code
        if code not in ranked_codes:
            continue
        f_row = f_by_code.get(code)
        exp_row = exp_by_code.get(code)
        supp_list: list[SupplementalRoleAssignment] = []
        missing: list[str] = list(entry.missing_inputs)

        # 1. Exposure analysis trigger
        exp_reasons: list[str] = []
        if exp_row is not None and exp_row.direct_and_sector_pathways:
            exp_reasons.append(
                f"active shock pathway ({exp_row.hypothesis.net_direction}, hedge={exp_row.hypothesis.hedge_status})"
            )
            for p in exp_row.direct_and_sector_pathways:
                for edge in p.edges:
                    rel_obj = rel_by_origin.get(edge.origin_id)
                    if rel_obj is not None:
                        _add_excerpt(
                            subject=code,
                            category="exposure",
                            granularity="exposure_pathway",
                            tag=edge.origin_id,
                            text=f"{edge.channel} ({edge.direction}): {edge.rationale}",
                            published_at=rel_obj.published_at,  # type: ignore[attr-defined]
                            received_at=rel_obj.received_at,  # type: ignore[attr-defined]
                            available_from=rel_obj.available_from,  # type: ignore[attr-defined]
                            source_hash=rel_obj.content_hash,  # type: ignore[attr-defined]
                            origin_source=edge.source_id,
                        )
        if f_row is not None:
            for field_key, label_val in (
                ("fuel_hedge", f_row.fuel_hedge_pct),
                ("fx_hedge", f_row.fx_hedge_pct),
                ("fx_debt_share", f_row.fx_debt_share_pct),
                ("commodity_revenue_share", f_row.commodity_revenue_share_pct),
            ):
                if label_val is not None and field_key in f_row.provenance:
                    prov = f_row.provenance[field_key]
                    exp_reasons.append(f"disclosed {field_key}={label_val:.1f}%")
                    _add_excerpt(
                        subject=code,
                        category="exposure",
                        granularity="fundamental_exposure",
                        tag=f"{prov.origin_id}-{field_key}",
                        text=f"Disclosed {field_key}: {label_val:.1f}% ({prov.raw_unit}).",
                        published_at=prov.published_at,
                        received_at=prov.received_at,
                        available_from=prov.available_from,
                        source_hash=prov.content_hash,
                        origin_source=prov.source_id,
                    )
        if exp_reasons:
            supp_list.append(SupplementalRoleAssignment(
                role="exposure_analysis", reasons=tuple(dict.fromkeys(exp_reasons)),
            ))

        # 2. Supply-chain trigger
        sc_reasons: list[str] = []
        if exp_row is not None and exp_row.indirect_pathways:
            for p in exp_row.indirect_pathways:
                sc_reasons.append(f"indirect pathway via {' -> '.join(p.via_labels)} ({p.effect})")
                for edge in p.edges:
                    rel_obj = rel_by_origin.get(edge.origin_id)
                    if rel_obj is not None:
                        _add_excerpt(
                            subject=code,
                            category="supply_chain",
                            granularity="supplier_dependency",
                            tag=edge.origin_id,
                            text=f"Supply-chain link ({edge.direction}): {edge.rationale}",
                            published_at=rel_obj.published_at,  # type: ignore[attr-defined]
                            received_at=rel_obj.received_at,  # type: ignore[attr-defined]
                            available_from=rel_obj.available_from,  # type: ignore[attr-defined]
                            source_hash=rel_obj.content_hash,  # type: ignore[attr-defined]
                            origin_source=edge.source_id,
                        )
        for rel_sc in supply_edges_by_code.get(code, ()):
            sc_reasons.append(f"supply-chain relationship {rel_sc.origin_id}")
            _add_excerpt(
                subject=code,
                category="supply_chain",
                granularity="supplier_dependency",
                tag=rel_sc.origin_id,
                text=f"Supply-chain link ({rel_sc.direction}): {rel_sc.rationale}",
                published_at=rel_sc.published_at,
                received_at=rel_sc.received_at,
                available_from=rel_sc.available_from,
                source_hash=rel_sc.content_hash,
                origin_source=rel_sc.source_id,
            )
        if sc_reasons:
            supp_list.append(SupplementalRoleAssignment(
                role="supply_chain", reasons=tuple(dict.fromkeys(sc_reasons)),
            ))

        # 3. Governance review trigger
        gov_reasons: list[str] = []
        if f_row is not None:
            if f_row.pledged_promoter_pct is not None and f_row.pledged_promoter_pct > 0.0:
                gov_reasons.append(f"promoter pledge {f_row.pledged_promoter_pct:.1f}%")
                prov = f_row.provenance["pledged_promoter"]
                _add_excerpt(
                    subject=code,
                    category="governance",
                    granularity="pledge_disclosure",
                    tag=f"{prov.origin_id}-pledge",
                    text=f"Promoter pledged shares: {f_row.pledged_promoter_pct:.1f}%.",
                    published_at=prov.published_at,
                    received_at=prov.received_at,
                    available_from=prov.available_from,
                    source_hash=prov.content_hash,
                    origin_source=prov.source_id,
                )
            if f_row.institutional_change_pp is not None and abs(f_row.institutional_change_pp) >= 1.0:
                gov_reasons.append(f"institutional stake shift {f_row.institutional_change_pp:+.1f} pp")
                if "institutional_stake" in f_row.provenance:
                    prov = f_row.provenance["institutional_stake"]
                    _add_excerpt(
                        subject=code,
                        category="governance",
                        granularity="ownership_shift",
                        tag=f"{prov.origin_id}-inst-shift",
                        text=f"Institutional stake changed by {f_row.institutional_change_pp:+.1f} pp to {f_row.institutional_stake_pct:.1f}%.",
                        published_at=prov.published_at,
                        received_at=prov.received_at,
                        available_from=prov.available_from,
                        source_hash=prov.content_hash,
                        origin_source=prov.source_id,
                    )
        for notice in notices_by_code.get(code, ()):
            gov_reasons.append(f"{notice.venue} surveillance {notice.stage}")
            n_hash = market_digest((notice.code, notice.venue, notice.stage, notice.circular))
            _add_excerpt(
                subject=code,
                category="governance",
                granularity="surveillance_notice",
                tag=f"{notice.venue}-{notice.circular}",
                text=f"Exchange surveillance {notice.stage} on {notice.venue} ({notice.circular}).",
                published_at=notice.available_at,
                received_at=notice.available_at,
                available_from=notice.available_at,
                source_hash=n_hash,
                origin_source="exchange-surveillance",
            )
        if any(e.subject == code and e.category == "governance" for e in context.excerpts):
            gov_reasons.append("frozen governance filing excerpt")
        if gov_reasons:
            supp_list.append(SupplementalRoleAssignment(
                role="governance_review", reasons=tuple(dict.fromkeys(gov_reasons)),
            ))

        draft_selected.append(CompanyResearchPlan(
            subject=code,
            selection_reasons=entry.selection_reasons,
            mandatory_roles=BRANCHES,
            supplemental=tuple(supp_list),
            missing_evidence=tuple(dict.fromkeys(missing)),
        ))

    audit_codes = {a.code for a in wl.deferred_audit_sample}
    deferred_items = tuple(
        DeferredWorkItem(
            subject=d.code,
            rank=d.rank,
            deferral_reason=d.deferral_reason,
            in_audit_sample=d.code in audit_codes,
        )
        for d in wl.deferred
    )

    merged_excerpts = tuple(sorted(
        (*context.excerpts, *extra_excerpts.values()),
        key=lambda e: (e.subject, e.evidence.ref, e.evidence.revision_id),
    ))
    candidate_ctx = FrozenResearchContext(
        run=context.run,
        screen_json=context.screen_json,
        excerpts=merged_excerpts,
        selective_plan=SelectiveResearchPlan(
            selected=tuple(draft_selected),
            deferred=deferred_items,
            held_risk_review=wl.held_risk_review,
        ),
    )

    # Check prior completed steps for identical snapshot_hash + policy_version + per-company questions to avoid redundant work.
    if prior_steps:
        cand_questions: dict[tuple[str, str], object] = {
            (q.subject, q.role): (q.excerpts, q.unknowns, q.reviewed_lessons, q.open_questions)
            for role in candidate_ctx.active_roles()
            for q in candidate_ctx.questions(role)
        }
        updated_selected: list[CompanyResearchPlan] = []
        for plan_item in draft_selected:
            code = plan_item.subject
            assigned_roles: tuple[str, ...] = (*BRANCHES, *(s.role for s in plan_item.supplemental))
            reused_id: str | None = None
            for prior in prior_steps:
                if (
                    prior.stage != "challenged"
                    or not prior.estimates
                    or prior.run.snapshot_hash != context.run.snapshot_hash
                    or prior.run.request.policy_version != context.run.request.policy_version
                ):
                    continue
                prior_q_map = {
                    (q.subject, q.role): (q.excerpts, q.unknowns, q.reviewed_lessons, q.open_questions)
                    for role in prior.context.active_roles()
                    for q in prior.context.questions(role)
                }
                prior_roles_for_code = tuple(r for (s, r) in prior_q_map if s == code)
                if set(prior_roles_for_code) != set(assigned_roles):
                    continue
                if any(cand_questions.get((code, r)) != prior_q_map.get((code, r)) for r in assigned_roles):
                    continue
                latest_status: dict[str, str] = {}
                for att in prior.attempts:
                    if att.subject == code:
                        latest_status[att.role] = att.status
                if all(latest_status.get(r) == "complete" for r in assigned_roles):
                    reused_id = prior.run.request.run_id
                    break
            updated_selected.append(
                plan_item.model_copy(update={"reused_from_run_id": reused_id})
                if reused_id is not None else plan_item
            )
        candidate_ctx = candidate_ctx.model_copy(update={
            "selective_plan": SelectiveResearchPlan(
                selected=tuple(updated_selected),
                deferred=deferred_items,
                held_risk_review=wl.held_risk_review,
            ),
        })

    return candidate_ctx

