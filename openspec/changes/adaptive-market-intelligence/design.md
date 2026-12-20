# Design

## Context

See [proposal](proposal.md). The confirmed tree includes uncommitted readiness, feed, embedding, grant and Rust changes. Preserve them; recheck the tree before each implementation task. No running service, local secret or provider account is a build prerequisite.

| Observed in this checkout | Consequence |
| --- | --- |
| `run_status.py` infers token readiness from a file and reports public sources ready unconditionally; `supervised_ui.py` also infers live availability from configuration. | Correct the display before adding more indicators. |
| `cli.py` derives macro permissions from embedding selection; `research_context.py` copies manifest permissions onto questions. `public_feeds.py` estimates release and receipt times. | Enforce evidence-level permissions and distinguish estimates from verified vintages. |
| `research_runs.py` defaults to fictional input. `historical_market.py` has prototype paths; `test_indian_ingestion.py` uses mock transport. | Contract tests are not account or feed verification. |
| `market.py` ranks by historical mean net of costs. `supervised_research.py` can block entries. | News hypotheses are not measured return improvements; test new signals in shadow mode first. |
| The manual Node-RED relay, FastAPI roles, Streamlit, PostgreSQL checkpoints, trial store and tracking outbox already exist. | Extend these boundaries; do not create another book, authentication system or order writer. |

## Goals / Non-Goals

**Goals:** Deliver one useful, independently testable slice at a time. First show reliable status, then show a fictional event changing an explanation and research priorities without rewriting a plan. Make more complex models earn their place against simpler baselines.

**Non-Goals:** No real data, gateway dependency, provider activation, clock-driven jobs, automatic promotion, new ledger implementation, orders or active-stack changes. An on-demand replay simulates arrival times; it is not a live service. No claim of statutory fees, profitability or complete market coverage.

## Decisions

### 1. One durable path, two clocks

```text
Manual operator -> Node-RED -> FastAPI -> step a fictional replay
                                          |
Fixture adapters -> rights + time checks -> event journal + work queue
                                          |
                       +------------------+-------------------+
                       |                                      |
              features + exposure graph               held-risk review
                       |
              bounded research shortlist -> five roles + optional questions
                       |                            |
                  shadow report                 critic / block
                                                    |
                                  original policy -> risk -> simulator
                                                    |
                             saved book + outcome + tracking outbox
                                                    |
                 read-only investor views     offline trials -> human review
```

Replay time determines eligibility; wall time measures deadlines and resource usage. Store aware UTC times and display Asia/Kolkata. Require publication, first receipt, availability and required settlement strictly before the relevant cutoff. Apply actions only when effective. An 11:30 correction is eligible for an 11:31 advisory snapshot, not the 09:00 decision. Keep the 09:16 simulated opening separate. Do not refit or call a reader to display a saved decision.

### 2. Make the first task small: remove false readiness

Start with `GET /market/v2/status?readiness=true`, its Node-RED projection and both Streamlit views. Keep the existing response sections and run-list shape; add machine-readable status, observed time and sanitized reason. Replace misleading status values in both producers and consumers together. For the first slice use `unconfigured` or `unverified` where evidence is absent. Do not load credentials or probe services. Previously stored packet counts are historical telemetry, not a current connection check.

Next add append-only observations scoped to source, adapter version, data class, purpose and destination. Keep configuration, authentication evidence, authorization and freshness separate. Record observation time, last valid receipt, expected cadence, coverage, failure category and source reference. At a fixed evaluation clock, unknown evidence is unverified, a negative permission blocks use, a newer failure supersedes old success and age at or above the declared maximum is stale. Show all reasons. Require all relevant checks for verified state; a fixture never verifies an external endpoint.

Resolve uses from independently recorded policy before ingestion, retrieval, embedding and reader dispatch. Intersect permissions across every excerpt, case, question and lesson; prohibitions win. Validate model and vector version together. No implicit reader-key fallback, synthetic-to-real substitution, self-issued grant or permission via configuration. Keep the fictional-only execution gate separate even if a mock grant is valid.

### 3. Normalize once, replay many times

Use typed Python records and the existing snapshot port. Build two local fixture adapters: Upstox-shaped JSON and vendor-neutral files. Cover the [instrument master](https://upstox.com/developer/api-documentation/instruments/), [V3 candle units and intervals](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/), [corporate actions by ISIN](https://upstox.com/developer/api-documentation/get-corporate-actions/) and quote semantics. Treat news and fundamentals as separate revisioned evidence. Provider keys must resolve through dated listing, security and issuer identities; do not assume a symbol uniquely identifies a holding or a candle is an executable quote.

Use Parquet + DuckDB for immutable analytical batches, PostgreSQL for scoped evidence, event identities, progress and results. Store original hash, source event ID, revision lineage, quality, time fields and calendar. A source/revision key reused with a different hash is a conflict, not an update. Link syndicated copies to an original rather than treating them as corroboration. Store proposed new sources as missing-coverage suggestions only. Do not treat a revised macro CSV plus an estimated delay as vintage evidence.

### 4. Bounded work before distributed infrastructure

Use one PostgreSQL queue and a manual Python asyncio consumer. Commit the input and work item together. Claim with short leases, release database connections before computation, then verify lease, control generation, deadline and snapshot when committing. Uniqueness on scope, snapshot, event revision, work type and rule version permits redelivery but only one committed effect. Record attempts, backoff and terminal failures. Use pagination, explicit overload and a reserved path for risk and operator reads. Never hold a database lock across model calls.

Start with a deterministic three-company scenario; then run a generated 5,000-security fixture with 10,000 events, including duplicates, out-of-order revisions and a crash. Proposed test budgets: at most 20 new deep investigations per step, two investigations in flight, at most one critic recheck per investigation. Record p95 queue delay, status latency, backlog, peak memory and duplicate effects. Target p95 status under 1 second during the declared test, zero lost accepted items and zero duplicate committed effects. These are acceptance targets, not measurements.

Keep broker adapters and the event contract independent. Only if repeated runs miss the stated budgets after profiling, compare **one** of Redis Streams or NATS JetStream with the PostgreSQL baseline under the same replay. Kafka/Flink and distributed training are separate scale decisions, not initial dependencies.

### 5. Build impact explanations before predictive claims

Version each feature set with its lookback, units, missing-value policy, eligible IDs, universe and snapshot. Use DuckDB, pandas and NumPy first for price changes, volatility, relative volume, breadth, sector-relative strength and exposures. Add balance-sheet, ownership, commodity, FX, rate, participant and news features only with dated coverage. Compare known observations, not estimated future values. Benchmark Polars or Rust only on measured bottlenecks.

Persist directed relationships with evidence, effective interval, knowledge time, direction, strength if known and uncertainty. Build an as-of NetworkX graph rather than a second database. Initially traverse at most two edges from event to sector to company, suppress cycles and report competing pathways. Example: oil rise -> airline costs -> unhedged vs partially hedged carrier; distinguish currency debt from fuel exposure. Record provenance and explanations, not a guaranteed share-price direction.

Calculate market regime from declared trend, breadth and volatility windows, returning unknown for insufficient evidence. Compare sector strength against a matched benchmark. Rank eligible names by versioned event relevance, exposure, novelty and unusual movement; break ties by stable security ID. Keep risk review of holdings outside the shortlist cap. Audit a deterministic sample of deferred names for missed events.

Route optional governance, supply-chain, macro and counterexample questions through the existing supervisor and frozen context. No extra permanent agent services. Preserve the five core roles, citation checks and one retry. Use mock readers and a network trap. Persist supplemental findings separately from canonical receipts; keep existing `finalize_market` and simulator decisions unchanged in shadow mode.

### 6. Build an investor view early

Use a separate React + TypeScript + Vite build with locally bundled ECharts and accessible tables. Prefer a single chart library initially; add Lightweight Charts or Cytoscape.js only if candle or graph interaction requires it. Keep Streamlit as the operator and engineering view. Expose curated FastAPI GET projections via a fixed same-origin read-only relay; keep the viewer credential server-side and deny all writes. Start with manual refresh. Consider server-sent events for committed updates only after measuring a need, not a timer that starts work.

| Destination | First useful result |
| --- | --- |
| Home | What changed, impact on my virtual holdings, uncertainties, last observed IST time |
| Markets | Sample size, price charts, breadth, movers, sector heatmap and dated event timeline |
| AI Research | Facts vs hypotheses, peer comparisons, source dates, critic objections and what would change the view |
| Portfolio | Cash, unsettled funds, holdings, simulated fills, fees, P&L, drawdown and comparable benchmark |
| Learning Centre | Matched outcomes, baseline comparison, missed opportunities, inconclusive results and review status |
| Advanced | Evidence-backed readiness, prior latency and tokens, queue pressure and export reconciliation |

Build Home and Portfolio from existing saved fixtures first. Add research and market projections as replay work lands. Scope all requests and chart points by book, run and cutoff; cancel stale responses. Use short explanations, labelled direction and uncertainty, not colour alone. No account screens, passwords or model prompts in browser data.

### 7. Experiment ladder, not a production dependency chain

Use the existing `TrialPlan`, walk-forward, evaluation, review and MLflow outbox boundaries. Register one hypothesis and comparison before evaluation. Keep whole dates together, purge overlapping unresolved labels, fit transforms and calibration only on earlier data and reserve untouched periods. Compare identical sample, budget, risk and cost assumptions. Include skips, blocked cases, missing marks and tracking failures. Separate claim grounding, forecast calibration and continuous net book return. Persist seeds, dependency versions, feature hashes and negative results.

| Level | First implementation | Decision to continue |
| --- | --- | --- |
| Reference | Historical frequency, scaled logistic, LightGBM and cash/holding benchmarks | Reproduce existing receipts and flag sparse samples |
| Event features | Compare one feature family at a time; statistical regime and anomaly baselines | Keep only measurable improvements on matched unseen periods |
| Diagnostics | Drift reports, grouped errors, feature attribution and bounded tuning on development folds | Compare simple thresholds with River, feature ablation with SHAP, fixed grid with Optuna; retain complexity only if useful |
| Deep learning | Optional CPU-only PyTorch worker, small GRU sequence candidate first | Compare with LightGBM at matched cutoffs; no TensorFlow duplicate stack. Defer transformers and graph neural networks until justified |
| Sequential experiments | Contextual bandit over fixed research policies, then Gymnasium + Stable-Baselines3 PPO | Replay fixed seeds against no-change policy and baselines; no operational writes or automatic promotion |

Use terminal or explicitly unresolved outcomes, not fabricated rewards. Reward is change in marked net equity after costs, with separately declared incremental drawdown and concentration penalties; never subtract embedded fees or slippage twice. Enforce action masks and simulator vetoes independently. A drift alert creates a draft, not a review. Require an authenticated human review outside the viewer and experiment worker, validating exact result and draft references. Quarantine demonstration approvals from trusted retrieval without altering past records.

### 8. Share memory with Windows

The owner reports 32 GB physical RAM. The WSL snapshot showed 15 GiB visible, 5.7 GiB available, 241 MiB swap in use and 12 logical CPUs. This is not a permanent 15/15 split or a peak measurement. Keep existing WSL settings. Start with one bounded job, two CPU threads, a 2 GiB job limit and no GPU requirement. Stop the optional workload on OOM, sustained swapping or degraded Windows interactivity. Record host and guest available memory before, during and after; sample the isolated job separately.

If a repeatable workload still hits memory pressure after reducing batch size and concurrency, request a separate maintenance window. Record the exact prior WSL setting (including absence), ensure no active deployments or other sessions will be interrupted, and assess Windows headroom first. A temporary 20 GiB trial, at most 24 GiB if justified, is an option, not a default. Any approved change must include restoration of the exact prior setting and verification of both Windows and WSL after the job, including failure or cancellation. No WSL shutdown or host change as part of this plan.

## Risks / Trade-offs

- **Misleading green status:** prefer unknown over a guess. Keep actual source checks independent of display refresh.
- **Overfitting and leakage:** perturb future observations, split by date, report uncertainty and reject contaminated trials. A fictional result never establishes an investment edge.
- **Scope creep:** freeze one task and its tests per implementation turn. Keep extra tools out of default images; separately lock frontend, Rust and training dependencies. No model downloads or provider files.
- **Resource contention:** run only one optional worker at a time. Defer training or high-volume work rather than reduce control-plane capacity.

## Migration Plan

1. Capture baseline hashes and tests on the confirmed tree. Land readiness corrections before any new ingestion work. Keep existing manual APIs and unchanged fixture receipts.
2. Introduce only additive, checksum-tracked migrations at the next unused sequence. Use a fresh disposable database with owner-applied grants and least-privilege probes. Never edit applied SQL or test on the working database.
3. Release dashboard projections, replay, shadow research and experiments behind independent opt-ins on isolated builds. Record results in a local copy of the handoff template. Roll back by disabling the affected path and selecting the prior compatible build; retain records and volumes.
4. Separate future decisions: authorized one-month historical validation plus warm-up and independent comparison, then forward shadow paper validation, then a separately approved operations review. Require gap and duplicate reconciliation, late-event/reconnect handling, backup/restore, resource headroom and observed Windows UI behavior. No approval is implied by completing the offline backlog.
