# Spec Delta

## ADDED Requirements

### Requirement: Separate unverified human leads from eligible primary evidence and reviewed lessons
Retrieval SHALL store and label unverified human leads separately from primary disclosures, settled paper cases, and human-reviewed lessons. Unverified leads, newer arrivals, unsettled outcomes, and sibling-book records SHALL NOT displace eligible pre-cutoff evidence or appear as verified facts.

#### Scenario: Unverified human lead matches query alongside an eligible disclosure
- **GIVEN** an operator-submitted unverified lead and an approved pre-cutoff company disclosure both match a retrieval query at 09:00 IST
- **WHEN** primary research retrieval requests top-ranked eligible evidence
- **THEN** return the eligible disclosure with its provenance and exclude the unverified lead from verified evidence results

### Requirement: Filter relationship graph traversal and regime weighting strictly after cutoff eligibility
Relationship traversal and optional memory ageing or regime weighting SHALL apply only after scope, cutoff, settlement, and approval filters pass. Supplier or customer links with availability at or after the cutoff SHALL be excluded, and cyclic relationship graphs SHALL terminate without multiplying evidence.

#### Scenario: Late supplier link and graph cycle do not leak or double-count
- **GIVEN** a cyclic three-issuer supplier graph plus a fourth supplier link becoming available at 09:05 IST
- **WHEN** graph-assisted retrieval runs as of 09:00 IST with regime weighting enabled
- **THEN** exclude the 09:05 IST link, terminate cycle traversal cleanly, and preserve every returned item's strict pre-09:00 IST eligibility

### Requirement: Synchronize two-way Obsidian vault notes without polluting dated primary evidence
The system SHALL index Markdown notes from an explicit read-only human vault folder as attributed unverified leads and export verified company, event, and lesson briefs into a separate agent-knowledge Markdown folder with provenance metadata and WikiLinks. Human vault files SHALL NOT be modified or treated as dated historical filings.

#### Scenario: Human thesis is indexed as a lead and agent assessment exports to Obsidian
- **GIVEN** an operator Markdown note in the human vault folder and a completed disclosure investigation
- **WHEN** two-way vault synchronization runs
- **THEN** index the human note without altering its source file, exclude it from primary exchange-filing results, and write a linked Markdown brief with source provenance into the agent-knowledge folder

