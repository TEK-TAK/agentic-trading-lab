# Proposal

## Why

At the `M0` baseline (`029dcd1636b3`), the repository preserves manual offline slices, an oil-only connected investigation that still registers rows in `research_v1.books` (`RES-002` / `R10`), disconnected acquisition previews (`R4`), no standing `Autonomous`/`Assisted` mission controller (`M3`), and open integrity defects across viewer projections (`F8`), scale benchmarking (`F7`), reader budgeting (`F9`), positive reviewer identity (`F3`), and RL/bandit parity (`F4`–`F6`). Delivering a cohesive, traceable specification and implementation roadmap across `M1`–`M5` and `M7` closes these architectural and integrity gaps on fictional inputs so the self-hosted autonomous financial intelligence agent is verified end-to-end before any `M6` real-data authorization.

## What Changes

- **Runtime ownership (`OPS-001`, `AI-001`, `DAT-002`)**: Copilot and VS Code are development tools only. The installed worker owns the mission. All hosted inference, including hosted embeddings, goes through a separately configured runtime OmniRoute endpoint. VIO is preferred subject to entitlement and model verification; neither an installed gateway nor a route alias proves access. There is no direct provider or Copilot fallback.
- **Market data is independent of AI**: Start with Angel One historical cash-equity candles, with Upstox as an explicitly selected alternative. Reuse the adapter interface; verify each source independently. Changing providers requires a new source binding, not just a different URL. Keep streaming, automatic failover and order routing outside this increment.
- **Research-only & price-independent isolation (`M1`: `RES-002`, `RES-001`, `R10`, `A5`, `A6`, `G13`, `G16`)**:
  - Add an additive PostgreSQL migration (`0018+`) decoupling research-only and connected event investigations from `research_v1.books` and `research_v1.book_classes` so investigations without prices or an existing paper book execute with **zero** writes to `books`, `book_classes`, `decisions`, `reviews`, `portfolio_steps`, `positions`, and `pending_exports`.
  - Generalize connected event research beyond oil (`oil-research.v1`) to admit a distinct dated company disclosure/filing scenario, preserving contradiction lineage, duplicate-delivery idempotency, and late-correction immutability.
  - Connect a **two-way Obsidian Secondary Brain** (`vault/human-notes/` read-only -> attributed human leads; verified company/event/lesson briefs -> `vault/agent-knowledge/*.md` with YAML provenance and `[[WikiLinks]]`) without modifying human files or polluting pre-cutoff historical evidence.
- **Unified source registry, recoverable acquisition & isolated public-internet dry run (`M2`: `DAT-001`, `DAT-002`, `DAT-003`, `R4`, `A1`–`A4`, `G17`)**:
  - Map all eight data groups to immutable source identities, access methods, cadences, rights, retention rules, dependencies, and explicit unknowns while distinguishing candidate sources from enabled adapters.
  - Connect permitted fictional adapters through validation, durable storage revisions, `readiness_observations` receipts, `market_events` journal entries, and bounded work-queue references with idempotent crash/retry cursor recovery.
  - Prepare an isolated, read-only collection rehearsal for permitted BSE announcements and RBI/FBIL releases. Verify access, retention and display rights separately; public availability is not a grant.
  - Intersect per-source permissions across multi-source snapshots and reject stale, conflicting, future, exact-cutoff (`>= 09:00 IST`), or prohibited-destination inputs.
- **Mission controller, two interaction modes & human leads (`M3`: `MIS-001`, `MOD-001`, `MOD-002`, `HUM-001`, `R3`, `R6`, `A7`, `N1`–`N5`)**:
  - Persist durable mission objectives, allowed scopes, budgets, control generations, and next actions so unfinished missions restart without duplicate effects and unarmed startups perform zero automatic work.
  - Implement the two interaction modes—explicitly armed **Autonomous** (default standing mission) and temporary **Assisted** focus—where Assisted records origin, scope, expiry, and parent mission, keeps held-risk review active, and restores the parent mission once unless superseded by a newer pause, stop, or objective change.
  - Route natural-language operator leads into attributed unverified research questions and dated evidence-backed answers (confirmed, contradicted, or unknown) without turning suggestions into facts, approvals, or trades.
- **Interrupted-day rehearsal, single-scope HTTP benchmark & boundary alignment (`M4`: `OPS-002`, `OPS-003`, `UI-001`, `F7`, `F8`, `R5`, `A9`, `A10`, `G12`, `N13`, `N14`)**:
  - Rehearse a full interrupted session with delayed/duplicate deliveries, simulated outage across a cutoff, bounded recovery, cursor/backlog reconciliation, and daily summary reporting without Copilot or gateway dependence.
  - Upgrade the 10,000-event / 5,000-security replay benchmark to poll actual HTTP status routes concurrently against one growing scope (`p95 < 1.0s`, zero lost accepted events, zero duplicate effects, recorded peak RAM).
  - Remove hardcoded `OPENINGS`/`CALENDAR` fallbacks and fix `"PENDING"` -> `"pending_next_open"` classification in `investor.py`, while aligning Node-RED/API route boundaries and read-only viewer protections.
- **Reader budgeting, two-tier OmniRoute verification, versioned decision attribution & joint factor risk (`M5`: `AI-001`, `DEC-001`, `RISK-001`, `F9`, `R7`, `A8`, `G1`–`G3`, `G5`, `G8`, `G15`, `G18`, `N6`–`N8`)**:
  - Plan specialist + possible critic-recheck budgets before dispatch (batching/routing within request, token, and deadline ceilings, or explicitly deferring non-mandatory work) with zero fallback to unauthorized models or Hugging Face.
  - Route five specialist roles to the fast tier and critique/dialogue to the deep tier through OmniRoute. Verify both against permitted evidence; retain deterministic claim checks even when both models agree.
  - Compare immutable versioned strategies on identical dated evidence (including declining high-probability negative-net setups and single-input attribution) and enforce independent joint factor, issuer, sector, cash, liquidity, and drawdown risk vetoes while keeping mandatory exit review active.
- **Positive reviewer governance, shadow counterfactuals & RL/bandit parity (`M7` offline integrity: `MEM-001`, `GOV-002`, `LRN-001`, `LRN-002`, `F3`–`F6`, `R8`, `R9`, `A11`, `G6`, `G7`, `G9`–`G11`, `G14`, `N9`–`N12`)**:
  - Enforce positive `r2p_review` reviewer identity and trusted DB-side recording timestamps in PostgreSQL and Python (`F3`), rejecting workers, unrelated roles, or table owners posing as human reviewers, and isolating human leads from validated lessons (`MEM-001`).
  - Link settled forecast misses and counterfactual rejected/deferred candidates (net of costs, never recorded as fills) to deduplicated experiment drafts (`LRN-001`).
  - Fix RL episode date/path overlap (`F4`), enforce mandatory-exit-first and missing-mark buy blocking in `gym_paper_env.py` (`F5`), and reconcile `contextual_bandit.py` next-mark vs. next-opening prices (`F6`) against the canonical simulator and hold-cash baseline.

### Scope, Paper-Trading Boundary & Out-of-Scope Behavior
- **Separate evidence**: Fictional offline tests prove software behavior only. A separate authorized environment must demonstrate actual collection, a named model response through OmniRoute, a verified citation and a retrievable report. Record each result independently. Neither a single good answer nor a successful request establishes trading skill.
- **Default-off boundary**: No unattended host timers, broker order calls, Hugging Face access, unrestricted host filesystem mounts, or active stack replacements (`lab-r2p-vio-live` remains untouched) are enabled.
- **Explicitly out of scope**: `M6` (`VAL-001` historical evaluation and `VAL-002` forward virtual paper book) requires separate approval, licensed data, validated coverage and authorized access. `M8` (`CAP-001` real capital) is excluded.

## Capabilities

### New Capabilities
- `autonomous-mission-control`: Standing mission persistence, control-generation recovery, armed `Autonomous` versus temporary `Assisted` focus restoration, held-risk continuity, and natural-language human research-lead handling (`MIS-001`, `MOD-001`, `MOD-002`, `HUM-001`).
- `recoverable-source-acquisition`: Unified eight-group source registry, permitted adapter-to-storage-to-journal collection with durable receipts and idempotent cursor recovery, and multi-source rights intersection (`DAT-001`, `DAT-002`, `DAT-003`).

### Modified Capabilities
- `supervised-paper-research`: Bookless and price-independent research isolation (`RES-002`), generalized company-disclosure event research (`RES-001`), pre-dispatch model budget planning (`AI-001`), versioned strategy attribution and joint factor risk vetoes (`DEC-001`, `RISK-001`), interrupted-day rehearsal and single-scope HTTP scale benchmark (`OPS-002`, `OPS-003`), and viewer/relay route alignment without sample price fallbacks (`UI-001`).
- `market-evidence-snapshots`: Multi-source snapshot rights intersection, delivery delay/correction quality reporting, and price-independent snapshot eligibility (`DAT-003`, `RES-002`).
- `dated-retrieval`: Separation of unverified human leads from validated lessons, dated dependency-graph cutoff filtering, and post-eligibility regime/ageing comparison (`MEM-001`, `HUM-001`).
- `paper-skill-evaluation`: Positive `r2p_review` human-reviewer enforcement (`GOV-002`), counterfactual shadow tracking and recurring-error hypothesis linkage (`LRN-001`), and disjoint RL/bandit evaluation with simulator parity (`LRN-002`).

## Impact

- **Database migrations**: New additive SQL migrations (`0018+` in `src/agentic_trading_lab/research_migrations/` and role-privilege scripts in `scripts/`) for bookless research investigations, producer collection cursors/receipts, mission/assisted-focus/human-lead tables, and positive `r2p_review` trigger enforcement; zero edits to applied migrations `0001`–`0017`.
- **Python package (`src/agentic_trading_lab/`)**: Updates and modular additions across `event_research.py`, `event_scenarios.py`, `research_runs.py`, `readiness.py`, `acquisition.py`, `indian_ingestion.py`, `supervised_api.py`, `supervised_ui.py`, `investor.py`, `llm_reader.py`, `market.py`, `multi_position.py`, `retrieval.py`, `trial_store.py`, `error_drift.py`, `scale_benchmark.py`, `gym_paper_env.py`, `contextual_bandit.py`, and new mission/lead orchestration modules.
- **Interfaces & packaging**: `node-red/supervised-flow.json`, `dashboard/src/`, `scripts/check-packaged-worker.py`, `docs/local-service-api.md`, `docs/market-data-and-paper-trading.md`, and `docs/requirements.md` evidence links. No new runtime third-party Python dependencies required (`requirements.lock` preserved).
