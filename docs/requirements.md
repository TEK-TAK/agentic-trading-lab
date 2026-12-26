# Product requirements and finding register

Use with the [architecture contract](product-architecture.md) and
[release gates](release-gates.md). M0 governs delivery; M1-M7 are product
milestones. M8 is a separate future decision. The table is a backlog, not
permission to operate. Stable IDs survive renames and branch changes.

## Baseline

Local checkpoint `b583ac9928281f25029583a6486e349aa76bef1f` on
`dev/offline-market-decision`, 2026-12-20. This preserves the previously
uncommitted lab, not a certified release. The [connected change](../openspec/changes/connect-event-research/tasks.md)
and [adaptive change](../openspec/changes/adaptive-market-intelligence/tasks.md)
describe offline exercises. The [historical pilot](../openspec/changes/live-ingestion-and-llm-reader/tasks.md)
and [tool stack](../openspec/changes/full-local-tool-stack/tasks.md) have open
checks. Earlier D0/D1 labels are not the milestones below.

**States:** `proposed` = missing product behavior; `partial` = a reusable
component exists; `offline` = bounded fictional evidence only; `blocked` =
unresolved integrity, access or operational gate; `future` = no implementation
authorization. None means deployed. Record a release evidence reference,
scope and limitations before changing these claims. A test file is a starting
point, not a pass receipt.

**Engineering-only evidence:** Offline checks in this register do not establish
provider rights, live-market access, hosted-model identity, deployment,
unattended operation, broker order capability, or real-capital readiness.
Report source, packaged, deployed, and operational results separately. The
10,000-event latency probe uses the live FastAPI route through an in-process
ASGI HTTP transport; it is not a TCP listener or Windows UI responsiveness test.

## Traceability matrix

Each row has one primary milestone. The last column is the required observable
result, not a statement that the linked implementation already passes it.

| ID | Milestone | State | Existing anchor | Acceptance scenario |
| --- | --- | --- | --- | --- |
| GOV-001 | M0 | offline | [Traceability checker](../scripts/check-architecture.py) | Reject missing finding IDs, broken evidence links and new tasks with unknown requirements; negative cases are exercised offline. This is not a deployed release gate. |
| OPS-001 | M0 | partial | [Worker](../Dockerfile) | Install a versioned worker without source mounts, reconcile lock, migrations, sample loading and API routes; old packages fail the check. |
| RES-001 | M1 | offline | [Connected journey](../tests/test_ami_integrated_journey.py) | Oil and a distinct company disclosure each cause one evidence-linked investigation; duplicate delivery has one effect, late corrections preserve the decision. |
| RES-002 | M1 | blocked | [Registration](../src/agentic_trading_lab/research_runs.py) | Research without prices or an existing book can report eligible facts; compare all book metadata and economic tables before and after. |
| DAT-001 | M2 | partial | [Inventory](../src/agentic_trading_lab/readiness.py) | Each of eight groups maps to immutable source identity, access method, cadence, rights, retention, dependencies and explicit unknowns. |
| DAT-002 | M2 | proposed | [Preview](../src/agentic_trading_lab/acquisition.py) | A permitted adapter writes a validated revision, durable receipt and work reference. Replaying after failure neither loses records nor advances the cursor twice. |
| DAT-003 | M2 | partial | [Ingestion](../src/agentic_trading_lab/indian_ingestion.py) | Assembling independent grants preserves each restriction. Reject stale or conflicting data, inaccessible destinations, future and exact-cutoff arrivals. |
| MIS-001 | M3 | proposed | [Run checkpoints](../src/agentic_trading_lab/research_runs.py) | Persist objective, allowed scope, budgets, current work and next action. Restart an unfinished mission with no duplicate effects. |
| MOD-001 | M3 | proposed | [Operator API](../src/agentic_trading_lab/supervised_api.py) | Once explicitly armed in an isolated rehearsal, Autonomous prioritizes new eligible work without a per-event start; unarmed startup performs none. |
| MOD-002 | M3 | proposed | [Controls](../tests/test_event_research.py) | Assisted temporarily changes focus, keeps held-risk review active and restores the parent once. A newer stop wins even after restart. |
| HUM-001 | M3 | proposed | [Operator UI](../src/agentic_trading_lab/supervised_ui.py) | A natural-language lead results in an attributed research question and evidence-backed answer, not a verified fact, approval or trade. |
| OPS-002 | M4 | offline | [Day recovery](../src/agentic_trading_lab/day_recovery.py) | Fictional outage/catch-up and conflict-escalation rehearsals reconcile cursor, backlog, deadlines and virtual balances without Copilot or gateway access; not production recovery evidence. |
| OPS-003 | M4 | offline | [Scale benchmark](../src/agentic_trading_lab/scale_benchmark.py) | One growing 10,000-event / 5,000-security scope accepted and published 10,000 events, lost 0, duplicate effects 0, and recorded 456,355,840-byte peak process RSS. In-process HTTP status p95 was 31.058 ms; no TCP or Windows UI probe. |
| UI-001 | M4 | partial | [Relay](../node-red/supervised-flow.json) | Exercise each supported method through its intended boundary. Viewer cannot mutate; disable unsupported paths and report stale or missing data without invented prices. |
| AI-001 | M5 | blocked | [Reader](../src/agentic_trading_lab/llm_reader.py) | Before dispatch, fit mandatory work and a possible recheck within request, token and time budgets or explicitly defer. No fallback to an unauthorized model. |
| DEC-001 | M5 | partial | [Decision](../src/agentic_trading_lab/market.py) | Compare versioned policies using identical dated evidence. Show a high-probability but negative-net opportunity being declined and attribute changes to specific inputs. |
| RISK-001 | M5 | partial | [Portfolio](../src/agentic_trading_lab/multi_position.py) | Joint issuer, factor, sector, cash, liquidity and drawdown checks can veto new exposure. Mandatory exit review remains independent of the agent. |
| VAL-001 | M6 | blocked | [Pilot criteria](../openspec/specs/market-evidence-snapshots/spec.md) | After approval, reconcile one month plus warm-up for at least one NSE and one BSE listing, benchmark, actions, listing changes, costs and independent references. No unexplained gaps. |
| VAL-002 | M6 | blocked | [Paper evaluation](../openspec/specs/paper-skill-evaluation/spec.md) | A separate authorized forward book records forecasts before outcomes. Reconcile lateness, fill evidence, fees and benchmark; never backfill a missed decision as on time. |
| MEM-001 | M7 | partial | [Retrieval](../src/agentic_trading_lab/retrieval.py) | Newer, unsettled, unapproved or sibling evidence cannot displace eligible dated cases. Separate human leads from validated lessons. |
| GOV-002 | M7 | partial | [Autonomous & human review](../src/agentic_trading_lab/trial_store.py) | Support objective mathematical gate promotion (`n >= 30`, net-of-cost edge, DSR, Brier, MDD cap) plus automatic drift/drawdown rollback alongside `r2p_review` human sign-off; lock capital/risk ceilings to owner. |
| LRN-001 | M7 | offline | [Error analysis](../src/agentic_trading_lab/error_drift.py) | Fictional settled counterfactuals are deduplicated, net of costs, uncertainty-reported and non-activating; this does not establish forward performance. |
| LRN-002 | M7 | offline | [RL harness](../src/agentic_trading_lab/gym_paper_env.py) | Offline tests cover disjoint dates/paths, mandatory exit priority, missing-mark buy blocking and bandit/simulator parity; no live-data or strategy-skill claim. |
| CAP-001 | M8 | partial | [Broker OMS](../src/agentic_trading_lab/broker_oms.py) | Route orders via staged `ExecutionPort` (`forward_paper` -> `shadow_live` -> `live_broker`), enforcing paper-graduation KPIs, isolated execution credentials, SEBI static IP + `< 10 OPS` limiter, GTT/OCO stops, 30s broker reconciliation and emergency flatten kill-switch. |

## Findings and decisions

`F` tracks defects, `R` the realignment audit, `A` missing architecture,
`G` proposed enhancements and `N` autonomous capabilities. Each maps to one
primary acceptance row above. An experiment can be rejected; do not install
all candidate libraries just to close the register.

| Finding | Requirement | Disposition / proof still needed |
| --- | --- | --- |
| F1 | DEC-001 | Corrected offline: dated signed exposure products; [regression](../tests/test_shadow_walk_forward.py). Repeat affected evaluations, not historic receipts. |
| F2 | RES-001 | Oil cases connected and publication rechecked under lock; [tests](../tests/test_event_research.py). General event intake and book isolation remain open. |
| F3 | GOV-002 | Role exclusion is not positive reviewer identity. Protect writes and trusted retrieval; use a new migration if needed. |
| F4 | LRN-002 | Corrected offline: disjoint session dates and economic paths; [RL regression](../tests/test_gym_ppo_challenger.py). No forward-skill evidence. |
| F5 | LRN-002 | Corrected offline: mandatory exits precede partial actions and missing marks block buys; [RL regression](../tests/test_gym_ppo_challenger.py). |
| F6 | LRN-002 | Corrected offline: [bandit regression](../tests/test_contextual_bandit.py) matches next marks with next-session openings at the same instant. |
| F7 | OPS-003 | Corrected offline: one-scope 10k replay returned 10,000 accepted/published, zero losses/duplicate effects, and in-process status p95 31.058 ms; [benchmark regression](../tests/test_scale_benchmark.py). This does not measure TCP or Windows responsiveness. |
| F8 | UI-001 | Redaction and flat updates improved. [Viewer](../src/agentic_trading_lab/investor.py) still uses sample prices and can mislabel pending outcomes. |
| F9 | AI-001 | Twenty companies times five core questions already exceeds the default 40-call reader budget; test actual dispatch. |
| R1 | OPS-001 | Old image contained five migrations versus seventeen at checkpoint. Verify package, mounted-source and deployed identities separately. |
| R2 | OPS-001 | Consolidate overlapping Compose generations; preserve recoverable legacy data and compare before cutover. |
| R3 | MIS-001 | Per-request supervisor lacks a standing mission and durable next action. |
| R4 | DAT-002 | Preview and readiness lack a common collection producer. Join via actual stored revision IDs. |
| R5 | UI-001 | Private API routes are not all reachable through Node-RED; test intended exposure, not blanket forwarding. |
| R6 | MOD-002 | Pause/resume does not implement temporary research focus or restoration. |
| R7 | DEC-001 | Specialist estimates do not alone establish adaptive selection. Compare one change against a fixed policy. |
| R8 | GOV-002 | Close F3 before using reviewed lessons as trusted input. |
| R9 | LRN-002 | Quarantine interpretation of affected RL and bandit comparisons until F4-F6 are retested. |
| R10 | RES-002 | [F2 no-book condition](../openspec/changes/connect-event-research/specs/supervised-paper-research/spec.md) conflicts with metadata registration. Include books and book classes in zero-write tests. |
| A1 | DAT-001 | Source registry: distinguish candidates from enabled adapters. |
| A2 | DAT-002 | Independent acquisition: exercise an adapter without hand-supplying normalized records. |
| A3 | DAT-003 | Multi-source snapshot: intersect per-use rights and pin revisions. |
| A4 | DAT-003 | Quality and reconciliation: distinguish closed sessions, delayed data and corrections. |
| A5 | RES-002 | Price-independent research is a capability, not a third mode. |
| A6 | RES-001 | Event-to-research pipeline: add a non-oil investigation. |
| A7 | MIS-001 | Durable workflow state machine: resume only unfinished work. |
| A8 | AI-001 | AI independence and budgeting: verify gateway-offline behavior. |
| A9 | OPS-002 | Corrected offline: simulated cutoff-spanning outage, catch-up and quarantined-conflict escalation; [recovery regression](../tests/test_day_recovery.py). |
| A10 | UI-001 | One operational view: distinguish source, task and model failures. |
| A11 | LRN-001 | Corrected offline: settled outcomes are processed once with deduplicated, non-activating experiment drafts; [counterfactual regression](../tests/test_error_drift.py). |
| A12 | VAL-002 | Compare historical and forward evidence without mixing books. |
| G1 | DEC-001 | Cross-sectional screening: compare dated universes and exclusions. |
| G2 | DEC-001 | Bull/bear debate: measure incremental value against a single critic. |
| G3 | DEC-001 | Sector-specific fundamentals: validate sector ratios and unavailable fields. |
| G4 | VAL-002 | Intraday simulation realism: compare partial and missed fills against permitted observations. |
| G5 | RISK-001 | India VIX and event windows: test as shadow features before policy changes. |
| G6 | LRN-001 | Counterfactual shadow tracking: evaluate rejected and deferred names net of costs. |
| G7 | MEM-001 | Memory ageing and regime weighting: compare retrieval after eligibility filtering. |
| G8 | AI-001 | Two-tier model routing: compare latency, cost and citation quality. |
| G9 | LRN-001 | Robustness: preregister metrics, purge overlap and account for multiple trials. |
| G10 | LRN-001 | Hypothesis generation: deduplicate drafts and reserve future tests. |
| G11 | LRN-002 | RL redesign: replay against the same simulator and hold-cash baseline. |
| G12 | OPS-002 | Offline coverage includes delayed/duplicate deliveries and cursor catch-up after a simulated outage; it does not exercise a provider or websocket reconnect. |
| G13 | RES-001 | Evidence lineage: trace source through decision, outcome and lesson where applicable. |
| G14 | MEM-001 | Dated dependency graph: exclude late supplier links and avoid cycles. |
| G15 | RISK-001 | Portfolio factor exposure: detect common risk across differently labelled sectors. |
| G16 | RES-001 | Contradiction register: preserve conflicting views and later resolution. |
| G17 | DAT-003 | Data reliability: report delivery delays, coverage and correction rates. |
| G18 | DEC-001 | Model and feature attribution: remove one input at a time on matched dates. |
| G19 | OPS-001 | Reproducible packaging: compare two clean builds with pinned inputs. |
| G20 | GOV-001 | Continuous regression evidence: fail acceptance for skipped required scenarios. |
| N1 | MIS-001 | Mission controller: persist validated objectives. |
| N2 | MIS-001 | Autonomous planning: decompose goals into bounded, inspectable work. |
| N3 | MIS-001 | Persistent state: replay a checkpoint without duplicate effects. |
| N4 | MOD-001 | Exactly Autonomous and Assisted; keep capital and execution permissions independent. |
| N5 | HUM-001 | Human intervention: ask, redirect and explain without bypassing checks. |
| N6 | DEC-001 | Strategy registry: pin immutable candidate versions. |
| N7 | DEC-001 | Strategy selection: include abstention and report net comparisons. |
| N8 | RISK-001 | Portfolio manager: reserve virtual capital under independent limits. |
| N9 | LRN-001 | Learn from actions not taken without treating them as fills. |
| N10 | LRN-001 | Generate research hypotheses from recurring errors or missed human leads. |
| N11 | GOV-002 | Govern improvement through objective mathematical gates (`n >= 30`, net edge, DSR, drawdown cap) or `r2p_review`, with automatic live drift rollback. |
| N12 | LRN-001 | Attribute outcomes to agents and record inconclusive results. |
| N13 | OPS-002 | Corrected offline: daily summary reports fictional activity, backlog, deadlines and reconciled virtual balances; [recovery regression](../tests/test_day_recovery.py). |
| N14 | OPS-002 | Corrected offline: bounded retries and conflict quarantine pause the mission for operator review; [recovery regression](../tests/test_day_recovery.py). No permissions are self-granted. |
| N15 | CAP-001 | Staged live OMS execution governance: require paper graduation KPIs, isolated execution token, SEBI static IP, `< 10 OPS` rate limiter and 30s broker reconciliation. |

## Delivery order

1. M0: check register and packaged parity. **Next named correction: RES-002.**
   Specify how research identity survives without a book before changing
   the existing foreign keys. Do not weaken the no-book assertion.
2. M1 and M2: prove one disclosure-to-research path independent of price
   availability. Develop acquisition and typed evidence consumers against
   one shared contract. Pair duplicate/correction tests with outage recovery.
3. M3 and M4: run the human-lead journey, mission restoration, held-risk
   continuity and a full interrupted day. Prove the actual operator route.
4. M5 and M7 integrity fixes can be tested offline without waiting for M6.
   Resolve F3 before trusted learning, F9 before external reader evaluation,
   and F4-F6 before interpreting comparisons. M6 requires separate approval.
5. M7 claims of improvement require suitable M6 evidence. M8 remains outside
   the current delivery and cannot be started by a model or passing tests.
