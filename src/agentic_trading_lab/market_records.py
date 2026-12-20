"""Provider-neutral cash-equity records and local fictional snapshot adapters."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
import sysconfig
from typing import TYPE_CHECKING, Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo

from pydantic import Field, TypeAdapter, ValidationError as SchemaError, model_validator

from .market import Fact, Listing, MarketDay, Security, market_digest, market_json
from .market_observations import Bar, BarSeries, Split, Vintage
from .market_snapshot import ListingPeriod, MarketBatch, SourcePolicy, Universe
from .research_contracts import Digest, FamilyCoverage, Identifier, Instant, Text, _Record
from .retrieval import session_cutoff_ist
from .simulator import Opening, ValidationError

if TYPE_CHECKING:
    from .evidence_records import EvidenceWindow

IST = ZoneInfo("Asia/Kolkata")
Price = Annotated[Decimal, Field(gt=0)]
Provider = Literal["upstox-shaped-v1", "generic-v1"]


def research_fixture_dir() -> Path:
    """Use checkout fixtures for src imports and wheel data for installed workers."""
    package_root = Path(__file__).resolve().parents[1]
    if package_root.name == "src" and (package_root.parent / "pyproject.toml").is_file():
        return package_root.parent / "fixtures" / "research-to-paper"
    return Path(sysconfig.get_path("data")) / "share" / "agentic-trading-lab" / "research-to-paper"


class ListingIdentity(_Record):
    isin: Identifier
    venue: Literal["NSE", "BSE"]


class ListingRecord(ListingIdentity):
    kind: Literal["listing"]
    issuer_id: Identifier
    industry: Text
    liquidity: int = Field(ge=0)
    cost_inr: int | None = Field(ge=0)
    symbol: Text
    series: Identifier
    valid_from: date
    valid_until: date | None

    @model_validator(mode="after")
    def check_period(self) -> Self:
        if self.valid_until is not None and self.valid_until <= self.valid_from:
            raise ValueError("Empty listing period.")
        return self

    def active(self, session: date) -> bool:
        return self.valid_from <= session and (self.valid_until is None or session < self.valid_until)


class CandleRecord(ListingIdentity):
    kind: Literal["candle"]
    session: date
    candle_at: Instant
    interval: Literal["1m", "5m", "15m", "30m", "60m", "1d"]
    currency: Literal["INR"]
    volume_unit: Literal["shares"]
    opening_basis: Literal["official_open", "interval_open"]
    opening: Price
    high: Price
    low: Price
    close: Price
    volume: int = Field(ge=0)

    @model_validator(mode="after")
    def check_bar(self) -> Self:
        if self.candle_at.astimezone(IST).date() != self.session:
            raise ValueError("Candle timestamp outside the declared session.")
        if (self.interval == "1d") != (self.opening_basis == "official_open"):
            raise ValueError("Opening definition inconsistent with candle interval.")
        if not (self.low <= self.opening <= self.high and self.low <= self.close <= self.high):
            raise ValueError("Invalid OHLC range.")
        return self


class CorporateActionRecord(_Record):
    kind: Literal["split"]
    isin: Identifier
    action_id: Identifier
    effective_at: Instant
    factor: int = Field(ge=2)


class OpeningRecord(ListingIdentity):
    kind: Literal["opening"]
    session: date
    currency: Literal["INR"]
    opening_basis: Literal["official_open"]
    price: Price
    capacity: int = Field(ge=0)
    comparable: bool


Economics = Annotated[ListingRecord | CandleRecord | CorporateActionRecord | OpeningRecord,
                      Field(discriminator="kind")]
_ECONOMICS = TypeAdapter(Economics)


class Delivery(_Record):
    event_id: Identifier
    revision: int = Field(ge=1)
    published_at: Instant
    received_at: Instant
    available_from: Instant

    @model_validator(mode="after")
    def check_availability(self) -> Self:
        if self.available_from < max(self.published_at, self.received_at):
            raise ValueError("Availability precedes publication or receipt.")
        return self


class Provenance(Delivery):
    data_class: Literal["fictional"]
    source_id: Provider
    provider_key: Text
    calendar_version: Identifier
    payload_hash: Digest

    def vintage(self, source: str) -> Vintage:
        return Vintage(source, self.revision, self.published_at, self.received_at, self.available_from)


class Observation(_Record):
    economics: Economics
    provenance: Provenance

    def check_price_time(self) -> None:
        item = self.economics
        if isinstance(item, (CandleRecord, OpeningRecord)):
            if self.provenance.published_at < session_cutoff_ist(item.session.isoformat(), "09:15"):
                raise ValueError("Price published before the session opened.")
            if isinstance(item, CandleRecord) and self.provenance.published_at < item.candle_at:
                raise ValueError("Candle published before its timestamp.")


class _Fixture(_Record):
    data_class: Literal["fictional"]
    source_id: Provider
    calendar_version: Identifier
    sessions: tuple[date, ...]
    records: tuple[Any, ...]

    @model_validator(mode="after")
    def check_calendar(self) -> Self:
        if not self.sessions or self.sessions != tuple(sorted(set(self.sessions))):
            raise ValueError("Expected a strictly ordered session calendar.")
        return self


def _upstox_fields(data: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Decode fixture payloads only; timing and quote semantics come from explicit evidence."""
    fields = data.copy()
    kind = fields["kind"]
    if kind == "split":
        return fields["isin"], fields
    key = fields.pop("instrument_key")
    if not isinstance(key, str) or key.count("|") != 1:
        raise ValueError("Invalid instrument key.")
    segment, isin = key.split("|")
    venue = {"NSE_EQ": "NSE", "BSE_EQ": "BSE"}[segment]
    if fields.get("isin", isin) != isin or fields.get("venue", venue) != venue:
        raise ValueError("Instrument identity mismatch.")
    if kind == "listing":
        if fields.pop("segment") != segment or fields.get("isin") != isin:
            raise ValueError("Instrument identity mismatch.")
        fields["symbol"] = fields.pop("trading_symbol")
    elif kind == "candle":
        candle = fields.pop("candle")
        if not isinstance(candle, list) or len(candle) not in (6, 7):
            raise ValueError("Invalid candle array.")
        names = ("candle_at", "opening", "high", "low", "close", "volume")
        fields.update(zip(names, candle[:6], strict=True))
        unit = {"days": "d", "minutes": "m"}[fields.pop("unit")]
        fields["interval"] = f"{fields['interval']}{unit}"
    elif kind == "opening":
        quote = fields.pop("ohlc")
        if not isinstance(quote, dict):
            raise ValueError("Expected OHLC object.")
        fields["price"] = quote["open"]
    return key, {**fields, "isin": isin, "venue": venue}


def _normalize(fixture: _Fixture, row: object, cutoff: datetime) -> Observation | None:
    if not isinstance(row, dict):
        raise ValueError("Expected an observation object.")
    metadata = row.copy()
    data = metadata.pop("data", None)
    delivery = Delivery.model_validate_json(market_json(metadata))
    if delivery.available_from >= cutoff:
        return None
    if not isinstance(data, dict):
        raise ValueError("Expected a record object.")
    if fixture.source_id == "upstox-shaped-v1":
        key, fields = _upstox_fields(data)
    else:
        fields = data.copy()
        key = fields.pop("provider_key")
    if fields.get("kind") == "opening" and fields.get("opening_basis") != "official_open":
        raise ValueError("Unverified opening definition.")
    economics = _ECONOMICS.validate_json(market_json(fields))
    provenance = Provenance(
        **delivery.model_dump(), data_class=fixture.data_class, source_id=fixture.source_id,
        calendar_version=fixture.calendar_version, provider_key=key, payload_hash=market_digest(data),
    )
    if isinstance(economics, (CandleRecord, OpeningRecord)) and economics.session not in fixture.sessions:
        raise ValueError("Outside the declared calendar.")
    record = Observation(economics=economics, provenance=provenance)
    record.check_price_time()
    return record


@dataclass(frozen=True)
class FixtureWindow:
    calendar_version: str
    sessions: tuple[date, ...]
    records: tuple[Observation, ...]
    quarantined: tuple[str, ...]

    def opening_quotes(self, session: date) -> dict[tuple[str, str], Opening]:
        if self.quarantined:
            raise ValidationError("Cannot supply opening quotes from a quarantined window.")
        quotes = {}
        for row in self.records:
            item = row.economics
            if isinstance(item, OpeningRecord) and item.session == session:
                key = item.isin, item.venue
                if key in quotes:
                    raise ValidationError("Ambiguous official opening.")
                quotes[key] = Opening(row.provenance.available_from, item.price, item.capacity, item.comparable)
        return quotes


@dataclass(frozen=True)
class FixtureMarket:
    """Opt-in MarketSnapshotPort. No file access during permission preflight."""

    path: Path
    provider: Provider
    facts: tuple[Fact, ...] = ()
    evidence: "EvidenceWindow | None" = None

    def __post_init__(self) -> None:
        if self.facts and self.evidence is not None:
            raise ValidationError("Use one evidence window or the original facts, not both.")

    @property
    def _publications(self) -> tuple[Fact, ...]:
        return self.evidence.publications if self.evidence is not None else self.facts

    @property
    def source(self) -> SourcePolicy:
        kinds = {fact.kind for fact in self._publications}
        return SourcePolicy(
            source_id=self.provider, batch_id=f"{self.provider}-fixture", data_class="fictional",
            permitted_uses=("paper",), expires_at=None, universe="fixed sample: adapter fixtures",
            coverage=FamilyCoverage(
                market="partial", participants="partial" if kinds & {"participant", "participant_final"} else "missing",
                company="partial" if "filing" in kinds else "missing",
                macro="partial" if "macro" in kinds else "missing",
            ),
        )

    def window(self, cutoff: datetime) -> FixtureWindow:
        if cutoff.utcoffset() is None:
            raise ValidationError("An aware fixture cutoff is required.")
        try:
            fixture = _Fixture.model_validate_json(self.path.read_bytes())
        except SchemaError as exc:
            raise ValidationError("Incompatible fictional market fixture.") from exc
        if fixture.source_id != self.provider:
            raise ValidationError("Fixture does not match the selected adapter.")
        issues = []
        revisions: dict[tuple[str, int], Observation] = {}
        for index, row in enumerate(fixture.records):
            try:
                record = _normalize(fixture, row, cutoff)
            except (KeyError, TypeError, SchemaError):
                issues.append(f"{self.provider} row {index}: incompatible record")
                continue
            except ValueError as exc:
                issues.append(f"{self.provider} row {index}: {exc}")
                continue
            if record is None:
                continue
            p = record.provenance
            revision_key = p.event_id, p.revision
            prior = revisions.get(revision_key)
            if prior is not None:
                if (p.payload_hash, p.published_at) != (prior.provenance.payload_hash, prior.provenance.published_at):
                    raise ValidationError("Conflicting source event revision.")
                if (prior.provenance.received_at == p.received_at
                        and prior.provenance.available_from != p.available_from):
                    raise ValidationError("Conflicting availability for one receipt.")
                if prior.provenance.received_at <= p.received_at:
                    continue
            revisions[revision_key] = record
        latest = {event: revisions[event, revision] for event, revision in sorted(revisions)}
        listings = [(row.provenance.provider_key, row.economics) for row in latest.values()
                    if isinstance(row.economics, ListingRecord)]
        issuers: dict[str, str] = {}
        for index, (key, listing) in enumerate(listings):
            if issuers.setdefault(listing.isin, listing.issuer_id) != listing.issuer_id:
                raise ValidationError("Inconsistent issuer for one ISIN.")
            for other_key, other in listings[:index]:
                if other.venue != listing.venue:
                    continue
                if not (other.active(listing.valid_from) or listing.active(other.valid_from)):
                    continue
                if (key == other_key or listing.isin == other.isin
                        or (listing.symbol, listing.series) == (other.symbol, other.series)):
                    raise ValidationError("Ambiguous dated listing.")
        accepted = []
        for record in latest.values():
            item, p = record.economics, record.provenance
            if not isinstance(item, ListingRecord):
                day = item.effective_at.astimezone(IST).date() if isinstance(item, CorporateActionRecord) else item.session
                if not any(listing.isin == item.isin and listing.active(day)
                           and (isinstance(item, CorporateActionRecord)
                                or (listing.venue == item.venue and key == p.provider_key))
                           for key, listing in listings):
                    issues.append(f"{self.provider} {p.event_id}: no unique dated listing")
                    continue
            accepted.append(record)
        return FixtureWindow(fixture.calendar_version, fixture.sessions, tuple(accepted), tuple(issues))

    def read(self, session: str) -> MarketBatch:
        cutoff = session_cutoff_ist(session, "09:00")
        if self.evidence is not None and self.evidence.cutoff != cutoff:
            raise ValidationError("Evidence window must match the decision cutoff.")
        window = self.window(cutoff)
        if window.quarantined:
            raise ValidationError("Cannot screen a quarantined window.")
        day = cutoff.date()
        if day not in window.sessions[1:-1]:
            raise ValidationError("Expected a calendar session with both neighbours.")
        i = window.sessions.index(day)
        previous = window.sessions[i - 1]
        periods = []
        series = []
        for row in window.records:
            item = row.economics
            if not isinstance(item, ListingRecord) or not item.active(day):
                continue
            security = Security(item.isin, item.issuer_id, item.industry, item.cost_inr)
            listing = Listing(security, item.venue, item.liquidity, row.provenance.available_from)
            periods.append(ListingPeriod(listing, item.symbol, item.series, item.valid_from, item.valid_until))
            bars = []
            actions = []
            start = item.valid_from
            for other in window.records:
                event, p = other.economics, other.provenance
                if event.isin != item.isin:
                    continue
                if isinstance(event, ListingRecord) and event.venue == item.venue:
                    start = min(start, event.valid_from)
                if isinstance(event, CorporateActionRecord) and event.effective_at < cutoff:
                    actions.append(Split(p.vintage(event.action_id), event.effective_at, event.factor))
                if (isinstance(event, CandleRecord) and event.venue == item.venue
                        and event.interval == "1d" and event.session < day):
                    bars.append(Bar(event.session, p.vintage(p.source_id), event.opening,
                                    event.high, event.low, event.close, event.volume))
            if start <= previous:
                series.append(BarSeries(item.isin, item.venue, max(start, window.sessions[0]),
                                        previous, tuple(bars), tuple(actions)))
        universe = Universe(window.calendar_version, window.sessions, tuple(periods))
        market = MarketDay(day, previous, window.sessions[i + 1], tuple(p.listing for p in periods),
                           self._publications, ())
        return MarketBatch(market, universe, tuple(series),
                           evidence_exceptions=self.evidence.exceptions if self.evidence is not None else ())
