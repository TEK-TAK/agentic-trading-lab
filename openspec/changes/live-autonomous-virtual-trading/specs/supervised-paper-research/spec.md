# Spec Delta

## ADDED Requirements

### Requirement: Plan horizon-tagged virtual books across dynamic NSE and BSE ISIN shortlists
A `multi_position_v1` virtual book bound to `historical` or `forward_paper` data SHALL accept dynamic NSE and BSE ISIN shortlists produced by the market-wide discovery stage, carrying each position's and reservation's declared horizon, stop-review rule, and active strategy version. Original fictional single-position and multi-position books SHALL remain byte-reproducible without conversion.

#### Scenario: Dynamic NSE and BSE shortlist plans alongside untouched legacy fictional books
- **GIVEN** an authorized `forward_paper` book receiving a dynamic NSE and BSE shortlist with calibrated net-return estimates and verified specialist findings
- **WHEN** the portfolio planner evaluates open holdings and ranked candidates at the cutoff
- **THEN** review held exits first, reserve settled INR for qualifying ISINs within issuer, sector, joint-factor, and drawdown limits, and leave all existing fictional book receipts unchanged

#### Scenario: Missing mark or unresolved split on a real-market ISIN blocks entry but preserves exit review
- **WHEN** a shortlisted or held NSE or BSE equity has a missing current mark or an unresolved corporate split at the cutoff
- **THEN** block any new purchase of that equity, avoid valuing the unpriced holding at zero, and retain mandatory exit eligibility once an executable quote arrives

### Requirement: Expose the stock analysis table, virtual blotter, and live P&L projections read-only
The read-only viewer API and dashboard SHALL expose the per-cutoff multi-aspect stock analysis table, horizon and cost breakdown, autonomous revalidation receipts, virtual BUY, REDUCE, and EXIT fill blotter, settled versus unsettled cash, and cumulative fees without granting mutation or provider-dispatch authority to viewer callers.

#### Scenario: Viewer inspects stock analysis table and virtual fills without write authority
- **GIVEN** a `forward_paper` virtual book with committed stock analysis rows, one `decline_stale` receipt, and one simulated `BUY` fill
- **WHEN** the viewer queries the summary endpoints and attempts a mutation route
- **THEN** return the dated stock analysis table, stale-work reason, fill charges, and virtual P&L on read routes, and reject the mutation attempt with HTTP 403
