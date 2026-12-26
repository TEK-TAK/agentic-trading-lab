# swing-book

## ADDED Requirements

### Requirement: Plans are complete and cannot set size or limits
A plan SHALL contain exactly an ID, exchange, symbol, decision date, last entry
date, last exit date, entry limit, stop loss, target and reason. Prices SHALL be
exact paise with stop below entry and entry below target.

#### Scenario: Plan tries to set its share count
- **WHEN** a plan contains a quantity or any unknown field
- **THEN** it is refused and nothing is saved

### Requirement: Fixed code sizes or rejects every plan
The worker SHALL use the policy saved when the book opened. It SHALL choose the
largest whole share count within the planned-loss, position and unreserved-cash
limits, including charges and stop slippage. It SHALL save rejections with a reason.

#### Scenario: One percent risk
- **GIVEN** INR 100,000, 1% risk, no charges and a full-size position limit
- **WHEN** a plan has a INR 500 entry and a INR 490 stop
- **THEN** 100 shares are accepted

#### Scenario: Book reached its largest allowed fall
- **WHEN** equity at a session close is 10% below its peak under the default policy
- **THEN** waiting orders are cancelled and later plans are rejected
- **AND** open positions keep their stops, targets and exit dates

### Requirement: Fills never use future prices or favourable guesses
An order SHALL be eligible only in sessions after its decision date and up to its
last entry date. Unclear daily-price cases SHALL be settled against the trade.

#### Scenario: Price only touches the limit
- **WHEN** a session opens above the entry limit and its low equals the limit
- **THEN** the order does not fill

#### Scenario: Price gaps below the stop
- **WHEN** a held share opens below its stop
- **THEN** it is sold at the open less slippage, even if the loss exceeds the plan

#### Scenario: One session reaches both stop and target
- **WHEN** neither was reached at the open
- **THEN** the stop is used

### Requirement: Book history is durable and safe to retry
PostgreSQL SHALL store each action as append-only events, saved all together or not
at all. Balances and positions SHALL be rebuilt from those events. Each session
SHALL record a hash of the prices it used.

#### Scenario: Same session is sent twice
- **WHEN** the prices are identical
- **THEN** the saved events are returned and nothing is added
- **AND** different prices for that session are refused

#### Scenario: A needed price is missing
- **WHEN** a held share or eligible order has no price for the session
- **THEN** the session is refused and nothing is saved
