-- A replay is an isolated exercise, not a new trading book or a ledger event.
CREATE TABLE research_v1.market_events (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    replay_id research_v1.identifier NOT NULL,
    calendar_version research_v1.identifier NOT NULL,
    source_id research_v1.identifier NOT NULL,
    source_event_id research_v1.identifier NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    event_id research_v1.digest NOT NULL,
    content_hash research_v1.digest NOT NULL,
    observed_at timestamptz NOT NULL CHECK (isfinite(observed_at)),
    published_at timestamptz NOT NULL CHECK (isfinite(published_at) AND published_at >= observed_at),
    received_at timestamptz NOT NULL CHECK (isfinite(received_at) AND received_at >= published_at),
    available_from timestamptz NOT NULL CHECK (isfinite(available_from) AND available_from >= received_at),
    recorded_at timestamptz NOT NULL DEFAULT now() CHECK (isfinite(recorded_at)),
    envelope research_v1.record_json NOT NULL,
    -- Keep conflicting payloads as distinct, immutable variants of one source revision.
    PRIMARY KEY (event_id, content_hash),
    UNIQUE (experiment_id, book_id, replay_id, calendar_version,
            source_id, source_event_id, revision, content_hash),
    CHECK (envelope @> '{"version":"market-event.v1","data_class":"fictional"}'),
    CHECK ((jsonb_array_length(envelope->'affected_ids') > 0
            AND (envelope->>'observed_at')::timestamptz = observed_at) IS TRUE),
    CHECK ((coalesce(envelope#>'{payload,provenance}', envelope->'payload') @> jsonb_build_object(
        'source_id', source_id, 'event_id', source_event_id, 'revision', revision
    )) IS TRUE),
    CHECK ((coalesce(envelope#>>'{payload,provenance,published_at}', envelope#>>'{payload,published_at}')::timestamptz = published_at
        AND coalesce(envelope#>>'{payload,provenance,received_at}', envelope#>>'{payload,received_at}')::timestamptz = received_at
        AND coalesce(envelope#>>'{payload,provenance,available_from}', envelope#>>'{payload,available_from}')::timestamptz = available_from
    ) IS TRUE)
);

CREATE INDEX market_events_cutoff_idx ON research_v1.market_events
    (experiment_id, book_id, replay_id, calendar_version, available_from);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.market_events
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_reader'
               AND has_table_privilege(oid, 'research_v1.evidence_documents', 'SELECT')) THEN
        GRANT SELECT ON research_v1.market_events TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest'
               AND has_table_privilege(oid, 'research_v1.evidence_documents', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.market_events TO r2p_ingest;
    END IF;
END
$$;
