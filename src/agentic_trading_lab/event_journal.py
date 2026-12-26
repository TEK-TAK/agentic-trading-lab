"""Immutable fictional deliveries. Callers own the transaction and the simulated cutoff."""

from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal, Self

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, field_validator, model_validator

from .evidence_records import Economic, EvidenceRevision, EvidenceWindow, FictionalEvidence, Ownership, Participant
from .market import market_digest, market_json
from .market_records import CandleRecord, CorporateActionRecord, ListingRecord, Observation, Provenance
from .research_contracts import Digest, Identifier, Instant, _Record
from .simulator import IdempotencyConflictError, ValidationError


class ReplayScope(_Record):
    experiment_id: Identifier
    book_id: Identifier
    replay_id: Identifier
    calendar_version: Identifier

    @property
    def scope_id(self) -> str:
        return market_digest(("replay.v1", self.model_dump()))

    def lock(self, conn: psycopg.Connection) -> None:
        # Serialize changes to visible evidence and control generations with publication.
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (self.scope_id,))


class MarketEvent(_Record):
    version: Literal["market-event.v1"]
    data_class: Literal["fictional"]
    observed_at: Instant
    affected_ids: tuple[Identifier, ...] = Field(min_length=1)
    payload: EvidenceRevision | Observation

    @property
    def delivery(self) -> EvidenceRevision | Provenance:
        return self.payload.provenance if isinstance(self.payload, Observation) else self.payload

    @field_validator("affected_ids")
    @classmethod
    def canonical_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(values)) != len(values):
            raise ValueError("Duplicate affected identity.")
        return tuple(sorted(values))

    @model_validator(mode="after")
    def validate_event(self) -> Self:
        delivery = self.delivery
        if not self.observed_at <= delivery.published_at <= delivery.received_at:
            raise ValueError("Expected observation, publication and receipt in chronological order.")
        if isinstance(self.payload, Observation):
            self.payload.check_price_time()
            if self.payload.economics.isin not in self.affected_ids:
                raise ValueError("Missing affected security.")
        else:
            if not self.payload.registered:
                raise ValueError("A suggested source cannot publish market events.")
            if isinstance(self.payload.data, Participant) and self.affected_ids != ("GLOBAL",):
                raise ValueError("Aggregate flows must remain GLOBAL.")
        return self

    def event_id(self, scope: ReplayScope) -> str:
        d = self.delivery
        if isinstance(d, Provenance) and d.calendar_version != scope.calendar_version:
            raise ValidationError("Market observation belongs to another calendar.")
        return market_digest((self.version, scope.model_dump(), d.source_id, d.event_id, d.revision))

    @property
    def content_hash(self) -> str:
        # Arrival metadata belongs to the first accepted delivery, not the publisher's content.
        payload = self.payload.model_dump(mode="json")
        source = payload["provenance"] if isinstance(self.payload, Observation) else payload
        del source["received_at"], source["available_from"]
        return market_digest((self.version, self.data_class, self.observed_at, self.affected_ids, payload))

    @property
    def subject(self) -> tuple:
        """A correction may change the value, not the series or subject it describes."""
        row = self.payload
        if isinstance(row, Observation):
            item = row.economics
            identity = self.affected_ids, row.provenance.provider_key, item.kind, item.isin
            if isinstance(item, CorporateActionRecord):
                return *identity, item.action_id
            if isinstance(item, ListingRecord):
                return *identity, item.venue, item.issuer_id, item.valid_from
            if isinstance(item, CandleRecord):
                return *identity, item.venue, item.interval, item.candle_at
            return *identity, item.venue, item.session
        data = row.data
        key = self.affected_ids, row.origin_id, row.observation_date, data.family, data.issuer
        if isinstance(data, Economic):
            return *key, data.series_id, data.unit
        if isinstance(data, Participant):
            return *key, data.group
        if isinstance(data, Ownership):
            return *key, data.holder
        return key


class JournalReceipt(_Record):
    event_id: Digest
    content_hash: Digest
    status: Literal["inserted", "duplicate", "conflict"]


def append_event(conn: psycopg.Connection, scope: ReplayScope, event: MarketEvent) -> JournalReceipt:
    """Keep disputed variants for audit without changing the existing source revision."""
    event = MarketEvent.model_validate_json(event.model_dump_json())
    d = event.delivery
    event_id, digest = event.event_id(scope), event.content_hash
    with conn.transaction():
        scope.lock(conn)
        inserted = conn.execute("""
            INSERT INTO research_v1.market_events (
                experiment_id, book_id, replay_id, calendar_version, source_id, source_event_id, revision,
                event_id, content_hash, observed_at, published_at, received_at, available_from, envelope
            ) VALUES (
                %(experiment_id)s, %(book_id)s, %(replay_id)s, %(calendar_version)s,
                %(source)s, %(source_event)s, %(revision)s, %(id)s, %(hash)s,
                %(observed)s, %(published)s, %(received)s, %(available)s, %(envelope)s
            ) ON CONFLICT (event_id, content_hash) DO NOTHING RETURNING event_id
        """, {
            **scope.model_dump(), "source": d.source_id, "source_event": d.event_id, "revision": d.revision,
            "id": event_id, "hash": digest, "observed": event.observed_at, "published": d.published_at,
            "received": d.received_at, "available": d.available_from, "envelope": Jsonb(event.model_dump(mode="json")),
        }).fetchone()
        conflict = conn.execute("""
            SELECT 1 FROM research_v1.market_events WHERE event_id=%s AND content_hash<>%s LIMIT 1
        """, (event_id, digest)).fetchone()
    return JournalReceipt(event_id=event_id, content_hash=digest,
                          status="conflict" if conflict else "inserted" if inserted else "duplicate")


@dataclass(frozen=True)
class JournalWindow:
    scope: ReplayScope
    cutoff: datetime
    history: tuple[MarketEvent, ...]
    observations: tuple[Observation, ...]
    evidence: EvidenceWindow
    quarantined: tuple[MarketEvent, ...]

    @property
    def snapshot_id(self) -> str:
        return market_digest(("market-window.v1", self.scope.model_dump(), self.cutoff,
                              [event.model_dump(mode="json") for event in self.history]))


def read_window(conn: psycopg.Connection, scope: ReplayScope, cutoff: datetime) -> JournalWindow:
    """Select by replay time, never by import time or the latest revision in the database."""
    if cutoff.utcoffset() is None:
        raise ValidationError("A timezone-aware market cutoff is required.")
    cutoff = cutoff.astimezone(UTC)
    rows = conn.execute("""
        SELECT event_id, content_hash, envelope FROM research_v1.market_events
        WHERE experiment_id=%(experiment_id)s AND book_id=%(book_id)s
          AND replay_id=%(replay_id)s AND calendar_version=%(calendar_version)s
          AND available_from < %(cutoff)s
        ORDER BY source_id, source_event_id, revision, content_hash
    """, {**scope.model_dump(), "cutoff": cutoff})
    history = []
    streams: dict[tuple[str, str], list[MarketEvent]] = defaultdict(list)
    for event_id, digest, envelope in rows:
        event = MarketEvent.model_validate_json(market_json(envelope))
        if event.event_id(scope) != event_id or event.content_hash != digest or event.delivery.available_from >= cutoff:
            raise IdempotencyConflictError("Stored event differs from its scoped identity.")
        history.append(event)
        streams[event.delivery.source_id, event.delivery.event_id].append(event)

    rejected: list[MarketEvent] = []
    observations: list[Observation] = []
    evidence: list[EvidenceRevision] = []
    for versions in streams.values():
        latest = versions[-1]
        # A correction may arrive out of order. Do not use it without its full unambiguous lineage.
        bad = next((item.delivery.revision for i, item in enumerate(versions, 1)
                    if item.delivery.revision != i or item.subject != versions[0].subject), None)
        if bad is not None:
            rejected.extend(item for item in versions if item.delivery.revision >= bad)
            continue
        if isinstance(latest.payload, Observation):
            action = latest.payload.economics
            if isinstance(action, CorporateActionRecord) and action.effective_at >= cutoff:
                continue
            observations.append(latest.payload)
        else:
            evidence.append(latest.payload)
    selected = FictionalEvidence(data_class="fictional", records=tuple(evidence)).at(cutoff)
    disputed = set(selected.quarantined)
    rejected.extend(event for event in history if event.payload in disputed)
    selected = replace(selected, quarantined=tuple(item.payload for item in rejected
                                                  if isinstance(item.payload, EvidenceRevision)))
    return JournalWindow(scope, cutoff, tuple(history), tuple(observations), selected, tuple(rejected))


def select_eligible_event(
    conn: psycopg.Connection, scope: ReplayScope, cutoff: datetime, event_id: str, content_hash: str,
) -> MarketEvent | None:
    """Resolve eligibility of one stored delivery without deserializing unrelated streams in large scopes."""
    if cutoff.utcoffset() is None:
        raise ValidationError("A timezone-aware market cutoff is required.")
    cutoff_utc = cutoff.astimezone(UTC)
    target_row = conn.execute("""
        SELECT source_id, source_event_id, available_from, envelope
        FROM research_v1.market_events
        WHERE event_id=%(event_id)s AND content_hash=%(content_hash)s
          AND experiment_id=%(experiment_id)s AND book_id=%(book_id)s
          AND replay_id=%(replay_id)s AND calendar_version=%(calendar_version)s
    """, {**scope.model_dump(), "event_id": event_id, "content_hash": content_hash}).fetchone()
    if target_row is None or target_row[2] >= cutoff_utc:
        return None

    target = MarketEvent.model_validate_json(market_json(target_row[3]))
    if target.event_id(scope) != event_id or target.content_hash != content_hash:
        raise IdempotencyConflictError("Stored event differs from its scoped identity.")

    if isinstance(target.payload, Observation):
        rows = conn.execute("""
            SELECT event_id, content_hash, envelope FROM research_v1.market_events
            WHERE experiment_id=%(experiment_id)s AND book_id=%(book_id)s
              AND replay_id=%(replay_id)s AND calendar_version=%(calendar_version)s
              AND source_id=%(src)s AND source_event_id=%(sev)s
              AND available_from < %(cutoff)s
            ORDER BY source_id, source_event_id, revision, content_hash
        """, {**scope.model_dump(), "src": target_row[0], "sev": target_row[1], "cutoff": cutoff_utc}).fetchall()
    else:
        ev_rev: EvidenceRevision = target.payload
        is_news = ev_rev.data.family == "news"
        issuer = ev_rev.data.issuer
        news_union = """
                UNION
                SELECT source_id, source_event_id
                FROM research_v1.market_events
                WHERE experiment_id=%(experiment_id)s AND book_id=%(book_id)s
                  AND replay_id=%(replay_id)s AND calendar_version=%(calendar_version)s
                  AND envelope#>>'{payload,data,family}' = 'news'
                  AND envelope#>>'{payload,data,issuer}' = %(issuer)s
                  AND available_from < %(cutoff)s
        """ if is_news else ""
        rows = conn.execute(f"""
            WITH related_streams AS (
                SELECT source_id, source_event_id
                FROM research_v1.market_events
                WHERE experiment_id=%(experiment_id)s AND book_id=%(book_id)s
                  AND replay_id=%(replay_id)s AND calendar_version=%(calendar_version)s
                  AND source_id=%(src)s AND source_event_id=%(sev)s
                  AND available_from < %(cutoff)s
                UNION
                SELECT source_id, source_event_id
                FROM research_v1.market_events
                WHERE experiment_id=%(experiment_id)s AND book_id=%(book_id)s
                  AND replay_id=%(replay_id)s AND calendar_version=%(calendar_version)s
                  AND (envelope->'payload'->>'origin_id') = %(origin_id)s
                  AND available_from < %(cutoff)s
                {news_union}
            )
            SELECT m.event_id, m.content_hash, m.envelope
            FROM research_v1.market_events m
            JOIN related_streams r
              ON m.source_id = r.source_id AND m.source_event_id = r.source_event_id
            WHERE m.experiment_id=%(experiment_id)s AND m.book_id=%(book_id)s
              AND m.replay_id=%(replay_id)s AND m.calendar_version=%(calendar_version)s
              AND m.available_from < %(cutoff)s
            ORDER BY m.source_id, m.source_event_id, m.revision, m.content_hash
        """, {
            **scope.model_dump(),
            "src": target_row[0],
            "sev": target_row[1],
            "origin_id": ev_rev.origin_id,
            "issuer": issuer,
            "cutoff": cutoff_utc,
        }).fetchall()

    history: list[MarketEvent] = []
    streams: dict[tuple[str, str], list[MarketEvent]] = defaultdict(list)
    for r_eid, r_digest, r_env in rows:
        ev = MarketEvent.model_validate_json(market_json(r_env))
        if ev.event_id(scope) != r_eid or ev.content_hash != r_digest or ev.delivery.available_from >= cutoff_utc:
            raise IdempotencyConflictError("Stored event differs from its scoped identity.")
        history.append(ev)
        streams[ev.delivery.source_id, ev.delivery.event_id].append(ev)

    observations: list[Observation] = []
    evidence: list[EvidenceRevision] = []
    for versions in streams.values():
        latest = versions[-1]
        bad = next((item.delivery.revision for i, item in enumerate(versions, 1)
                    if item.delivery.revision != i or item.subject != versions[0].subject), None)
        if bad is not None:
            continue
        if isinstance(latest.payload, Observation):
            action = latest.payload.economics
            if isinstance(action, CorporateActionRecord) and action.effective_at >= cutoff_utc:
                continue
            observations.append(latest.payload)
        else:
            evidence.append(latest.payload)

    if isinstance(target.payload, Observation):
        return target if target.payload in observations else None

    selected = FictionalEvidence(data_class="fictional", records=tuple(evidence)).at(cutoff)
    for group in selected.reports:
        if target.payload in group:
            return next(e for e in history if e.payload == group[0])
    return None

