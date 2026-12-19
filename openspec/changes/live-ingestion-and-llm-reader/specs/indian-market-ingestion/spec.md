# Spec Delta

## Purpose

Acquire, normalize, and store authorized NSE/BSE market observations, corporate disclosures, participant aggregates, and macroeconomic releases deterministically before decision cutoffs without placing orders or invoking language models.

## ADDED Requirements

### Requirement: Collect read-only equity market bars and instruments
The ingestion workflow SHALL fetch authorized NSE and BSE cash-equity instrument definitions, historical candles, and session opening observations using read-only credentials only. Every stored bar and instrument record SHALL preserve venue, ISIN, symbol validity, raw INR prices, volume, corporate-action factors, and distinct publication, receipt, and availability timestamps.

#### Scenario: Rate-limited multi-window bar collection is idempotent
- **GIVEN** an authorized read-only market feed with per-second, per-minute, and per-30-minute request ceilings
- **WHEN** the collector fetches a multi-month NSE and BSE equity history twice, including an interrupted partial batch
- **THEN** obey every declared rate ceiling and request-window limit without calling any order or portfolio-mutation endpoint
- **AND** store one canonical bar set with identical content hashes and zero duplicate `(security, venue, interval, session, revision)` rows

#### Scenario: Prohibited broker feeds are rejected before network access
- **WHEN** an operator configures a market feed whose recorded terms disallow virtual or paper trading
- **THEN** refuse collection before opening a network connection or reading credentials
- **AND** record the missing or prohibited permission reason without substituting fictional prices

### Requirement: Ingest corporate disclosures, deals and surveillance notices
The collector SHALL ingest NSE and BSE corporate announcements, structured financial results, shareholding and promoter-pledge disclosures, bulk/block/acquisition disclosures, and ASM/GSM surveillance circulars as immutable, content-hashed revisions. Every passage SHALL preserve its source document hash, issuer or market scope, and exact exchange publication and local receipt times in UTC.

#### Scenario: Post-cutoff filing is stored without leaking into the morning run
- **GIVEN** a quarterly result or order-book announcement published on the exchange at 09:05 Asia/Kolkata and ingested at 09:06 Asia/Kolkata
- **WHEN** the collector writes the document and a replay or morning run evaluates the 09:00 Asia/Kolkata cutoff for that session
- **THEN** persist the revision with `available_from >= 09:06 Asia/Kolkata` so later sessions can read it
- **AND** exclude it from the 09:00 Asia/Kolkata snapshot and retrieval results for that session

#### Scenario: Shareholding pledge and bulk deal disclosures keep distinct granularity
- **WHEN** the collector ingests a promoter-pledge table alongside an issuer-specific bulk deal disclosure
- **THEN** store each under its declared granularity (`ownership_disclosure` versus `bulk_block_deal`) with party, side, quantity, and period preserved
- **AND** re-running the collector on unchanged exchange files writes no duplicate documents or passages

### Requirement: Ingest aggregate participant flows as market context
The collector SHALL ingest daily foreign and domestic institutional cash and derivatives flow summaries with `GLOBAL` subject scope, `market` scope level, and `exchange_aggregate` granularity. Provisional and revised releases SHALL retain separate revision lineage and availability timestamps.

#### Scenario: Evening provisional FII/DII summary becomes eligible next morning
- **GIVEN** a provisional institutional flow summary published at 18:30 Asia/Kolkata on session T
- **WHEN** ingested before 09:00 Asia/Kolkata on session T+1
- **THEN** admit it as market-wide context for session T+1 while excluding it from session T's 09:00 cutoff
- **AND** keep its `GLOBAL` scope so no downstream role can treat it as an issuer-specific trade

### Requirement: Ingest domestic and global macro releases with publication times
The collector SHALL ingest domestic policy, inflation, and reference exchange-rate series alongside authorized public-domain global yield and crude-oil series. Each observation SHALL separate the economic `observation_date` from the verified `published_at`, `received_at`, and `available_from` timestamps, and SHALL reject sources lacking model-training or simulation rights when those uses are requested.

#### Scenario: Reference exchange rate and policy release respect actual release clock
- **GIVEN** an INR/USD reference rate or monetary-policy statement dated session T and published during afternoon Indian hours on session T
- **WHEN** normalized into the macro store
- **THEN** record session T as `observation_date` and the afternoon timestamp as `published_at`
- **AND** exclude the observation at 09:00 Asia/Kolkata on session T while making it eligible at 09:00 Asia/Kolkata on session T+1

#### Scenario: Missing holiday macro observation remains null rather than zero
- **WHEN** a domestic or international holiday leaves one macro series unobserved on a calendar date
- **THEN** preserve the missing value explicitly without coercing it to zero or fabricating an unannounced carry-forward release

### Requirement: Keep ingestion deterministic and air-gapped from language models
All market, corporate, participant, and macro collectors SHALL execute as explicit operator or offline batch commands using deterministic parsers only. Collectors SHALL NOT invoke language models, modify virtual portfolio balances, or auto-trigger paper trades upon completion.

#### Scenario: Ingestion failure quarantines bad input without touching books
- **WHEN** an upstream response is malformed, truncated, or fails schema or checksum validation
- **THEN** abort or quarantine the affected batch with a sanitized diagnostic and zero partial writes to active evidence or bar snapshots
- **AND** leave all committed virtual books, run controls, and prior snapshots unchanged
