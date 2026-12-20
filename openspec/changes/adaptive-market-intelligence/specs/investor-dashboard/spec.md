# Spec Delta

## Purpose

Provide a plain-language view of fictional market conditions, paper holdings, research decisions and learning evidence without granting operator privileges.

## ADDED Requirements

### Requirement: Navigate a coherent paper investigation
The investor view SHALL offer Home, Markets, AI Research, Portfolio, Learning Centre and Advanced. Every view SHALL retain the selected experiment, book, run and as-of scope, identify the fictional sample and its actual coverage, and show the last observed time in IST. Technical identifiers SHALL NOT be necessary to understand the summary.

#### Scenario: Review an event from Home
- **WHEN** a reader follows a fuel-cost warning from Home to Markets and then AI Research
- **THEN** show the same cutoff, market breadth, gainers and decliners, price chart and sector heatmap for the declared sample, with affected companies and dated sources
- **AND** differentiate price movements, possible causes, contrary evidence, missing inputs and what would change the assessment

#### Scenario: Inspect portfolio and learning
- **WHEN** a reader opens Portfolio, Learning Centre and Advanced for the same book
- **THEN** reconcile virtual cash, unsettled funds, holdings, fills, fees, realized and unrealized results and drawdown to the selected checkpoints
- **AND** show forecast sample counts, exclusions, errors, lesson status and tracking state separately from returns, with technical diagnostics under Advanced

#### Scenario: Incomplete prices
- **WHEN** a holding or comparable benchmark has a missing required price
- **THEN** display the gap and its effect on equity or comparison rather than invent a zero, carry a stale price forward or connect the missing chart points

### Requirement: View saved data without authority to act
The dashboard SHALL expose only authorized read-only summaries. Refresh and navigation SHALL NOT dispatch research, fetch upstream content, mutate a book, approve lessons or retry an export. Diagnostic details SHALL omit credentials, internal paths and private raw evidence.

#### Scenario: Stale refresh and restricted action
- **WHEN** a delayed response belongs to another selection or a viewer requests a write
- **THEN** discard the mismatched response, reject the write and preserve the selected book and all prior receipts

#### Scenario: Understand the display without colour
- **WHEN** the owner uses keyboard navigation on a narrow display without relying on chart colours
- **THEN** all destinations remain reachable and labelled values, directions and table alternatives communicate the same changes as the charts
