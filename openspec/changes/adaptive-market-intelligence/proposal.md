# Proposal

## Why

The lab can replay a manual fictional investigation, but a configured feed can look healthy without delivering usable evidence, and the owner cannot easily see how new events affect holdings. Build a repeatable offline path from a changing market scenario to an understandable explanation and a measured, reviewable improvement, without waiting for a broker account.

## What Changes

- Start with trustworthy status and source permissions. Distinguish configuration, actual observations, stale or missing data and permission to use it. Do not assume a batch authorizes every passage.
- Introduce a provider-neutral, manually stepped event replay. Preserve revisions, cutoffs and receipts; demonstrate an oil shock, a currency move and a late correction using fictional data.
- Screen the universe cheaply, relate events to dated sector and company exposures, then assign bounded research. Always cover existing holdings. Keep experimental rankings separate from the current paper policy.
- Add a plain-language, read-only investor dashboard with six destinations. Retain Streamlit controls and diagnostics, the five required specialist roles, the critic and simulator ownership of virtual INR.
- Measure forecast changes against simple baselines and record mistakes, drift, draft lessons and explicit review decisions. Add isolated CPU experiments for PyTorch and sequential policies after the baseline is reliable.
- Measure resource use alongside Windows workloads. Defer high-volume messaging, distributed compute and hardware changes until the workload justifies them.

## Capabilities

### New Capabilities

- `market-event-replay`: Reconstruct changing information, explain cross-sector impacts and produce a reproducible worklist.
- `investor-dashboard`: Browse scoped market, research, portfolio and learning summaries without operating the simulator.

### Modified Capabilities

- `market-evidence-snapshots`: Add evidence-backed readiness and per-source, per-destination permission checks.
- `supervised-paper-research`: Add bounded, event-directed investigation alongside the unchanged manual workflow.
- `paper-skill-evaluation`: Add drift investigations, isolated candidate experiments and verifiable review provenance.

## Impact

Planning baseline: `689ae8bfac1be3d4ead8cf6f4558eb31c7f4dae6` plus the owner-confirmed working tree. Build on the existing Python API, research and evaluation modules, PostgreSQL/pgvector, DuckDB/Parquet, Node-RED relay and optional Rust implementation. New interfaces are additive and opt-in; preserve prior receipts and default operation. New frontend and training dependencies belong in separate builds, not the lightweight scanner.

This change uses fictional data, simulated time and offline readers only. It does not authorize provider calls, external processing, account setup, real feeds, timers, broker orders, real capital, automatic promotion, an active deployment replacement or a WSL settings change. The existing [historical pilot](../live-ingestion-and-llm-reader/tasks.md) and [gateway checks](../full-local-tool-stack/tasks.md) remain separate. Neither a prototype score nor this plan closes them.
