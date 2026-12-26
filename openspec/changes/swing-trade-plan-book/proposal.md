# Swing trade plan and paper book

## Why

The worker can only settle a finished round trip whose buy and sell prices are
typed in. The owner wants agents to choose an entry, exit and stop loss for swing
trades on NSE and BSE. That first needs a fixed plan format, a risk check that
agents cannot bypass, and a book that holds positions across sessions.

## What Changes

- Add a long-only trade plan: entry limit, stop loss, target, dates and reason.
- Add a fixed risk check that chooses the share count or rejects the plan.
- Add an append-only paper book with open positions, waiting orders and a running balance.
- Settle entries, stops, targets, price gaps, expiry and time exits on daily prices.

## Capabilities

### New Capabilities
- `swing-book`: size, hold and exit long-only swing trades on paper.

### Modified Capabilities
- None. The Milestone 1 round trip and its tables are unchanged.

## Impact

Adds migration `0008`, three modules, a fictional CLI example and tests. It stays
paper-only, uses fictional prices and connects no provider, broker or AI model.
Out of scope: agents, real prices, dated charges, holidays, price bands, corporate
actions, T+1 settlement, short selling, intraday trading and live orders.
