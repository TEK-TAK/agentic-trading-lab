# Design

## Context

See [proposal.md](proposal.md) for motivation and scope. Stage 1 (`ad66fd4`) established the complete seven-layer workflow behind two clean ports—`MarketSnapshotPort` in `market_snapshot.py` and `ReaderPort` in `specialists.py`—backed by `research_v1` (`0001_runs.sql`–`0004_evaluation.sql`), bounded `psycopg_pool` Unix-socket pools, manual Node-RED/FastAPI/Streamlit controls, PostgreSQL-backed MLflow reconciliation, and Grafana monitoring.

Three Stage 1 guardrails deliberately locked the system to fictional mode until Phase 2:
1. `preflight()` in `market_snapshot.py`, `MarketManifest`/`TrialPlan` Pydantic contracts, and `CHECK` constraints in `0001_runs.sql`, `0002_evidence.sql`, and `0004_evaluation.sql` require `data_class == "fictional"`.
2. `evidence_passages.synthetic_embedding` is typed `public.vector(3)` for `d1-synthetic-v1` plumbing checks.
3. `claim_error()` in `specialists.py` requires `claim.statement == item.text`, matching `MockReader` verbatim echoes rather than synthesized specialist claims over multi-paragraph filings.

Meanwhile, the hash-pinned worker image (`requirements.lock`) already includes `httpx==0.29.0`, `duckdb==2.0.1`, `pyarrow==26.0.1`, `pandas==3.1.2`, `lightgbm==4.7.0`, `scikit-learn==1.10.0`, `pydantic==2.14.4`, and `pgvector` 1.0.0 on PostgreSQL 17.

## Goals / Non-Goals

**Goals:**
- Plug deterministic Indian market/filing/flow/macro collectors into `MarketSnapshotPort` and `research_v1` without putting LLMs in the collection path.
- Plug an opt-in OpenAI-compatible `LiveLLMReader` and `EmbeddingPort` into `ReaderPort` and `retrieval.py` without breaking network-disabled `MockReader` operation or Stage 1 receipts.
- Enforce per-source `permitted_uses` separately for local replay (`paper`, `replay`, `training`) versus outbound model calls (`external_model`).
- Keep every applied migration (`0001`–`0004`) untouched via a strictly additive `0005` migration and dedicated least-privilege PostgreSQL roles.

**Non-Goals:**
- No trading/order-placement credentials, live order routing, WebSocket tick scalping, autonomous cron trading, Hugging Face model downloads, or replacement of PostgreSQL with a new database server.
- Gateway preview task `5.1` on `wip/d2-d3-tools` remains an independent verification gate before routing traffic through OmniRoute on the host.

## Decisions

### 1. Split "Gathering Information" (Engine A) from "Reasoning Over Information" (Engine B)

```mermaid
flowchart LR
  subgraph A["Engine A · Deterministic Collectors (< 09:00 IST)"]
    U["Upstox Analytics API"] --> M["Bar & Corporate-Action Validator"]
    E["NSE/BSE Filings, Deals & ASM/GSM"] --> C["Chunker & Vintage Stamper"]
    F["NSDL/Exchange FII & DII Aggregates"] --> C
    R["RBI DBIE / FBIL + Direct Fed/EIA"] --> C
  end
  subgraph S["Immutable Point-in-Time Store"]
    M --> PQ[("DuckDB / Parquet<br/>data/market/")]
    C --> PG[("PostgreSQL research_v1<br/>documents, passages, embeddings")]
    PQ & PG --> Z["FrozenResearchContext (< 09:00 IST)"]
  end
  subgraph B["Engine B · Opt-In LiveLLMReader"]
    Z --> SP["5 Parallel LangGraph Branches"]
    SP <-->|"Excerpts + Schema Only"| GW["Approved OpenAI-Compatible Endpoint"]
    SP --> V["Verbatim Span & Numeric Claim Validator + 1 Critic Recheck"]
  end
  V --> SIM["Deterministic Screener, Portfolio & Indian Charges Simulator"]
```

- **Choice:** Collectors run via explicit CLI/batch commands (`agentic-lab ingest-market`), write normalized immutable batches to local Parquet + PostgreSQL, and exit. At run start, `freeze_research()` materializes one `< 09:00 IST` `FrozenResearchContext`; `LiveLLMReader` receives only those frozen excerpts and has zero network/database/URL tools.
- **Why over LLM tool-calling:** Letting specialist prompts fetch live URLs or broker endpoints introduces non-reproducible edits, rate-limit bursts, prompt-injection exfiltration vectors, and silent look-ahead bias.

### 2. Hybrid DuckDB/Parquet Bar Store + PostgreSQL `research_v1` Authority

- **Choice:** Store OHLCV candles, NSE/BSE instrument validity tables, and corporate-action series in content-hashed Parquet partitions under ignored `data/market/<source_id>/<batch_id>/`, queried read-only through `duckdb==2.0.1` by a new `HistoricalMarket` adapter implementing `MarketSnapshotPort`. Keep source manifests, authorization records, filings/macro passages, embeddings, checkpoints, virtual books, and evaluations in PostgreSQL `research_v1`.
- **Alternatives considered:**
  - *Adding TimescaleDB:* Rejected because it requires replacing the pinned `pgvector/pgvector:1.0.0-pg17-bookworm` container image, whereas `duckdb` and `pyarrow` are already pinned and verified inside the worker.
  - *Storing multi-year candles in PostgreSQL JSONB:* Rejected due to unnecessary storage/WAL bloat on a single-PC setup.

### 3. Additive `0005_historical_and_embeddings.sql` Schema & Least-Privilege Roles

- **Choice:** Never edit `0001`–`0004`. Add `0005_historical_and_embeddings.sql` to:
  1. Create `research_v1.source_authorizations` recording `source_id`, `data_class`, `permitted_uses`, `prohibited_uses`, `expires_at`, and terms digest, with a `CHECK` rejecting feeds marked `virtual_trading_prohibited`.
  2. Add `data_class` (`'fictional'` default, `'historical'` opt-in) to `research_v1.books` and replace the fictional-only `CHECK` constraints on `frozen_runs`, `evidence_documents`, `trials`, and `trial_results` with class-consistent constraints that forbid mixing `'fictional'` and `'historical'` records within the same book or trial.
  3. Create `research_v1.vector_models` (`vector_version`, `dimensions`, `provider_mode`) and `research_v1.passage_embeddings` (`document_id`, `passage_id`, `vector_version`, `embedding public.vector`) with append-only triggers, keeping `evidence_passages.synthetic_embedding vector(3)` untouched for Stage 1 tests.
  4. Extend `scripts/supervised-access.sql` (or an opt-in Phase 2 role script) with separate non-owner peer roles: `r2p_ingest` (`INSERT, SELECT` on authorizations, evidence, and embeddings; zero access to books) and `r2p_trial` / `r2p_review` (offline evaluation/review only), keeping `r2p_checkpoint` unable to self-authorize sources or mutate evidence.

### 4. Four-Family Collector Mechanics & Licensing Guards

- **Upstox Read-Only Analytics (`upstox_collector.py`):** Accepts only a mounted read-only Analytics Token secret; rejects order scopes. Implements a local token-bucket limiter (`50/s`, `500/min`, `2,000/30 min`) and splits candle requests by Upstox interval ceilings (`<= 30 days` for 1–15m, `<= 90 days` for 30m–hour, `<= 10 years` daily). Stamps `published_at` from candle close, `received_at` at fetch, and `available_from = max(published_at + declared_delay, received_at)`.
- **NSE/BSE Corporate & Surveillance (`exchange_collector.py`):** Parses exchange filing metadata, XBRL financial facts, shareholding/promoter-pledge disclosures (`ownership_disclosure`), Bulk/Block/SAST disclosures (`bulk_block_deal` / `sast_disclosure`), and ASM/GSM notices (`surveillance_circular`). Deterministic section/table chunking preserves exact text for span-grounded quotes.
- **Participant Flows (`participant_collector.py`):** Normalizes daily FII/FPI and DII cash/derivatives reports with `issuer_id='GLOBAL'`, `scope_level='market'`, `granularity='exchange_aggregate'`, keeping provisional and final revisions linked via `supersedes_revision_id`.
- **Macro Releases (`macro_collector.py`):** Extends `macro.py` to ingest RBI DBIE / FBIL (repo, CPI, afternoon USD/INR reference rate with actual IST publication clock) plus direct Federal Reserve Board and EIA releases (US 10Y yield, Brent crude), avoiding FRED intermediary terms.

### 5. Thin `httpx` OpenAI-Compatible `LiveLLMReader` & Verbatim Span Grounding

- **Choice:** Implement `LiveLLMReader` and `HttpEmbeddingAdapter` directly over pinned `httpx==0.29.0` and `pydantic==2.14.4` rather than adding heavyweight `openai` or `litellm` Python SDKs to the worker image.
  - Supports one configured endpoint (`READER_API_BASE`, `READER_API_KEY_FILE`, `READER_MODEL`, `READER_PROMPT_VERSION`) pointing to approved OmniRoute, LiteLLM proxy, or direct API.
  - Before any HTTP call, checks that every excerpt in the question's `FrozenResearchContext` carries `"external_model"` in `manifest.permitted_uses` (unless the endpoint is explicitly registered as local-only).
  - Extends `Claim` with `evidence_quote: Text | None = None` and `ResearchPacket` with optional `model_audit` metadata (`reader_mode`, `model_id`, `prompt_version`, `latency_ms`, `input_tokens`, `output_tokens`).
  - In `claim_error()`: when `reader_mode == "mock"`, keep exact Stage 1 behavior; when `reader_mode == "live_llm"`, require `evidence_quote` to appear verbatim (whitespace-normalized) inside `item.text`, validate extracted numbers/units/directions against `evidence_quote` or `item.value`, and reject `exchange_aggregate` issuer attribution.
- **Alternatives considered:**
  - *Semantic similarity grading of LLM claims:* Rejected as non-deterministic and vulnerable to sign/number inversions ("margin rose 12%" vs "margin fell 12%"). Verbatim `evidence_quote` + deterministic numeric/direction checks catch hallucinations without needing a second judge LLM.

### 6. Walk-Forward LightGBM / Prompt Evaluation on Historical Paper Books

- **Choice:** Extend `TrialPlan` and `walk_forward.py` to allow `data_class="historical"`, versioned specialist prompt/reader identifiers, and an optional pinned `lightgbm==4.7.0` tabular candidate alongside `scaled-logistic-sigmoid-v1` (with `n_jobs=1`, fixed `random_state`, and earlier-only calibration). Historical trial receipts record `verdict="historical paper"` while keeping `live_orders_enabled=False` and requiring explicit human `paper-trial review` for any paper version selection.

## Risks / Trade-offs

- **Exchange/API format changes or outages** → Collectors validate response schemas before writing, stage to temporary files/transactions, quarantine malformed records, and leave prior batches intact; morning runs with missing mandatory coverage block new entries while preserving exits.
- **Broker data accidentally sent to a hosted LLM** → Outbound `LiveLLMReader` and `EmbeddingPort` enforce `external_model` in `permitted_uses` before socket creation, tested with network-trap assertions.
- **LLM non-determinism across replays** → `LiveLLMReader` is called at most once per branch (+ at most 1 critic recheck) during `research_run`; the validated `ResearchPacket` is persisted to PostgreSQL, and all downstream ranking, `advance_book`, UI views, verified Markdown exports, and `paper-trial` evaluations read stored packets with zero LLM calls.
- **Higher latency or token spend across 5 branches × shortlisted stocks** → Deterministic screener caps candidate shortlist size first; per-call timeouts, concurrency limits, and per-run token budgets fail closed within the run's durable deadline.

## Migration Plan

1. Keep `MARKET_READER=mock` and `data_class="fictional"` as defaults; verify all 154+ Stage 1 unit and integration tests pass unchanged before enabling new adapters.
2. Apply `0005_historical_and_embeddings.sql` on a disposable `r2p-migration-test` database first, verifying checksum continuity over `0001`–`0005` and zero mutation of Stage 1 rows.
3. Test all four collectors and `LiveLLMReader` offline against recorded exchange/Upstox/OpenAI-shaped `httpx.MockTransport` fixtures (including malformed payloads, rate-limit 429s, prompt injection, hallucinated quotes, and `external_model` denials).
4. Only after owner-verified credentials and (if OmniRoute is used) completion of gateway check `5.1`, run an isolated historical pilot (1+ month NSE/BSE slice + warm-up) in a fresh disposable Compose project with separate volumes and roles.
5. Roll back by setting `MARKET_READER=mock` and selecting fictional or prior approved paper book versions; never delete or edit applied migrations or committed paper receipts.
