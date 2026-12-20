# Tasks

Start at **1.1 only**. Work in order, one named task per implementation pass. Before editing, confirm the base and existing working changes. Use fictional inputs, a network trap and disposable stores. Record commands, expected vs observed results, failures, skips and the next decision in a local copy of the [report template](../../../handoff/REPORT.template.txt). A checkbox requires its own evidence.

## 1. Truthful readiness and data rights

- [x] 1.1 Correct `run_status.py` and `supervised_ui.py` readiness labels together. Document the response in `docs/local-service-api.md`. Add API and Streamlit cases proving a configured path, installed collector or historical reader packet alone never means verified, no account state is guessed, refresh performs zero provider calls or writes, and ordinary run-list responses are unchanged.
- [x] 1.2 Add scoped, append-only readiness observations in a new research migration. Verify double apply, drift rejection, role denials and preservation of old receipts on a disposable database; document grants and the migration order in `DEPLOYMENT.md`.
- [x] 1.3 Derive visible freshness, permission and failure reasons from dated observations with an injected clock. Test just before, at and after expiry, newer failure after success, and missing mandatory vs optional coverage. Document how to read the timestamps.
- [x] 1.4 Remove configuration-derived permission and implicit credential fallback from the ingestion and embedding paths. Test missing, expired, revoked and prohibited grants with fictional manifests, a network trap and zero partial writes; document the purpose/destination matrix.
- [x] 1.5 Carry per-source provenance through retrieval, questions and outbound validation. Test a mixed-rights packet, reviewed lesson and wrong vector space; assert no external dispatch, no fallback and unchanged eligible local results. Document the denial reasons.
- [x] 1.6 Separate estimated macro publication and receipt times from verified vintages. Test a holiday delay, revised value, null observation and exact-cutoff arrival; show excluded rows in a quality report and update the market-data guide.

## 2. Provider-independent contracts

- [x] 2.1 Define the normalized listing, candle, corporate action and opening records. Compare Upstox-shaped and generic fictional fixtures for identical economics and distinct provenance across dual listings, renames, splits and delistings. Document field mappings and unresolved semantics.
- [x] 2.2 Reconcile instrument files, V3 interval windows, ISIN-based corporate actions and opening quotes with the documented contracts in `historical_market.py`. Use mock transport to assert methods, paths, date boundaries, rate limits, quarantine and restart without duplicate rows; record which endpoints remain unverified.
- [x] 2.3 Normalize fictional filing, news, ownership, participant and economic revisions. Verify late filings stay excluded, copied headlines do not multiply evidence, aggregate flows stay global and a proposed new source cannot enable collection. Document coverage by family.

## 3. First investor dashboard

- [x] 3.1 Add scoped read-only FastAPI summaries and fixed viewer relay paths over saved checkpoints. Test viewer GET access, unauthorized responses, forbidden mutations, redaction, cross-book isolation and no upstream work. Publish the API examples.
- [x] 3.2 Scaffold a separate locked React/TypeScript/Vite frontend with local ECharts, six navigation destinations and persistent selection. Show honest empty states for pending views. Verify type-check, production build, keyboard navigation and narrow-screen layout; document local fixture preview.
- [x] 3.3 Build Home, Portfolio and Advanced using saved fictional runs. Verify balances, unsettled funds, holdings, fees, realized/unrealized P&L, drawdown, benchmark gaps and stale status against receipts. Test delayed responses, missing marks and table alternatives; add a plain-language walkthrough.

## 4. Manually stepped market events

- [x] 4.1 Add versioned event contracts and an immutable journal with a new migration. Test stable IDs, duplicate and syndicated deliveries, conflicting hashes, corrections and independent replay scopes. Document the event envelope and clock rules.
- [x] 4.2 Add the bounded PostgreSQL work queue and asyncio consumer with leases, explicit overload and retry limits. Test competing consumers, lease expiry, terminal failure and restart after publication; prove one committed effect and no open transaction during analysis. Document recovery.
- [x] 4.3 Add operator-only replay steps and pause/resume/cancel through the existing control boundary. Demonstrate 08:45, 09:00 and 11:30 updates with an unchanged 09:00 plan and distinct 11:31 report. Test viewer denial, stale generations and restart with no automatic work; document the scenario.

## 5. Features, sectors and market conditions

- [x] 5.1 Compute versioned price, volume, volatility, breadth and relative-strength features with DuckDB and Python. Test hand-calculated values, warm-up exclusions and invariance to future rows and input order; publish a feature dictionary.
- [x] 5.2 Add dated fundamental, currency, commodity, rates, ownership and event features. Test unit normalization, announcement surprises, unavailable revisions and unknown vs zero exposures; document provenance and missingness.
- [x] 5.3 Build a dated NetworkX exposure graph backed by versioned relationships. Replay an oil shock across two differently hedged airlines and a producer; test contrary paths, currency exposure, cycles, late supplier links and missing hedges. Document the explanation format.
- [x] 5.4 Add interpretable regime, sector rotation and anomaly indicators with declared windows. Verify rising, declining, sideways, volatile and insufficient-history fixtures and matched benchmarks. Document thresholds as experimental, not trading rules.

## 6. Selective research and explanations

- [x] 6.1 Produce a stable shortlist, separate held-risk review and deterministic audit sample of deferred names. Verify the 20-name cap, tied scores, dual listings, suspended holdings and identical results on shuffled input. Explain exclusions and budget decisions in the research guide.
- [x] 6.2 Route supplemental exposure, governance and supply-chain questions via the existing supervisor. Test two concurrent investigations, all five mandatory roles, one retry maximum per run, frozen citations, pause/restart and unchanged deadlines. Document role selection.
- [x] 6.3 Persist advisory findings apart from the existing ranking and portfolio. Verify a conflicting later event changes only its explanation, not earlier hashes, cash, orders or fees. Show a blocked case and an eligible exit in the walkthrough.
- [x] 6.4 Complete Markets and AI Research with sample breadth, movers, price history, sector heatmap, event timeline, affected holdings, evidence and critic disagreements. Verify cross-page scope, gaps, direction labels and keyboard-accessible tables against the oil and currency scenarios; update UI documentation.

## 7. Governed improvement

- [x] 7.1 Extend preregistered walk-forward comparisons with one shadow feature family at a time. Test settled labels, date grouping, overlap purging, no holdout tuning, no-refit inspection and one MLflow receipt on retry. Document how to compare frequency, logistic and LightGBM forecasts separately from book returns.
- [x] 7.2 Group recurring errors by regime and sector and emit deduplicated draft hypotheses. Verify seven of thirty observations remain inconclusive, a qualifying drift window creates one draft and later evidence cannot change a frozen report. Publish threshold examples.
- [x] 7.3 Require traceable human review through the separate review role for exact result and draft IDs. Preserve legacy records but exclude unverified approvals from trusted context. Test automated approval denial, settlement cutoff, cross-book isolation, duplicate review and non-activating rollback; document the owner review procedure.
- [x] 7.4 Complete Learning Centre with sample counts, uncertainty, calibration, misses, unresolved outcomes, approved vs draft lessons and tracking status. Verify that the viewer cannot approve, replay or change a strategy; document labels with a fictional example.
- [x] 7.5 Benchmark bounded parameter search, drift detection and explanations against a fixed grid, simple thresholds and feature removal. Evaluate Optuna, River and SHAP only in an isolated research build; record cost, stability, leakage checks and retain/defer decisions in the evaluation guide.

## 8. Isolated CPU learning experiments

- [x] 8.1 Create an optional, separately locked CPU training target with one job, two threads and an initial 2 GiB limit. Verify offline startup, cancellation, a resource-limit failure, no gateway or book-write access and unchanged lightweight CLI imports. Document resource sampling and cleanup.
- [x] 8.2 Train a small seeded PyTorch GRU on fictional sequence windows versus the matched LightGBM baseline. Verify split boundaries, deterministic CPU reruns within a preregistered tolerance, performance and memory reporting, and no automatic promotion. Document the experiment card.
- [x] 8.3 Implement a contextual bandit over fixed research choices in a disposable simulation. Compare against a fixed selector with matched seeds and delayed observations; test that unresolved outcomes cannot update a reward. Document allowed choices and limitations.
- [x] 8.4 Wrap the simulator in a Gymnasium environment. Verify reset reproducibility, action masks, T+1, missing marks, partial fills, independent risk vetoes and net-equity reward without double-counting charges. Document states, actions, penalties and termination.
- [x] 8.5 Run a bounded Stable-Baselines3 PPO challenger against the fixed and bandit baselines on held-out fictional episodes. Verify repeatable evaluation, veto logs, early stop and zero operational writes. Record uncertainty and a retain/reject/inconclusive decision, never an activation.

## 9. Integrated acceptance and scale decision

- [x] 9.1 Rehearse the complete fictional journey in a fresh isolated project: step the shock, investigate, simulate, score, interrupt tracking, recover and inspect all six views. Verify old scanner receipts and book histories, exact fee strings with and without the optional Rust extension, no duplicate events, no external traffic and no active-stack changes.
- [x] 9.2 Replay 10,000 fictional events across 5,000 securities under the declared caps. Capture queue delay, p95 status latency (target under 1 second), peak memory, swap, Windows responsiveness when observed, zero lost accepted events and zero duplicate effects. Record unavailable measurements explicitly; stop isolated services and retain volumes.
- [x] 9.3 Validate the change strictly and record the integrated evidence, failures, skipped checks, rollback result and next decision in the local report. Compare measured bottlenecks with the design gates; a missed target remains open, not a reason to silently increase WSL memory or enable a broker.

## Workflow follow-up

- Only after representative evidence: consider a separate high-volume queue comparison, streaming dashboard transport, advanced PyTorch models or additional native acceleration.
- Keep the one-month authorized historical pilot, forward paper validation and operational rollout separate and sequential. No real feed, provider, scheduling, host change or deployment is authorized here.
