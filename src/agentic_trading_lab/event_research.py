"""Derive fictional research inputs from the selected journal revisions."""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
import functools
from typing import Literal, Self

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, model_validator

from .advisory_findings import (
    AdvisoryAssessment,
    append_advisory_assessment_in,
    build_advisory_assessment,
    build_disclosure_assessment,
    build_neutral_advisory_assessment,
    read_advisory_assessments,
)
from .event_journal import JournalWindow, MarketEvent, ReplayScope, append_event, read_window
from .event_queue import EventQueue, JournalOnly, Work, WorkSpec
from .event_scenarios import CONNECTED_CUTOFFS, EVENT_SCENARIOS, OIL_SCENARIO_ID, EventScenarioSpec
from .evidence_records import Economic, EvidenceWindow, FictionalEvidence, Filing
from .exposure_graph import EventShock, ExposureReport, HeldPosition, RelationshipPack, explain_event_exposure
from .fundamental_features import FundamentalMacroPack
from .llm_reader import LiveLLMReader
from .market import Fact, market_digest, market_json
from .market_records import research_fixture_dir
from .market_snapshot import FictionalMarket, MarketSnapshot, MarketSnapshotPort, read_snapshot
from .readiness import scenario_checks
from .research_context import SUPPLEMENTAL_BRANCHES, freeze_research
from .research_contracts import Digest, Identifier, Instant, ResearchRunRequest, Text, _Contract, _Record
from .research_pool import RESEARCH_WORKERS, Database, ResearchBusy, transaction
from .research_runs import ResearchLog, book_policy, lock_run, read_control, require_running
from .research_worklist import WorklistConfig, attach_selective_plan
from .retrieval import session_cutoff_ist
from .simulator import IdempotencyConflictError, ValidationError
from .specialists import MockReader, ReaderPort, join_research
from .supervised_research import ResearchStep, supervise

ConnectedStage = Literal["reserved", "journal_published", "plan_frozen", "published", "blocked"]
CONNECTED_WORK_RULE_VERSION = "connected-event-research.v1"


@dataclass(frozen=True)
class OilComparison:
    snapshot_id: str
    reference: MarketEvent
    observation: MarketEvent
    change_pct: Decimal
    shock: EventShock | None


@dataclass(frozen=True)
class FilingObservation:
    snapshot_id: str
    observation: MarketEvent
    fact: Fact
    reference: None = None
    change_pct: None = None
    shock: None = None


def derive_event(window: JournalWindow, scenario_id: str) -> OilComparison | FilingObservation:
    spec = EVENT_SCENARIOS.get(scenario_id)
    if spec is None or spec.reference is not None:
        return derive_oil_shock(window, scenario_id)
    first = spec.releases[0]
    selected = [row for group in window.evidence.reports for row in group
                if row.source_id == first.delivery.source_id and row.event_id == first.delivery.event_id]
    if window.quarantined or len(selected) != 1 or not isinstance(selected[0].data, Filing):
        raise ValidationError("Missing or disputed filing.")
    row = selected[0]
    event = next((item for item in window.history if item.payload == row), None)
    if (event is None or event.subject != first.subject or row.available_from >= window.cutoff
            or row.revision > len(spec.releases)
            or event.content_hash != spec.releases[row.revision - 1].content_hash):
        raise ValidationError("Invalid disclosure revision.")
    fact, = EvidenceWindow(window.cutoff, ((row,),), (), ()).publications
    return FilingObservation(window.snapshot_id, event, fact)


def _oil_point(window: JournalWindow, expected: MarketEvent) -> tuple[MarketEvent, Decimal]:
    source = expected.delivery.source_id
    key = expected.delivery.event_id
    # History alone includes superseded and disputed revisions.
    selected = [
        row for group in window.evidence.reports for row in group
        if row.source_id == source and row.event_id == key
    ]
    if len(selected) != 1:
        raise ValidationError(f"Missing or disputed oil observation: {key}.")
    row = selected[0]
    event = next((item for item in window.history if item.payload == row), None)
    if (event is None or event.subject != expected.subject or row.available_from >= window.cutoff
            or not isinstance(row.data, Economic) or row.data.value is None):
        raise ValidationError(f"Invalid oil observation: {key}.")
    return event, row.data.value


def derive_oil_shock(window: JournalWindow, scenario_id: str = OIL_SCENARIO_ID) -> OilComparison:
    """Compare the current release to the registered base, never to the prior revision."""
    spec = EVENT_SCENARIOS.get(scenario_id)
    if spec is None or spec.reference is None:
        raise ValidationError(f"Unknown connected event scenario: {scenario_id}.")
    reference, base = _oil_point(window, spec.reference)
    observation, current = _oil_point(window, spec.releases[0])
    if (base <= 0 or reference.content_hash != spec.reference.content_hash
            or reference.observed_at >= observation.observed_at
            or reference.delivery.available_from >= observation.delivery.available_from):
        raise ValidationError("Expected the earlier registered oil reference.")
    change = (current - base) * 100 / base
    shock = None
    if change:
        shock = EventShock.from_market_event(
            observation, direction="up" if change > 0 else "down", magnitude_pct=float(abs(change)),
        )
    return OilComparison(window.snapshot_id, reference, observation, change, shock)


class EventResearchRequest(_Contract):
    """Scoped connected event-research request bound to a registered fictional scenario window."""

    request: ResearchRunRequest
    event_scenario_id: Identifier
    window: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_connected_request(self) -> Self:
        if self.event_scenario_id not in EVENT_SCENARIOS:
            raise ValueError("Unknown connected event scenario.")
        spec = EVENT_SCENARIOS[self.event_scenario_id]
        if self.window >= len(spec.cutoffs):
            raise ValueError("Window outside registered scenario cutoffs.")
        if self.request.session != spec.session:
            raise ValueError("Request session does not match scenario session.")
        try:
            book_policy(self.request.policy_version)
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        try:
            source = FictionalMarket(self.request.session).source
        except ValidationError as exc:
            raise ValueError("Connected event research requires the eligible fictional market batch.") from exc
        if (
            source.data_class != "fictional"
            or source.authorization_id is not None
            or self.request.batch_id != source.batch_id
        ):
            raise ValueError("Connected event research requires the eligible fictional market batch.")
        return self

    @property
    def scenario_spec(self) -> EventScenarioSpec:
        return EVENT_SCENARIOS[self.event_scenario_id]

    @property
    def cutoff(self) -> datetime:
        return session_cutoff_ist(self.request.session, self.scenario_spec.cutoffs[self.window])

    def link_digest(self) -> str:
        return market_digest((
            "event-research.link.v1",
            self.version,
            self.request.model_dump(mode="json"),
            self.event_scenario_id,
        ))

    def window_digest(self) -> str:
        return market_digest((
            "event-research.window.v1",
            self.link_digest(),
            self.window,
            self.cutoff,
        ))

    def digest(self) -> str:
        return self.window_digest()

    @property
    def replay_scope(self) -> ReplayScope:
        return ReplayScope(
            experiment_id=self.request.experiment_id,
            book_id=self.request.book_id,
            replay_id=f"er-{self.link_digest()[:24]}",
            calendar_version=self.scenario_spec.calendar_version,
        )


@dataclass(frozen=True)
class ConnectedWindowRecord:
    request: EventResearchRequest
    completed: bool = False


def check_connected_window(
    prior_windows: Sequence[ConnectedWindowRecord],
    incoming: EventResearchRequest,
    *,
    bound_link_digest: str | None = None,
) -> Literal["admit", "retry"]:
    incoming_link = incoming.link_digest()
    if bound_link_digest is not None and incoming_link != bound_link_digest:
        raise IdempotencyConflictError("Conflicting connected research scope or scenario.")
    for idx, item in enumerate(prior_windows):
        if item.request.link_digest() != incoming_link:
            raise IdempotencyConflictError("Conflicting connected research scope or scenario.")
        if idx != item.request.window:
            raise IdempotencyConflictError("Inconsistent connected research window sequence.")
    if incoming.window < len(prior_windows):
        if prior_windows[incoming.window].request.digest() != incoming.digest():
            raise IdempotencyConflictError("Window already bound to different inputs.")
        return "retry"
    if incoming.window > len(prior_windows):
        raise IdempotencyConflictError("Cannot skip an earlier connected research window.")
    if incoming.window > 0 and not prior_windows[incoming.window - 1].completed:
        raise IdempotencyConflictError("Complete the preceding connected research window first.")
    return "admit"


def validate_connected_sequence(
    existing_by_run: Mapping[str, Sequence[ConnectedWindowRecord]],
    incoming: EventResearchRequest,
) -> Literal["admit", "retry"]:
    prior = existing_by_run.get(incoming.request.run_id, ())
    return check_connected_window(prior, incoming)


class ConnectedRunLink(_Record):
    version: Literal["connected-run-link.v1"] = "connected-run-link.v1"
    data_class: Literal["fictional"] = "fictional"
    experiment_id: Identifier
    book_id: Identifier
    run_id: Identifier
    event_scenario_id: Identifier
    link_digest: Digest
    request_hash: Digest
    replay_id: Identifier
    calendar_version: Identifier

    @classmethod
    def from_request(cls, request: EventResearchRequest) -> Self:
        scope = request.replay_scope
        return cls(
            experiment_id=request.request.experiment_id,
            book_id=request.request.book_id,
            run_id=request.request.run_id,
            event_scenario_id=request.event_scenario_id,
            link_digest=request.link_digest(),
            request_hash=request.request.digest(),
            replay_id=scope.replay_id,
            calendar_version=scope.calendar_version,
        )


class ConnectedStageReceipt(_Record):
    version: Literal["connected-stage-receipt.v1"] = "connected-stage-receipt.v1"
    data_class: Literal["fictional"] = "fictional"
    receipt_id: Digest
    experiment_id: Identifier
    book_id: Identifier
    run_id: Identifier
    event_scenario_id: Identifier
    window: int = Field(ge=0, lt=3)
    stage: ConnectedStage
    window_digest: Digest
    cutoff: Instant
    generation: int = Field(ge=0)
    event_id: Digest | None = None
    event_revision: int | None = Field(default=None, ge=1)
    work_id: Digest | None = None
    journal_snapshot_id: Digest | None = None
    snapshot_hash: Digest | None = None
    assessment_id: Digest | None = None
    blocked_reason: Text | None = None

    @model_validator(mode="after")
    def validate_stage_fields(self) -> Self:
        if (self.stage == "published") != (self.assessment_id is not None):
            raise ValueError("Only a published stage receipt may carry an assessment_id.")
        if (self.stage == "blocked") != (self.blocked_reason is not None):
            raise ValueError("Only a blocked stage receipt may carry a blocked_reason.")
        if self.stage in ("journal_published", "published") and (
            self.event_id is None
            or self.event_revision is None
            or self.work_id is None
            or self.journal_snapshot_id is None
        ):
            raise ValueError("Journal-published and published receipts require event, work and journal snapshot IDs.")
        if self.stage in ("plan_frozen", "published") and self.snapshot_hash is None:
            raise ValueError("Plan-frozen and published receipts require snapshot_hash.")
        return self

    @classmethod
    def build(
        cls,
        req: EventResearchRequest,
        *,
        stage: ConnectedStage,
        generation: int,
        event_id: str | None = None,
        event_revision: int | None = None,
        work_id: str | None = None,
        journal_snapshot_id: str | None = None,
        snapshot_hash: str | None = None,
        assessment_id: str | None = None,
        blocked_reason: str | None = None,
    ) -> Self:
        receipt_id = market_digest((
            "connected-stage-receipt.id.v1",
            req.link_digest(),
            req.window,
            stage,
            req.digest(),
            generation,
            event_id,
            event_revision,
            work_id,
            journal_snapshot_id,
            snapshot_hash,
            assessment_id,
            blocked_reason,
        ))
        return cls(
            receipt_id=receipt_id,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            run_id=req.request.run_id,
            event_scenario_id=req.event_scenario_id,
            window=req.window,
            stage=stage,
            window_digest=req.window_digest(),
            cutoff=req.cutoff,
            generation=generation,
            event_id=event_id,
            event_revision=event_revision,
            work_id=work_id,
            journal_snapshot_id=journal_snapshot_id,
            snapshot_hash=snapshot_hash,
            assessment_id=assessment_id,
            blocked_reason=blocked_reason,
        )


def read_connected_receipts_in(
    conn: psycopg.Connection,
    *,
    experiment_id: str,
    book_id: str,
    run_id: str,
) -> tuple[ConnectedRunLink | None, tuple[ConnectedStageReceipt, ...]]:
    link_row = conn.execute(
        """
        SELECT link_digest, link
        FROM research_v1.connected_run_links
        WHERE experiment_id = %s AND book_id = %s AND run_id = %s
        """,
        (experiment_id, book_id, run_id),
    ).fetchone()
    if link_row is None:
        return None, ()
    link = ConnectedRunLink.model_validate_json(market_json(link_row[1]))
    if (
        link.experiment_id != experiment_id
        or link.book_id != book_id
        or link.run_id != run_id
        or link.link_digest != link_row[0]
    ):
        raise IdempotencyConflictError("Stored connected run link differs from its scoped identity.")

    rows = conn.execute(
        """
        SELECT receipt_id, window_no, stage, receipt
        FROM research_v1.connected_stage_receipts
        WHERE experiment_id = %s AND book_id = %s AND run_id = %s
        ORDER BY window_no ASC, recorded_at ASC, receipt_id ASC
        """,
        (experiment_id, book_id, run_id),
    ).fetchall()
    receipts: list[ConnectedStageReceipt] = []
    for receipt_id, window_no, stage, payload in rows:
        item = ConnectedStageReceipt.model_validate_json(market_json(payload))
        if (
            item.receipt_id != receipt_id
            or item.experiment_id != experiment_id
            or item.book_id != book_id
            or item.run_id != run_id
            or item.window != window_no
            or item.stage != stage
            or item.event_scenario_id != link.event_scenario_id
        ):
            raise IdempotencyConflictError("Stored connected stage receipt differs from its scoped identity.")
        receipts.append(item)
    return link, tuple(receipts)


def read_connected_receipts(
    reader_dsn: Database,
    *,
    experiment_id: str,
    book_id: str,
    run_id: str,
) -> tuple[ConnectedRunLink | None, tuple[ConnectedStageReceipt, ...]]:
    with transaction(reader_dsn, read_only=True) as conn:
        return read_connected_receipts_in(
            conn,
            experiment_id=experiment_id,
            book_id=book_id,
            run_id=run_id,
        )


def append_stage_receipt_in(
    conn: psycopg.Connection,
    receipt: ConnectedStageReceipt,
) -> tuple[ConnectedStageReceipt, Literal["inserted", "duplicate"]]:
    verified = ConnectedStageReceipt.model_validate_json(receipt.model_dump_json())
    lock_run(conn, verified.run_id)
    link_row = conn.execute(
        """
        SELECT event_scenario_id
        FROM research_v1.connected_run_links
        WHERE experiment_id = %s AND book_id = %s AND run_id = %s
        """,
        (verified.experiment_id, verified.book_id, verified.run_id),
    ).fetchone()
    if link_row is None or link_row[0] != verified.event_scenario_id:
        raise IdempotencyConflictError("Unknown or mismatched connected run link for stage receipt.")

    existing = conn.execute(
        """
        SELECT receipt
        FROM research_v1.connected_stage_receipts
        WHERE experiment_id = %s AND book_id = %s AND run_id = %s
          AND window_no = %s AND stage = %s
        """,
        (
            verified.experiment_id,
            verified.book_id,
            verified.run_id,
            verified.window,
            verified.stage,
        ),
    ).fetchone()
    if existing is not None:
        saved = ConnectedStageReceipt.model_validate_json(market_json(existing[0]))
        if saved != verified:
            raise IdempotencyConflictError("Conflicting connected stage receipt.")
        return saved, "duplicate"

    opposite = "blocked" if verified.stage == "published" else "published" if verified.stage == "blocked" else None
    if opposite is not None:
        terminal_conflict = conn.execute(
            """
            SELECT 1
            FROM research_v1.connected_stage_receipts
            WHERE experiment_id = %s AND book_id = %s AND run_id = %s
              AND window_no = %s AND stage = %s
            """,
            (
                verified.experiment_id,
                verified.book_id,
                verified.run_id,
                verified.window,
                opposite,
            ),
        ).fetchone()
        if terminal_conflict is not None:
            raise IdempotencyConflictError("Conflicting connected stage receipt.")

    by_id = conn.execute(
        "SELECT receipt FROM research_v1.connected_stage_receipts WHERE receipt_id = %s",
        (verified.receipt_id,),
    ).fetchone()
    if by_id is not None:
        saved_by_id = ConnectedStageReceipt.model_validate_json(market_json(by_id[0]))
        if saved_by_id != verified:
            raise IdempotencyConflictError("Conflicting connected stage receipt.")
        return saved_by_id, "duplicate"

    try:
        conn.execute(
            """
            INSERT INTO research_v1.connected_stage_receipts (
                receipt_id, experiment_id, book_id, run_id, event_scenario_id,
                window_no, stage, window_digest, cutoff, generation,
                event_id, event_revision, work_id, journal_snapshot_id,
                snapshot_hash, assessment_id, receipt
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                verified.receipt_id,
                verified.experiment_id,
                verified.book_id,
                verified.run_id,
                verified.event_scenario_id,
                verified.window,
                verified.stage,
                verified.window_digest,
                verified.cutoff.astimezone(UTC),
                verified.generation,
                verified.event_id,
                verified.event_revision,
                verified.work_id,
                verified.journal_snapshot_id,
                verified.snapshot_hash,
                verified.assessment_id,
                Jsonb(verified.model_dump(mode="json")),
            ),
        )
    except psycopg.errors.UniqueViolation as exc:
        raise IdempotencyConflictError("Conflicting connected stage receipt.") from exc
    return verified, "inserted"


def append_stage_receipt(
    dsn: Database,
    receipt: ConnectedStageReceipt,
) -> tuple[ConnectedStageReceipt, Literal["inserted", "duplicate"]]:
    with transaction(dsn) as conn:
        return append_stage_receipt_in(conn, receipt)


def register_connected_run_in(
    conn: psycopg.Connection,
    req: EventResearchRequest,
    *,
    port: MarketSnapshotPort | None = None,
) -> tuple[ConnectedRunLink, ConnectedStageReceipt, Literal["admitted", "retry"]]:
    lock_run(conn, req.request.run_id)
    row = conn.execute(
        "SELECT link FROM research_v1.connected_run_links WHERE run_id = %s",
        (req.request.run_id,),
    ).fetchone()
    if row is None:
        if conn.execute(
            "SELECT 1 FROM research_v1.runs WHERE run_id = %s",
            (req.request.run_id,),
        ).fetchone() is not None:
            raise IdempotencyConflictError("Run ID is already bound to an ordinary research run.")
        if req.window != 0:
            raise IdempotencyConflictError("Connected event research must start at window 0.")
        log = ResearchLog("in-transaction", req.request, purpose="research_only")
        source = port if port is not None else FictionalMarket(req.request.session)
        log.reserve_in(conn, port=source, connected=True)
        link = ConnectedRunLink.from_request(req)
        try:
            conn.execute(
                """
                INSERT INTO research_v1.connected_run_links (
                    experiment_id, book_id, run_id, event_scenario_id,
                    link_digest, request_hash, replay_id, calendar_version, link
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    link.experiment_id,
                    link.book_id,
                    link.run_id,
                    link.event_scenario_id,
                    link.link_digest,
                    link.request_hash,
                    link.replay_id,
                    link.calendar_version,
                    Jsonb(link.model_dump(mode="json")),
                ),
            )
        except psycopg.errors.UniqueViolation as exc:
            raise IdempotencyConflictError("Conflicting connected research scope or scenario.") from exc
        reserved = ConnectedStageReceipt.build(req, stage="reserved", generation=0)
        saved_reserved, _ = append_stage_receipt_in(conn, reserved)
        return link, saved_reserved, "admitted"

    saved_link = ConnectedRunLink.model_validate_json(market_json(row[0]))
    if saved_link != ConnectedRunLink.from_request(req):
        raise IdempotencyConflictError("Conflicting connected research scope or scenario.")

    _, receipts = read_connected_receipts_in(
        conn,
        experiment_id=saved_link.experiment_id,
        book_id=saved_link.book_id,
        run_id=saved_link.run_id,
    )
    reserved_by_window: dict[int, ConnectedStageReceipt] = {}
    stages_by_window: dict[int, set[ConnectedStage]] = {}
    for item in receipts:
        stages_by_window.setdefault(item.window, set()).add(item.stage)
        if item.stage == "reserved":
            reserved_by_window[item.window] = item

    if set(stages_by_window) != set(reserved_by_window):
        raise IdempotencyConflictError("Inconsistent connected research window sequence.")

    prior_windows: list[ConnectedWindowRecord] = []
    for win_no in sorted(reserved_by_window):
        res_item = reserved_by_window[win_no]
        win_req = EventResearchRequest(
            version=req.version,
            request=req.request,
            event_scenario_id=saved_link.event_scenario_id,
            window=win_no,
        )
        if res_item.window_digest != win_req.window_digest() or res_item.cutoff != win_req.cutoff:
            raise IdempotencyConflictError("Window already bound to different inputs.")
        win_stages = stages_by_window[win_no]
        completed = "published" in win_stages and "blocked" not in win_stages
        prior_windows.append(ConnectedWindowRecord(request=win_req, completed=completed))

    decision = check_connected_window(
        prior_windows,
        req,
        bound_link_digest=saved_link.link_digest,
    )
    if decision == "retry":
        return saved_link, reserved_by_window[req.window], "retry"

    current_gen = require_running(conn, req.request, None)
    reserved = ConnectedStageReceipt.build(req, stage="reserved", generation=current_gen)
    saved_reserved, _ = append_stage_receipt_in(conn, reserved)
    return saved_link, saved_reserved, "admitted"


def register_connected_run(
    dsn: Database,
    req: EventResearchRequest,
    *,
    port: MarketSnapshotPort | None = None,
) -> tuple[ConnectedRunLink, ConnectedStageReceipt, Literal["admitted", "retry"]]:
    with transaction(dsn) as conn:
        return register_connected_run_in(conn, req, port=port)


class ConnectedQueueReport(_Record):
    version: Literal["connected-queue-report.v1"] = "connected-queue-report.v1"
    scenario_id: Identifier
    window: int = Field(ge=0, lt=3)
    journal_snapshot_id: Digest
    reference_event_id: Digest | None
    reference_hash: Digest | None
    event_id: Digest
    content_hash: Digest
    revision: int = Field(ge=1)
    observed_at: Instant
    published_at: Instant
    received_at: Instant
    available_from: Instant
    change_pct: Decimal | None
    direction: Literal["up", "down", "flat", "disclosure"]


@dataclass(frozen=True)
class ConnectedJournalStageResult:
    link: ConnectedRunLink
    receipt: ConnectedStageReceipt
    status: Literal["published", "reused", "blocked"]
    comparison: OilComparison | FilingObservation | None
    queue_report: ConnectedQueueReport | None


def _read_window_ro(reader_dsn: Database, scope: ReplayScope, cutoff: datetime) -> JournalWindow:
    with transaction(reader_dsn, read_only=True) as conn:
        return read_window(conn, scope, cutoff)


def _filing_advisory(
    req: EventResearchRequest, observation: FilingObservation, snapshot: MarketSnapshot,
    step: ResearchStep, config_version: str, prior: AdvisoryAssessment | None = None,
) -> AdvisoryAssessment:
    event = observation.observation
    fact = observation.fact
    citation = f"{fact.document}-R{fact.revision}"
    security = next((c.security for c in snapshot.research_candidates
                     if c.security.code in event.affected_ids), None)
    if security is None:
        raise ValidationError("Missing disclosure issuer in the frozen snapshot.")
    return build_disclosure_assessment(
        step.context.run, event=event, security=security,
        cutoff=req.cutoff, journal_snapshot_id=observation.snapshot_id,
        event_id=event.event_id(req.replay_scope), citation=citation, config_version=config_version, prior=prior,
    )


def _iter_leaf_exceptions(exc: BaseException) -> tuple[BaseException, ...]:
    if isinstance(exc, BaseExceptionGroup):
        leaves: list[BaseException] = []
        for item in exc.exceptions:
            leaves.extend(_iter_leaf_exceptions(item))
        return tuple(leaves)
    return (exc,)


async def process_connected_journal_window(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    port: MarketSnapshotPort | None = None,
    expected_generation: int | None = None,
    before_stage_commit: Callable[[], None] | None = None,
    on_analyze: Callable[[Work], None] | None = None,
) -> ConnectedJournalStageResult:
    existing_jp: ConnectedStageReceipt | None = None
    with transaction(checkpoint_dsn) as conn:
        link, _, _ = register_connected_run_in(conn, req, port=port)
        _, receipts = read_connected_receipts_in(
            conn,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            run_id=req.request.run_id,
        )
        existing_blocked = next(
            (item for item in receipts if item.window == req.window and item.stage == "blocked"),
            None,
        )
        if existing_blocked is not None:
            return ConnectedJournalStageResult(
                link=link,
                receipt=existing_blocked,
                status="blocked",
                comparison=None,
                queue_report=None,
            )
        existing_jp = next(
            (item for item in receipts if item.window == req.window and item.stage == "journal_published"),
            None,
        )
        if existing_jp is None:
            require_running(conn, req.request, expected_generation)

    if existing_jp is not None:
        if existing_jp.work_id is None:
            raise IdempotencyConflictError("Connected journal receipt is missing work_id.")
        window = _read_window_ro(reader_dsn, req.replay_scope, req.cutoff)
        if window.snapshot_id != existing_jp.journal_snapshot_id or window.quarantined:
            raise IdempotencyConflictError("Connected journal window changed after publication.")
        try:
            comp = derive_event(window, req.event_scenario_id)
        except ValidationError as exc:
            raise IdempotencyConflictError("Connected journal window changed after publication.") from exc
        prog = EventQueue(reader_dsn, req.replay_scope).status(existing_jp.work_id)
        if prog is None or prog.state != "published" or prog.report is None:
            raise IdempotencyConflictError("Connected queue work is missing or unpublished.")
        try:
            q_rep = ConnectedQueueReport.model_validate_json(prog.report)
        except ValueError as exc:
            raise IdempotencyConflictError("Queue report does not match journal window.") from exc
        if (
            q_rep.journal_snapshot_id != window.snapshot_id
            or q_rep.event_id != existing_jp.event_id
            or q_rep.revision != existing_jp.event_revision
            or q_rep.change_pct != comp.change_pct
        ):
            raise IdempotencyConflictError("Queue report does not match journal window.")
        return ConnectedJournalStageResult(
            link=link,
            receipt=existing_jp,
            status="reused",
            comparison=comp,
            queue_report=q_rep,
        )

    scope = req.replay_scope
    spec = req.scenario_spec
    queue = EventQueue(ingest_dsn, scope)
    work_spec = WorkSpec(cutoff=req.cutoff, kind="impact", rule_version=CONNECTED_WORK_RULE_VERSION)

    def _record_blocked(reason: str) -> ConnectedJournalStageResult:
        cleaned = reason.strip() or "Blocked connected journal window."
        with transaction(checkpoint_dsn) as conn:
            lock_run(conn, req.request.run_id)
            gen = require_running(conn, req.request, expected_generation)
            blk = ConnectedStageReceipt.build(
                req,
                stage="blocked",
                generation=gen,
                blocked_reason=cleaned,
            )
            saved_blk, _ = append_stage_receipt_in(conn, blk)
        return ConnectedJournalStageResult(
            link=link,
            receipt=saved_blk,
            status="blocked",
            comparison=None,
            queue_report=None,
        )

    with transaction(ingest_dsn) as iconn:
        ref_rcpt = append_event(iconn, scope, spec.reference) if spec.reference is not None else None
        for idx in range(req.window):
            append_event(iconn, scope, spec.releases[idx])
        target_event = spec.releases[req.window]
        job = queue.submit_in(iconn, target_event, work_spec)
        if req.window == 0 and len(spec.releases) > 1:
            early = queue.submit_in(iconn, spec.releases[1], work_spec)
            if not isinstance(early, JournalOnly):
                raise IdempotencyConflictError("Unexpected early connected release eligibility.")
        admitted_window = read_window(iconn, scope, req.cutoff)

    if (ref_rcpt and ref_rcpt.status == "conflict") or admitted_window.quarantined or isinstance(job, JournalOnly):
        return _record_blocked("Disputed, quarantined or unavailable journal evidence.")
    try:
        derive_event(admitted_window, req.event_scenario_id)
    except ValidationError as exc:
        return _record_blocked(str(exc))

    async def _analyze(work: Work) -> str:
        if on_analyze is not None:
            on_analyze(work)
        w = await asyncio.to_thread(_read_window_ro, reader_dsn, scope, req.cutoff)
        if w.quarantined:
            raise ValidationError("Quarantined journal evidence during analysis.")
        comp = derive_event(w, req.event_scenario_id)
        if (
            comp.observation.event_id(scope) != work.event.event_id(scope)
            or comp.observation.content_hash != work.event.content_hash
        ):
            raise IdempotencyConflictError("Eligible observation changed during analysis.")
        direction: Literal["up", "down", "flat", "disclosure"] = (
            "disclosure" if comp.change_pct is None else
            "flat" if comp.change_pct == 0 else ("up" if comp.change_pct > 0 else "down")
        )
        rep = ConnectedQueueReport(
            scenario_id=req.event_scenario_id,
            window=req.window,
            journal_snapshot_id=comp.snapshot_id,
            reference_event_id=comp.reference.event_id(scope) if comp.reference else None,
            reference_hash=comp.reference.content_hash if comp.reference else None,
            event_id=comp.observation.event_id(scope),
            content_hash=comp.observation.content_hash,
            revision=comp.observation.delivery.revision,
            observed_at=comp.observation.observed_at,
            published_at=comp.observation.delivery.published_at,
            received_at=comp.observation.delivery.received_at,
            available_from=comp.observation.delivery.available_from,
            change_pct=comp.change_pct,
            direction=direction,
        )
        return market_json(rep.model_dump(mode="json"))

    if job.state != "published":
        try:
            await queue.consume(_analyze, work_ids=(job.work_id,))
        except ExceptionGroup as exc:
            leaves = _iter_leaf_exceptions(exc)
            val_err = next((item for item in leaves if isinstance(item, ValidationError)), None)
            if val_err is not None:
                return _record_blocked(str(val_err))
            conflict_err = next((item for item in leaves if isinstance(item, IdempotencyConflictError)), None)
            if conflict_err is not None:
                raise IdempotencyConflictError(str(conflict_err)) from exc
            busy_err = next((item for item in leaves if isinstance(item, (ResearchBusy, psycopg.Error))), None)
            if busy_err is not None:
                raise ResearchBusy from exc
            raise

    final_prog = queue.status(job.work_id)
    if final_prog is None:
        raise ResearchBusy("Connected event work was not found after queue processing.")
    if final_prog.state == "failed":
        return _record_blocked(f"Event queue work failed: {final_prog.last_error or 'unknown'}.")
    if final_prog.state != "published" or final_prog.report is None:
        raise ResearchBusy("Connected event work is not yet published.")

    final_window = _read_window_ro(reader_dsn, scope, req.cutoff)
    if final_window.quarantined:
        return _record_blocked("Quarantined journal evidence after queue processing.")
    try:
        comp = derive_event(final_window, req.event_scenario_id)
    except ValidationError as exc:
        return _record_blocked(str(exc))

    try:
        q_rep = ConnectedQueueReport.model_validate_json(final_prog.report)
    except ValueError as exc:
        raise IdempotencyConflictError("Queue report does not match journal window.") from exc
    if (
        q_rep.journal_snapshot_id != final_window.snapshot_id
        or q_rep.event_id != comp.observation.event_id(scope)
        or q_rep.change_pct != comp.change_pct
    ):
        raise IdempotencyConflictError("Queue report does not match journal window.")

    if before_stage_commit is not None:
        before_stage_commit()

    with transaction(checkpoint_dsn) as conn:
        lock_run(conn, req.request.run_id)
        gen = require_running(conn, req.request, expected_generation)
        jp_rcpt = ConnectedStageReceipt.build(
            req,
            stage="journal_published",
            generation=gen,
            event_id=q_rep.event_id,
            event_revision=q_rep.revision,
            work_id=final_prog.work_id,
            journal_snapshot_id=q_rep.journal_snapshot_id,
        )
        saved_jp, ins_state = append_stage_receipt_in(conn, jp_rcpt)

    return ConnectedJournalStageResult(
        link=link,
        receipt=saved_jp,
        status="published" if ins_state == "inserted" else "reused",
        comparison=comp,
        queue_report=q_rep,
    )


def run_connected_journal_window(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    expected_generation: int | None = None,
    before_stage_commit: Callable[[], None] | None = None,
    on_analyze: Callable[[Work], None] | None = None,
) -> ConnectedJournalStageResult:
    return asyncio.run(
        process_connected_journal_window(
            req,
            checkpoint_dsn=checkpoint_dsn,
            ingest_dsn=ingest_dsn,
            reader_dsn=reader_dsn,
            expected_generation=expected_generation,
            before_stage_commit=before_stage_commit,
            on_analyze=on_analyze,
        )
    )


_FIXTURES_DIR = research_fixture_dir()


@functools.lru_cache(maxsize=1)
def _default_relationships() -> RelationshipPack:
    return RelationshipPack.model_validate_json(
        (_FIXTURES_DIR / "exposure-relationships-v1.json").read_text(encoding="utf-8")
    )


@functools.lru_cache(maxsize=1)
def _default_fundamentals() -> FundamentalMacroPack:
    return FundamentalMacroPack.model_validate_json(
        (_FIXTURES_DIR / "fundamentals-macro-v1.json").read_text(encoding="utf-8")
    )


@functools.lru_cache(maxsize=1)
def _default_evidence() -> FictionalEvidence:
    return FictionalEvidence.model_validate_json(
        (_FIXTURES_DIR / "evidence-v1.json").read_text(encoding="utf-8")
    )


def _merged_evidence_window(
    journal_window: JournalWindow,
    base_evidence: FictionalEvidence,
    cutoff: datetime,
) -> EvidenceWindow:
    journal_records = tuple(r for group in journal_window.evidence.reports for r in group)
    return FictionalEvidence(
        data_class="fictional",
        records=(*base_evidence.records, *journal_records),
        suggestions=base_evidence.suggestions,
    ).at(cutoff)


def _read_book_holdings(
    reader_dsn: Database,
    *,
    experiment_id: str,
    book_id: str,
    cutoff: datetime,
) -> tuple[HeldPosition, ...]:
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValidationError("Holdings cutoff requires an explicit timezone.")
    with transaction(reader_dsn, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT p.security_id, p.venue, p.shares
            FROM research_v1.positions p
            JOIN research_v1.portfolio_steps s USING (experiment_id, book_id, step)
            WHERE experiment_id = %s
              AND book_id = %s
              AND step = (
                  SELECT max(s2.step)
                  FROM research_v1.portfolio_steps s2
                  WHERE s2.experiment_id = %s
                    AND s2.book_id = %s
                    AND s2.as_of < %s
              )
            ORDER BY p.security_id ASC, p.venue ASC
            """,
            (experiment_id, book_id, experiment_id, book_id, cutoff.astimezone(UTC)),
        ).fetchall()
    return tuple(HeldPosition(code=row[0], venue=row[1], shares=row[2]) for row in rows)


@dataclass(frozen=True)
class ConnectedSupervisionResult:
    journal: ConnectedJournalStageResult
    plan_receipt: ConnectedStageReceipt | None
    step: ResearchStep | None
    snapshot: MarketSnapshot | None
    exposure_report: ExposureReport | None
    blocked_receipt: ConnectedStageReceipt | None

    @property
    def can_publish_advisory(self) -> bool:
        return (
            self.blocked_receipt is None
            and self.step is not None
            and self.step.stage == "challenged"
            and self.step.complete
        )


async def supervise_connected_research(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    reader: ReaderPort | None = None,
    port: MarketSnapshotPort | None = None,
    holdings: tuple[HeldPosition, ...] | None = None,
    relationships: RelationshipPack | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    base_evidence: FictionalEvidence | None = None,
    worklist_config: WorklistConfig | None = None,
    expected_generation: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ConnectedSupervisionResult:
    if req.window != 0:
        raise ValidationError(
            "Specialist supervision runs on window 0; later windows reuse the frozen morning run."
        )

    j_res = await process_connected_journal_window(
        req,
        port=port,
        checkpoint_dsn=checkpoint_dsn,
        ingest_dsn=ingest_dsn,
        reader_dsn=reader_dsn,
        expected_generation=expected_generation,
    )
    if j_res.status == "blocked" or j_res.comparison is None:
        return ConnectedSupervisionResult(
            journal=j_res,
            plan_receipt=None,
            step=None,
            snapshot=None,
            exposure_report=None,
            blocked_receipt=j_res.receipt,
        )

    log = ResearchLog(checkpoint_dsn, req.request)
    step = log.load(reader_dsn)
    _, receipts = read_connected_receipts(
        reader_dsn,
        experiment_id=req.request.experiment_id,
        book_id=req.request.book_id,
        run_id=req.request.run_id,
    )
    existing_plan_rcpt = next(
        (item for item in receipts if item.window == 0 and item.stage == "plan_frozen"),
        None,
    )
    existing_blk = next(
        (item for item in receipts if item.window == 0 and item.stage == "blocked"),
        None,
    )
    existing_pub = next(
        (item for item in receipts if item.window == 0 and item.stage == "published"),
        None,
    )

    active_port = port if port is not None else FictionalMarket(req.request.session)
    now_at = clock()
    readiness = ()
    if req.request.scenario:
        with transaction(reader_dsn, read_only=True) as rconn:
            readiness = scenario_checks(rconn, req.request.scenario, req.request.cutoff, before_cutoff=True)
    comparison = j_res.comparison
    snapshot = read_snapshot(
        req.request,
        active_port,
        at=now_at,
        journal_filings=(comparison.fact,) if isinstance(comparison, FilingObservation) else (),
        purpose="research_only",
        policy=book_policy(req.request.policy_version),
        readiness=readiness,
    )
    journal_window = _read_window_ro(reader_dsn, req.replay_scope, req.cutoff)
    active_holdings = (
        holdings
        if holdings is not None
        else _read_book_holdings(
            reader_dsn,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            cutoff=req.cutoff,
        )
    )
    rels = relationships if relationships is not None else _default_relationships()
    f_pack = fundamentals_pack if fundamentals_pack is not None else _default_fundamentals()
    ev_win = _merged_evidence_window(
        journal_window,
        base_evidence if base_evidence is not None else _default_evidence(),
        req.cutoff,
    )
    exp_report = (
        explain_event_exposure(
            snapshot,
            relationships=rels,
            shock=j_res.comparison.shock,
            fundamentals_pack=f_pack,
            evidence=ev_win,
            holdings=active_holdings,
            at=req.cutoff,
        )
        if j_res.comparison.shock is not None
        else None
    )
    if existing_blk is not None:
        return ConnectedSupervisionResult(
            journal=j_res,
            plan_receipt=existing_plan_rcpt,
            step=step,
            snapshot=snapshot,
            exposure_report=exp_report,
            blocked_receipt=existing_blk,
        )

    if step is None:
        with transaction(reader_dsn, read_only=True) as rconn:
            generation = require_running(rconn, req.request, expected_generation)
        raw_ctx = freeze_research(
            req.request,
            snapshot,
            reader_dsn,
            query=comparison.fact.text if isinstance(comparison, FilingObservation) else "fuel currency exchange flow",
            vector=(1.0, 0.0, 0.0),
        )
        planned_ctx = attach_selective_plan(
            raw_ctx,
            snapshot,
            holdings=active_holdings,
            relationships=rels if j_res.comparison.shock is not None else None,
            shock=j_res.comparison.shock,
            fundamentals_pack=f_pack,
            evidence=ev_win,
            config=worklist_config,
        )
        step = ResearchStep.start(planned_ctx, now_at, timedelta(minutes=1))
        if log.requested is not None:
            step = step.model_copy(
                update={"generation": generation, "deadline": log.requested.deadline},
            )
        log.save(step)

    plan_receipt = existing_plan_rcpt
    if plan_receipt is None:
        with transaction(checkpoint_dsn) as conn:
            lock_run(conn, req.request.run_id)
            gen = require_running(conn, req.request, expected_generation)
            pf_rcpt = ConnectedStageReceipt.build(
                req,
                stage="plan_frozen",
                generation=gen,
                snapshot_hash=step.context.run.snapshot_hash,
            )
            plan_receipt, _ = append_stage_receipt_in(conn, pf_rcpt)
    elif plan_receipt.snapshot_hash != step.context.run.snapshot_hash:
        raise IdempotencyConflictError("Plan-frozen receipt disagrees with frozen research snapshot.")

    if step.context.selective_plan is None:
        raise IdempotencyConflictError("Connected research step is missing its selective plan.")

    if not step.complete and step.stage != "blocked":
        with transaction(reader_dsn, read_only=True) as rconn:
            generation = require_running(rconn, req.request, expected_generation)
        if step.generation != generation:
            step = step.model_copy(update={"generation": generation})
        if isinstance(reader, LiveLLMReader):
            reason = "Connected fictional event research requires an offline reader."
            step = ResearchStep(
                version=step.version,
                run=step.context.run,
                context=step.context,
                generation=step.generation,
                stage="blocked",
                blocked_reason=reason,
                recorded_at=clock(),
                deadline=step.deadline,
                rechecks=step.rechecks,
                attempts=step.attempts,
                estimates=(),
                warnings=(),
                packet_ids=tuple(row.digest() for row in step.attempts),
            )
            log.save(step)
        else:
            active_reader = (
                reader.for_run()
                if (reader is not None and hasattr(reader, "for_run"))
                else (reader if reader is not None else MockReader())
            )

            def check_active() -> None:
                with transaction(reader_dsn, read_only=True) as rconn:
                    require_running(rconn, req.request, generation)

            step = await supervise(
                step,
                active_reader,
                log.save,
                clock=clock,
                check_active=check_active,
            )
    elif existing_pub is None and step.stage != "blocked":
        with transaction(reader_dsn, read_only=True) as rconn:
            require_running(rconn, req.request, expected_generation)

    if step.stage == "blocked" or not step.complete:
        with transaction(checkpoint_dsn) as conn:
            lock_run(conn, req.request.run_id)
            gen = require_running(conn, req.request, expected_generation)
            blk = ConnectedStageReceipt.build(
                req,
                stage="blocked",
                generation=gen,
                snapshot_hash=step.context.run.snapshot_hash,
                blocked_reason=step.blocked_reason or "Unresolved specialist or critic objection.",
            )
            saved_blk, _ = append_stage_receipt_in(conn, blk)
        return ConnectedSupervisionResult(
            journal=j_res,
            plan_receipt=plan_receipt,
            step=step,
            snapshot=snapshot,
            exposure_report=exp_report,
            blocked_receipt=saved_blk,
        )

    return ConnectedSupervisionResult(
        journal=j_res,
        plan_receipt=plan_receipt,
        step=step,
        snapshot=snapshot,
        exposure_report=exp_report,
        blocked_receipt=None,
    )


def run_connected_supervision(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    reader: ReaderPort | None = None,
    port: MarketSnapshotPort | None = None,
    holdings: tuple[HeldPosition, ...] | None = None,
    relationships: RelationshipPack | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    base_evidence: FictionalEvidence | None = None,
    worklist_config: WorklistConfig | None = None,
    expected_generation: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> ConnectedSupervisionResult:
    return asyncio.run(
        supervise_connected_research(
            req,
            checkpoint_dsn=checkpoint_dsn,
            ingest_dsn=ingest_dsn,
            reader_dsn=reader_dsn,
            reader=reader,
            port=port,
            holdings=holdings,
            relationships=relationships,
            fundamentals_pack=fundamentals_pack,
            base_evidence=base_evidence,
            worklist_config=worklist_config,
            expected_generation=expected_generation,
            clock=clock,
        )
    )


async def supervise_connected_concurrent(
    requests: Sequence[EventResearchRequest],
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    reader: ReaderPort | None = None,
    port: MarketSnapshotPort | None = None,
    holdings: tuple[HeldPosition, ...] | None = None,
    relationships: RelationshipPack | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    base_evidence: FictionalEvidence | None = None,
    worklist_config: WorklistConfig | None = None,
    max_concurrent: int = RESEARCH_WORKERS,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[ConnectedSupervisionResult, ...]:
    if (
        isinstance(max_concurrent, bool)
        or not isinstance(max_concurrent, int)
        or not (1 <= max_concurrent <= RESEARCH_WORKERS)
    ):
        raise ValidationError(
            f"Concurrent connected investigations must be between 1 and {RESEARCH_WORKERS}."
        )
    gate = asyncio.Semaphore(max_concurrent)

    async def _run_one(req: EventResearchRequest) -> ConnectedSupervisionResult:
        async with gate:
            return await supervise_connected_research(
                req,
                checkpoint_dsn=checkpoint_dsn,
                ingest_dsn=ingest_dsn,
                reader_dsn=reader_dsn,
                reader=reader,
                port=port,
                holdings=holdings,
                relationships=relationships,
                fundamentals_pack=fundamentals_pack,
                base_evidence=base_evidence,
                worklist_config=worklist_config,
                clock=clock,
            )

    try:
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(_run_one(req)) for req in requests]
    except ExceptionGroup as exc:
        leaves = _iter_leaf_exceptions(exc)
        if len(leaves) == 1:
            raise leaves[0] from None
        for err_cls in (ValidationError, IdempotencyConflictError, ResearchBusy):
            matched = next((item for item in leaves if isinstance(item, err_cls)), None)
            if matched is not None:
                raise matched from exc
        raise
    return tuple(task.result() for task in tasks)


@dataclass(frozen=True)
class ConnectedWindowOutcome:
    link: ConnectedRunLink
    window: int
    status: Literal["published", "reused", "blocked"]
    receipt: ConnectedStageReceipt
    assessment: AdvisoryAssessment | None
    comparison: OilComparison | FilingObservation | None
    step: ResearchStep | None


def _lock_publication(
    conn: psycopg.Connection, reader_dsn: Database, req: EventResearchRequest, receipt: ConnectedStageReceipt,
) -> None:
    lock_run(conn, req.request.run_id)
    # Hold the journal writer's lock through commit; read with the restricted reader role.
    req.replay_scope.lock(conn)
    window = _read_window_ro(reader_dsn, req.replay_scope, req.cutoff)
    if window.quarantined or window.snapshot_id != receipt.journal_snapshot_id:
        raise IdempotencyConflictError("Journal window changed before advisory publication.")


async def publish_connected_window_zero(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    reader: ReaderPort | None = None,
    port: MarketSnapshotPort | None = None,
    holdings: tuple[HeldPosition, ...] | None = None,
    relationships: RelationshipPack | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    base_evidence: FictionalEvidence | None = None,
    worklist_config: WorklistConfig | None = None,
    config_version: str = "shadow-advisory.v1",
    expected_generation: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    before_advisory_commit: Callable[[], None] | None = None,
    after_advisory_insert: Callable[[], None] | None = None,
) -> ConnectedWindowOutcome:
    if req.window != 0:
        raise ValidationError("publish_connected_window_zero requires window 0.")

    saved_link, receipts = read_connected_receipts(
        reader_dsn,
        experiment_id=req.request.experiment_id,
        book_id=req.request.book_id,
        run_id=req.request.run_id,
    )
    if saved_link is not None:
        if saved_link != ConnectedRunLink.from_request(req):
            raise IdempotencyConflictError("Conflicting connected research scope or scenario.")
        pub_rcpt = next((r for r in receipts if r.window == 0 and r.stage == "published"), None)
        if pub_rcpt is not None:
            if pub_rcpt.window_digest != req.window_digest():
                raise IdempotencyConflictError("Window already bound to different inputs.")
            assessments = read_advisory_assessments(
                reader_dsn,
                experiment_id=req.request.experiment_id,
                book_id=req.request.book_id,
                run_id=req.request.run_id,
            )
            saved_adv = next(
                (item for item in assessments if item.assessment_id == pub_rcpt.assessment_id),
                None,
            )
            if saved_adv is None:
                raise IdempotencyConflictError(
                    "Published stage receipt references a missing advisory assessment."
                )
            if saved_adv.config_version != config_version:
                raise IdempotencyConflictError(
                    "Conflicting advisory config_version for published window."
                )
            step = ResearchLog(reader_dsn, req.request).load()
            if step is None or step.run.snapshot_hash != pub_rcpt.snapshot_hash:
                raise IdempotencyConflictError(
                    "Published stage receipt disagrees with stored research step."
                )
            w_saved = _read_window_ro(reader_dsn, req.replay_scope, req.cutoff)
            if w_saved.snapshot_id != pub_rcpt.journal_snapshot_id or w_saved.quarantined:
                raise IdempotencyConflictError("Connected journal window changed after publication.")
            comp = derive_event(w_saved, req.event_scenario_id)
            return ConnectedWindowOutcome(
                link=saved_link,
                window=0,
                status="reused",
                receipt=pub_rcpt,
                assessment=saved_adv,
                comparison=comp,
                step=step,
            )
        blk_rcpt = next((r for r in receipts if r.window == 0 and r.stage == "blocked"), None)
        if blk_rcpt is not None:
            if blk_rcpt.window_digest != req.window_digest():
                raise IdempotencyConflictError("Window already bound to different inputs.")
            step = ResearchLog(reader_dsn, req.request).load()
            return ConnectedWindowOutcome(
                link=saved_link,
                window=0,
                status="blocked",
                receipt=blk_rcpt,
                assessment=None,
                comparison=None,
                step=step,
            )

    sup = await supervise_connected_research(
        req,
        checkpoint_dsn=checkpoint_dsn,
        ingest_dsn=ingest_dsn,
        reader_dsn=reader_dsn,
        reader=reader,
        port=port,
        holdings=holdings,
        relationships=relationships,
        fundamentals_pack=fundamentals_pack,
        base_evidence=base_evidence,
        worklist_config=worklist_config,
        expected_generation=expected_generation,
        clock=clock,
    )
    if (
        not sup.can_publish_advisory
        or sup.blocked_receipt is not None
        or sup.step is None
        or sup.journal.comparison is None
    ):
        if sup.blocked_receipt is None:
            raise IdempotencyConflictError(
                "Connected supervision halted without a blocked stage receipt."
            )
        return ConnectedWindowOutcome(
            link=sup.journal.link,
            window=0,
            status="blocked",
            receipt=sup.blocked_receipt,
            assessment=None,
            comparison=sup.journal.comparison,
            step=sup.step,
        )

    joined = join_research(sup.step.context, sup.step.attempts)
    reason = "; ".join(f"{item.subject}/{item.role}: {item.reason}" for item in joined.objections)
    comparison = sup.journal.comparison
    if isinstance(comparison, FilingObservation):
        fact = comparison.fact
        if not any(
            claim.citation == f"{fact.document}-R{fact.revision}" and claim.statement == fact.text
            and claim.predicate == "filing" and claim.subject in comparison.observation.affected_ids
            for finding in joined.attempts if finding.role == "company_ownership"
            for claim in finding.claims
        ):
            reason = "No verified company finding for the disclosure."
    if reason:
        with transaction(checkpoint_dsn) as conn:
            lock_run(conn, req.request.run_id)
            gen = require_running(conn, req.request, expected_generation)
            blk = ConnectedStageReceipt.build(
                req,
                stage="blocked",
                generation=gen,
                event_id=sup.journal.receipt.event_id,
                event_revision=sup.journal.receipt.event_revision,
                work_id=sup.journal.receipt.work_id,
                journal_snapshot_id=sup.journal.receipt.journal_snapshot_id,
                snapshot_hash=sup.step.run.snapshot_hash,
                blocked_reason=reason,
            )
            saved_blk, _ = append_stage_receipt_in(conn, blk)
        return ConnectedWindowOutcome(
            link=sup.journal.link,
            window=0,
            status="blocked",
            receipt=saved_blk,
            assessment=None,
            comparison=sup.journal.comparison,
            step=sup.step,
        )

    if (
        sup.journal.receipt.event_id is None
        or sup.journal.receipt.event_revision is None
        or sup.journal.receipt.work_id is None
        or sup.journal.receipt.journal_snapshot_id is None
    ):
        raise IdempotencyConflictError("Journal-published receipt is missing required provenance.")

    supp_findings = tuple(a for a in joined.attempts if a.role in SUPPLEMENTAL_BRANCHES)
    if isinstance(sup.journal.comparison, FilingObservation):
        if sup.snapshot is None:
            raise IdempotencyConflictError("Missing frozen disclosure snapshot.")
        adv = _filing_advisory(req, sup.journal.comparison, sup.snapshot, sup.step, config_version)
    elif sup.exposure_report is not None:
        adv = build_advisory_assessment(
            sup.step.run,
            exposure_report=sup.exposure_report,
            supplemental_findings=supp_findings,
            config_version=config_version,
        )
    else:
        adv = build_neutral_advisory_assessment(
            sup.step.run,
            cutoff=req.cutoff,
            journal_snapshot_id=sup.journal.comparison.snapshot_id,
            observation_event_id=sup.journal.receipt.event_id,
            observation_revision=sup.journal.receipt.event_revision,
            supplemental_findings=supp_findings,
            config_version=config_version,
        )

    if before_advisory_commit is not None:
        before_advisory_commit()

    with transaction(checkpoint_dsn) as conn:
        _lock_publication(conn, reader_dsn, req, sup.journal.receipt)
        chk_link, chk_receipts = read_connected_receipts_in(
            conn,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            run_id=req.request.run_id,
        )
        if chk_link != sup.journal.link:
            raise IdempotencyConflictError("Connected run link missing or changed before publication.")

        existing_pub = next((r for r in chk_receipts if r.window == 0 and r.stage == "published"), None)
        if existing_pub is not None:
            if existing_pub.window_digest != req.window_digest() or existing_pub.assessment_id != adv.assessment_id:
                raise IdempotencyConflictError("Conflicting published stage receipt for window 0.")
            adv_row = conn.execute(
                "SELECT assessment FROM research_v1.advisory_assessments WHERE assessment_id = %s",
                (adv.assessment_id,),
            ).fetchone()
            if adv_row is None:
                raise IdempotencyConflictError(
                    "Published stage receipt references a missing advisory assessment."
                )
            saved_existing_adv = AdvisoryAssessment.model_validate_json(market_json(adv_row[0]))
            if saved_existing_adv != adv:
                raise IdempotencyConflictError("Conflicting advisory assessment under existing assessment_id.")
            return ConnectedWindowOutcome(
                link=sup.journal.link,
                window=0,
                status="reused",
                receipt=existing_pub,
                assessment=saved_existing_adv,
                comparison=sup.journal.comparison,
                step=sup.step,
            )

        existing_blk = next((r for r in chk_receipts if r.window == 0 and r.stage == "blocked"), None)
        if existing_blk is not None:
            if existing_blk.window_digest != req.window_digest():
                raise IdempotencyConflictError("Window already bound to different inputs.")
            return ConnectedWindowOutcome(
                link=sup.journal.link,
                window=0,
                status="blocked",
                receipt=existing_blk,
                assessment=None,
                comparison=sup.journal.comparison,
                step=sup.step,
            )

        gen = require_running(conn, req.request, expected_generation)
        frozen_row = conn.execute(
            """
            SELECT snapshot_hash, screen_id, input_hash
            FROM research_v1.frozen_runs
            WHERE experiment_id = %s AND book_id = %s AND run_id = %s
            """,
            (req.request.experiment_id, req.request.book_id, req.request.run_id),
        ).fetchone()
        if frozen_row != (sup.step.run.snapshot_hash, sup.step.run.screen_id, sup.step.run.digest()):
            raise IdempotencyConflictError("Frozen run identity changed before advisory publication.")

        chk_plan = next((r for r in chk_receipts if r.window == 0 and r.stage == "plan_frozen"), None)
        if chk_plan is None or chk_plan.snapshot_hash != sup.step.run.snapshot_hash:
            raise IdempotencyConflictError(
                "Missing or mismatched plan_frozen receipt before advisory publication."
            )

        now_pub = clock()
        if now_pub.tzinfo is None or now_pub.utcoffset() is None:
            raise ValidationError("Publication clock requires an explicit timezone.")
        if now_pub >= sup.step.deadline:
            blk = ConnectedStageReceipt.build(
                req,
                stage="blocked",
                generation=gen,
                event_id=sup.journal.receipt.event_id,
                event_revision=sup.journal.receipt.event_revision,
                work_id=sup.journal.receipt.work_id,
                journal_snapshot_id=sup.journal.receipt.journal_snapshot_id,
                snapshot_hash=sup.step.run.snapshot_hash,
                blocked_reason="publication deadline expired",
            )
            saved_blk, _ = append_stage_receipt_in(conn, blk)
            return ConnectedWindowOutcome(
                link=sup.journal.link,
                window=0,
                status="blocked",
                receipt=saved_blk,
                assessment=None,
                comparison=sup.journal.comparison,
                step=sup.step,
            )

        saved_adv, _ = append_advisory_assessment_in(conn, adv)
        if after_advisory_insert is not None:
            after_advisory_insert()
        pub_rcpt = ConnectedStageReceipt.build(
            req,
            stage="published",
            generation=gen,
            event_id=sup.journal.receipt.event_id,
            event_revision=sup.journal.receipt.event_revision,
            work_id=sup.journal.receipt.work_id,
            journal_snapshot_id=sup.journal.receipt.journal_snapshot_id,
            snapshot_hash=sup.step.run.snapshot_hash,
            assessment_id=saved_adv.assessment_id,
        )
        saved_pub, pub_state = append_stage_receipt_in(conn, pub_rcpt)

    return ConnectedWindowOutcome(
        link=sup.journal.link,
        window=0,
        status="published" if pub_state == "inserted" else "reused",
        receipt=saved_pub,
        assessment=saved_adv,
        comparison=sup.journal.comparison,
        step=sup.step,
    )


def run_connected_window_zero(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    reader: ReaderPort | None = None,
    port: MarketSnapshotPort | None = None,
    holdings: tuple[HeldPosition, ...] | None = None,
    relationships: RelationshipPack | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    base_evidence: FictionalEvidence | None = None,
    worklist_config: WorklistConfig | None = None,
    config_version: str = "shadow-advisory.v1",
    expected_generation: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    before_advisory_commit: Callable[[], None] | None = None,
    after_advisory_insert: Callable[[], None] | None = None,
) -> ConnectedWindowOutcome:
    return asyncio.run(
        publish_connected_window_zero(
            req,
            checkpoint_dsn=checkpoint_dsn,
            ingest_dsn=ingest_dsn,
            reader_dsn=reader_dsn,
            reader=reader,
            port=port,
            holdings=holdings,
            relationships=relationships,
            fundamentals_pack=fundamentals_pack,
            base_evidence=base_evidence,
            worklist_config=worklist_config,
            config_version=config_version,
            expected_generation=expected_generation,
            clock=clock,
            before_advisory_commit=before_advisory_commit,
            after_advisory_insert=after_advisory_insert,
        )
    )


async def execute_connected_window(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    reader: ReaderPort | None = None,
    port: MarketSnapshotPort | None = None,
    holdings: tuple[HeldPosition, ...] | None = None,
    relationships: RelationshipPack | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    base_evidence: FictionalEvidence | None = None,
    worklist_config: WorklistConfig | None = None,
    config_version: str = "shadow-advisory.v1",
    expected_generation: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    before_advisory_commit: Callable[[], None] | None = None,
    after_advisory_insert: Callable[[], None] | None = None,
) -> ConnectedWindowOutcome:
    if req.window == 0:
        return await publish_connected_window_zero(
            req,
            checkpoint_dsn=checkpoint_dsn,
            ingest_dsn=ingest_dsn,
            reader_dsn=reader_dsn,
            reader=reader,
            port=port,
            holdings=holdings,
            relationships=relationships,
            fundamentals_pack=fundamentals_pack,
            base_evidence=base_evidence,
            worklist_config=worklist_config,
            config_version=config_version,
            expected_generation=expected_generation,
            clock=clock,
            before_advisory_commit=before_advisory_commit,
            after_advisory_insert=after_advisory_insert,
        )
    if req.window not in (1, 2):
        raise ValidationError("Unsupported connected research window.")

    saved_link, receipts = read_connected_receipts(
        reader_dsn,
        experiment_id=req.request.experiment_id,
        book_id=req.request.book_id,
        run_id=req.request.run_id,
    )
    if saved_link is None:
        with transaction(reader_dsn, read_only=True) as rconn:
            other_scope = rconn.execute(
                "SELECT 1 FROM research_v1.connected_run_links WHERE run_id = %s",
                (req.request.run_id,),
            ).fetchone()
        if other_scope is not None:
            raise IdempotencyConflictError("Conflicting connected research scope or scenario.")
        raise IdempotencyConflictError("Connected event research must start at window 0.")
    if saved_link != ConnectedRunLink.from_request(req):
        raise IdempotencyConflictError("Conflicting connected research scope or scenario.")

    pub_rcpt = next((r for r in receipts if r.window == req.window and r.stage == "published"), None)
    if pub_rcpt is not None:
        if pub_rcpt.window_digest != req.window_digest():
            raise IdempotencyConflictError("Window already bound to different inputs.")
        assessments = read_advisory_assessments(
            reader_dsn,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            run_id=req.request.run_id,
        )
        saved_adv = next(
            (item for item in assessments if item.assessment_id == pub_rcpt.assessment_id),
            None,
        )
        if saved_adv is None:
            raise IdempotencyConflictError(
                "Published stage receipt references a missing advisory assessment."
            )
        if saved_adv.config_version != config_version:
            raise IdempotencyConflictError(
                "Conflicting advisory config_version for published window."
            )
        step = ResearchLog(reader_dsn, req.request).load()
        if step is None or step.run.snapshot_hash != pub_rcpt.snapshot_hash:
            raise IdempotencyConflictError(
                "Published stage receipt disagrees with stored research step."
            )
        w_saved = _read_window_ro(reader_dsn, req.replay_scope, req.cutoff)
        if w_saved.snapshot_id != pub_rcpt.journal_snapshot_id or w_saved.quarantined:
            raise IdempotencyConflictError("Connected journal window changed after publication.")
        comp = derive_event(w_saved, req.event_scenario_id)
        return ConnectedWindowOutcome(
            link=saved_link,
            window=req.window,
            status="reused",
            receipt=pub_rcpt,
            assessment=saved_adv,
            comparison=comp,
            step=step,
        )

    blk_rcpt = next((r for r in receipts if r.window == req.window and r.stage == "blocked"), None)
    if blk_rcpt is not None:
        if blk_rcpt.window_digest != req.window_digest():
            raise IdempotencyConflictError("Window already bound to different inputs.")
        step = ResearchLog(reader_dsn, req.request).load()
        return ConnectedWindowOutcome(
            link=saved_link,
            window=req.window,
            status="blocked",
            receipt=blk_rcpt,
            assessment=None,
            comparison=None,
            step=step,
        )

    prev_pub = next(
        (r for r in receipts if r.window == req.window - 1 and r.stage == "published"),
        None,
    )
    if prev_pub is None or any(
        r.window == req.window - 1 and r.stage == "blocked" for r in receipts
    ):
        raise IdempotencyConflictError("Complete the preceding connected research window first.")
    w0_pub = next((r for r in receipts if r.window == 0 and r.stage == "published"), None)
    if w0_pub is None or any(r.window == 0 and r.stage == "blocked" for r in receipts):
        raise IdempotencyConflictError("Complete the preceding connected research window first.")

    step = ResearchLog(reader_dsn, req.request).load()
    if step is None or step.stage != "challenged" or not step.complete:
        raise IdempotencyConflictError("Morning connected research run is incomplete.")

    all_advs = read_advisory_assessments(
        reader_dsn,
        experiment_id=req.request.experiment_id,
        book_id=req.request.book_id,
        run_id=req.request.run_id,
    )
    adv_by_id = {a.assessment_id: a for a in all_advs}
    if prev_pub.assessment_id is None or w0_pub.assessment_id is None:
        raise IdempotencyConflictError("Published stage receipt is missing assessment_id.")
    prior_adv = adv_by_id.get(prev_pub.assessment_id)
    baseline_adv = adv_by_id.get(w0_pub.assessment_id)
    if prior_adv is None or baseline_adv is None:
        raise IdempotencyConflictError(
            "Published stage receipt references a missing advisory assessment."
        )

    start_wall = clock()
    if start_wall.tzinfo is None or start_wall.utcoffset() is None:
        raise ValidationError("Publication clock requires an explicit timezone.")

    j_res = await process_connected_journal_window(
        req,
        checkpoint_dsn=checkpoint_dsn,
        ingest_dsn=ingest_dsn,
        reader_dsn=reader_dsn,
        expected_generation=expected_generation,
    )
    if j_res.status == "blocked" or j_res.comparison is None:
        return ConnectedWindowOutcome(
            link=j_res.link,
            window=req.window,
            status="blocked",
            receipt=j_res.receipt,
            assessment=None,
            comparison=None,
            step=step,
        )

    with transaction(checkpoint_dsn) as conn:
        lock_run(conn, req.request.run_id)
        gen = require_running(conn, req.request, expected_generation)
        _, pf_receipts = read_connected_receipts_in(
            conn,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            run_id=req.request.run_id,
        )
        existing_pf = next(
            (r for r in pf_receipts if r.window == req.window and r.stage == "plan_frozen"),
            None,
        )
        if existing_pf is None:
            pf_rcpt = ConnectedStageReceipt.build(
                req,
                stage="plan_frozen",
                generation=gen,
                snapshot_hash=step.run.snapshot_hash,
            )
            append_stage_receipt_in(conn, pf_rcpt)
        elif (
            existing_pf.window_digest != req.window_digest()
            or existing_pf.snapshot_hash != step.run.snapshot_hash
        ):
            raise IdempotencyConflictError(
                "Plan-frozen receipt disagrees with frozen research snapshot."
            )
        res_row = conn.execute(
            """
            SELECT recorded_at
            FROM research_v1.connected_stage_receipts
            WHERE experiment_id = %s AND book_id = %s AND run_id = %s AND window_no = %s AND stage = 'reserved'
            """,
            (req.request.experiment_id, req.request.book_id, req.request.run_id, req.window),
        ).fetchone()
        if res_row is None:
            raise IdempotencyConflictError("Missing connected window reservation.")
        window_deadline = res_row[0] + timedelta(minutes=1)

    if (
        j_res.receipt.event_id is None
        or j_res.receipt.event_revision is None
        or j_res.receipt.work_id is None
        or j_res.receipt.journal_snapshot_id is None
    ):
        raise IdempotencyConflictError("Journal-published receipt is missing required provenance.")

    active_port = port if port is not None else FictionalMarket(req.request.session)
    readiness = ()
    if req.request.scenario:
        with transaction(reader_dsn, read_only=True) as rconn:
            readiness = scenario_checks(rconn, req.request.scenario, req.request.cutoff, before_cutoff=True)
    morning_filings = ()
    if isinstance(j_res.comparison, FilingObservation):
        morning = _read_window_ro(reader_dsn, req.replay_scope, req.request.cutoff)
        original = derive_event(morning, req.event_scenario_id)
        if not isinstance(original, FilingObservation) or morning.snapshot_id != w0_pub.journal_snapshot_id:
            raise IdempotencyConflictError("Original disclosure window changed.")
        morning_filings = (original.fact,)
    snapshot = read_snapshot(
        req.request,
        active_port,
        at=start_wall,
        journal_filings=morning_filings,
        purpose="research_only",
        policy=book_policy(req.request.policy_version),
        readiness=readiness,
    )
    if (
        snapshot.screen.snapshot_hash != step.run.snapshot_hash
        or snapshot.screen.decision_id != step.run.screen_id
    ):
        raise IdempotencyConflictError(
            "Morning market snapshot disagrees with frozen connected research run."
        )

    w_now = _read_window_ro(reader_dsn, req.replay_scope, req.cutoff)
    if w_now.snapshot_id != j_res.receipt.journal_snapshot_id or w_now.quarantined:
        raise IdempotencyConflictError("Journal window changed before advisory publication.")

    active_holdings = (
        holdings
        if holdings is not None
        else _read_book_holdings(
            reader_dsn,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            cutoff=req.cutoff,
        )
    )
    rels = relationships if relationships is not None else _default_relationships()
    f_pack = fundamentals_pack if fundamentals_pack is not None else _default_fundamentals()
    ev_win = _merged_evidence_window(
        w_now,
        base_evidence if base_evidence is not None else _default_evidence(),
        req.cutoff,
    )

    joined = join_research(step.context, step.attempts)
    if joined.objections:
        raise IdempotencyConflictError("Morning connected research run has unresolved objections.")
    supp_findings = tuple(a for a in joined.attempts if a.role in SUPPLEMENTAL_BRANCHES)

    if isinstance(j_res.comparison, FilingObservation):
        adv = _filing_advisory(req, j_res.comparison, snapshot, step, config_version, prior_adv)
    elif j_res.comparison.shock is not None:
        later_exp = explain_event_exposure(
            snapshot,
            relationships=rels,
            shock=j_res.comparison.shock,
            fundamentals_pack=f_pack,
            evidence=ev_win,
            holdings=active_holdings,
            at=req.cutoff,
        )
        adv = build_advisory_assessment(
            step.run,
            exposure_report=later_exp,
            supplemental_findings=supp_findings,
            prior_assessment=prior_adv,
            baseline_assessment=baseline_adv,
            config_version=config_version,
        )
    else:
        adv = build_neutral_advisory_assessment(
            step.run,
            cutoff=req.cutoff,
            journal_snapshot_id=j_res.comparison.snapshot_id,
            observation_event_id=j_res.receipt.event_id,
            observation_revision=j_res.receipt.event_revision,
            supplemental_findings=supp_findings,
            prior_assessment=prior_adv,
            config_version=config_version,
            target_sector=prior_adv.target_sector,
        )

    if before_advisory_commit is not None:
        before_advisory_commit()

    with transaction(checkpoint_dsn) as conn:
        _lock_publication(conn, reader_dsn, req, j_res.receipt)
        chk_link, chk_receipts = read_connected_receipts_in(
            conn,
            experiment_id=req.request.experiment_id,
            book_id=req.request.book_id,
            run_id=req.request.run_id,
        )
        if chk_link != j_res.link:
            raise IdempotencyConflictError("Connected run link missing or changed before publication.")

        existing_pub = next(
            (r for r in chk_receipts if r.window == req.window and r.stage == "published"),
            None,
        )
        if existing_pub is not None:
            if (
                existing_pub.window_digest != req.window_digest()
                or existing_pub.assessment_id != adv.assessment_id
            ):
                raise IdempotencyConflictError(
                    f"Conflicting published stage receipt for window {req.window}."
                )
            adv_row = conn.execute(
                "SELECT assessment FROM research_v1.advisory_assessments WHERE assessment_id = %s",
                (adv.assessment_id,),
            ).fetchone()
            if adv_row is None:
                raise IdempotencyConflictError(
                    "Published stage receipt references a missing advisory assessment."
                )
            saved_existing_adv = AdvisoryAssessment.model_validate_json(market_json(adv_row[0]))
            if saved_existing_adv != adv:
                raise IdempotencyConflictError(
                    "Conflicting advisory assessment under existing assessment_id."
                )
            return ConnectedWindowOutcome(
                link=j_res.link,
                window=req.window,
                status="reused",
                receipt=existing_pub,
                assessment=saved_existing_adv,
                comparison=j_res.comparison,
                step=step,
            )

        existing_blk = next(
            (r for r in chk_receipts if r.window == req.window and r.stage == "blocked"),
            None,
        )
        if existing_blk is not None:
            if existing_blk.window_digest != req.window_digest():
                raise IdempotencyConflictError("Window already bound to different inputs.")
            return ConnectedWindowOutcome(
                link=j_res.link,
                window=req.window,
                status="blocked",
                receipt=existing_blk,
                assessment=None,
                comparison=j_res.comparison,
                step=step,
            )

        gen = require_running(conn, req.request, expected_generation)
        frozen_row = conn.execute(
            """
            SELECT snapshot_hash, screen_id, input_hash
            FROM research_v1.frozen_runs
            WHERE experiment_id = %s AND book_id = %s AND run_id = %s
            """,
            (req.request.experiment_id, req.request.book_id, req.request.run_id),
        ).fetchone()
        if frozen_row != (step.run.snapshot_hash, step.run.screen_id, step.run.digest()):
            raise IdempotencyConflictError("Frozen run identity changed before advisory publication.")

        chk_prev_pub = next(
            (r for r in chk_receipts if r.window == req.window - 1 and r.stage == "published"),
            None,
        )
        if (
            chk_prev_pub is None
            or chk_prev_pub.assessment_id != prior_adv.assessment_id
            or any(r.window == req.window - 1 and r.stage == "blocked" for r in chk_receipts)
        ):
            raise IdempotencyConflictError(
                "Preceding connected window published assessment missing or changed."
            )

        chk_plan = next(
            (r for r in chk_receipts if r.window == req.window and r.stage == "plan_frozen"),
            None,
        )
        if chk_plan is None or chk_plan.snapshot_hash != step.run.snapshot_hash:
            raise IdempotencyConflictError(
                "Missing or mismatched plan_frozen receipt before advisory publication."
            )

        now_pub = clock()
        if now_pub.tzinfo is None or now_pub.utcoffset() is None:
            raise ValidationError("Publication clock requires an explicit timezone.")
        if now_pub >= window_deadline:
            blk = ConnectedStageReceipt.build(
                req,
                stage="blocked",
                generation=gen,
                event_id=j_res.receipt.event_id,
                event_revision=j_res.receipt.event_revision,
                work_id=j_res.receipt.work_id,
                journal_snapshot_id=j_res.receipt.journal_snapshot_id,
                snapshot_hash=step.run.snapshot_hash,
                blocked_reason="publication deadline expired",
            )
            saved_blk, _ = append_stage_receipt_in(conn, blk)
            return ConnectedWindowOutcome(
                link=j_res.link,
                window=req.window,
                status="blocked",
                receipt=saved_blk,
                assessment=None,
                comparison=j_res.comparison,
                step=step,
            )

        saved_adv, _ = append_advisory_assessment_in(conn, adv)
        if after_advisory_insert is not None:
            after_advisory_insert()
        pub_rcpt = ConnectedStageReceipt.build(
            req,
            stage="published",
            generation=gen,
            event_id=j_res.receipt.event_id,
            event_revision=j_res.receipt.event_revision,
            work_id=j_res.receipt.work_id,
            journal_snapshot_id=j_res.receipt.journal_snapshot_id,
            snapshot_hash=step.run.snapshot_hash,
            assessment_id=saved_adv.assessment_id,
        )
        saved_pub, pub_state = append_stage_receipt_in(conn, pub_rcpt)

    return ConnectedWindowOutcome(
        link=j_res.link,
        window=req.window,
        status="published" if pub_state == "inserted" else "reused",
        receipt=saved_pub,
        assessment=saved_adv,
        comparison=j_res.comparison,
        step=step,
    )


def run_connected_window(
    req: EventResearchRequest,
    *,
    checkpoint_dsn: Database,
    ingest_dsn: Database,
    reader_dsn: Database,
    reader: ReaderPort | None = None,
    port: MarketSnapshotPort | None = None,
    holdings: tuple[HeldPosition, ...] | None = None,
    relationships: RelationshipPack | None = None,
    fundamentals_pack: FundamentalMacroPack | None = None,
    base_evidence: FictionalEvidence | None = None,
    worklist_config: WorklistConfig | None = None,
    config_version: str = "shadow-advisory.v1",
    expected_generation: int | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    before_advisory_commit: Callable[[], None] | None = None,
    after_advisory_insert: Callable[[], None] | None = None,
) -> ConnectedWindowOutcome:
    return asyncio.run(
        execute_connected_window(
            req,
            checkpoint_dsn=checkpoint_dsn,
            ingest_dsn=ingest_dsn,
            reader_dsn=reader_dsn,
            reader=reader,
            port=port,
            holdings=holdings,
            relationships=relationships,
            fundamentals_pack=fundamentals_pack,
            base_evidence=base_evidence,
            worklist_config=worklist_config,
            config_version=config_version,
            expected_generation=expected_generation,
            clock=clock,
            before_advisory_commit=before_advisory_commit,
            after_advisory_insert=after_advisory_insert,
        )
    )


class EventResearchQuery(_Record):
    experiment_id: Identifier
    book_id: Identifier
    run_id: Identifier


def _summarize_connected_windows(
    link: ConnectedRunLink,
    receipts: Sequence[ConnectedStageReceipt],
    assessments: Sequence[AdvisoryAssessment],
) -> list[dict]:
    adv_by_id = {item.assessment_id: item for item in assessments}
    grouped: dict[int, list[ConnectedStageReceipt]] = {}
    for rcpt in receipts:
        grouped.setdefault(rcpt.window, []).append(rcpt)

    windows: list[dict] = []
    for win_no in sorted(grouped):
        items = grouped[win_no]
        stages = [item.stage for item in items]
        terminal = next(
            (item for item in reversed(items) if item.stage in ("published", "blocked")),
            items[-1],
        )
        jp = next((item for item in items if item.stage == "journal_published"), None)
        pf = next((item for item in items if item.stage == "plan_frozen"), None)
        adv = adv_by_id.get(terminal.assessment_id) if terminal.assessment_id else None
        windows.append({
            "window": win_no,
            "cutoff": terminal.cutoff.isoformat(),
            "stage": terminal.stage,
            "stages": stages,
            "window_digest": terminal.window_digest,
            "event_id": terminal.event_id or (jp.event_id if jp else None),
            "event_revision": terminal.event_revision or (jp.event_revision if jp else None),
            "work_id": terminal.work_id or (jp.work_id if jp else None),
            "journal_snapshot_id": terminal.journal_snapshot_id or (jp.journal_snapshot_id if jp else None),
            "snapshot_hash": terminal.snapshot_hash or (pf.snapshot_hash if pf else None),
            "assessment_id": terminal.assessment_id,
            "sector_effect_direction": adv.sector_effect_direction if adv else None,
            "outlook_reversed": adv.outlook_reversed if adv else None,
            "supersedes_assessment_id": adv.supersedes_assessment_id if adv else None,
            "blocked_reason": terminal.blocked_reason,
        })
    return windows


def connected_event_status(
    reader_dsn: Database,
    *,
    experiment_id: str,
    book_id: str,
    run_id: str,
) -> dict | None:
    with transaction(reader_dsn, read_only=True) as conn:
        link, receipts = read_connected_receipts_in(
            conn,
            experiment_id=experiment_id,
            book_id=book_id,
            run_id=run_id,
        )
        if link is None:
            return None
        req_row = conn.execute(
            "SELECT request FROM research_v1.runs WHERE experiment_id=%s AND book_id=%s AND run_id=%s",
            (experiment_id, book_id, run_id),
        ).fetchone()
        if req_row is None:
            raise IdempotencyConflictError("Connected run link references a missing research run.")
        run_req = ResearchRunRequest.model_validate_json(market_json(req_row[0]))
        ctrl = read_control(conn, run_req)
        adv_rows = conn.execute(
            """
            SELECT assessment
            FROM research_v1.advisory_assessments
            WHERE experiment_id=%s AND book_id=%s AND run_id=%s
            ORDER BY cutoff ASC, recorded_at ASC, assessment_id ASC
            """,
            (experiment_id, book_id, run_id),
        ).fetchall()

    assessments = tuple(AdvisoryAssessment.model_validate_json(market_json(r[0])) for r in adv_rows)
    windows = _summarize_connected_windows(link, receipts, assessments)
    spec = EVENT_SCENARIOS.get(link.event_scenario_id)
    total_windows = len(spec.cutoffs) if spec is not None else len(CONNECTED_CUTOFFS)
    latest_window = windows[-1]["window"] if windows else 0
    latest_stage = windows[-1]["stage"] if windows else "reserved"
    ready = latest_stage in ("published", "blocked")
    any_blocked = any(item["stage"] == "blocked" for item in windows)
    next_window = (
        latest_window + 1
        if (
            windows
            and latest_stage == "published"
            and not any_blocked
            and latest_window + 1 < total_windows
            and ctrl.state != "cancelled"
        )
        else None
    )
    return {
        "experiment_id": link.experiment_id,
        "book_id": link.book_id,
        "run_id": link.run_id,
        "event_scenario_id": link.event_scenario_id,
        "link_digest": link.link_digest,
        "replay_scope": {
            "experiment_id": link.experiment_id,
            "book_id": link.book_id,
            "replay_id": link.replay_id,
            "calendar_version": link.calendar_version,
        },
        "control": ctrl.state,
        "generation": ctrl.generation,
        "latest_window": latest_window,
        "stage": latest_stage,
        "ready": ready,
        "next_window": next_window,
        "windows": windows,
        "error": None,
    }
