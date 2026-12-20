# Spec Delta

## ADDED Requirements

### Requirement: Turn recurring errors into reviewable hypotheses
The lab SHALL measure drift and recurring errors only from eligible settled outcomes using preregistered windows, thresholds and minimum counts. It SHALL preserve the affected cases, exclusions, versions, sample size and uncertainty. Each alert SHALL produce at most one draft per scope, window and rule version.

#### Scenario: A small apparent gain
- **WHEN** seven matched fictional forecasts improve on a baseline but the registered minimum is thirty
- **THEN** display engineering only and inconclusive, retain the incumbent and never attribute the change to a reader that did not choose the fills

#### Scenario: A recurring miss
- **WHEN** repeated errors exceed the registered threshold in a sufficiently populated sector window
- **THEN** identify the affected cases and propose a testable change without changing any active setting or reusing the reserved evaluation period for tuning

### Requirement: Distinguish automated drafts from human approval
Automated outputs SHALL remain proposals. A review SHALL require a distinct authorized human action bound to the exact draft, result and supporting cases. A free-text assertion or demonstration approval SHALL NOT confer trusted status. New reviews SHALL preserve prior receipts and resolve retries idempotently.

#### Scenario: A demonstration lesson claims owner approval
- **WHEN** a simulated review, unverified legacy review or draft contains an owner-approval label
- **THEN** retain its audit history but exclude it from trusted future context until independently reviewed
- **AND** after approval, retrieval still requires the same permitted scope and a cutoff strictly after settlement, evaluation, approval and availability

### Requirement: Isolate learned policies and model experiments
Each offline candidate SHALL use a versioned fictional environment, matched baselines, earlier-only training and calibration, untouched evaluation dates, declared costs, resource limits and reproducible seeds. The experiment SHALL distinguish prediction error, evidence quality and net simulated performance. Neither a learned action nor a reward SHALL override a fixed risk veto or mutate the operational book.

#### Scenario: Sequential policy proposes an invalid increase
- **WHEN** a candidate proposes exposure beyond the declared limit or spending unsettled funds
- **THEN** the simulator rejects the increase, records the veto and preserves cash and holdings without inventing a reward from an unpriced position

#### Scenario: Candidate exceeds its resource budget
- **WHEN** the trial hits its declared time, memory or trial-count ceiling
- **THEN** stop further training, report incomplete evidence and release resources without changing the active policy, saved comparisons or desktop memory settings
