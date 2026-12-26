"""Read-only acquisition previews and recoverable producer-to-journal collection."""

from collections import Counter
from collections.abc import Callable, Sequence
from datetime import datetime, time
from typing import Literal

from psycopg.types.json import Jsonb
from pydantic import field_validator

from .event_journal import MarketEvent, ReplayScope, append_event
from .event_queue import EventQueue, JournalOnly, Progress, WorkSpec, replay_control
from .evidence_records import Economic, EvidenceWindow, FictionalEvidence, Participant
from .market import market_digest
from .market_records import CandleRecord, FixtureMarket, FixtureWindow, IST, Provider, research_fixture_dir
from .research_contracts import Digest, Identifier, Instant, _Record
from .research_pool import Database, transaction
from .simulator import IdempotencyConflictError, ValidationError

_ROOT = research_fixture_dir()
_MARKETS: dict[Provider, str] = {
    "generic-v1": "generic-v1.json",
    "upstox-shaped-v1": "upstox-shaped-v1.json",
}


class PreviewRequest(_Record):
    adapter: Provider | Literal["evidence-v1"]
    cutoff: Instant

    @field_validator("cutoff", mode="before")
    @classmethod
    def parse_cutoff(cls, value: object) -> object:
        return datetime.fromisoformat(value) if isinstance(value, str) else value


def acquire_fixture(request: PreviewRequest) -> FixtureWindow | EvidenceWindow:
    """Keep the typed window and its provenance for downstream consumers."""
    if request.adapter == "evidence-v1":
        pack = FictionalEvidence.model_validate_json((_ROOT / "evidence-v1.json").read_bytes())
        window = pack.at(request.cutoff)
        if window.quarantined:
            raise ValidationError("Disputed evidence in acquisition preview.")
        return window
    market = FixtureMarket(_ROOT / _MARKETS[request.adapter], request.adapter)
    result = market.window(request.cutoff)
    if result.quarantined:
        raise ValidationError("Invalid market records in acquisition preview.")
    return result


def preview_acquisition(request: PreviewRequest) -> dict:
    window = acquire_fixture(request)
    if isinstance(window, FixtureWindow):
        counts = Counter(record.economics.kind for record in window.records)
        identity = (window.calendar_version, window.sessions,
                    [record.model_dump(mode="json") for record in window.records])
    else:
        counts = Counter(window.coverage)
        identity = [[row.model_dump(mode="json") for row in group] for group in window.reports]
    return {
        "adapter": request.adapter, "cutoff": request.cutoff, "data_class": "fictional",
        "provider_access": "unverified", "stored": False, "counts": dict(counts),
        "status": "validated" if counts.total() else "empty",
        "digest": market_digest(("acquisition-preview.v1", request.model_dump(mode="json"), identity)),
    }


class CollectionRunResult(_Record):
    scope_id: Digest
    adapter: Identifier
    adapter_version: Identifier
    cutoff: Instant
    status: Literal["committed", "already_committed", "quarantined_conflict"]
    cursor_advanced: bool
    cursor_seq: int
    window_digest: Digest
    admitted_count: int
    work_enqueued_count: int
    work_ids: tuple[Digest, ...] = ()
    quarantined_event_ids: tuple[Digest, ...] = ()


def _window_to_events(window: FixtureWindow | EvidenceWindow, cutoff: datetime) -> tuple[MarketEvent, ...]:
    events: list[MarketEvent] = []
    if isinstance(window, FixtureWindow):
        for obs in window.records:
            if obs.provenance.available_from >= cutoff:
                continue
            item = obs.economics
            observed = item.candle_at if isinstance(item, CandleRecord) else obs.provenance.published_at
            events.append(
                MarketEvent(
                    version="market-event.v1",
                    data_class="fictional",
                    observed_at=observed,
                    affected_ids=(item.isin,),
                    payload=obs,
                )
            )
    else:
        for group in window.reports:
            rev = group[0]
            if rev.available_from >= cutoff:
                continue
            observed = datetime.combine(rev.observation_date, time.min, tzinfo=IST)
            affected = ("GLOBAL",) if isinstance(rev.data, (Participant, Economic)) else (rev.data.issuer,)
            events.append(
                MarketEvent(
                    version="market-event.v1",
                    data_class="fictional",
                    observed_at=observed,
                    affected_ids=affected,
                    payload=rev,
                )
            )
    events.sort(key=lambda e: (e.delivery.available_from, e.delivery.received_at, e.delivery.source_id, e.delivery.event_id, e.delivery.revision))
    return tuple(events)


def collect_adapter_window(
    dsn: Database,
    scope: ReplayScope,
    request: PreviewRequest,
    *,
    events: Sequence[MarketEvent] | None = None,
    adapter_version: str = "v1",
    work_kind: Literal["impact", "risk"] = "impact",
    rule_version: str = "v1",
    expected_cadence_seconds: int = 900,
    max_age_seconds: int = 1200,
    before_cursor_commit: Callable[[], None] | None = None,
) -> CollectionRunResult:
    """Persist revisions, journal events, readiness receipts, and work items before committing the cursor."""
    if expected_cadence_seconds <= 0 or max_age_seconds <= 0:
        raise ValidationError("expected_cadence_seconds and max_age_seconds must be positive.")

    if events is not None:
        validated_events: list[MarketEvent] = []
        for raw_ev in events:
            ev = MarketEvent.model_validate_json(raw_ev.model_dump_json())
            if ev.delivery.available_from >= request.cutoff:
                continue
            validated_events.append(ev)
        validated_events.sort(
            key=lambda e: (e.delivery.available_from, e.delivery.received_at, e.delivery.source_id, e.delivery.event_id, e.delivery.revision)
        )
        batch_events = tuple(validated_events)
    else:
        window = acquire_fixture(request)
        batch_events = _window_to_events(window, request.cutoff)

    window_digest = market_digest((
        "collection-window.v1",
        scope.model_dump(mode="json"),
        request.adapter,
        adapter_version,
        request.cutoff.isoformat(),
        [(ev.event_id(scope), ev.content_hash) for ev in batch_events],
    ))

    # Phase 1: Reconcile existing cursor and persist revisions, journal events, readiness receipts, & event_work.
    admitted_count = 0
    work_ids: list[str] = []
    quarantined_ids: list[str] = []
    last_event_id: str | None = None
    last_revision_key: str | None = None
    last_receipt_at: datetime | None = None
    prior_cursor_seq = 0

    with transaction(dsn) as conn:
        scope.lock(conn)
        _, ctrl_state = replay_control(conn, scope)
        if ctrl_state != "running":
            raise IdempotencyConflictError("Replay scope is not running.")

        existing_cursor = conn.execute(
            """
            SELECT cursor_seq, window_digest, admitted_count, work_enqueued_count
            FROM research_v1.collection_cursors
            WHERE scope_id = %s AND adapter = %s AND adapter_version = %s AND cutoff = %s
            """,
            (scope.scope_id, request.adapter, adapter_version, request.cutoff),
        ).fetchone()
        if existing_cursor is not None:
            seq, saved_digest, saved_admitted, saved_work = existing_cursor
            if saved_digest != window_digest:
                raise IdempotencyConflictError("Conflicting collection window for an already committed cutoff.")
            return CollectionRunResult(
                scope_id=scope.scope_id,
                adapter=request.adapter,
                adapter_version=adapter_version,
                cutoff=request.cutoff,
                status="already_committed",
                cursor_advanced=False,
                cursor_seq=int(seq),
                window_digest=window_digest,
                admitted_count=int(saved_admitted),
                work_enqueued_count=int(saved_work),
            )

        latest_cursor = conn.execute(
            """
            SELECT cursor_seq, cutoff
            FROM research_v1.collection_cursors
            WHERE scope_id = %s AND adapter = %s AND adapter_version = %s
            ORDER BY cursor_seq DESC LIMIT 1
            """,
            (scope.scope_id, request.adapter, adapter_version),
        ).fetchone()
        if latest_cursor is not None:
            prior_cursor_seq = int(latest_cursor[0])
            if request.cutoff <= latest_cursor[1]:
                raise IdempotencyConflictError("Collection cutoff cannot precede or repeat a committed cursor.")

        queue = EventQueue(conn, scope)
        work_spec = WorkSpec(cutoff=request.cutoff, kind=work_kind, rule_version=rule_version)

        for ev in batch_events:
            d = ev.delivery
            event_id = ev.event_id(scope)
            content_hash = ev.content_hash
            revision_key = market_digest(("collection-revision.v1", event_id, content_hash))

            has_existing_conflict = conn.execute(
                """
                SELECT 1 FROM research_v1.collection_revisions
                WHERE scope_id = %s AND source_id = %s AND source_event_id = %s
                  AND revision = %s AND content_hash <> %s
                LIMIT 1
                """,
                (scope.scope_id, d.source_id, d.event_id, d.revision, content_hash),
            ).fetchone() is not None

            journal_receipt = append_event(conn, scope, ev)
            is_conflict = has_existing_conflict or journal_receipt.status == "conflict"

            conn.execute(
                """
                INSERT INTO research_v1.collection_revisions (
                    revision_key, scope_id, experiment_id, book_id, replay_id, calendar_version,
                    adapter, adapter_version, source_id, source_event_id, revision, data_class,
                    event_id, content_hash, observed_at, published_at, received_at, available_from,
                    quarantined, payload
                ) VALUES (
                    %(rev_key)s, %(scope_id)s, %(experiment_id)s, %(book_id)s, %(replay_id)s, %(calendar_version)s,
                    %(adapter)s, %(adapter_version)s, %(source_id)s, %(source_event_id)s, %(revision)s, %(data_class)s,
                    %(event_id)s, %(content_hash)s, %(observed_at)s, %(published_at)s, %(received_at)s, %(available_from)s,
                    %(quarantined)s, %(payload)s
                ) ON CONFLICT DO NOTHING
                """,
                {
                    **scope.model_dump(),
                    "rev_key": revision_key,
                    "scope_id": scope.scope_id,
                    "adapter": request.adapter,
                    "adapter_version": adapter_version,
                    "source_id": d.source_id,
                    "source_event_id": d.event_id,
                    "revision": d.revision,
                    "data_class": ev.data_class,
                    "event_id": event_id,
                    "content_hash": content_hash,
                    "observed_at": ev.observed_at,
                    "published_at": d.published_at,
                    "received_at": d.received_at,
                    "available_from": d.available_from,
                    "quarantined": is_conflict,
                    "payload": Jsonb(ev.model_dump(mode="json")),
                },
            )

            observed_stamp = max(d.available_from, d.received_at)
            conn.execute(
                """
                INSERT INTO research_v1.readiness_observations (
                    source_id, adapter_version, data_class, purpose, destination, observed_at,
                    source_ref, configured, authentication, permission, last_valid_receipt_at,
                    expected_cadence_seconds, max_age_seconds, coverage, failure_category
                ) VALUES (
                    %s, %s, %s, 'paper', 'local', %s,
                    %s, true, 'not_required', 'permitted', %s,
                    %s, %s, %s, %s
                ) ON CONFLICT DO NOTHING
                """,
                (
                    d.source_id,
                    adapter_version,
                    ev.data_class,
                    observed_stamp,
                    event_id,
                    None if is_conflict else d.received_at,
                    expected_cadence_seconds,
                    max_age_seconds,
                    "missing" if is_conflict else "complete",
                    "validation" if is_conflict else None,
                ),
            )

            if is_conflict:
                quarantined_ids.append(event_id)
                continue

            outcome = queue.submit_in(conn, ev, work_spec)
            if isinstance(outcome, Progress):
                work_ids.append(outcome.work_id)
            elif not isinstance(outcome, JournalOnly):
                raise ValidationError("Unexpected queue submission outcome.")

            admitted_count += 1
            last_event_id = event_id
            last_revision_key = revision_key
            last_receipt_at = d.received_at if last_receipt_at is None else max(last_receipt_at, d.received_at)

    if quarantined_ids:
        return CollectionRunResult(
            scope_id=scope.scope_id,
            adapter=request.adapter,
            adapter_version=adapter_version,
            cutoff=request.cutoff,
            status="quarantined_conflict",
            cursor_advanced=False,
            cursor_seq=prior_cursor_seq,
            window_digest=window_digest,
            admitted_count=admitted_count,
            work_enqueued_count=len(work_ids),
            work_ids=tuple(work_ids),
            quarantined_event_ids=tuple(quarantined_ids),
        )

    if before_cursor_commit is not None:
        before_cursor_commit()

    # Phase 2: Commit the monotonic collection cursor last.
    with transaction(dsn) as conn:
        scope.lock(conn)
        race_cursor = conn.execute(
            """
            SELECT cursor_seq, window_digest
            FROM research_v1.collection_cursors
            WHERE scope_id = %s AND adapter = %s AND adapter_version = %s AND cutoff = %s
            """,
            (scope.scope_id, request.adapter, adapter_version, request.cutoff),
        ).fetchone()
        if race_cursor is not None:
            if race_cursor[1] != window_digest:
                raise IdempotencyConflictError("Conflicting collection window for committed cursor.")
            return CollectionRunResult(
                scope_id=scope.scope_id,
                adapter=request.adapter,
                adapter_version=adapter_version,
                cutoff=request.cutoff,
                status="already_committed",
                cursor_advanced=False,
                cursor_seq=int(race_cursor[0]),
                window_digest=window_digest,
                admitted_count=admitted_count,
                work_enqueued_count=len(work_ids),
                work_ids=tuple(work_ids),
            )
        next_seq_row = conn.execute(
            """
            SELECT coalesce(max(cursor_seq), 0) + 1
            FROM research_v1.collection_cursors
            WHERE scope_id = %s AND adapter = %s AND adapter_version = %s
            """,
            (scope.scope_id, request.adapter, adapter_version),
        ).fetchone()
        assert next_seq_row is not None
        next_seq = int(next_seq_row[0])
        conn.execute(
            """
            INSERT INTO research_v1.collection_cursors (
                scope_id, experiment_id, book_id, replay_id, calendar_version,
                adapter, adapter_version, cursor_seq, cutoff, window_digest,
                last_event_id, last_revision_key, last_receipt_at,
                admitted_count, work_enqueued_count
            ) VALUES (
                %(scope_id)s, %(experiment_id)s, %(book_id)s, %(replay_id)s, %(calendar_version)s,
                %(adapter)s, %(adapter_version)s, %(cursor_seq)s, %(cutoff)s, %(window_digest)s,
                %(last_event_id)s, %(last_revision_key)s, %(last_receipt_at)s,
                %(admitted_count)s, %(work_enqueued_count)s
            )
            """,
            {
                **scope.model_dump(),
                "scope_id": scope.scope_id,
                "adapter": request.adapter,
                "adapter_version": adapter_version,
                "cursor_seq": next_seq,
                "cutoff": request.cutoff,
                "window_digest": window_digest,
                "last_event_id": last_event_id,
                "last_revision_key": last_revision_key,
                "last_receipt_at": last_receipt_at,
                "admitted_count": admitted_count,
                "work_enqueued_count": len(work_ids),
            },
        )
    return CollectionRunResult(
        scope_id=scope.scope_id,
        adapter=request.adapter,
        adapter_version=adapter_version,
        cutoff=request.cutoff,
        status="committed",
        cursor_advanced=True,
        cursor_seq=next_seq,
        window_digest=window_digest,
        admitted_count=admitted_count,
        work_enqueued_count=len(work_ids),
        work_ids=tuple(work_ids),
    )
