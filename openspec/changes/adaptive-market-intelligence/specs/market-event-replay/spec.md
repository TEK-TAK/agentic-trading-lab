# Spec Delta

## Purpose

Let the owner step through fictional developments and see what changed, which holdings might be affected and why a company deserves investigation.

## ADDED Requirements

### Requirement: Replay changing evidence without changing history
Each manual replay SHALL preserve the source, source event ID, revision, content hash, data class, affected identities, observation, publication, receipt and availability times. The lab SHALL admit only eligible revisions known strictly before the simulated cutoff and preserve the original evidence for every saved assessment.

#### Scenario: A morning report is corrected later
- **WHEN** an oil report is available at 08:45 IST, an update at 09:00 and a correction at 11:30
- **THEN** the 09:00 plan uses only the first report and a 11:31 assessment identifies the eligible correction and its predecessor
- **AND** rerunning the morning step returns the same snapshot and does not advance a book

#### Scenario: Conflicting and copied news
- **WHEN** a report arrives twice, is syndicated by two publishers and then arrives with different content under its original revision
- **THEN** retain source references but count one original report, quarantine the conflicting revision and flag the affected coverage

### Requirement: Recover bounded event processing
The lab SHALL persist processing progress and use bounded concurrency, retries and queue capacity. Duplicate delivery, restart and pause SHALL NOT duplicate a published impact report, investigation or economic event.

#### Scenario: Restart after publication
- **WHEN** a worker stops after committing a report but before acknowledging the input
- **THEN** resuming the same replay returns the committed report once without repeating completed research or touching balances

#### Scenario: Excess work
- **WHEN** the declared processing capacity is exhausted
- **THEN** show backlog and an explicit retryable result for unaccepted work, preserve accepted inputs and keep controls responsive

### Requirement: Explain sector and company exposure as of the event
The lab SHALL trace dated evidence from a development through sectors to companies and held positions, identify indirect effects separately, and distinguish observed movements from hypotheses. Each output SHALL identify its cutoff, snapshot, relationship and calculation versions, coverage and conflicting or unknown evidence.

#### Scenario: A fuel shock has unequal effects
- **WHEN** fictional oil prices rise and two airlines disclose different fuel hedges while a producer has an opposing exposure
- **THEN** show the separate cost and revenue pathways with their sources and qualify the airlines' relative exposure
- **AND** a missing hedge is unknown, not zero; a fuel hedge does not imply currency protection

#### Scenario: The network changes after the assessment
- **WHEN** a supplier link is learned later or the graph contains a cycle
- **THEN** earlier results remain unchanged, traversal terminates and repeated paths do not multiply the same evidence

### Requirement: Prioritize research without losing sight of holdings
The lab SHALL apply versioned eligibility, feature, regime and ranking rules to the declared sample, recording the denominator, missing inputs, exclusions, shortlist budget and stable tie-breakers. Holdings SHALL remain in a separate risk review regardless of shortlist eligibility.

#### Scenario: Many companies react together
- **WHEN** a currency shock affects more names than the deep research budget and one held share is suspended
- **THEN** the same eligible inputs in another order produce the same bounded shortlist, explain deferred names and retain the suspended holding for risk review without promising a fill
- **AND** insufficient benchmark history yields an unknown regime rather than a bullish or bearish assertion
