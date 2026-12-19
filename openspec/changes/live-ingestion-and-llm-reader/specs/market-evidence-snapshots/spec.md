# Spec Delta

## MODIFIED Requirements

### Requirement: Separate permission from technical availability
The lab SHALL identify each input as fictional or historical and require an explicit, unexpired authorization covering every requested purpose—including local storage, simulation, training, and separate external-model transmission—before admitting non-fictional content. Every view and export SHALL identify the data class, actual coverage, and reader mode.

#### Scenario: A key is not a licence
- **GIVEN** a proposed source permits viewing but storage, training or simulation permission is missing, expired or unknown
- **WHEN** a replay requiring those uses is requested
- **THEN** show the missing or prohibited uses without reading the payload, contacting a provider or creating a book
- **AND** local permissions never imply permission for external processing

#### Scenario: No disguised fallback
- **WHEN** a historical run is requested without historical mode enabled or without a matching authorized historical batch
- **THEN** refuse the run with an explicit reason and do not substitute fictional fixtures
- **AND** mixed fictional and historical inputs cannot share a book or produce a historical score

#### Scenario: Authorized historical snapshot is admitted in an isolated historical book
- **GIVEN** historical mode is enabled and an unexpired authorization manifest grants `paper` and `replay` for all four required input families
- **WHEN** a fresh historical book requests that registered batch at 09:00 Asia/Kolkata
- **THEN** admit the snapshot with `data_class="historical"` and preserve all Stage 1 fictional receipts unchanged in fictional books

## ADDED Requirements

### Requirement: Support versioned passage embeddings alongside synthetic fixtures
Secondary memory SHALL store passage embeddings tagged with an explicit `vector_version` and dimension, and vector similarity search SHALL compare only passages matching the requested `vector_version` after applying all point-in-time, scope, and permission filters.

#### Scenario: Real embeddings and three-dimensional test vectors never mix
- **GIVEN** stored passages indexed under `d1-synthetic-v1` alongside historical passages indexed under an approved production `vector_version`
- **WHEN** a retrieval request specifies one `vector_version` and matching query vector
- **THEN** rank only eligible passages carrying that exact `vector_version` and fuse them with full-text ranks
- **AND** reject a query vector whose dimension does not match the declared `vector_version`
