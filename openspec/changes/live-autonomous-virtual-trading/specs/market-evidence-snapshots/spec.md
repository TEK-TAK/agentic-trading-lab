# Spec Delta

## MODIFIED Requirements

### Requirement: Separate permission from technical availability
The lab SHALL identify each input and book scope as `fictional`, `historical`, `forward_paper`, `shadow_live`, or `live_broker` and require an active, non-expired authorization for each requested use and destination before admitting non-fictional content or routing live orders. Providers prohibiting virtual trading SHALL be rejected for virtual/shadow modes, and research/ingestion containers SHALL remain isolated from `live_execution` order credentials. Every view and export SHALL identify the data class, execution mode, actual coverage, rolling `<= decision_ts` cutoff, and reader mode.

#### Scenario: A key is not a licence
- **GIVEN** a proposed source permits viewing but storage, training or simulation permission is missing, expired, prohibited for virtual trading, or unknown
- **WHEN** a historical warm-up or forward virtual run requiring those uses is requested
- **THEN** show the missing or prohibited uses without reading the payload, contacting a provider or creating a book
- **AND** local permissions never imply permission for external model processing

#### Scenario: No disguised fallback
- **WHEN** a `historical` or `forward_paper` run lacks valid source authorization or encounters missing real-market observations
- **THEN** fail closed or report the missing coverage explicitly and never substitute fictional fixtures
- **AND** mixed `fictional`, `historical`, and `forward_paper` inputs cannot share a book or produce a combined score

#### Scenario: Authorized read-only market feed admits historical and forward virtual snapshots
- **GIVEN** an active owner-recorded read-only authorization covering storage, research, and private virtual simulation with live orders prohibited
- **WHEN** a `historical` warm-up or `forward_paper` snapshot is requested and validated
- **THEN** admit eligible pre-cutoff observations under that exact data class with provenance and reader mode preserved
