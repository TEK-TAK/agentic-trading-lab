-- Append-only producer revisions and monotonic collection cursors (Task 2.2 / DAT-002).
CREATE TABLE research_v1.collection_revisions (
    revision_key research_v1.digest PRIMARY KEY,
    scope_id research_v1.digest NOT NULL,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    replay_id research_v1.identifier NOT NULL,
    calendar_version research_v1.identifier NOT NULL,
    adapter research_v1.identifier NOT NULL,
    adapter_version research_v1.identifier NOT NULL,
    source_id research_v1.identifier NOT NULL,
    source_event_id research_v1.identifier NOT NULL,
    revision integer NOT NULL CHECK (revision > 0),
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical')),
    event_id research_v1.digest NOT NULL,
    content_hash research_v1.digest NOT NULL,
    observed_at timestamptz NOT NULL CHECK (isfinite(observed_at)),
    published_at timestamptz NOT NULL CHECK (isfinite(published_at) AND published_at >= observed_at),
    received_at timestamptz NOT NULL CHECK (isfinite(received_at) AND received_at >= published_at),
    available_from timestamptz NOT NULL CHECK (isfinite(available_from) AND available_from >= received_at),
    quarantined boolean NOT NULL DEFAULT false,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    payload research_v1.record_json NOT NULL,
    UNIQUE (scope_id, source_id, source_event_id, revision, content_hash),
    UNIQUE (event_id, content_hash)
);

CREATE INDEX collection_revisions_lookup_idx ON research_v1.collection_revisions
    (scope_id, adapter, adapter_version, source_id, source_event_id, revision);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.collection_revisions
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.collection_cursors (
    scope_id research_v1.digest NOT NULL,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    replay_id research_v1.identifier NOT NULL,
    calendar_version research_v1.identifier NOT NULL,
    adapter research_v1.identifier NOT NULL,
    adapter_version research_v1.identifier NOT NULL,
    cursor_seq bigint NOT NULL CHECK (cursor_seq > 0),
    cutoff timestamptz NOT NULL CHECK (isfinite(cutoff)),
    window_digest research_v1.digest NOT NULL,
    last_event_id research_v1.digest,
    last_revision_key research_v1.digest,
    last_receipt_at timestamptz CHECK (last_receipt_at IS NULL OR isfinite(last_receipt_at)),
    admitted_count integer NOT NULL CHECK (admitted_count >= 0),
    work_enqueued_count integer NOT NULL CHECK (work_enqueued_count >= 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    PRIMARY KEY (scope_id, adapter, adapter_version, cursor_seq),
    UNIQUE (scope_id, adapter, adapter_version, cutoff),
    CHECK ((admitted_count = 0) = (last_event_id IS NULL)),
    CHECK ((admitted_count = 0) = (last_revision_key IS NULL)),
    FOREIGN KEY (last_revision_key) REFERENCES research_v1.collection_revisions (revision_key)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.collection_cursors
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE FUNCTION research_v1.enforce_collection_cursor_order() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prev_seq bigint;
    prev_cutoff timestamptz;
BEGIN
    SELECT cursor_seq, cutoff INTO prev_seq, prev_cutoff
    FROM research_v1.collection_cursors
    WHERE scope_id = NEW.scope_id AND adapter = NEW.adapter AND adapter_version = NEW.adapter_version
    ORDER BY cursor_seq DESC LIMIT 1;

    IF NOT FOUND THEN
        IF NEW.cursor_seq <> 1 THEN
            RAISE EXCEPTION 'Initial collection cursor_seq must be 1' USING ERRCODE = '23514';
        END IF;
    ELSE
        IF NEW.cursor_seq <> prev_seq + 1 THEN
            RAISE EXCEPTION 'Collection cursor_seq must advance by 1' USING ERRCODE = '23514';
        END IF;
        IF NEW.cutoff <= prev_cutoff THEN
            RAISE EXCEPTION 'Collection cursor cutoff must advance strictly forward' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER enforce_cursor_order BEFORE INSERT ON research_v1.collection_cursors
    FOR EACH ROW EXECUTE FUNCTION research_v1.enforce_collection_cursor_order();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.market_events', 'SELECT')) THEN
        GRANT SELECT ON research_v1.collection_revisions, research_v1.collection_cursors TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_ingest'
               AND has_table_privilege(oid, 'research_v1.market_events', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.collection_revisions, research_v1.collection_cursors TO r2p_ingest;
    END IF;
END
$$;
