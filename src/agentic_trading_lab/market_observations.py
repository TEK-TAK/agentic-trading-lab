"""Point-in-time validation of optional fictional bar series and macro releases."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from itertools import pairwise

from .market import Fact, Move, NOTIONAL_INR
from .simulator import HoldingBasis, PAISE, ValidationError


@dataclass(frozen=True)
class Vintage:
    source: str
    revision: int
    published_at: datetime
    received_at: datetime
    available_from: datetime | None
    approved: bool = True

    def eligible(self, cutoff: datetime) -> bool:
        times = self.published_at, self.received_at, self.available_from
        return (self.approved and bool(self.source) and self.revision > 0
                and all(t is not None and t.utcoffset() is not None and t < cutoff for t in times)
                and self.available_from is not None
                and self.available_from >= max(self.published_at, self.received_at))


@dataclass(frozen=True)
class Release:
    observation_date: date
    vintage: Vintage
    text: str


@dataclass(frozen=True)
class Bar:
    session: date
    vintage: Vintage
    opening: Decimal | None
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int

    def problem(self) -> str | None:
        if self.opening is None:
            return "missing opening"
        prices = self.opening, self.high, self.low, self.close
        if (not all(p.is_finite() and p > 0 for p in prices)
                or min(prices) != self.low or max(prices) != self.high):
            return "invalid OHLC range"
        if type(self.volume) is not int or self.volume < 0:
            return "invalid volume"
        return None


@dataclass(frozen=True)
class Split:
    vintage: Vintage
    effective_at: datetime
    factor: int | None


@dataclass(frozen=True)
class BarSeries:
    code: str
    venue: str
    start: date
    end: date
    bars: tuple[Bar, ...]
    splits: tuple[Split, ...] = ()
    currency: str = "INR"
    opening_basis: str = "official_open"


@dataclass(frozen=True, order=True)
class Quarantine:
    code: str
    venue: str
    session: date
    source: str
    reason: str


@dataclass(frozen=True)
class CheckedSeries:
    code: str
    venue: str
    raw: tuple[Bar, ...]
    adjusted_opens: tuple[Decimal, ...]
    splits: tuple[Split, ...]
    issues: tuple[Quarantine, ...]

    def restate_holding(self, holding: HoldingBasis, held_since: datetime) -> HoldingBasis:
        if self.issues or held_since.utcoffset() is None:
            raise ValidationError("A dated holding and resolved corporate actions are required.")
        for split in self.splits:
            if held_since < split.effective_at and split.factor is not None:
                holding = holding.apply_split(split.vintage.source, split.factor)
        return holding

    def moves(self) -> tuple[Move, ...]:
        if self.issues:
            raise ValidationError("Cannot compute returns on quarantined history.")
        moves = []
        for (before, bar), (prior, price) in zip(pairwise(self.raw), pairwise(self.adjusted_opens), strict=True):
            times = [before.vintage.available_from, bar.vintage.available_from]
            times.extend(s.vintage.available_from for s in self.splits)
            known = max(t for t in times if t is not None)
            net = (NOTIONAL_INR * (price - prior) / prior).quantize(PAISE, ROUND_HALF_UP)
            moves.append(Move(self.code, bar.session, known, net))
        return tuple(moves)


def check_series(series: BarSeries, sessions: tuple[date, ...], cutoff: datetime) -> CheckedSeries:
    """Never let a missing bar masquerade as a holiday or a split as a price move."""
    if (not series.code or series.venue not in ("NSE", "BSE") or series.currency != "INR"
            or series.opening_basis != "official_open" or series.start > series.end
            or not sessions or series.start < sessions[0] or series.end >= cutoff.date()):
        raise ValidationError("Invalid listing, currency, opening basis or historical bar window.")
    expected = {d for d in sessions if series.start <= d <= series.end}
    issues: list[Quarantine] = []

    def reject(session: date, source: str, reason: str) -> None:
        issues.append(Quarantine(series.code, series.venue, session, source, reason))

    by_date: dict[date, list[Bar]] = {}
    for bar in series.bars:
        if not bar.vintage.eligible(cutoff):
            continue
        if bar.session not in expected:
            reject(bar.session, bar.vintage.source, "outside declared sessions")
            continue
        by_date.setdefault(bar.session, []).append(bar)
    accepted = []
    for session in sorted(expected):
        candidates = by_date.get(session, [])
        if not candidates:
            reject(session, series.code, "unexplained gap")
            continue
        sources = sorted({b.vintage.source for b in candidates})
        if len(sources) != 1 or len({b.vintage.revision for b in candidates}) != len(candidates):
            reject(session, ",".join(sources), "duplicate or ambiguous bar revision")
            continue
        current = max(candidates, key=lambda b: b.vintage.revision)
        problem = current.problem()
        if problem:
            reject(session, current.vintage.source, problem)
        else:
            accepted.append(current)

    actions: dict[str, Split] = {}
    conflicts: set[str] = set()
    for split in sorted(series.splits, key=lambda s: (s.vintage.source, s.vintage.revision)):
        if not split.vintage.eligible(cutoff):
            continue
        if split.effective_at.utcoffset() is None:
            raise ValidationError("Corporate actions need aware effective times.")
        if split.effective_at >= cutoff:
            continue
        key = split.vintage.source
        if key in conflicts:
            continue
        prior = actions.get(key)
        if prior and prior.vintage.revision == split.vintage.revision and prior != split:
            reject(min(prior.effective_at, split.effective_at).date(), key, "conflicting corporate action")
            conflicts.add(key)
            actions.pop(key)
            continue
        if not prior or split.vintage.revision > prior.vintage.revision:
            actions[key] = split
    splits = tuple(actions[k] for k in sorted(actions))
    for split in splits:
        if type(split.factor) is not int or split.factor < 2:
            reject(split.effective_at.date(), split.vintage.source, "unresolved corporate action")
    adjusted = []
    if not issues:
        for bar in accepted:
            value = bar.opening
            if value is None:
                raise ValidationError("An adjusted price requires an opening.")
            for split in splits:
                if split.factor is not None and bar.session < split.effective_at.astimezone(cutoff.tzinfo).date():
                    value /= split.factor
            adjusted.append(value)
    return CheckedSeries(series.code, series.venue, tuple(accepted), tuple(adjusted), splits, tuple(sorted(issues)))


def eligible_releases(releases: tuple[Release, ...], cutoff: datetime) -> tuple[Fact, ...]:
    latest: dict[tuple[str, date], Release] = {}
    for release in sorted(releases, key=lambda r: r.vintage.revision):
        vintage = release.vintage
        if not vintage.eligible(cutoff):
            continue
        key = vintage.source, release.observation_date
        prior = latest.get(key)
        if prior and prior.vintage.revision == vintage.revision and prior != release:
            raise ValidationError("Conflicting macro revision.")
        if not prior or vintage.revision > prior.vintage.revision:
            latest[key] = release
    facts = []
    for (source, day), item in sorted(latest.items()):
        v = item.vintage
        if v.available_from is not None:
            facts.append(Fact("GLOBAL", f"{source}-{day.isoformat()}", v.revision, "macro", item.text,
                              source, v.published_at, v.received_at, v.available_from))
    return tuple(facts)
