# Design

## Context

At `689ae8bfac1be3d4ead8cf6f4558eb31c7f4dae6` plus the existing uncommitted adaptive work, the [manual replay](../../../docs/local-service-api.md#manual-oil-and-currency-replay) deliberately needs no research run. Its queue callback formats an economic observation. The [journey test](../../../tests/test_ami_integrated_journey.py) later invents a separate shock and calls advisory storage itself. The normal [research path](../../../src/agentic_trading_lab/research_runs.py) freezes context but does not attach a selective plan. See [proposal.md](proposal.md) for the F2 scope.

## Goals / Non-Goals

**Goals:** One operator action per event window, a traceable link from input to output, and safe recovery at the boundary between research completion and advisory publication.

**Non-Goals:** Do not turn every replay into research, start a daemon, change the canonical decision policy, add live readers, or use the separate walk-forward sensitivity calculation to infer impacts. F1 remains independent.

## Decisions

### 1. Add a distinct operator action, not side effects on replay

Gate `POST /market/v2/event-research` behind the existing isolated replay opt-in and operator permission. Accept a normal scoped fictional research request, a registered scenario ID and a window number. Select only server-owned fixture revisions, dated relationships, fundamentals and comparison records. Reject caller-supplied shocks, findings, prices, credentials and non-fictional modes. Return a durable run/window identity and status without waiting for specialists. Keep `/market/v2/start` and `/market/v2/replay` compatible.

Reuse the bounded manual executor and existing run controls. Reserve a distinct connected run identity; ordinary starts, replay steps or book advancement cannot reuse it to bypass coordination. A later window requires the original run and preceding receipt. Run controls govern the entire sequence, including pending publication after specialist completion. Neither startup nor polling initiates processing.

### 2. Derive the shock from the accepted evidence

```text
operator -> reserve scope -> submit journal event and bounded work
         -> eligible window -> exposure and selection -> frozen specialist plan
         -> offline supervisor and critic -> saved advisory -> read-only view
```

Use the existing journal admission and work queue with a dedicated connected scope. The worker returns a versioned reference to the eligible event and comparison, not a display string or free-form model interpretation. Retain the original source, revision, hash, observation and delivery timestamps. Use aware UTC internally and IST for window selection. Keep simulated eligibility time independent of elapsed worker deadlines.

For the first fixture, compare oil index 107.5 to an earlier eligible 100 in the same series and units. Calculate signed percentage change against that reference; pass direction and absolute magnitude to `EventShock.from_market_event`. A correction replaces the numerator, not the reference. A flat series produces a visible no-change result, not a fabricated direction. Block missing, disputed, non-positive reference or mismatched inputs. Keep this fixture separate from the legacy oil index scenario.

### 3. Reuse one supervisor, not independent agent services

Freeze the morning snapshot and eligible evidence once. Attach `attach_selective_plan` before the first specialist checkpoint using the matched holdings, event, relationships and evidence window. Persist the planned questions, selection reasons and versioned inputs with the investigation. Reuse `supervise` with the offline reader, five mandatory branches, relevant exposure/governance/supply-chain questions, and one critic recheck. Hold no database connection during reader calls. Keep the 20-name selection cap, separate held-risk review and two-investigation limit.

Build the advisory from the resulting frozen run, verified supplemental findings and matching exposure report. Do not publish a successful assessment for a blocked investigation. For a later correction, recompute only the dated impact explanation against the same morning screen and decision. Keep the later journal window ID separate from the run snapshot hash, link the predecessor and label previously frozen specialist findings by time. Never insert later evidence into morning questions or recompute a trade.

### 4. Persist progress separately from the economic book

Use one additive, checksum-tracked migration for scoped event-research links and append-only stage receipts. Bind experiment, book, run, scenario version and window to the canonical request digest, event revision, work identity, journal window, frozen snapshot, control generation and resulting assessment ID as they become available. Enforce uniqueness per run/window/stage; identical input returns the saved result, changed input conflicts. Only the checkpoint role writes research receipts; ingestion retains journal duties and viewers read curated summaries.

Keep existing transaction boundaries between roles. Reserve the request before dispatch. On interruption, re-submit the same work key and reconcile any already published queue result. The queue's lease and generation checks protect work publication; a finished queue item is not a finished investigation. Check the run generation under lock for each research checkpoint. In the final checkpoint transaction, verify control state, original deadline for unfinished work, frozen evidence identity and predecessor, then append the advisory and its completion receipt together. Extract a transaction-aware advisory insert from the existing idempotent writer rather than nesting independent commits.

On explicit retry, check completed receipts first, resume only missing stages and preserve spent rechecks. A saved specialist verdict without a receipt resumes publication, not specialist dispatch. Pause or cancellation prevents a late write; cancellation is terminal. Keep overload retryable and exhausted attempts or deadlines visible. Ordinary research completion must not mark a connected run complete prematurely.

### 5. Read advisory time independently of portfolio time

The current investor projection requires a portfolio checkpoint for non-morning selections. Expose a scoped, read-only event-research timeline through the existing viewer boundary and fixed relay, rather than manufacturing a portfolio step. Show the saved stage, source references, affected companies, unknowns, critic outcome, original decision reference and linked revisions in AI Research. Filter by experiment, book, run and selected cutoff. Never include raw excerpts, secrets or operator controls. Display portfolio information only at its actual checkpoint time.

## Risks / Trade-offs

- [Results appear complete too early] -> Test interruption between queue completion, specialist checkpoint and advisory commit, including lost acknowledgements.
- [Concurrent controls and late workers] -> Recheck durable generations at publication, not only before dispatch; test a delayed response after cancellation.
- [Fixture-specific integration appears general] -> Vary the eligible observation and reverse its sign in a second registered test case. Prove the displayed result follows the journal, not a hardcoded narrative.
- [Uncommitted dependencies move] -> Confirm the working baseline before implementation. Keep this change additive to the existing adaptive research work and re-run legacy acceptance cases.

## Migration Plan

Apply the new migration twice on a disposable PostgreSQL cluster, verify checksums and restricted grants, then enable the opt-in exercise only in an isolated fictional test environment. Verify with external networking blocked. To roll back, disable connected admission, cancel pending connected work through operator controls and return to the previous application paths. Preserve all receipts and applied migrations.
