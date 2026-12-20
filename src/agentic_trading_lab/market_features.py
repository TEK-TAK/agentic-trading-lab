"""Read-only, five-session features for admitted fictional market snapshots."""

from datetime import date, datetime
from decimal import Decimal
from math import prod
from typing import Literal

import duckdb

from .market import NOTIONAL_INR, Move, market_digest
from .market_observations import CheckedSeries
from .market_snapshot import MarketSnapshot
from .research_contracts import Digest, _Record
from .simulator import ValidationError


class SecurityFeatures(_Record):
    code: str
    venue: str
    industry: str
    last_open_inr: Decimal | None
    last_pct: float
    momentum_5_pct: float
    volatility_5_pct: float
    volume_shares: int | None
    relative_volume_5x: float | None
    sector_excess_5_pp: float | None
    market_excess_5_pp: float | None
    gaps: tuple[str, ...]


class FeatureExclusion(_Record):
    code: str
    reason: str


class Breadth(_Record):
    universe_size: int
    eligible: int
    advancing: int
    declining: int
    unchanged: int
    advancing_pct: float | None


class MarketFeatures(_Record):
    version: Literal["market-features.v1"] = "market-features.v1"
    data_class: Literal["fictional"] = "fictional"
    lookback_sessions: Literal[5] = 5
    cutoff: datetime
    source_id: str
    batch_id: str
    calendar_version: str
    sessions: tuple[date, ...]
    universe: str
    snapshot_hash: Digest
    rows: tuple[SecurityFeatures, ...]
    exclusions: tuple[FeatureExclusion, ...]
    breadth: Breadth

    @property
    def feature_id(self) -> str:
        return market_digest(self.model_dump(mode="json"))


def _returns(moves: tuple[Move, ...], cutoff: datetime) -> dict[date, float]:
    values = {}
    for move in moves:
        if move.end_session >= cutoff.date() or move.known_at >= cutoff:
            continue
        if (move.end_session in values or not move.change_inr.is_finite()
                or move.change_inr <= -NOTIONAL_INR):
            raise ValidationError("Ambiguous or invalid settled return.")
        values[move.end_session] = float(move.change_inr / NOTIONAL_INR)
    return values


def _volumes(series: CheckedSeries, cutoff: datetime) -> tuple[int, ...]:
    # Restate past share counts to the same split basis as the adjusted opens.
    return tuple(bar.volume * prod(
        split.factor for split in series.splits
        if split.factor is not None and bar.session < split.effective_at.astimezone(cutoff.tzinfo).date()
    ) for bar in series.raw[-6:])


_AGGREGATE = """
    WITH samples AS (
        SELECT item.* FROM unnest(?::STRUCT(
            code VARCHAR, session DATE, change DOUBLE, sector DOUBLE, market DOUBLE,
            volume BIGINT, prior_volume BIGINT
        )[]) AS samples(item)
    ), summary AS (
        SELECT code, last(change ORDER BY session) AS last_return,
               product(1 + change ORDER BY session) AS growth,
               stddev_pop(change ORDER BY session) AS volatility,
               last(volume ORDER BY session) AS shares,
               avg(prior_volume) AS mean_volume,
               CASE WHEN count(sector) = 5 THEN product(1 + sector ORDER BY session) END AS sector_growth,
               CASE WHEN count(market) = 5 THEN product(1 + market ORDER BY session) END AS market_growth
        FROM samples GROUP BY code
    )
    SELECT code, 100 * last_return, 100 * (growth - 1), 100 * volatility,
           shares, shares / nullif(mean_volume, 0),
           100 * (growth - sector_growth), 100 * (growth - market_growth)
    FROM summary ORDER BY code
"""


def market_features(snapshot: MarketSnapshot) -> MarketFeatures:
    """Compute shadow features without re-reading a provider or altering the scanner."""
    manifest, screen = snapshot.manifest, snapshot.screen
    if (manifest.data_class != "fictional" or snapshot.readiness.source.data_class != "fictional"
            or not snapshot.readiness.allowed or snapshot.readiness.purpose != "paper"
            or "paper" not in manifest.permitted_uses):
        raise ValidationError("Features require an admitted fictional paper snapshot.")
    cutoff = screen.cutoff
    sector = _returns(screen.benchmarks["sector"], cutoff)
    market = _returns(screen.benchmarks["market"], cutoff)
    sessions = snapshot.prior_sessions[-5:]
    series = {(s.code, s.venue): s for s in snapshot.series}
    candidates = [r.candidate for r in (*screen.ranked, *screen.excluded)]
    excluded: list[FeatureExclusion] = []
    samples: list[dict[str, object]] = []
    listings: dict[str, tuple[str, str, Decimal | None]] = {}
    for candidate in sorted(candidates, key=lambda c: c.security.code):
        code, venue = candidate.security.code, candidate.chosen_venue
        if venue is None:
            excluded.append(FeatureExclusion(code=code, reason="no eligible venue"))
            continue
        bars = series.get((code, venue))
        if bars is not None and bars.issues:
            excluded.append(FeatureExclusion(code=code, reason="quarantined bars"))
            continue
        changes = _returns(bars.moves() if bars is not None else candidate.history, cutoff)
        if len(sessions) < 5 or not all(day in changes for day in sessions):
            excluded.append(FeatureExclusion(code=code, reason="need five aligned settled returns"))
            continue
        volumes = _volumes(bars, cutoff) if bars is not None else None
        listings[code] = (venue, candidate.security.industry, bars.adjusted_opens[-1] if bars else None)
        for i, day in enumerate(sessions):
            samples.append({
                "code": code, "session": day, "change": changes[day],
                "sector": sector.get(day), "market": market.get(day),
                "volume": volumes[i + 1] if volumes else None,
                "prior_volume": volumes[i] if volumes else None,
            })

    rows: list[SecurityFeatures] = []
    if samples:
        with duckdb.connect(":memory:", config={"threads": 1, "enable_external_access": False}) as db:
            totals = db.execute(_AGGREGATE, [samples]).fetchall()
        for code, last, growth, volatility, shares, relative, vs_sector, vs_market in totals:
            venue, industry, price = listings[code]
            gaps = []
            if shares is None:
                gaps.append("no daily bars")
            elif relative is None:
                gaps.append("zero prior volume")
            if vs_sector is None:
                gaps.append("incomplete sector benchmark")
            if vs_market is None:
                gaps.append("incomplete market benchmark")
            rows.append(SecurityFeatures(
                code=code, venue=venue, industry=industry, last_open_inr=price,
                last_pct=last, momentum_5_pct=growth, volatility_5_pct=volatility,
                volume_shares=shares, relative_volume_5x=relative,
                sector_excess_5_pp=vs_sector, market_excess_5_pp=vs_market, gaps=tuple(gaps),
            ))
    advances = sum(r.last_pct > 0 for r in rows)
    declines = sum(r.last_pct < 0 for r in rows)
    return MarketFeatures(
        cutoff=cutoff, source_id=manifest.source_id, batch_id=manifest.batch_id,
        calendar_version=manifest.calendar_version, sessions=sessions,
        universe=manifest.universe, snapshot_hash=screen.snapshot_hash,
        rows=tuple(rows), exclusions=tuple(excluded),
        breadth=Breadth(universe_size=len(candidates), eligible=len(rows), advancing=advances,
                        declining=declines, unchanged=len(rows) - advances - declines,
                        advancing_pct=100 * advances / len(rows) if rows else None),
    )
