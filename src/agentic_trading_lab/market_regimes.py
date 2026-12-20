"""Experimental market regime, sector rotation and anomaly indicators (`market-conditions.v1`).

Outputs are descriptive research diagnostics only, never trading rules, entry vetoes or signals.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal
from math import prod
from typing import Literal, Self

import duckdb
from pydantic import Field, model_validator

from .market import NOTIONAL_INR, Move, market_digest
from .market_features import FeatureExclusion
from .market_observations import CheckedSeries
from .market_snapshot import MarketSnapshot
from .research_contracts import Digest, _Record
from .simulator import ValidationError

RegimeLabel = Literal["rising", "declining", "sideways", "volatile", "unknown"]
RotationState = Literal["leading", "weakening", "improving", "lagging", "in_line", "unknown"]


class ConditionConfig(_Record):
    """Explicitly declared lookback windows and experimental thresholds (not trading rules)."""

    config_version: Literal["experimental-conditions.v1"] = "experimental-conditions.v1"
    trend_window_sessions: int = Field(default=5, ge=2, le=60)
    volatility_window_sessions: int = Field(default=5, ge=2, le=60)
    breadth_window_sessions: int = Field(default=5, ge=1, le=60)
    min_breadth_securities: int = Field(default=2, ge=1, le=500)
    trend_threshold_pct: float = Field(default=1.0, gt=0)
    volatile_daily_std_pct: float = Field(default=1.5, gt=0)
    rising_breadth_min_pct: float = Field(default=55.0, ge=50.0, le=100.0)
    declining_breadth_max_pct: float = Field(default=45.0, ge=0.0, le=50.0)
    sector_window_sessions: int = Field(default=5, ge=2, le=60)
    prior_sector_window_sessions: int = Field(default=5, ge=2, le=60)
    rotation_deadband_pp: float = Field(default=0.25, ge=0.0)
    anomaly_baseline_sessions: int = Field(default=10, ge=3, le=120)
    volume_baseline_sessions: int = Field(default=5, ge=2, le=60)
    return_zscore_threshold: float = Field(default=2.5, gt=0)
    relative_volume_threshold: float = Field(default=2.0, gt=1.0)
    range_expansion_threshold: float = Field(default=2.0, gt=1.0)
    divergence_threshold_pct: float = Field(default=2.0, gt=0)

    @model_validator(mode="after")
    def check_thresholds(self) -> Self:
        if self.declining_breadth_max_pct >= self.rising_breadth_min_pct:
            raise ValueError("declining_breadth_max_pct must be strictly below rising_breadth_min_pct.")
        return self


class MarketRegime(_Record):
    label: RegimeLabel
    trend_sessions: tuple[date, ...]
    volatility_sessions: tuple[date, ...]
    breadth_sessions: tuple[date, ...]
    benchmark_trend_pct: float | None
    benchmark_volatility_pct: float | None
    latest_advancing_pct: float | None
    mean_advancing_pct: float | None
    eligible_breadth_securities: int
    reasons: tuple[str, ...]
    gaps: tuple[str, ...]


class SectorRotationRow(_Record):
    industry: str
    constituent_count: int
    current_sessions: tuple[date, ...]
    prior_sessions: tuple[date, ...]
    sector_return_pct: float | None
    matched_benchmark_pct: float | None
    excess_vs_market_pp: float | None
    prior_excess_vs_market_pp: float | None
    rs_momentum_pp: float | None
    latest_advancing_pct: float | None
    rotation_state: RotationState
    gaps: tuple[str, ...]


class SecurityAnomalyRow(_Record):
    code: str
    issuer: str
    venue: str
    industry: str
    latest_session: date | None
    baseline_sessions: tuple[date, ...]
    last_pct: float | None
    baseline_mean_pct: float | None
    baseline_std_pct: float | None
    return_zscore: float | None
    benchmark_divergence_pct: float | None
    relative_volume_multiple: float | None
    range_expansion_multiple: float | None
    severity_ratio: float | None
    is_anomalous: bool
    triggered_flags: tuple[str, ...]
    gaps: tuple[str, ...]


class MarketConditions(_Record):
    version: Literal["market-conditions.v1"] = "market-conditions.v1"
    data_class: Literal["fictional"] = "fictional"
    policy_status: Literal["experimental_descriptive_only"] = "experimental_descriptive_only"
    config: ConditionConfig
    cutoff: datetime
    source_id: str
    batch_id: str
    calendar_version: str
    universe: str
    snapshot_hash: Digest
    regime: MarketRegime
    sectors: tuple[SectorRotationRow, ...]
    anomalies: tuple[SecurityAnomalyRow, ...]
    exclusions: tuple[FeatureExclusion, ...]

    @property
    def condition_id(self) -> str:
        return market_digest(self.model_dump(mode="json"))


def _settled_returns(moves: tuple[Move, ...], cutoff: datetime) -> dict[date, float]:
    values: dict[date, float] = {}
    for move in moves:
        if move.end_session >= cutoff.date() or move.known_at >= cutoff:
            continue
        if (move.end_session in values or not move.change_inr.is_finite()
                or move.change_inr <= -NOTIONAL_INR):
            raise ValidationError("Ambiguous or invalid settled return.")
        values[move.end_session] = float(move.change_inr / NOTIONAL_INR)
    return values


def _bar_metrics_by_date(series: CheckedSeries, cutoff: datetime) -> dict[date, tuple[int, float]]:
    """Return split-adjusted share volume and intraday high-low range % per bar session."""
    out: dict[date, tuple[int, float]] = {}
    for bar in series.raw:
        if bar.opening is None or bar.opening <= 0:
            continue
        factor = prod(
            split.factor for split in series.splits
            if split.factor is not None and bar.session < split.effective_at.astimezone(cutoff.tzinfo).date()
        )
        range_pct = float(Decimal("100") * (bar.high - bar.low) / bar.opening)
        out[bar.session] = (bar.volume * factor, range_pct)
    return out


_BENCHMARK_SQL = """
    WITH b AS (
        SELECT item.* FROM unnest(?::STRUCT(win VARCHAR, session DATE, ret DOUBLE)[]) AS b(item)
    )
    SELECT win,
           100.0 * (product(1.0 + ret ORDER BY session) - 1.0) AS compounded_pct,
           100.0 * stddev_pop(ret ORDER BY session) AS std_pct
    FROM b
    GROUP BY win
"""

_BREADTH_SQL = """
    WITH s AS (
        SELECT item.* FROM unnest(?::STRUCT(code VARCHAR, session DATE, ret DOUBLE)[]) AS s(item)
    ), daily AS (
        SELECT session,
               100.0 * count(*) FILTER (WHERE ret > 0) / count(*) AS adv_pct
        FROM s
        GROUP BY session
    )
    SELECT last(adv_pct ORDER BY session), avg(adv_pct) FROM daily
"""

_SECTOR_SQL = """
    WITH sec AS (
        SELECT item.* FROM unnest(?::STRUCT(
            industry VARCHAR, win VARCHAR, session DATE, sec_ret DOUBLE, mkt_ret DOUBLE
        )[]) AS sec(item)
    ), daily AS (
        SELECT industry, win, session,
               avg(sec_ret) AS eq_sec_ret,
               any_value(mkt_ret) AS mkt_ret,
               100.0 * count(*) FILTER (WHERE sec_ret > 0) / count(*) AS adv_pct
        FROM sec
        GROUP BY industry, win, session
    ), by_win AS (
        SELECT industry, win,
               100.0 * (product(1.0 + eq_sec_ret ORDER BY session) - 1.0) AS sec_pct,
               100.0 * (product(1.0 + mkt_ret ORDER BY session) - 1.0) AS mkt_pct,
               last(adv_pct ORDER BY session) AS latest_adv_pct
        FROM daily
        GROUP BY industry, win
    )
    SELECT industry,
           max(sec_pct) FILTER (WHERE win = 'current'),
           max(mkt_pct) FILTER (WHERE win = 'current'),
           max(latest_adv_pct) FILTER (WHERE win = 'current'),
           max(sec_pct - mkt_pct) FILTER (WHERE win = 'current'),
           max(sec_pct - mkt_pct) FILTER (WHERE win = 'prior')
    FROM by_win
    GROUP BY industry
    ORDER BY industry
"""

_ANOMALY_SQL = """
    WITH base AS (
        SELECT item.* FROM unnest(?::STRUCT(code VARCHAR, session DATE, ret_pct DOUBLE)[]) AS base(item)
    )
    SELECT code, avg(ret_pct), stddev_pop(ret_pct)
    FROM base
    GROUP BY code
    ORDER BY code
"""


def market_conditions(
    snapshot: MarketSnapshot,
    *,
    config: ConditionConfig | None = None,
) -> MarketConditions:
    """Compute experimental market regime, matched-benchmark sector rotation and anomaly indicators."""
    manifest, screen = snapshot.manifest, snapshot.screen
    if (manifest.data_class != "fictional" or snapshot.readiness.source.data_class != "fictional"
            or not snapshot.readiness.allowed or snapshot.readiness.purpose != "paper"
            or "paper" not in manifest.permitted_uses):
        raise ValidationError("Market conditions require an admitted fictional paper snapshot.")

    cfg = config or ConditionConfig()
    cutoff = screen.cutoff
    prior = snapshot.prior_sessions
    market_ret = _settled_returns(screen.benchmarks["market"], cutoff)

    series_map = {(s.code, s.venue): s for s in snapshot.series}
    candidates = sorted([r.candidate for r in (*screen.ranked, *screen.excluded)], key=lambda c: c.security.code)

    exclusions: list[FeatureExclusion] = []
    sec_returns: dict[str, dict[date, float]] = {}
    sec_bars: dict[str, dict[date, tuple[int, float]]] = {}
    sec_meta: dict[str, tuple[str, str, str]] = {}

    for candidate in candidates:
        sec = candidate.security
        code, venue = sec.code, candidate.chosen_venue
        if venue is None:
            exclusions.append(FeatureExclusion(code=code, reason="no eligible venue"))
            continue
        bars = series_map.get((code, venue))
        if bars is not None and bars.issues:
            exclusions.append(FeatureExclusion(code=code, reason="quarantined bars"))
            continue
        returns_map = _settled_returns(bars.moves() if bars is not None else candidate.history, cutoff)
        sec_returns[code] = returns_map
        sec_meta[code] = (sec.issuer, venue, sec.industry)
        if bars is not None:
            sec_bars[code] = _bar_metrics_by_date(bars, cutoff)

    # 1. Market Regime (declared trend, volatility, and breadth windows)
    trend_days = prior[-cfg.trend_window_sessions:] if len(prior) >= cfg.trend_window_sessions else prior
    vol_days = prior[-cfg.volatility_window_sessions:] if len(prior) >= cfg.volatility_window_sessions else prior
    breadth_days = prior[-cfg.breadth_window_sessions:] if len(prior) >= cfg.breadth_window_sessions else prior

    regime_gaps: list[str] = []
    if len(prior) < cfg.trend_window_sessions:
        regime_gaps.append(f"need {cfg.trend_window_sessions} prior sessions for trend window")
    elif not all(d in market_ret for d in trend_days):
        regime_gaps.append("incomplete market benchmark on trend window")

    if len(prior) < cfg.volatility_window_sessions:
        regime_gaps.append(f"need {cfg.volatility_window_sessions} prior sessions for volatility window")
    elif not all(d in market_ret for d in vol_days):
        regime_gaps.append("incomplete market benchmark on volatility window")

    breadth_codes = [
        code for code, r_map in sorted(sec_returns.items())
        if len(prior) >= cfg.breadth_window_sessions and all(d in r_map for d in breadth_days)
    ]
    if len(prior) < cfg.breadth_window_sessions:
        regime_gaps.append(f"need {cfg.breadth_window_sessions} prior sessions for breadth window")
    elif len(breadth_codes) < cfg.min_breadth_securities:
        regime_gaps.append(f"need at least {cfg.min_breadth_securities} aligned securities for breadth")

    bench_sql_rows: list[dict[str, object]] = []
    if len(prior) >= cfg.trend_window_sessions and all(d in market_ret for d in trend_days):
        for d in trend_days:
            bench_sql_rows.append({"win": "trend", "session": d, "ret": market_ret[d]})
    if len(prior) >= cfg.volatility_window_sessions and all(d in market_ret for d in vol_days):
        for d in vol_days:
            bench_sql_rows.append({"win": "vol", "session": d, "ret": market_ret[d]})

    breadth_sql_rows: list[dict[str, object]] = []
    if len(breadth_codes) >= cfg.min_breadth_securities:
        for code in breadth_codes:
            for d in breadth_days:
                breadth_sql_rows.append({"code": code, "session": d, "ret": sec_returns[code][d]})

    # 2. Sector Rotation (matched benchmark dates per sector)
    sec_cur_days = prior[-cfg.sector_window_sessions:] if len(prior) >= cfg.sector_window_sessions else ()
    total_rot_len = cfg.sector_window_sessions + cfg.prior_sector_window_sessions
    sec_prior_days = (
        prior[-total_rot_len:-cfg.sector_window_sessions]
        if len(prior) >= total_rot_len else ()
    )
    by_industry: dict[str, list[str]] = defaultdict(list)
    for code, (_, _, ind) in sorted(sec_meta.items()):
        by_industry[ind].append(code)

    sector_sql_rows: list[dict[str, object]] = []
    sector_cur_eligible: dict[str, list[str]] = {}
    sector_prior_eligible: dict[str, list[str]] = {}
    cur_bench_ok = bool(sec_cur_days) and all(d in market_ret for d in sec_cur_days)
    prior_bench_ok = bool(sec_prior_days) and all(d in market_ret for d in sec_prior_days)

    for ind, codes in sorted(by_industry.items()):
        cur_codes = [c for c in codes if sec_cur_days and all(d in sec_returns[c] for d in sec_cur_days)]
        sector_cur_eligible[ind] = cur_codes
        if cur_codes and cur_bench_ok:
            for c in cur_codes:
                for d in sec_cur_days:
                    sector_sql_rows.append({
                        "industry": ind, "win": "current", "session": d,
                        "sec_ret": sec_returns[c][d], "mkt_ret": market_ret[d],
                    })
        prior_codes = [c for c in cur_codes if sec_prior_days and all(d in sec_returns[c] for d in sec_prior_days)]
        sector_prior_eligible[ind] = prior_codes
        if prior_codes and len(prior_codes) == len(cur_codes) and prior_bench_ok:
            for c in prior_codes:
                for d in sec_prior_days:
                    sector_sql_rows.append({
                        "industry": ind, "win": "prior", "session": d,
                        "sec_ret": sec_returns[c][d], "mkt_ret": market_ret[d],
                    })

    # 3. Pre-latest Anomaly Baselines (strictly preceding sessions [-1 - B : -1])
    latest_day: date | None = prior[-1] if prior else None
    base_len = cfg.anomaly_baseline_sessions
    anom_base_days = prior[-(base_len + 1):-1] if len(prior) >= base_len + 1 else ()
    vol_base_len = cfg.volume_baseline_sessions
    vol_base_days = prior[-(vol_base_len + 1):-1] if len(prior) >= vol_base_len + 1 else ()

    anom_sql_rows: list[dict[str, object]] = []
    for code in sorted(sec_returns):
        if anom_base_days and all(d in sec_returns[code] for d in anom_base_days):
            for d in anom_base_days:
                anom_sql_rows.append({"code": code, "session": d, "ret_pct": 100.0 * sec_returns[code][d]})

    bench_stats: dict[str, tuple[float, float]] = {}
    breadth_stats: tuple[float | None, float | None] = (None, None)
    sector_stats: dict[str, tuple[float | None, float | None, float | None, float | None, float | None]] = {}
    anom_stats: dict[str, tuple[float, float]] = {}

    with duckdb.connect(":memory:", config={"threads": 1, "enable_external_access": False}) as db:
        if bench_sql_rows:
            for win_name, comp_pct, std_pct in db.execute(_BENCHMARK_SQL, [bench_sql_rows]).fetchall():
                bench_stats[win_name] = (float(comp_pct), float(std_pct))
        if breadth_sql_rows:
            l_adv, m_adv = db.execute(_BREADTH_SQL, [breadth_sql_rows]).fetchone()  # type: ignore[misc]
            breadth_stats = (
                float(l_adv) if l_adv is not None else None,
                float(m_adv) if m_adv is not None else None,
            )
        if sector_sql_rows:
            for ind, s_pct, m_pct, l_adv, cur_ex, pri_ex in db.execute(_SECTOR_SQL, [sector_sql_rows]).fetchall():
                sector_stats[ind] = (
                    float(s_pct) if s_pct is not None else None,
                    float(m_pct) if m_pct is not None else None,
                    float(l_adv) if l_adv is not None else None,
                    float(cur_ex) if cur_ex is not None else None,
                    float(pri_ex) if pri_ex is not None else None,
                )
        if anom_sql_rows:
            for code, mean_p, std_p in db.execute(_ANOMALY_SQL, [anom_sql_rows]).fetchall():
                anom_stats[code] = (float(mean_p), float(std_p))

    trend_pct = bench_stats["trend"][0] if "trend" in bench_stats else None
    vol_pct = bench_stats["vol"][1] if "vol" in bench_stats else None
    latest_adv_pct, mean_adv_pct = breadth_stats

    regime_reasons: list[str] = []
    if regime_gaps or trend_pct is None or vol_pct is None or mean_adv_pct is None:
        regime_label: RegimeLabel = "unknown"
        regime_reasons.append("Insufficient benchmark or breadth history for regime classification.")
    elif vol_pct >= cfg.volatile_daily_std_pct:
        regime_label = "volatile"
        regime_reasons.append(
            f"Benchmark daily std dev {vol_pct:.2f}% >= experimental volatile threshold {cfg.volatile_daily_std_pct:.2f}%."
        )
    elif trend_pct >= cfg.trend_threshold_pct and mean_adv_pct >= cfg.rising_breadth_min_pct:
        regime_label = "rising"
        regime_reasons.append(
            f"Benchmark trend {trend_pct:+.2f}% >= +{cfg.trend_threshold_pct:.2f}% with mean advancing breadth {mean_adv_pct:.1f}% >= {cfg.rising_breadth_min_pct:.1f}%."
        )
    elif trend_pct <= -cfg.trend_threshold_pct and mean_adv_pct <= cfg.declining_breadth_max_pct:
        regime_label = "declining"
        regime_reasons.append(
            f"Benchmark trend {trend_pct:+.2f}% <= -{cfg.trend_threshold_pct:.2f}% with mean advancing breadth {mean_adv_pct:.1f}% <= {cfg.declining_breadth_max_pct:.1f}%."
        )
    else:
        regime_label = "sideways"
        if abs(trend_pct) < cfg.trend_threshold_pct:
            regime_reasons.append(
                f"Benchmark trend {trend_pct:+.2f}% within experimental sideways band +/-{cfg.trend_threshold_pct:.2f}%."
            )
        else:
            regime_reasons.append(
                f"Benchmark trend {trend_pct:+.2f}% not confirmed by mean advancing breadth {mean_adv_pct:.1f}%."
            )

    regime = MarketRegime(
        label=regime_label,
        trend_sessions=trend_days,
        volatility_sessions=vol_days,
        breadth_sessions=breadth_days,
        benchmark_trend_pct=trend_pct,
        benchmark_volatility_pct=vol_pct,
        latest_advancing_pct=latest_adv_pct,
        mean_advancing_pct=mean_adv_pct,
        eligible_breadth_securities=len(breadth_codes),
        reasons=tuple(regime_reasons),
        gaps=tuple(dict.fromkeys(regime_gaps)),
    )

    # Assemble Sector Rotation rows
    sector_rows: list[SectorRotationRow] = []
    for ind in sorted(by_industry):
        s_gaps: list[str] = []
        cur_codes = sector_cur_eligible[ind]
        pri_codes = sector_prior_eligible[ind]
        if not sec_cur_days:
            s_gaps.append(f"need {cfg.sector_window_sessions} prior sessions for sector window")
        elif not cur_codes:
            s_gaps.append("no aligned sector constituents")
        if sec_cur_days and not cur_bench_ok:
            s_gaps.append("incomplete matched market benchmark")

        s_pct, m_pct, s_adv, cur_ex, pri_ex = sector_stats.get(ind, (None, None, None, None, None))
        rs_mom: float | None = None
        if cur_ex is None:
            rot_state: RotationState = "unknown"
        elif not sec_prior_days:
            rot_state = "unknown"
            s_gaps.append(f"need {total_rot_len} prior sessions for rotation momentum")
        elif not prior_bench_ok:
            rot_state = "unknown"
            s_gaps.append("incomplete prior market benchmark")
        elif len(pri_codes) != len(cur_codes):
            rot_state = "unknown"
            s_gaps.append("constituent basket changed across windows")
        elif not pri_codes or pri_ex is None:
            rot_state = "unknown"
            s_gaps.append("incomplete prior sector history")
        else:
            rs_mom = cur_ex - pri_ex
            if abs(cur_ex) < cfg.rotation_deadband_pp:
                rot_state = "in_line"
            elif cur_ex >= cfg.rotation_deadband_pp and rs_mom >= 0.0:
                rot_state = "leading"
            elif cur_ex >= cfg.rotation_deadband_pp and rs_mom < 0.0:
                rot_state = "weakening"
            elif cur_ex <= -cfg.rotation_deadband_pp and rs_mom > 0.0:
                rot_state = "improving"
            else:
                rot_state = "lagging"

        sector_rows.append(SectorRotationRow(
            industry=ind,
            constituent_count=len(cur_codes),
            current_sessions=sec_cur_days,
            prior_sessions=sec_prior_days,
            sector_return_pct=s_pct,
            matched_benchmark_pct=m_pct,
            excess_vs_market_pp=cur_ex,
            prior_excess_vs_market_pp=pri_ex,
            rs_momentum_pp=rs_mom,
            latest_advancing_pct=s_adv,
            rotation_state=rot_state,
            gaps=tuple(dict.fromkeys(s_gaps)),
        ))

    # Assemble Security Anomaly rows
    anomaly_rows: list[SecurityAnomalyRow] = []
    for code in sorted(sec_meta):
        issuer, venue, ind = sec_meta[code]
        r_map = sec_returns[code]
        a_gaps: list[str] = []
        flags: list[str] = []
        ratios: list[float] = []

        last_p: float | None = None
        div_pct: float | None = None
        if latest_day is None or latest_day not in r_map:
            a_gaps.append("missing latest return")
        else:
            last_p = 100.0 * r_map[latest_day]
            if latest_day in market_ret:
                div_pct = last_p - 100.0 * market_ret[latest_day]
                ratios.append(abs(div_pct) / cfg.divergence_threshold_pct)
                if div_pct >= cfg.divergence_threshold_pct:
                    flags.append("benchmark_divergence_up")
                elif div_pct <= -cfg.divergence_threshold_pct:
                    flags.append("benchmark_divergence_down")
            else:
                a_gaps.append("missing matched benchmark on latest session")

        b_mean = b_std = z_val = None
        if not anom_base_days or code not in anom_stats:
            a_gaps.append(f"need {base_len} preceding returns for z-score baseline")
        else:
            b_mean, b_std = anom_stats[code]
            if last_p is not None:
                if b_std > 0.0:
                    z_val = (last_p - b_mean) / b_std
                    ratios.append(abs(z_val) / cfg.return_zscore_threshold)
                    if z_val >= cfg.return_zscore_threshold:
                        flags.append("return_shock_up")
                    elif z_val <= -cfg.return_zscore_threshold:
                        flags.append("return_shock_down")
                else:
                    a_gaps.append("zero baseline return volatility")

        rel_vol = range_mult = None
        bar_map = sec_bars.get(code)
        if bar_map is None:
            a_gaps.append("no daily bars")
        elif latest_day is None or latest_day not in bar_map or not vol_base_days or not all(d in bar_map for d in vol_base_days):
            a_gaps.append(f"need {vol_base_len} preceding daily bars")
        else:
            cur_vol, cur_rng = bar_map[latest_day]
            mean_vol = sum(bar_map[d][0] for d in vol_base_days) / len(vol_base_days)
            mean_rng = sum(bar_map[d][1] for d in vol_base_days) / len(vol_base_days)
            if mean_vol > 0.0:
                rel_vol = cur_vol / mean_vol
                ratios.append(rel_vol / cfg.relative_volume_threshold)
                if rel_vol >= cfg.relative_volume_threshold:
                    flags.append("volume_surge")
            else:
                a_gaps.append("zero prior volume")
            if mean_rng > 0.0:
                range_mult = cur_rng / mean_rng
                ratios.append(range_mult / cfg.range_expansion_threshold)
                if range_mult >= cfg.range_expansion_threshold:
                    flags.append("range_expansion")
            else:
                a_gaps.append("zero prior intraday range")

        sev = max(ratios) if ratios else None
        anomaly_rows.append(SecurityAnomalyRow(
            code=code,
            issuer=issuer,
            venue=venue,
            industry=ind,
            latest_session=latest_day,
            baseline_sessions=anom_base_days,
            last_pct=last_p,
            baseline_mean_pct=b_mean,
            baseline_std_pct=b_std,
            return_zscore=z_val,
            benchmark_divergence_pct=div_pct,
            relative_volume_multiple=rel_vol,
            range_expansion_multiple=range_mult,
            severity_ratio=sev,
            is_anomalous=bool(flags),
            triggered_flags=tuple(flags),
            gaps=tuple(dict.fromkeys(a_gaps)),
        ))

    return MarketConditions(
        config=cfg,
        cutoff=cutoff,
        source_id=manifest.source_id,
        batch_id=manifest.batch_id,
        calendar_version=manifest.calendar_version,
        universe=manifest.universe,
        snapshot_hash=screen.snapshot_hash,
        regime=regime,
        sectors=tuple(sector_rows),
        anomalies=tuple(anomaly_rows),
        exclusions=tuple(exclusions),
    )
