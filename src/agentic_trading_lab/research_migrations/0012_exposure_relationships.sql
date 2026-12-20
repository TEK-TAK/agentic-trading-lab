-- Append-only directed economic relationships projected into an as-of NetworkX graph.
CREATE TABLE research_v1.exposure_relationships (
    scope_id research_v1.digest NOT NULL,
    relationship_version research_v1.identifier NOT NULL,
    source_id research_v1.identifier NOT NULL,
    event_id research_v1.identifier NOT NULL,
    origin_id research_v1.identifier NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    relationship_id research_v1.digest NOT NULL,
    content_hash research_v1.digest NOT NULL,
    effective_from date NOT NULL,
    effective_until date CHECK (effective_until IS NULL OR effective_until > effective_from),
    published_at timestamptz NOT NULL CHECK (isfinite(published_at)),
    received_at timestamptz NOT NULL CHECK (isfinite(received_at) AND received_at >= published_at),
    available_from timestamptz NOT NULL CHECK (isfinite(available_from) AND available_from >= received_at),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    record research_v1.record_json NOT NULL,
    PRIMARY KEY (relationship_id, content_hash),
    UNIQUE (scope_id, relationship_version, source_id, event_id, revision, content_hash),
    CHECK (record @> jsonb_build_object(
        'data_class', 'fictional',
        'relationship_version', relationship_version,
        'source_id', source_id,
        'event_id', event_id,
        'origin_id', origin_id,
        'revision', revision
    )),
    CHECK (((record->>'effective_from')::date = effective_from
        AND (record->>'published_at')::timestamptz = published_at
        AND (record->>'received_at')::timestamptz = received_at
        AND (record->>'available_from')::timestamptz = available_from
    ) IS TRUE)
);

CREATE INDEX exposure_relationships_cutoff_idx
    ON research_v1.exposure_relationships (scope_id, relationship_version, available_from);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.exposure_relationships
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_reader'
               AND has_table_privilege(oid, 'research_v1.market_events', 'SELECT')) THEN
        GRANT SELECT ON research_v1.exposure_relationships TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest'
               AND has_table_privilege(oid, 'research_v1.market_events', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.exposure_relationships TO r2p_ingest;
    END IF;
END
$$;
