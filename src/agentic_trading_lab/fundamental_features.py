"""Dated fundamental, macro, ownership and event features for fictional snapshots."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal, Self

import duckdb
from pydantic import Field, model_validator

from .evidence_records import (
    Economic, EvidenceRevision, EvidenceWindow, FictionalEvidence, Filing, News, Ownership, Participant,
)
from .market import market_digest
from .market_records import IST, Delivery
from .market_snapshot import MarketSnapshot
from .research_contracts import Digest, Identifier, Instant, Text, _Record
from .simulator import ValidationError

MacroCategory = Literal["currency", "commodity", "rate"]
SurpriseBasis = Literal["pre_announcement_reference", "prior_period"]

_ALLOWED_FUNDAMENTAL_SOURCES = frozenset({"fixture-exchange", "fixture-xbrl", "fixture-guidance"})
_ALLOWED_OWNERSHIP_SOURCES = frozenset({"fixture-exchange", "fixture-shareholding"})
_ALLOWED_MACRO_SOURCES = frozenset({"fixture-statistics", "fixture-rbi", "fixture-fbil", "fixture-commodity"})
_ALLOWED_PARTICIPANT_SOURCES = frozenset({"fixture-flows"})

_MONETARY_TO_INR_CRORE: dict[str, Decimal] = {
    "inr_crore": Decimal("1"),
    "crore_inr": Decimal("1"),
    "inr_million": Decimal("0.1"),
    "inr_lakh": Decimal("0.01"),
    "inr_thousand": Decimal("0.0001"),
    "inr": Decimal("0.0000001"),
    "rupees": Decimal("0.0000001"),
}

_PCT_FACTORS: dict[str, Decimal] = {
    "pct": Decimal("1"),
    "%": Decimal("1"),
    "percent": Decimal("1"),
    "percent_per_annum": Decimal("1"),
    "bps": Decimal("0.01"),
    "basis_points": Decimal("0.01"),
    "ratio": Decimal("100"),
    "decimal_fraction": Decimal("100"),
}

_CURRENCY_UNITS: dict[str, tuple[str, Decimal]] = {
    "inr_per_usd": ("INR_per_USD", Decimal("1")),
    "inr/usd": ("INR_per_USD", Decimal("1")),
    "paise_per_usd": ("INR_per_USD", Decimal("0.01")),
    "paise/usd": ("INR_per_USD", Decimal("0.01")),
}

_COMMODITY_UNITS: dict[str, tuple[str, Decimal]] = {
    "inr_per_bbl": ("INR_per_bbl", Decimal("1")),
    "inr/bbl": ("INR_per_bbl", Decimal("1")),
    "inr_thousand_per_bbl": ("INR_per_bbl", Decimal("1000")),
    "usd_per_bbl": ("USD_per_bbl", Decimal("1")),
    "usd/bbl": ("USD_per_bbl", Decimal("1")),
    "cents_per_bbl": ("USD_per_bbl", Decimal("0.01")),
    "us_cents_per_bbl": ("USD_per_bbl", Decimal("0.01")),
    "inr_per_kl": ("INR_per_kl", Decimal("1")),
    "inr/kl": ("INR_per_kl", Decimal("1")),
    "inr_lakh_per_kl": ("INR_per_kl", Decimal("100000")),
    "index_points": ("index_points", Decimal("1")),
    "points": ("index_points", Decimal("1")),
}


def _unit_key(raw_unit: str) -> str:
    return "_".join(raw_unit.strip().lower().replace("-", " ").split())


def normalize_monetary_inr_crore(value: Decimal | None, raw_unit: str) -> tuple[Decimal | None, str]:
    factor = _MONETARY_TO_INR_CRORE.get(_unit_key(raw_unit))
    if factor is None:
        raise ValueError(f"Incompatible monetary unit {raw_unit!r}; expected an INR unit.")
    return (None if value is None else value * factor), "INR_CRORE"


def normalize_pct(value: Decimal | None, raw_unit: str) -> tuple[Decimal | None, str]:
    factor = _PCT_FACTORS.get(_unit_key(raw_unit))
    if factor is None:
        raise ValueError(f"Incompatible percentage/rate unit {raw_unit!r}.")
    return (None if value is None else value * factor), "pct"


def normalize_macro_value(category: MacroCategory, value: Decimal | None, raw_unit: str) -> tuple[Decimal | None, str]:
    key = _unit_key(raw_unit)
    if category == "currency":
        entry = _CURRENCY_UNITS.get(key)
        if entry is None:
            raise ValueError(f"Incompatible currency unit {raw_unit!r}.")
        canonical, factor = entry
    elif category == "commodity":
        entry = _COMMODITY_UNITS.get(key)
        if entry is None:
            raise ValueError(f"Incompatible commodity unit {raw_unit!r}.")
        canonical, factor = entry
    else:
        return normalize_pct(value, raw_unit)
    return (None if value is None else value * factor), canonical


class ReportedAmount(_Record):
    value: Decimal | None
    unit: Text


class FeatureProvenance(_Record):
    source_id: Identifier
    event_id: Identifier
    origin_id: Identifier
    revision: int = Field(ge=1)
    supersedes_revision: int | None = None
    observation_date: date
    published_at: Instant
    received_at: Instant
    available_from: Instant
    raw_unit: Text
    normalized_unit: Text
    content_hash: Digest


class QuarantinedFeatureInput(_Record):
    domain: Literal["fundamental", "ownership", "currency", "commodity", "rate", "participant", "event"]
    subject: Text
    source_id: Identifier
    event_id: Identifier
    origin_id: Identifier
    revision: int | None = None
    observation_date: date
    reason: Text


class FundamentalRevision(Delivery):
    data_class: Literal["fictional"] = "fictional"
    source_id: Identifier
    origin_id: Identifier
    issuer: Text
    period_end: date
    kind: Literal["reported", "reference"] = "reported"
    supersedes_revision: int | None = None
    revenue: ReportedAmount | None = None
    operating_profit: ReportedAmount | None = None
    net_profit: ReportedAmount | None = None
    cash: ReportedAmount | None = None
    total_debt: ReportedAmount | None = None
    operating_kpi: ReportedAmount | None = None
    fuel_hedge: ReportedAmount | None = None
    fx_hedge: ReportedAmount | None = None
    fx_debt_share: ReportedAmount | None = None
    commodity_revenue_share: ReportedAmount | None = None

    @model_validator(mode="after")
    def validate_fundamental(self) -> Self:
        if self.issuer == "GLOBAL":
            raise ValueError("Fundamental disclosures require an issuer, not GLOBAL.")
        if self.supersedes_revision != (self.revision - 1 if self.revision > 1 else None):
            raise ValueError("A correction must identify its preceding revision.")
        if self.period_end > self.published_at.astimezone(IST).date():
            raise ValueError("Fundamental period_end cannot follow publication date.")
        return self

    @property
    def identity(self) -> tuple[str, str, int]:
        return self.source_id, self.event_id, self.revision

    @property
    def subject(self) -> tuple[str, date, str]:
        return self.issuer, self.period_end, self.kind

    @property
    def content_hash(self) -> str:
        payload = self.model_dump(
            mode="json",
            exclude={"event_id", "revision", "supersedes_revision", "published_at", "received_at", "available_from"},
        )
        return market_digest(payload)


class OwnershipRevision(Delivery):
    data_class: Literal["fictional"] = "fictional"
    source_id: Identifier
    origin_id: Identifier
    issuer: Text
    period_end: date
    supersedes_revision: int | None = None
    promoter_stake: ReportedAmount | None = None
    institutional_stake: ReportedAmount | None = None
    pledged_promoter: ReportedAmount | None = None

    @model_validator(mode="after")
    def validate_ownership(self) -> Self:
        if self.issuer == "GLOBAL":
            raise ValueError("Ownership disclosures require an issuer, not GLOBAL.")
        if self.supersedes_revision != (self.revision - 1 if self.revision > 1 else None):
            raise ValueError("A correction must identify its preceding revision.")
        if self.period_end > self.published_at.astimezone(IST).date():
            raise ValueError("Ownership period_end cannot follow publication date.")
        return self

    @property
    def identity(self) -> tuple[str, str, int]:
        return self.source_id, self.event_id, self.revision

    @property
    def subject(self) -> tuple[str, date]:
        return self.issuer, self.period_end

    @property
    def content_hash(self) -> str:
        payload = self.model_dump(
            mode="json",
            exclude={"event_id", "revision", "supersedes_revision", "published_at", "received_at", "available_from"},
        )
        return market_digest(payload)


class MacroSeriesRevision(_Record):
    """Macro/currency/commodity/rate observation; unverified vintages remain quarantined."""

    data_class: Literal["fictional"] = "fictional"
    category: MacroCategory
    source_id: Identifier
    event_id: Identifier
    origin_id: Identifier
    series_id: Identifier
    observation_date: date
    revision: int | None = Field(default=1, ge=1)
    supersedes_revision: int | None = None
    published_at: Instant | None = None
    received_at: Instant | None = None
    available_from: Instant | None = None
    estimated_published_at: Instant | None = None
    estimated_received_at: Instant | None = None
    value: Decimal | None
    unit: Text

    @model_validator(mode="after")
    def validate_macro(self) -> Self:
        if self.revision is not None and self.supersedes_revision != (self.revision - 1 if self.revision > 1 else None):
            raise ValueError("A macro correction must identify its preceding revision.")
        if (self.published_at is not None and self.received_at is not None and self.available_from is not None):
            if self.received_at < self.published_at or self.available_from < max(self.published_at, self.received_at):
                raise ValueError("Inconsistent macro publication, receipt or availability timestamp.")
            if self.observation_date > self.published_at.astimezone(IST).date():
                raise ValueError("Macro observation_date cannot follow publication date.")
        return self

    @property
    def verified(self) -> bool:
        return (
            self.revision is not None
            and self.published_at is not None
            and self.received_at is not None
            and self.available_from is not None
        )

    @property
    def subject(self) -> tuple[str, str, date]:
        return self.category, self.series_id, self.observation_date

    @property
    def content_hash(self) -> str:
        return market_digest((
            self.data_class, self.category, self.origin_id, self.series_id,
            self.observation_date, self.value, self.unit,
        ))


class ParticipantFlowRevision(Delivery):
    data_class: Literal["fictional"] = "fictional"
    source_id: Identifier
    origin_id: Identifier
    observation_date: date
    supersedes_revision: int | None = None
    group: Literal["FII", "FPI", "DII", "FII_FPI", "FII_DII"]
    status: Literal["provisional", "final"]
    net_flow: ReportedAmount

    @model_validator(mode="after")
    def validate_flow(self) -> Self:
        if self.supersedes_revision != (self.revision - 1 if self.revision > 1 else None):
            raise ValueError("A participant flow correction must identify its preceding revision.")
        if self.observation_date > self.published_at.astimezone(IST).date():
            raise ValueError("Participant observation_date cannot follow publication date.")
        return self

    @property
    def identity(self) -> tuple[str, str, int]:
        return self.source_id, self.event_id, self.revision

    @property
    def subject(self) -> tuple[str, date]:
        return self.group, self.observation_date

    @property
    def content_hash(self) -> str:
        return market_digest((self.origin_id, self.observation_date, self.group, self.status, self.net_flow.model_dump(mode="json")))


class FundamentalMacroPack(_Record):
    data_class: Literal["fictional"] = "fictional"
    fundamentals: tuple[FundamentalRevision, ...] = ()
    ownership: tuple[OwnershipRevision, ...] = ()
    macro: tuple[MacroSeriesRevision, ...] = ()
    participants: tuple[ParticipantFlowRevision, ...] = ()


class MacroSeriesFeatures(_Record):
    category: MacroCategory
    series_id: Identifier
    unit: Text
    observations_count: int
    latest_date: date | None
    latest_value: float | None
    change_1_pct: float | None = None
    change_5_pct: float | None = None
    change_1_bps: float | None = None
    change_5_bps: float | None = None
    provenance: FeatureProvenance | None
    gaps: tuple[str, ...]


class ParticipantFlowFeatures(_Record):
    group: str
    unit: Literal["INR_CRORE"] = "INR_CRORE"
    observations_count: int
    latest_date: date | None
    latest_status: Literal["provisional", "final"] | None
    latest_net_inr_crore: float | None
    rolling_5_net_inr_crore: float | None
    provenance: FeatureProvenance | None
    gaps: tuple[str, ...]


class SecurityFundamentalFeatures(_Record):
    code: str
    issuer: str
    venue: str | None
    industry: str
    fundamental_period_end: date | None
    revenue_inr_crore: float | None
    operating_profit_inr_crore: float | None
    net_profit_inr_crore: float | None
    cash_inr_crore: float | None
    total_debt_inr_crore: float | None
    operating_margin_pct: float | None
    net_debt_to_revenue: float | None
    operating_kpi_pct: float | None
    surprise_basis: SurpriseBasis | None
    revenue_surprise_inr_crore: float | None
    revenue_surprise_pct: float | None
    operating_profit_surprise_inr_crore: float | None
    operating_profit_surprise_pct: float | None
    operating_margin_surprise_pp: float | None
    operating_kpi_surprise_pp: float | None
    fuel_hedge_pct: float | None
    fx_hedge_pct: float | None
    fx_debt_share_pct: float | None
    commodity_revenue_share_pct: float | None
    ownership_period_end: date | None
    promoter_stake_pct: float | None
    institutional_stake_pct: float | None
    pledged_promoter_pct: float | None
    institutional_change_pp: float | None
    filing_count_window: int | None
    news_count_window: int | None
    correction_count_window: int | None
    hours_since_last_event: float | None
    has_quarantined_evidence: bool
    provenance: dict[str, FeatureProvenance]
    gaps: tuple[str, ...]


class FundamentalEventFeatures(_Record):
    version: Literal["fundamental-event-features.v1"] = "fundamental-event-features.v1"
    data_class: Literal["fictional"] = "fictional"
    cutoff: datetime
    macro_lag_window: Literal[5] = 5
    event_window_hours: int = Field(gt=0)
    source_id: str
    batch_id: str
    calendar_version: str
    universe: str
    snapshot_hash: Digest
    macro: tuple[MacroSeriesFeatures, ...]
    participants: tuple[ParticipantFlowFeatures, ...]
    rows: tuple[SecurityFundamentalFeatures, ...]
    quarantined: tuple[QuarantinedFeatureInput, ...]

    @property
    def feature_id(self) -> str:
        return market_digest(self.model_dump(mode="json"))


def _provenance_for(
    row: FundamentalRevision | OwnershipRevision | ParticipantFlowRevision | EvidenceRevision,
    *,
    obs_date: date,
    raw_unit: str,
    normalized_unit: str,
) -> FeatureProvenance:
    return FeatureProvenance(
        source_id=row.source_id,
        event_id=row.event_id,
        origin_id=row.origin_id,
        revision=row.revision,
        supersedes_revision=row.supersedes_revision,
        observation_date=obs_date,
        published_at=row.published_at,
        received_at=row.received_at,
        available_from=row.available_from,
        raw_unit=raw_unit,
        normalized_unit=normalized_unit,
        content_hash=row.content_hash,
    )


def _select_lineage(
    records: tuple,
    *,
    cutoff: datetime,
    allowed_sources: frozenset[str],
    domain: Literal["fundamental", "ownership", "participant"],
    subject_label,
    date_attr: str,
    quarantined: list[QuarantinedFeatureInput],
    disputed_subjects: set[str] | None = None,
    dispute_filter=None,
) -> list:
    deliveries: dict[tuple[str, str, int], list] = defaultdict(list)
    for row in records:
        if row.available_from >= cutoff:
            continue
        obs_date = getattr(row, date_attr)
        if row.source_id not in allowed_sources:
            if disputed_subjects is not None and (dispute_filter is None or dispute_filter(row)):
                disputed_subjects.add(subject_label(row))
            quarantined.append(QuarantinedFeatureInput(
                domain=domain, subject=subject_label(row), source_id=row.source_id,
                event_id=row.event_id, origin_id=row.origin_id, revision=row.revision,
                observation_date=obs_date, reason="unregistered_source",
            ))
            continue
        deliveries[row.identity].append(row)

    by_origin: dict[str, list] = defaultdict(list)
    conflicted_origins: set[str] = set()
    for copies in deliveries.values():
        ordered = sorted(copies, key=lambda r: (r.received_at, r.available_from, r.content_hash))
        if len({(r.content_hash, r.published_at) for r in ordered}) != 1:
            conflicted_origins.add(ordered[0].origin_id)
            for item in ordered:
                if disputed_subjects is not None and (dispute_filter is None or dispute_filter(item)):
                    disputed_subjects.add(subject_label(item))
                quarantined.append(QuarantinedFeatureInput(
                    domain=domain, subject=subject_label(item), source_id=item.source_id,
                    event_id=item.event_id, origin_id=item.origin_id, revision=item.revision,
                    observation_date=getattr(item, date_attr), reason="conflicting_revision",
                ))
            continue
        by_origin[ordered[0].origin_id].append(ordered[0])

    selected = []
    for origin_id, items in sorted(by_origin.items()):
        if origin_id in conflicted_origins:
            for item in items:
                if disputed_subjects is not None and (dispute_filter is None or dispute_filter(item)):
                    disputed_subjects.add(subject_label(item))
                quarantined.append(QuarantinedFeatureInput(
                    domain=domain, subject=subject_label(item), source_id=item.source_id,
                    event_id=item.event_id, origin_id=item.origin_id, revision=item.revision,
                    observation_date=getattr(item, date_attr), reason="origin_has_conflict",
                ))
            continue
        versions = sorted(items, key=lambda r: (r.revision, r.source_id, r.event_id))
        revisions = [r.revision for r in versions]
        if revisions != list(range(1, len(versions) + 1)) or len({r.subject for r in versions}) != 1:
            for item in versions:
                if disputed_subjects is not None and (dispute_filter is None or dispute_filter(item)):
                    disputed_subjects.add(subject_label(item))
                quarantined.append(QuarantinedFeatureInput(
                    domain=domain, subject=subject_label(item), source_id=item.source_id,
                    event_id=item.event_id, origin_id=item.origin_id, revision=item.revision,
                    observation_date=getattr(item, date_attr), reason="broken_revision_lineage",
                ))
            continue
        selected.append(versions[-1])
    return selected


def _infer_economic_category(series_id: str, raw_unit: str) -> MacroCategory | None:
    key = _unit_key(raw_unit)
    if key in _CURRENCY_UNITS:
        return "currency"
    if key in _COMMODITY_UNITS:
        return "commodity"
    if key in _PCT_FACTORS:
        return "rate"
    lowered = series_id.lower()
    if "fx" in lowered or "usdinr" in lowered:
        return "currency"
    if "oil" in lowered or "brent" in lowered or "atf" in lowered:
        return "commodity"
    if "rate" in lowered or "repo" in lowered or "yield" in lowered or "gsec" in lowered:
        return "rate"
    return None


_MACRO_SQL = """
    WITH obs AS (
        SELECT item.* FROM unnest(?::STRUCT(
            category VARCHAR, series_id VARCHAR, unit VARCHAR,
            obs_date DATE, val DECIMAL(28, 10)
        )[]) AS obs(item)
    ), ranked AS (
        SELECT category, series_id, unit, obs_date, val,
               row_number() OVER (PARTITION BY category, series_id ORDER BY obs_date DESC) AS rn,
               count(*) OVER (PARTITION BY category, series_id) AS cnt
        FROM obs
    )
    SELECT category, series_id, any_value(unit), max(cnt),
           max(obs_date) FILTER (WHERE rn = 1),
           max(val) FILTER (WHERE rn = 1),
           max(val) FILTER (WHERE rn = 2),
           max(val) FILTER (WHERE rn = 6)
    FROM ranked
    GROUP BY category, series_id
    ORDER BY category, series_id
"""

_FLOW_SQL = """
    WITH flows AS (
        SELECT item.* FROM unnest(?::STRUCT(
            grp VARCHAR, obs_date DATE, status VARCHAR, net_crore DECIMAL(28, 10)
        )[]) AS flows(item)
    ), ranked AS (
        SELECT grp, obs_date, status, net_crore,
               row_number() OVER (PARTITION BY grp ORDER BY obs_date DESC) AS rn,
               count(*) OVER (PARTITION BY grp) AS cnt
        FROM flows
    )
    SELECT grp, max(cnt),
           max(obs_date) FILTER (WHERE rn = 1),
           max(status) FILTER (WHERE rn = 1),
           max(net_crore) FILTER (WHERE rn = 1),
           CASE WHEN max(cnt) >= 5 THEN sum(net_crore) FILTER (WHERE rn <= 5) END
    FROM ranked
    GROUP BY grp
    ORDER BY grp
"""

_EVENT_SQL = """
    WITH ev AS (
        SELECT item.* FROM unnest(?::STRUCT(
            issuer VARCHAR, kind VARCHAR, in_window BOOLEAN, is_correction BOOLEAN, age_hours DOUBLE
        )[]) AS ev(item)
    )
    SELECT issuer,
           count(*) FILTER (WHERE kind = 'filing' AND in_window),
           count(*) FILTER (WHERE kind = 'news' AND in_window),
           count(*) FILTER (WHERE is_correction AND in_window),
           min(age_hours)
    FROM ev
    GROUP BY issuer
"""


def fundamental_event_features(
    snapshot: MarketSnapshot,
    *,
    pack: FundamentalMacroPack | None = None,
    evidence: FictionalEvidence | EvidenceWindow | None = None,
    at: datetime | None = None,
    event_window_hours: int = 24,
) -> FundamentalEventFeatures:
    """Compute dated fundamental, currency, commodity, rate, ownership and event shadow features."""
    manifest, screen = snapshot.manifest, snapshot.screen
    if (manifest.data_class != "fictional" or snapshot.readiness.source.data_class != "fictional"
            or not snapshot.readiness.allowed or snapshot.readiness.purpose != "paper"
            or "paper" not in manifest.permitted_uses):
        raise ValidationError("Features require an admitted fictional paper snapshot.")
    if isinstance(event_window_hours, bool) or not isinstance(event_window_hours, int) or event_window_hours <= 0:
        raise ValidationError("event_window_hours must be a positive integer.")

    cutoff = screen.cutoff if at is None else at
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValidationError("Feature cutoff requires an explicit timezone.")
    if cutoff < screen.cutoff:
        raise ValidationError("Feature cutoff cannot precede the admitted snapshot cutoff.")
    cutoff_utc = cutoff.astimezone(UTC)
    window_start = cutoff_utc - timedelta(hours=event_window_hours)

    ev_window: EvidenceWindow | None = None
    if isinstance(evidence, FictionalEvidence):
        ev_window = evidence.at(cutoff)
    elif isinstance(evidence, EvidenceWindow):
        if evidence.cutoff != cutoff:
            raise ValidationError("EvidenceWindow cutoff must match the snapshot cutoff.")
        ev_window = evidence

    quarantined: list[QuarantinedFeatureInput] = []
    if ev_window is not None:
        for q_row in ev_window.quarantined:
            if isinstance(evidence, FictionalEvidence) and isinstance(q_row.data, (Economic, Participant)):
                # Handled directly from evidence.records with full lineage/conflict reasons below.
                continue
            dom: Literal["fundamental", "ownership", "currency", "commodity", "rate", "participant", "event"] = "event"
            subj = q_row.data.issuer
            if isinstance(q_row.data, Ownership):
                dom = "ownership"
            elif isinstance(q_row.data, Participant):
                dom = "participant"
                subj = q_row.data.group
            elif isinstance(q_row.data, Economic):
                inferred = _infer_economic_category(q_row.data.series_id, q_row.data.unit)
                dom = inferred if inferred is not None else "event"
                subj = q_row.data.series_id if inferred is not None else "GLOBAL"
            quarantined.append(QuarantinedFeatureInput(
                domain=dom, subject=subj, source_id=q_row.source_id,
                event_id=q_row.event_id, origin_id=q_row.origin_id, revision=q_row.revision,
                observation_date=q_row.observation_date, reason="quarantined_evidence_window",
            ))

    data_pack = pack or FundamentalMacroPack()

    # 1. Macro series (currency, commodity, rates) including Economic evidence
    raw_macro: list[MacroSeriesRevision] = list(data_pack.macro)
    preselected_macro: list[MacroSeriesRevision] = []
    if isinstance(evidence, FictionalEvidence):
        for e_row in evidence.records:
            if not e_row.registered or e_row.available_from >= cutoff_utc or not isinstance(e_row.data, Economic):
                continue
            cat = _infer_economic_category(e_row.data.series_id, e_row.data.unit)
            if cat is None:
                quarantined.append(QuarantinedFeatureInput(
                    domain="event", subject="GLOBAL", source_id=e_row.source_id,
                    event_id=e_row.event_id, origin_id=e_row.origin_id, revision=e_row.revision,
                    observation_date=e_row.observation_date, reason="unknown_economic_category",
                ))
                continue
            raw_macro.append(MacroSeriesRevision(
                category=cat, source_id=e_row.source_id, event_id=e_row.event_id,
                origin_id=e_row.origin_id, series_id=e_row.data.series_id,
                observation_date=e_row.observation_date, revision=e_row.revision,
                supersedes_revision=e_row.supersedes_revision,
                published_at=e_row.published_at, received_at=e_row.received_at,
                available_from=e_row.available_from, value=e_row.data.value, unit=e_row.data.unit,
            ))
    elif ev_window is not None:
        for group in ev_window.reports:
            first = group[0]
            if isinstance(first.data, Economic):
                cat = _infer_economic_category(first.data.series_id, first.data.unit)
                if cat is None:
                    quarantined.append(QuarantinedFeatureInput(
                        domain="event", subject="GLOBAL", source_id=first.source_id,
                        event_id=first.event_id, origin_id=first.origin_id, revision=first.revision,
                        observation_date=first.observation_date, reason="unknown_economic_category",
                    ))
                    continue
                preselected_macro.append(MacroSeriesRevision(
                    category=cat, source_id=first.source_id, event_id=first.event_id,
                    origin_id=first.origin_id, series_id=first.data.series_id,
                    observation_date=first.observation_date, revision=first.revision,
                    supersedes_revision=first.supersedes_revision,
                    published_at=first.published_at, received_at=first.received_at,
                    available_from=first.available_from, value=first.data.value, unit=first.data.unit,
                ))

    macro_deliveries: dict[tuple[str, str, int], list[MacroSeriesRevision]] = defaultdict(list)
    for m_row in raw_macro:
        if not m_row.verified:
            if m_row.observation_date < cutoff.astimezone(IST).date():
                quarantined.append(QuarantinedFeatureInput(
                    domain=m_row.category, subject=m_row.series_id, source_id=m_row.source_id,
                    event_id=m_row.event_id, origin_id=m_row.origin_id, revision=m_row.revision,
                    observation_date=m_row.observation_date, reason="unverified_vintage",
                ))
            continue
        assert m_row.available_from is not None and m_row.revision is not None
        if m_row.available_from >= cutoff_utc:
            continue
        if m_row.source_id not in _ALLOWED_MACRO_SOURCES:
            quarantined.append(QuarantinedFeatureInput(
                domain=m_row.category, subject=m_row.series_id, source_id=m_row.source_id,
                event_id=m_row.event_id, origin_id=m_row.origin_id, revision=m_row.revision,
                observation_date=m_row.observation_date, reason="unregistered_source",
            ))
            continue
        macro_deliveries[(m_row.source_id, m_row.event_id, m_row.revision)].append(m_row)

    macro_by_origin: dict[str, list[MacroSeriesRevision]] = defaultdict(list)
    macro_conflicted_origins: set[str] = set()
    for copies in macro_deliveries.values():
        ordered = sorted(copies, key=lambda r: (r.received_at, r.available_from, r.content_hash))
        if len({(r.content_hash, r.published_at) for r in ordered}) != 1:
            macro_conflicted_origins.add(ordered[0].origin_id)
            for item in ordered:
                quarantined.append(QuarantinedFeatureInput(
                    domain=item.category, subject=item.series_id, source_id=item.source_id,
                    event_id=item.event_id, origin_id=item.origin_id, revision=item.revision,
                    observation_date=item.observation_date, reason="conflicting_revision",
                ))
            continue
        macro_by_origin[ordered[0].origin_id].append(ordered[0])

    macro_series_points: dict[tuple[MacroCategory, str], dict[date, tuple[Decimal, str, FeatureProvenance]]] = defaultdict(dict)
    macro_known_series: set[tuple[MacroCategory, str]] = {
        (q.domain, q.subject)  # type: ignore[misc]
        for q in quarantined if q.domain in ("currency", "commodity", "rate")
    }
    macro_disputed_series: set[tuple[MacroCategory, str]] = set(macro_known_series)
    resolved_macro: list[MacroSeriesRevision] = list(preselected_macro)
    for origin_id, items in sorted(macro_by_origin.items()):
        sample_item = items[0]
        series_key = (sample_item.category, sample_item.series_id)
        macro_known_series.add(series_key)
        if origin_id in macro_conflicted_origins:
            macro_disputed_series.add(series_key)
            for item in items:
                quarantined.append(QuarantinedFeatureInput(
                    domain=item.category, subject=item.series_id, source_id=item.source_id,
                    event_id=item.event_id, origin_id=item.origin_id, revision=item.revision,
                    observation_date=item.observation_date, reason="origin_has_conflict",
                ))
            continue
        versions = sorted(items, key=lambda r: (r.revision or 0, r.source_id, r.event_id))
        revisions = [r.revision for r in versions]
        if revisions != list(range(1, len(versions) + 1)) or len({r.subject for r in versions}) != 1:
            macro_disputed_series.add(series_key)
            for item in versions:
                quarantined.append(QuarantinedFeatureInput(
                    domain=item.category, subject=item.series_id, source_id=item.source_id,
                    event_id=item.event_id, origin_id=item.origin_id, revision=item.revision,
                    observation_date=item.observation_date, reason="broken_revision_lineage",
                ))
            continue
        resolved_macro.append(versions[-1])

    for latest_m in resolved_macro:
        series_key = (latest_m.category, latest_m.series_id)
        macro_known_series.add(series_key)
        assert (
            latest_m.revision is not None
            and latest_m.published_at is not None
            and latest_m.received_at is not None
            and latest_m.available_from is not None
        )
        if latest_m.value is None:
            quarantined.append(QuarantinedFeatureInput(
                domain=latest_m.category, subject=latest_m.series_id, source_id=latest_m.source_id,
                event_id=latest_m.event_id, origin_id=latest_m.origin_id, revision=latest_m.revision,
                observation_date=latest_m.observation_date, reason="null_observation",
            ))
            continue
        try:
            norm_val, norm_unit = normalize_macro_value(latest_m.category, latest_m.value, latest_m.unit)
        except ValueError:
            macro_disputed_series.add(series_key)
            quarantined.append(QuarantinedFeatureInput(
                domain=latest_m.category, subject=latest_m.series_id, source_id=latest_m.source_id,
                event_id=latest_m.event_id, origin_id=latest_m.origin_id, revision=latest_m.revision,
                observation_date=latest_m.observation_date, reason="incompatible_unit",
            ))
            continue
        assert norm_val is not None
        if latest_m.category in ("currency", "commodity") and norm_val <= 0:
            macro_disputed_series.add(series_key)
            quarantined.append(QuarantinedFeatureInput(
                domain=latest_m.category, subject=latest_m.series_id, source_id=latest_m.source_id,
                event_id=latest_m.event_id, origin_id=latest_m.origin_id, revision=latest_m.revision,
                observation_date=latest_m.observation_date, reason="non_positive_level",
            ))
            continue
        prov = FeatureProvenance(
            source_id=latest_m.source_id, event_id=latest_m.event_id, origin_id=latest_m.origin_id,
            revision=latest_m.revision, supersedes_revision=latest_m.supersedes_revision,
            observation_date=latest_m.observation_date, published_at=latest_m.published_at,
            received_at=latest_m.received_at, available_from=latest_m.available_from,
            raw_unit=latest_m.unit, normalized_unit=norm_unit, content_hash=latest_m.content_hash,
        )
        prior_point = macro_series_points[series_key].get(latest_m.observation_date)
        if prior_point is not None and (prior_point[0], prior_point[1]) != (norm_val, norm_unit):
            macro_disputed_series.add(series_key)
            quarantined.append(QuarantinedFeatureInput(
                domain=latest_m.category, subject=latest_m.series_id, source_id=latest_m.source_id,
                event_id=latest_m.event_id, origin_id=latest_m.origin_id, revision=latest_m.revision,
                observation_date=latest_m.observation_date, reason="duplicate_observation_date_conflict",
            ))
            macro_series_points[series_key].pop(latest_m.observation_date, None)
            continue
        macro_series_points[series_key][latest_m.observation_date] = (norm_val, norm_unit, prov)

    macro_sql_inputs: list[dict[str, object]] = []
    macro_latest_prov: dict[tuple[str, str], FeatureProvenance] = {}
    macro_unit_mismatch: set[tuple[MacroCategory, str]] = set()
    for series_key, dated_map in sorted(macro_series_points.items()):
        units = {u for _, u, _ in dated_map.values()}
        if len(units) > 1:
            macro_unit_mismatch.add(series_key)
            macro_disputed_series.add(series_key)
            for obs_d, (_, _, prov) in sorted(dated_map.items()):
                quarantined.append(QuarantinedFeatureInput(
                    domain=series_key[0], subject=series_key[1], source_id=prov.source_id,
                    event_id=prov.event_id, origin_id=prov.origin_id, revision=prov.revision,
                    observation_date=obs_d, reason="inconsistent_series_unit",
                ))
            continue
        if series_key in macro_disputed_series or not dated_map:
            continue
        latest_d = max(dated_map)
        macro_latest_prov[series_key] = dated_map[latest_d][2]
        for obs_d, (val_dec, unit_str, _) in sorted(dated_map.items()):
            macro_sql_inputs.append({
                "category": series_key[0], "series_id": series_key[1],
                "unit": unit_str, "obs_date": obs_d, "val": val_dec,
            })

    # 2. Participant flows (market-wide GLOBAL only)
    raw_flows: list[ParticipantFlowRevision] = list(data_pack.participants)
    preselected_flows: list[ParticipantFlowRevision] = []
    if isinstance(evidence, FictionalEvidence):
        for e_row in evidence.records:
            if not e_row.registered or e_row.available_from >= cutoff_utc or not isinstance(e_row.data, Participant):
                continue
            raw_flows.append(ParticipantFlowRevision(
                source_id=e_row.source_id, event_id=e_row.event_id, origin_id=e_row.origin_id,
                observation_date=e_row.observation_date, revision=e_row.revision,
                supersedes_revision=e_row.supersedes_revision, published_at=e_row.published_at,
                received_at=e_row.received_at, available_from=e_row.available_from,
                group=e_row.data.group, status=e_row.data.status,
                net_flow=ReportedAmount(value=e_row.data.net_inr_crore, unit="INR_CRORE"),
            ))
    elif ev_window is not None:
        for group in ev_window.reports:
            first = group[0]
            if isinstance(first.data, Participant):
                preselected_flows.append(ParticipantFlowRevision(
                    source_id=first.source_id, event_id=first.event_id, origin_id=first.origin_id,
                    observation_date=first.observation_date, revision=first.revision,
                    supersedes_revision=first.supersedes_revision, published_at=first.published_at,
                    received_at=first.received_at, available_from=first.available_from,
                    group=first.data.group, status=first.data.status,
                    net_flow=ReportedAmount(value=first.data.net_inr_crore, unit="INR_CRORE"),
                ))

    selected_flows = _select_lineage(
        tuple(raw_flows), cutoff=cutoff_utc, allowed_sources=_ALLOWED_PARTICIPANT_SOURCES,
        domain="participant", subject_label=lambda r: r.group, date_attr="observation_date",
        quarantined=quarantined,
    ) + preselected_flows
    flow_disputed_groups: set[str] = {q.subject for q in quarantined if q.domain == "participant"}
    flow_known_groups: set[str] = set(flow_disputed_groups)
    flow_points: dict[str, dict[date, tuple[Decimal, Literal["provisional", "final"], FeatureProvenance]]] = defaultdict(dict)
    for f_row in selected_flows:
        flow_known_groups.add(f_row.group)
        if f_row.net_flow.value is None:
            quarantined.append(QuarantinedFeatureInput(
                domain="participant", subject=f_row.group, source_id=f_row.source_id,
                event_id=f_row.event_id, origin_id=f_row.origin_id, revision=f_row.revision,
                observation_date=f_row.observation_date, reason="null_observation",
            ))
            continue
        try:
            norm_flow, norm_unit = normalize_monetary_inr_crore(f_row.net_flow.value, f_row.net_flow.unit)
        except ValueError:
            flow_disputed_groups.add(f_row.group)
            quarantined.append(QuarantinedFeatureInput(
                domain="participant", subject=f_row.group, source_id=f_row.source_id,
                event_id=f_row.event_id, origin_id=f_row.origin_id, revision=f_row.revision,
                observation_date=f_row.observation_date, reason="incompatible_unit",
            ))
            continue
        assert norm_flow is not None
        prov = _provenance_for(f_row, obs_date=f_row.observation_date, raw_unit=f_row.net_flow.unit, normalized_unit=norm_unit)
        existing_f = flow_points[f_row.group].get(f_row.observation_date)
        if existing_f is not None:
            # Prefer final over provisional on the same date; conflict if same status differs.
            if existing_f[1] == f_row.status and existing_f[0] != norm_flow:
                flow_disputed_groups.add(f_row.group)
                quarantined.append(QuarantinedFeatureInput(
                    domain="participant", subject=f_row.group, source_id=f_row.source_id,
                    event_id=f_row.event_id, origin_id=f_row.origin_id, revision=f_row.revision,
                    observation_date=f_row.observation_date, reason="duplicate_observation_date_conflict",
                ))
                flow_points[f_row.group].pop(f_row.observation_date, None)
                continue
            if existing_f[1] == "final" and f_row.status == "provisional":
                continue
        flow_points[f_row.group][f_row.observation_date] = (norm_flow, f_row.status, prov)

    flow_sql_inputs: list[dict[str, object]] = []
    flow_latest_prov: dict[str, FeatureProvenance] = {}
    for grp, dated_flows in sorted(flow_points.items()):
        if grp in flow_disputed_groups or not dated_flows:
            continue
        latest_d = max(dated_flows)
        flow_latest_prov[grp] = dated_flows[latest_d][2]
        for obs_d, (val_dec, status_str, _) in sorted(dated_flows.items()):
            flow_sql_inputs.append({
                "grp": grp, "obs_date": obs_d, "status": status_str, "net_crore": val_dec,
            })

    # 3. Fundamentals & announcement surprises per issuer
    disputed_reported_issuers: set[str] = set()
    disputed_reference_issuers: set[str] = set()
    selected_fundamentals = _select_lineage(
        data_pack.fundamentals, cutoff=cutoff_utc, allowed_sources=_ALLOWED_FUNDAMENTAL_SOURCES,
        domain="fundamental", subject_label=lambda r: r.issuer, date_attr="period_end",
        quarantined=quarantined, disputed_subjects=disputed_reported_issuers,
        dispute_filter=lambda r: r.kind == "reported",
    )
    for q_item in quarantined:
        if q_item.domain == "fundamental" and q_item.subject not in disputed_reported_issuers:
            disputed_reference_issuers.add(q_item.subject)
    reported_by_issuer: dict[str, dict[date, FundamentalRevision]] = defaultdict(dict)
    reference_by_issuer: dict[str, dict[date, FundamentalRevision]] = defaultdict(dict)
    issuer_quarantined: set[str] = set()
    for q_item in quarantined:
        if q_item.domain in ("fundamental", "ownership", "event") and q_item.subject != "GLOBAL":
            issuer_quarantined.add(q_item.subject)

    for fund_row in selected_fundamentals:
        target_map = reported_by_issuer if fund_row.kind == "reported" else reference_by_issuer
        if fund_row.period_end in target_map[fund_row.issuer]:
            issuer_quarantined.add(fund_row.issuer)
            if fund_row.kind == "reported":
                disputed_reported_issuers.add(fund_row.issuer)
            else:
                disputed_reference_issuers.add(fund_row.issuer)
            quarantined.append(QuarantinedFeatureInput(
                domain="fundamental", subject=fund_row.issuer, source_id=fund_row.source_id,
                event_id=fund_row.event_id, origin_id=fund_row.origin_id, revision=fund_row.revision,
                observation_date=fund_row.period_end, reason="duplicate_period_disclosure",
            ))
            target_map[fund_row.issuer].pop(fund_row.period_end, None)
            continue
        target_map[fund_row.issuer][fund_row.period_end] = fund_row

    # 4. Ownership per issuer (combining structured OwnershipRevision and EvidenceWindow Ownership)
    disputed_ownership_issuers: set[str] = {q.subject for q in quarantined if q.domain == "ownership"}
    selected_ownership = _select_lineage(
        data_pack.ownership, cutoff=cutoff_utc, allowed_sources=_ALLOWED_OWNERSHIP_SOURCES,
        domain="ownership", subject_label=lambda r: r.issuer, date_attr="period_end",
        quarantined=quarantined, disputed_subjects=disputed_ownership_issuers,
    )
    ownership_by_issuer: dict[str, dict[date, OwnershipRevision]] = defaultdict(dict)
    for own_row in selected_ownership:
        if own_row.period_end in ownership_by_issuer[own_row.issuer]:
            issuer_quarantined.add(own_row.issuer)
            disputed_ownership_issuers.add(own_row.issuer)
            quarantined.append(QuarantinedFeatureInput(
                domain="ownership", subject=own_row.issuer, source_id=own_row.source_id,
                event_id=own_row.event_id, origin_id=own_row.origin_id, revision=own_row.revision,
                observation_date=own_row.period_end, reason="duplicate_period_disclosure",
            ))
            ownership_by_issuer[own_row.issuer].pop(own_row.period_end, None)
            continue
        ownership_by_issuer[own_row.issuer][own_row.period_end] = own_row

    ev_holder_stakes: dict[str, dict[date, list[EvidenceRevision]]] = defaultdict(lambda: defaultdict(list))
    dedup_events: dict[tuple[str, str, str], dict[str, object]] = {}
    has_event_feed = ev_window is not None or bool(data_pack.fundamentals) or bool(data_pack.ownership)

    def _record_event(issuer_name: str, kind: str, origin_key: str, avail: datetime, revision: int) -> None:
        age_h = (cutoff_utc - avail).total_seconds() / 3600.0
        key = (issuer_name, kind, origin_key)
        existing = dedup_events.get(key)
        if existing is None or age_h < float(existing["age_hours"]):  # type: ignore[arg-type]
            dedup_events[key] = {
                "issuer": issuer_name,
                "kind": kind,
                "in_window": avail >= window_start,
                "is_correction": revision > 1,
                "age_hours": age_h,
            }

    if ev_window is not None:
        for group in ev_window.reports:
            first = group[0]
            earliest_avail = min(r.available_from for r in group)
            if isinstance(first.data, Filing):
                _record_event(first.data.issuer, "filing", first.origin_id, earliest_avail, first.revision)
            elif isinstance(first.data, News):
                # Syndicated copies in `group` count as one deduplicated news story.
                story_key = ":".join(first.report_key)
                _record_event(first.data.issuer, "news", story_key, earliest_avail, first.revision)
            elif isinstance(first.data, Ownership):
                ev_holder_stakes[first.data.issuer][first.observation_date].append(first)
                _record_event(first.data.issuer, "ownership", first.origin_id, earliest_avail, first.revision)

    for issuer_key, period_map in reported_by_issuer.items():
        for f_item in period_map.values():
            _record_event(issuer_key, "filing", f_item.origin_id, f_item.available_from, f_item.revision)

    for issuer_key, period_map in ownership_by_issuer.items():
        for o_item in period_map.values():
            _record_event(issuer_key, "ownership", o_item.origin_id, o_item.available_from, o_item.revision)

    event_sql_inputs = [dedup_events[k] for k in sorted(dedup_events)]

    # Run all time-series & event aggregations in restricted in-memory DuckDB
    macro_agg_rows = []
    flow_agg_rows = []
    event_agg_map: dict[str, tuple[int, int, int, float | None]] = {}
    with duckdb.connect(":memory:", config={"threads": 1, "enable_external_access": False}) as db:
        if macro_sql_inputs:
            macro_agg_rows = db.execute(_MACRO_SQL, [macro_sql_inputs]).fetchall()
        if flow_sql_inputs:
            flow_agg_rows = db.execute(_FLOW_SQL, [flow_sql_inputs]).fetchall()
        if event_sql_inputs:
            for iss, f_cnt, n_cnt, c_cnt, min_age in db.execute(_EVENT_SQL, [event_sql_inputs]).fetchall():
                event_agg_map[iss] = (int(f_cnt), int(n_cnt), int(c_cnt), float(min_age) if min_age is not None else None)

    macro_features: list[MacroSeriesFeatures] = []
    seen_macro_keys: set[tuple[str, str]] = set()
    for cat, s_id, unit_str, cnt, latest_d, latest_v, prev_v, lag5_v in macro_agg_rows:
        seen_macro_keys.add((cat, s_id))
        gaps: list[str] = []
        c1_pct = c5_pct = c1_bps = c5_bps = None
        if cat in ("currency", "commodity"):
            if prev_v is not None and prev_v > 0:
                c1_pct = float(Decimal("100") * (latest_v - prev_v) / prev_v)
            else:
                gaps.append("need 2 observations for 1-step change")
            if cnt >= 6 and lag5_v is not None and lag5_v > 0:
                c5_pct = float(Decimal("100") * (latest_v - lag5_v) / lag5_v)
            else:
                gaps.append("need 6 observations for 5-step change")
        else:
            if prev_v is not None:
                c1_bps = float(Decimal("100") * (latest_v - prev_v))
            else:
                gaps.append("need 2 observations for 1-step change")
            if cnt >= 6 and lag5_v is not None:
                c5_bps = float(Decimal("100") * (latest_v - lag5_v))
            else:
                gaps.append("need 6 observations for 5-step change")
        macro_features.append(MacroSeriesFeatures(
            category=cat, series_id=s_id, unit=unit_str, observations_count=int(cnt),
            latest_date=latest_d, latest_value=float(latest_v),
            change_1_pct=c1_pct, change_5_pct=c5_pct, change_1_bps=c1_bps, change_5_bps=c5_bps,
            provenance=macro_latest_prov[(cat, s_id)], gaps=tuple(gaps),
        ))

    for cat, s_id in sorted(macro_known_series):
        if (cat, s_id) not in seen_macro_keys:
            default_unit = "INR_per_USD" if cat == "currency" else ("pct" if cat == "rate" else "unknown")
            reasons = ["no eligible observations"]
            if (cat, s_id) in macro_unit_mismatch:
                reasons.append("inconsistent series unit")
            elif (cat, s_id) in macro_disputed_series:
                reasons.append("quarantined macro revision")
            macro_features.append(MacroSeriesFeatures(
                category=cat, series_id=s_id, unit=default_unit, observations_count=0,
                latest_date=None, latest_value=None, provenance=None, gaps=tuple(reasons),
            ))
    macro_features.sort(key=lambda r: (r.category, r.series_id))

    seen_flow_groups: set[str] = set()
    participant_features: list[ParticipantFlowFeatures] = []
    for grp, cnt, latest_d, status_str, latest_net, roll_5 in flow_agg_rows:
        seen_flow_groups.add(grp)
        f_gaps: list[str] = []
        if roll_5 is None:
            f_gaps.append("need 5 observations for rolling flow")
        participant_features.append(ParticipantFlowFeatures(
            group=grp, observations_count=int(cnt), latest_date=latest_d,
            latest_status=status_str, latest_net_inr_crore=float(latest_net),
            rolling_5_net_inr_crore=float(roll_5) if roll_5 is not None else None,
            provenance=flow_latest_prov[grp], gaps=tuple(f_gaps),
        ))
    for grp in sorted(flow_known_groups):
        if grp not in seen_flow_groups:
            reasons = ["no eligible observations"]
            if grp in flow_disputed_groups:
                reasons.append("quarantined participant revision")
            participant_features.append(ParticipantFlowFeatures(
                group=grp, observations_count=0, latest_date=None, latest_status=None,
                latest_net_inr_crore=None, rolling_5_net_inr_crore=None, provenance=None,
                gaps=tuple(reasons),
            ))
    participant_features.sort(key=lambda r: r.group)

    candidates = sorted([r.candidate for r in (*screen.ranked, *screen.excluded)], key=lambda c: c.security.code)
    security_rows: list[SecurityFundamentalFeatures] = []

    for candidate in candidates:
        sec = candidate.security
        issuer = sec.issuer
        prov_map: dict[str, FeatureProvenance] = {}
        row_gaps: list[str] = []

        def extract_monetary(
            source_row: FundamentalRevision,
            field_name: str,
            non_negative: bool = False,
            record_prov: bool = True,
        ) -> Decimal | None:
            amount: ReportedAmount | None = getattr(source_row, field_name)
            if amount is None or amount.value is None:
                return None
            try:
                norm, norm_unit = normalize_monetary_inr_crore(amount.value, amount.unit)
            except ValueError:
                issuer_quarantined.add(issuer)
                quarantined.append(QuarantinedFeatureInput(
                    domain="fundamental", subject=issuer, source_id=source_row.source_id,
                    event_id=source_row.event_id, origin_id=source_row.origin_id, revision=source_row.revision,
                    observation_date=source_row.period_end, reason=f"incompatible_unit:{field_name}",
                ))
                return None
            assert norm is not None
            if non_negative and norm < 0:
                issuer_quarantined.add(issuer)
                quarantined.append(QuarantinedFeatureInput(
                    domain="fundamental", subject=issuer, source_id=source_row.source_id,
                    event_id=source_row.event_id, origin_id=source_row.origin_id, revision=source_row.revision,
                    observation_date=source_row.period_end, reason=f"negative_balance_sheet:{field_name}",
                ))
                return None
            if record_prov:
                prov_map[field_name] = _provenance_for(
                    source_row, obs_date=source_row.period_end, raw_unit=amount.unit, normalized_unit=norm_unit,
                )
            return norm

        def extract_bounded_pct(
            source_row: FundamentalRevision | OwnershipRevision,
            field_name: str,
            domain_tag: Literal["fundamental", "ownership"],
            record_prov: bool = True,
        ) -> Decimal | None:
            amount: ReportedAmount | None = getattr(source_row, field_name)
            if amount is None or amount.value is None:
                return None
            try:
                norm, norm_unit = normalize_pct(amount.value, amount.unit)
            except ValueError:
                issuer_quarantined.add(issuer)
                quarantined.append(QuarantinedFeatureInput(
                    domain=domain_tag, subject=issuer, source_id=source_row.source_id,
                    event_id=source_row.event_id, origin_id=source_row.origin_id, revision=source_row.revision,
                    observation_date=source_row.period_end, reason=f"incompatible_unit:{field_name}",
                ))
                return None
            assert norm is not None
            if not (Decimal("0") <= norm <= Decimal("100")):
                issuer_quarantined.add(issuer)
                quarantined.append(QuarantinedFeatureInput(
                    domain=domain_tag, subject=issuer, source_id=source_row.source_id,
                    event_id=source_row.event_id, origin_id=source_row.origin_id, revision=source_row.revision,
                    observation_date=source_row.period_end, reason=f"out_of_bounds_pct:{field_name}",
                ))
                return None
            if record_prov:
                prov_map[field_name] = _provenance_for(
                    source_row, obs_date=source_row.period_end, raw_unit=amount.unit, normalized_unit=norm_unit,
                )
            return norm

        fund_periods = [] if issuer in disputed_reported_issuers else sorted(reported_by_issuer.get(issuer, {}))
        f_period_end: date | None = None
        rev_crore = op_crore = np_crore = cash_crore = debt_crore = kpi_pct = None
        op_margin_pct = net_debt_to_rev = None
        fuel_hedge = fx_hedge = fx_debt_share = comm_rev_share = None
        surprise_basis: SurpriseBasis | None = None
        rev_surp_crore = rev_surp_pct = op_surp_crore = op_surp_pct = margin_surp_pp = kpi_surp_pp = None

        if fund_periods:
            f_period_end = fund_periods[-1]
            latest_f = reported_by_issuer[issuer][f_period_end]
            rev_crore = extract_monetary(latest_f, "revenue", non_negative=True)
            op_crore = extract_monetary(latest_f, "operating_profit")
            np_crore = extract_monetary(latest_f, "net_profit")
            cash_crore = extract_monetary(latest_f, "cash", non_negative=True)
            debt_crore = extract_monetary(latest_f, "total_debt", non_negative=True)
            kpi_pct = extract_bounded_pct(latest_f, "operating_kpi", "fundamental")
            fuel_hedge = extract_bounded_pct(latest_f, "fuel_hedge", "fundamental")
            fx_hedge = extract_bounded_pct(latest_f, "fx_hedge", "fundamental")
            fx_debt_share = extract_bounded_pct(latest_f, "fx_debt_share", "fundamental")
            comm_rev_share = extract_bounded_pct(latest_f, "commodity_revenue_share", "fundamental")

            if rev_crore is not None and rev_crore > 0:
                if op_crore is not None:
                    op_margin_pct = float(Decimal("100") * op_crore / rev_crore)
                if debt_crore is not None and cash_crore is not None:
                    net_debt_to_rev = float((debt_crore - cash_crore) / rev_crore)

            # Announcement surprise: compare against pre-announcement reference or prior reported period.
            baseline_f: FundamentalRevision | None = None
            ref_candidate = (
                None if issuer in disputed_reference_issuers
                else reference_by_issuer.get(issuer, {}).get(f_period_end)
            )
            if ref_candidate is not None:
                if ref_candidate.available_from < latest_f.published_at:
                    baseline_f = ref_candidate
                    surprise_basis = "pre_announcement_reference"
                else:
                    issuer_quarantined.add(issuer)
                    quarantined.append(QuarantinedFeatureInput(
                        domain="fundamental", subject=issuer, source_id=ref_candidate.source_id,
                        event_id=ref_candidate.event_id, origin_id=ref_candidate.origin_id,
                        revision=ref_candidate.revision, observation_date=ref_candidate.period_end,
                        reason="post_announcement_reference_excluded",
                    ))
            if baseline_f is None and len(fund_periods) >= 2:
                baseline_f = reported_by_issuer[issuer][fund_periods[-2]]
                surprise_basis = "prior_period"

            if baseline_f is not None:
                base_rev = extract_monetary(baseline_f, "revenue", non_negative=True, record_prov=False)
                base_op = extract_monetary(baseline_f, "operating_profit", record_prov=False)
                base_kpi = extract_bounded_pct(baseline_f, "operating_kpi", "fundamental", record_prov=False)
                if base_rev is not None and baseline_f.revenue is not None:
                    prov_map["surprise_baseline"] = _provenance_for(
                        baseline_f, obs_date=baseline_f.period_end,
                        raw_unit=baseline_f.revenue.unit, normalized_unit="INR_CRORE",
                    )
                elif base_op is not None and baseline_f.operating_profit is not None:
                    prov_map["surprise_baseline"] = _provenance_for(
                        baseline_f, obs_date=baseline_f.period_end,
                        raw_unit=baseline_f.operating_profit.unit, normalized_unit="INR_CRORE",
                    )
                elif base_kpi is not None and baseline_f.operating_kpi is not None:
                    prov_map["surprise_baseline"] = _provenance_for(
                        baseline_f, obs_date=baseline_f.period_end,
                        raw_unit=baseline_f.operating_kpi.unit, normalized_unit="pct",
                    )

                if rev_crore is not None and base_rev is not None:
                    rev_surp_crore = float(rev_crore - base_rev)
                    if base_rev > 0:
                        rev_surp_pct = float(Decimal("100") * (rev_crore - base_rev) / base_rev)
                    else:
                        row_gaps.append("zero revenue surprise baseline")
                if op_crore is not None and base_op is not None:
                    op_surp_crore = float(op_crore - base_op)
                    if base_op != 0:
                        op_surp_pct = float(Decimal("100") * (op_crore - base_op) / abs(base_op))
                    else:
                        row_gaps.append("zero operating_profit surprise baseline")
                if (op_margin_pct is not None and base_rev is not None and base_rev > 0 and base_op is not None):
                    base_margin = float(Decimal("100") * base_op / base_rev)
                    margin_surp_pp = op_margin_pct - base_margin
                if kpi_pct is not None and base_kpi is not None:
                    kpi_surp_pp = float(kpi_pct - base_kpi)
            else:
                row_gaps.append("missing surprise baseline")
        else:
            row_gaps.append("missing fundamentals")

        # Unknown vs zero exposure missingness accounting
        for exp_name, exp_val in (
            ("fuel_hedge", fuel_hedge),
            ("fx_hedge", fx_hedge),
            ("fx_debt_share", fx_debt_share),
            ("commodity_revenue_share", comm_rev_share),
        ):
            if exp_val is None:
                row_gaps.append(f"missing {exp_name}")

        disputed_ownership = issuer in disputed_ownership_issuers
        own_periods = [] if disputed_ownership else sorted(ownership_by_issuer.get(issuer, {}))
        own_period_end: date | None = None
        promoter_pct = inst_pct = pledge_pct = inst_change_pp = None
        if own_periods:
            own_period_end = own_periods[-1]
            latest_o = ownership_by_issuer[issuer][own_period_end]
            p_dec = extract_bounded_pct(latest_o, "promoter_stake", "ownership")
            i_dec = extract_bounded_pct(latest_o, "institutional_stake", "ownership")
            pl_dec = extract_bounded_pct(latest_o, "pledged_promoter", "ownership")
            promoter_pct = float(p_dec) if p_dec is not None else None
            inst_pct = float(i_dec) if i_dec is not None else None
            pledge_pct = float(pl_dec) if pl_dec is not None else None
            if len(own_periods) >= 2 and i_dec is not None:
                prev_o = ownership_by_issuer[issuer][own_periods[-2]]
                prev_i = extract_bounded_pct(prev_o, "institutional_stake", "ownership", record_prov=False)
                if prev_i is not None:
                    inst_change_pp = float(i_dec - prev_i)
                else:
                    row_gaps.append("missing prior institutional_stake")
            elif i_dec is not None:
                row_gaps.append("missing prior institutional_stake")
        elif not disputed_ownership and issuer in ev_holder_stakes and ev_holder_stakes[issuer]:
            # Fallback to dated holder disclosures from EvidenceWindow
            own_period_end = max(ev_holder_stakes[issuer])
            holders = sorted(ev_holder_stakes[issuer][own_period_end], key=lambda r: (r.data.holder, r.origin_id))
            total_stake = sum((r.data.stake_pct for r in holders), Decimal("0"))
            if total_stake <= Decimal("100"):
                inst_pct = float(total_stake)
                first_h = holders[0]
                prov_map["institutional_stake"] = _provenance_for(
                    first_h, obs_date=first_h.observation_date, raw_unit="pct", normalized_unit="pct",
                )
                if len(ev_holder_stakes[issuer]) >= 2:
                    prev_d = sorted(ev_holder_stakes[issuer])[-2]
                    prev_total = sum((r.data.stake_pct for r in ev_holder_stakes[issuer][prev_d]), Decimal("0"))
                    inst_change_pp = float(total_stake - prev_total)
                else:
                    row_gaps.append("missing prior institutional_stake")
        else:
            row_gaps.append("missing ownership")

        if pledge_pct is None:
            row_gaps.append("missing pledged_promoter")

        # Event window features
        filing_cnt = news_cnt = corr_cnt = None
        last_age_h: float | None = None
        if has_event_feed:
            f_c, n_c, c_c, min_age = event_agg_map.get(issuer, (0, 0, 0, None))
            filing_cnt = f_c
            news_cnt = n_c if ev_window is not None else None
            corr_cnt = c_c
            last_age_h = min_age
            if ev_window is None:
                row_gaps.append("no news window")
        else:
            row_gaps.append("no event window")

        has_q = issuer in issuer_quarantined or any(
            q.domain in ("fundamental", "ownership", "event") and q.subject == issuer
            for q in quarantined
        )
        if has_q:
            row_gaps.append("quarantined evidence")

        security_rows.append(SecurityFundamentalFeatures(
            code=sec.code,
            issuer=issuer,
            venue=candidate.chosen_venue,
            industry=sec.industry,
            fundamental_period_end=f_period_end,
            revenue_inr_crore=float(rev_crore) if rev_crore is not None else None,
            operating_profit_inr_crore=float(op_crore) if op_crore is not None else None,
            net_profit_inr_crore=float(np_crore) if np_crore is not None else None,
            cash_inr_crore=float(cash_crore) if cash_crore is not None else None,
            total_debt_inr_crore=float(debt_crore) if debt_crore is not None else None,
            operating_margin_pct=op_margin_pct,
            net_debt_to_revenue=net_debt_to_rev,
            operating_kpi_pct=float(kpi_pct) if kpi_pct is not None else None,
            surprise_basis=surprise_basis,
            revenue_surprise_inr_crore=rev_surp_crore,
            revenue_surprise_pct=rev_surp_pct,
            operating_profit_surprise_inr_crore=op_surp_crore,
            operating_profit_surprise_pct=op_surp_pct,
            operating_margin_surprise_pp=margin_surp_pp,
            operating_kpi_surprise_pp=kpi_surp_pp,
            fuel_hedge_pct=float(fuel_hedge) if fuel_hedge is not None else None,
            fx_hedge_pct=float(fx_hedge) if fx_hedge is not None else None,
            fx_debt_share_pct=float(fx_debt_share) if fx_debt_share is not None else None,
            commodity_revenue_share_pct=float(comm_rev_share) if comm_rev_share is not None else None,
            ownership_period_end=own_period_end,
            promoter_stake_pct=promoter_pct,
            institutional_stake_pct=inst_pct,
            pledged_promoter_pct=pledge_pct,
            institutional_change_pp=inst_change_pp,
            filing_count_window=filing_cnt,
            news_count_window=news_cnt,
            correction_count_window=corr_cnt,
            hours_since_last_event=last_age_h,
            has_quarantined_evidence=has_q,
            provenance={k: prov_map[k] for k in sorted(prov_map)},
            gaps=tuple(dict.fromkeys(row_gaps)),
        ))

    ordered_quarantined = tuple(sorted(
        quarantined,
        key=lambda q: (q.domain, q.subject, q.source_id, q.event_id, q.origin_id, q.revision or 0, q.observation_date, q.reason),
    ))
    return FundamentalEventFeatures(
        cutoff=cutoff,
        event_window_hours=event_window_hours,
        source_id=manifest.source_id,
        batch_id=manifest.batch_id,
        calendar_version=manifest.calendar_version,
        universe=manifest.universe,
        snapshot_hash=screen.snapshot_hash,
        macro=tuple(macro_features),
        participants=tuple(participant_features),
        rows=tuple(security_rows),
        quarantined=ordered_quarantined,
    )
