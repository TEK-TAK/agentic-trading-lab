"""Versioned handoffs for supervised fictional research, separate from D1 trades."""

from dataclasses import asdict
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_serializer, model_validator,
)

from .market import MarketScreen, Review, market_digest
from .retrieval import session_cutoff_ist

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Text = Annotated[str, Field(pattern=r"\S")]
Instant = Annotated[AwareDatetime, AfterValidator(lambda value: value.astimezone(UTC))]
Probability = Annotated[Decimal, Field(ge=0, le=1)]
Coverage = Literal["complete", "partial", "missing"]
Role = Literal[
    "company_ownership", "sector_peers", "macro_events", "technical_liquidity",
    "memory_cases", "exposure_analysis", "governance_review", "supply_chain",
    "forecast_strategy", "critic",
]


class _Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, allow_inf_nan=False)


class _Contract(_Record):
    version: Literal["r2p.v1"]

    def digest(self) -> str:
        return market_digest(self.model_dump(mode="json"))


class SourceRequirement(_Record):
    source_id: Identifier
    adapter_version: Identifier
    data_class: Literal["fictional"]
    purpose: Identifier
    destination: Identifier
    securities: tuple[Identifier, ...] = Field(min_length=1)
    required: bool


# Versioned, server-owned declarations. A caller can select a scenario, not its vetoes.
SCENARIOS = {
    "fuel-cost-v1": (
        SourceRequirement(source_id="fuel", adapter_version="v1", data_class="fictional",
                          purpose="paper", destination="local", securities=("B",), required=True),
        SourceRequirement(source_id="currency", adapter_version="v1", data_class="fictional",
                          purpose="paper", destination="local", securities=("B",), required=False),
    ),
}


class ReadinessCheck(_Record):
    requirement: SourceRequirement
    evaluated_at: Instant
    observed_at: Instant | None = None
    source_ref: Digest | None = None
    configured: bool | None = None
    authentication: Literal["unknown", "not_required", "authenticated", "failed"] = "unknown"
    permission: Literal["unknown", "permitted", "denied"] = "unknown"
    last_valid_receipt_at: Instant | None = None
    expected_cadence_seconds: int | None = Field(default=None, gt=0)
    max_age_seconds: int | None = Field(default=None, gt=0)
    coverage: Coverage = "missing"
    failure_category: Identifier | None = None


class ResearchRunRequest(_Contract):
    """Only this record is supplied by the caller starting an investigation."""

    run_id: Identifier
    experiment_id: Identifier
    book_id: Identifier
    market: Literal["BOTH", "NSE", "BSE"]
    session: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    horizon: Literal["next_session"]
    batch_id: Identifier
    policy_version: Identifier
    scenario: Identifier | None = None

    @field_validator("scenario")
    @classmethod
    def known_scenario(cls, value: str | None) -> str | None:
        if value is not None and value not in SCENARIOS:
            raise ValueError("Unknown research scenario.")
        return value

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.scenario is None:
            data.pop("scenario", None)
        return data

    @field_validator("session")
    @classmethod
    def valid_session(cls, value: str) -> str:
        date.fromisoformat(value)
        return value

    @property
    def cutoff(self) -> datetime:
        return session_cutoff_ist(self.session, "09:00")


class FamilyCoverage(_Record):
    market: Coverage
    company: Coverage
    participants: Coverage
    macro: Coverage


class ConstituentRevision(_Record):
    source_id: Identifier
    batch_id: Identifier
    authorization_id: Identifier | None
    revision_digest: Digest


class MarketManifest(_Contract):
    batch_id: Identifier
    source_id: Identifier
    data_class: Literal["fictional", "historical"]
    content_hash: Digest
    calendar_version: Identifier
    retrieved_at: Instant
    permitted_uses: tuple[Identifier, ...] = Field(min_length=1)
    permitted_destinations: tuple[Identifier, ...] | None = Field(default=None, exclude_if=lambda v: v is None)
    constituent_revisions: tuple[ConstituentRevision, ...] = Field(default=(), exclude_if=lambda v: not v)
    expires_at: Instant | None
    retention_scope: Text
    backup_scope: Text
    universe: Text
    coverage: FamilyCoverage
    exceptions: tuple[Text, ...] = ()
    authorization_id: Identifier | None = None
    batch_digest: Digest | None = None
    readiness: tuple[ReadinessCheck, ...] = ()

    @model_validator(mode="after")
    def validate_authorization(self) -> Self:
        if (self.data_class == "historical") != (self.authorization_id is not None):
            raise ValueError("Historical manifests require authorization_id; fictional manifests must omit it.")
        if self.constituent_revisions and self.permitted_destinations is None:
            raise ValueError("Combined snapshots require explicit destinations.")
        if any((self.data_class == "historical") != (r.authorization_id is not None)
               for r in self.constituent_revisions):
            raise ValueError("Constituent authorizations must match the manifest data class.")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.authorization_id is None:
            data.pop("authorization_id", None)
        if self.batch_digest is None:
            data.pop("batch_digest", None)
        if not self.readiness:
            data.pop("readiness", None)
        return data


class FrozenRun(_Contract):
    request: ResearchRunRequest
    manifest: MarketManifest
    graph_version: Identifier
    model_version: Identifier
    snapshot_hash: Digest
    screen_id: Digest
    next_session: date

    @classmethod
    def from_screen(
        cls, request: ResearchRunRequest, manifest: MarketManifest, screen: MarketScreen, graph_version: str,
    ) -> Self:
        if (
            screen.market != request.market
            or screen.cutoff != request.cutoff
            or screen.policy.version != request.policy_version
        ):
            raise ValueError("The unranked screen does not match the requested scope or policy.")
        return cls(
            version=request.version, request=request, manifest=manifest, graph_version=graph_version,
            model_version=screen.model, snapshot_hash=screen.snapshot_hash,
            screen_id=screen.decision_id, next_session=screen.next_session,
        )

    @model_validator(mode="after")
    def validate_scope(self) -> Self:
        if self.request.batch_id != self.manifest.batch_id:
            raise ValueError("The frozen manifest must identify the requested batch.")
        if self.next_session <= self.request.cutoff.date():
            raise ValueError("The next session must follow the decision session.")
        return self


class EvidenceRef(_Record):
    ref: Identifier
    revision_id: Identifier
    source_hash: Digest
    kind: Literal["passage", "observation", "settled_case"]
    published_at: Instant
    received_at: Instant
    available_from: Instant
    requires_settlement: bool = False
    settled_at: Instant | None = None

    @model_validator(mode="after")
    def known_before_use(self) -> Self:
        if (self.kind == "settled_case" or self.requires_settlement) and self.settled_at is None:
            raise ValueError("This evidence needs a confirmed settlement time.")
        if self.available_from < max(self.published_at, self.received_at):
            raise ValueError("Availability cannot precede publication or receipt.")
        return self


class Observation(_Record):
    name: Identifier
    value: Decimal
    unit: Text
    citation: Identifier


class ModelAudit(_Record):
    reader_mode: Literal["mock", "live_llm"]
    route_class: Literal["in_process", "direct_api", "litellm", "omniroute"]
    model_id: Identifier
    prompt_version: Identifier
    temperature: Decimal = Field(ge=0, le=2)
    latency_ms: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    tier: Literal["fast", "deep"] | None = Field(default=None, exclude_if=lambda value: value is None)
    requested_model: Text | None = Field(default=None, exclude_if=lambda value: value is None)
    identity_status: Literal["unverified"] | None = Field(default=None, exclude_if=lambda value: value is None)
    usage_reported: bool | None = Field(default=None, exclude_if=lambda value: value is None)


class ResearchPacket(_Contract):
    run: FrozenRun
    role: Role
    subject: Identifier
    attempt: int = Field(ge=1, le=2)
    status: Literal["complete", "blocked"]
    evidence: tuple[EvidenceRef, ...]
    observations: tuple[Observation, ...] = ()
    hypotheses: tuple[Text, ...] = ()
    objections: tuple[Text, ...] = ()
    unknowns: tuple[Text, ...] = ()
    blocked_reason: Text | None = None
    model_audit: ModelAudit | None = None

    @model_validator(mode="after")
    def validate_sources(self) -> Self:
        if (self.status == "blocked") != (self.blocked_reason is not None):
            raise ValueError("Only a blocked packet must carry a reason.")
        if (
            self.model_audit is not None
            and self.model_audit.reader_mode == "live_llm"
            and self.model_audit.route_class != "in_process"
            and "external_model" not in self.run.manifest.permitted_uses
        ):
            raise ValueError("External model packets require external_model permission on the frozen manifest.")
        cutoff = self.run.request.cutoff
        refs: set[str] = set()
        for item in self.evidence:
            if item.available_from >= cutoff or (item.settled_at is not None and item.settled_at >= cutoff):
                raise ValueError(f"Evidence {item.ref} was not available strictly before the cutoff.")
            if item.ref in refs:
                raise ValueError(f"Ambiguous evidence reference: {item.ref}.")
            refs.add(item.ref)
        if any(item.citation not in refs for item in self.observations):
            raise ValueError("Each observation needs a citation in this packet.")
        return self

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.model_audit is None:
            data.pop("model_audit", None)
        return data


class ControlState(_Contract):
    request: ResearchRunRequest
    generation: int = Field(ge=0)
    state: Literal["running", "pause_requested", "paused", "cancelled"]
    updated_at: Instant


class RunCheckpoint(_Contract):
    run: ResearchRunRequest | FrozenRun
    generation: int = Field(ge=0)
    stage: Literal[
        "requested", "screened", "researching", "challenged", "planned", "blocked", "observed", "evaluated",
    ]
    recorded_at: Instant
    deadline: Instant
    rechecks: int = Field(ge=0, le=1)
    packet_ids: tuple[Digest, ...] = ()
    decision_id: Digest | None = None
    blocked_reason: Text | None = None

    @model_validator(mode="after")
    def validate_stage(self) -> Self:
        if self.stage == "requested":
            if not isinstance(self.run, ResearchRunRequest) or self.packet_ids or self.rechecks:
                raise ValueError("A new request precedes screening and research.")
        elif not isinstance(self.run, FrozenRun):
            raise ValueError("This checkpoint requires a frozen screen.")
        elif self.decision_id is not None and self.decision_id != self.run.screen_id:
            raise ValueError("The decision belongs to a different screen.")
        if self.stage in ("planned", "blocked", "observed", "evaluated"):
            if (self.decision_id is None) == (self.blocked_reason is None):
                raise ValueError("Keep exactly one decision or blocked reason through evaluation.")
            if self.stage == "planned" and (not self.packet_ids or not self.decision_id):
                raise ValueError("A plan requires a decision and its frozen research.")
            if self.stage == "blocked" and not self.blocked_reason:
                raise ValueError("A blocked checkpoint needs a reason.")
        elif self.decision_id is not None or self.blocked_reason is not None:
            raise ValueError("A verdict cannot precede the plan or block stage.")
        return self


class ForecastScore(_Contract):
    run: FrozenRun
    decision_id: Digest
    review_id: Digest
    as_of: Instant
    scored: int = Field(ge=0)
    baseline_brier: Probability | None
    recent_brier: Probability | None
    observed_rise_rate: Probability | None

    @classmethod
    def from_review(cls, run: FrozenRun, review: Review) -> Self:
        """Bind an existing scanner review without introducing any trading cash flow."""
        return cls(
            version=run.version, run=run, decision_id=review.decision_id,
            review_id=market_digest(asdict(review)), as_of=review.as_of, scored=review.scored,
            baseline_brier=review.baseline_brier, recent_brier=review.recent_brier,
            observed_rise_rate=review.observed_rise_rate,
        )

    @model_validator(mode="after")
    def validate_outcomes(self) -> Self:
        if self.decision_id != self.run.screen_id:
            raise ValueError("The review belongs to a different screen.")
        metrics = (self.baseline_brier, self.recent_brier, self.observed_rise_rate)
        if any((value is not None) != (self.scored > 0) for value in metrics):
            raise ValueError("Only matched outcomes have scores; missing outcomes are not zero.")
        reveal = session_cutoff_ist(self.run.next_session.isoformat(), "09:16")
        if self.as_of < self.run.request.cutoff or (self.scored and self.as_of < reveal):
            raise ValueError("A next-session score cannot precede its opening reveal.")
        return self


class PendingExport(_Contract):
    book_step: int = Field(ge=0)
    score: ForecastScore

    @model_validator(mode="after")
    def scored_review(self) -> Self:
        if not self.score.scored:
            raise ValueError("An unscored review is not ready for export.")
        return self

    @property
    def export_id(self) -> str:
        request = self.score.run.request
        key = (self.version, request.experiment_id, request.book_id, self.score.decision_id, self.score.review_id)
        return market_digest(key)
