# Spec Delta

## ADDED Requirements

### Requirement: Evaluate historical paper trials and prompt versions under preregistered gates
Trials over authorized historical NSE and BSE snapshots SHALL record `data_class="historical"`, exact reader/prompt/embedding versions, and walk-forward model versions before testing. Historical trials SHALL enforce preregistered sample, calibration, drawdown, and cost-stress gates and SHALL NOT mix fictional results or enable live orders or real capital.

#### Scenario: Champion and challenger specialist prompts compete on matched historical books
- **GIVEN** two fresh historical paper books sharing identical sessions, starting virtual cash, universe, execution policy, and dated Indian fee schedules while differing only in declared specialist prompt/rubric version
- **WHEN** the preregistered walk-forward period finishes with at least the minimum matched outcomes
- **THEN** attribute evidence-grounding, forecast Brier, and after-cost book differences to the prompt/reader change with `verdict="historical paper"`
- **AND** require explicit human review for any versioned paper promotion, keeping live order placement disabled

#### Scenario: Historical trial below sample minimum or mixing fictional data is rejected or inconclusive
- **WHEN** an historical trial has fewer matched pairs than preregistered or attempts to reference a fictional run or book
- **THEN** reject any mixed-class trial as a conflict and mark under-sampled historical trials `inconclusive`
- **AND** preserve all error categories, candidate lessons, and open questions for offline review without changing active defaults
