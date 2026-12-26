# Spec Delta

## ADDED Requirements

### Requirement: Require reconciled historical warm-up calibration before arming forward virtual trading
Before an operator arms a `forward_paper` virtual trading book, the system SHALL verify a completed `historical` warm-up evaluation covering the strategy's training and calibration window across authorized NSE and BSE instruments, benchmark series, corporate actions, and Indian fee schedules with zero unexplained session gaps. Missing or failed warm-up calibration SHALL block arming.

#### Scenario: Forward virtual book refuses arming when warm-up calibration is absent or incomplete
- **GIVEN** a newly registered `forward_paper` mission whose active strategy lacks a reconciled `historical` warm-up receipt or has unresolved split gaps
- **WHEN** an operator attempts to arm autonomous virtual execution
- **THEN** reject the arming request with the missing warm-up or data-integrity reason and record zero virtual reservations or fills

### Requirement: Score settled forward virtual trades and counterfactual skips continuously
As real-market observation windows settle for each declared horizon, the system SHALL score every executed virtual trade and every skipped, declined, or risk-vetoed shortlist candidate once net of simulated Indian statutory charges against cash and an investable market benchmark. Counterfactual evaluations SHALL never create virtual cash movements or position rows.

#### Scenario: Settled session scores both a filled virtual buy and a skipped winner once
- **GIVEN** a `forward_paper` session with one filled `BUY` and one shortlisted `SKIP` whose horizon target opens have now settled
- **WHEN** the post-settlement skill scorer runs and is subsequently retried
- **THEN** record paired Brier calibration, net-of-cost book return, and counterfactual net-of-cost missed-opportunity metrics once, leaving virtual cash and share balances untouched

### Requirement: Autonomously promote winning challengers under objective mathematical gates with auto-rollback
Recurring regime or sector forecast misses SHALL generate deduplicated Challenger trials comparing candidate features, bandit weights, numerical or reinforcement models, or specialist prompts against the active Champion on identical unseen dates and cost schedules. A Challenger SHALL automatically promote into `active_champion_bindings` when all objective promotion criteria pass (`min_settled_trades >= 30`, net-of-cost return > Champion, positive Deflated Sharpe Ratio `DSR > 0`, Brier calibration `<=` Champion, and max drawdown within cap), while preserving `r2p_review` human override and automatically rolling back to the prior Champion if live rolling drawdown or slippage drift breaches safety thresholds.

#### Scenario: Challenger passing objective promotion criteria auto-promotes and later auto-rolls back on live drift
- **GIVEN** a Challenger strategy evaluated over `>= 30` settled unseen outcomes that beats the active Champion net of Indian charges with positive `DSR`, calibrated Brier error, and bounded drawdown
- **WHEN** the nightly autonomous skill arena runs
- **THEN** append a new `active_champion_bindings` generation activating the Challenger automatically without altering owner-locked risk ceilings, and automatically revert to the prior Champion if subsequent live rolling drawdown or slippage drift exceeds configured thresholds

#### Scenario: Underperforming or low-sample challenger is retained as non-active history
- **GIVEN** a Challenger trial with `< 30` settled trades, negative `DSR`, or net-of-cost return at or below the active Champion
- **WHEN** the autonomous skill arena evaluates promotion gates
- **THEN** retain the current Champion binding and archive the Challenger evaluation receipt without activation
