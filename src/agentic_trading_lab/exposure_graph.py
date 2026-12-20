"""Point-in-time NetworkX exposure graph over versioned fictional relationships."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from math import prod
from typing import Literal, Self

import networkx as nx
import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from .event_journal import MarketEvent, ReplayScope
from .evidence_records import Economic, EvidenceRevision, FictionalEvidence, EvidenceWindow
from .fundamental_features import (
    FundamentalEventFeatures,
    FundamentalMacroPack,
    SecurityFundamentalFeatures,
    fundamental_event_features,
)
from .market import market_digest, market_json
from .market_features import MarketFeatures, SecurityFeatures, market_features
from .market_records import IST, Delivery
from .market_snapshot import MarketSnapshot
from .research_contracts import Digest, Identifier, Instant, Text, _Record
from .simulator import IdempotencyConflictError, ValidationError

NodeKind = Literal["factor", "sector", "company"]
Channel = Literal[
    "input_cost",
    "revenue",
    "fx_liability",
    "fx_revenue",
    "rate_cost",
    "supply_chain",
    "sector_membership",
    "demand",
    "pass_through",
]
EdgeDirection = Literal["positive", "negative", "ambiguous"]
Uncertainty = Literal["low", "medium", "high"]
PathwayEffect = Literal["tailwind", "headwind", "ambiguous"]
NetDirection = Literal["tailwind", "headwind", "mixed_competing", "ambiguous"]
PathwayKind = Literal["direct", "sector_channel", "indirect_supply_chain"]
HedgeStatus = Literal[
    "unhedged_zero",
    "partially_hedged",
    "fully_hedged",
    "no_fx_debt_disclosed_zero",
    "not_applicable",
    "unknown",
]

_ALLOWED_RELATIONSHIP_SOURCES = frozenset({
    "fixture-research",
    "fixture-exchange",
    "fixture-xbrl",
    "fixture-filing",
})

_UNCERTAINTY_RANK: dict[Uncertainty, int] = {"low": 1, "medium": 2, "high": 3}
_RANK_UNCERTAINTY: dict[int, Uncertainty] = {1: "low", 2: "medium", 3: "high"}


class NodeRef(_Record):
    kind: NodeKind
    node_id: Identifier
    label: Text

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.node_id}"


class RelationshipRevision(Delivery):
    data_class: Literal["fictional"] = "fictional"
    relationship_version: Identifier = "exposure-rel.v1"
    source_id: Identifier
    origin_id: Identifier
    supersedes_revision: int | None = None
    source_node: NodeRef
    target_node: NodeRef
    channel: Channel
    direction: EdgeDirection
    effective_from: date
    effective_until: date | None = None
    strength: Decimal | None = Field(default=None, gt=0, le=1)
    uncertainty: Uncertainty
    evidence_ref: Identifier
    rationale: Text

    @model_validator(mode="after")
    def validate_relationship(self) -> Self:
        if self.supersedes_revision != (self.revision - 1 if self.revision > 1 else None):
            raise ValueError("A relationship correction must identify its preceding revision.")
        if self.effective_until is not None and self.effective_until <= self.effective_from:
            raise ValueError("effective_until must follow effective_from.")
        return self

    def active_on(self, session_day: date) -> bool:
        return self.effective_from <= session_day and (
            self.effective_until is None or session_day < self.effective_until
        )

    @property
    def identity(self) -> tuple[str, str, int]:
        return self.source_id, self.event_id, self.revision

    @property
    def subject(self) -> tuple[str, str, str, str, str]:
        return (
            self.relationship_version,
            self.origin_id,
            self.source_node.key,
            self.target_node.key,
            self.channel,
        )

    def relationship_id(self, scope: ReplayScope) -> str:
        return market_digest((
            "exposure-rel-id.v1",
            scope.scope_id,
            self.relationship_version,
            self.source_id,
            self.event_id,
            self.revision,
        ))

    @property
    def content_hash(self) -> str:
        payload = self.model_dump(mode="json", exclude={"received_at", "available_from"})
        return market_digest(payload)


class RelationshipPack(_Record):
    data_class: Literal["fictional"] = "fictional"
    relationship_version: Identifier = "exposure-rel.v1"
    relationships: tuple[RelationshipRevision, ...] = ()

    @model_validator(mode="after")
    def check_versions(self) -> Self:
        if any(r.relationship_version != self.relationship_version for r in self.relationships):
            raise ValueError("All relationships in a pack must match relationship_version.")
        return self


class RelationshipReceipt(_Record):
    relationship_id: Digest
    content_hash: Digest
    status: Literal["inserted", "duplicate", "conflict"]


class QuarantinedRelationship(_Record):
    origin_id: Identifier
    source_id: Identifier
    event_id: Identifier
    revision: int
    source_key: Text
    target_key: Text
    reason: Text


class HeldPosition(_Record):
    code: Identifier
    venue: Literal["NSE", "BSE"]
    shares: int = Field(gt=0)


class EventShock(_Record):
    data_class: Literal["fictional"] = "fictional"
    factor_id: Identifier
    direction: Literal["up", "down"]
    magnitude_pct: float | None = None
    magnitude_bps: float | None = None
    source_id: Identifier
    event_id: Identifier
    revision: int = Field(ge=1)
    published_at: Instant
    received_at: Instant
    available_from: Instant

    @model_validator(mode="after")
    def check_times(self) -> Self:
        if self.received_at < self.published_at or self.available_from < max(self.published_at, self.received_at):
            raise ValueError("EventShock availability cannot precede publication or receipt.")
        return self

    @classmethod
    def from_market_event(
        cls,
        event: MarketEvent,
        *,
        direction: Literal["up", "down"],
        factor_id: str | None = None,
        magnitude_pct: float | None = None,
        magnitude_bps: float | None = None,
    ) -> EventShock:
        delivery = event.delivery
        inferred = factor_id
        if inferred is None and isinstance(event.payload, EvidenceRevision) and isinstance(event.payload.data, Economic):
            inferred = event.payload.data.series_id.lower()
        if not inferred:
            raise ValidationError("Provide an explicit factor_id for non-economic MarketEvent shocks.")
        return cls(
            factor_id=inferred,
            direction=direction,
            magnitude_pct=magnitude_pct,
            magnitude_bps=magnitude_bps,
            source_id=delivery.source_id,
            event_id=delivery.event_id,
            revision=delivery.revision,
            published_at=delivery.published_at,
            received_at=delivery.received_at,
            available_from=delivery.available_from,
        )


class EdgeCitation(_Record):
    origin_id: Identifier
    source_id: Identifier
    event_id: Identifier
    revision: int
    evidence_ref: Identifier
    source_key: Text
    target_key: Text
    channel: Channel
    direction: EdgeDirection
    effective_from: date
    effective_until: date | None
    available_from: Instant
    strength: float | None
    uncertainty: Uncertainty
    rationale: Text


class ExposurePathway(_Record):
    pathway_kind: PathwayKind
    is_indirect: bool
    hop_count: int = Field(ge=1)
    nodes: tuple[str, ...]
    via_labels: tuple[str, ...]
    effect: PathwayEffect
    path_strength: float | None
    uncertainty: Uncertainty
    edges: tuple[EdgeCitation, ...]


class ObservedMovement(_Record):
    basis: Literal["settled_prior_sessions", "unavailable"]
    sessions: tuple[date, ...]
    last_pct: float | None
    momentum_5_pct: float | None
    sector_excess_5_pp: float | None
    note: Text


class ExposureHypothesis(_Record):
    status: Literal["hypothesis_not_prediction"] = "hypothesis_not_prediction"
    net_direction: NetDirection
    contrary_pathways: bool
    hedge_status: HedgeStatus
    mitigation_pct: float | None
    unhedged_exposure_pct: float | None
    revenue_exposure_pct: float | None
    fx_debt_share_pct: float | None
    max_pathway_strength: float | None
    uncertainty: Uncertainty
    summary: Text


class CompanyExposure(_Record):
    code: Identifier
    issuer: Text
    industry: Text
    venue: str | None
    is_held: bool
    held_shares: int = Field(ge=0)
    direct_and_sector_pathways: tuple[ExposurePathway, ...]
    indirect_pathways: tuple[ExposurePathway, ...]
    unique_evidence_refs: tuple[str, ...]
    observed: ObservedMovement
    hypothesis: ExposureHypothesis
    unknowns: tuple[str, ...]
    conflicts: tuple[str, ...]


class ExposureCoverage(_Record):
    universe_securities: int
    linked_securities: int
    unlinked_securities: int
    active_relationships: int
    inactive_relationships: int
    quarantined_relationships: int
    held_positions_count: int
    affected_holdings_count: int


class ExposureReport(_Record):
    calculation_version: Literal["exposure-graph.v1"] = "exposure-graph.v1"
    relationship_version: Identifier
    feature_versions: tuple[str, str] = ("market-features.v1", "fundamental-event-features.v1")
    data_class: Literal["fictional"] = "fictional"
    cutoff: datetime
    snapshot_hash: Digest
    max_hops: int = Field(ge=1, le=4)
    shock: EventShock
    coverage: ExposureCoverage
    impacts: tuple[CompanyExposure, ...]
    held_impacts: tuple[CompanyExposure, ...]
    unlinked_codes: tuple[str, ...]
    suppressed_cycles: tuple[tuple[str, ...], ...]
    quarantined: tuple[QuarantinedRelationship, ...]
    unknown_evidence: tuple[str, ...]
    conflicting_evidence: tuple[str, ...]

    @property
    def report_id(self) -> str:
        return market_digest(self.model_dump(mode="json"))


@dataclass(frozen=True)
class DatedExposureGraph:
    cutoff: datetime
    relationship_version: str
    graph: nx.MultiDiGraph
    active: tuple[RelationshipRevision, ...]
    inactive_count: int
    quarantined: tuple[QuarantinedRelationship, ...]

    def factor_sensitivity(self, factor: str, code: str) -> float:
        """Sum signed direct and sector membership paths, excluding supplier chains."""
        company = f"company:{code}"
        total = Decimal(0)
        for edge in self.active:
            if edge.source_node.key != f"factor:{factor}" or edge.strength is None:
                continue
            weight = edge.strength * _edge_sign(edge.direction)
            if edge.target_node.key == company:
                total += weight
            elif edge.target_node.kind == "sector":
                for data in self.graph.get_edge_data(edge.target_node.key, company, default={}).values():
                    member = data["relationship"]
                    if member.channel == "sector_membership" and member.strength is not None:
                        total += weight * member.strength * _edge_sign(member.direction)
        return float(total)


def append_relationship(
    conn: psycopg.Connection,
    scope: ReplayScope,
    relationship: RelationshipRevision,
) -> RelationshipReceipt:
    """Persist a versioned directed relationship; conflicting payloads remain immutable variants."""
    rel = RelationshipRevision.model_validate_json(relationship.model_dump_json())
    rel_id = rel.relationship_id(scope)
    digest = rel.content_hash
    with conn.transaction():
        scope.lock(conn)
        inserted = conn.execute(
            """
            INSERT INTO research_v1.exposure_relationships (
                scope_id, relationship_version, source_id, event_id, origin_id, revision,
                relationship_id, content_hash, effective_from, effective_until,
                published_at, received_at, available_from, record
            ) VALUES (
                %(scope_id)s, %(ver)s, %(source)s, %(event)s, %(origin)s, %(rev)s,
                %(id)s, %(hash)s, %(eff_from)s, %(eff_until)s,
                %(pub)s, %(rec)s, %(avail)s, %(record)s
            ) ON CONFLICT (relationship_id, content_hash) DO NOTHING RETURNING relationship_id
            """,
            {
                "scope_id": scope.scope_id,
                "ver": rel.relationship_version,
                "source": rel.source_id,
                "event": rel.event_id,
                "origin": rel.origin_id,
                "rev": rel.revision,
                "id": rel_id,
                "hash": digest,
                "eff_from": rel.effective_from,
                "eff_until": rel.effective_until,
                "pub": rel.published_at,
                "rec": rel.received_at,
                "avail": rel.available_from,
                "record": Jsonb(rel.model_dump(mode="json")),
            },
        ).fetchone()
        conflict = conn.execute(
            """
            SELECT 1 FROM research_v1.exposure_relationships
            WHERE relationship_id = %s AND content_hash <> %s LIMIT 1
            """,
            (rel_id, digest),
        ).fetchone()
    return RelationshipReceipt(
        relationship_id=rel_id,
        content_hash=digest,
        status="conflict" if conflict else ("inserted" if inserted else "duplicate"),
    )


def read_relationship_pack(
    conn: psycopg.Connection,
    scope: ReplayScope,
    cutoff: datetime,
    *,
    relationship_version: str = "exposure-rel.v1",
) -> RelationshipPack:
    """Read cutoff-eligible relationship revisions from PostgreSQL without mutating state."""
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValidationError("Relationship cutoff requires a timezone.")
    cutoff_utc = cutoff.astimezone(UTC)
    rows = conn.execute(
        """
        SELECT relationship_id, content_hash, record
        FROM research_v1.exposure_relationships
        WHERE scope_id = %s AND relationship_version = %s AND available_from < %s
        ORDER BY origin_id, revision, source_id, event_id, content_hash
        """,
        (scope.scope_id, relationship_version, cutoff_utc),
    ).fetchall()
    records: list[RelationshipRevision] = []
    for rel_id, digest, payload in rows:
        rel = RelationshipRevision.model_validate_json(market_json(payload))
        if rel.relationship_id(scope) != rel_id or rel.content_hash != digest or rel.available_from >= cutoff_utc:
            raise IdempotencyConflictError("Stored exposure relationship differs from its scoped identity.")
        records.append(rel)
    return RelationshipPack(relationship_version=relationship_version, relationships=tuple(records))


def build_exposure_graph(pack: RelationshipPack, cutoff: datetime) -> DatedExposureGraph:
    """Project cutoff-eligible, active relationships into an in-memory NetworkX MultiDiGraph."""
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValidationError("Exposure graph cutoff requires an explicit timezone.")
    cutoff_utc = cutoff.astimezone(UTC)
    session_day = cutoff.astimezone(IST).date()

    deliveries: dict[tuple[str, str, int], list[RelationshipRevision]] = defaultdict(list)
    quarantined: list[QuarantinedRelationship] = []
    for row in pack.relationships:
        if row.available_from >= cutoff_utc:
            continue
        if row.source_id not in _ALLOWED_RELATIONSHIP_SOURCES:
            quarantined.append(QuarantinedRelationship(
                origin_id=row.origin_id, source_id=row.source_id, event_id=row.event_id,
                revision=row.revision, source_key=row.source_node.key,
                target_key=row.target_node.key, reason="unregistered_source",
            ))
            continue
        deliveries[row.identity].append(row)

    by_origin: dict[str, list[RelationshipRevision]] = defaultdict(list)
    conflicted_origins: set[str] = set()
    for copies in deliveries.values():
        ordered = sorted(copies, key=lambda r: (r.received_at, r.available_from, r.content_hash))
        if len({(r.content_hash, r.published_at) for r in ordered}) != 1:
            conflicted_origins.add(ordered[0].origin_id)
            for item in ordered:
                quarantined.append(QuarantinedRelationship(
                    origin_id=item.origin_id, source_id=item.source_id, event_id=item.event_id,
                    revision=item.revision, source_key=item.source_node.key,
                    target_key=item.target_node.key, reason="conflicting_revision",
                ))
            continue
        by_origin[ordered[0].origin_id].append(ordered[0])

    active: list[RelationshipRevision] = []
    inactive_count = 0
    for origin_id, items in sorted(by_origin.items()):
        if origin_id in conflicted_origins:
            for item in items:
                quarantined.append(QuarantinedRelationship(
                    origin_id=item.origin_id, source_id=item.source_id, event_id=item.event_id,
                    revision=item.revision, source_key=item.source_node.key,
                    target_key=item.target_node.key, reason="origin_has_conflict",
                ))
            continue
        versions = sorted(items, key=lambda r: (r.revision, r.source_id, r.event_id))
        revisions = [r.revision for r in versions]
        if revisions != list(range(1, len(versions) + 1)) or len({r.subject for r in versions}) != 1:
            for item in versions:
                quarantined.append(QuarantinedRelationship(
                    origin_id=item.origin_id, source_id=item.source_id, event_id=item.event_id,
                    revision=item.revision, source_key=item.source_node.key,
                    target_key=item.target_node.key, reason="broken_revision_lineage",
                ))
            continue
        latest = versions[-1]
        if not latest.active_on(session_day):
            inactive_count += 1
            continue
        active.append(latest)

    active.sort(key=lambda r: (r.source_node.key, r.target_node.key, r.channel, r.origin_id))
    graph = nx.MultiDiGraph()
    for rel in active:
        graph.add_node(rel.source_node.key, kind=rel.source_node.kind, label=rel.source_node.label)
        graph.add_node(rel.target_node.key, kind=rel.target_node.kind, label=rel.target_node.label)
        graph.add_edge(rel.source_node.key, rel.target_node.key, key=rel.origin_id, relationship=rel)

    ordered_q = tuple(sorted(
        quarantined,
        key=lambda q: (q.origin_id, q.source_id, q.event_id, q.revision, q.reason),
    ))
    return DatedExposureGraph(
        cutoff=cutoff,
        relationship_version=pack.relationship_version,
        graph=graph,
        active=tuple(active),
        inactive_count=inactive_count,
        quarantined=ordered_q,
    )


def _edge_sign(direction: EdgeDirection) -> int:
    if direction == "positive":
        return 1
    if direction == "negative":
        return -1
    return 0


def _classify_pathway(edges: tuple[RelationshipRevision, ...]) -> tuple[PathwayKind, bool]:
    if len(edges) == 1:
        return "direct", False
    intermediate_kinds = [e.target_node.kind for e in edges[:-1]]
    channels = {e.channel for e in edges}
    if "company" in intermediate_kinds or "supply_chain" in channels or intermediate_kinds.count("sector") > 1:
        return "indirect_supply_chain", True
    return "sector_channel", False


def _citation_for(rel: RelationshipRevision) -> EdgeCitation:
    return EdgeCitation(
        origin_id=rel.origin_id,
        source_id=rel.source_id,
        event_id=rel.event_id,
        revision=rel.revision,
        evidence_ref=rel.evidence_ref,
        source_key=rel.source_node.key,
        target_key=rel.target_node.key,
        channel=rel.channel,
        direction=rel.direction,
        effective_from=rel.effective_from,
        effective_until=rel.effective_until,
        available_from=rel.available_from,
        strength=float(rel.strength) if rel.strength is not None else None,
        uncertainty=rel.uncertainty,
        rationale=rel.rationale,
    )


def _qualify_company_hypothesis(
    *,
    issuer: str,
    shock: EventShock,
    pathways: list[ExposurePathway],
    f_row: SecurityFundamentalFeatures | None,
) -> tuple[ExposureHypothesis, list[str]]:
    unknowns: list[str] = []
    effects = {p.effect for p in pathways}
    contrary = "tailwind" in effects and "headwind" in effects
    if contrary:
        net_dir: NetDirection = "mixed_competing"
    elif effects == {"tailwind"}:
        net_dir = "tailwind"
    elif effects == {"headwind"}:
        net_dir = "headwind"
    else:
        net_dir = "ambiguous"

    channels = {edge.channel for p in pathways for edge in p.edges}
    factor_lower = shock.factor_id.lower()
    is_fx_shock = "usd" in factor_lower or "fx" in factor_lower or "inr" in factor_lower
    is_fuel_or_oil = any(tok in factor_lower for tok in ("oil", "brent", "fuel", "atf"))

    hedge_status: HedgeStatus = "not_applicable"
    mitigation_pct: float | None = None
    unhedged_pct: float | None = None
    rev_exp_pct: float | None = None
    fx_debt_pct: float | None = f_row.fx_debt_share_pct if f_row is not None else None

    if ("fx_liability" in channels) or (is_fx_shock and "input_cost" in channels):
        # Currency pathway: ONLY fx_hedge_pct and fx_debt_share_pct apply; fuel_hedge_pct never implies FX protection.
        if f_row is None:
            hedge_status = "unknown"
            unknowns.extend(["missing fx_hedge", "missing fx_debt_share"])
        elif f_row.fx_debt_share_pct == 0.0 and "fx_liability" in channels:
            hedge_status = "no_fx_debt_disclosed_zero"
            unhedged_pct = 0.0
        elif f_row.fx_hedge_pct is None:
            hedge_status = "unknown"
            unknowns.append("missing fx_hedge")
            if f_row.fx_debt_share_pct is None:
                unknowns.append("missing fx_debt_share")
        else:
            mitigation_pct = f_row.fx_hedge_pct
            unhedged_pct = 100.0 - f_row.fx_hedge_pct
            if f_row.fx_hedge_pct == 0.0:
                hedge_status = "unhedged_zero"
            elif f_row.fx_hedge_pct == 100.0:
                hedge_status = "fully_hedged"
            else:
                hedge_status = "partially_hedged"
    elif "input_cost" in channels and is_fuel_or_oil:
        if f_row is None or f_row.fuel_hedge_pct is None:
            hedge_status = "unknown"
            unknowns.append("missing fuel_hedge")
        else:
            mitigation_pct = f_row.fuel_hedge_pct
            unhedged_pct = 100.0 - f_row.fuel_hedge_pct
            if f_row.fuel_hedge_pct == 0.0:
                hedge_status = "unhedged_zero"
            elif f_row.fuel_hedge_pct == 100.0:
                hedge_status = "fully_hedged"
            else:
                hedge_status = "partially_hedged"

    if "revenue" in channels and is_fuel_or_oil:
        if f_row is None or f_row.commodity_revenue_share_pct is None:
            unknowns.append("missing commodity_revenue_share")
        else:
            rev_exp_pct = f_row.commodity_revenue_share_pct

    # Deduplicate evidence when computing max_pathway_strength so repeated paths never multiply the same evidence.
    strength_by_evidence: dict[tuple[str, ...], float] = {}
    for p in pathways:
        if p.path_strength is not None:
            ev_sig = tuple(sorted({f"{e.source_id}:{e.evidence_ref}" for e in p.edges}))
            strength_by_evidence[ev_sig] = max(strength_by_evidence.get(ev_sig, 0.0), p.path_strength)
    max_strength = max(strength_by_evidence.values()) if strength_by_evidence else None
    worst_unc = _RANK_UNCERTAINTY[max(_UNCERTAINTY_RANK[p.uncertainty] for p in pathways)]
    if hedge_status == "unknown" and _UNCERTAINTY_RANK[worst_unc] < _UNCERTAINTY_RANK["high"]:
        worst_unc = "high"

    parts = [f"Hypothesis ({net_dir}) for {issuer} on {shock.factor_id} {shock.direction}."]
    if contrary:
        parts.append("Competing tailwind and headwind pathways are both active.")
    if hedge_status == "unhedged_zero":
        parts.append("Disclosed 0% hedge leaves 100% unhedged exposure.")
    elif hedge_status == "partially_hedged" and mitigation_pct is not None and unhedged_pct is not None:
        parts.append(f"Disclosed {mitigation_pct:.1f}% hedge mitigates exposure ({unhedged_pct:.1f}% unhedged).")
    elif hedge_status == "fully_hedged":
        parts.append("Disclosed 100% hedge covers current exposure.")
    elif hedge_status == "no_fx_debt_disclosed_zero":
        parts.append("Disclosed 0% foreign-currency debt share.")
    elif hedge_status == "unknown":
        parts.append("Hedge protection is undisclosed (unknown, not zero).")
    if rev_exp_pct is not None:
        parts.append(f"Disclosed {rev_exp_pct:.1f}% commodity revenue share.")
    parts.append("Structural hypothesis only, not a price prediction.")

    return (
        ExposureHypothesis(
            net_direction=net_dir,
            contrary_pathways=contrary,
            hedge_status=hedge_status,
            mitigation_pct=mitigation_pct,
            unhedged_exposure_pct=unhedged_pct,
            revenue_exposure_pct=rev_exp_pct,
            fx_debt_share_pct=fx_debt_pct,
            max_pathway_strength=max_strength,
            uncertainty=worst_unc,
            summary=" ".join(parts),
        ),
        unknowns,
    )


def explain_event_exposure(
    snapshot: MarketSnapshot,
    *,
    relationships: RelationshipPack,
    shock: EventShock,
    fundamentals_pack: FundamentalMacroPack | None = None,
    evidence: FictionalEvidence | EvidenceWindow | None = None,
    holdings: tuple[HeldPosition, ...] = (),
    at: datetime | None = None,
    max_hops: int = 2,
) -> ExposureReport:
    """Trace dated relationships from a shock through sectors/suppliers to companies and holdings."""
    manifest, screen = snapshot.manifest, snapshot.screen
    if (manifest.data_class != "fictional" or snapshot.readiness.source.data_class != "fictional"
            or not snapshot.readiness.allowed or snapshot.readiness.purpose != "paper"
            or "paper" not in manifest.permitted_uses):
        raise ValidationError("Exposure graph requires an admitted fictional paper snapshot.")
    if isinstance(max_hops, bool) or not isinstance(max_hops, int) or not (1 <= max_hops <= 4):
        raise ValidationError("max_hops must be an integer between 1 and 4.")

    cutoff = screen.cutoff if at is None else at
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValidationError("Exposure cutoff requires an explicit timezone.")
    if cutoff < screen.cutoff:
        raise ValidationError("Exposure cutoff cannot precede the admitted snapshot cutoff.")
    cutoff_utc = cutoff.astimezone(UTC)
    if shock.available_from >= cutoff_utc:
        raise ValidationError("EventShock is not available strictly before the cutoff.")

    m_features: MarketFeatures = market_features(snapshot)
    f_features: FundamentalEventFeatures = fundamental_event_features(
        snapshot, pack=fundamentals_pack, evidence=evidence, at=cutoff,
    )
    dated_graph = build_exposure_graph(relationships, cutoff)
    graph = dated_graph.graph

    m_by_code: dict[str, SecurityFeatures] = {r.code: r for r in m_features.rows}
    m_excl: dict[str, str] = {x.code: x.reason for x in m_features.exclusions}
    f_by_code: dict[str, SecurityFundamentalFeatures] = {r.code: r for r in f_features.rows}

    held_shares_by_code: dict[str, int] = defaultdict(int)
    for pos in holdings:
        held_shares_by_code[pos.code] += pos.shares

    start_key = f"factor:{shock.factor_id}"
    shock_sign = 1 if shock.direction == "up" else -1
    company_paths: dict[str, list[ExposurePathway]] = defaultdict(list)
    suppressed_cycles: set[tuple[str, ...]] = set()

    if start_key in graph:
        def _dfs(current: str, path_nodes: tuple[str, ...], path_edges: tuple[RelationshipRevision, ...]) -> None:
            outgoing = []
            for _, nbr, key, data in graph.out_edges(current, keys=True, data=True):
                outgoing.append((nbr, key, data["relationship"]))
            outgoing.sort(key=lambda item: (item[0], item[1]))

            for nbr, _, rel in outgoing:
                if nbr in path_nodes:
                    idx = path_nodes.index(nbr)
                    suppressed_cycles.add(path_nodes[idx:] + (nbr,))
                    continue
                next_nodes = (*path_nodes, nbr)
                next_edges = (*path_edges, rel)
                if rel.target_node.kind == "company":
                    p_kind, is_ind = _classify_pathway(next_edges)
                    sign_prod = shock_sign * prod(_edge_sign(e.direction) for e in next_edges)
                    effect: PathwayEffect = "tailwind" if sign_prod > 0 else ("headwind" if sign_prod < 0 else "ambiguous")
                    strengths = [e.strength for e in next_edges]
                    p_strength = (
                        float(prod(s for s in strengths if s is not None))
                        if all(s is not None for s in strengths) else None
                    )
                    worst_u = _RANK_UNCERTAINTY[max(_UNCERTAINTY_RANK[e.uncertainty] for e in next_edges)]
                    via_labels = tuple(e.target_node.label for e in next_edges[:-1])
                    company_paths[rel.target_node.node_id].append(ExposurePathway(
                        pathway_kind=p_kind,
                        is_indirect=is_ind,
                        hop_count=len(next_edges),
                        nodes=next_nodes,
                        via_labels=via_labels,
                        effect=effect,
                        path_strength=p_strength,
                        uncertainty=worst_u,
                        edges=tuple(_citation_for(e) for e in next_edges),
                    ))
                if len(next_edges) < max_hops:
                    _dfs(nbr, next_nodes, next_edges)

        _dfs(start_key, (start_key,), ())

    # Also detect any structural cycles reachable in the active graph from any node for safety diagnostics
    for simple_cycle in nx.simple_cycles(graph):
        if simple_cycle:
            min_idx = min(range(len(simple_cycle)), key=lambda i: simple_cycle[i])
            rotated = tuple(simple_cycle[min_idx:] + simple_cycle[:min_idx] + [simple_cycle[min_idx]])
            suppressed_cycles.add(rotated)

    q_targets: dict[str, list[str]] = defaultdict(list)
    for q_rel in dated_graph.quarantined:
        if q_rel.target_key.startswith("company:"):
            code_id = q_rel.target_key.split(":", 1)[1]
            q_targets[code_id].append(f"relationship:{q_rel.origin_id}:{q_rel.reason}")

    candidates = sorted([r.candidate for r in (*screen.ranked, *screen.excluded)], key=lambda c: c.security.code)
    impacts: list[CompanyExposure] = []
    unlinked_codes: list[str] = []
    report_unknowns: list[str] = []
    report_conflicts: list[str] = [
        f"relationship:{q.origin_id}:{q.reason}" for q in dated_graph.quarantined
    ] + [
        f"{q.domain}:{q.subject}:{q.reason}" for q in f_features.quarantined
    ]

    for candidate in candidates:
        sec = candidate.security
        code = sec.code
        paths = company_paths.get(code, [])
        if not paths:
            unlinked_codes.append(code)
            continue

        paths.sort(key=lambda p: (p.is_indirect, p.hop_count, p.nodes, tuple(e.origin_id for e in p.edges)))
        direct_sector = tuple(p for p in paths if not p.is_indirect)
        indirect = tuple(p for p in paths if p.is_indirect)

        # Deduplicate evidence citations across all pathways so repeated paths do not multiply evidence.
        unique_refs = tuple(sorted({
            f"{e.source_id}:{e.evidence_ref}@r{e.revision}"
            for p in paths for e in p.edges
        }))

        m_row = m_by_code.get(code)
        if m_row is not None:
            obs = ObservedMovement(
                basis="settled_prior_sessions",
                sessions=m_features.sessions,
                last_pct=m_row.last_pct,
                momentum_5_pct=m_row.momentum_5_pct,
                sector_excess_5_pp=m_row.sector_excess_5_pp,
                note="Settled open-to-open movement prior to cutoff; not caused by or predictive of the shock.",
            )
        else:
            obs_reason = m_excl.get(code, "no settled return window")
            obs = ObservedMovement(
                basis="unavailable",
                sessions=m_features.sessions,
                last_pct=None,
                momentum_5_pct=None,
                sector_excess_5_pp=None,
                note=f"Prior movement unavailable ({obs_reason}).",
            )

        f_row = f_by_code.get(code)
        hypothesis, unknowns = _qualify_company_hypothesis(
            issuer=sec.issuer, shock=shock, pathways=paths, f_row=f_row,
        )
        conflicts: list[str] = list(q_targets.get(code, []))
        if f_row is not None and f_row.has_quarantined_evidence:
            conflicts.append(f"fundamental_or_event:{sec.issuer}:quarantined_evidence")
        if hypothesis.contrary_pathways:
            conflicts.append(f"competing_pathways:{code}")

        for u_item in unknowns:
            report_unknowns.append(f"{code}:{u_item}")
        report_conflicts.extend(conflicts)

        shares = held_shares_by_code.get(code, 0)
        impacts.append(CompanyExposure(
            code=code,
            issuer=sec.issuer,
            industry=sec.industry,
            venue=candidate.chosen_venue,
            is_held=shares > 0,
            held_shares=shares,
            direct_and_sector_pathways=direct_sector,
            indirect_pathways=indirect,
            unique_evidence_refs=unique_refs,
            observed=obs,
            hypothesis=hypothesis,
            unknowns=tuple(dict.fromkeys(unknowns)),
            conflicts=tuple(dict.fromkeys(conflicts)),
        ))

    held_impacts = tuple(imp for imp in impacts if imp.is_held)
    coverage = ExposureCoverage(
        universe_securities=len(candidates),
        linked_securities=len(impacts),
        unlinked_securities=len(unlinked_codes),
        active_relationships=len(dated_graph.active),
        inactive_relationships=dated_graph.inactive_count,
        quarantined_relationships=len(dated_graph.quarantined),
        held_positions_count=len(held_shares_by_code),
        affected_holdings_count=len(held_impacts),
    )

    return ExposureReport(
        relationship_version=relationships.relationship_version,
        cutoff=cutoff,
        snapshot_hash=screen.snapshot_hash,
        max_hops=max_hops,
        shock=shock,
        coverage=coverage,
        impacts=tuple(impacts),
        held_impacts=held_impacts,
        unlinked_codes=tuple(unlinked_codes),
        suppressed_cycles=tuple(sorted(suppressed_cycles)),
        quarantined=dated_graph.quarantined,
        unknown_evidence=tuple(dict.fromkeys(report_unknowns)),
        conflicting_evidence=tuple(dict.fromkeys(report_conflicts)),
    )
