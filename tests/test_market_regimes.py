from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import json
from math import prod
from pathlib import Path
from statistics import pstdev
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError as SchemaError

from agentic_trading_lab.market import Fact, Listing, Move, Security
from agentic_trading_lab.market_observations import Bar, BarSeries, Split, Vintage
from agentic_trading_lab.market_regimes import ConditionConfig, market_conditions
from agentic_trading_lab.market_snapshot import (
    FictionalMarket,
    ListingPeriod,
    MarketBatch,
    MarketSnapshotPort,
    Universe,
    read_snapshot,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import ValidationError

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


class MarketRegimeTests(unittest.TestCase):
    def setUp(self):
        sample = json.loads((EXAMPLES / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(sample["request"])
        self.port = FictionalMarket(self.request.session)
        self.at = self.request.cutoff

    def _build_snapshot(
        self,
        *,
        prior_days: list[date],
        market_bps: list[int | None],
        sec_bps_by_code: dict[str, list[int | None]],
        industries: dict[str, str] | None = None,
        bars: tuple[BarSeries, ...] = (),
    ):
        """Construct an admitted fictional snapshot from basis-point daily returns (1 bp = 1 INR on 10,000 notional)."""
        decision_day = date(2026, 12, 17)
        next_day = date(2026, 12, 18)
        obs_time = session_cutoff_ist(prior_days[-1].isoformat(), "15:30")
        ind_map = industries or {c: "Passenger airlines" for c in sec_bps_by_code}

        listings = []
        periods = []
        facts = []
        moves = []

        for code in sorted(sec_bps_by_code):
            sec = Security(code, f"Issuer-{code}", ind_map[code], 20)
            lst = Listing(sec, "NSE", 100, obs_time)
            listings.append(lst)
            periods.append(ListingPeriod(lst, f"SYM{code}", "EQ", prior_days[0]))
            facts.append(Fact(
                sec.issuer, f"F-{code}", 1, "filing", "Quarterly disclosure.",
                "NSE", obs_time, obs_time, obs_time,
            ))
            for d, bp in zip(prior_days, sec_bps_by_code[code], strict=True):
                if bp is not None:
                    known = session_cutoff_ist(d.isoformat(), "09:16")
                    moves.append(Move(code, d, known, Decimal(bp)))

        for d, bp in zip(prior_days, market_bps, strict=True):
            if bp is not None:
                known = session_cutoff_ist(d.isoformat(), "09:16")
                moves.append(Move("market", d, known, Decimal(bp)))
                moves.append(Move("sector", d, known, Decimal(bp)))

        base_day = self.port.read(self.request.session).day
        day = replace(
            base_day,
            session=decision_day,
            previous_session=prior_days[-1],
            next_session=next_day,
            listings=tuple(listings),
            facts=tuple(facts),
            history=tuple(moves),
        )
        earliest = min([prior_days[0], *(b.start for b in bars)])
        periods = [replace(p, valid_from=earliest) for p in periods]
        if bars:
            cal_sessions = tuple(sorted({earliest, *prior_days, decision_day, next_day}))
            warmup: tuple[date, ...] = ()
        else:
            cal_sessions = (prior_days[-1], decision_day, next_day)
            warmup = tuple(prior_days[:-1])
        batch = MarketBatch(day, Universe("dec-v1", cal_sessions, tuple(periods)), bars=bars, warmup_sessions=warmup)
        port = Mock(spec=MarketSnapshotPort, source=self.port.source)
        port.read.return_value = batch
        return read_snapshot(self.request, port, at=self.at)

    def _weekdays_ending(self, count: int) -> list[date]:
        cur = date(2026, 12, 16)
        out = [cur]
        while len(out) < count:
            cur -= timedelta(days=1)
            if cur.weekday() < 5:
                out.append(cur)
        return list(reversed(out))

    def test_rising_declining_sideways_volatile_and_insufficient_history_regimes(self):
        days12 = self._weekdays_ending(12)

        # 1. Rising fixture: +60 bps/day (+0.6%/day -> 5d compounded ~ +3.036%), std 0%, 75% advancing breadth
        rising_snap = self._build_snapshot(
            prior_days=days12,
            market_bps=[60] * 12,
            sec_bps_by_code={
                "A": [80] * 12,
                "B": [70] * 12,
                "C": [50] * 12,
                "D": [-10] * 12,
            },
        )
        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch("psycopg.connect", side_effect=AssertionError("No database")):
            rising = market_conditions(rising_snap)
        self.assertEqual(rising.policy_status, "experimental_descriptive_only")
        self.assertEqual(rising.regime.label, "rising")
        self.assertAlmostEqual(rising.regime.benchmark_trend_pct, (1.006 ** 5 - 1.0) * 100.0)
        self.assertAlmostEqual(rising.regime.benchmark_volatility_pct, 0.0)
        self.assertAlmostEqual(rising.regime.mean_advancing_pct, 75.0)

        # 2. Declining fixture: -60 bps/day (-0.6%/day -> 5d compounded ~ -2.964%), std 0%, 25% advancing breadth
        declining_snap = self._build_snapshot(
            prior_days=days12,
            market_bps=[-60] * 12,
            sec_bps_by_code={
                "A": [-80] * 12,
                "B": [-70] * 12,
                "C": [-50] * 12,
                "D": [10] * 12,
            },
        )
        declining = market_conditions(declining_snap)
        self.assertEqual(declining.regime.label, "declining")
        self.assertAlmostEqual(declining.regime.benchmark_trend_pct, (0.994 ** 5 - 1.0) * 100.0)
        self.assertAlmostEqual(declining.regime.mean_advancing_pct, 25.0)

        # 3a. Sideways fixture (flat range-bound benchmark): +20, -20, +10, -10, 0 bps
        sideways_mkt = [10] * 7 + [20, -20, 10, -10, 0]
        sideways_snap = self._build_snapshot(
            prior_days=days12,
            market_bps=sideways_mkt,
            sec_bps_by_code={"A": sideways_mkt, "B": [-x for x in sideways_mkt]},
        )
        sideways = market_conditions(sideways_snap)
        self.assertEqual(sideways.regime.label, "sideways")
        self.assertLess(abs(sideways.regime.benchmark_trend_pct), 1.0)

        # 3b. Sideways fixture (positive index move unconfirmed by narrow 25% breadth)
        narrow_snap = self._build_snapshot(
            prior_days=days12,
            market_bps=[40] * 12,
            sec_bps_by_code={"A": [200] * 12, "B": [-20] * 12, "C": [-20] * 12, "D": [-20] * 12},
        )
        narrow = market_conditions(narrow_snap)
        self.assertEqual(narrow.regime.label, "sideways")
        self.assertIn("not confirmed by mean advancing breadth", narrow.regime.reasons[0])

        # 4. Volatile fixture: wide swings (+250, -200, +300, -250, +200 bps -> std ~ 2.41% >= 1.50%)
        vol_tail = [250, -200, 300, -250, 200]
        vol_mkt = [10] * 7 + vol_tail
        vol_snap = self._build_snapshot(
            prior_days=days12,
            market_bps=vol_mkt,
            sec_bps_by_code={"A": vol_mkt, "B": vol_mkt},
        )
        volatile = market_conditions(vol_snap)
        self.assertEqual(volatile.regime.label, "volatile")
        self.assertAlmostEqual(volatile.regime.benchmark_volatility_pct, pstdev([x / 100.0 for x in vol_tail]))

        # 5. Insufficient-history fixtures -> unknown (never bullish/rising or bearish/declining)
        short_days = self._weekdays_ending(3)
        short_snap = self._build_snapshot(
            prior_days=short_days,
            market_bps=[80, 80, 80],
            sec_bps_by_code={"A": [90, 90, 90], "B": [90, 90, 90]},
        )
        short_cond = market_conditions(short_snap)
        self.assertEqual(short_cond.regime.label, "unknown")
        self.assertTrue(any("trend window" in g for g in short_cond.regime.gaps))

        missing_bench_mkt = [60] * 10 + [None, 60]
        gap_snap = self._build_snapshot(
            prior_days=days12,
            market_bps=missing_bench_mkt,
            sec_bps_by_code={"A": [80] * 12, "B": [80] * 12},
        )
        gap_cond = market_conditions(gap_snap)
        self.assertEqual(gap_cond.regime.label, "unknown")
        self.assertIn("incomplete market benchmark on trend window", gap_cond.regime.gaps)

        one_stock_snap = self._build_snapshot(
            prior_days=days12,
            market_bps=[60] * 12,
            sec_bps_by_code={"A": [80] * 12},
        )
        self.assertEqual(market_conditions(one_stock_snap).regime.label, "unknown")

    def test_sector_rotation_quadrants_and_matched_benchmark_guards(self):
        days10 = self._weekdays_ending(10)
        # Benchmark is 0 bps every day so excess_vs_market_pp equals sector_return_pct exactly.
        mkt = [0] * 10
        # Prior 5 days (idx 0..4) vs Current 5 days (idx 5..9):
        # - Leading: prior +100 bps/d, current +150 bps/d (cur > 0, mom > 0)
        # - Weakening: prior +200 bps/d, current +80 bps/d (cur > 0, mom < 0)
        # - Improving: prior -200 bps/d, current -80 bps/d (cur < 0, mom > 0)
        # - Lagging: prior -80 bps/d, current -150 bps/d (cur < 0, mom < 0)
        # - In-line: prior 0 bps/d, current +2 bps/d (|cur| < 0.25 pp deadband)
        snap = self._build_snapshot(
            prior_days=days10,
            market_bps=mkt,
            sec_bps_by_code={
                "A": [100] * 5 + [150] * 5,
                "B": [200] * 5 + [80] * 5,
                "C": [-200] * 5 + [-80] * 5,
                "D": [-80] * 5 + [-150] * 5,
                "E": [0] * 5 + [2] * 5,
            },
            industries={
                "A": "Sec-Leading",
                "B": "Sec-Weakening",
                "C": "Sec-Improving",
                "D": "Sec-Lagging",
                "E": "Sec-Inline",
            },
        )
        cond = market_conditions(snap)
        by_ind = {s.industry: s for s in cond.sectors}
        self.assertEqual(by_ind["Sec-Leading"].rotation_state, "leading")
        self.assertAlmostEqual(by_ind["Sec-Leading"].excess_vs_market_pp, (1.015 ** 5 - 1.0) * 100.0)
        self.assertGreater(by_ind["Sec-Leading"].rs_momentum_pp, 0.0)

        self.assertEqual(by_ind["Sec-Weakening"].rotation_state, "weakening")
        self.assertLess(by_ind["Sec-Weakening"].rs_momentum_pp, 0.0)

        self.assertEqual(by_ind["Sec-Improving"].rotation_state, "improving")
        self.assertLess(by_ind["Sec-Improving"].excess_vs_market_pp, 0.0)
        self.assertGreater(by_ind["Sec-Improving"].rs_momentum_pp, 0.0)

        self.assertEqual(by_ind["Sec-Lagging"].rotation_state, "lagging")
        self.assertLess(by_ind["Sec-Lagging"].rs_momentum_pp, 0.0)

        self.assertEqual(by_ind["Sec-Inline"].rotation_state, "in_line")

        # Changing constituent basket across prior and current windows withholds rotation momentum (unknown).
        changed_basket = self._build_snapshot(
            prior_days=days10,
            market_bps=mkt,
            sec_bps_by_code={
                "A": [100] * 5 + [100] * 5,
                "N": [None] * 5 + [300] * 5,
            },
            industries={"A": "Airlines", "N": "Airlines"},
        )
        changed_sec = market_conditions(changed_basket).sectors[0]
        self.assertEqual(changed_sec.constituent_count, 2)
        self.assertIsNotNone(changed_sec.excess_vs_market_pp)
        self.assertIsNone(changed_sec.prior_excess_vs_market_pp)
        self.assertIsNone(changed_sec.rs_momentum_pp)
        self.assertEqual(changed_sec.rotation_state, "unknown")
        self.assertIn("constituent basket changed across windows", changed_sec.gaps)

        # Missing benchmark on one current window date fails closed to None/unknown.
        broken_bench = self._build_snapshot(
            prior_days=days10,
            market_bps=[0] * 9 + [None],
            sec_bps_by_code={"A": [100] * 10, "B": [100] * 10},
        )
        broken_sec = market_conditions(broken_bench).sectors[0]
        self.assertIsNone(broken_sec.excess_vs_market_pp)
        self.assertEqual(broken_sec.rotation_state, "unknown")
        self.assertIn("incomplete matched market benchmark", broken_sec.gaps)

    def test_pre_spike_anomaly_indicators_split_adjusted_volume_range_and_invariance(self):
        # 12 bar sessions -> 11 settled open-to-open returns (10 preceding baseline + 1 latest).
        bar_days = self._weekdays_ending(12)
        return_days = bar_days[1:]

        # Build A with 2-for-1 split before the last session:
        # Pre-split opens alternate 200, 202, 200, 202... (~ +/-1%), pre-split volume 50 shares (= 100 split-adj),
        # pre-split high-low range 2 INR on ~200 INR (= ~1% range).
        # Latest session (post-split): open jumps from 100 (adj) to 106 (+6% spike!), volume 250 (= 2.5x), high-low 109-103 (= 6/106 ~ 5.66% range > 2x).
        a_bars = []
        pre_opens = [200, 202, 200, 202, 200, 202, 200, 202, 200, 202, 200]
        for d, op in zip(bar_days[:-1], pre_opens, strict=True):
            stamp = session_cutoff_ist(d.isoformat(), "16:00")
            v = Vintage("daily", 1, stamp, stamp, stamp)
            a_bars.append(Bar(d, v, Decimal(op), Decimal(op + 1), Decimal(op - 1), Decimal(op), 50))
        last_d = bar_days[-1]
        last_stamp = session_cutoff_ist(last_d.isoformat(), "16:00")
        last_v = Vintage("daily", 1, last_stamp, last_stamp, last_stamp)
        a_bars.append(Bar(last_d, last_v, Decimal(106), Decimal(109), Decimal(103), Decimal(106), 250))
        split = Split(Vintage("split-a", 1, last_stamp, last_stamp, last_stamp), session_cutoff_ist(last_d.isoformat(), "08:00"), 2)
        series_a = BarSeries("A", "NSE", bar_days[0], bar_days[-1], tuple(a_bars), (split,))

        # B has constant 0% returns and zero volume/range -> zero baseline std/volume/range fail closed to None.
        b_bars = []
        for d in bar_days:
            stamp = session_cutoff_ist(d.isoformat(), "16:00")
            v = Vintage("daily", 1, stamp, stamp, stamp)
            b_bars.append(Bar(d, v, Decimal(100), Decimal(100), Decimal(100), Decimal(100), 0))
        series_b = BarSeries("B", "NSE", bar_days[0], bar_days[-1], tuple(b_bars))

        snap = self._build_snapshot(
            prior_days=return_days,
            market_bps=[10] * 11,
            sec_bps_by_code={"A": [0] * 11, "B": [0] * 11},
            bars=(series_a, series_b),
        )
        cond = market_conditions(snap)
        by_code = {r.code: r for r in cond.anomalies}

        a = by_code["A"]
        self.assertTrue(a.is_anomalous)
        self.assertEqual(set(a.triggered_flags), {
            "return_shock_up", "benchmark_divergence_up", "volume_surge", "range_expansion",
        })
        self.assertAlmostEqual(a.last_pct, 6.0)
        self.assertAlmostEqual(a.benchmark_divergence_pct, 5.9)
        # Split restates prior 5 volumes of 50 to 100 -> 250 / 100 = 2.5x
        self.assertAlmostEqual(a.relative_volume_multiple, 2.5)
        self.assertGreater(a.return_zscore, 5.0)
        self.assertGreater(a.range_expansion_multiple, 5.0)
        self.assertGreaterEqual(a.severity_ratio, 1.0)

        b = by_code["B"]
        self.assertFalse(b.is_anomalous)
        self.assertIsNone(b.return_zscore)
        self.assertIsNone(b.relative_volume_multiple)
        self.assertIsNone(b.range_expansion_multiple)
        self.assertIn("zero baseline return volatility", b.gaps)
        self.assertIn("zero prior volume", b.gaps)
        self.assertIn("zero prior intraday range", b.gaps)

        # Future moves, exact-cutoff moves, and reversed input order leave MarketConditions and condition_id identical.
        raw_batch = self.port.read(self.request.session)
        base_snap = read_snapshot(self.request, self.port, at=self.at)
        expected = market_conditions(base_snap)
        extra_moves = (
            replace(raw_batch.day.history[-1], known_at=self.at, change_inr=Decimal("4000")),
            replace(raw_batch.day.history[-1], end_session=raw_batch.day.next_session, change_inr=Decimal("-4000")),
        )
        shuffled_batch = replace(
            raw_batch,
            day=replace(
                raw_batch.day,
                listings=raw_batch.day.listings[::-1],
                history=extra_moves + raw_batch.day.history[::-1],
            ),
            universe=replace(raw_batch.universe, listings=raw_batch.universe.listings[::-1]),
        )
        p_mock = Mock(spec=MarketSnapshotPort, source=self.port.source)
        p_mock.read.return_value = shuffled_batch
        actual = market_conditions(read_snapshot(self.request, p_mock, at=self.at))
        self.assertEqual(actual, expected)
        self.assertEqual(actual.condition_id, expected.condition_id)

        # Invalid experimental threshold configuration and historical snapshots fail closed.
        with self.assertRaises(SchemaError):
            ConditionConfig(rising_breadth_min_pct=50.0, declining_breadth_max_pct=50.0)
        hist_source = replace(
            self.port.source, data_class="historical", authorization_id="upstox-analytics-v1",
            permitted_uses=("paper", "replay"), expires_at=self.at + timedelta(days=30),
        )
        h_port = Mock(spec=MarketSnapshotPort, source=hist_source)
        h_port.read.return_value = raw_batch
        hist_snap = read_snapshot(self.request, h_port, at=self.at, allow_historical=True)
        with self.assertRaisesRegex(ValidationError, "fictional"):
            market_conditions(hist_snap)
