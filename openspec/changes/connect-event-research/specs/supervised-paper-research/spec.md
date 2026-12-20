# Spec Delta

## ADDED Requirements

### Requirement: Investigate an eligible fictional event with one operator request
The lab SHALL offer an opt-in fictional investigation that turns one operator request into a saved advisory or an explicit blocked result. It SHALL derive the event, affected companies, questions and findings from the selected scenario and eligible evidence without caller-supplied conclusions, external requests or portfolio actions.

#### Scenario: One oil event reaches the critic and the saved report
- **GIVEN** a registered fictional oil index of 100 and a comparable observation of 107.5 available at 08:45 IST
- **WHEN** the operator requests the 09:00 investigation once
- **THEN** show the derived 7.5 percent rise, affected sectors and companies, exposure paths, unknowns and selection reasons
- **AND** show five core specialist perspectives, the applicable supplemental findings, dated citations and critic outcome for the same investigation without separate research or publication commands
- **AND** review holdings separately from the maximum 20 new candidates, run at most two investigations concurrently and allow at most one focused critic recheck per run

#### Scenario: A required input is unusable
- **WHEN** a required comparison is missing, disputed, unauthorized or has no established availability, or a required finding fails validation after the allowed recheck
- **THEN** report the reason and affected scope without inventing an exposure, publishing a successful advisory or substituting a provider

#### Scenario: Existing exercises remain independent
- **WHEN** the operator uses ordinary research or the original manually stepped replay without choosing connected research
- **THEN** preserve existing responses and receipts and do not start the connected investigation

### Requirement: Preserve decision time across advisory revisions
The lab SHALL retain the source, event identity, revision, hash, observation, publication, receipt and availability times, applicable settlement, evidence window, model and policy versions for each assessment. Only evidence eligible strictly before its cutoff SHALL inform that assessment. Later windows SHALL reference the original frozen run and decision without changing either.

#### Scenario: Exact-cutoff delivery and a subsequent correction
- **WHEN** an update arrives exactly at 09:00 IST and a correction becomes available at 11:30 IST
- **THEN** neither enters the 09:00 investigation, the 09:01 window can use the update and the 11:31 window identifies the correction and its predecessor
- **AND** append the later explanations with distinct evidence references, preserving the morning findings, ranking and decision identity
- **AND** no investigation creates or advances a book, records a fill, changes risk limits or alters virtual cash, positions or fees

### Requirement: Recover connected research without duplicate effects
Each investigation SHALL bind its scope and immutable inputs to a durable identity. Identical retries SHALL reuse completed results. Pause, resume and cancellation SHALL protect both research and advisory publication across restarts without extending deadlines or resetting consumed rechecks.

#### Scenario: Commit succeeds but the response is lost
- **WHEN** the worker stops after saving an assessment but before acknowledging completion and the operator retries the same request
- **THEN** return the same assessment once without repeating completed specialist work or duplicating visible results
- **AND** reject conflicting inputs under that identity without changing the original

#### Scenario: A paused worker returns a late result
- **WHEN** the operator pauses during a recheck, restarts the application and resumes or cancels before the old worker returns
- **THEN** no startup work or stale publication occurs, the recheck remains consumed, and only explicitly resumed unfinished work can continue within its original deadline
- **AND** cancellation is terminal and preserves earlier receipts

### Requirement: Inspect event research without executing it
The lab SHALL show durable progress and scoped results for the selected fictional investigation, including advisory times that are not portfolio checkpoints. Viewer access SHALL be read-only and omit raw private evidence, internal paths and credentials.

#### Scenario: Inspect the latest correction without advancing the portfolio
- **WHEN** a viewer selects the 11:31 advisory and refreshes the dashboard without a portfolio step at that time
- **THEN** show the linked morning decision and corrected outlook for that experiment, book and run only, with timestamps in IST and the offline reader label
- **AND** the earlier view excludes the correction, refresh initiates no work, and viewer requests to start or control investigations are denied
