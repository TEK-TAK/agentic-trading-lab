# Design

## Context

The [proposal](proposal.md) describes a single journey in the existing lab. This is a design for the next build, **not a description of a deployed system**.

| Starting point | Reuse | Gap this change addresses |
| --- | --- | --- |
| [Market inputs](../../../src/agentic_trading_lab/fictional_market.py) and [scanner](../../../src/agentic_trading_lab/market.py) | Separate screening from final ranking; keep prior dates and exclusions. | The calendar, companies, fees and prices are fixtures. Receipt checks reconstruct that fixture, not a versioned external dataset. |
| [Pre-decision build](../../../src/agentic_trading_lab/pre_decision.py) and [research graph](../../../src/agentic_trading_lab/offline_research.py) | Already tested in isolation: dated sources, simulated roles, objections and coverage before selection. | The roles run in sequence and select citations. They are not independent specialists. The running portfolio still uses the previous build. |
| [Dated search](../../../src/agentic_trading_lab/retrieval.py) and [research reader](../../../src/agentic_trading_lab/research_reader.py) | D1 filters eligible revisions and fuses text and optional synthetic vector ranks. | The portfolio reader uses bundled notes, not D1's passage store. The socket-only research database needs its own compatible evidence schema and grants. |
| [Research memory](../../../src/agentic_trading_lab/research_memory.py) and [portfolio](../../../src/agentic_trading_lab/portfolio.py) | Immutable decisions, earlier cases, single-position cash book, retries. | Current keys use market, scenario and step. They do not isolate two experiments on the same dates. |
| [API](../../../src/agentic_trading_lab/connected_market.py), [review UI](../../../src/agentic_trading_lab/market_app.py) and [monitoring](../../../compose.recall-monitoring.yaml) | Manual Node-RED request, working numerical comparisons, MLflow and Prometheus. | The read-only UI shares a client token, tracking can block a book step, and Grafana targets another project. |

The [market-decision change](../offline-market-decision/specs/market-decision/spec.md) and the [tools preview](../full-local-tool-stack/proposal.md) remain distinct. The plan extends the portfolio path, not D1's supplied-price `/runs` contract, the guide or the gateway handoff.

## Goals / Non-Goals

**Goals:** One PC, one private Compose project, one authoritative virtual book per experiment, one visible timeline. The operator chooses a scope and date. The lab must discover candidates, explain rejected alternatives and trace what it knew before any result. Independent work can run concurrently; cash changes cannot.

**Non-goals:** No parallel portfolio writers, new scheduler, unrestricted vault mount, provider connection, live collection, autonomous promotion, VPS rollout or real-money switch. Real historical input is a future acceptance boundary, not an enabled mode. Test data proves mechanics, not predictive skill. A proposed policy may lose to the baseline.

## Decisions

### 1. Separate development decisions from runtime decisions

**Development only:** OpenSpec defines the proposal, capabilities, design and [workstreams and acceptance tests](tasks.md). Coding agents help implement and verify those contracts. They are not runtime researchers, approvers or trading participants. The diagrams below show **targets**, not a deployment inventory. Colours distinguish responsibilities, not pass/fail status.

#### One-PC service boundaries

```mermaid
flowchart TD
  subgraph LOCAL["Loopback views on one PC"]
    U["Operator / reviewer"] <--> O["Streamlit control · 8504"]
    U <--> V["Streamlit review · 8505"]
    G["Grafana · available local port"]
  end
  subgraph PRIVATE["Private Compose project"]
    O -->|"Operator credential"| N["Manual Node-RED relay"]
    V -->|"Viewer credential"| N
    N --> A["FastAPI /market · authorize each action"]
    A -->|"Start / control by run ID"| W["LangGraph worker"]
    A -->|"Status / committed views"| DB[("PostgreSQL · Unix socket")]
    W <-->|"Scoped evidence, checkpoints and book"| DB
    W --> R["ReaderPort · simulated excerpts only"]
    DB -->|"Pending export after commit"| X["Manual reconciler"]
    X --> F["MLflow · isolated PostgreSQL backend"]
    G -->|"Query"| P["Prometheus"]
    P -->|"Scrape private metrics"| A
  end
  A -->|"Verified export only"| M["Markdown / Obsidian"]
  classDef control fill:#ede9fe,stroke:#6d28d9,color:#2e1065
  classDef state fill:#dcfce7,stroke:#15803d,color:#14532d
  classDef observe fill:#fef3c7,stroke:#b45309,color:#78350f
  class U,O,V,N,A,W control
  class DB,R,M state
  class G,P,X,F observe
```

The port labels identify the existing views, **not** bindings to reuse during acceptance. Use unused loopback ports in a fresh project. Monitoring arrows show requests: Grafana queries Prometheus, which scrapes the API. Metric values travel back in the responses. Neither monitoring nor tracking is in the settlement path.

#### One supervised paper run

```mermaid
flowchart TD
  S["Supervisor: freeze scope, policy and 09:00 IST snapshot"] --> M["Screen listings without selecting a winner"]
  S --> E["Review existing holdings and due exits"]
  M --> L["Freeze dated passages and settled prior cases"]
  L --> C["Company / ownership"]
  L --> D["Sector / peers"]
  L --> G["Macro / events"]
  L --> T["Technical / liquidity"]
  L --> H["Memory / contrary cases"]
  C & D & G & T & H --> J["Validate claims and join in canonical order"]
  J --> F["Strategy analyst: forecast and alternatives"]
  F --> K{"Critic: sufficient evidence?"}
  K -->|"Once within deadline"| Q["Rerun affected specialist on frozen inputs"]
  Q --> J
  K -->|"Unresolved or unavailable"| B["Block new entries only"]
  K -->|"Complete"| R["Fixed ranking, portfolio and risk checks"]
  E & R --> P["Freeze plan, exits, reasons and evidence"]
  B --> P
  P -->|"Later eligible observation"| X["Paper simulator: reconcile fills or no fill"]
  X --> A["Commit book and pending evaluation together"]
  A --> V["Review outcomes and compare isolated trials"]
  V --> Y["Reviewed lessons or questions for a later run"]
  classDef research fill:#dbeafe,stroke:#1d4ed8,color:#1e3a8a
  classDef guard fill:#fee2e2,stroke:#b91c1c,color:#7f1d1d
  classDef record fill:#d1fae5,stroke:#047857,color:#064e3b
  class S,M,C,D,G,T,H,F research
  class E,J,K,Q,B,R guard
  class L,P,X,A,V,Y record
```

Join the holding review with **either** an entry verdict or a blocked verdict. A failed reader does not erase an exit. A storage conflict or failed durable write stops the entire transition. Only a later manual run may retrieve eligible feedback; an evaluation never triggers trading. Bound parallel work inside one worker rather than adding a second orchestrator, Redis or one process per role.

| Responsibility | Concrete output | If missing |
| --- | --- | --- |
| Supervisor, scanner and data quality | Run ID, dated universe, listing/issuer counts, exclusions and existing holdings needing review | Reject invalid scope; no new entry on missing required data |
| Company and ownership | Comparable earnings, cash flow, debt, margins, valuation, management disclosures and dated stakes with sources | Mark unsupported fields unknown; do not infer who traded today |
| Sector and competitors | Peer definition, included and excluded peers, sector and broad-market comparisons | State why incomparable; never use an unrelated sector as a substitute |
| News and economics | Effective announcement dates, RBI/Fed, oil, currency, policy or geopolitical events, and an explicit link to a company's costs or revenue | Separate fact, possible effect and opposing explanation |
| Technical analyst | Lagged returns, momentum, volatility, relative strength and eligible liquidity | No numeric defaults for unknown volume, price or history |
| Memory researcher | Matched cases, failures, skips and approved passages, with age and citations | Zero valid matches is a result; a failed lookup is an error |
| Strategy analyst and critic | Forecast horizon, uncertainty, alternatives including cash, objections, unresolved questions and cited sources | One bounded correction, otherwise no new entry for incomplete mandatory evidence |
| Portfolio and fixed risk controls | Existing position assessment, settled cash, costs, vetoes and proposed quantity | Reject unaffordable or disallowed entries; do not suppress an eligible exit |
| Simulator, performance reviewer and learning function | Reconciled virtual fills, scores, error categories, candidate lessons and experiment comparisons | Preserve missing marks and pending labels; no automatic promotion |

These are runtime responsibilities, not the five development workstreams in [tasks](tasks.md). Keep the three simulated readers as a test harness for handoffs. They do not establish independent AI reasoning.

### 2. Admit data once, then pass the same snapshot to every role

Use the [evidence contract](specs/market-evidence-snapshots/spec.md). A read-only `MarketSnapshotPort` separates the manifest and permission check from payload access. Its only enabled adapter supplies fictional inputs. A historical request cannot fall through to `fictional_market.py`. A future authorized file or read-only data adapter must supply the same records without inventing facts. No account, order or provider interface is required.

Declare the required coverage of market conditions (bars, delivery, benchmarks, bands, surveillance), disclosures (financials, ownership and pledges), participation (aggregate flows and reported deals) and macro releases (policy, inflation, FX, commodities and yields). Market-wide flows are not issuer-level trades. Use raw observations for fills, comparable adjusted series for indicators and dated actions for holdings. Do not pass an observation date off as a release time.

| Record | Identity and minimum information |
| --- | --- |
| Batch | Source, data class, permitted purposes and expiry, retention/backup scope, retrieval time, content hash, schema and calendar versions, covered universe and exceptions |
| Instrument / listing | Effective issuer, share class, ISIN or stable equivalent, exchange, series, source key, symbols and validity intervals, membership, suspension, corporate actions |
| Observation | Listing, interval, event time, revision, raw INR open/high/low/close and volume where applicable, official-open definition, split/dividend treatment, published, received and available times |
| Passage / case | Source document, revision, passage or outcome ID, issuer or GLOBAL, horizon, access purpose, status, content hash, availability and settlement time |
| Research packet | Run and snapshot IDs, role, subject, status, evidence IDs, observations with units, hypotheses, opposing evidence, unknowns, attempt and version |

Keep timestamps in UTC with original zone metadata; construct the cutoff in `Asia/Kolkata`. Use strict `< cutoff` for decision evidence. Distinguish observed, effective and publication dates. For a historical import retain the actual import timestamp separately from the documented historical vintage plus declared delay. Never use today's download as proof of earlier availability. Unknown vintage means excluded. An event announced today but taking effect later is not a realized change today.

Reject duplicate bar keys, negative volume, nonpositive prices, impossible OHLC ranges, unexplained gaps and ambiguous revisions. Never adjust a split or dividend twice. Dated membership must include relevant later delistings. Without it, display **fixed sample**, not "all India". The first future licensed slice is a data-quality check, not enough to assess a strategy. Retain the original fixture adapter and unchanged portable receipts as regression controls.

### 3. Make the secondary brain a retrieval service, not another decision maker

Keep authoritative records in PostgreSQL. Use the existing [dated retrieval rules](../../specs/dated-retrieval/spec.md) and [frozen recall](../../../src/agentic_trading_lab/research_memory.py) as the constraints for approved passages and prior cases. Index topics by companies, sectors, global events, decisions, outcomes, misses, lessons, experiments and open questions. An exported Markdown note, personal vault or draft lesson is not a trusted historical source. Obsidian is an optional viewer, not a runtime dependency.

Adapt the existing `search_evidence` query to use a restricted research-side reader, not the operational D1 database. Apply permission, batch, time, revision, issuer (or separately requested GLOBAL scope) and horizon constraints **before** limiting or ranking. Scope prior observations by experiment/book, decision context and settlement. Freeze passages, spans, hashes, versions and contrary cases before dispatch. The memory branch compares this shared context; it does not introduce a second, later search. No current vault search or undated fallback.

Compare text-only results with the existing pgvector reciprocal-rank fusion on labelled fixtures. Its three-dimensional synthetic vectors test plumbing, not semantic understanding. Record the retrieval mode and ranks. `ReaderPort` gives any excerpt-reading role only its scoped material and returns typed claims, citations, uncertainty and unknowns. The default in-process mock has no database or execution authority. A future direct reader or one router would implement the same boundary, not direct the graph. No gateway, hosted tracing or external inference is enabled.

Freeze required and optional inputs in a versioned policy before each run. The original scenario needs a market note, an eligible filing and a numerical estimate per candidate, citations and objections. Add specialist requirements per declared question; optional unknowns cannot be presented as facts. Canonically sort by subject, role and source revision, not completion time. Validate each branch against its input/output contract. Require each material claim to resolve to eligible evidence; current citation-set equality alone cannot establish truth. Permit **one** targeted recheck before a fixed deadline, only inside the snapshot. A reader outage blocks mandatory new-entry research. Store conflicts abort the checkpoint rather than producing a false skip.

### 4. Separate supervision, accounting and recovery

Extend the private `/market` portfolio path with versioned requests. A run binds experiment, book, session, market, horizon, source batch, cutoff, graph/model/policy versions and a canonical input digest. Add an immutable packet ID covering the evidence, prior cases and objections, distinct from the existing portable decision ID. A changed input under a known run ID is a conflict. A new trial gets a different book and memory scope. No implied reuse of funds or prior outcomes across trials.

Persist the request and return its run ID and status before waiting for research. The current UI has a 20-second timeout; do not extend that timeout to cover the graph. The worker claims manually requested work by durable generation. Short status reads do not start or resume work. If interrupted, an authorized resume reclaims only incomplete work under a new generation. No periodic trigger is needed.

Use PostgreSQL checkpoints for `requested → screened → researching → challenged → planned or blocked → observed → evaluated`, with separate control and tracking states. Persist completed branches, attempt budget, deadline and input digest. Check pause/cancel before dispatch and join, and atomically compare the current control generation again with each book commit. Acknowledge a pause at a safe boundary; reject stale replies even after resume. Cancellation cannot spend, undo a prior fill or prevent a later exit review.

Keep [portfolio continuity](../../../src/agentic_trading_lab/portfolio.py) as the single book writer path. The simulator alone determines fills. Serialize each book; use unique experiment/book/session/step keys and economic fill identities. Freeze the plan and packet together before any opening. Recheck affordability and liquidity at execution, preserve remaining shares and fees on partial fills, and reconcile settled cash, unsettled cash and marked equity. The separate `/runs` exercise is not a second balance to add. Keep all applied migrations intact.

**Portfolio policies:** Keep the existing single-position, exit-first, pre-funded replacement policy and fixture fees unchanged. Only a new book may opt into the multi-position policy. Track holdings by security and venue, consolidate exposure by issuer and sector, review hold/reduce/exit instructions even for excluded names, then reserve settled cash including costs in stable ranking order. Never commit the same rupee twice. Recheck quantity, liquidity, price limits and available funds at the simulated open. A failed exit cannot fund an addition. Freeze new exposure at a declared loss or drawdown limit or when material risk cannot be valued. Retain valid risk-reducing exits.

Version the cost table by effective period, venue, side and product. Reconcile brokerage, transaction charges, STT, SEBI charges, stamp duty, GST, applicable depository charges and rounding at their declared charge units. Separate volume-sensitive slippage from fees. Use fictional schedules only; missing mandatory terms block an affected entry rather than defaulting to zero. Track partial executions and assessments by stable identity so retries never charge twice.

**Tracking failure:** remove the connected stack's startup dependency on healthy MLflow for the new path. Atomically append a unique `pending_exports` record with the applicable book step and immutable review inputs. Claim and reconcile it manually after commit, with no tracking I/O under a book lock. Match experiment, book, decision and review digest, then verify parameters and metrics before confirming. Flag ambiguous results rather than submitting another trial. Keep legacy confirmed rows and standalone API error semantics. A tracker outage or restart cannot replay the simulator.

### 5. Measure three different kinds of skill

Follow the [evaluation contract](specs/paper-skill-evaluation/spec.md) and the [research rationale](../../../docs/market-data-and-paper-trading.md#pre-decision-rule). Record a hypothesis and thresholds **before** inspecting results. Compare the existing rule, research-assisted candidate, cash and declared holding benchmark. Use separate paper books, equal starting balances, dated fees and identical eligible periods. Compare one changed input family at a time before combining changes.

| Question | Measure | Do not infer |
| --- | --- | --- |
| Did research find the right facts? | Relevant passages in the first five results, citation accuracy, unknowns, unsupported claims, zero permission/time violations | More citations mean better returns |
| Did forecasts improve? | Next eligible open higher than today's open; paired Brier error, calibration and coverage including skips | Missing or incomparable prices are losses |
| Did the portfolio improve? | Reconciled equity net of costs, drawdown, turnover, exposure, unpriced positions, missed fills and cost stress | The sum of isolated window profits is book profit |

Walk forward through train/tune/test folds, keep each date together, purge overlapping labels and fit scaling and model parameters on training data only. Persist the training cutoff, features and fitted version; do not refit during inspection. Lock a final untouched period. Predeclare sample sufficiency, uncertainty method (paired blocks of sessions), risk limits and cost stresses. Attribute forecast errors separately from selection, sizing, unfilled intents, fees, slippage and changes in marked holdings. Report all trials and reasons for rejection. Show duration, retries, missing inputs and failure rates separately. Fictional runs have an engineering-only verdict. Insufficient evidence stays inconclusive. Only explicit human review may approve a reversible version for later paper use. Reinforcement learning remains a later sandbox candidate, not a prerequisite or live control.

### 6. Expose one workflow on the existing PC

- **Authority:** Give each Streamlit service only its own ephemeral credential via a separate read-only mount. Node-RED forwards the caller's authority without elevation or a credential file. FastAPI checks each action, including legacy mutations. Viewers can inspect permitted committed projections, not trigger work or export retries. Reject missing or stale credentials.
- **Database:** Use ordered, checksum-verified, additive research migrations for passages, trial keys, run controls, checkpoints and pending exports. Preserve old keys and receipts in their original tables. Use bounded `psycopg_pool` pools per database privilege at worker startup/shutdown, with short acquisition deadlines and reserved capacity for controls and book commits. Do not share connections across parallel transactions or hold one while awaiting readers. Measure contention and memory before setting pool sizes. Keep peer-authenticated Unix sockets; verify restricted identities and a separate MLflow-owned PostgreSQL schema in the isolated project, not D1's roles, credentials or tables.
- **Packaging:** Declare Pydantic and pooling where the worker imports them, regenerate the hashed lock and verify worker imports. Do not force the standalone scanner to install the research stack. Do not assume that an installed package proves recovery or connectivity.
- **Visibility:** Show stage, last complete cutoff, blocked entries, unresolved holdings and tracking backlog. Keep service secrets, raw source text and per-run identifiers out of telemetry. Verify the same project's private Prometheus and authenticated Grafana against aggregate queries. Use `127.0.0.1:3001` only if available and approved; never displace another listener. A green health indicator is not proof of a completed investigation.

## Risks / Trade-offs

- **Historical bias or mistaken coverage** → retain the universe as of each date, reject uncertain vintage, report missingness and keep fictional and historical results separate.
- **Parallel work mixes evidence** → isolate by snapshot and issuer, join deterministically, bound retries and reject late or duplicate responses.
- **Model confidence masks missing data** → keep the original deterministic cost and risk checks; e.g. INR 18 gross less INR 24 costs is a skip regardless of confidence.
- **Recovery duplicates side effects** → unique event and export identities, atomic book transitions, explicit pending state and crash tests.
- **Tool complexity and cost** → one local worker with bounded tasks, no hosted tracing, provider, new model subscription or automatic fallback. Benchmark before adding another runtime.

## Migration Plan

1. Preserve prior fixture outputs and record the exact source snapshot, including uncommitted changes. Keep the new path opt-in on fresh books only; no historical relabelling or mid-book upgrade.
2. Use additive, versioned research schema changes in a fresh, owner-approved isolated project with private roles, unused bindings and separate volumes. Keep the running deployment, D1 and earlier research schemas untouched. Never assume the existing `(market, portfolio, step)` key is sufficient for multiple experiments.
3. Run the [supervised workflow scenarios](specs/supervised-paper-research/spec.md) through the actual private services. Check WSL before Windows, verify matching tracking and monitoring records, interrupt and retry, and restore to a separate fictional target. Stop temporary services; retain evidence and volumes.
4. Roll back by disabling the candidate path and selecting the previous approved application version for its compatible books. Preserve all receipts. Even after J01-J08, deployment and retirement of earlier demos require separate owner decisions. Gateway preview task 5.1, non-fictional data admission, forward paper operation and real-account assessment are outside this change.
