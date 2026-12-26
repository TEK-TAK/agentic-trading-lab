# Design

## Context

See `proposal.md` for motivation and scope boundaries. At commit `029dcd1636b3` on `architecture/autonomous-trading-lab`, the repository contains 17 ordered PostgreSQL migrations (`0001_runs.sql` through `0017_connected_event_research.sql`), 74 Python modules, a read-only Node-RED/React viewer path, and the `M0` release gates (`scripts/check-architecture.py` and `scripts/check-packaged-worker.py`). Applied migrations `0001`–`0017` are immutable, `requirements.lock` is pinned for offline `worker-reuse` builds, and `lab-r2p-vio-live` must remain untouched during development and testing.

## Goals / Non-Goals

**Goals:**
- Preserve immutable durable identities and control-generation fencing for research-only and connected investigations while writing zero rows to `research_v1.books` and `research_v1.book_classes` (`RES-002`).
- Unify producer collection, journal admission, bounded queue execution, standing mission state (`Autonomous` vs. `Assisted`), and human-lead tracking on PostgreSQL without background host timers or Copilot runtime dependencies (`M1`–`M4`).
- Close all offline-testable integrity defects (`F3`–`F9`, `R4`–`R10`) with deterministic unit, disposable PostgreSQL, Node-RED, dashboard, and unmounted packaged-worker verification (`M4`, `M5`, `M7`).

**Non-Goals:**
- Editing any existing migration `0001`–`0017`, adding external runtime packages to `requirements.lock`, enabling live market or LLM endpoints, running `M6` (`VAL-001`, `VAL-002`) real-data pilots without separate owner licensing approval, or designing `M8` (`CAP-001`) live order routing.

## Decisions

### 1. Bookless Research Identity & Price-Independent Snapshots (`RES-002`, `RES-001` — Migration `0018`)
- **Problem**: `research_v1.runs` (`0001_runs.sql`) declares `FOREIGN KEY (experiment_id, book_id, policy_version) REFERENCES research_v1.books (experiment_id, book_id, policy_version)`, forcing `ResearchLog._register` to insert into `research_v1.books` even for non-trading connected investigations (`R10`). Meanwhile `frozen_runs`, `run_controls`, `run_checkpoints`, `research_packets`, `advisory_assessments`, `connected_run_links`, and `connected_stage_receipts` all key off `(experiment_id, book_id, run_id)`.
- **Decision**: Add `0018_research_only_scopes.sql`:
  1. Create append-only `research_v1.research_scopes (experiment_id, scope_id, policy_version, recorded_at)` with `r2p_reader` `SELECT` and `r2p_checkpoint` `SELECT, INSERT` grants.
  2. Add `run_purpose text NOT NULL DEFAULT 'paper_book' CHECK (run_purpose IN ('paper_book', 'research_only'))` on `research_v1.runs`, drop `runs_experiment_id_book_id_policy_version_fkey`, and install a `BEFORE INSERT` trigger `enforce_run_scope_binding()` on `research_v1.runs`:
     - When `run_purpose = 'paper_book'`, require `(experiment_id, book_id, policy_version)` to exist in `research_v1.books` (preserving exact FK semantics for all paper books).
     - When `run_purpose = 'research_only'`, require `(experiment_id, book_id, policy_version)` to exist in `research_v1.research_scopes` and reject registration if `(experiment_id, book_id)` exists in `research_v1.books` or `research_v1.book_classes`.
  3. Install a `BEFORE INSERT` trigger on `research_v1.decisions` rejecting any `run_id` whose `runs.run_purpose = 'research_only'`, guaranteeing at the database boundary that research-only runs can never produce trading decisions, portfolio steps, positions, or exports.
  4. Extend `market_snapshot.py` and `event_research.py` with `purpose="research_only"` snapshot assembly so missing price feeds mark price metrics `None` rather than blocking eligible disclosure/macro analysis, while `paper_book` snapshots remain fail-closed on missing prices.
  5. Generalize `event_scenarios.py` and `event_research.py` from oil-only `Economic` series to a polymorphic scenario contract supporting dated `Filing` / `Announcement` company disclosures (`disclosure-research.v1`), recording explicit `contradictions` and end-to-end source-to-assessment `evidence_lineage`.
- **Alternatives considered**: Duplicating all six `runs`/`frozen_runs`/`run_controls`/`run_checkpoints`/`research_packets`/`advisory_assessments` tables into parallel `investigation_*` tables was rejected because it duplicates control-generation and packet validation logic across two schemas and weakens shared status inspection.

### 2. Unified Source Registry & Recoverable Producer-to-Journal Acquisition (`DAT-001`–`DAT-003` — Migration `0019`)
- **Decision**: Expand `SOURCE_GROUPS` in `readiness.py` into typed `SourceRegistryEntry` records covering all eight groups with immutable `source_id`, `access_method`, `cadence`, `permitted_uses`, `retention`, `dependencies`, `unknowns`, and `adapter_state` (`candidate` vs. `enabled_fixture`). Add `0019_collection_producers.sql` with `research_v1.collection_revisions` and `research_v1.collection_cursors`. A unified `collect_adapter_window()` producer validates records, stores `collection_revisions`, writes `market_events` and `readiness_observations` referencing the stored revision/event digest, enqueues bounded `event_work`, and advances `collection_cursors` last so crash retries reconcile idempotently without losing records or double-advancing cursors. Multi-source snapshot assembly intersects `permitted_uses` and `permitted_destinations` across all included sources and emits delivery-delay/correction/non-session quality metrics.
- **Alternatives considered**: Advancing cursors in memory or before `event_work` enqueue was rejected because mid-flight crashes would drop downstream research triggers.

### 3. Durable Mission Controller, Two Modes & Human Leads (`MIS-001`, `MOD-001`, `MOD-002`, `HUM-001` — Migration `0020`)
- **Decision**: Add `0020_missions_and_leads.sql` (`research_v1.missions`, `research_v1.mission_controls`, `research_v1.assisted_assignments`, `research_v1.human_leads`) and `mission_control.py`:
  - Startup loads saved state without running background loops; a fresh store starts `unarmed`.
  - Explicit operator `arm` sets `mode = 'autonomous'` and processes eligible queued events within declared scope and call/run budgets; `step_mission()` / bounded executor resumes only unfinished actions on restart.
  - Submitting an Assisted focus creates an `assisted_assignments` record (`origin`, `prompt`, `scope`, `expires_at`, `parent_mission_id`, `parent_generation`) that temporarily prioritizes the scoped investigation while keeping mandatory held-position risk review active. Completion, cancellation, or expiry restores `autonomous` once iff `mission_controls` still matches the active parent generation (a newer `pause`, `stop`, or objective revision wins even across restarts).
  - Natural-language leads persist in `human_leads` with `trust_level = 'unverified_lead'`, query dated eligible evidence and `DatedExposureGraph` supplier paths, and return structured `confirmed | contradicted | unknown` answers without writing `evidence_documents` or `decisions`. Explanation-only queries read saved checkpoints with zero state mutation.
- **Alternatives considered**: Modelling `unarmed` or `paused` as additional interaction modes was rejected per `docs/product-architecture.md` (exactly two modes: `Autonomous` and `Assisted`; `unarmed`/`paused`/`cancelled` are lifecycle states).

### 4. Interrupted-Day Recovery, Single-Scope HTTP Benchmark & Viewer/Relay Truthfulness (`OPS-002`, `OPS-003`, `UI-001`)
- **Decision**:
  - Implement `day_recovery.py` rehearsing delayed/duplicate releases, outage across `09:00 IST`, bounded retries/quarantine, cursor/backlog/balance reconciliation, and daily summary generation without gateway or Copilot assistance.
  - Update `scale_benchmark.py` (`F7`) to publish and drain all 10,000 events inside one single `ReplayScope` while an asynchronous HTTP client concurrently polls `GET /market/v2/status` against the FastAPI app backed by the same `ResearchPools`, asserting `status_latency_p95_ms < 1000.0`, `lost_accepted_events == 0`, and `duplicate_effects_recorded == 0`.
  - Fix `investor.py` (`F8`) by removing `OPENINGS` and global `CALENDAR` fallback imports—deriving `PriceHistorySeries` strictly from snapshot/history records (`None` when unpriced) and mapping `"PENDING"` outcomes to `"pending_next_open"`. Update `node-red/supervised-flow.json`, `supervised_api.py`, and `tests/investor-flow.test.cjs` (`R5`, `UI-001`) so `GET /market/v2/sources` and intended operator/viewer routes match documented allowlists while viewer tokens remain strictly read-only.

### 5. Pre-Dispatch Reader Budgeting, Strategy Registry & Joint Factor Risk (`AI-001`, `DEC-001`, `RISK-001`)
- **Decision**:
  - Add `plan_reader_budget()` in `llm_reader.py` / `supervised_research.py` (`F9`, `A8`, `G8`) before dispatching specialist calls: reserve capacity for mandatory branches plus 1 critic recheck, batch company prompts per specialist role (or route compact vs. deep tiers within `TokenBudget`) so 20 shortlisted companies fit within the 40-request ceiling, explicitly defer non-mandatory supplemental calls when tight, and fail closed with zero unauthorized model fallback when the gateway is offline.
  - Add immutable `StrategySpec` comparison and leave-one-input-out attribution (`DEC-001`, `G1`–`G3`, `G18`, `N6`, `N7`), proving high-probability negative-net opportunities are declined after costs.
  - Extend `multi_position.py` (`RISK-001`, `G5`, `G15`, `N8`) with cross-sector factor-exposure aggregation via `DatedExposureGraph.factor_sensitivity` so correlated fuel/FX exposure across differently labelled sectors is vetoed independently while mandatory exits remain active.

### 6. Positive Reviewer Identity, Counterfactual Shadow Learning & RL/Bandit Parity (`GOV-002`, `MEM-001`, `LRN-001`, `LRN-002` — Migration `0021`)
- **Decision**:
  - Add `0021_positive_reviewer_governance.sql` and update `trial_store.py` (`F3`, `R8`, `N11`): replace negative worker-role exclusion with positive `CURRENT_USER = 'r2p_review'` (and `SESSION_USER` verification when role separation is installed, rejecting automated workers, unrelated roles, and table/schema owners alike!), enforce `saved_at = clock_timestamp()` via trigger so caller timestamps cannot spoof review time, and verify rollback/revocation immediately removes lesson eligibility in `retrieval.py`.
  - Filter `human_leads` out of verified `retrieval.py` results and apply regime/ageing weights strictly after cutoff/settlement/scope filters (`MEM-001`, `G7`, `G14`). Score counterfactual rejected and declared deferred candidates net of simulated costs once per settled session into deduplicated experiment drafts (`LRN-001`, `G6`, `G9`, `G10`).
  - Fix `gym_paper_env.py` and `contextual_bandit.py` (`F4`–`F6`, `R9`, `G11`): stride episode calendar windows by `>= ceil(num_sessions * 7 / 5) + 7` days with distinct per-split price/shock parameters and assert pairwise disjoint session dates and non-identical trajectories; execute mandatory due exits strictly prior to partial/buy checks and block all buy actions (`mask[1:4] = False` and step veto) whenever any held position has `mark is None`; and bind `BanditSessionInput.next_open_marks` directly from session `t+1` `open_quotes` at `09:16 IST` so next mark and next opening agree identically.

### 7. Two-Way Obsidian Secondary Brain (`MEM-001`, `HUM-001`, `RES-001` — `obsidian_bridge.py`)
- **Decision**: Bridge `vault_index.py` and `research_v1` via `obsidian_bridge.py` using two strictly separated subdirectories under an explicit vault root:
  1. `vault/human-notes/` (read-only to the agent): Markdown notes authored by the human in Obsidian are indexed via `read_vault_markdown()` into `research_v1.human_leads` (`origin = 'obsidian_vault'`, `trust_level = 'unverified_lead'`) with SHA-256 revision provenance; source files are never modified, deleted, or symlink-traversed, and are excluded from primary exchange-filing facts.
  2. `vault/agent-knowledge/` (`companies/`, `events/`, `lessons/`, `daily-briefs/`): Verified `AdvisoryAssessment` findings, human-lead answers, and `r2p_review`-approved lessons deterministically render atomic `.md` files with YAML frontmatter (`data_class`, `source_id`, `cutoff_ist`, `assessment_id`, `policy_status`) and `[[WikiLinks]]` so the owner can inspect the evolving Second Brain directly in Obsidian on Windows while PostgreSQL + `pgvector` enforces strict point-in-time retrieval underneath.

### 8. Runtime boundaries and ownership

```text
Operator UI -> authenticated FastAPI controls -> mission state in PostgreSQL
Node-RED -> allowlisted triggers -> bounded Python worker (no timers by default)
Broker / disclosure adapters -> revision store -> receipts -> journal -> work queue
Worker -> dated retrieval -> frozen evidence -> specialist and critic requests
                                           -> runtime OmniRoute -> approved upstream
Validated findings -> advisory -> viewer API / permitted Obsidian export
Separately authorized paper decision -> independent risk -> simulator -> ledger
Settled outcomes -> evaluation -> MLflow / review queue, never automatic promotion
```

The worker owns orchestration and recovery, not the editor or the language model.
Reuse the worker image for separate service roles with distinct permissions. The
browser never receives a broker or model credential. PostgreSQL owns mutable
state; Parquet retains authorized observations; pgvector is a derived search
index. Markdown is not a second transaction log. Prometheus and Grafana observe
aggregate health, not document contents. Neither monitoring nor MLflow controls
execution. Keep the tracking outbox retryable independently of simulator commits.

Copilot is development-only. Do not mount editor sessions, developer home
directories or assistant credentials. A dedicated runtime OmniRoute endpoint
is separate from the optional developer gateway even if the same reviewed
image can be reused. Do not repurpose its existing container, state or secrets.
Local calculations, risk controls and read-only retrieval require no hosted AI.

### 9. OmniRoute-only model access (`AI-001`, `HUM-001`)

The current reader accepts several route classes and embeddings have their own
base URL. A route label alone therefore cannot enforce the target. Introduce
one runtime policy for both clients. Pin the approved gateway origin and API
paths, prohibit redirects and alternate destinations, and keep the runtime
credential in a scoped secret mount. Upstream credentials stay at the gateway.
Require an approved route-to-provider/model mapping; VIO is the first candidate.
Unknown routes, absent entitlement or hidden fallback leave verification blocked.
Existing historical audit labels remain readable; do not rewrite past receipts.

1. Before dispatch, check the intersection of grants for all excerpts, destination
   and purpose. Do not transmit human notes or unrestricted vault contents.
2. Reserve calls, input/output tokens and deadline for five specialist roles,
   deep critique and one possible recheck. Record reservations durably before
   sending. On ambiguous delivery, reconcile the attempt before retrying.
3. The fast tier extracts structured claims from the frozen packet. The deep
   tier checks disagreement and supports Assisted explanations. Neither grants
   authority. Python independently verifies subject, quote, revision, direction,
   units and cutoff. Unresolved mandatory objections block the finding.
4. Distinguish configured, reachable, authenticated, successful inference and
   verified output. Bind each attempt to its work ID, snapshot, tier, route,
   resolved provider/model if attested, prompt version, latency and token counts.
   Report unknown usage or identity explicitly. Never log secrets or raw prompts.
5. Optional hosted embeddings require separate permission through the same
   gateway. Pin vector version and dimensions; never mix synthetic and real
   vectors. If unavailable, label permitted text-only search as such.

### 10. Broker-neutral collection (`DAT-001` to `DAT-003`)

Use `HistoricalCandleCollector` for broker-specific request windows and parsing,
not for login, scheduling or decisions. The source tree has an injected transport
contract, not a verified Angel session. The complete `ingest-market bars` path
still requires Upstox instruments, corporate actions and openings. Do not route
an Angel request there or infer those missing capabilities from candle support.

| Boundary | Angel One first | Upstox alternative |
| --- | --- | --- |
| Historical cash equity | SmartAPI fixed historical candle POST only | Analytics V3 historical GET only |
| Identity | Dated exchange + symbol token mapped to ISIN | Dated exchange segment + ISIN key |
| Limits | Verify entitlement and time ranges independently; 30-day cap is local | Retain interval-specific windows and throttling |
| Provenance | Separate grant, batch, cursor, clock and evidence digest | Never borrow Angel grants, tokens or cache entries |

Use provider-specific mounted credentials and bounded transports outside the
model gateway. Validate the source binding before credentials or network I/O.
Normalize timestamps to UTC with an IST session calendar. Check units, corporate
actions, symbol changes, opening basis, adjusted versus raw prices and gaps.
The bar timestamp is not its publication time. A historical candle does not
prove executable volume or a fill. An explicit switch always starts a separate
batch. Compare overlapping observations on the same basis; unresolved differences
stay quarantined. Do not join histories merely because symbols match.

### 11. Failure handling and acceptance

| Failure | Continue | Block or recover |
| --- | --- | --- |
| Gateway unavailable or VIO denied | Collection, saved reads, controls, mandatory risk review | Defer required AI work within its original deadline; no direct, developer or mock fallback |
| Stale prices, lost internet or expired access | Authorized local non-price research, visible gap status | No fresh-data claim or new exposure; reconcile from last committed cursor before reuse |
| Crash after revision write | Inspect original checksum and durable receipts | Recover orphaned files, retry unfinished handoffs once per identity, never backdate a missed cutoff |
| PostgreSQL unavailable | Explicit service-unavailable response | No new publication, ledger effect or alternate mutable store |
| Obsidian or tracker unavailable | Keep committed evidence and pending references | Retry derived output without repeating analysis or fills |

**Offline acceptance:** run a packaged worker from a shell without source
mounts, VS Code, Copilot or a development gateway. Use fictional inputs,
disposable stores and trapped external networking. Verify failure paths,
duplicate deliveries, cold restart and exact results. Label simulated model
output explicitly. Keep the existing fictional replay mock-only.

**Separately permitted acceptance, not enabled here:** first verify collection
with AI unavailable. Save a permitted filing's receipt, revision, digest and
times in a dedicated dry-run store. Then verify runtime OmniRoute using a
non-sensitive probe and confirmed upstream identity. Only with external-use
rights, send the same frozen filing to both tiers. Independently check the
figures and citation against the original; compare saved answers after restart.
Verify the dashboard and permitted linked Markdown export against the same
assessment ID. Record the broker candle exercise separately; a filing does
not require a broker. No production store, timer or order access.

**Skill evaluation:** predeclare a held-out set, expected claims, acceptable
error limits and a baseline. Measure numeric/unit errors, unsupported claims,
contradictions and justified abstentions. One verified answer proves integration
only. M6 separately compares forecasts recorded before outcomes, after-cost
virtual returns, drawdown and missed trades against cash and a dated benchmark.

## Risks / Trade-offs

- **[Schema trigger complexity in `0018` and `0021`]** → Keep `0001`–`0017` untouched, test double-application, checksum drift rejection, positive/negative role matrix (`postgres`/owner, `r2p_checkpoint`, `r2p_trial`, `r2p_reader`, `r2p_review`), and legacy replay receipt preservation in `tests/test_research_migrations.py`.
- **[Connection-pool contention during 10,000-event HTTP benchmark (`OPS-003`)]** → Route status reads through dedicated `r2p_reader` pool slots (`ResearchPools`) and short read-only transactions so queue writers never starve HTTP `/market/v2/status` (`p95 < 1s`).
- **[Batching specialist prompts changes prompt shape (`AI-001`)]** → Preserve exact per-claim citation and verbatim `evidence_quote` validation in `supervised_research.py` whether claims arrive one-company-per-call or batched-by-role.

## Migration Plan

1. Preserve applied migrations. Use `migrate_research_database` in order: 0018 research scopes, 0019 acquisition, 0020 missions and leads, 0021 reviewer governance. Task 1.4 depends on 3.1 for lead storage and 6.1 for trusted lesson export. Update grants and access probes with each migration.
2. Verify on disposable socket-only PostgreSQL clusters (`r2p-migration-test`) and build a new offline `worker-reuse` candidate image verified with `scripts/check-packaged-worker.py` (`--network none`, zero host source mounts).
3. Keep `lab-r2p-vio-live` untouched. Stop candidate admission, retain receipts and restore a compatible verified image/store pair in isolation. Do not edit migration history or delete volumes.
