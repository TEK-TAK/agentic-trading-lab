# Spec Delta

## ADDED Requirements

### Requirement: Require positive designated human reviewer identity and trusted timestamps
Human review approvals, lesson promotions, and rollbacks SHALL require the designated human-reviewer role and a database-recorded timestamp rather than caller-supplied time or negative worker-role exclusion. Writes from automated workers, unrelated roles, or schema owners posing as reviewers SHALL be rejected, and trusted retrieval SHALL verify positive reviewer provenance and non-revoked status.

#### Scenario: Schema owner and unrelated role are rejected while revocation removes trust
- **GIVEN** a completed trial result and lesson draft awaiting human review
- **WHEN** an automated worker, an unrelated database role, or the schema owner attempts to record a human review
- **THEN** reject every non-reviewer write and accept only the designated reviewer role with a database-generated timestamp
- **AND** rolling back or revoking a previously approved review immediately excludes the associated lesson from subsequent trusted retrieval without altering prior receipts

### Requirement: Evaluate counterfactual rejected and deferred candidates into governed experiment drafts
Continuous evaluation SHALL process each settled outcome once, scoring rejected and declared deferred candidates net of simulated costs alongside executed paper positions without recording hypothetical actions as ledger fills. Recurring errors or missed human leads SHALL generate deduplicated experiment proposals requiring unseen comparison, uncertainty bounds, and human review without self-activation.

#### Scenario: Settled counterfactual miss produces one non-activating experiment draft
- **GIVEN** recurring settled misses across rejected candidates net of round-trip costs
- **WHEN** continuous evaluation processes those settled sessions twice
- **THEN** score each settled candidate once without creating ledger fills, emit one deduplicated experiment proposal linked to the supporting misses, and leave active policies unchanged

### Requirement: Enforce disjoint splits and simulator parity across RL and bandit evaluations
Reinforcement-learning and contextual-bandit evaluations SHALL enforce strictly disjoint session dates and distinct economic paths across training, validation, and test splits. At every step, mandatory exits SHALL precede partial reductions and entries, missing marks SHALL block new purchases, and next-session marks SHALL match next-session opening prices at the same instant.

#### Scenario: Overlapping dates, missing marks, and mismatched next-open prices are prevented
- **GIVEN** multi-session RL and bandit evaluation splits containing due exits and an unpriced session
- **WHEN** split validation and step execution run against the simulator and hold-cash baseline
- **THEN** reject any split sharing dates or candidate price paths, execute mandatory exits before evaluating buys, block buys when marks are missing, and reconcile next-mark and next-opening prices identically before scoring
