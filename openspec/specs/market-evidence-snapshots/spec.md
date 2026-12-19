# market-evidence-snapshots Specification

## Purpose

Identify exactly which companies, prices and evidence were available for an Indian equity paper decision, and prevent software demonstrations from being presented as historical results.

## Requirements

### Requirement: Separate permission from technical availability
The lab SHALL identify each input as fictional or historical and require a current authorization for each requested use before admitting non-fictional content. Historical processing SHALL remain disabled in this delivery. Every view and export SHALL identify the data class, actual coverage and reader mode.

#### Scenario: A key is not a licence
- **GIVEN** a proposed source permits viewing but storage, training or simulation permission is missing, expired or unknown
- **WHEN** a replay requiring those uses is requested
- **THEN** show the missing or prohibited uses without reading the payload, contacting a provider or creating a book
- **AND** local permissions never imply permission for external processing

#### Scenario: No disguised fallback
- **WHEN** a historical run is requested, even with a complete example authorization record
- **THEN** report that historical processing is not enabled and do not substitute fixtures
- **AND** mixed fictional and historical inputs cannot produce a historical score

### Requirement: Declare four families of read-only evidence
Each snapshot SHALL state the source, version, required coverage, subject scope, granularity and gaps for market conditions, company disclosures, participant activity and macro releases. A run SHALL read an immutable version. Adding a new fixture pack SHALL NOT change existing snapshots or receipts.

#### Scenario: An aggregate flow does not identify a buyer of one share
- **WHEN** the V2 fictional exchange aggregate reports INR 1,850 crore of net foreign portfolio buying
- **THEN** make it available only as market-wide context, not as an issuer-specific purchase or evidence of a named buyer
- **AND** preserve its provisional status, period and publication time separately from any stock-specific disclosure

#### Scenario: A previously frozen batch is reused
- **WHEN** a later pack adds market restrictions, disclosures or revisions
- **THEN** a reader cannot edit, delete or replace the original evidence and replaying the original version yields the same 27 fictional receipts
- **AND** absent required coverage blocks affected entries while optional gaps remain visible

### Requirement: Reconstruct the market that existed on the chosen date
The snapshot SHALL preserve distinct listing, security and issuer identities, venue and symbol validity, source scope, calendar version and as-of membership. It SHALL report counts, exclusions, peer coverage and unknowns before selecting a candidate.

#### Scenario: A dual listing, a rename and a later delisting
- **GIVEN** two listings for one share, another class of that issuer, a later symbol change and a company delisted after the requested session
- **WHEN** the lab reconstructs the earlier universe
- **THEN** retain both venues, count the dual-listed share once, keep distinct classes separate and include the then-listed company
- **AND** select only an eligible venue using prior liquidity and the declared tie-breaker, never the later return

#### Scenario: A watchlist is not an exchange
- **WHEN** historical membership, a comparable sector benchmark or a peer group is incomplete
- **THEN** label the sample and denominator actually known, state missing comparisons and never claim full NSE/BSE coverage
- **AND** retain existing holdings for exit review even when excluded from new entries

#### Scenario: A surveillance restriction is not a suspension
- **GIVEN** an eligible 08:15 IST circular placing a held listing under ASM stage 4 or GSM in the V2 fictional policy
- **WHEN** the lab screens at 09:00 IST
- **THEN** exclude new purchases with the reason "surveillance restriction", distinct from suspension
- **AND** still review an existing exit under the applicable trading, price-band and liquidity rules without guaranteeing a fill

### Requirement: Validate comparable observations
The lab SHALL require a declared session calendar, currency, opening-price meaning, price and volume validity, adjustment history and explicit gap classification. It SHALL distinguish non-sessions, missing observations and conflicts from zero returns.

#### Scenario: Reject unusable observations
- **WHEN** a batch has duplicate keys, invalid price ranges, negative volume, unexplained gaps or an unresolved corporate action
- **THEN** quarantine the affected records with source and reason, exclude them from ranking and scoring and block entries missing mandatory inputs
- **AND** a holiday is not a failed quote, and an unresolved split cannot become a measured loss

#### Scenario: A two-for-one split changes units, not wealth
- **GIVEN** raw prices of INR 500 before and INR 250 after a possible two-for-one split
- **WHEN** an approved factor is unavailable at the cutoff
- **THEN** quarantine the affected comparison as "unresolved corporate action"; neither score a 50% loss nor treat the drop as a bargain
- **WHEN** the split is instead known and effective strictly before the cutoff
- **THEN** preserve raw fill prices, compare adjusted history and apply the event once to double units and halve per-share basis without changing total basis
- **AND** replaying the event or retrying a step does not apply it twice or introduce trading cash flow

#### Scenario: Minimum evidence for a future historical pilot
- **WHEN** assessing readiness for a separately authorized, fixed-sample historical pilot
- **THEN** require one month of reconciled observations for at least one NSE and one BSE listing, plus the model's earlier warm-up sessions
- **AND** require independent permitted reference checks, declared costs, no unexplained gaps or duplicate keys and tests for split, rename and delisting handling
- **AND** passing this engineering check does not establish predictive skill or enable collection

### Requirement: Freeze only eligible information
The lab SHALL freeze source IDs, hashes, rights, revision lineage and effective dates at 09:00 Asia/Kolkata. Publication, receipt, availability and any supplied settlement time SHALL be strictly earlier than the cutoff. Unknown availability or missing required settlement SHALL exclude the item. Documented historical availability and delay assumptions SHALL remain distinct from observation and later import dates.

#### Scenario: A correction cannot travel back in time
- **GIVEN** a permitted filing available at 08:40, another item at 09:00 and a correction available at 09:04
- **WHEN** the 09:00 snapshot is frozen
- **THEN** include only the earlier eligible revision, preserving duplicate publication provenance without counting a fact twice
- **AND** later revisions can affect a later eligible snapshot but not alter the earlier one

#### Scenario: Yesterday's exchange rate is released this afternoon
- **GIVEN** a fictional USD/INR observation dated 16 December 2026 first published at 13:30 IST on the 17th
- **WHEN** comparing the 09:00 snapshots on the 17th and 18th
- **THEN** exclude the rate on the 17th and admit it on the 18th only if its eligible vintage, receipt and availability are established before that cutoff
- **AND** an observation date alone cannot qualify a release or its revision

#### Scenario: Settlement is checked for every evidence type
- **WHEN** an otherwise eligible item has a settlement time exactly at 09:00 or later, or requires settlement without confirmation
- **THEN** exclude it even when labelled as a note rather than a case
- **AND** an ordinary note requiring no settlement remains eligible without a settlement time

#### Scenario: The same observations produce the same identity
- **WHEN** identical authorized inputs arrive in a different row order
- **THEN** the canonical snapshot identity stays the same
- **AND** a changed eligible revision, universe, calendar or delay assumption yields a different identity
- **AND** changing a later opening price cannot affect the earlier identity

### Requirement: Retrieve evidence as of the decision
The secondary memory SHALL filter by approval, role, authorized batch, explicit subject scope, horizon, revision, time and settlement before text or vector ranking and result limits. Only explicitly shared fixtures or the current experiment's evidence may qualify; prior cases and lessons SHALL also match the book. Each result SHALL identify its source and version. Drafts, current vault results and synthetic similarity are not historical evidence.

#### Scenario: Perfect but ineligible matches cannot crowd out an eligible passage
- **GIVEN** three exact vector matches, respectively unapproved, available at 09:04 and belonging to another experiment, plus a less similar eligible passage
- **WHEN** a 09:00 query requests one result using text, synthetic vector or combined ranking
- **THEN** return the eligible passage, never any of the three excluded matches, with the same eligible ranks as if those matches were absent
- **AND** a sibling book's outcome cannot become shared evidence by omitting its scope

#### Scenario: Prior experience includes contrary evidence
- **GIVEN** a prior one-session forecast whose result became known at 09:16 IST on 18 December
- **WHEN** researching at 09:00 on the 18th and again at 09:00 on the 21st
- **THEN** exclude it on the 18th and allow it on the 21st only if all other eligibility checks pass
- **AND** distinguish an eligible skipped forecast from a completed trade and exclude unresolved holdings as settled trading cases

#### Scenario: Empty result and failed search are different
- **WHEN** no eligible case exists for a first run
- **THEN** record zero matches, not fabricated evidence
- **WHEN** the store cannot be read or its frozen evidence conflicts with the request
- **THEN** surface the failure and do not advance the book
