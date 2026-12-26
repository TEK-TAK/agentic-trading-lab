# Spec Delta

## Purpose

Defines durable standing missions, explicit Autonomous versus temporary Assisted interaction modes with held-risk continuity and parent-mission restoration, and evidence-attributed handling of natural-language human research leads.

## ADDED Requirements

### Requirement: Persist standing mission objectives and resume unfinished work once
The system SHALL persist a mission's validated objective, allowed scope, resource budgets, control generation, current work item, and next action in PostgreSQL. Restarting an unfinished mission SHALL resume only incomplete work without duplicating prior investigations, advisories, or ledger effects.

#### Scenario: Restart an interrupted mission without duplicate effects
- **GIVEN** an approved mission has persisted one completed investigation receipt and one unfinished queued action
- **WHEN** the worker restarts, reloads its saved state and the operator explicitly resumes the rehearsal
- **THEN** the completed investigation is preserved without re-execution and only the unfinished action resumes under its current generation
- **AND** changing an existing mission identifier's objective or scope without a new revision returns a conflict

### Requirement: Run independently of development tools
The installed application SHALL start, accept authorized controls, process eligible work and recover its saved state without an editor, Copilot, a development gateway, a source checkout or an interactive assistant session. The application SHALL NOT use developer credentials or a chat subscription as runtime authority.

#### Scenario: Independent operation and interruption
- **GIVEN** a fresh isolated installation without development tools or credentials
- **WHEN** the operator arms a rehearsal, submits two eligible events and interrupts processing after the first committed result
- **THEN** a cold restart shows the prior receipt, remaining work, original deadlines and consumed budget without launching work on startup
- **AND** explicit resume completes only eligible unfinished work; a newer cancellation prevents resume

#### Scenario: Runtime inference unavailable during Assisted focus
- **WHEN** the runtime AI gateway becomes unavailable during an assignment
- **THEN** report the affected work as unavailable, keep inspection, controls and mandatory held-risk review usable, and do not increase risk on missing mandatory findings
- **AND** expiry or cancellation still respects the latest parent generation

### Requirement: Default to unarmed startup and require explicit arming for Autonomous mode
Installing or starting the service SHALL leave missions unarmed and perform zero automatic collection, research, or simulation. Once an isolated rehearsal explicitly arms a mission in Autonomous mode, the system SHALL prioritize eligible queued events within its declared scope without requiring a manual start per event.

#### Scenario: Unarmed startup performs no work
- **WHEN** the application starts or restarts with no explicitly armed mission
- **THEN** zero events are admitted or investigated automatically and status reports the unarmed lifecycle state

#### Scenario: Armed Autonomous rehearsal processes eligible events
- **GIVEN** an operator explicitly arms a fictional mission in Autonomous mode with a bounded scope and budget
- **WHEN** two eligible events arrive before the cutoff
- **THEN** the mission prioritizes and investigates those events within its budget while keeping capital and provider permissions independent of the mode

### Requirement: Temporarily focus in Assisted mode and restore the parent mission once
Entering Assisted mode SHALL record the operator prompt's origin, timestamp, scope, expiry, and parent mission while keeping mandatory held-position risk review active. On completion, cancellation, or expiry, the system SHALL restore the parent mission once unless superseded by a newer pause, stop, or objective change.

#### Scenario: Assisted assignment completes while preserving held-risk review
- **GIVEN** an armed Autonomous mission with an open virtual holding enters Assisted mode for a scoped question
- **WHEN** a held-risk alert arrives during the Assisted assignment and the assignment subsequently completes
- **THEN** held-risk review remains active throughout Assisted mode and the parent Autonomous mission resumes once without resetting its budgets or control generation

#### Scenario: Newer stop supersedes Assisted restoration across restart
- **GIVEN** an Assisted assignment is active under a parent mission
- **WHEN** the operator stops or pauses the parent mission, the worker restarts, and the Assisted assignment expires or completes
- **THEN** the stale Assisted assignment does not re-arm or resume the stopped parent mission

### Requirement: Investigate natural-language human leads as unverified hypotheses
The system SHALL record a natural-language operator lead as an attributed, timestamped research question rather than a verified fact, permission grant, or trade instruction. It SHALL check dated eligible evidence and report whether the lead is confirmed, contradicted, or unknown without bypassing risk or cutoff rules.

#### Scenario: Operator asks about an unconfirmed import duty
- **GIVEN** an active fictional mission at 09:00 IST with no eligible public filing confirming a proposed import duty
- **WHEN** the operator submits a natural-language lead asking how that import duty affects holdings
- **THEN** store the lead with operator attribution and timestamp, check eligible pre-cutoff evidence and supplier links, and report the duty as unknown with explicit evidence gaps
- **AND** create no verified fact, model promotion, or simulated order from the lead

#### Scenario: Explanation-only question does not alter mission priority
- **WHEN** the operator asks an explanation-only question about an already saved run or decision
- **THEN** return the stored evidence-backed explanation without changing the mission's mode, queue priority, or control generation
