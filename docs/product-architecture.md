# Product and architecture contract

**Mission.** Give one operator a self-hosted Indian equity research agent that
can follow a standing objective, explain its decisions in plain language and
improve through measured experiments. The operator supplies goals and leads,
not daily data transfers, code or model choices.

**Vision.** After a week away, the operator can reconstruct what was observed,
missed, investigated, decided, simulated, learned and left unresolved. Every
claim traces to evidence available at the time. The agent can abstain.
Success is not a promise of returns.

**Authority.** This is the target direction, not a description of a running
service. [Requirements](requirements.md) own acceptance criteria; [release
gates](release-gates.md) own verification. Existing [OpenSpec capabilities](../openspec/specs/)
remain the baseline for shipped behavior. Changes to them need reviewed
deltas. A contradiction is a recorded gap, not permission to weaken a test.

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
replay vs forward observation, and research-only vs paper-simulation
permission. Current development uses fictional inputs and virtual INR only.
Real-capital readiness is a separate future M8 review, not a toggle or an
automatic reward for passing M6. There is no live execution path in this plan.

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
   snapshot. At 09:00 IST only strictly earlier eligible facts count.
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
5. **Separate prediction from action.** Specialists cite evidence; a
   critic challenges claims. Numerical models estimate outcomes and
   uncertainty. Compare approved policies after costs, liquidity and
   downside against cash and a dated benchmark. Independent code enforces
   exposure, settled cash, drawdown and stale-input limits. No new risk on
   missing inputs; preserve eligible exit review. Only the simulator writes
   paper events. Research alone must not create financial state.
6. **Bounded improvement.** Score positive and negative outcomes, rejected
   ideas and a declared deferred sample. Keep hypothetical results separate
   from fills. Compare the same unseen dates, account for multiple trials,
   and record attribution and uncertainty. The agent may propose controlled
   experiments, not grant itself rights, install arbitrary code, change
   limits or promote a winner. Require trusted review and reversible versions.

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
