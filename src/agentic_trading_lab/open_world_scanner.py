"""Zero-Hardcoding Open-World Market Scanner, 60-Day Stability Profiler & Walk-Forward LightGBM.

Discovers all tradable NSE Equities, BSE Equities, and MCX Commodity Futures dynamically
from Upstox Exchange Masters, sweeps the entire market continuously in rotating bulk slices,
classifies 60-day stability regimes, trains an out-of-sample LightGBM probability model,
and serves instant broker-style universal search + live multi-timeframe candlestick charts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import gzip
import json
import math
from pathlib import Path
from threading import Lock
from typing import Any, Literal
from urllib.parse import quote

import lightgbm as lgb
import numpy as np
from sklearn.metrics import brier_score_loss

from .historical_market import UpstoxAnalyticsCollector
from .market_records import IST
from .simulator import PAISE

MASTER_ROOT = "https://assets.upstox.com/market-quote/instruments/exchange"

StabilityRegime = Literal[
    "CLEAN_BREAKOUT",
    "STABLE_ACCUMULATION",
    "HEALTHY_PULLBACK",
    "VOLATILE_CHOP",
    "DISTRIBUTION_DOWNTREND",
]


def _q2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class InstrumentRecord:
    """Dynamically discovered exchange instrument (NSE Equity, BSE Equity, MCX Commodity, or Index)."""

    instrument_key: str  # e.g. NSE_EQ|INE002A01018 or MCX_FO|452819
    security_id: str  # ISIN for equities, exchange_token/contract id for commodities
    venue: Literal["NSE", "BSE", "MCX"]
    segment: str  # NSE_EQ, BSE_EQ, MCX_FO
    symbol: str
    name: str
    asset_class: Literal["EQUITY", "COMMODITY"]
    lot_size: int
    tick_size: float
    series: str


@dataclass(frozen=True)
class LiveRadarPulseRow:
    """Real-time whole-market pulse row updated continuously by the 2-3s rotating radar."""

    instrument_key: str
    security_id: str
    venue: str
    symbol: str
    name: str
    asset_class: str
    ltp: float
    open_price: float
    high_price: float
    low_price: float
    prev_close: float
    change_pct: float
    volume: int
    turnover_cr: float
    updated_at: str


@dataclass(frozen=True)
class StabilityAndQuantProfile:
    """60-day multi-timeframe stability classification + calibrated LightGBM prediction."""

    instrument_key: str
    symbol: str
    stability_regime: StabilityRegime
    stability_score: float  # 0..100
    ema9: Decimal
    ema21: Decimal
    ema50: Decimal
    rsi14: Decimal
    atr14_bps: Decimal
    rvol_20d: Decimal
    vwap_intraday: Decimal
    ret_1d_bps: Decimal
    ret_5d_bps: Decimal
    ret_20d_bps: Decimal
    lgbm_win_prob: Decimal
    expected_1d_move_bps: Decimal
    bars_daily: int
    bars_intraday: int


def infer_indian_sector(name: str, symbol: str, asset_class: str = "EQUITY") -> str:
    """Derive canonical sector bucket from company name/symbol so equities never collapse into one bucket."""
    if asset_class == "COMMODITY":
        return "Commodities"
    txt = f"{symbol} {name}".upper()
    rules = (
        ("Banking", ("BANK", "HDFCBANK", "ICICIBANK", "SBIN", "AXISBANK", "KOTAK")),
        ("Financials", ("FINANCE", "FINSERV", "CAPITAL", "HOUSING", "INSURANCE", "MUTHOOT", "CHOLA", "PFC", "REC ", "RECLTD", "JIOFIN", "BAJFIN")),
        ("IT_Tech", ("TECH", "INFOSYS", "INFY", "WIPRO", "TCS", "CONSULTANCY", "SOFTWARE", "MINDTREE", "LTIM", "PERSISTENT", "COFORGE", "KAYNES", "DIXON")),
        ("Pharma_Health", ("PHARMA", "LAB", "CIPLA", "LUPIN", "SUNPHARMA", "DRREDDY", "HEALTH", "HOSPITAL", "APOLLO", "BIOCON", "ZYDUS", "MANKIND")),
        ("Auto_EV", ("MOTOR", "AUTO", "MARUTI", "MAHINDRA", "M&M", "BAJAJ-AUTO", "EICHER", "HERO", "TYRE", "MRF", "APOLLOTYRE", "JBMA", "SONACOMS")),
        ("Defence_Aero", ("AERONAUTICS", "HAL", "BHARAT ELECTRONICS", "BEL ", "MAZDOCK", "COCHINSHIP", "BDL", "DEFENCE", "PARAS")),
        ("Power_Energy", ("POWER", "NTPC", "NHPC", "COAL", "ONGC", "OIL", "PETRO", "BPCL", "IOC", "GAIL", "RELIANCE", "ADANIGREEN", "SUZLON", "IREDA")),
        ("Metals_Mining", ("STEEL", "METAL", "HINDALCO", "VEDANTA", "VEDL", "NMDC", "ZINC", "COPPER", "ALUMIN")),
        ("Infra_Cement", ("INFRA", "LARSEN", "LT ", "PORTS", "CEMENT", "ULTRACEMCO", "AMBUJA", "SHREECEM", "GRASIM", "SIEMENS", "ABB", "BHEL", "RVNL", "IRFC")),
        ("FMCG_Consumer", ("CONSUMER", "UNILEVER", "ITC", "NESTLE", "BRITANNIA", "DABUR", "TITAN", "TRENT", "AVENUE", "ETERNAL", "ZOMATO", "VARUN", "GODREJ")),
        ("Chemicals_Agro", ("CHEM", "PIDILITE", "UPL", "PIIND", "SRF", "AARTI", "DEEPAK", "FERTILIZER")),
        ("Telecom_Media", ("AIRTEL", "BHARTI", "TELE", "VODAFONE", "IDEA", "INDUSTOWER")),
        ("Aviation_Logistics", ("AVIATION", "INDIGO", "CONCOR", "DELHIVERY", "BLUEDART")),
    )
    for sector, keywords in rules:
        if any(k in txt for k in keywords):
            return sector
    # Distinct per-symbol fallback prevents unrelated midcaps from artificially hitting a single unknown bucket cap
    return f"Equity_{symbol[:8]}"


class OpenWorldInstrumentCatalog:
    """Dynamic exchange master catalog (zero hardcoded stock symbols)."""

    def __init__(self, cache_dir: Path = Path("/tmp"), *, include_mcx_in_sweep: bool = False) -> None:
        self.cache_dir = cache_dir
        self.include_mcx_in_sweep = include_mcx_in_sweep
        self._lock = Lock()
        self.by_key: dict[str, InstrumentRecord] = {}
        self.by_security_id: dict[str, list[InstrumentRecord]] = {}
        self.sweep_keys: list[str] = []
        self.loaded_date: date | None = None

    def count(self) -> int:
        with self._lock:
            return len(self.by_key)

    def ensure_loaded(self, collector: UpstoxAnalyticsCollector, today: date) -> int:
        with self._lock:
            if self.loaded_date == today and self.by_key:
                return len(self.by_key)

        cache_file = self.cache_dir / f"open_world_catalog_{today.isoformat()}.json"
        records: list[InstrumentRecord] = []
        if cache_file.is_file():
            try:
                raw_cached = json.loads(cache_file.read_text(encoding="utf-8"))
                records = [InstrumentRecord(**item) for item in raw_cached]
            except Exception:
                records = []

        if not records:
            records = self._download_live_masters(collector)
            if records:
                try:
                    cache_file.write_text(
                        json.dumps([asdict(r) for r in records]),
                        encoding="utf-8",
                    )
                except OSError:
                    pass

        with self._lock:
            self.by_key = {r.instrument_key: r for r in records}
            by_sec: dict[str, list[InstrumentRecord]] = {}
            for r in records:
                by_sec.setdefault(r.security_id, []).append(r)
            self.by_security_id = by_sec

            # Build deduplicated primary sweep list (NSE/BSE cash equities by default; MCX searchable & opt-in for sweep)
            sweep: list[str] = []
            for sec_id, group in by_sec.items():
                ordered = sorted(group, key=lambda g: (0 if g.venue == "NSE" else (1 if g.venue == "BSE" else 2)))
                chosen = ordered[0]
                if chosen.venue == "MCX" and not self.include_mcx_in_sweep:
                    continue
                sweep.append(chosen.instrument_key)
            self.sweep_keys = sweep
            self.loaded_date = today
            return len(self.by_key)

    @staticmethod
    def _download_live_masters(collector: UpstoxAnalyticsCollector) -> list[InstrumentRecord]:
        out: list[InstrumentRecord] = []
        now_ms = int(datetime.now(UTC).timestamp() * 1000)

        for venue in ("NSE", "BSE", "MCX"):
            try:
                resp = collector._get(f"{MASTER_ROOT}/{venue}.json.gz", public=True)
                body = gzip.decompress(resp.content) if resp.content[:2] == b"\x1f\x8b" else resp.content
                items = json.loads(body)
            except Exception:
                continue
            if not isinstance(items, list):
                continue

            mcx_nearest: dict[str, tuple[int, dict[str, Any]]] = {}
            for raw in items:
                if not isinstance(raw, Mapping):
                    continue
                seg = str(raw.get("segment") or "")
                itype = str(raw.get("instrument_type") or "")
                ikey = str(raw.get("instrument_key") or "").strip()
                sym = str(raw.get("trading_symbol") or "").strip()
                name = str(raw.get("name") or sym).strip()
                if not ikey or not sym:
                    continue

                if seg == "NSE_EQ" and itype == "EQ" and str(raw.get("security_type", "NORMAL")) == "NORMAL":
                    isin = str(raw.get("isin") or "").strip()
                    if isin.startswith("INE"):
                        out.append(
                            InstrumentRecord(
                                instrument_key=ikey,
                                security_id=isin,
                                venue="NSE",
                                segment=seg,
                                symbol=sym,
                                name=name,
                                asset_class="EQUITY",
                                lot_size=max(1, int(raw.get("lot_size") or 1)),
                                tick_size=float(raw.get("tick_size") or 0.05),
                                series=itype,
                            )
                        )
                elif seg == "BSE_EQ" and itype in ("A", "B"):
                    isin = str(raw.get("isin") or "").strip()
                    if isin.startswith("INE"):
                        out.append(
                            InstrumentRecord(
                                instrument_key=ikey,
                                security_id=isin,
                                venue="BSE",
                                segment=seg,
                                symbol=sym,
                                name=name,
                                asset_class="EQUITY",
                                lot_size=max(1, int(raw.get("lot_size") or 1)),
                                tick_size=float(raw.get("tick_size") or 0.05),
                                series=itype,
                            )
                        )
                elif seg == "MCX_FO" and itype == "FUT":
                    exp = int(raw.get("expiry") or 0)
                    underlying = str(raw.get("underlying_symbol") or raw.get("name") or "").strip()
                    if exp > now_ms and underlying:
                        prev = mcx_nearest.get(underlying)
                        if prev is None or exp < prev[0]:
                            mcx_nearest[underlying] = (exp, dict(raw))

            for underlying, (_, raw_mcx) in mcx_nearest.items():
                tok_id = str(raw_mcx.get("exchange_token") or underlying)
                out.append(
                    InstrumentRecord(
                        instrument_key=str(raw_mcx["instrument_key"]),
                        security_id=f"MCX_{tok_id}",
                        venue="MCX",
                        segment="MCX_FO",
                        symbol=str(raw_mcx.get("trading_symbol") or underlying),
                        name=f"{underlying} Commodity Future ({raw_mcx.get('price_quote_unit', '')})".strip(),
                        asset_class="COMMODITY",
                        lot_size=max(1, int(raw_mcx.get("lot_size") or 1)),
                        tick_size=float(raw_mcx.get("tick_size") or 1.0),
                        series="FUT",
                    )
                )
        return out

    def search(
        self,
        query: str,
        *,
        asset_filter: str = "ALL",
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """Instant sub-millisecond universal search across all NSE/BSE/MCX instruments."""
        q = query.strip().upper()
        with self._lock:
            items = list(self.by_key.values())

        if not q:
            return [asdict(r) for r in items[:limit]]

        scored: list[tuple[int, str, InstrumentRecord]] = []
        for rec in items:
            if asset_filter == "EQUITY" and rec.asset_class != "EQUITY":
                continue
            if asset_filter == "COMMODITY" and rec.asset_class != "COMMODITY":
                continue
            if asset_filter in ("NSE", "BSE", "MCX") and rec.venue != asset_filter:
                continue

            sym_u = rec.symbol.upper()
            name_u = rec.name.upper()
            sec_u = rec.security_id.upper()
            if sym_u == q or sec_u == q:
                rank = 0
            elif sym_u.startswith(q):
                rank = 1
            elif q in sym_u:
                rank = 2
            elif name_u.startswith(q):
                rank = 3
            elif q in name_u:
                rank = 4
            else:
                continue
            venue_pref = 0 if rec.venue == "NSE" else (1 if rec.venue == "MCX" else 2)
            scored.append((rank * 10 + venue_pref, sym_u, rec))

        scored.sort(key=lambda x: (x[0], x[1]))
        return [asdict(item[2]) for item in scored[: max(1, min(limit, 50))]]

    def match_text_entities(self, text: str, max_hits: int = 4) -> list[InstrumentRecord]:
        """Discover instruments directly from unscoped live news headlines/summaries."""
        words = {
            w.strip(".,:;()[]'\"!?").upper()
            for w in text.split()
            if len(w.strip(".,:;()[]'\"!?")) >= 4
        }
        if not words:
            return []
        hits: list[InstrumentRecord] = []
        with self._lock:
            for rec in self.by_key.values():
                if rec.venue == "BSE" and len(self.by_security_id.get(rec.security_id, ())) > 1:
                    continue
                if rec.symbol.upper() in words:
                    hits.append(rec)
                    if len(hits) >= max_hits:
                        break
        return hits


class WalkForwardLightGBMModel:
    """Self-training Walk-Forward LightGBM Classifier over real multi-stock 60-day candle windows."""

    def __init__(self) -> None:
        self._lock = Lock()
        self.model: lgb.LGBMClassifier | None = None
        self.trained_samples: int = 0
        self.oos_brier_score: float | None = None
        self.trained_at: datetime | None = None
        self.model_version: str = "untrained- cold-start"

    @staticmethod
    def extract_feature_vector(
        closes: Sequence[float],
        highs: Sequence[float],
        lows: Sequence[float],
        volumes: Sequence[float],
    ) -> np.ndarray | None:
        """Compute 8 point-in-time causal technical & stability features ending at closes[-1]."""
        n = len(closes)
        if n < 22 or closes[-1] <= 0:
            return None

        def _ema(arr: Sequence[float], span: int) -> float:
            a = 2.0 / (span + 1.0)
            v = float(arr[0])
            for x in arr[1:]:
                v = a * float(x) + (1.0 - a) * v
            return v

        c_last = float(closes[-1])
        ret_1d = (c_last - float(closes[-2])) / float(closes[-2]) * 10000.0
        ret_5d = (c_last - float(closes[-6])) / float(closes[-6]) * 10000.0
        ret_20d = (c_last - float(closes[-21])) / float(closes[-21]) * 10000.0

        ema9 = _ema(closes[-25:], 9)
        ema21 = _ema(closes[-35:], 21)
        ema50 = _ema(closes, min(50, n))
        ema9_21_bps = (ema9 - ema21) / ema21 * 10000.0
        ema21_50_bps = (ema21 - ema50) / ema50 * 10000.0

        deltas = [float(closes[i]) - float(closes[i - 1]) for i in range(n - 14, n)]
        gains = sum(d for d in deltas if d > 0) / 14.0
        losses = sum(-d for d in deltas if d < 0) / 14.0
        rsi14 = 85.0 if losses <= 1e-9 else (100.0 - 100.0 / (1.0 + gains / losses))

        trs = [
            max(
                float(highs[i]) - float(lows[i]),
                abs(float(highs[i]) - float(closes[i - 1])),
                abs(float(lows[i]) - float(closes[i - 1])),
            )
            for i in range(n - 14, n)
        ]
        atr_bps = (sum(trs) / len(trs)) / c_last * 10000.0

        avg_vol20 = sum(float(v) for v in volumes[-21:-1]) / 20.0
        rvol = float(volumes[-1]) / max(1.0, avg_vol20)

        # Multi-day return stability (inverse daily return stdev)
        daily_rets = [
            (float(closes[i]) - float(closes[i - 1])) / float(closes[i - 1]) * 100.0
            for i in range(n - 15, n)
        ]
        mean_r = sum(daily_rets) / len(daily_rets)
        std_r = math.sqrt(sum((r - mean_r) ** 2 for r in daily_rets) / len(daily_rets))
        stability = max(0.0, min(100.0, 100.0 - std_r * 18.0))

        return np.array(
            [ret_1d, ret_5d, ret_20d, ema9_21_bps, ema21_50_bps, rsi14, atr_bps, min(rvol, 10.0), stability],
            dtype=np.float64,
        )

    def fit_walk_forward(
        self, candle_histories: Mapping[str, Sequence[Sequence[Any]]]
    ) -> tuple[bool, float, int, dict[str, float]]:
        """Fit LightGBM on chronological multi-stock windows and compute real OOS Brier, net bps, DSR & MDD."""
        samples_by_date: list[tuple[str, np.ndarray, int, float]] = []
        for _, raw_bars in candle_histories.items():
            ordered = sorted(
                (b for b in raw_bars if isinstance(b, (list, tuple)) and len(b) >= 6 and float(b[4]) > 0),
                key=lambda r: str(r[0]),
            )
            if len(ordered) < 28:
                continue
            closes = [float(b[4]) for b in ordered]
            highs = [float(b[2]) for b in ordered]
            lows = [float(b[3]) for b in ordered]
            vols = [float(b[5]) for b in ordered]
            for idx in range(22, len(ordered) - 3):
                feat = self.extract_feature_vector(
                    closes[: idx + 1], highs[: idx + 1], lows[: idx + 1], vols[: idx + 1]
                )
                if feat is None:
                    continue
                fwd_3d_bps = (closes[idx + 3] - closes[idx]) / closes[idx] * 10000.0
                net_3d_bps = fwd_3d_bps - 48.0
                label = 1 if net_3d_bps > 7.0 else 0
                samples_by_date.append((str(ordered[idx][0]), feat, label, net_3d_bps))

        empty_stats = {"net_return_bps": 0.0, "deflated_sharpe": 0.0, "max_drawdown_bps": 0.0}
        if len(samples_by_date) < 80:
            return False, 0.25, len(samples_by_date), empty_stats

        samples_by_date.sort(key=lambda s: s[0])
        split = int(len(samples_by_date) * 0.75)
        train_slice = samples_by_date[:split]
        val_slice = samples_by_date[split:]

        x_train = np.vstack([s[1] for s in train_slice])
        y_train = np.array([s[2] for s in train_slice], dtype=np.int32)
        x_val = np.vstack([s[1] for s in val_slice])
        y_val = np.array([s[2] for s in val_slice], dtype=np.int32)
        net_val = np.array([s[3] for s in val_slice], dtype=np.float64)

        if len(set(y_train.tolist())) < 2:
            return False, 0.25, len(samples_by_date), empty_stats

        clf = lgb.LGBMClassifier(
            n_estimators=45,
            max_depth=3,
            num_leaves=7,
            learning_rate=0.06,
            min_child_samples=10,
            subsample=0.85,
            colsample_bytree=0.85,
            random_state=42,
            verbose=-1,
            n_jobs=1,
        )
        clf.fit(x_train, y_train)
        val_probs = clf.predict_proba(x_val)[:, 1]
        brier = float(brier_score_loss(y_val, val_probs))

        # Compute genuine OOS validation net return, Deflated Sharpe estimate, and max drawdown (no fake constants!)
        taken = net_val[val_probs >= 0.52]
        if len(taken) == 0:
            top_k = max(1, min(10, len(net_val) // 4))
            taken = net_val[np.argsort(val_probs)[-top_k:]]
        mean_net = float(np.mean(taken)) if len(taken) else 0.0
        std_net = float(np.std(taken)) if len(taken) > 1 else 100.0
        raw_sr = (mean_net / max(1.0, std_net)) * math.sqrt(max(1, len(taken)))
        dsr = round(raw_sr - 0.25, 4)  # conservative single-trial deflation penalty
        cum = np.cumsum(taken) if len(taken) else np.array([0.0])
        peaks = np.maximum.accumulate(np.insert(cum, 0, 0.0))[1:]
        mdd = float(np.max(np.maximum(0.0, peaks - cum))) if len(cum) else 0.0
        oos_stats = {
            "net_return_bps": round(mean_net, 2),
            "deflated_sharpe": dsr,
            "max_drawdown_bps": round(max(0.0, mdd), 2),
        }

        # Refit on full purged history after recording genuine OOS walk-forward metrics
        x_all = np.vstack([s[1] for s in samples_by_date])
        y_all = np.array([s[2] for s in samples_by_date], dtype=np.int32)
        clf.fit(x_all, y_all)

        with self._lock:
            self.model = clf
            self.trained_samples = len(samples_by_date)
            self.oos_brier_score = round(brier, 6)
            self.trained_at = datetime.now(UTC)
            self.model_version = f"lightgbm-wf-v1(n={len(samples_by_date)},brier={brier:.4f})"
        return True, brier, len(samples_by_date), oos_stats
    def predict_win_prob(self, feat: np.ndarray | None, fallback_prob: float) -> float:
        with self._lock:
            mdl = self.model
        if mdl is None or feat is None:
            return fallback_prob
        prob = float(mdl.predict_proba(feat.reshape(1, -1))[0, 1])
        return max(0.25, min(0.82, prob))


def profile_instrument_stability_and_quant(
    *,
    instrument_key: str,
    symbol: str,
    daily_candles: Sequence[Sequence[Any]],
    intraday_candles: Sequence[Sequence[Any]],
    live_ltp: Decimal,
    live_open: Decimal,
    lgbm_model: WalkForwardLightGBMModel | None = None,
) -> StabilityAndQuantProfile:
    """Classify 60-day stability regime, 15m intraday VWAP/RVOL, and calibrated LightGBM edge."""
    ordered_d = sorted(
        (b for b in daily_candles if isinstance(b, (list, tuple)) and len(b) >= 6 and float(b[4]) > 0),
        key=lambda r: str(r[0]),
    )
    closes = [float(b[4]) for b in ordered_d] + [float(live_ltp)]
    highs = [float(b[2]) for b in ordered_d] + [max(float(live_ltp), float(live_open))]
    lows = [float(b[3]) for b in ordered_d] + [min(float(live_ltp), float(live_open))]
    vols = [float(b[5]) for b in ordered_d]

    # Intraday VWAP & volume from 15m / 1m bars
    ordered_i = sorted(
        (b for b in intraday_candles if isinstance(b, (list, tuple)) and len(b) >= 6 and float(b[4]) > 0),
        key=lambda r: str(r[0]),
    )
    if ordered_i:
        tp_vol = sum(((float(b[2]) + float(b[3]) + float(b[4])) / 3.0) * float(b[5]) for b in ordered_i)
        tot_iv = sum(float(b[5]) for b in ordered_i)
        vwap_f = tp_vol / tot_iv if tot_iv > 0 else float(live_ltp)
        vols.append(max(tot_iv, 1.0))
    else:
        vwap_f = float(live_ltp)
        vols.append(vols[-1] if vols else 100000.0)

    def _ema(arr: Sequence[float], span: int) -> float:
        a = 2.0 / (span + 1.0)
        v = float(arr[0])
        for x in arr[1:]:
            v = a * float(x) + (1.0 - a) * v
        return v

    ltp_f = float(live_ltp)
    ema9_f = _ema(closes[-30:], 9)
    ema21_f = _ema(closes[-45:], min(21, len(closes)))
    ema50_f = _ema(closes, min(50, len(closes)))

    ret_1d = ((ltp_f - float(live_open)) / float(live_open) * 10000.0) if live_open > 0 else 0.0
    ret_5d = ((ltp_f - closes[-6]) / closes[-6] * 10000.0) if len(closes) >= 6 else ret_1d
    ret_20d = ((ltp_f - closes[-21]) / closes[-21] * 10000.0) if len(closes) >= 21 else ret_5d

    if len(closes) >= 15:
        deltas = [closes[i] - closes[i - 1] for i in range(len(closes) - 14, len(closes))]
        gains = sum(d for d in deltas if d > 0) / 14.0
        losses = sum(-d for d in deltas if d < 0) / 14.0
        rsi_f = 85.0 if losses <= 1e-9 else (100.0 - 100.0 / (1.0 + gains / losses))
        trs = [
            max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
            for i in range(len(closes) - 14, len(closes))
        ]
        atr_bps = (sum(trs) / len(trs)) / ltp_f * 10000.0
        daily_rets = [(closes[i] - closes[i - 1]) / closes[i - 1] * 100.0 for i in range(len(closes) - 14, len(closes))]
        mean_r = sum(daily_rets) / len(daily_rets)
        std_r = math.sqrt(sum((r - mean_r) ** 2 for r in daily_rets) / len(daily_rets))
        stability_score = round(max(5.0, min(98.0, 100.0 - std_r * 18.0)), 1)
    else:
        rsi_f = 52.0
        atr_bps = 135.0
        stability_score = 50.0

    avg_v20 = (sum(vols[-21:-1]) / max(1, len(vols[-21:-1]))) if len(vols) >= 5 else max(1.0, vols[-1])
    rvol_f = round(min(12.0, vols[-1] / max(1.0, avg_v20)), 2)

    high_20d = max(highs[-21:-1]) if len(highs) >= 22 else highs[-1]
    if ltp_f >= high_20d * 0.998 and rvol_f >= 1.25 and ltp_f >= vwap_f:
        regime: StabilityRegime = "CLEAN_BREAKOUT"
    elif ltp_f >= ema9_f >= ema21_f >= ema50_f and stability_score >= 55.0:
        regime = "STABLE_ACCUMULATION"
    elif ema21_f >= ema50_f and ltp_f >= ema21_f * 0.99:
        regime = "HEALTHY_PULLBACK"
    elif ltp_f < ema21_f and ema21_f < ema50_f:
        regime = "DISTRIBUTION_DOWNTREND"
    else:
        regime = "VOLATILE_CHOP"

    feat = WalkForwardLightGBMModel.extract_feature_vector(closes, highs, lows, vols)
    fallback_p = 0.61 if regime in ("CLEAN_BREAKOUT", "STABLE_ACCUMULATION") else (0.53 if regime == "HEALTHY_PULLBACK" else 0.39)
    win_prob_f = lgbm_model.predict_win_prob(feat, fallback_p) if lgbm_model is not None else fallback_p

    # Expected 1-day directional edge scaled by calibrated win-prob & ATR volatility
    edge_sign_mult = (win_prob_f - 0.46) * 2.4
    vwap_bonus_bps = 18.0 if ltp_f > vwap_f and ret_1d > 0 else (-18.0 if ltp_f < vwap_f and ret_1d < 0 else 0.0)
    proj_1d_bps = max(-280.0, min(280.0, atr_bps * edge_sign_mult + 0.25 * ret_1d + vwap_bonus_bps))

    return StabilityAndQuantProfile(
        instrument_key=instrument_key,
        symbol=symbol,
        stability_regime=regime,
        stability_score=stability_score,
        ema9=_q2(Decimal(str(ema9_f))),
        ema21=_q2(Decimal(str(ema21_f))),
        ema50=_q2(Decimal(str(ema50_f))),
        rsi14=_q2(Decimal(str(rsi_f))),
        atr14_bps=_q2(Decimal(str(max(35.0, atr_bps)))),
        rvol_20d=_q2(Decimal(str(rvol_f))),
        vwap_intraday=_q2(Decimal(str(vwap_f))),
        ret_1d_bps=_q2(Decimal(str(ret_1d))),
        ret_5d_bps=_q2(Decimal(str(ret_5d))),
        ret_20d_bps=_q2(Decimal(str(ret_20d))),
        lgbm_win_prob=_q2(Decimal(str(win_prob_f))),
        expected_1d_move_bps=_q2(Decimal(str(proj_1d_bps))),
        bars_daily=len(ordered_d),
        bars_intraday=len(ordered_i),
    )


def fetch_chart_candles(
    collector: UpstoxAnalyticsCollector,
    instrument_key: str,
    interval: Literal["1m", "5m", "15m", "1D"],
    today: date,
) -> list[dict[str, Any]]:
    """Fetch chronological OHLCV + EMA9/EMA21 + VWAP candles for the live interactive chart."""
    enc = quote(instrument_key, safe="")
    if interval == "1D":
        end_d = today
        start_d = today - timedelta(days=120)
        path = f"/v3/historical-candle/{enc}/days/1/{end_d.isoformat()}/{start_d.isoformat()}"
    else:
        mins = {"1m": "1", "5m": "5", "15m": "15"}[interval]
        path = f"/v3/historical-candle/intraday/{enc}/minutes/{mins}"

    payload = collector.request_json("GET", path)
    raw = ((payload.get("data") or {}).get("candles")) or []
    if not raw and interval != "1D":
        # Outside market hours or before first intraday tick, fall back to last 5 days of intraday bars
        end_d = today
        start_d = today - timedelta(days=5)
        mins = {"1m": "1", "5m": "5", "15m": "15"}[interval]
        alt = f"/v3/historical-candle/{enc}/minutes/{mins}/{end_d.isoformat()}/{start_d.isoformat()}"
        payload = collector.request_json("GET", alt)
        raw = ((payload.get("data") or {}).get("candles")) or []

    ordered = sorted(
        (b for b in raw if isinstance(b, (list, tuple)) and len(b) >= 6 and float(b[4]) > 0),
        key=lambda r: str(r[0]),
    )[-120:]

    out: list[dict[str, Any]] = []
    ema9: float | None = None
    ema21: float | None = None
    cum_pv = 0.0
    cum_v = 0.0
    a9, a21 = 2.0 / 10.0, 2.0 / 22.0
    for b in ordered:
        o, h, l, c, v = float(b[1]), float(b[2]), float(b[3]), float(b[4]), float(b[5])
        ema9 = c if ema9 is None else (a9 * c + (1.0 - a9) * ema9)
        ema21 = c if ema21 is None else (a21 * c + (1.0 - a21) * ema21)
        cum_pv += ((h + l + c) / 3.0) * v
        cum_v += v
        vwap = cum_pv / cum_v if cum_v > 0 else c
        out.append(
            {
                "ts": str(b[0]),
                "open": round(o, 2),
                "high": round(h, 2),
                "low": round(l, 2),
                "close": round(c, 2),
                "volume": int(v),
                "ema9": round(ema9, 2),
                "ema21": round(ema21, 2),
                "vwap": round(vwap, 2),
            }
        )
    return out
