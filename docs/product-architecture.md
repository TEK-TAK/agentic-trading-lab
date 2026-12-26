# Product and architecture contract

**Mission.** Give one operator a self-hosted Indian equity research agent that
can follow a standing objective, explain its decisions in plain language and
improve through measured experiments. The operator supplies goals and leads,
not daily data transfers, code or model choices.

**Vision.** After a week away, the operator can reconstruct what was observed,
missed, investigated, decided, simulated, learned and left unresolved. Every
claim traces to evidence available at the time. The agent can abstain.
Success is not a promise of returns.

**Authority.** The diagrams below describe the optional paper stack in
this checkout, not proof of deployment. The rest of this contract describes
the target direction. [Requirements](requirements.md) own acceptance criteria; [release
gates](release-gates.md) own verification. Existing [OpenSpec capabilities](../openspec/specs/)
remain the baseline for shipped behavior. Changes to them need reviewed
deltas. A contradiction is a recorded gap, not permission to weaken a test.

## Project Brain architecture

Read the central path from the owner to the paper simulator. The side paths
show where market evidence enters, how the AI reviews it and how settled
results influence future position sizes. Arrows here show information flow;
the next diagram shows the network connections that carry it.

```mermaid
flowchart TD
    USER["Owner"] --> UI
    subgraph APP["Application services"]
        UI["Trading dashboard"] --> NR["Node-RED relay and scheduler"]
        NR -->|Commands and scheduled checks| API["Project Brain API"]
    end
    subgraph INT["Intelligence inside the Python API"]
        SCAN["Market scanner"] --> TECH["Price, volume and volatility"]
        SCAN --> FUND["Focused fundamentals, news and flows"]
        TECH --> ML["LightGBM or rule-based estimate"]
        ML --> RANK["Rank opportunities after costs"]
        RL["LinUCB position sizing"] -->|Allocation| RANK
        RANK --> CRITIC["Bull, Bear and Critic review"]
        CRITIC -->|Proposed entry| RISK["Portfolio and risk checks"]
        SCAN -->|Stop or target exit| RISK
        RISK -->|Allowed orders| OMS["Virtual order simulator"]
        OMS -->|Closed and settled outcomes| RL
    end
    API --> SCAN
    UP["Upstox read-only data"] -->|Quotes and candles| SCAN
    UP -->|Company and market evidence| FUND
    FUND --> DB[("PostgreSQL + pgvector")]
    DB -->|Dated evidence and lessons| CRITIC
    CRITIC <-->|AI review| OMNI["OmniRoute"]
    OMNI <--> VIO["VIO AI"]
    OMS -->|Paper fills and entry context| DB
    DB -->|Replay on restart| RL
```

The scanner narrows the market before detailed research. A candidate can be
skipped at ranking, vetoed during review or blocked by risk checks. None of
those outcomes is a fill. Protective exits can reach the risk engine without
waiting for an AI entry recommendation.

## 1. Technical workflow: how the tools connect

The [default setup](../README.md#quick-start-supported-default-path-offline)
is offline. The separate [virtual trading stack](../compose.virtual-trading.yaml)
uses **four long-running application containers and one shared AI gateway**.
The diagram shows request direction; results return along the same paths.
Ports inside the boxes are Docker service ports, not browser addresses.

```mermaid
flowchart LR
    User["Operator browser"] --> UI
    subgraph Lab["Trading application"]
        UI["Dashboard :8510"] -->|HTTP| NR["Node-RED :1880"]
        NR -->|Mission pulses and API requests| API["Project Brain :8000"]
        API -->|Unix socket| DB[("PostgreSQL 17 + pgvector")]
        Init["db-bootstrap: runs once"] -->|Schema setup| DB
    end
    API -->|Private Docker network| Gateway["OmniRoute :20128"]
    Gateway -->|Model requests| VIO["VIO AI"]
    API -->|Unix socket on WSL| Relay["Host HTTPS relay"]
    Relay -->|Read-only requests| Market["Upstox"]
```

| Component | Operator access | Responsibility |
| --- | --- | --- |
| [Dashboard](../src/agentic_trading_lab/virtual_dashboard.py) | [localhost:18510](http://127.0.0.1:18510) | Shows holdings, orders, charts, research and skipped trades. Forwards reads and operator commands through Node-RED. |
| [Node-RED](../node-red/autonomous-trading-flow.json) | [localhost:18880](http://127.0.0.1:18880) | Relays allowed requests and schedules mission checks. It does not choose stocks or own balances. |
| [Project Brain](../src/agentic_trading_lab/virtual_market_runtime.py) | [Health](http://127.0.0.1:18800/health) / [readiness](http://127.0.0.1:18800/ready) | Python, FastAPI and Uvicorn host the scanner, research, decision, risk, simulation and learning code in one service. |
| [PostgreSQL and pgvector](../src/agentic_trading_lab/research_migrations/) | Shared socket, no published database port | Stores mission controls, dated evidence, embeddings, analysis, paper fills and lessons. |
| [OmniRoute](http://127.0.0.1:20128) | Shared gateway on port 20128 | Routes configured AI requests to `vio/Default`. The model can review a proposal, not write orders. |
| [WSL relay](../scripts/corporate-upstox-relay.py) | Host process, not a container | In the Windows relay configuration, forwards approved read-only requests through Windows HTTPS. |

**What the container count excludes.** `db-bootstrap` should exit successfully
after setup. Across all profiles Compose defines ten services. The optional
`standalone-gateway` replaces the shared gateway; it is not a second required
model. MLflow (`tracking`), Prometheus and Grafana (`monitoring`), and the
separate `execution-oms` (`execution`) are not part of the default paper path.
The paper simulator runs inside the API, with real orders disabled.

**How to check the installation.** `/health` checks whether the API responds.
`/ready` can return HTTP 503 even with green containers: feed readiness needs
a successful read within 90 seconds and no outstanding feed error. Check
`last_successful_feed_at`, `last_feed_error_code` and the latest persisted
decision separately. Neither a heartbeat nor a scanner tick proves a trade.
See the [deployment runbook](../DEPLOYMENT.md) before changing services.

## 2. Application workflow: how a paper trading day works

The operator arms a mission, not an individual trade. Node-RED reads the
mission state and sends `refresh_session` with the current control generation
only when armed. Python checks the time and mission state to choose the phase.
Its background scanner can also start analysis; the Node-RED canvas is not a
complete trace of the decision process.

```mermaid
flowchart TD
    A["1. Restore mission and paper book"] --> B{"Armed and in an eligible session?"}
    B -->|No| Idle["Standby: no new entries"]
    B -->|Yes| C["2. Scan quotes and check existing holdings"]
    C -->|Protective exit| Risk
    C --> D["3. Shortlist and retrieve dated evidence"]
    D --> E["4. Estimate move, costs, size and holding period"]
    E --> F{"Research and critic decision"}
    F -->|Hold| Monitor["Keep monitoring the position"]
    F -->|Skip| Shadow["Record reason and track hypothetical outcome"]
    F -->|Buy or exit| Risk{"5. Revalidate against current portfolio"}
    Risk -->|Blocked| Block["Record rejection without a fill"]
    Risk -->|Allowed| Sim["6. Simulate execution against quote depth"]
    Sim --> Book["Record orders, fills, fees and pending cash"]
    Book -->|Closed and settled| Learn["7. Credit the original sizing decision"]
    Shadow --> Lessons["Review missed opportunities separately"]
```

### Daily schedule (IST)

| When | What happens | What it does not imply |
| --- | --- | --- |
| Startup or restart | Restore the saved mission, holdings, cash and attributable learning history from PostgreSQL. | Starting containers does not arm a new mission. |
| 08:15 | Roll eligible T+1 sale proceeds into available cash and apply settled rewards. | This is not a pre-market company briefing. |
| 09:15 to before 15:15 | Screen candidates, review holdings and consider paper entries. | Not every listed company gets a full AI review. |
| 15:15 to market close | Review intraday positions for forced exits. Multi-day holdings retain their own exit rules. | A scheduled exit is not a guaranteed fill. |
| 16:15 | Refresh skipped-trade statistics and record the post-market phase. | Not proof of full portfolio reconciliation. |
| 20:00 | Retry eligible rewards and record the nightly learning phase. | Not proof of strategy comparison, promotion or improved returns. |

The weekday cron expression `*/15 9-15 * * 1-5` also fires outside the entry
window and overlaps the dedicated 15:15 pulse. The [market clock](../src/agentic_trading_lab/autonomous_workflows.py)
selects the phase, including weekend and configured holiday standby. The
background loop waits 2.5 seconds between passes and can request a deeper
cycle after 42 seconds if eligible and idle. These are not latency guarantees.

### How a stock becomes a decision

1. **Discover.** The [scanner](../src/agentic_trading_lab/open_world_scanner.py)
   checks holdings and the selected chart, then rotates through batches of
   180 instruments. The focus list combines holdings, the chart, 12 top
   movers and eight turnover leaders, deduplicated and capped at 20.
2. **Research.** The [Secondary Brain](../src/agentic_trading_lab/live_secondary_brain.py)
   collects available ratios, ownership, news and institutional flows for
   focused research. PostgreSQL text and vector searches retrieve dated
   evidence and lessons. Market-wide flows are not company-specific facts.
3. **Decide.** Price, volume, momentum and volatility inform the LightGBM
   estimate or a rule-based fallback. LinUCB selects a position size, not
   the stock. The workflow ranks candidates by estimated net profit times
   win probability. When configured, AI reviews arguments for and against
   entry. These are reasoning roles, not independent analyst services.
4. **Protect and simulate.** The [risk engine and paper order simulator](../src/agentic_trading_lab/broker_oms.py)
   process exits before entries, checking current holdings, cash and exposure.
   A pause during analysis removes new buys while retaining protective exits.
   Partial fills, charges and unsettled sale proceeds affect the paper book.
5. **Learn.** The [allocation feedback loop](market-data-and-paper-trading.md#virtual-paper-runtime-allocation-feedback)
   credits a settled result to its original decision. A hypothetical gain on
   a skipped stock never changes cash. Independent strategies evaluated on
   identical evidence, broad company research and a reproducible morning
   briefing remain [roadmap work](../LAB-GUIDE.md#roadmap-to-the-intended-self-improving-investment-agent).

## Two interaction modes

| Mode | Entry and responsibilities | Exit |
| --- | --- | --- |
| Autonomous | Target default for an explicitly armed mission. Monitor approved sources, prioritize events, investigate, check risk, record decisions and evaluate settled outcomes. | A scoped human assignment temporarily changes research priority. |
| Assisted | Interpret a question or new lead. Save its origin, timestamp, scope, expiry and parent mission. Look for independent support and contrary evidence, then report findings and uncertainty. Continue monitoring and held-risk review. | On completion, cancellation or expiry restore the prior mission once, respecting any intervening pause, stop or changed objective. |

Neither is enabled by installing the software. An unarmed, paused, cancelled
or failed mission is a lifecycle state, not a third mode. An explanation-only
question reads a saved result without changing priority. An ambiguous or
conflicting command requires clarification; it must not imply a trade.
On restart, reload the saved mission, assignment and control generation.
Do not let a stale assignment resume a newer or stopped mission.

**Independent dimensions:** fictional vs authorized evidence, historical
replay vs continuous forward observation (`<= decision_ts` / `now_ist`), and staged execution modes (`fictional` -> `forward_paper` -> `shadow_live` -> `live_broker`).
Development and warm-up use virtual INR (`forward_paper` / `shadow_live`).
`live_broker` (`M8` / `CAP-001`) is a separate future owner decision, not an
automatic transition. Paper graduation KPIs, dedicated credentials, SEBI
static-IP registration and `< 10 OPS` checks alone do not authorize it.

## Current versus target

At the [checkpoint](requirements.md#baseline), separate paths exist:
manual ingestion and preview, operator-selected oil investigations, manual
paper-book advancement and offline trials. The oil investigation is not a
general collector. Saving a finding does not dispatch a simulator action.

Target a modular Python application with isolated workers. Arrows below
are required handoffs, not claims that these links are operational.

```text
operator conversation -> authenticated command -> durable mission + temporary focus
                                                       |
approved adapters -> validation -> storage receipt -> journal + bounded queue
                                       |               |
                                 source health         v
dated memory + relationships -----------------> specialist plan -> critic
                                                       |
                                      frozen evidence + estimates
                                                       |
                             approved strategy -> independent risk -> abstain
                                                       |
                                         simulator only -> virtual ledger
                                                       |
               missed opportunities + outcomes -> experiments -> review

read-only views <- scoped receipts, gaps, explanations and performance
```

### Decisions that every change must preserve

1. **One operating authority.** PostgreSQL owns mission state, commands,
   checkpoints, control generations and financial state. Node-RED is the
   single proposed scheduling boundary, not a second store. No timer is
   enabled by this design. VS Code, Copilot and the development gateway
   must not be required to keep an approved workflow running.
2. **No trust by association.** Record source, permitted purpose and
   destination, revision, calendar, publication, receipt and availability.
   Check rights before access and external dispatch. Keep raw data only
   where licensed. A website response, token, human lead or current note
   does not prove eligibility. Preserve individual grants in a combined
   snapshot. Enforce a rolling `<= decision_ts` (`now_ist`) point-in-time clock for live/intraday decisions (`< 09:00 IST` strictly for pre-open batch replays).
3. **Recoverable collection.** Identify deliveries by source, event and
   revision with content digest. Quarantine conflicting variants. Commit
   durable references before advancing a cursor. Reconcile orphaned files
   and missing receipts across Parquet and PostgreSQL after interruption;
   do not assume a distributed transaction. One accepted revision has at
   most one committed effect per scope, window and policy.
4. **One secondary memory, different trust levels.** Store observations,
   leads, hypotheses, frozen decisions, settled outcomes and approved
   lessons separately. Filter scope, time, revision and settlement before
   text/vector ranking. Date graph edges. A correction adds a new
   assessment, never edits a prior plan. Reviewed lessons are still not
   primary evidence. No unrestricted vault or automatic source discovery.
5. **Separate prediction from execution.** Specialists cite evidence; a
   critic challenges claims. Numerical models estimate outcomes and
   uncertainty. Compare approved policies after costs, liquidity and
   downside against cash and a dated benchmark. Independent code enforces
   exposure, settled cash/margin, drawdown, `< 10 OPS` rate limits and stale-input checks. No new risk on
   missing inputs; preserve eligible exit review. Only the deterministic Execution Router (`PaperL2ExecutionAdapter` or `UpstoxV3LiveBrokerOMSAdapter` with 30s reconciliation) writes order and ledger events. Research alone must not create financial state.
6. **Autonomous objective-gated improvement.** Score positive and negative outcomes, rejected
   ideas and a declared deferred sample. Keep hypothetical results separate
   from fills. Compare the same unseen dates, account for multiple trials (`DSR`),
   and record attribution and uncertainty. Challengers that pass objective mathematical promotion criteria (`min_settled_trades >= 30`, net-of-cost edge over Champion, calibrated Brier error, drawdown within cap) may auto-promote into `active_champion_bindings` with automatic drift/drawdown rollback, while capital ceilings, risk limits and `live_broker` credential activation remain owner-locked.

### Reference journey: a human lead

During an approved mission the operator asks about a possible import duty.
Store it as an unverified lead. Check dated public evidence and suppliers;
report confirmed, contradicted or unknown, affected holdings and what changed.
If evidence is missing, report the gap rather than turning the suggestion
into a fact. A late confirmation may affect a later assessment only. Close
the assignment, resume the original objective unless stopped, and evaluate
whether the lead added information after outcomes settle. This journey must
work without giving a chat client ledger or model-promotion authority.

## Component inventory and ownership

Paths are relative to [the Python package](../src/agentic_trading_lab/)
unless linked. These are responsibility boundaries, not a mass file move.

| Area | Keep / reuse | Realign, isolate or retire |
| --- | --- | --- |
| Acquisition | `historical_market`, `indian_ingestion`, `market_records`, `evidence_records`, `market_snapshot` | Refactor `acquisition` and `readiness` around producer receipts. Retain sample adapters as contract tests, not fallback providers. |
| Orchestration | `event_journal`, `event_queue`, `research_pool`, `research_runs` | Separate mission and control state from book registration. Extract coordination, publication and projections from `event_research` as contracts stabilize. |
| Intelligence | `research_context`, `research_worklist`, `specialists`, `supervised_research`, `exposure_graph`, `market_features`, `fundamental_features`, `market_regimes` | Generalize scenario routing. Bound model calls and preserve dissent. No permanent service per specialist. |
| Memory | `retrieval`, `research_memory`, pgvector, DuckDB/Parquet | Keep `vault_index` opt-in and separate from dated research. Audit review provenance. |
| Decisions and accounting | `market`, `portfolio`, `multi_position`, `supervised_book`, `simulator`, [Rust](../rust/atl_core/) | Reuse a single financial policy across environments. Require fee parity. Keep original books reproducible. |
| Evaluation | `walk_forward`, `skill_scores`, `evaluation`, `trial_store`, `tracking_exports`, `error_drift` | Isolate diagnostics, GRU, bandit, Gym and PPO. No promotion from demonstration results. |
| Interfaces | `supervised_api`, `connected_market`, `investor_relay`, [dashboard](../dashboard/), [Node-RED](../node-red/) | Separate operator conversation from viewer reads; split `investor` projection concerns. Keep Streamlit for operator diagnostics. |
| Operations | [Supervised overlay](../compose.supervised.yaml), [monitoring](../monitoring/), MLflow | Consolidate around one tested release. Retire duplicate always-running stacks only after migration and restore evidence. Retain their configurations for regression. |

## Development handoff

Start each change from one [requirement](requirements.md), the current
implementation boundary and a failing or missing acceptance case. One
coordinator owns shared contracts. Parallel work is appropriate for
independent adapters, test fixtures, UI and checks after agreeing the
interface. Do not split edits to a shared transaction across agents. Review
the resulting user journey as a whole. Record deferred work by ID, not in
chat alone. A green component test cannot close a deployment requirement.
