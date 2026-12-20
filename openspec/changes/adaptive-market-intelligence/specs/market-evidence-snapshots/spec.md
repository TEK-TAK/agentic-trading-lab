# Spec Delta

## ADDED Requirements

### Requirement: Report observed readiness rather than infer it from configuration
For each source and processing destination the lab SHALL distinguish configuration, authentication evidence, permission, observed delivery, freshness and failures. Readiness SHALL be derived from scoped, dated evidence and declared freshness limits, never solely from a file, setting, registered model or past success.

#### Scenario: Configuration without observations
- **WHEN** a token path is configured or a collector is installed without a verified successful delivery
- **THEN** show the configuration and unverified delivery separately, never assert account verification or feed readiness, and expose no credentials or paths
- **AND** a status read makes no provider request and starts no collection

#### Scenario: A previously verified feed goes stale
- **WHEN** the last valid delivery reaches the freshness limit or a later check fails
- **THEN** show stale or failed status, evidence timestamp, age and sanitized reason; retain the prior success as history only
- **AND** missing required evidence prevents affected entries while optional gaps and eligible exit reviews remain visible

### Requirement: Bind each requested use to independent source permission
The lab SHALL check effective grants and prohibitions for each contributing source, revision, purpose and destination before processing. A caller flag, embedding selection, inferred terms hash or batch grant SHALL NOT authorize other inputs. Missing, revoked, expired or conflicting rights SHALL block the requested operation before transmission or persistence of restricted content.

#### Scenario: One passage lacks permission
- **WHEN** an otherwise eligible request mixes permitted fictional excerpts with one passage or lesson lacking destination permission
- **THEN** block the full outbound operation before any network call, without substituting another route or writing partial embeddings
- **AND** an independently permitted local-only operation remains possible

### Requirement: Require replayable adapter evidence
Provider-neutral inputs SHALL preserve listing identity, venue, units, interval, opening semantics, calendar, provenance, revision and independently evidenced availability. Import time and estimated publication times SHALL remain distinct from actual receipt. Unknown historical availability SHALL NOT qualify for a decision or training label.

#### Scenario: A scheduled publication is delayed
- **WHEN** a fictional weekly release is delayed by a holiday and only its expected publication or a later revised file is known
- **THEN** mark it exploratory and exclude it at the morning cutoff until the relevant vintage, publication and receipt are established

#### Scenario: Alternate adapters and retries
- **WHEN** two fixture adapters deliver equivalent listing observations using different provider keys, then one retries a window
- **THEN** normalized economic values agree, each source retains distinct provenance, and the retry creates no duplicate observations
- **AND** an unknown opening definition or incompatible response shape is quarantined rather than used for a simulated fill
