# Tasks

## 1. Schema, Authorization Contracts and Embedding Storage

- [x] 1.1 Update Pydantic contracts (`MarketManifest`, `SourcePolicy`, `TrialPlan`, `Claim`, `ResearchPacket`) and `preflight()` for opt-in `data_class="historical"`, `external_model` permission checks, `evidence_quote`, and `model_audit`; verify unit tests confirm prohibited feeds (e.g. `virtual_trading_prohibited`), expired licences, missing `external_model` grants, and mixed fictional/historical inputs fail closed while all Stage 1 fictional receipts remain byte-identical.
- [x] 1.2 Add ordered, checksum-tracked `0005_historical_and_embeddings.sql` under `research_v1` (without editing `0001`–`0004`) for `source_authorizations`, book/run/trial class consistency, `vector_models`, and append-only `passage_embeddings`, plus restricted non-owner role grants (`r2p_ingest`, `r2p_trial`, `r2p_review`); verify idempotent double-apply, checksum-drift rejection, denied cross-role mutations, and Stage 1 data preservation on a disposable `r2p-migration-test` cluster, and update `DEPLOYMENT.md` migration/role documentation.
- [x] 1.3 Extend `retrieval.py` and `research_memory.py` to query `passage_embeddings` filtered by declared `vector_version` and dimension alongside `d1-synthetic-v1` `vector(3)` fixtures while keeping eligibility `MATERIALIZED` before ranking; verify PostgreSQL tests prove real-dimension embeddings and 3-D test vectors never mix and reject dimension mismatches.

## 2. Deterministic Indian Market, Filing, Participant and Macro Collectors

- [x] 2.1 Implement the Upstox read-only Analytics collector and DuckDB/Parquet `HistoricalMarket` (`MarketSnapshotPort`) adapter with token-bucket rate limiting (`50/s`, `500/min`, `2,000/30 min`), interval window splitting, corporate-action split restatement, and gap quarantine; verify `httpx.MockTransport` and DuckDB/Parquet tests prove idempotent resumes, zero order-endpoint access, and `< 09:00 IST` cutoff enforcement.
- [x] 2.2 Implement NSE/BSE corporate, XBRL financial, shareholding/promoter-pledge (`ownership_disclosure`), Bulk/Block/SAST (`bulk_block_deal` / `sast_disclosure`), and ASM/GSM (`surveillance_circular`) collectors with deterministic chunking and SHA-256 provenance; verify tests prove a `09:05 IST` filing is persisted for later sessions but excluded at `09:00 IST` on the same day, with zero duplicate rows on re-ingestion.
- [x] 2.3 Implement NSDL/exchange FII/FPI & DII aggregate flow (`issuer_id="GLOBAL"`, `granularity="exchange_aggregate"`) and RBI DBIE/FBIL + direct Federal Reserve/EIA macro collectors separating `observation_date` from `published_at`/`available_from`; verify tests prove afternoon reference rates and evening provisional flows stay excluded from same-morning `09:00 IST` snapshots and missing holiday values remain null.
- [x] 2.4 Add explicit `agentic-lab ingest-market` CLI subcommands (keeping top-level imports lazy so lightweight `scan-market` stays dependency-free) and document collector configuration, licensing rules, and local `data/market/` layout in `README.md` and `docs/market-data-and-paper-trading.md`; verify bare-Python `scan-market` and CLI ingestion smoke checks pass.

## 3. Opt-In `LiveLLMReader`, `EmbeddingPort` and Verbatim Span Validation

- [x] 3.1 Implement `HttpEmbeddingAdapter` (`EmbeddingPort`) and OpenAI-compatible `LiveLLMReader` (`ReaderPort`) over pinned `httpx` + `pydantic` with mounted secret loading, per-call timeouts, zero unbounded retries, per-run token caps, and zero Hugging Face access; verify `httpx.MockTransport` and network-trap tests prove outbound calls are blocked before socket creation whenever any excerpt lacks `external_model` permission.
- [x] 3.2 Upgrade `claim_error()` and specialist prompt schemas so `live_llm` claims require a verbatim (whitespace-normalized) `evidence_quote` substring inside the cited excerpt plus verified subject, direction, units, numeric bounds, and `exchange_aggregate` non-attribution while keeping `mock` mode unchanged; verify unit tests cover valid paraphrased claims, fabricated quotes, inverted numbers, prompt-injection filings, and the single bounded Critic recheck.
- [x] 3.3 Persist `model_audit` metadata (`reader_mode`, route class, model ID, prompt version, latency, token counts—never API keys) in `research_packets`, surface reader/data-class provenance in `run_status.py`, `supervised_ui.py`, verified Markdown exports, and aggregate-only Prometheus/Grafana metrics, and document reader setup in `DEPLOYMENT.md`; verify advancing, viewing, and exporting a completed `live_llm` run succeeds with the model gateway stopped.

## 4. Historical Walk-Forward, LightGBM and Champion-Challenger Prompt Evaluation

- [x] 4.1 Extend `walk_forward.py`, `evaluation.py`, and `trial_store.py` to support `data_class="historical"` (`verdict="historical paper"`), deterministic single-thread `lightgbm` walk-forward candidates alongside `scaled-logistic-sigmoid-v1`, and Champion–Challenger specialist prompt/reader version tracking while rejecting mixed fictional/historical trials; verify unit and PostgreSQL trial tests cover earlier-only fitting, no-refit inspection, under-sampled `inconclusive` verdicts, and human-only `paper-trial review`.
- [x] 4.2 Document historical trial registration, Champion–Challenger prompt evaluation, and rollback procedures in `README.md` and `docs/market-data-and-paper-trading.md`; verify documented `agentic-lab paper-trial` commands run cleanly against an isolated socket database.

## 5. Integrated Phase 2 Acceptance (Isolated Pilot)

- [x] 5.1 Run an end-to-end offline transport rehearsal in a fresh isolated PostgreSQL + DuckDB/Parquet + MLflow test environment exercising `0001`–`0005` migrations, restricted `r2p_ingest`/`r2p_reader`/`r2p_checkpoint`/`r2p_tracking` roles, four-family ingestion, 5-branch `LiveLLMReader` + Critic recheck, `multi_position_v1` dated Indian charges, gateway-offline replay, and walk-forward evaluation while confirming all Stage 1 fictional baselines still pass.
- [ ] 5.2 When owner-approved read-only market credentials and (if OmniRoute is selected) gateway check `5.1` are ready, run a 1-month NSE+BSE fixed-sample historical paper pilot in an isolated Compose project without touching running 8501–8505 services, verify cold backup/restore and resource headroom, stop temporary containers with volumes retained, and record results in a local copy of `handoff/REPORT.template.txt`.

## Workflow follow-up

- Review completed Phase 2 pilot evidence and human-only paper promotion gates before archiving `live-ingestion-and-llm-reader`.
- Keep live broker order placement and real capital out of scope unless separately proposed and approved after sustained forward paper validation.
