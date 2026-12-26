"""Real-Time Secondary Brain (PostgreSQL FTS + pgvector Hybrid RAG) & Multi-Bar Quant Features.

Connects live Upstox V3 historical daily candles (RSI-14, EMA-9/21, ATR-14, 5D Momentum),
Upstox V2 company fundamentals/shareholding, live instrument news, and FII/DII cash flows
into research_v1.evidence_documents + evidence_passages + passage_embeddings (pgvector),
and provides Reciprocal-Rank-Fusion (RRF) retrieval + OmniRoute AI BUY & SELL evaluation.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from psycopg.rows import dict_row

from .historical_market import UpstoxAnalyticsCollector
from .llm_reader import DeterministicHashEmbeddingAdapter
from .market import market_digest
from .market_records import IST
from .research_pool import Database, transaction
from .simulator import PAISE

_EMBEDDER = DeterministicHashEmbeddingAdapter(vector_version="local-hash-8d-v1", dimensions=8)
_SYNTHETIC_3D = "[1.00000000,0.00000000,0.00000000]"


def _q2(val: Decimal) -> Decimal:
    return val.quantize(PAISE, rounding=ROUND_HALF_UP)


def _vec_str(vec: Sequence[float]) -> str:
    return "[" + ",".join(f"{float(v):.8f}" for v in vec) + "]"


@dataclass(frozen=True)
class MultiBarTechnicals:
    """Real multi-candle technical indicators computed from Upstox V3 daily bars + live LTP."""

    ema9: Decimal
    ema21: Decimal
    rsi14: Decimal
    atr14_bps: Decimal
    ret_5d_bps: Decimal
    intraday_ret_bps: Decimal
    trend_regime: str  # "UPTREND", "PULLBACK", "DOWNTREND", "RANGE"
    expected_gross_move_bps: Decimal
    win_probability: Decimal
    bars_used: int


def compute_candle_technicals(
    daily_candles: Sequence[Sequence[Any]],
    *,
    live_ltp: Decimal,
    live_open: Decimal,
) -> MultiBarTechnicals:
    """Compute EMA-9, EMA-21, RSI-14, ATR-14, and 5D return from chronological daily candles + live LTP."""
    intraday_bps = (
        _q2((live_ltp - live_open) * Decimal("10000") / live_open)
        if live_open > 0
        else Decimal("0.00")
    )
    # Upstox V3 candles arrive newest-first; sort oldest-first by timestamp string
    ordered = sorted(
        (c for c in daily_candles if isinstance(c, (list, tuple)) and len(c) >= 5),
        key=lambda row: str(row[0]),
    )
    closes = [float(row[4]) for row in ordered if float(row[4]) > 0]
    highs = [float(row[2]) for row in ordered if float(row[4]) > 0]
    lows = [float(row[3]) for row in ordered if float(row[4]) > 0]
    closes.append(float(live_ltp))
    highs.append(max(float(live_ltp), float(live_open)))
    lows.append(min(float(live_ltp), float(live_open)))

    if len(closes) < 6:
        proj = max(Decimal("-250"), min(Decimal("250"), _q2(intraday_bps * Decimal("0.85"))))
        prob = Decimal("0.58") if proj >= Decimal("75") else Decimal("0.42")
        return MultiBarTechnicals(
            ema9=live_ltp,
            ema21=live_ltp,
            rsi14=Decimal("50.00"),
            atr14_bps=Decimal("120.00"),
            ret_5d_bps=intraday_bps,
            intraday_ret_bps=intraday_bps,
            trend_regime="RANGE",
            expected_gross_move_bps=proj,
            win_probability=prob,
            bars_used=len(closes),
        )

    def _ema(series: list[float], span: int) -> float:
        alpha = 2.0 / (span + 1.0)
        val = series[0]
        for px in series[1:]:
            val = alpha * px + (1.0 - alpha) * val
        return val

    ema9_f = _ema(closes, 9)
    ema21_f = _ema(closes, min(21, len(closes)))

    # Wilder / standard 14-period RSI
    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))][-14:]
    gains = [d for d in deltas if d > 0]
    losses = [-d for d in deltas if d < 0]
    avg_gain = sum(gains) / len(deltas)
    avg_loss = sum(losses) / len(deltas)
    if avg_loss <= 1e-9:
        rsi_f = 85.0 if avg_gain > 0 else 50.0
    else:
        rs = avg_gain / avg_loss
        rsi_f = 100.0 - (100.0 / (1.0 + rs))

    # 14-bar ATR in basis points
    trs: list[float] = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        trs.append(tr)
    atr_f = (sum(trs[-14:]) / max(1, len(trs[-14:]))) / closes[-1] * 10000.0
    ret_5d_f = ((closes[-1] - closes[-6]) / closes[-6]) * 10000.0

    ltp_f = closes[-1]
    if ltp_f > ema9_f >= ema21_f:
        regime = "UPTREND"
    elif ltp_f < ema9_f and ema9_f >= ema21_f:
        regime = "PULLBACK"
    elif ltp_f < ema9_f < ema21_f:
        regime = "DOWNTREND"
    else:
        regime = "RANGE"

    # Multi-factor expected swing move (bps): combines multi-day trend, 5D momentum & intraday confirmation
    trend_spread_bps = ((ema9_f - ema21_f) / ema21_f) * 10000.0
    rsi_adj = 25.0 if 48.0 <= rsi_f <= 68.0 else (-35.0 if rsi_f > 76.0 or rsi_f < 34.0 else 0.0)
    composite_bps = (0.45 * float(intraday_bps)) + (0.25 * ret_5d_f) + (0.35 * trend_spread_bps) + rsi_adj
    bounded_bps = max(-300.0, min(300.0, composite_bps))

    # Calibrated win probability bounded [0.32, 0.74] via logistic transform
    logit = (bounded_bps - 45.0) / max(40.0, atr_f * 0.6)
    win_p = 0.32 + 0.42 * (1.0 / (1.0 + math.exp(-max(-4.0, min(4.0, logit)))))

    return MultiBarTechnicals(
        ema9=_q2(Decimal(str(ema9_f))),
        ema21=_q2(Decimal(str(ema21_f))),
        rsi14=_q2(Decimal(str(rsi_f))),
        atr14_bps=_q2(Decimal(str(atr_f))),
        ret_5d_bps=_q2(Decimal(str(ret_5d_f))),
        intraday_ret_bps=intraday_bps,
        trend_regime=regime,
        expected_gross_move_bps=_q2(Decimal(str(bounded_bps))),
        win_probability=_q2(Decimal(str(win_p))),
        bars_used=len(closes),
    )


class LiveSecondaryBrain:
    """PostgreSQL 17 + pgvector + FTS Secondary Brain storing live fundamentals, news, FII/DII & lessons."""

    def __init__(
        self,
        *,
        ingest_dsn: Database | str | None,
        reader_dsn: Database | str | None,
        experiment_id: str,
        book_id: str,
        data_class: str = "forward_paper",
        authorization_id: str = "owner-upstox-semantic-v1",
        embed_api_base: str | None = None,
        embed_api_key_path: Path | None = None,
        embed_model_id: str = "vio/amazon.titan-embed-text-v2:0",
    ) -> None:
        self.ingest_dsn = ingest_dsn
        self.reader_dsn = reader_dsn
        self.experiment_id = experiment_id
        self.book_id = book_id
        self.data_class = data_class
        self.authorization_id = authorization_id
        self.embed_api_base = embed_api_base.rstrip("/") if embed_api_base else None
        self.embed_api_key_path = embed_api_key_path
        self.embed_model_id = embed_model_id
        self._embed_http = httpx.Client(timeout=12.0, trust_env=False)
        self._daily_candle_cache: dict[tuple[str, date], list[list[Any]]] = {}
        self._intraday_candle_cache: dict[str, tuple[datetime, list[list[Any]]]] = {}
        self._synced_issuers_today: set[tuple[str, date]] = set()
        self._last_flows_sync_day: date | None = None
        self._last_news_sync_ts: datetime | None = None

    def _compute_embedding(self, text: str) -> tuple[str, list[float]]:
        """Use 1024-D VIO Titan semantic embeddings when OmniRoute is reachable; fallback to local-hash-8d-v1."""
        if self.embed_api_base and self.embed_api_key_path and self.embed_api_key_path.is_file():
            try:
                key = self.embed_api_key_path.read_text(encoding="utf-8").strip()
                resp = self._embed_http.post(
                    f"{self.embed_api_base}/embeddings",
                    headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": self.embed_model_id, "input": text[:3000]},
                )
                if resp.status_code == 200:
                    vec = (resp.json().get("data") or [{}])[0].get("embedding") or []
                    if len(vec) == 1024:
                        return "vio-titan-1024-v2", [float(x) for x in vec]
            except Exception:
                pass
        return _EMBEDDER.vector_version, list(_EMBEDDER.embed([text], permitted_uses=("paper",))[0])

    def fetch_cached_daily_candles(
        self,
        collector: UpstoxAnalyticsCollector,
        instrument_key: str,
        today_ist: date,
    ) -> list[list[Any]]:
        cache_key = (instrument_key, today_ist)
        if cache_key in self._daily_candle_cache:
            return self._daily_candle_cache[cache_key]
        end_day = today_ist - timedelta(days=1)
        start_day = end_day - timedelta(days=80)
        path = f"/v3/historical-candle/{quote(instrument_key, safe='')}/days/1/{end_day.isoformat()}/{start_day.isoformat()}"
        try:
            payload = collector.request_json("GET", path)
            candles = ((payload.get("data") or {}).get("candles")) or []
            valid = [list(c) for c in candles if isinstance(c, (list, tuple)) and len(c) >= 6]
        except Exception:
            valid = []
        self._daily_candle_cache[cache_key] = valid
        return valid

    def fetch_cached_intraday_candles(
        self,
        collector: UpstoxAnalyticsCollector,
        instrument_key: str,
        now_utc: datetime,
    ) -> list[list[Any]]:
        prev = self._intraday_candle_cache.get(instrument_key)
        if prev is not None and (now_utc - prev[0]).total_seconds() < 90.0:
            return prev[1]
        path = f"/v3/historical-candle/intraday/{quote(instrument_key, safe='')}/minutes/15"
        try:
            payload = collector.request_json("GET", path)
            candles = ((payload.get("data") or {}).get("candles")) or []
            valid = [list(c) for c in candles if isinstance(c, (list, tuple)) and len(c) >= 6]
        except Exception:
            valid = []
        self._intraday_candle_cache[instrument_key] = (now_utc, valid)
        return valid

    def ingest_evidence_passage(
        self,
        *,
        evidence_id: str,
        revision_id: str,
        evidence_type: str,
        issuer_id: str,
        scope_level: str,
        granularity: str,
        title: str,
        heading: str,
        passage: str,
        decision_ts: datetime,
    ) -> bool:
        """Store an immutable dated document + FTS + 8-D pgvector embedding into Secondary Brain."""
        if not self.ingest_dsn or not passage.strip():
            return False
        ts_utc = decision_ts.astimezone(UTC)
        pub_ts = ts_utc - timedelta(seconds=2)
        doc_sha = market_digest((evidence_id, revision_id, heading, passage))
        vec_version, vec = self._compute_embedding(f"{heading} {passage}")
        batch_id = f"live-kb-{decision_ts.astimezone(IST).date().isoformat()}"
        settled = evidence_type == "settled_case"

        with transaction(self.ingest_dsn) as conn:
            row = conn.execute(
                """
                INSERT INTO research_v1.evidence_documents (
                    batch_id, scope, experiment_id, book_id, data_class, authorization_id,
                    evidence_id, revision_id, evidence_type, issuer_id, trading_horizon,
                    scope_level, granularity, source_path, title, document_sha256,
                    ingestion_revision_sha256, publication_status, access_roles,
                    observation_date, published_at, received_at, available_from,
                    requires_settlement, settlement_status, settled_at
                ) VALUES (
                    %s, 'experiment', %s, NULL, %s, %s,
                    %s, %s, 'note', %s, 'swing_1_5d',
                    %s, %s, 'upstox://live-readonly', %s, %s,
                    %s, 'approved', ARRAY['researcher','analyst','critic'],
                    %s, %s, %s, %s,
                    false, NULL, NULL
                )
                ON CONFLICT (batch_id, experiment_id, book_id, revision_id) DO NOTHING
                RETURNING document_id
                """,
                (
                    batch_id,
                    self.experiment_id,
                    self.data_class,
                    self.authorization_id,
                    evidence_id,
                    revision_id,
                    issuer_id,
                    scope_level,
                    granularity,
                    title[:120],
                    doc_sha,
                    doc_sha,
                    decision_ts.astimezone(IST).date(),
                    pub_ts,
                    pub_ts,
                    pub_ts,
                ),
            ).fetchone()
            if row is None:
                return False
            doc_id = int(row[0])
            passage_id = f"P-{revision_id[:40]}"
            conn.execute(
                """
                INSERT INTO research_v1.evidence_passages (
                    document_id, passage_id, heading, passage, synthetic_embedding, vector_version
                ) VALUES (%s, %s, %s, %s, %s::public.vector, 'd1-synthetic-v1')
                ON CONFLICT (document_id, passage_id) DO NOTHING
                """,
                (doc_id, passage_id, heading[:120], passage[:2000], _SYNTHETIC_3D),
            )
            conn.execute(
                """
                INSERT INTO research_v1.passage_embeddings (
                    document_id, passage_id, vector_version, embedding
                ) VALUES (%s, %s, %s, %s::public.vector)
                ON CONFLICT (document_id, passage_id, vector_version) DO NOTHING
                """,
                (doc_id, passage_id, vec_version, _vec_str(vec)),
            )
        return True

    def sync_live_market_knowledge(
        self,
        collector: UpstoxAnalyticsCollector,
        watchlist: Sequence[Mapping[str, str]],
        decision_ts: datetime,
    ) -> int:
        """Ingest on-demand company fundamentals, shareholding, FII/DII flows & content-deduped live news."""
        if not self.ingest_dsn:
            return 0
        inserted = 0
        today = decision_ts.astimezone(IST).date()
        unique_isins = [
            str(w["security_id"])
            for w in dict.fromkeys((w["security_id"], w.get("issuer", w["security_id"])) for w in watchlist)
            for w in [{"security_id": w[0], "issuer": w[1]}]
            if str(w["security_id"]).startswith("INE")
        ]
        issuer_by_isin = {str(w["security_id"]): str(w.get("issuer") or w["security_id"]) for w in watchlist}

        # 1. Per-issuer Fundamentals & Shareholding (synced on-demand the first time ANY stock enters focus!)
        for isin in unique_isins[:12]:
            if (isin, today) in self._synced_issuers_today:
                continue
            self._synced_issuers_today.add((isin, today))
            try:
                bundle = collector.fetch_fundamentals_bundle(isin)
                ratios = bundle.get("key_ratios") or []
                holdings = bundle.get("share_holdings") or []
                ratio_txt = ", ".join(
                    f"{r.get('label') or r.get('name') or k}={r.get('value')}"
                    for r in ratios[:6]
                    for k in ("id",)
                    if r.get("value") is not None
                ) or json.dumps(ratios[:3])[:300]
                hold_txt = json.dumps(holdings[:3])[:300]
                summary = f"{issuer_by_isin.get(isin, isin)} ({isin}) Fundamentals: {ratio_txt}. Shareholding: {hold_txt}"
                if self.ingest_evidence_passage(
                    evidence_id=f"FUND-{isin}",
                    revision_id=f"FUND-{isin}-{today.isoformat()}",
                    evidence_type="note",
                    issuer_id=isin,
                    scope_level="issuer",
                    granularity="company_filing",
                    title=f"{issuer_by_isin.get(isin, isin)} Key Ratios & Shareholding",
                    heading="Fundamentals & Ownership",
                    passage=summary,
                    decision_ts=decision_ts,
                ):
                    inserted += 1
            except Exception:
                pass

        # 2. Daily Aggregate FII & DII Institutional Cash Flows
        if self._last_flows_sync_day != today:
            try:
                flows = collector.fetch_fii_dii_flows(start_date=today - timedelta(days=7))
                fii_latest = (flows.get("fii") or [{}])[0]
                dii_latest = (flows.get("dii") or [{}])[0]
                flow_text = (
                    f"Aggregate Indian Cash Equity Participant Flows (non-issuer-specific): "
                    f"FII={json.dumps(fii_latest)[:180]}; DII={json.dumps(dii_latest)[:180]}"
                )
                if self.ingest_evidence_passage(
                    evidence_id="FLOW-FII-DII",
                    revision_id=f"FLOW-FII-DII-{today.isoformat()}",
                    evidence_type="note",
                    issuer_id="MARKET_INDIA",
                    scope_level="market",
                    granularity="exchange_aggregate",
                    title="NSE/BSE Aggregate FII & DII Cash Flows",
                    heading="Institutional Flows",
                    passage=flow_text,
                    decision_ts=decision_ts,
                ):
                    inserted += 1
                self._last_flows_sync_day = today
            except Exception:
                pass

        # 3. Content-hash deduplicated Live Current-Affairs & Candidate News (zero -idx duplicates!)
        if self._last_news_sync_ts is None or (decision_ts - self._last_news_sync_ts) >= timedelta(minutes=3):
            keys = [f"NSE_EQ|{isin}" for isin in unique_isins[:12]] or ["NSE_EQ|INE002A01018"]
            try:
                news_items = collector.fetch_instrument_news(keys, page_size=10)
                for item in news_items[:10]:
                    heading = str(item.get("heading") or item.get("title") or "Market News").strip()
                    summary = str(item.get("summary") or item.get("description") or heading).strip()
                    inst_keys = item.get("instrument_keys") or []
                    matched_isin = "MARKET_INDIA"
                    for ik in inst_keys if isinstance(inst_keys, list) else []:
                        part = str(ik).split("|")[-1]
                        if part.startswith("INE"):
                            matched_isin = part
                            break
                    rev_hash = market_digest((heading, summary))[:20]
                    if self.ingest_evidence_passage(
                        evidence_id=f"NEWS-{rev_hash}",
                        revision_id=f"NEWS-{rev_hash}",
                        evidence_type="note",
                        issuer_id=matched_isin,
                        scope_level="issuer" if matched_isin != "MARKET_INDIA" else "market",
                        granularity="live_news",
                        title=heading,
                        heading=heading,
                        passage=summary,
                        decision_ts=decision_ts,
                    ):
                        inserted += 1
            except Exception:
                pass
            self._last_news_sync_ts = decision_ts

        return inserted
    def record_trade_lesson(
        self,
        *,
        security_id: str,
        lesson_id: str,
        lesson_text: str,
        decision_ts: datetime,
    ) -> bool:
        """Persist a closed-trade attribution lesson into Secondary Brain pgvector memory."""
        return self.ingest_evidence_passage(
            evidence_id=f"LESSON-{security_id}",
            revision_id=f"LESSON-{lesson_id[:24]}",
            evidence_type="lesson",
            issuer_id=security_id,
            scope_level="issuer",
            granularity="post_trade_lesson",
            title=f"Trade Lesson {security_id}",
            heading="Settled Trade Attribution Lesson",
            passage=lesson_text,
            decision_ts=decision_ts,
        )

    def retrieve_hybrid_context(
        self,
        *,
        security_id: str,
        issuer: str,
        sector: str,
        decision_ts: datetime,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        """Hybrid Search (PostgreSQL FTS + 8-D pgvector cosine distance RRF) strictly <= decision_ts."""
        dsn = self.reader_dsn or self.ingest_dsn
        if not dsn:
            return []
        cutoff_utc = decision_ts.astimezone(UTC)
        query_text = f"{issuer} {security_id} {sector} fundamentals shareholding news flows lesson"
        vec_version, raw_q_vec = self._compute_embedding(query_text)
        q_vec = _vec_str(raw_q_vec)

        with transaction(dsn) as conn, conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                WITH eligible AS MATERIALIZED (
                    SELECT d.document_id, d.issuer_id, d.evidence_type, d.granularity,
                           p.passage_id, p.heading, p.passage, p.search_vector, pe.embedding
                    FROM research_v1.evidence_documents d
                    JOIN research_v1.evidence_passages p USING (document_id)
                    LEFT JOIN research_v1.passage_embeddings pe
                      ON pe.document_id = p.document_id
                     AND pe.passage_id = p.passage_id
                     AND pe.vector_version = %s
                    WHERE d.experiment_id = %s
                      AND (d.book_id IS NULL OR d.book_id = %s)
                      AND d.publication_status = 'approved'
                      AND d.available_from <= %s
                      AND d.issuer_id IN (%s, 'MARKET_INDIA')
                ),
                fts AS (
                    SELECT document_id, passage_id,
                           row_number() OVER (
                               ORDER BY ts_rank(search_vector, plainto_tsquery('english', %s)) DESC, document_id DESC
                           ) AS rnk
                    FROM eligible
                    WHERE search_vector @@ plainto_tsquery('english', %s)
                    LIMIT 10
                ),
                vec AS (
                    SELECT document_id, passage_id,
                           row_number() OVER (
                               ORDER BY embedding <=> %s::public.vector ASC, document_id DESC
                           ) AS rnk
                    FROM eligible
                    WHERE embedding IS NOT NULL
                    LIMIT 10
                )
                SELECT e.issuer_id, e.evidence_type, e.granularity, e.heading, e.passage,
                       COALESCE(1.0 / (60 + fts.rnk), 0.0) + COALESCE(1.0 / (60 + vec.rnk), 0.0) AS rrf_score
                FROM eligible e
                LEFT JOIN fts USING (document_id, passage_id)
                LEFT JOIN vec USING (document_id, passage_id)
                WHERE fts.rnk IS NOT NULL OR vec.rnk IS NOT NULL
                ORDER BY rrf_score DESC, e.document_id DESC
                LIMIT %s
                """,
                (
                    vec_version,
                    self.experiment_id,
                    self.book_id,
                    cutoff_utc,
                    security_id,
                    query_text,
                    query_text,
                    q_vec,
                    limit,
                ),
            )
            return [dict(r) for r in cur.fetchall()]

    def passage_count(self) -> int:
        dsn = self.reader_dsn or self.ingest_dsn
        if not dsn:
            return 0
        try:
            with transaction(dsn) as conn:
                row = conn.execute(
                    """
                    SELECT count(*)
                    FROM research_v1.evidence_documents
                    WHERE experiment_id = %s AND (book_id IS NULL OR book_id = %s)
                    """,
                    (self.experiment_id, self.book_id),
                ).fetchone()
                return int(row[0]) if row else 0
        except Exception:
            return 0


def evaluate_ai_exit_review(
    *,
    http_client: httpx.Client,
    api_base: str,
    api_key: str,
    model_id: str,
    issuer: str,
    security_id: str,
    entry_price: Decimal,
    current_bid: Decimal,
    tech: MultiBarTechnicals | None,
    rag_passages: Sequence[Mapping[str, Any]],
) -> tuple[bool, str]:
    """Autonomous AI SELL / HOLD Thesis Manager for open positions between hard stop/target bands."""
    unrealized_bps = _q2((current_bid - entry_price) * Decimal("10000") / entry_price)
    # Only skip LLM exit check when multi-bar trend is healthy (UPTREND/PULLBACK) and not overbought
    if (
        tech is not None
        and tech.trend_regime in ("UPTREND", "PULLBACK")
        and tech.intraday_ret_bps > Decimal("-20")
        and tech.rsi14 < Decimal("72")
    ):
        return False, f"trend_intact({tech.trend_regime},RSI={tech.rsi14})"

    rag_text = " | ".join(
        f"[{p.get('granularity')}] {str(p.get('passage', ''))[:140]}" for p in rag_passages[:3]
    ) or "No adverse filing/news."
    tech_text = (
        f"Regime={tech.trend_regime}, EMA9={tech.ema9}, EMA21={tech.ema21}, RSI14={tech.rsi14}, 5D_bps={tech.ret_5d_bps}"
        if tech
        else "Intraday monitor"
    )
    prompt = (
        "You are the Autonomous Position Exit Manager for an NSE/BSE equity algo system. "
        "Decide whether to EXIT (sell now) or HOLD an open position based ONLY on these facts. "
        'Reply strictly with JSON {"exit_now": true|false, "note": "<under 12 words>"}:\n'
        f"Stock={issuer} ({security_id}), Entry={entry_price}, CurrentBid={current_bid}, "
        f"UnrealizedBps={unrealized_bps}, Technicals=({tech_text}), SecondaryBrain=({rag_text})."
    )
    resp = http_client.post(
        f"{api_base}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 96,
        },
    )
    resp.raise_for_status()
    content = str(resp.json()["choices"][0]["message"]["content"]).strip()
    s, e = content.find("{"), content.rfind("}")
    parsed = json.loads(content[s : e + 1] if s != -1 and e != -1 else content)
    return bool(parsed.get("exit_now", False)), str(parsed.get("note", "reviewed"))[:80]


def evaluate_bull_bear_thesis(
    *,
    http_client: httpx.Client,
    api_base: str,
    api_key: str,
    model_id: str,
    symbol: str,
    issuer: str,
    security_id: str,
    venue: str,
    sector: str,
    ltp: Decimal,
    spread_bps: Decimal,
    expected_net_inr: Decimal,
    proposed_horizon: str,
    stability_regime: str,
    stability_score: float,
    ema9: Decimal,
    ema21: Decimal,
    ema50: Decimal,
    rsi14: Decimal,
    atr14_bps: Decimal,
    rvol_20d: Decimal,
    vwap_intraday: Decimal,
    lgbm_win_prob: Decimal,
    rag_passages: Sequence[Mapping[str, Any]],
    playbook_rules: str,
) -> dict[str, Any]:
    """Run structured Multi-Angle Bull Case vs. Bear Counter-Case -> Critic Verdict & Horizon Choice."""
    rag_text = "\n".join(
        f"- [{p.get('granularity')}] {str(p.get('passage', ''))[:200]}" for p in rag_passages[:4]
    ) or "- No adverse or issuer-specific news found."
    prompt = (
        "You are the Autonomous Indian Market Intelligence Committee (Bull Analyst + Bear Analyst + Critic Judge).\n"
        "Analyze ONLY the verified market, 60-day stability, LightGBM probability, and Secondary Brain RAG facts below.\n"
        "Decide whether to BUY or SKIP, and choose the optimal horizon ('intraday_15m', 'swing_1_5d', or 'positional_5_20d').\n"
        f"Active Evolved Playbook Rules: {playbook_rules}\n"
        "Reply STRICTLY with valid JSON matching:\n"
        '{"approve": true|false, "chosen_horizon": "intraday_15m|swing_1_5d|positional_5_20d", '
        '"confidence_pct": 0..100, "why_chosen": "<why radar surfaced this stock>", '
        '"bull_case": "<1 concise sentence>", "bear_case": "<1 concise sentence>", '
        '"critic_verdict": "<final decision & invalidation trigger>"}\n\n'
        f"Instrument: {symbol} / {issuer} ({security_id}@{venue}, Sector={sector})\n"
        f"Price & Cost Edge: LTP=₹{ltp}, Spread={spread_bps}bps, EstNetAfterFees=₹{expected_net_inr}, ProposedHorizon={proposed_horizon}\n"
        f"60-Day Stability & Multi-TF Quant: Regime={stability_regime} (Stability={stability_score}/100), "
        f"EMA9={ema9}, EMA21={ema21}, EMA50={ema50}, VWAP={vwap_intraday}, RSI14={rsi14}, ATR14={atr14_bps}bps, "
        f"RVOL={rvol_20d}x, Calibrated_LightGBM_WinProb={lgbm_win_prob}\n"
        f"Secondary Brain RAG ({len(rag_passages)} passages):\n{rag_text}"
    )
    resp = http_client.post(
        f"{api_base}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 260,
        },
    )
    resp.raise_for_status()
    content = str(resp.json()["choices"][0]["message"]["content"]).strip()
    s, e = content.find("{"), content.rfind("}")
    parsed = json.loads(content[s : e + 1] if s != -1 and e != -1 else content)
    h_raw = str(parsed.get("chosen_horizon") or proposed_horizon)
    chosen_h = h_raw if h_raw in ("intraday_15m", "swing_1_5d", "positional_5_20d") else proposed_horizon
    return {
        "approve": bool(parsed.get("approve", False)),
        "chosen_horizon": chosen_h,
        "confidence_pct": max(0, min(100, int(parsed.get("confidence_pct") or 50))),
        "why_chosen": str(parsed.get("why_chosen") or f"{stability_regime} ({rvol_20d}x RVOL)")[:220],
        "bull_case": str(parsed.get("bull_case") or "Positive multi-timeframe structure.")[:240],
        "bear_case": str(parsed.get("bear_case") or "Monitor market breadth and ATR risk.")[:240],
        "critic_verdict": str(parsed.get("critic_verdict") or "Reviewed")[:220],
    }


def evaluate_position_lifecycle(
    *,
    http_client: httpx.Client,
    api_base: str,
    api_key: str,
    model_id: str,
    issuer: str,
    security_id: str,
    current_horizon: str,
    entry_price: Decimal,
    current_bid: Decimal,
    stability_regime: str,
    ema9: Decimal,
    ema21: Decimal,
    vwap_intraday: Decimal,
    rsi14: Decimal,
    rag_passages: Sequence[Mapping[str, Any]],
    can_promote_to_swing: bool,
) -> tuple[str, str]:
    """Return ('HOLD' | 'EXIT' | 'PROMOTE_TO_SWING', rationale) for an active position."""
    unrealized_bps = _q2((current_bid - entry_price) * Decimal("10000") / entry_price)

    # Fast deterministic path when trend is healthy and intraday promotion isn't due
    if (
        current_horizon != "intraday_15m"
        and stability_regime in ("CLEAN_BREAKOUT", "STABLE_ACCUMULATION", "HEALTHY_PULLBACK")
        and unrealized_bps > Decimal("-35")
        and rsi14 < Decimal("75")
    ):
        return "HOLD", f"Trend intact ({stability_regime}, {unrealized_bps:+}bps, RSI {rsi14})"

    rag_text = " | ".join(
        f"[{p.get('granularity')}] {str(p.get('passage', ''))[:140]}" for p in rag_passages[:3]
    ) or "No adverse news."
    prompt = (
        "You are the Autonomous Position Lifecycle Manager for an Indian algo trading agent.\n"
        "Choose action: 'HOLD', 'EXIT' (sell now), or 'PROMOTE_TO_SWING' (convert winning intraday trade to multi-day swing if trend & delivery cash allow).\n"
        f"PromoteToSwingAllowed={can_promote_to_swing}, CurrentHorizon={current_horizon}.\n"
        'Reply strictly with JSON {"action": "HOLD|EXIT|PROMOTE_TO_SWING", "note": "<under 14 words>"}:\n'
        f"Stock={issuer} ({security_id}), Entry=₹{entry_price}, Bid=₹{current_bid} ({unrealized_bps:+}bps), "
        f"Regime={stability_regime}, EMA9={ema9}, EMA21={ema21}, VWAP={vwap_intraday}, RSI14={rsi14}, RAG=({rag_text})."
    )
    resp = http_client.post(
        f"{api_base}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json={
            "model": model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "max_tokens": 110,
        },
    )
    resp.raise_for_status()
    content = str(resp.json()["choices"][0]["message"]["content"]).strip()
    s, e = content.find("{"), content.rfind("}")
    parsed = json.loads(content[s : e + 1] if s != -1 and e != -1 else content)
    act = str(parsed.get("action") or "HOLD").upper()
    if act == "PROMOTE_TO_SWING" and not can_promote_to_swing:
        act = "HOLD"
    if act not in ("HOLD", "EXIT", "PROMOTE_TO_SWING"):
        act = "HOLD"
    return act, str(parsed.get("note") or "Lifecycle reviewed")[:140]
