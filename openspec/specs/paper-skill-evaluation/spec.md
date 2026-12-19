# paper-skill-evaluation Specification

## Purpose

Distinguish a working paper simulator from a research process that finds sound evidence, makes useful forecasts and improves a virtual portfolio on unseen periods.

## Requirements

### Requirement: Separate engineering proof from market evidence
Every evaluation SHALL state the source class, permitted scope, decision horizon, reader mode, tested period, baseline, sample size, exclusions and limitations. Fixture runs SHALL be labelled software checks, never real-market performance, transferable balances or proof of skill.

#### Scenario: A promising fixture score
- **WHEN** a candidate scores better than the baseline on the three comparable fictional examples
- **THEN** display the scores and sample counts with the verdict "engineering only"
- **AND** do not mark the candidate ready for market use, grant additional permissions or change the active model

### Requirement: Freeze the comparison before measuring improvement
An experiment SHALL register a hypothesis, versions, eligible universe, time splits, comparable baselines, evaluation measures, minimum sample, uncertainty method, cost assumptions and acceptance limits before testing. It SHALL keep all instruments for a date together and exclude unresolved or overlapping target periods at split boundaries.

#### Scenario: A future price is changed
- **WHEN** a later opening or revision is altered and the earlier experiment is replayed
- **THEN** earlier inputs, fitted parameters, forecasts and plans are unchanged
- **AND** only results eligible after the changed observation can differ

#### Scenario: Walk forward without fitting on future examples
- **WHEN** a training window advances to another evaluation period
- **THEN** fit transformations, model parameters and any probability calibration only on the permitted earlier training observations with settled labels
- **AND** retain the training cutoff, feature and fitted versions and test dates so inspecting a result requires no refit
- **AND** do not reuse a test outcome as training evidence before it is eligible

#### Scenario: A test period influences tuning
- **WHEN** a choice of features, limits, prompt or model depends on the reserved test results
- **THEN** flag the period as used for development and require a new untouched period before an improvement claim
- **AND** missing preregistration, insufficient observations or unresolved material gaps yield an inconclusive result

### Requirement: Measure evidence, forecast and book outcomes independently
The comparison SHALL report retrieval and citation quality against labelled questions, probability error on matched forecast outcomes, and separate continuous-book metrics after costs. It SHALL include skipped names, abstentions, unfilled intents and open positions without converting them into invented profits, prices or losses.

#### Scenario: Evidence improves but the book does not
- **WHEN** a candidate retrieves more relevant passages but underperforms after fees or breaches a declared risk limit
- **THEN** report both findings, retain the baseline and record the failed hypothesis
- **AND** show source coverage, unsupported claims, cutoff or permission violations and abstentions independently of trading results

#### Scenario: A valid forecast does not fill
- **WHEN** both comparable opens become known for a skipped or unfilled candidate
- **THEN** score the forecast once on the same observations as its baseline, including probability error and calibration counts
- **AND** record no trading cash flow for the absent fill; unresolved or incomparable pairs remain unscored

#### Scenario: A confident forecast is poorly calibrated
- **WHEN** forecasts and outcomes are paired by security, horizon and decision time
- **THEN** show paired Brier error, counts, average predicted probability and observed frequency by predeclared probability band, with coverage and uncertainty
- **AND** report sparse or empty bands as insufficient evidence, not a perfect result

#### Scenario: Compare like with like
- **WHEN** an incumbent and a challenger are evaluated
- **THEN** use separate books with identical starting cash, sessions, eligible information and execution assumptions, plus cash and a declared investable holding benchmark
- **AND** report net equity return, drawdown, turnover, costs, exposure, unpriced holdings and stress results without crediting independent forecast-window profits to either book
- **AND** missing required marks or a non-comparable benchmark prevent a definitive superiority claim

### Requirement: Attribute changes to the component being tested
The evaluation SHALL distinguish the effects of evidence, forecasts, selection, allocation and execution. It SHALL reconcile changes in marked book equity to realized and unrealized changes, cash movements and assessed costs without counting a fill or slippage twice.

#### Scenario: A different portfolio policy changes the outcome
- **WHEN** a new multi-position book outperforms the original single-position book with different cost assumptions
- **THEN** report the policy and cost differences and do not attribute the gain to the research process
- **AND** require a matched comparison holding policy, execution and costs fixed before claiming improved research

#### Scenario: A partial fill leaves an unpriced remainder
- **WHEN** an execution covers part of an intent and a required closing mark is missing
- **THEN** reconcile filled quantity, consideration and actual charges; show slippage against the declared reference separately from fees
- **AND** report the unfilled portion as a missed execution without cash flow and leave affected equity and return unresolved until priced

### Requirement: Preserve the paper book across tracking failures
Each committed checkpoint needing an experiment export SHALL retain a durable, unique pending reference until a verified matching result is recorded. A tracking failure SHALL be visible without duplicating a fill, losing an exit or reporting a false success.

#### Scenario: Experiment service is unavailable at settlement
- **WHEN** a valid virtual exit is reconciled but tracking is unavailable
- **THEN** retain its balances and the pending export together, show the degraded state and make the export independently retryable
- **AND** a failed book transaction publishes neither the checkpoint nor its export request

#### Scenario: Tracking is unavailable before startup
- **WHEN** the portfolio service starts or restarts with its required book store healthy but tracking unreachable
- **THEN** allow authorized inspection and otherwise valid paper transitions without waiting for tracker recovery
- **AND** surface tracking degradation and retain each pending review until it is independently reconciled

#### Scenario: Tracker finished but confirmation was interrupted
- **WHEN** the operator retries after a restart
- **THEN** match the existing result by stable experiment, book, decision and review identities and verify the snapshot, parameters and metrics before confirming it once
- **AND** a conflicting or ambiguous result is flagged for reconciliation, not silently overwritten or counted twice

### Requirement: Learn through review rather than automatic activation
Performance review SHALL preserve misses, conflicting evidence, rejected trials, proposed lessons and unanswered questions with source references. It SHALL return questions to the supervisor separately from trusted facts. Candidate changes require explicit review and versioned approval; no result SHALL enable real capital.

#### Scenario: A profitable but unreliable candidate
- **WHEN** a candidate earns more virtual money but used ineligible evidence, lacks comparable trials or fails a safety check
- **THEN** reject the improvement claim, preserve the failed evidence and keep the incumbent unchanged
- **AND** do not edit active risk limits, rewards or past decisions

#### Scenario: A lesson becomes eligible later
- **WHEN** a reviewer approves a previously drafted lesson with its supporting cases and availability time
- **THEN** only later eligible runs can retrieve it as reviewed context, not a trading instruction
- **AND** even an approved paper candidate must retain a restorable previous version; neither approval nor rollback changes prior receipts
