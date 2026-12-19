# Proposal

## Why

Stage 1 (`research-to-paper`) proved the full seven-layer cockpit, point-in-time retrieval, five-branch supervisor, critic recheck, multi-position Indian fee simulator, MLflow outbox, and cold recovery on deterministic fictional fixtures. To practice forward and historical paper trading on real NSE and BSE equities—and let the five specialist roles reason over real corporate filings and macro releases—we now need the two real-world plugs behind `MarketSnapshotPort` and `ReaderPort` without weakening determinism, data-use licensing, or paper-only safety.

## What Changes

- Add deterministic, read-only Python ingestion collectors (**Engine A — `IndianMarketIngestion`**) that run strictly outside language-model inference and stamp every record with `published_at`, `received_at`, and `available_from`:
  - **Upstox Read-Only Analytics Collector**: Fetches NSE/BSE equity instrument master (`NSE_EQ`/`BSE_EQ`), daily/intraday OHLCV candles, and opening observations using a read-only Analytics Token (respecting 50/s, 500/min, and 2,000/30 min limits), validates splits/gaps via `market_observations.py`, and persists local Parquet/DuckDB series behind `MarketSnapshotPort`.
  - **NSE / BSE Corporate & Surveillance Collector**: Ingests corporate announcements, XBRL quarterly financials, shareholding/promoter-pledge disclosures, Bulk/Block/SAST deals, and ASM/GSM circulars into `research_v1.evidence_documents` and chunked `evidence_passages` with SHA-256 provenance.
  - **Participant Flow Collector**: Ingests daily NSDL/exchange FII/FPI and DII cash/derivatives aggregates explicitly tagged `granularity="exchange_aggregate"` and `issuer_id="GLOBAL"`.
  - **Macro Collector**: Ingests RBI DBIE / FBIL releases (repo rate, CPI/WPI, USD/INR reference rate with actual release timestamps) plus direct Federal Reserve and EIA public-domain series (US 10Y Treasury yields, Brent crude), avoiding FRED intermediary training restrictions.
- Unlock permission-gated `historical` mode via an additive `0005` `research_v1` migration and updated contracts while preserving all applied `0001`–`0004` migrations and all Stage 1 fictional baselines (`MockReader` + `FictionalMarket`) unchanged by default.
- Add an opt-in OpenAI-compatible AI model and embedding adapter (**Engine B — `LiveLLMReader` & `EmbeddingPort`**) supporting one approved route (OmniRoute, LiteLLM, or direct API) via mounted local secrets, with zero Hugging Face access and no local heavyweight LLM weights:
  - Enforce `external_model` permission on every excerpt before any outbound prompt or embedding call; sources authorized only for local storage/backtesting are blocked from external model transmission before network I/O.
  - Upgrade claim validation from exact fixture-string echo to verbatim `evidence_quote` substring grounding plus subject, direction, unit, numeric-bound, and `exchange_aggregate` checks, retaining the single bounded Critic recheck.
  - Persist model ID, rubric/prompt version, embedding `vector_version`, latency, and token counts in `research_packets` so inspecting or advancing a saved run never re-invokes the LLM.
- Extend `paper-trial` evaluation to score Champion–Challenger specialist prompt/rubric versions and LightGBM/logistic walk-forward candidates on authorized `historical` paper books separately from `"engineering only"` fixture checks.
- **Boundary**: Paper trading with virtual INR only. No broker order-placement endpoints, trading tokens, unattended live trading schedules, automatic model/prompt promotion, Hugging Face downloads, or real capital. Excluded feeds whose terms forbid virtual/paper trading (such as Zerodha Kite and FYERS) remain blocked at preflight.

## Capabilities

### New Capabilities

- `indian-market-ingestion`: Read-only, rate-limited, point-in-time collectors and DuckDB/Parquet + PostgreSQL storage for Upstox market series, NSE/BSE disclosures and surveillance, NSDL/exchange participant flows, and RBI/FBIL/Fed/EIA macro releases.
- `live-llm-reader`: Opt-in OpenAI-compatible `ReaderPort` and `EmbeddingPort` adapters with outbound data-permission gating, verbatim span-grounded `Claim` validation, prompt/token provenance, cost/timeout budgets, and zero-LLM-call replay.

### Modified Capabilities

- `market-evidence-snapshots`: Admit `data_class="historical"` snapshots and evidence only when an unexpired authorization manifest covers every requested purpose (separating local `paper`/`replay`/`training` from `external_model`), and support versioned multi-dimensional embeddings alongside `d1-synthetic-v1`.
- `paper-skill-evaluation`: Distinguish `"engineering only"` fixture runs from authorized `"historical paper"` walk-forward and prompt/reader Champion–Challenger trials while preserving preregistered gates and forbidding live capital activation.

## Impact

- **Database & storage**: Additive `0005` migration under `research_v1` widening `data_class` checks to `('fictional', 'historical')` with mandatory authorization metadata, plus versioned embedding storage for real vector dimensions alongside `vector(3)` synthetic fixtures and local DuckDB/Parquet market-bar storage under ignored `data/`.
- **Application code**: New collector, DuckDB snapshot adapter, embedding, and `LiveLLMReader` modules under `src/agentic_trading_lab/`; targeted updates to `market_snapshot.py`, `research_contracts.py`, `retrieval.py`, `specialists.py`, `run_status.py`, `supervised_ui.py`, `walk_forward.py`, `evaluation.py`, and `cli.py`.
- **Dependencies & operations**: Reuses pinned `httpx==0.29.0`, `duckdb==2.0.1`, `pyarrow==26.0.1`, `pandas==3.1.2`, `lightgbm==4.7.0`, `pydantic==2.14.4`, and `psycopg-pool==3.3.4` already in `requirements.lock`—no new paid SDK, Hugging Face client, or second orchestrator required. Secrets mount read-only from `.secrets/`.
