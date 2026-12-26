# Spec Delta

## Purpose

Enable the standalone trading agent to screen the active NSE and BSE cash-equity universe, persist a multi-aspect stock analysis table with provenance, select cost-aware trading horizons, and produce cited proposals without relying on developer assistants.

## ADDED Requirements

### Requirement: Screen the active NSE and BSE cash-equity universe inside the standalone runtime
The standalone runtime SHALL evaluate the authorized NSE and BSE cash-equity universe as of an explicit Asia/Kolkata cutoff without relying on an editor or coding assistant. It SHALL record coverage counts, exclusions for suspension, surveillance, missing filings, or insufficient liquidity, and narrow eligible equities into a deterministic focus shortlist bounded by the configured model-call budget.

#### Scenario: Full-exchange universe narrows deterministically to a budget-bounded shortlist
- **GIVEN** an authorized NSE and BSE cash-equity snapshot containing liquid, illiquid, suspended, and surveillance-restricted listings before the cutoff
- **WHEN** the standalone runtime screens the universe under a declared shortlist cap
- **THEN** exclude suspended and restricted entries with explicit reasons, count dual-listed issuers once on the preferred liquid venue, and emit the identical ordered shortlist on repeat runs against the same snapshot

#### Scenario: Unauthorized or post-cutoff instrument records are rejected
- **WHEN** an instrument observation lacks an active read-only data grant or carries a receipt timestamp at or after the decision cutoff
- **THEN** exclude the record from screening, preserve its exclusion reason in the coverage summary, and perform no external fallback query

### Requirement: Persist a multi-aspect stock analysis table with point-in-time provenance
For every screened and shortlisted equity, the system SHALL persist a structured analysis row linking technicals and liquidity, reported fundamentals and shareholding, dated corporate disclosures and news, macro and supplier-factor sensitivities, settled Secondary Brain cases, and calibrated forecast estimates. Every field SHALL record its source revision and availability timestamp strictly earlier than the decision cutoff.

#### Scenario: Multi-aspect stock row distinguishes known metrics from missing disclosures
- **GIVEN** a shortlisted NSE equity with pre-cutoff candles, key ratios, shareholding, and oil-factor exposure, and a second equity missing quarterly shareholding
- **WHEN** the runtime materializes the stock analysis table for the session cutoff
- **THEN** store all verified aspects with source digests for the first equity, mark shareholding as unknown rather than zero for the second equity, and return identical rows on idempotent replay

#### Scenario: Unapproved notes or post-cutoff filings cannot populate the analysis table
- **WHEN** an unreviewed draft lesson or a corporate filing published after the cutoff matches a shortlisted issuer
- **THEN** omit the ineligible item from the issuer's analysis row and prevent it from altering any score or ranking

### Requirement: Select trading horizon and check cadence from regime and Indian cost hurdles
The system SHALL determine each candidate's decision horizon (`intraday_15m`, `swing_1_5d`, `positional_5_20d`, or `abstain`) and follow-up check cadence from observed market regime, liquidity depth, catalyst urgency, settlement rules, and estimated round-trip Indian statutory and brokerage costs. It SHALL select `abstain` whenever expected gross return does not exceed total estimated costs plus the configured safety buffer.

#### Scenario: Intraday horizon is declined when statutory costs exceed expected move
- **GIVEN** a shortlisted stock with a positive short-term signal whose expected intraday gain is INR 18 per INR 10,000 notional against INR 24 estimated round-trip charges and slippage
- **WHEN** horizon selection evaluates candidate horizons at the cutoff
- **THEN** reject the intraday entry with a negative-net cost reason and either evaluate a longer eligible horizon with positive net edge or record `abstain`

#### Scenario: Breaking material disclosure triggers event-driven risk cadence on held stock
- **GIVEN** an open virtual holding and an eligible exchange disclosure arriving during market hours
- **WHEN** the runtime classifies cadence priority
- **THEN** schedule an immediate held-position risk review ahead of new-entry screening without bypassing risk limits

### Requirement: Synthesize cited stock proposals under the standalone runtime brain
For shortlisted candidates, the system SHALL combine calibrated numerical probability and net-return estimates with cutoff-filtered Secondary Brain evidence and multi-specialist plus critic verification through the configured runtime model gateway. It SHALL emit a durable per-stock proposal (`BUY`, `HOLD`, `REDUCE`, `EXIT`, or `SKIP`) with verbatim evidence quotes, dissent, and explicit unknowns, while forbidding model outputs from directly mutating balances or risk caps.

#### Scenario: Specialist contradiction blocks a high-score numerical candidate
- **GIVEN** a shortlisted stock with a positive numerical forecast and an eligible filing disclosing an unresolved regulatory restriction cited by the critic
- **WHEN** the runtime finalizes the stock proposal
- **THEN** record the numerical estimate alongside the critic objection, emit `SKIP` for new entry, and preserve all cited provenance

#### Scenario: Runtime model gateway is unreachable during shortlist synthesis
- **WHEN** the runtime model gateway times out or refuses connection while evaluating shortlisted stocks
- **THEN** fail closed on new `BUY` proposals with an explicit gateway-unavailable status while keeping deterministic `EXIT` and `REDUCE` protection active for existing virtual holdings
