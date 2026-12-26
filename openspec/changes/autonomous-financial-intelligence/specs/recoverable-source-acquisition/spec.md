# Spec Delta

## Purpose

Defines the unified eight-group source registry and recoverable producer-to-storage-to-journal acquisition contract with durable receipts, cursor reconciliation, and per-source permission enforcement.

## ADDED Requirements

### Requirement: Declare eight source groups and separate candidate sources from enabled adapters
The source inventory SHALL map each of the eight market, company, participant, and macro groups to immutable source identities, access methods, expected cadences, permitted rights, retention limits, dependencies, and explicit unknowns. Candidate sources SHALL remain distinct from enabled adapters and SHALL NOT trigger live network probes during status reads.

#### Scenario: Inspect all eight source groups without probing providers
- **WHEN** a caller queries the source inventory as of an explicit timestamp
- **THEN** all eight groups report their registered metadata, candidate versus enabled status, explicit unknowns, and matched local storage continuity
- **AND** zero external network connections or database writes occur during the inventory read

### Requirement: Persist validated revisions, readiness receipts, and work references before advancing cursors
A permitted collection adapter SHALL validate incoming records, persist an immutable revision with content digest, record a linked readiness observation and journal event, and enqueue a bounded work reference before advancing its collection cursor. Replaying after an interruption SHALL neither lose accepted records nor advance the cursor twice.

#### Scenario: Crash between storage write and cursor advance recovers cleanly
- **GIVEN** a permitted fictional adapter writes a validated revision and journal event before an injected failure interrupts cursor commit
- **WHEN** the collection step is retried with the same inputs
- **THEN** reconcile the existing stored revision, persist at most one readiness receipt and one work reference, and advance the cursor once without duplicate effects

#### Scenario: Quarantine conflicting content under an existing revision identity
- **WHEN** an adapter delivers a payload with a different content digest for an already stored source, event, and revision key
- **THEN** quarantine the conflicting variant with its provenance, preserve the original stored revision, and do not advance the cursor past the unresolved conflict

### Requirement: Enforce strict cutoff, destination, and staleness gates during collection
Collection and assembly SHALL check per-source rights, permitted destinations, session calendars, publication, receipt, and availability timestamps before admitting records. Future records, exact-cutoff arrivals (`available_from >= cutoff`), stale observations, and prohibited destinations SHALL be rejected or excluded with explicit reasons.

#### Scenario: Reject exact-cutoff and prohibited-destination collection attempts
- **GIVEN** one record becoming available at 09:00:00 IST for a 09:00:00 IST cutoff and another lacking permission for external model transmission
- **WHEN** collection and downstream dispatch evaluate those records
- **THEN** exclude the 09:00:00 IST record from the 09:00 IST window, block external dispatch for the local-only source, and record delivery-delay and exclusion counts in the quality report

### Requirement: Collect historical cash-equity candles independently of the model gateway
The operator SHALL be able to select an approved historical candle source explicitly, starting with Angel One SmartAPI and retaining Upstox as an alternative. Both SHALL return comparable dated candle fields with distinct provenance. Collection SHALL NOT depend on AI inference, place orders, or silently switch accounts, providers or data classes.

#### Scenario: Compare the same security across sources
- **GIVEN** independently verified venue, ISIN, session, interval, instrument mapping and rights for each source
- **WHEN** matching observations arrive through different provider formats with the AI gateway stopped
- **THEN** reconcile INR open, high, low, close, volume in shares, interval boundaries and opening basis; retain distinct provider keys, revisions, authorization references and receipt times
- **AND** a missing mapping, ambiguous unit, expired permission or unverified adjustment blocks affected use rather than substituting another feed

#### Scenario: Explicit switch after a delivery gap
- **WHEN** the selected broker fails and the operator requests another authorized source
- **THEN** preserve the original cursor and evidence, start a separate source batch, check overlapping sessions and classify missing or conflicting observations before admitting new data
- **AND** unavailable or inconsistent evidence cannot create a new entry, overwrite an existing decision or make an outage look like a zero return

### Requirement: Support isolated read-only public-internet dry-run collection into a separate store
Only in a separately authorized environment SHALL an explicit dry run collect permitted disclosures and macro releases over HTTPS into a dedicated store with SHA-256 receipts and cursor tracking. Storage, display, Markdown export and external model use SHALL each require applicable rights. Default automated tests SHALL remain offline and active deployments untouched.

#### Scenario: Public BSE and macro dry run persists receipts in an isolated store
- **GIVEN** an isolated dry-run database, verified collection, retention and Markdown export rights, and explicit owner invocation
- **WHEN** the collector fetches public corporate announcements and macro releases over HTTPS
- **THEN** validate and persist each revision, SHA-256 digest, readiness receipt, and Markdown summary in the isolated dry-run target while leaving active paper books untouched

#### Scenario: A reachable service does not provide usable evidence
- **WHEN** the endpoint returns a login page, empty data, stale content or an unsupported schema
- **THEN** report the observed result without a successful collection receipt, fabricated record or cursor advance

