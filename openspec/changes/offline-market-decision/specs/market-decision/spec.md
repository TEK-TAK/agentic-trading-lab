# Offline market decision

## ADDED Requirements

### Requirement: Scan a market rather than supplying a winner
The offline research command SHALL take a fictional session, exchange scope
and portfolio scenario, never a chosen stock, a fill or a future price.
It SHALL count listings, securities and issuers separately, filter listings
before venue selection, and retain both the rejected names and the alternatives.

#### Scenario: Compare two venues at 09:00 IST
- **WHEN** the user scans both venues on 2026-12-17 with the standard portfolio
- **THEN** four NSE and four BSE rows yield six securities, six issuers and three eligible candidates
- **AND** A uses NSE and B uses BSE, by prior liquidity with exchange code breaking ties
- **AND** D lacks a required filing, E is suspended and F has stale input
- **AND** the two venues reporting the same filing count as one piece of evidence

### Requirement: Make a reproducible decision before revealing the outcome
The scan SHALL use approved, permitted revisions published, received and
available strictly before the cutoff. Settled history must also be available
before the cutoff. The receipt SHALL identify the exact inputs, evidence,
model and policy, and SHALL NOT write a ledger event.

#### Scenario: Compare costs and exclude late information
- **WHEN** the example is ranked on equal INR 10,000 notionals
- **THEN** the expected net amounts in order are B +32, A +7 and C -11 INR
- **AND** only B clears the strict INR 15 buffer; an issuer cap on B results in no trade
- **AND** reordering inputs, a release at 09:00, a later correction or a different future open cannot alter the receipt

### Requirement: Keep scoring and simulated execution separate
The offline exercise SHALL distinguish an opportunity, a simulated fill and
a forecast outcome. It SHALL use only synthetic observations, without a
provider, scheduler, broker, application database or live orders.

#### Scenario: Review after the next eligible session opens
- **WHEN** either comparable opening observation has not yet arrived
- **THEN** the forecast has no score, not a loss
- **WHEN** both observations are available
- **THEN** score the same eligible forecasts, including skips, for the baseline and comparison rule
- **AND** keep the original receipt unchanged and never promote either rule automatically

#### Scenario: A later price is not an earlier purchase
- **WHEN** a candidate passes policy and later fictional observations arrive
- **THEN** the simulator alone computes any virtual entry and exit, respecting available cash and quantity
- **AND** unavailable liquidity cannot force an entry or close a holding
- **AND** the pre-existing supplied round-trip command and `/runs` contract are unchanged

### Requirement: Run the exercise in isolation
The standalone market image SHALL run as a non-root user with networking
disabled, no host mounts or credentials and a read-only filesystem.
The development worker SHALL NOT replace the shared D1 image.

#### Scenario: Transfer a decision between disposable containers
- **WHEN** one container emits a decision and another reads it on standard input
- **THEN** the decision and timed review match the host Python results
- **AND** a modified receipt is rejected without a review
- **AND** HTML streamed on standard output is identical to the local file export

### Requirement: Connect the fictional exercise on demand
The opt-in connected demonstration SHALL publish only the loopback dashboard,
route manual requests through a private Node-RED flow and authenticated
market API, and run the existing scanner through a deterministic graph.
It SHALL NOT use the operational database, scheduling, providers or orders.

#### Scenario: Request a fresh scan and reveal it separately
- **WHEN** the dashboard requests a scan
- **THEN** the graph returns a CLI-compatible decision with evidence but no future review
- **AND** a different scenario cannot reveal a result under the original decision ID
- **WHEN** the user requests a matching checkpoint
- **THEN** the simulator and scoring use only observations known by that checkpoint
- **AND** the dashboard identifies the flow message, API request and graph steps

#### Scenario: Verify tracking independently of dashboard health
- **WHEN** an identical scored review is repeated in the single-worker demo
- **THEN** MLflow returns the same completed run, including after a clean restart
- **AND** missing prices do not create a score and failed tracking is not reported as success
- **AND** Prometheus can scrape request and graph counters without decision IDs or credentials

### Requirement: Preserve the original fictional research separately from later outcomes
The optional memory project SHALL store each cutoff decision with its original
evidence, ranking, exclusions and policy in isolated PostgreSQL. It SHALL
store a checkpoint only on request, separately from the decision. Neither
store SHALL write to the operational ledger.

#### Scenario: Reopen research after a restart
- **WHEN** the user opens saved research in a fresh session after restarting the project
- **THEN** the original decision is readable without a new scan or a future outcome
- **AND** selecting a saved checkpoint retrieves its exact result and any MLflow run ID without recalculating
- **AND** selecting a missing checkpoint does not generate it

#### Scenario: Retry without changing research
- **WHEN** simultaneous requests repeat the same decision and checkpoint
- **THEN** only one decision and one record per checkpoint persist
- **AND** a mismatched receipt is rejected before experiment tracking
- **AND** a storage failure is reported instead of a successful save or empty history

### Requirement: Cite settled experience without changing the trading rule
The separate research recall workflow SHALL compare current eligible names
with earlier scored one-session forecasts from the same fictional model,
portfolio, market, security and venue. The outcome must be known strictly
before the new cutoff. The workflow SHALL freeze the matched context with
the first decision, separate from the portable receipt and risk rules.

#### Scenario: An open after the cutoff cannot inform that morning
- **GIVEN** the standard 17 December both-venue scan was reviewed through 18 December 09:16 IST
- **WHEN** the 18 December 09:00 scan runs
- **THEN** those outcomes are absent
- **WHEN** the 21 December scan runs with the same settings
- **THEN** B is consistent with its earlier direction and skipped A and C are counterexamples
- **AND** each cites its source decision, earlier evidence revisions and availability time
- **AND** pending, incomparable and still-open selected cases are not returned

#### Scenario: Recall is not retroactive
- **WHEN** a prior review arrives after a scan has already frozen its context
- **THEN** a retry, checkpoint or read-only reopen keeps the original matches, even if empty
- **AND** the ranking, risk limits, model and CLI receipt are unchanged

### Requirement: Observe the recall stack and export verified fictional evidence
The optional local Grafana dashboard SHALL use private Prometheus without
database credentials. The read-only check SHALL reconcile saved reviews
and experiment metrics and export only a verified fictional cutoff
decision and its frozen prior cases, without mounting a vault.

#### Scenario: Inspect an existing decision
- **WHEN** a matching saved scan and scored review exist and monitoring is healthy
- **THEN** the check verifies the dashboard queries and linked MLflow records
- **AND** the Markdown note excludes future observations and cites each prior case
- **AND** a missing scan or mismatched source fails without creating a note or running a new scan

### Requirement: Continue a fictional portfolio across market sessions
The separate portfolio workflow SHALL preserve cash, unsettled proceeds,
fees and a single position across the fictional calendar in PostgreSQL.
Only the simulator SHALL determine fills. The research selection is not
an execution, and a separate forecast window's cash SHALL NOT be imported.

#### Scenario: Sell first and switch only when pre-funded
- **GIVEN** BOTH / standard holds 12 B shares and INR 93,991 at 09:00 on 18 December
- **WHEN** the 09:16 opening becomes available
- **THEN** selling B leaves INR 100,042 before buying 39 D shares
- **AND** total cash is INR 90,087, of which INR 6,051 settles at the next session
- **AND** no new position is allowed if the original cash cannot cover notional and costs, the prior sale is incomplete or the new stock is the existing holding

#### Scenario: Preserve an unresolved position
- **WHEN** D cannot sell on the 21st and the 22nd has no comparable price
- **THEN** retain 39 D shares, INR 90,087 cash and INR 28 cumulative fees
- **AND** report no current valuation on the 22nd rather than a loss or a fabricated sale

#### Scenario: Retry a manual advance
- **WHEN** a checkpoint is retried concurrently or after a service restart
- **THEN** return the saved prefix without a duplicate fill, charge or forecast run
- **AND** reject skipped steps and caller-supplied balances or fills
- **AND** other exchange and scenario books remain independent

### Requirement: Compare forecasts and review evidence without a provider
The optional offline research command SHALL validate the packaged fictional
move series, join only permitted, approved, time-eligible Markdown revisions
and compare a logistic model with the scanner's two rise frequencies.
The comparison and simulated readers SHALL NOT change the scanner receipt,
risk policy, holdings or model version.

#### Scenario: Compare forecasts at the same point in time
- **WHEN** earlier forecasts are reconstructed for scoring
- **THEN** each uses only moves settled before its original 09:00 IST origin
- **AND** all three rules are scored on the same comparable outcomes, including skips
- **AND** the standard two-venue report on 18 December has no score, while 21 December has three scored and four unscored cases

#### Scenario: Trace or reject simulated findings
- **WHEN** the researcher, analyst and critic select citations through the offline mock
- **THEN** every reference resolves to a source permitted for that role
- **AND** the report identifies simulated output and separates it from numerical forecasts
- **AND** invalid rows, unsupported actions, invented citations or a reader outage stop the report without an external fallback

### Requirement: Research a saved portfolio plan without advancing it
The portfolio dashboard SHALL offer on-demand offline comparison only for
saved 09:00 planning steps with a decision. The separate research view
SHALL read the same book using only book and decision-only reopen requests.

#### Scenario: Select an earlier plan
- **WHEN** a user runs research on an earlier saved cutoff
- **THEN** verify the receipt, decision ID, exchange, policy and cutoff before analysis
- **AND** show the plan separately from the latest book, indicators, past scores and cited simulated findings
- **AND** offer the same HTML and JSON reports as the standalone pipeline without changing holdings, checkpoints or experiments

#### Scenario: No eligible or verifiable plan
- **WHEN** the book is empty, the selected receipt is stale or the reader fails
- **THEN** show an explicit state without displaying an old report
- **AND** opening observations and exit-only steps cannot be selected as plans

### Requirement: Complete research before selecting a new portfolio entry
The opt-in portfolio build SHALL screen fictional candidates without selecting
a winner, retrieve only eligible prior cases, and run the dated researcher,
numerical analyst and critic before final ranking. Simulated readers SHALL
only cite facts or calculations. The original scanner, risk thresholds and
simulator SHALL remain authoritative for selection, portfolio limits and fills.

#### Scenario: Check all eligible candidates at the decision cutoff
- **WHEN** a new book reaches a 09:00 IST planning step
- **THEN** research sees unranked candidates, not the winner or a subsequent opening
- **AND** only permitted facts, revisions and settled cases known strictly before that cutoff enter the context
- **AND** a disagreement or counterexample is cited as a warning, not a trade instruction
- **AND** the book preserves the gate version, stages, dated sources, estimates and citations before the 09:16 step

#### Scenario: Incomplete review with existing exposure
- **WHEN** required evidence is missing, a citation is invalid, or a simulated reader fails
- **THEN** record a blocked plan with no new intent, not a successful recommendation
- **AND** preserve existing shares and handle their next eligible exit normally
- **AND** do not fabricate a forecast review for a blocked plan

#### Scenario: Retry or reopen
- **WHEN** a planning step is repeated or viewed after the notes or reader change
- **THEN** use its saved audit without rerunning research or charging a second fee
- **AND** never attach newly generated findings to a legacy plan as if they had been known at selection
