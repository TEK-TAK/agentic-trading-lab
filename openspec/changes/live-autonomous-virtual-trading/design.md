# Design

## Context

See `proposal.md` for motivation and scope boundaries. In the current codebase:
- `UpstoxAnalyticsCollector` (`historical_market.py`) and `scripts/corporate-upstox-relay.py` already verify 9 authenticated Upstox V2/V3 read-only endpoints (`market_status_v2`, `instruments_search_v2`, `historical_candle_v3`, `market_quote_ltp_v3`, `fundamentals_key_ratios_v2`, `fundamentals_share_holdings_v2`, `news_v2`, `fii_flows_v2`, `dii_flows_v2`), while `indian_ingestion.py` parses NSE/BSE disclosures, surveillance circulars, and RBI/FBIL macro.
- `market.py` (`screen_market` / `finalize_market`) is still hardcoded to the 6 fictional shares `A–F` (`fictional-frequency-20-v1`), while calibrated `lightgbm-sigmoid-v1` and `scaled-logistic-sigmoid-v1` models only run inside offline `walk_forward.py` trials.
- `mission_control.py` (`step_mission`) invokes `_default_action_runner`, which writes placeholder receipts (`risk_exposure_increased: False`) rather than invoking research or `multi_position.py` virtual execution, and performs no live market-status or price-drift check after worker downtime.
- 21 separate `compose*.yaml` files accumulated across earlier milestones, obscuring the actual runtime topology.

## Goals / Non-Goals

**Goals:**
- Run all stock discovery, multi-aspect stock table generation, horizon/cadence selection, stale-work revalidation, virtual BUY/REDUCE/EXIT execution, and post-settlement skill scoring inside the standalone **Project Brain** (`worker/api` + `PostgreSQL` + runtime `OmniRoute` -> `vio/Default`), using Copilot strictly as an offline coding tool.
- Scale from ~2,000+ active NSE/BSE cash equities down to a token-budget-safe shortlist (`<= 20` names per cycle) without losing full-market visibility.
- Execute virtual-INR trades against real Upstox market quotes inside PostgreSQL (`multi_position_v1`) with `T+1` settlement, volume-impact slippage, and dated Indian statutory fees, consolidated onto one canonical 4-container runtime.

**Non-Goals:**
- Using broker sandbox toy fills (`api-sandbox.upstox.com`), enabling sub-second HFT tick scalping (`>= 10 OPS`), exposing live order tokens to research/LLM containers, or allowing AI models to raise owner-locked capital/risk ceilings.

## Decisions

### 1. Two-Stage Project Brain Funnel: Full-Market Deterministic Screen -> Shortlist Deep Synthesis

Sending ~2,000 NSE/BSE stocks directly to 5 LLM specialists would require ~10,000+ calls per cycle and blow past `TokenBudget` (`AI-001`). Instead, the standalone worker splits discovery into two deterministic-first stages:

```text
+-------------------------------------------------------------------------+
| STAGE 1: Deterministic Market-Wide Screen (All NSE_EQ / BSE_EQ Stocks)  |
| - Inputs: Upstox instrument master, ASM/GSM surveillance, V3 candles,   |
|   key ratios, shareholding, FII/DII flows, BSE filings, RBI/FBIL macro  |
| - Filters: active listing, no suspension/GSM/ASM-stage-4, liquidity     |
|   floor, resolved splits, < cutoff receipt                              |
| - Outputs: Persisted `stock_analysis_rows` table across universe +      |
|   ranked Focus Shortlist (top N <= 20 by Champion ML + catalyst score)  |
+------------------------------------+------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
| STAGE 2: Project Brain Shortlist Synthesis (ML + Memory + 5 VIO Roles)  |
| - Champion ML (`lightgbm-sigmoid-v1` / `scaled-logistic-sigmoid-v1`):   |
|   calibrated P(gain), expected gross move, Indian fee hurdle, net INR   |
| - Secondary Brain (`pgvector` + `vault/`): settled prior cases, dated   |
|   supplier/factor graph (`exposure_graph.py`), `r2p_review` lessons     |
| - Runtime OmniRoute (`vio/Default`): 5 fast-tier specialists + 1 deep   |
|   Critic verify verbatim quotes, surface contradictions, emit proposal  |
|   (`BUY` / `HOLD` / `REDUCE` / `EXIT` / `SKIP`) + horizon tag           |
+-------------------------------------------------------------------------+
```

*Alternatives considered:*
- *Hardcoded NIFTY 50 list:* Rejected because it misses mid-cap filing/earnings catalysts and pushes universe selection onto the human rather than the Project Brain.
- *LLM-first screening across all stocks:* Rejected due to latency, cost, and non-reproducible pre-filtering.

### 2. Cost- & Regime-Aware Horizon and Cadence Selector (`horizon_selector.py`)

Indian cash-equity delivery vs. intraday round-trip statutory costs (`STT` 0.1% buy + 0.1% sell on delivery vs. 0.025% sell intraday, stamp duty, exchange, SEBI, 18% GST, ₹13.5–₹15.93 DP sell debit) create concrete minimum-move hurdles. Rather than fixing one global cadence, a deterministic selector evaluates candidate horizons per setup:
- **`intraday_15m` (15-minute cadence + pre-close exit check):** Selected only when catalyst urgency + intraday liquidity depth produce expected gross move `> intraday_cost + impact + buffer` and market status is continuous open.
- **`swing_1_5d` (daily pre-open/open + 15m held-risk check):** Selected for multi-session momentum/disclosure continuation clearing full delivery `STT + DP + stamp` round-trip charges under `T+1` cash settlement.
- **`positional_5_20d` (daily + event-driven filing/risk cadence):** Selected when fundamental valuation + shareholding + Secondary Brain thesis supports a multi-week hold.
- **`abstain`:** Selected whenever net expected INR `<= buffer`, regime is adverse/unpriced, or critic objections remain unresolved.

### 3. Live Market Gatekeeper & Stale-Work Revalidation Before Execution

To prevent blind replay after WSL sleep, container restart, or network outage, `mission_control.py` introduces `revalidate_pending_action()` ahead of every execution step:
1. Query Upstox `/v2/market/status/{venue}` and cached holiday calendar (`fetch_market_holidays`).
2. Fetch fresh `/v3/market-quote/ltp` (or latest bar) with `received_at` receipt.
3. Compute age (`now - queued_at`) and price drift (`abs(ltp - reference_price) / reference_price`):
   - **`decline_stale`**: Session closed for an intraday item, horizon window elapsed, or thesis invalidated -> record durable receipt, zero fills.
   - **`re_evaluate`**: Market open, thesis window still active, but price drifted outside planned entry tolerance -> re-run Stage 2/risk sizing on fresh quote before deciding.
   - **`accept`**: Market open, quote fresh (`<= max_quote_age_seconds`), drift within tolerance -> pass to risk & simulator once.

### 4. Dual-Mode Execution Router: Local L2 Paper Simulator -> Graduated Live Broker OMS (`broker_oms.py`)

Execution routes through `OrderExecutionPort` across staged modes (`fictional` -> `forward_paper` -> `shadow_live` -> `live_broker`):
- **Stage 1 (`forward_paper` / `shadow_live`):** `PaperL2ExecutionAdapter` executes against real-time Upstox L2 quotes (`ltp`/bid-ask depth + volume slippage + dated Indian statutory charges) using read-only `.secrets/upstox_analytics_token` (zero order API calls).
- **Stage 2 (`live_broker` — `CAP-001`):** Unlocked only after paper graduation KPIs pass, static egress IP is verified, and isolated `.secrets/upstox_live_oms_token` is mounted. `UpstoxV3LiveBrokerOMSAdapter` places `LIMIT` / `SL_M` / `GTT_OCO` orders under a strict SEBI `< 10 OPS` sliding-window limiter, attaches protective stops, runs a 30-second broker position/margin reconciler (`BrokerReconciler`), and provides an instant `kill_switch_flatten_all()` circuit breaker.
- **Execution order:** Every workflow cycle runs **mandatory `EXIT` / `REDUCE` review on held positions first** (even if `omniroute` is offline), then evaluates `BUY` intents through `PreTradeHardRiskEngine` (`T+1` settled cash/margin, issuer/sector/factor caps, max drawdown), and commits atomic OMS & portfolio receipts.

### 5. Canonical 4-Container Runtime Topology

Instead of running multiple legacy stacks, live-market virtual trading standardizes on one Compose stack (`compose.virtual-trading.yaml` extending hardened service defaults):

```text
+-------------------+      +-------------------------------------------+
| 1. node-red       | ---> | 2. api / worker (Python 3.12, UID 33)     |
| Market-hours      |      | Discovery + Horizon + Gatekeeper + Risk   |
| trigger & relay   |      | + Virtual Simulator (`agentic-lab`)       |
+-------------------+      +-------------+---------------+-------------+
                                         |               |
                     Unix socket (peer)  |               | HTTP loopback/internal
                                         v               v
                           +------------------+   +--------------------+
                           | 3. research-db   |   | 4. omniroute       |
                           | PostgreSQL 17 +  |   | Runtime VIO LLM    |
                           | pgvector         |   | gateway (:20128)   |
                           +--------+---------+   +--------------------+
                                    |
                                    v
                     React Dashboard (`dashboard/`)
                     Stock Analysis Table | Virtual Blotter | P&L | Skill
```

Optional `mlflow` (`--profile tracking`) and `prometheus`/`grafana` (`--profile monitoring`) attach only when requested; outbox `pending_exports` keeps virtual trading non-blocking when they are off.

### 6. Warm-Up Gate (`VAL-001`) and Autonomous Self-Improving Skill Arena (`Workflow 4` & `Workflow 5`)

1. **Bootstrap (`VAL-001`):** Ingest historical Upstox candles + filings for the eligible NSE/BSE universe, calibrate the initial Champion via `walk_forward.py`, and persist a verified `warmup_calibrations` receipt before arming `forward_paper`.
2. **Post-Market Settlement & Attribution (`Workflow 4` — `16:15 IST`):** Scores settled paper/live trades (including live slippage drift and MAE/MFE) and counterfactual skipped/vetoed candidates net of Indian fees, writing regime-tagged attribution lessons into `pgvector`.
3. **Autonomous Champion–Challenger Arena & Auto-Rollback (`Workflow 5` — Nightly/Weekend):** Updates `LinUCB`/Thompson bandit weights on settled rewards and evaluates Challenger strategies/models/prompts on unseen purged walk-forward + shadow fills. Challengers passing objective promotion criteria (`min_settled_trades >= 30`, net-of-cost return > Champion, positive `DSR`, Brier calibration, max drawdown within cap) **auto-promote** into `active_champion_bindings` (with optional `r2p_review` human override), and **automatically roll back** to the prior Champion if live rolling drawdown or slippage drift breaches safety thresholds.

## Risks / Trade-offs

- **[Corporate TLS inspection blocks container egress to `api.upstox.com`]** -> Reuse the proven `scripts/corporate-upstox-relay.py` host UDS bridge with strict path allowlisting (`/v2/market/*`, `/v2/instruments/*`, `/v3/historical-candle/*`, `/v3/market-quote/*`, `/v2/fundamentals/*`, `/v2/news`, `/v2/fii-dii/*`) and explicit `/v2/order` + `/v3/order` denial.
- **[Upstox rate limits (`50/s`, `500/min`, `2,000/30m`) during full-market screening]** -> Use bulk instrument master + batched V3 quote endpoints (up to 500 keys/call for `ltp`) + incremental DuckDB/Parquet bar cache so routine cycles need a handful of HTTP requests rather than thousands.
- **[OmniRoute / `vio/Default` latency or downtime during market hours]** -> Bound Stage 2 shortlist size (`<= 20`), batch questions per role (`5.1` planner), fail closed on new `BUY` intents if the gateway is down, and keep deterministic `EXIT`/`REDUCE` stop/risk execution 100% independent of LLM availability.
- **[Survivorship or look-ahead leakage in stock table or skill loop]** -> Enforce strict `< cutoff` filtering across candles, ratios, filings, and pgvector retrieval; purge overlapping multi-day labels in `walk_forward.py`; never auto-fit on unsettled forward outcomes.

## Migration Plan

1. Add checksum-tracked migration `0023_virtual_trading_and_discovery.sql` (and `scripts/supervised-access.sql` role grants) on a disposable `r2p-migration-test` PostgreSQL cluster first; verify `0001`–`0023` idempotency and preservation of all legacy fictional receipts.
2. Implement and test Stage 1/Stage 2 discovery, horizon selector, stale-work gatekeeper, autonomous mission runner, and React Dashboard views against deterministic injected Upstox/OmniRoute transports (`verdict: "engineering only"`).
3. Stand up the canonical 4-container stack in a fresh project name without deleting or overwriting `lab-r2p-vio-live` volumes; run owner-authorized Upstox historical warm-up (`VAL-001`), verify calibration receipt, then explicitly arm the `₹1,00,000` `forward_paper` virtual book (`VAL-002`).
4. **Rollback:** Pause/stop the mission generation (`POST /market/v2/missions`), revert `active_champion_bindings` to the prior version if needed, or stop the new Compose project while leaving PostgreSQL volumes and prior receipts intact.
