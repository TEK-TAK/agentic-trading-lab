# Spec Delta

## ADDED Requirements

### Requirement: Execute research-only investigations without books or price feeds
Research-only and connected event investigations SHALL persist durable identities, controls, packets, and advisories without creating or mutating any paper book, book class, decision, review, portfolio step, position, or tracking export. When price feeds are absent, eligible company and macro facts SHALL still be reported with explicit price gaps.

#### Scenario: Research without prices or an existing book leaves all book tables untouched
- **GIVEN** an empty database with zero paper books, zero book classes, and no price feed observations
- **WHEN** an operator runs a research-only disclosure investigation as of 09:00 IST
- **THEN** report the eligible company and macro findings and mark price-dependent metrics unavailable
- **AND** all book metadata, book-class, decision, review, portfolio, position, and export tables retain identical zero-row state before and after the investigation

### Requirement: Investigate distinct company disclosures and preserve contradictions
Connected event research SHALL support both macro shocks and issuer-specific company disclosures, linking source provenance through specialist claims, unresolved contradictions, and advisory revisions. Duplicate event deliveries SHALL have one effect, and later corrections SHALL append new assessments without altering prior decisions.

#### Scenario: Company disclosure and later correction produce one linked lineage
- **GIVEN** an eligible morning company filing delivered twice before 09:00 IST and a corrected filing available at 11:30 IST with conflicting guidance
- **WHEN** the 09:00 and 11:31 IST windows are investigated
- **THEN** admit the morning filing once, preserve the conflicting claims in the contradiction register, and link the 11:31 revision to the morning assessment without modifying the 09:00 snapshot

### Requirement: Fit mandatory specialist and recheck work within declared model budgets before dispatch
Before dispatching reader calls, the supervisor SHALL verify that mandatory specialist questions and one possible critic recheck fit within the run's request, token, and time budgets, batching or deferring non-mandatory work explicitly. It SHALL NOT fall back to an unauthorized model or external endpoint when budgets or gateways fail.

#### Scenario: Twenty-company shortlist fits or defers before dispatch
- **GIVEN** twenty shortlisted companies with five core perspectives and a tight per-run request ceiling
- **WHEN** the supervisor plans reader dispatch with a capped runtime gateway
- **THEN** reserve both tiers and one recheck before dispatch, defer optional work explicitly, and send zero calls if mandatory work cannot fit

### Requirement: Compare versioned policies and enforce joint factor risk vetoes
Decision evaluation SHALL compare immutable versioned policies on identical dated snapshots, declining high-probability setups whose expected return after costs is negative and attributing changes to single inputs. Independent portfolio controls SHALL veto new exposure on joint factor, issuer, sector, settled-cash, liquidity, or drawdown breaches while preserving mandatory exit review.

#### Scenario: High-probability negative-net trade and correlated factor exposure are blocked
- **GIVEN** a versioned candidate policy facing one high-probability idea with negative net return after costs and a second idea sharing common fuel-factor risk across differently labelled sectors
- **WHEN** policy selection and independent risk checks evaluate the snapshot while an existing holding is due for mandatory exit
- **THEN** decline the negative-net idea, veto the correlated factor addition, and still evaluate the mandatory exit independently

### Requirement: Rehearse interrupted days and sustain HTTP responsiveness during 10,000-event replay
Operational recovery SHALL reconcile delayed and duplicate deliveries, an outage spanning a session cutoff, backlog, deadlines, and balances without interactive assistant intervention. During a single growing 10,000-event replay across 5,000 fictional securities, concurrent HTTP status polling SHALL achieve p95 latency below one second with zero lost accepted events or duplicate effects.

#### Scenario: Concurrent HTTP polling during a single 10,000-event replay
- **GIVEN** one growing replay scope ingesting 10,000 fictional events across 5,000 securities with duplicate deliveries
- **WHEN** an HTTP client polls the live status endpoint concurrently throughout processing
- **THEN** report HTTP status p95 latency under one second, zero lost accepted events, zero duplicate effects, and measured peak memory usage

### Requirement: Enforce intended route boundaries and truthful viewer projections
Each API route SHALL be reachable only through its authorized consumer boundary, keeping viewer access strictly read-only and rejecting unsupported relay mutations. Viewer summaries SHALL derive price history and pending-outcome reasons solely from the selected run's eligible records without falling back to sample price constants or mislabelling pending opens as excluded.

#### Scenario: Viewer inspects an unpriced or pending run through the relay
- **GIVEN** a saved run with missing price observations and a forecast awaiting the next session's open
- **WHEN** a viewer fetches the summary through the read-only relay and attempts a mutation route
- **THEN** return null marks instead of hardcoded sample prices, label the awaiting outcome as pending next open rather than excluded, and reject the mutation attempt

### Requirement: Route hosted inference only through the approved runtime OmniRoute endpoint
The application SHALL use only the approved runtime OmniRoute endpoint for hosted specialist extraction, critique, Assisted dialogue and optional external embeddings. Every destination and model MUST be approved for the requested use and every supplied passage. Missing approvals SHALL block dispatch. VIO is a preferred upstream, not a default entitlement.

#### Scenario: Verify both tiers for the same filing
- **GIVEN** a permitted filing revision and approved fast and deep routes
- **WHEN** five specialist roles extract claims and the deep tier challenges them
- **THEN** both tiers reference the same frozen evidence and record requested route, actual model identity when established, prompt version, latency, token usage and outcome without secrets or raw passages
- **AND** an alias alone leaves upstream identity unverified; neither tier can override a fabricated quote, wrong unit, reversed claim or independent risk veto

#### Scenario: Reject bypass and unsupported content
- **WHEN** an operator selects a direct model endpoint, a developer credential or an unapproved upstream, or one passage lacks external processing rights
- **THEN** reject the request before sending any content, including to embedding services, and record the specific denial

#### Scenario: Distinguish availability from successful inference
- **WHEN** credentials are absent, the gateway times out, a provider denies access, a rate limit is reached or a response is malformed
- **THEN** distinguish unconfigured, unavailable, denied, rate-limited and invalid responses; never substitute a direct API, Copilot or a mock response
- **AND** retain completed work and spent budget; no required finding is marked successful and no new entry relies on incomplete analysis

