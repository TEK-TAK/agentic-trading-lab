"""Read-only admission of fictional and multi-source market batches before payload access."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
import re
from typing import Literal, Protocol

from .fictional_market import CALENDAR, SESSIONS, market_day
from .market import Candidate, Fact, Listing, MarketDay, MarketScreen, Policy, market_digest, screen_market
from .market_observations import BarSeries, CheckedSeries, Release, check_series, eligible_releases
from .readiness import readiness_blocks, readiness_summary
from .research_contracts import (
    SCENARIOS, ConstituentRevision, Coverage, FamilyCoverage, MarketManifest, ReadinessCheck, ResearchRunRequest,
)
from .retrieval import session_cutoff_ist
from .simulator import ValidationError

RunPurpose = Literal["paper_book", "research_only"]
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_COVERAGE_RANK: dict[Coverage, int] = {"missing": 0, "partial": 1, "complete": 2}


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
    permitted_destinations: tuple[str, ...] | None = None
    constituent_digest: str | None = None
    constituent_revisions: tuple[ConstituentRevision, ...] = ()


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
    holidays: tuple[date, ...] = ()

    def resolve(self, day: MarketDay, market: str) -> "Membership":
        if not self.calendar_version or self.sessions != tuple(sorted(set(self.sessions))):
            raise ValidationError("A named, ordered session calendar is required.")
        if self.holidays != tuple(sorted(set(self.holidays))) or (set(self.holidays) & set(self.sessions)):
            raise ValidationError("Declared exchange holidays must be ordered and disjoint from trading sessions.")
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
    run_purpose: RunPurpose = "paper_book",
    destination: str = "local",
) -> Readiness:
    if at.utcoffset() is None:
        raise ValidationError("Permission checks require an aware clock.")
    reasons = []
    needs_external = require_external_model or destination != "local"
    if "virtual_trading_prohibited" in source.prohibited_uses or (purpose and purpose in source.prohibited_uses):
        reasons.append(f"Prohibited use: {purpose or 'virtual_trading_prohibited'}")
    if needs_external and "external_model" in source.prohibited_uses:
        reasons.append("Prohibited use: external_model")
    if not purpose or purpose not in source.permitted_uses:
        reasons.append(f"Missing permission: {purpose}")
    if needs_external and "external_model" not in source.permitted_uses:
        reasons.append("Missing permission: external_model")
    destinations = source.permitted_destinations
    if (destination != "local" and not _HEX64_RE.fullmatch(destination)) or (destinations is not None and (
        "local" not in destinations or destination not in destinations
        or (needs_external and not any(_HEX64_RE.fullmatch(d) for d in destinations))
    )):
        reasons.append(f"Prohibited destination: {destination or 'unspecified'}")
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
    if run_purpose not in ("paper_book", "research_only"):
        reasons.append("Unknown run purpose")
    if run_purpose == "research_only" and (
        (source.data_class != "fictional" and not allow_historical)
        or "research_only" in source.prohibited_uses
    ):
        reasons.append("Research-only use requires a permitted fictional source")
    for family in ("market", "company", "macro"):
        if family == "market" and run_purpose == "research_only":
            continue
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

    @property
    def research_candidates(self) -> tuple[Candidate, ...]:
        return research_candidates(self.screen, self.manifest)


def research_candidates(screen: MarketScreen, manifest: MarketManifest) -> tuple[Candidate, ...]:
    if manifest.coverage.market != "missing":
        return tuple(row.candidate for row in screen.ranked)
    # The screen consolidates identical publications but keeps conflicting
    # copies of the same revision. Do not infer eligibility from UI text.
    if len({(f.document, f.revision) for f in screen.context}) != len(screen.context):
        raise ValidationError("Conflicting market evidence for unpriced research.")
    return tuple(row.candidate for row in screen.excluded
                 if any(f.kind == "filing" for f in row.candidate.evidence)
                 and len({(f.document, f.revision) for f in row.candidate.evidence}) == len(row.candidate.evidence))


def read_snapshot(
    request: ResearchRunRequest, port: MarketSnapshotPort, *, at: datetime, policy: Policy = Policy(),
    allow_historical: bool = False, require_external_model: bool = False,
    readiness: tuple[ReadinessCheck, ...] = (),
    purpose: RunPurpose = "paper_book",
    journal_filings: tuple[Fact, ...] = (),
    destination: str = "local",
) -> MarketSnapshot:
    source = port.source
    report = preflight(
        source, purpose="paper", at=at, run_purpose=purpose,
        allow_historical=allow_historical, require_external_model=require_external_model,
        destination=destination,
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
    if source.coverage.market == "missing":
        day = replace(day, history=())
        batch = replace(batch, bars=())
    releases = eligible_releases(batch.releases, request.cutoff)
    if journal_filings and (purpose != "research_only" or any(
        f.kind != "filing" or not f.eligible(request.cutoff) for f in journal_filings
    )):
        raise ValidationError("Expected eligible research-only journal filings.")
    day = replace(day, listings=tuple(item.listing for item in membership.listings),
                  facts=day.facts + releases + journal_filings)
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
    if source.constituent_digest is not None:
        digest = market_digest((digest, source.constituent_digest))
    screen = screen_market(day, request.market, policy, entry_blocks=blocks, batch_digest=digest,
                           venue_history=histories)
    coverage = source.coverage
    if not any(row.candidate.history for row in (*screen.ranked, *screen.excluded)):
        if purpose == "paper_book" and not series:
            raise ValidationError("No eligible price history for paper trading.")
        if purpose == "research_only":
            coverage = coverage.model_copy(update={"market": "missing"})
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
        permitted_destinations=source.permitted_destinations, constituent_revisions=source.constituent_revisions,
        retention_scope="local exercise", backup_scope="local", universe=universe,
        coverage=coverage,
        exceptions=(("prices unavailable",) if coverage.market == "missing" else ()) + tuple(
            f"{key}: {value}" for key, value in coverage.model_dump().items()
                         if value != "complete") + tuple(
            f"{q.code}:{q.venue}:{q.session}:{q.source}: {q.reason}" for s in series for q in s.issues
        ) + batch.evidence_exceptions,
        authorization_id=source.authorization_id if source.data_class == "historical" else None,
        batch_digest=digest if source.data_class == "historical" or readiness or source.constituent_digest else None,
        readiness=readiness,
    )
    calendar = batch.universe.sessions
    warmup = tuple(d for d in batch.warmup_sessions if d < calendar[0])
    if warmup != tuple(sorted(set(warmup))):
        raise ValidationError("Expected an ordered warm-up calendar.")
    return MarketSnapshot(manifest, screen, report, membership, series, warmup + calendar[:calendar.index(day.session)])


@dataclass(frozen=True)
class ConstituentSourceGrant:
    source: SourcePolicy
    revision_digest: str
    permitted_destinations: tuple[str, ...] = ("local",)
    last_receipt_at: datetime | None = None
    max_age_seconds: int | None = None


@dataclass(frozen=True)
class SnapshotQualityReport:
    cutoff: datetime
    holiday_non_sessions: tuple[date, ...]
    delayed_deliveries: tuple[dict[str, object], ...]
    max_delivery_delay_seconds: float
    superseded_corrections: int
    exact_cutoff_excluded: int
    future_excluded: int
    stale_sources: tuple[str, ...]
    conflicting_records: int
    prices_available: bool
    trade_screening_blocked: bool


@dataclass(frozen=True)
class MultiSourceSnapshot:
    snapshot: MarketSnapshot
    constituent_grants: tuple[ConstituentSourceGrant, ...]
    pinned_revision_digest: str
    permitted_uses: tuple[str, ...]
    permitted_destinations: tuple[str, ...]
    quality: SnapshotQualityReport

    def allows_destination(self, destination: str) -> bool:
        if destination == "local":
            return "local" in self.permitted_destinations
        return (
            "external_model" in self.permitted_uses
            and destination in self.permitted_destinations
        )


def intersect_source_policies(
    grants: Sequence[ConstituentSourceGrant],
    *,
    combined_source_id: str,
    combined_batch_id: str,
    combined_authorization_id: str | None = None,
    universe: str,
    at: datetime,
) -> tuple[SourcePolicy, tuple[ConstituentSourceGrant, ...], str]:
    """Preserve individual grants and intersect permitted_uses and permitted_destinations across sources."""
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValidationError("Multi-source permission intersection requires an aware timestamp.")
    if not grants:
        raise ValidationError("At least one constituent source grant is required.")

    data_classes = {g.source.data_class for g in grants}
    if len(data_classes) != 1:
        raise ValidationError("Cannot mix fictional and historical data classes in one snapshot.")
    data_class = next(iter(data_classes))
    if data_class == "historical" and not (combined_authorization_id or "").strip():
        raise ValidationError("Combined historical snapshot requires combined_authorization_id.")
    if data_class == "fictional" and combined_authorization_id is not None:
        raise ValidationError("Combined fictional snapshot must not set combined_authorization_id.")

    seen_sources: dict[str, str] = {}
    prohibited_union: list[str] = []
    uses_sets: list[set[str]] = []
    dest_sets: list[set[str]] = []
    expiries: list[datetime] = []

    for grant in grants:
        src = grant.source
        if src.constituent_revisions:
            raise ValidationError("Supply individual source grants, not a previously combined policy.")
        if not _HEX64_RE.fullmatch(grant.revision_digest):
            raise ValidationError(f"Invalid constituent revision_digest for {src.source_id!r}.")
        prev_digest = seen_sources.get(src.source_id)
        if prev_digest is not None and prev_digest != grant.revision_digest:
            raise ValidationError(f"Conflicting revision digests for constituent source {src.source_id!r}.")
        seen_sources[src.source_id] = grant.revision_digest

        if set(src.permitted_uses) & set(src.prohibited_uses):
            raise ValidationError(f"Conflicting permitted_uses and prohibited_uses on {src.source_id!r}.")
        if "virtual_trading_prohibited" in src.prohibited_uses:
            raise ValidationError(f"Prohibited use: virtual_trading_prohibited on {src.source_id!r}.")
        if data_class == "historical" and not (src.authorization_id or "").strip():
            raise ValidationError(f"Missing historical authorization_id on {src.source_id!r}.")
        if data_class == "fictional" and src.authorization_id is not None:
            raise ValidationError("Fictional sources must not carry a historical authorization_id.")
        if src.expires_at is not None:
            if src.expires_at.tzinfo is None or src.expires_at.utcoffset() is None or src.expires_at <= at:
                raise ValidationError(f"Permission expired on constituent source {src.source_id!r}.")
            expiries.append(src.expires_at)

        if grant.max_age_seconds is not None:
            if grant.max_age_seconds <= 0 or grant.last_receipt_at is None or grant.last_receipt_at.utcoffset() is None:
                raise ValidationError(f"Missing or invalid receipt timestamp for staleness check on {src.source_id!r}.")
            age_s = (at - grant.last_receipt_at).total_seconds()
            if age_s < 0:
                raise ValidationError(f"Future receipt timestamp on constituent source {src.source_id!r}.")
            if age_s >= grant.max_age_seconds:
                raise ValidationError(f"Stale constituent source {src.source_id!r} ({age_s:.1f}s >= {grant.max_age_seconds}s).")

        effective_dests = set(grant.permitted_destinations)
        if src.permitted_destinations is not None:
            effective_dests.intersection_update(src.permitted_destinations)
        if "local" not in effective_dests:
            raise ValidationError(f"Constituent source {src.source_id!r} must permit at least 'local' destination.")
        if any(not _HEX64_RE.fullmatch(d) for d in effective_dests - {"local"}):
            raise ValidationError("Expected an exact external destination digest.")
        if "external_model" not in src.permitted_uses or "external_model" in src.prohibited_uses:
            effective_dests = {"local"}

        for p in src.prohibited_uses:
            if p not in prohibited_union:
                prohibited_union.append(p)
        uses_sets.append(set(src.permitted_uses) - set(src.prohibited_uses))
        dest_sets.append(effective_dests)

    intersected_uses_set = set.intersection(*uses_sets) - set(prohibited_union)
    intersected_dests_set = set.intersection(*dest_sets)
    if "local" not in intersected_dests_set:
        raise ValidationError("Multi-source destination intersection left no local destination.")
    if intersected_dests_set == {"local"}:
        intersected_uses_set.discard("external_model")
        if "external_model" not in prohibited_union:
            prohibited_union.append("external_model")
    if "external_model" not in intersected_uses_set:
        intersected_dests_set = {"local"}
        if "external_model" not in prohibited_union:
            prohibited_union.append("external_model")
    if "paper" not in intersected_uses_set:
        raise ValidationError("Missing permission: paper after multi-source intersection.")

    ordered_uses = tuple(
        u for u in grants[0].source.permitted_uses if u in intersected_uses_set
    ) + tuple(sorted(intersected_uses_set - set(grants[0].source.permitted_uses)))
    ordered_dests = ("local", *sorted(intersected_dests_set - {"local"}))

    def best_cov(field: str) -> Coverage:
        return max((getattr(g.source.coverage, field) for g in grants), key=lambda c: _COVERAGE_RANK[c])

    combined_coverage = FamilyCoverage(
        market=best_cov("market"),
        company=best_cov("company"),
        participants=best_cov("participants"),
        macro=best_cov("macro"),
    )
    ordered_grants = tuple(grants)
    pinned_digest = market_digest([
        {
            "source_id": g.source.source_id,
            "batch_id": g.source.batch_id,
            "authorization_id": g.source.authorization_id,
            "revision_digest": g.revision_digest,
            "permitted_uses": list(g.source.permitted_uses),
            "prohibited_uses": list(g.source.prohibited_uses),
            "permitted_destinations": sorted(g.permitted_destinations),
            "source_destinations": (sorted(g.source.permitted_destinations)
                                    if g.source.permitted_destinations is not None else None),
            "expires_at": g.source.expires_at,
        }
        for g in ordered_grants
    ])
    combined_policy = SourcePolicy(
        source_id=combined_source_id,
        batch_id=combined_batch_id,
        data_class=data_class,
        coverage=combined_coverage,
        permitted_uses=ordered_uses,
        prohibited_uses=tuple(prohibited_union),
        permitted_destinations=ordered_dests,
        constituent_digest=pinned_digest,
        constituent_revisions=tuple(
            ConstituentRevision(source_id=g.source.source_id, batch_id=g.source.batch_id,
                                authorization_id=g.source.authorization_id, revision_digest=g.revision_digest)
            for g in ordered_grants
        ),
        expires_at=min(expiries) if expiries else None,
        universe=universe,
        authorization_id=combined_authorization_id if data_class == "historical" else None,
    )
    return combined_policy, ordered_grants, pinned_digest


def snapshot_quality_report(
    batch: MarketBatch,
    snapshot: MarketSnapshot,
    *,
    cutoff: datetime,
) -> SnapshotQualityReport:
    """Classify non-session holidays, delivery delays, corrections, cutoff exclusions, and price availability."""
    cal_sessions = batch.universe.sessions
    session_set = set(cal_sessions)
    holidays: set[date] = {
        h for h in batch.universe.holidays if cal_sessions[0] <= h <= batch.day.session
    }
    cur = cal_sessions[0]
    while cur <= batch.day.session:
        if cur.weekday() < 5 and cur not in session_set:
            holidays.add(cur)
        cur += timedelta(days=1)

    exact_cutoff = 0
    future_count = 0
    superseded_count = 0
    delayed: list[dict[str, object]] = []
    conflicts = sum(1 for exc in snapshot.manifest.exceptions if "Conflicting" in exc or "quarantined" in exc)

    facts_by_doc: dict[tuple[str, str, str], list[Fact]] = defaultdict(list)
    for fact in batch.day.facts:
        if fact.available_at == cutoff:
            exact_cutoff += 1
        elif fact.available_at > cutoff or fact.published_at > cutoff or fact.received_at > cutoff:
            future_count += 1
        else:
            facts_by_doc[(fact.issuer, fact.kind, fact.document)].append(fact)

    for (issuer, kind, doc), versions in sorted(facts_by_doc.items()):
        distinct_revs = {v.revision for v in versions}
        if len(distinct_revs) > 1:
            superseded_count += len(distinct_revs) - 1
        latest_rev = max(distinct_revs)
        latest_items = [v for v in versions if v.revision == latest_rev]
        chosen = latest_items[0]
        delay_s = (chosen.available_at - chosen.published_at).total_seconds()
        if delay_s > 0:
            delayed.append({
                "issuer": issuer,
                "kind": kind,
                "document": doc,
                "revision": latest_rev,
                "delay_seconds": delay_s,
            })

    rel_by_series: dict[tuple[str, date], list[Release]] = defaultdict(list)
    for rel in batch.releases:
        avail = rel.vintage.available_from
        if avail is None:
            continue
        if avail == cutoff:
            exact_cutoff += 1
        elif avail > cutoff or rel.vintage.published_at > cutoff or rel.vintage.received_at > cutoff:
            future_count += 1
        else:
            rel_by_series[(rel.vintage.source, rel.observation_date)].append(rel)

    for (src, obs_date), versions in sorted(rel_by_series.items()):
        distinct_revs = {v.vintage.revision for v in versions}
        if len(distinct_revs) > 1:
            superseded_count += len(distinct_revs) - 1
        latest_rev = max(distinct_revs)
        chosen_rel = next(v for v in versions if v.vintage.revision == latest_rev)
        if chosen_rel.vintage.available_from is not None:
            delay_s = (chosen_rel.vintage.available_from - chosen_rel.vintage.published_at).total_seconds()
            if delay_s > 0:
                delayed.append({
                    "issuer": "GLOBAL",
                    "kind": "macro",
                    "document": f"{src}-{obs_date}",
                    "revision": latest_rev,
                    "delay_seconds": delay_s,
                })

    stale_sources = tuple(
        check.requirement.source_id
        for check in snapshot.manifest.readiness
        if readiness_summary(check)["status"] == "stale"
    )
    prices_available = snapshot.manifest.coverage.market != "missing" and any(
        bool(row.candidate.history) for row in (*snapshot.screen.ranked, *snapshot.screen.excluded)
    )
    trade_blocked = not prices_available or not snapshot.screen.ranked
    max_delay = max((float(item["delay_seconds"]) for item in delayed), default=0.0)
    return SnapshotQualityReport(
        cutoff=cutoff,
        holiday_non_sessions=tuple(sorted(holidays)),
        delayed_deliveries=tuple(delayed),
        max_delivery_delay_seconds=max_delay,
        superseded_corrections=superseded_count,
        exact_cutoff_excluded=exact_cutoff,
        future_excluded=future_count,
        stale_sources=stale_sources,
        conflicting_records=conflicts,
        prices_available=prices_available,
        trade_screening_blocked=trade_blocked,
    )


class _StaticSnapshotPort:
    def __init__(self, source: SourcePolicy, session: str, batch: MarketBatch) -> None:
        self._source = source
        self._session = session
        self._batch = batch

    @property
    def source(self) -> SourcePolicy:
        return self._source

    def read(self, session: str) -> MarketBatch:
        if session != self._session:
            raise ValidationError("The requested session does not match the registered multi-source batch.")
        return self._batch


def assemble_multi_source_snapshot(
    request: ResearchRunRequest,
    *,
    batch: MarketBatch,
    grants: Sequence[ConstituentSourceGrant],
    combined_source_id: str,
    combined_authorization_id: str | None = None,
    at: datetime,
    policy: Policy = Policy(),
    allow_historical: bool = False,
    require_external_model: bool = False,
    readiness: tuple[ReadinessCheck, ...] = (),
    purpose: RunPurpose = "paper_book",
    journal_filings: tuple[Fact, ...] = (),
    destination: str = "local",
    universe_label: str = "multi-source indian equities",
) -> MultiSourceSnapshot:
    """Intersect constituent permissions, pin revision digests, build MarketSnapshot, and emit quality metrics."""
    combined_policy, ordered_grants, pinned_digest = intersect_source_policies(
        grants,
        combined_source_id=combined_source_id,
        combined_batch_id=request.batch_id,
        combined_authorization_id=combined_authorization_id,
        universe=universe_label,
        at=at,
    )
    port = _StaticSnapshotPort(combined_policy, request.session, batch)
    snap = read_snapshot(
        request,
        port,
        at=at,
        policy=policy,
        allow_historical=allow_historical,
        require_external_model=require_external_model,
        readiness=readiness,
        purpose=purpose,
        journal_filings=journal_filings,
        destination=destination,
    )
    quality = snapshot_quality_report(batch, snap, cutoff=request.cutoff)
    return MultiSourceSnapshot(
        snapshot=snap,
        constituent_grants=ordered_grants,
        pinned_revision_digest=pinned_digest,
        permitted_uses=combined_policy.permitted_uses,
        permitted_destinations=combined_policy.permitted_destinations or ("local",),
        quality=quality,
    )
