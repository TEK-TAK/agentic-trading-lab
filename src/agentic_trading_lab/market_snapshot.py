"""Read-only admission of fictional market batches before any payload access."""

from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from typing import Literal, Protocol

from .fictional_market import CALENDAR, SESSIONS, market_day
from .market import Listing, MarketDay, MarketScreen, Policy, market_digest, screen_market
from .market_observations import BarSeries, CheckedSeries, Release, check_series, eligible_releases
from .readiness import readiness_blocks
from .research_contracts import SCENARIOS, FamilyCoverage, MarketManifest, ReadinessCheck, ResearchRunRequest
from .retrieval import session_cutoff_ist
from .simulator import ValidationError


@dataclass(frozen=True)
class SourcePolicy:
    source_id: str
    batch_id: str
    data_class: Literal["fictional", "historical"]
    coverage: FamilyCoverage
    permitted_uses: tuple[str, ...]
    expires_at: datetime | None
    universe: str
    authorization_id: str | None = None
    prohibited_uses: tuple[str, ...] = ()


@dataclass(frozen=True)
class Readiness:
    source: SourcePolicy
    purpose: str
    reasons: tuple[str, ...]
    historical_ready: bool = False

    @property
    def allowed(self) -> bool:
        return not self.reasons


@dataclass(frozen=True)
class ListingPeriod:
    listing: Listing
    symbol: str
    series: str
    valid_from: date
    valid_until: date | None = None


@dataclass(frozen=True)
class Surveillance:
    code: str
    venue: str
    stage: Literal["ASM_STAGE_1", "ASM_STAGE_4", "GSM", "NONE"]
    circular: str
    available_at: datetime


@dataclass(frozen=True)
class Universe:
    calendar_version: str
    sessions: tuple[date, ...]
    listings: tuple[ListingPeriod, ...]
    notices: tuple[Surveillance, ...] = ()
    expected_listings: int | None = None

    def resolve(self, day: MarketDay, market: str) -> "Membership":
        if not self.calendar_version or self.sessions != tuple(sorted(set(self.sessions))):
            raise ValidationError("A named, ordered session calendar is required.")
        if day.session not in self.sessions:
            raise ValidationError("Decision date is not a trading session.")
        i = self.sessions.index(day.session)
        if i == 0 or self.sessions[i-1:i+2] != (day.previous_session, day.session, day.next_session):
            raise ValidationError("Trading sessions do not match the declared calendar.")
        cutoff = session_cutoff_ist(day.session.isoformat(), "09:00")
        active = {}
        symbols = set()
        securities = {}
        for item in self.listings:
            row = item.listing
            if row.observed_at.utcoffset() is None:
                raise ValidationError("A listing observation needs a timezone.")
            if row.observed_at >= cutoff or item.valid_from > day.session:
                continue
            if item.valid_until is not None:
                if item.valid_until <= item.valid_from:
                    raise ValidationError("Invalid listing validity interval.")
                if day.session >= item.valid_until:
                    continue
            stock = row.security
            if row.venue not in ("NSE", "BSE") or not all(
                field.strip() for field in (stock.code, stock.issuer, item.symbol, item.series)
            ):
                raise ValidationError("Each listing needs a venue, share class, issuer, symbol and series.")
            if market not in ("BOTH", row.venue):
                continue
            key = stock.code, row.venue
            symbol = row.venue, item.series, item.symbol
            if key in active or symbol in symbols or securities.setdefault(stock.code, stock) != stock:
                raise ValidationError("Ambiguous listing identity or overlapping symbol intervals.")
            active[key] = item
            symbols.add(symbol)
        if self.expected_listings is not None and self.expected_listings < len(active):
            raise ValidationError("Known listings exceed the declared denominator.")
        latest: dict[tuple[str, str], Surveillance] = {}
        seen_notices = {}
        for notice in self.notices:
            if notice.available_at.utcoffset() is None:
                raise ValidationError("Surveillance notices require an aware availability time.")
            key = notice.code, notice.venue
            if key not in active or notice.available_at >= cutoff:
                continue
            if not notice.circular or notice.stage not in ("NONE", "ASM_STAGE_1", "ASM_STAGE_4", "GSM"):
                raise ValidationError("Unknown surveillance notice.")
            if seen_notices.setdefault((key, notice.available_at), notice) != notice:
                raise ValidationError("Conflicting surveillance circulars.")
            prior = latest.get(key)
            if not prior or notice.available_at > prior.available_at:
                latest[key] = notice
        return Membership(tuple(active[k] for k in sorted(active)), tuple(latest[k] for k in sorted(latest)),
                          self.expected_listings)


@dataclass(frozen=True)
class Membership:
    listings: tuple[ListingPeriod, ...]
    notices: tuple[Surveillance, ...]
    expected_listings: int | None

    @property
    def entry_blocks(self) -> dict[tuple[str, str], str]:
        return {(n.code, n.venue): "surveillance restriction" for n in self.notices
                if n.stage in ("ASM_STAGE_4", "GSM")}

    def exit_restriction(self, code: str, venue: str) -> str | None:
        """An entry veto is not an exit veto. The simulator still requires an executable quote."""
        for item in self.listings:
            row = item.listing
            if (row.security.code, row.venue) == (code, venue):
                return "suspended" if row.suspended else None
        return "not a current listing; review holding separately"


@dataclass(frozen=True)
class MarketBatch:
    day: MarketDay
    universe: Universe
    bars: tuple[BarSeries, ...] = ()
    releases: tuple[Release, ...] = ()
    evidence_exceptions: tuple[str, ...] = ()
    warmup_sessions: tuple[date, ...] = ()


class MarketSnapshotPort(Protocol):
    """Metadata must be local; only read() may open a payload."""

    @property
    def source(self) -> SourcePolicy: ...

    def read(self, session: str) -> MarketBatch: ...


def preflight(
    source: SourcePolicy, *, purpose: str, at: datetime,
    allow_historical: bool = False, require_external_model: bool = False,
) -> Readiness:
    if at.utcoffset() is None:
        raise ValidationError("Permission checks require an aware clock.")
    reasons = []
    if "virtual_trading_prohibited" in source.prohibited_uses or (purpose and purpose in source.prohibited_uses):
        reasons.append(f"Prohibited use: {purpose or 'virtual_trading_prohibited'}")
    if require_external_model and "external_model" in source.prohibited_uses:
        reasons.append("Prohibited use: external_model")
    if not purpose or purpose not in source.permitted_uses:
        reasons.append(f"Missing permission: {purpose}")
    if require_external_model and "external_model" not in source.permitted_uses:
        reasons.append("Missing permission: external_model")
    if source.expires_at is not None:
        if source.expires_at.utcoffset() is None or source.expires_at <= at:
            reasons.append("Permission expired or expiry unknown")
    if source.data_class != "fictional":
        if not allow_historical:
            reasons.append("Historical processing is disabled")
        if not (source.authorization_id or "").strip():
            reasons.append("Missing historical authorization_id")
    elif source.authorization_id is not None:
        reasons.append("Fictional sources must not carry a historical authorization_id")
    for family in ("market", "company", "macro"):
        if getattr(source.coverage, family) == "missing":
            reasons.append(f"Missing required coverage: {family}")
    ready = source.data_class == "historical" and not reasons
    return Readiness(source, purpose, tuple(reasons), historical_ready=ready)


@dataclass(frozen=True)
class FictionalMarket:
    session: str
    version: Literal["original", "candidate"] = "candidate"

    @property
    def source(self) -> SourcePolicy:
        if self.session not in SESSIONS or self.version not in ("original", "candidate"):
            raise ValidationError("Unknown fictional session or fixture version.")
        return SourcePolicy(
            source_id=f"{self.version}-fixture", batch_id=f"{self.version}-market-{self.session[-2:]}",
            data_class="fictional", permitted_uses=("paper",), expires_at=None,
            universe="fixed sample: six fictional issuers",
            coverage=FamilyCoverage(market="partial", company="partial", participants="missing", macro="partial"),
        )

    def read(self, session: str) -> MarketBatch:
        if session != self.session:
            raise ValidationError("The requested session does not match the registered batch.")
        day = market_day(session)
        if self.version == "candidate":
            day = replace(day, listings=tuple(
                replace(item, liquidity=97) if (item.security.code, item.venue) == ("B", "BSE") else item
                for item in day.listings
            ))
        calendar = tuple(date.fromisoformat(value) for value in CALENDAR)
        listings = tuple(ListingPeriod(row, row.security.code, "EQ", calendar[0]) for row in day.listings)
        # The validated move tape starts before the replay calendar. Keep its
        # dates separate so benchmark gaps cannot shift the feature window.
        cutoff = session_cutoff_ist(session, "09:00")
        warmup = tuple(sorted({m.end_session for m in day.history
                               if m.end_session < calendar[0] and m.known_at < cutoff}))
        return MarketBatch(day, Universe("dec-v1", calendar, listings), warmup_sessions=warmup)


@dataclass(frozen=True)
class MarketSnapshot:
    manifest: MarketManifest
    screen: MarketScreen
    readiness: Readiness
    membership: Membership
    series: tuple[CheckedSeries, ...]
    prior_sessions: tuple[date, ...]


def read_snapshot(
    request: ResearchRunRequest, port: MarketSnapshotPort, *, at: datetime, policy: Policy = Policy(),
    allow_historical: bool = False, require_external_model: bool = False,
    readiness: tuple[ReadinessCheck, ...] = (),
) -> MarketSnapshot:
    source = port.source
    report = preflight(
        source, purpose="paper", at=at,
        allow_historical=allow_historical, require_external_model=require_external_model,
    )
    if not report.allowed:
        raise ValidationError("; ".join(report.reasons))
    if request.batch_id != source.batch_id or policy.version != request.policy_version:
        raise ValidationError("Unregistered batch or policy; no fixture substitution.")
    expected = SCENARIOS[request.scenario] if request.scenario else ()
    if tuple(check.requirement for check in readiness) != expected or any(
        check.requirement.data_class != source.data_class or check.evaluated_at != request.cutoff
        or (check.observed_at is not None and check.observed_at >= request.cutoff)
        for check in readiness
    ):
        raise ValidationError("Readiness evidence must match the scenario, data class and cutoff.")
    batch = port.read(request.session)
    day = batch.day
    if day.session.isoformat() != request.session:
        raise ValidationError("Payload belongs to a different session.")
    membership = batch.universe.resolve(day, request.market)
    releases = eligible_releases(batch.releases, request.cutoff)
    day = replace(day, listings=tuple(item.listing for item in membership.listings), facts=day.facts + releases)
    active = {(row.security.code, row.venue) for row in day.listings}
    series = tuple(check_series(item, batch.universe.sessions, request.cutoff)
                   for item in sorted(batch.bars, key=lambda s: (s.code, s.venue))
                   if (item.code, item.venue) in active)
    if len({(item.code, item.venue) for item in series}) != len(series):
        raise ValidationError("Duplicate listing series.")
    blocks = membership.entry_blocks
    blocks.update(readiness_blocks(readiness, day.listings))
    histories = {}
    for item in series:
        if item.issues:
            blocks[item.code, item.venue] = "; ".join(issue.reason for issue in item.issues)
        else:
            histories[item.code, item.venue] = item.moves()
    digest = market_digest([asdict(item) for item in series]) if series else None
    if readiness:
        digest = market_digest((digest, request.scenario, [c.model_dump(mode="json") for c in readiness]))
    screen = screen_market(day, request.market, policy, entry_blocks=blocks, batch_digest=digest,
                           venue_history=histories)
    known = len(membership.listings)
    total = membership.expected_listings
    denominator = f"{known}/{total if total is not None else 'unknown'} listings"
    universe = f"{source.universe}; {denominator}"
    if known != total and "fixed sample" not in universe:
        universe = f"fixed sample: {denominator}"
    manifest = MarketManifest(
        version=request.version, batch_id=source.batch_id, source_id=source.source_id,
        data_class=source.data_class, calendar_version=batch.universe.calendar_version,
        content_hash=market_digest({"screen": screen.snapshot_hash, "membership": asdict(membership),
                                    "calendar": batch.universe.calendar_version,
                                    "sessions": batch.universe.sessions}),
        retrieved_at=at, permitted_uses=source.permitted_uses, expires_at=source.expires_at,
        retention_scope="local exercise", backup_scope="local", universe=universe,
        coverage=source.coverage,
        exceptions=tuple(f"{key}: {value}" for key, value in source.coverage.model_dump().items()
                         if value != "complete") + tuple(
            f"{q.code}:{q.venue}:{q.session}:{q.source}: {q.reason}" for s in series for q in s.issues
        ) + batch.evidence_exceptions,
        authorization_id=source.authorization_id if source.data_class == "historical" else None,
        batch_digest=digest if source.data_class == "historical" or readiness else None,
        readiness=readiness,
    )
    calendar = batch.universe.sessions
    warmup = tuple(d for d in batch.warmup_sessions if d < calendar[0])
    if warmup != tuple(sorted(set(warmup))):
        raise ValidationError("Expected an ordered warm-up calendar.")
    return MarketSnapshot(manifest, screen, report, membership, series, warmup + calendar[:calendar.index(day.session)])
