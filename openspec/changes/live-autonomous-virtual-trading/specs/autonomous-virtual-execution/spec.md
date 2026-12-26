# Spec Delta

## Purpose

Govern live exchange-status verification, rolling `<= decision_ts` (`now_ist`) market-clock scheduling, post-downtime revalidation of pending work, and staged autonomous BUY, REDUCE, and EXIT execution (`forward_paper` -> `shadow_live` -> `live_broker` OMS) under immutable pre-trade risk controls and 30-second broker reconciliation.

## ADDED Requirements

### Requirement: Revalidate pending mission work against live market status after downtime
Before executing any queued mission item or resuming after worker downtime, the system SHALL check current exchange status, trading-session and holiday validity, quote freshness, and price drift since the item was queued. It SHALL deterministically classify each pending item as `accept`, `re_evaluate`, or `decline_stale` with an auditable receipt rather than replaying stale decisions blindly.

#### Scenario: Pending buy setup expires or drifts while the worker was offline
- **GIVEN** a pending entry candidate queued during an earlier window and a worker restart after the stock price has moved past its valid entry band or the session has closed
- **WHEN** the armed mission wakes up and runs stale-work revalidation
- **THEN** mark the closed-session or invalidated item `decline_stale` or `re_evaluate` with the observed market status and price drift, execute zero virtual fills from the stale plan, and avoid duplicate receipts on retry

#### Scenario: Valid setup within freshness and price bounds proceeds once
- **GIVEN** an armed mission with a pending item whose exchange is open, quote receipt is within the freshness window, and live price remains inside the planned band
- **WHEN** revalidation runs at the execution instant
- **THEN** record `accept` once and advance the item to independent risk and virtual execution checks

### Requirement: Route orders through staged L2 paper simulation and graduated live broker OMS
When an armed mission executes an accepted proposal, the execution router SHALL process mandatory `EXIT` and `REDUCE` reviews on held positions before any new `BUY`, enforce settled `T+1` cash/margin and hard risk ceilings, and route orders according to `execution_mode`: `forward_paper` and `shadow_live` SHALL simulate fills against real-time L2 quotes with volume slippage and dated Indian statutory fees (blocking order-capable tokens in research/paper containers), whereas `live_broker` SHALL unlock only when paper graduation KPIs pass, SEBI static egress IP is verified, `< 10 OPS` rate limiting is active, and 30-second broker position/margin reconciliation plus emergency flatten kill-switch are enabled.

#### Scenario: Held position exit executes first while unsettled proceeds stay locked for T+1
- **GIVEN** an open holding due for `EXIT`, settled cash below a new entry's reserve, and a newly proposed `BUY` on the same NSE session
- **WHEN** the autonomous execution cycle runs against live quotes
- **THEN** execute the `EXIT` fill with slippage and sell-side Indian statutory charges including depository debit, credit proceeds to unsettled `T+1` cash, and block the new `BUY` if settled cash alone cannot fund it

#### Scenario: Live broker mode fails closed without paper graduation, static IP, or under OPS burst
- **WHEN** `live_broker` mode is requested without passing graduation KPIs, without verified static egress IP, or when order dispatch exceeds `< 10` orders per second
- **THEN** block live broker transmission before socket send, record an auditable compliance/rate-limit rejection receipt, and keep research/paper containers isolated from execution credentials

#### Scenario: Broker position drift triggers protective halt during 30-second reconciliation
- **GIVEN** an active `live_broker` book whose 30-second reconciliation poll detects an unexpected share count or margin discrepancy between PostgreSQL and the broker portfolio endpoint
- **WHEN** `BrokerReconciler` evaluates the snapshot
- **THEN** persist an immutable `oms_reconciliations` drift receipt and transition the execution router to `protective_halt` blocking new `BUY` orders until reconciled

### Requirement: Operate end-to-end on one canonical four-service local runtime
The autonomous virtual trading workflow SHALL operate on a single canonical runtime comprising PostgreSQL, the standalone worker and API service, the workflow relay, and the runtime model gateway, with read-only portfolio, analysis-table, blotter, and skill projections exposed to the viewer dashboard. Optional experiment-tracking or metrics sidecars SHALL NOT block virtual risk review or ledger persistence when stopped.

#### Scenario: Autonomous virtual cycle completes without developer tools or optional sidecars
- **GIVEN** the canonical four-service runtime started with an explicitly armed virtual book and optional tracking stopped
- **WHEN** a scheduled or event-driven market window triggers screening, proposal synthesis, risk check, and virtual execution
- **THEN** persist the analysis table, decision receipt, virtual fill, updated balances, and pending tracking outbox entry atomically in PostgreSQL and serve consistent read-only projections to the dashboard
