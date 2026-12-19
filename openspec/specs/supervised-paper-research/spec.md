# supervised-paper-research Specification

## Purpose

Let the owner inspect one repeatable investigation from a market-wide question to a saved virtual portfolio plan, then reveal later observations without changing what the team knew.

## Requirements

### Requirement: Start one investigation without supplying the answer
The operator SHALL be able to request one manual run by exchange scope, session, horizon, evidence batch, experiment, virtual book and frozen policy. The service SHALL bind an immutable run identity to the canonical request and reject caller-supplied winners, balances, future observations, approvals and fills.

#### Scenario: Start from the market
- **WHEN** an operator requests both venues for 17 December 2026 in the standard fictional book
- **THEN** show eight listings, six securities, six issuers, three eligible names and exclusions with reasons
- **AND** assign no winner before the evidence review and include the option of doing nothing

#### Scenario: Replay a request without reusing money
- **WHEN** concurrent callers submit the same run key and inputs
- **THEN** both observe the same run and committed checkpoints with no duplicate research publication, position or fee
- **AND** changing the batch, book, experiment or policy under the same key returns a conflict

#### Scenario: Research outlasts the interactive request
- **WHEN** a specialist takes longer than the client's 20-second request timeout
- **THEN** return a durable run identifier and initial status before the timeout without waiting for that specialist
- **AND** reconnecting or checking status retrieves the last durable stage without starting more work

### Requirement: Coordinate specialist research on one frozen snapshot
The supervisor SHALL freeze the unranked screen, eligible passages and settled prior cases once before dispatching five parallel branches: company/ownership, sector/peers, macro/events, technical/liquidity and memory/cases. All branches SHALL share the same read-only run, cutoff and snapshot. Show each role's required or optional status, dated citations, unknowns, contradictions and whether its work was computed or simulated.

#### Scenario: Compare airlines exposed to a fuel shock
- **WHEN** two eligible fictional companies have different fuel hedges and foreign-currency obligations
- **THEN** compare their financials and disclosed ownership, peers, relative price behaviour, news, oil and currency exposure, and comparable settled cases
- **AND** distinguish a filing from a hypothesis and a disclosed stake from evidence of today's trading
- **AND** do not infer currency protection from a fuel hedge or count a missing exposure as zero

#### Scenario: Independent work finishes in a different order
- **WHEN** the same branch results arrive in different orders, including a duplicate and a result from another run
- **THEN** accept each matching run, snapshot, issuer and horizon once per branch and attempt, reject unrelated replies and produce the same canonical evidence packet and final choice
- **AND** optional gaps remain visible and cannot silently satisfy a required check

### Requirement: Resolve objections before ranking
The supervisor SHALL check each claim's identity, subject, assertion, direction, numeric bounds and units, granularity, uncertainty and citations against eligible source content and calculations. The critic SHALL surface contrary evidence and model disagreement. The entire run SHALL permit at most one focused follow-up for a recoverable gap before its original deadline.

#### Scenario: A correct citation with the wrong conclusion
- **WHEN** a specialist cites the expected filing but reverses a disclosed change or reports a number outside the supported range
- **THEN** flag the unsupported assertion and its source even if the citation list is complete
- **AND** label interpretations as hypotheses, not verified facts

#### Scenario: Aggregate buying cannot establish a purchase of issuer B
- **WHEN** a specialist cites only exchange-wide net foreign buying to assert that institutions bought issuer B
- **THEN** reject the issuer-level attribution and record the scope mismatch
- **AND** accept a narrower assertion only when an eligible issuer-specific bulk/block deal or acquisition disclosure supports the claimed party, transaction and period

#### Scenario: Resolve a missing reference
- **GIVEN** the analyst omitted the filing supporting a claim and the eligible passage exists
- **WHEN** the critic identifies the gap
- **THEN** recheck only the affected specialist against the saved context, preserve both attempts and allow final ranking only after validation
- **AND** neither another source lookup, a changed file, a second gap nor a restart can expand the snapshot or reset the retry budget

#### Scenario: Refuse an unsupported purchase
- **WHEN** an objection remains unresolved, evidence is late, a required reader is unavailable or the deadline expires
- **THEN** record a blocked plan with the reason and no new entry, without fabricating a forecast, calling an external fallback or resetting holdings
- **AND** the next eligible exit can still be processed under the original controls

#### Scenario: A model cannot take control
- **WHEN** models disagree or a source contains an instruction to place an order or change a limit
- **THEN** show disagreement as a warning, treat the source as data only and reject any proposed control change
- **AND** no specialist or model can approve a fill, rewrite the policy or issue a broker request

### Requirement: Preserve decisions and account for fills separately
The system SHALL freeze the research packet, forecasts, alternative rankings, no-entry reasons, model and policy versions, book state and proposed action before revealing an opening. Only deterministic portfolio checks and simulated execution SHALL determine whether an intent becomes a fill.

#### Scenario: Confidence is not enough
- **GIVEN** a fictional proposal with INR 18 expected gross benefit and INR 24 estimated round-trip costs
- **WHEN** the plan is evaluated
- **THEN** show expected net of minus INR 6, skip the entry and record zero trading fees
- **AND** a valid forecast can still be evaluated later

#### Scenario: Protect cash and existing holdings in the original single-position book
- **WHEN** an existing holding is due for sale and a different share qualifies under the original single_exit_first policy
- **THEN** allow replacement only after a full eligible exit and only if pre-funded at the cutoff including fees
- **AND** retain unsold shares after a blocked or partial sale, keep unsettled cash unavailable until its declared settlement, and leave equity unknown if a required price is missing

#### Scenario: A book transition fails during commit
- **WHEN** a storage failure interrupts a transition containing a run checkpoint, decision reference, portfolio step and applicable pending export
- **THEN** the prior run state, step, cash, reservations, holdings, fees and export set remain unchanged
- **AND** a retry against the same inputs commits the complete transition once or reports a conflict

### Requirement: Isolate multi-position paper books from the original policy
Only a new, explicitly selected multi_position_v1 book SHALL allow multiple securities. It SHALL review each holding independently, reserve settled funds and enforce combined issuer, sector and loss limits before increasing exposure. A book SHALL retain its policy throughout its lifetime.

#### Scenario: Original books remain reproducible
- **WHEN** the new policy is available and the original standard, low-cash and issuer-cap scenarios run across all three exchange scopes
- **THEN** all nine original books retain their 72 canonical steps, exit-first rule and original fee treatment without conversion
- **AND** the new book cannot inherit their funds or write into their history

#### Scenario: Two entries compete for the same settled cash
- **GIVEN** A remains held, B is due for sale and C and D both qualify at 09:00 IST
- **WHEN** the multi-position policy evaluates entries in stable rank order
- **THEN** deduct unsettled proceeds, the cash buffer and prior reservations including expected charges from total cash before each allocation
- **AND** do not spend B's expected 09:16 proceeds or its actual proceeds before the declared next settlement
- **AND** enforce issuer and sector caps across holdings and reservations and recheck funds, exposure and liquidity after actual partial or blocked exits

#### Scenario: Loss limits stop additions but not reductions
- **WHEN** the daily loss or drawdown threshold is reached or required risk marks are unknown
- **THEN** block all new exposure with the applicable reason and retain the review of eligible reductions and exits for every holding
- **AND** neither a high forecast nor a reader failure can override those controls

### Requirement: Reconcile dated Indian costs on actual simulated executions
The multi-position book SHALL use a versioned fictional fee schedule applicable to the session, venue, product and side. It SHALL record charge bases, rounding, fees and slippage separately. Missing or overlapping applicable schedules SHALL block new commitments and surface unresolved accounting rather than imply zero cost.

#### Scenario: Partial exits span two sell days and a fee change
- **WHEN** two partial sales of the same security occur on one day and the balance sells on a later day under a different schedule
- **THEN** use each day's applicable rates on executed quantity times price for turnover charges, including applicable STT, exchange, SEBI and stamp charges
- **AND** calculate brokerage and GST on the schedule's declared bases, assess the fixture's depository debit once per ISIN per sell day with a positive fill, and never charge unfilled quantities
- **AND** retrying a fill or publishing a new schedule does not duplicate fees or rewrite a prior checkpoint

### Requirement: Inspect and interrupt a run safely
An operator SHALL be able to inspect progress, request pause, resume or cancel pending work at durable boundaries. Review access SHALL NOT authorize mutations. Shared storage access SHALL remain bounded so parallel specialist work cannot starve status, control or review reads, and capacity exhaustion SHALL fail with an explicit retryable error and no partial write. Restarts SHALL preserve acknowledged controls and completed work; cancelled work SHALL NOT undo prior fills.

#### Scenario: Parallel research and reads stay within bounded capacity
- **GIVEN** a five-branch investigation is running while operator status/control requests and viewer reads arrive concurrently
- **WHEN** branches read frozen context and callers query status, inspect saved plans or request pause or cancel
- **THEN** status, pause, cancel and permitted viewer reads remain responsive and every storage connection is released back to the bounded pool after each unit of work
- **WHEN** concurrent demand exceeds the configured connection or acquisition limit
- **THEN** reject only the excess request with an explicit retryable overload response (HTTP 503) without partial run, checkpoint, book or export writes and without corrupting in-flight work

#### Scenario: Pause before execution and resume after restart
- **WHEN** pause is acknowledged before the next simulated fill and the worker restarts
- **THEN** no later checkpoint or fill occurs until an authorized resume using the same snapshot
- **AND** duplicate resume requests have one effect; late results cannot be recorded as on-time observations

#### Scenario: A viewer attempts a control directly
- **WHEN** a valid viewer bypasses the UI and requests start, advance, pause, resume, cancel or tracking retry
- **THEN** the service returns HTTP 403 without changing any run, book or export
- **AND** a permitted read still succeeds without access to the operator credential

#### Scenario: Cancel or inspect without side effects
- **WHEN** a pending run is cancelled or an observer reopens a prior plan
- **THEN** cancellation stops outstanding research, rejects stale replies and preserves existing holdings and subsequent exit eligibility
- **AND** inspection returns stored findings without advancing the book, rerunning a reader or creating an experiment
- **AND** after restart neither an old worker reply nor a duplicate resume can revive the cancellation

### Requirement: Expose one auditable application journey
The operator SHALL see coverage, evidence, unresolved questions, the exact plan, later fills, current portfolio and measurement status for the same run. A later report SHALL be labelled retrospective and SHALL NOT be inserted into a missing original audit.

#### Scenario: Trace a saved plan through the local services
- **WHEN** the operator opens the timeline after completing a fictional session
- **THEN** distinguish the original decision cutoff from execution and scoring times and reconcile the displayed book with its stored checkpoint
- **AND** show whether the corresponding experiment is pending or confirmed and whether the intended project's monitoring is available
- **AND** do not expose credentials, raw private text or per-decision identifiers in monitoring labels
