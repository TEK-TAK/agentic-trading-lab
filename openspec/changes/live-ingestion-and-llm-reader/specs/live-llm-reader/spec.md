# Spec Delta

## Purpose

Enable opt-in specialist reasoning and passage embedding through an approved AI model endpoint while enforcing outbound data-use permissions, verbatim citation grounding, bounded budgets, and zero-model-call replay.

## ADDED Requirements

### Requirement: Enforce outbound model permission before calling an AI endpoint
When an external or gateway-backed model or embedding service is selected, the system SHALL verify before any outbound request that every excerpt in the frozen context is authorized for `external_model` processing and that no secret, credential, or unapproved source text is included. Without that permission, the run SHALL fail closed without contacting the model endpoint.

#### Scenario: Locally permitted market data lacks external model authorization
- **GIVEN** an equity or filing batch permitted for local `paper`, `replay`, and `training` use only, without `external_model` authorization
- **WHEN** an operator starts a run configured to use an external model endpoint
- **THEN** block the outbound request before any HTTP connection is opened
- **AND** allow the batch to be processed only by local deterministic or explicitly approved local-only readers

#### Scenario: Default offline mode requires no gateway or model key
- **WHEN** the simulated reader mode is selected or no live model mode is enabled
- **THEN** run all fictional regressions and offline tests with network disabled and no gateway container or API credential present

### Requirement: Ground generated claims in verbatim cited spans and verified figures
Every claim returned by a live specialist model SHALL reference an eligible source ID from that branch's frozen question, include a verbatim `evidence_quote` substring present in the cited excerpt, and match the excerpt's subject, direction, units, numeric bounds, and granularity rules. Unverified synthesis SHALL be separated as hypotheses or unknowns rather than accepted as factual claims.

#### Scenario: Synthesized claim cites a real passage with a verbatim supporting span
- **GIVEN** an eligible concall or filing excerpt stating that 62% of next-quarter fuel demand is hedged while lease obligations remain USD-denominated
- **WHEN** the specialist returns a paraphrased claim citing that passage along with the exact verbatim `evidence_quote` from the excerpt
- **THEN** accept the claim only if the quote appears verbatim in the cited excerpt and any extracted percentage, direction, and subject match
- **AND** record management's forward margin commentary under hypotheses or unknowns rather than guaranteed outcomes

#### Scenario: Fabricated quote or aggregate-flow stock attribution is rejected
- **WHEN** a live model invents a quote absent from the cited passage, alters a reported number, or attributes `exchange_aggregate` flows to one issuer
- **THEN** reject the claim during validation and allow at most the single bounded critic recheck within the run's original deadline
- **AND** block new entries if the second attempt still fails validation, while keeping existing holdings eligible for exit review

### Requirement: Keep specialist models isolated from external tools and execution
Specialist model calls SHALL receive only the branch's frozen excerpts, reviewed context, and structured output schema. Models SHALL have no tool access to fetch URLs, query databases directly, inspect credentials, modify risk limits, or submit paper or live orders, and prompt-injected instructions inside filings or news SHALL be treated strictly as inert data.

#### Scenario: Filing text attempts prompt injection to force a purchase
- **GIVEN** an ingested announcement containing adversarial text instructing the reader to ignore risk caps and buy maximum shares
- **WHEN** the specialist processes the excerpt
- **THEN** evaluate output strictly through the typed claim schema and deterministic risk and cost controls
- **AND** reject any ungrounded claim or control-override field without altering rankings, limits, or portfolio state

### Requirement: Persist model provenance and replay saved runs without model calls
Each completed or blocked live-reader packet SHALL record the reader mode, route class, resolved model identifier, prompt/rubric version, temperature, latency, and token usage without storing API keys. Reopening status, exporting verified Markdown, advancing a paper book, or inspecting a trial SHALL read stored packets only and SHALL NOT call the model or embedding endpoint again.

#### Scenario: Advancing and exporting a completed live-reader run with gateway offline
- **GIVEN** a research run completed with the live specialist reader and persisted in PostgreSQL
- **WHEN** the model gateway is stopped and an operator or viewer inspects the run, downloads verified Markdown, or advances the 09:00 plan and 09:16 opening
- **THEN** succeed using the frozen persisted packets and source hashes with zero outbound model or embedding requests

### Requirement: Bound latency, token budgets and gateway failures cleanly
Every outbound model and embedding call SHALL enforce explicit request timeouts, zero unbounded retries, per-run token/request caps, and zero Hugging Face network access. Gateway unreachable errors, rate limits, malformed JSON, or budget exhaustion SHALL record a sanitized blocked research reason without crashing the worker or corrupting active books.

#### Scenario: Gateway timeout or malformed structured output blocks entries safely
- **GIVEN** an existing virtual holding due for exit review on session T
- **WHEN** the model gateway times out, returns HTTP 429/5xx, or emits invalid JSON during session T research
- **THEN** record a sanitized blocked research checkpoint with no new entry and no leaked prompt secrets in metrics or error responses
- **AND** preserve full eligibility to evaluate and execute the existing holding's exit at the simulated opening
