# Spec Delta

## ADDED Requirements

### Requirement: Intersect per-source permissions across multi-source snapshots
When assembling a snapshot from multiple independent sources, the system SHALL preserve each source's individual grant metadata and compute the combined permitted uses and destinations as the strict intersection of all included sources. Restricting or revoking one constituent source SHALL restrict any downstream action that consumes the combined snapshot.

#### Scenario: One local-only source restricts external dispatch for a combined snapshot
- **GIVEN** two sources permitting local research and external model dispatch and a third source permitting local research only
- **WHEN** the three sources are assembled into one pinned multi-source snapshot
- **THEN** allow local deterministic analysis on the combined snapshot, deny external model transmission for any packet containing the restricted source, and pin every constituent revision digest

### Requirement: Classify closed sessions, delivery delays, and price-independent snapshots
Snapshot assembly SHALL distinguish declared exchange non-sessions, delayed deliveries, superseded corrections, and absent price feeds in its quality report. Research-only snapshots lacking price feeds SHALL admit eligible non-price disclosures while blocking price-dependent trade screening and recording explicit coverage gaps.

#### Scenario: Holiday non-session versus delayed filing without price feeds
- **GIVEN** a declared exchange holiday followed by a trading morning with a delayed filing and no price feed observations
- **WHEN** a research-only snapshot is constructed at 09:00 IST
- **THEN** classify the holiday as a non-session rather than a missing-data failure, record the filing's delivery delay, admit pre-cutoff disclosures for research, and block any trade-entry screening
