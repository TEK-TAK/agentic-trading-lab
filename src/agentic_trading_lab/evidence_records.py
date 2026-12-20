"""Dated, local-only research inputs for the fictional market fixtures."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import Field, model_validator

from .market import Fact, FactKind, market_digest
from .market_records import Delivery, IST
from .research_contracts import Identifier, Text, _Record
from .simulator import ValidationError

Family = Literal["filing", "news", "ownership", "participant", "economic"]
_SOURCES: dict[Family, tuple[str, ...]] = {
    "filing": ("fixture-exchange",),
    "news": ("fixture-wire", "fixture-daily", "fixture-report"),
    "ownership": ("fixture-exchange",),
    "participant": ("fixture-flows",),
    "economic": ("fixture-statistics",),
}


class Filing(_Record):
    family: Literal["filing"]
    issuer: Text
    text: Text


class News(_Record):
    family: Literal["news"]
    issuer: Text
    headline: Text


class Ownership(_Record):
    family: Literal["ownership"]
    issuer: Text
    holder: Text
    stake_pct: Decimal = Field(ge=0, le=100)


class Participant(_Record):
    family: Literal["participant"]
    issuer: Literal["GLOBAL"]
    group: Literal["FII", "FPI", "DII", "FII_FPI", "FII_DII"]
    status: Literal["provisional", "final"]
    net_inr_crore: Decimal


class Economic(_Record):
    family: Literal["economic"]
    issuer: Literal["GLOBAL"]
    series_id: Identifier
    value: Decimal | None
    unit: Text


class EvidenceRevision(Delivery):
    source_id: Identifier
    origin_id: Identifier
    observation_date: date
    supersedes_revision: int | None = None
    data: Annotated[Filing | News | Ownership | Participant | Economic, Field(discriminator="family")]

    @model_validator(mode="after")
    def validate_revision(self) -> Self:
        if self.supersedes_revision != (self.revision - 1 if self.revision > 1 else None):
            raise ValueError("A correction must identify its preceding revision.")
        if self.received_at < self.published_at or self.observation_date > self.published_at.astimezone(IST).date():
            raise ValueError("Inconsistent observation, publication or receipt date.")
        if isinstance(self.data, (Filing, Ownership)) and self.data.issuer == "GLOBAL":
            raise ValueError("A company disclosure must identify its issuer.")
        return self

    @property
    def content_hash(self) -> str:
        return market_digest((self.origin_id, self.observation_date, self.data.model_dump(mode="json")))

    @property
    def identity(self) -> tuple[str, str, int]:
        return self.source_id, self.event_id, self.revision

    @property
    def registered(self) -> bool:
        return self.source_id in _SOURCES[self.data.family]

    @property
    def report_key(self) -> tuple[str, ...]:
        if isinstance(self.data, News):
            headline = " ".join(self.data.headline.casefold().split())
            return ("news", self.data.issuer, self.observation_date.isoformat(), headline)
        return self.data.family, self.origin_id

    def description(self) -> tuple[FactKind, str]:
        item = self.data
        if isinstance(item, Filing):
            return "filing", item.text
        if isinstance(item, News):
            return "news", " ".join(item.headline.split())
        if isinstance(item, Ownership):
            return "ownership", f"{item.holder} stake at {self.observation_date}: {item.stake_pct}%."
        if isinstance(item, Participant):
            kind: FactKind = "participant" if item.status == "provisional" else "participant_final"
            return kind, (f"{item.group} market aggregate ({item.status}) for {self.observation_date}: "
                          f"INR {item.net_inr_crore} crore net.")
        return "macro", f"{item.series_id} for {self.observation_date}: {item.value} {item.unit}."


class SourceSuggestion(_Record):
    family: Family
    source_id: Identifier


@dataclass(frozen=True)
class EvidenceWindow:
    cutoff: datetime
    reports: tuple[tuple[EvidenceRevision, ...], ...]
    quarantined: tuple[EvidenceRevision, ...]
    suggestions: tuple[SourceSuggestion, ...]

    @property
    def coverage(self) -> dict[Family, int]:
        return {family: sum(group[0].data.family == family for group in self.reports) for family in _SOURCES}

    @property
    def exceptions(self) -> tuple[str, ...]:
        affected = sorted({row.data.family for row in self.quarantined})
        return tuple(f"{family}: quarantined evidence" for family in affected) + tuple(
            f"{s.family}: suggested source {s.source_id} not enabled" for s in self.suggestions
        )

    @property
    def publications(self) -> tuple[Fact, ...]:
        # The scanner folds identical document revisions and retains alternate publication references.
        facts = []
        for group in self.reports:
            original = group[0]
            kind, text = original.description()
            document = "EV-" + market_digest((original.data.family, original.origin_id))
            for row in group:
                facts.append(Fact(
                    original.data.issuer, document, original.revision, kind, text,
                    f"{row.source_id}:{row.event_id}", row.published_at, row.received_at, row.available_from,
                ))
        return tuple(facts)


class FictionalEvidence(_Record):
    data_class: Literal["fictional"]
    records: tuple[EvidenceRevision, ...]
    suggestions: tuple[SourceSuggestion, ...] = ()

    def at(self, cutoff: datetime) -> EvidenceWindow:
        if cutoff.utcoffset() is None:
            raise ValidationError("Evidence cutoff requires a timezone.")
        suggestions = set(self.suggestions)
        deliveries: dict[tuple[str, str, int], list[EvidenceRevision]] = defaultdict(list)
        rejected: set[EvidenceRevision] = set()
        for row in self.records:
            if row.available_from >= cutoff:
                continue
            if not row.registered:
                suggestions.add(SourceSuggestion(family=row.data.family, source_id=row.source_id))
                continue
            deliveries[row.identity].append(row)

        by_origin: dict[str, list[EvidenceRevision]] = defaultdict(list)
        for copies in deliveries.values():
            if len({(row.content_hash, row.published_at) for row in copies}) != 1:
                rejected.update(copies)
            for row in copies:
                by_origin[row.origin_id].append(row)
        grouped: dict[tuple[str, ...], list[EvidenceRevision]] = defaultdict(list)
        for origin, revisions in sorted(by_origin.items()):
            latest = max(row.revision for row in revisions)
            current = [row for row in revisions if row.revision == latest and row not in rejected]
            if not current:
                continue
            first = current[0]
            scope = {(row.data.family, row.data.issuer, row.observation_date) for row in revisions}
            # Different publishers can reformat a headline, but one publisher cannot
            # change the payload of an already delivered revision (checked above).
            contents = {row.report_key if isinstance(row.data, News) else row.content_hash for row in current}
            if len(scope) != 1 or len(contents) != 1:
                rejected.update(current)
                continue
            if isinstance(first.data, Economic) and first.data.value is None:
                rejected.update(current)
                continue
            unique = {}
            for row in sorted(current, key=lambda r: (r.received_at, r.available_from)):
                unique.setdefault(row.identity, row)
            grouped[first.report_key].extend(unique.values())

        reports = tuple(
            tuple(sorted(grouped[key], key=lambda row: (row.available_from, row.published_at, row.identity)))
            for key in sorted(grouped)
        )
        return EvidenceWindow(
            cutoff, reports,
            tuple(sorted(rejected, key=lambda r: (r.identity, r.content_hash, r.published_at,
                                                  r.received_at, r.available_from))),
            tuple(sorted(suggestions, key=lambda s: (s.family, s.source_id))),
        )
