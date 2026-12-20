-- Operator generations fence publication independently of the simulated market clock.
CREATE TABLE research_v1.replay_controls (
    scope_id research_v1.digest NOT NULL,
    generation bigint NOT NULL CHECK (generation > 0),
    state text NOT NULL CHECK (state IN ('running', 'paused', 'cancelled')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, generation)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.replay_controls
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE FUNCTION research_v1.fence_replay() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.scope_id, 0));
    RETURN NEW;
END
$$;
CREATE TRIGGER fence BEFORE INSERT ON research_v1.replay_controls
    FOR EACH ROW EXECUTE FUNCTION research_v1.fence_replay();

-- A completed row is both the publication and its durable acknowledgement.
CREATE TABLE research_v1.event_work (
    work_id research_v1.digest PRIMARY KEY,
    scope_id research_v1.digest NOT NULL,
    snapshot_id research_v1.digest NOT NULL,
    event_id research_v1.digest NOT NULL,
    content_hash research_v1.digest NOT NULL,
    cutoff timestamptz NOT NULL CHECK (isfinite(cutoff)),
    kind text NOT NULL CHECK (kind IN ('impact', 'risk')),
    rule_version research_v1.identifier NOT NULL,
    queued_at timestamptz NOT NULL,
    deadline timestamptz NOT NULL CHECK (isfinite(deadline) AND deadline > queued_at),
    state text NOT NULL DEFAULT 'ready' CHECK (state IN ('ready', 'leased', 'published', 'failed')),
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
    available_at timestamptz NOT NULL,
    generation bigint NOT NULL DEFAULT 0 CHECK (generation >= 0),
    lease_until timestamptz,
    last_error research_v1.identifier,
    report text CHECK (length(btrim(report)) BETWEEN 1 AND 4096),
    published_at timestamptz,
    FOREIGN KEY (event_id, content_hash) REFERENCES research_v1.market_events,
    UNIQUE (scope_id, snapshot_id, event_id, kind, rule_version),
    CHECK ((state = 'leased') = (lease_until IS NOT NULL)),
    CHECK (lease_until IS NULL OR (attempts > 0 AND lease_until <= deadline)),
    CHECK ((state = 'published') = (report IS NOT NULL)),
    CHECK ((state = 'published') = (published_at IS NOT NULL)),
    CHECK (published_at IS NULL OR (attempts > 0 AND published_at < deadline)),
    CHECK (state <> 'failed' OR last_error IS NOT NULL)
);
CREATE INDEX event_work_active ON research_v1.event_work (scope_id, kind, available_at, queued_at)
    WHERE state IN ('ready', 'leased');

CREATE TRIGGER terminal BEFORE UPDATE ON research_v1.event_work
    FOR EACH ROW WHEN (OLD.state IN ('published', 'failed')) EXECUTE FUNCTION research_v1.reject_mutation();
CREATE TRIGGER retained BEFORE DELETE OR TRUNCATE ON research_v1.event_work
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_reader'
               AND has_table_privilege(oid, 'research_v1.market_events', 'SELECT')) THEN
        GRANT SELECT ON research_v1.event_work, research_v1.replay_controls TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest'
               AND has_table_privilege(oid, 'research_v1.market_events', 'INSERT')) THEN
        GRANT SELECT ON research_v1.event_work, research_v1.replay_controls TO r2p_ingest;
        GRANT INSERT (work_id, scope_id, snapshot_id, event_id, content_hash, cutoff, kind, rule_version,
                      queued_at, deadline, available_at),
              UPDATE (state, attempts, available_at, generation, lease_until, last_error, report, published_at)
            ON research_v1.event_work TO r2p_ingest;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_checkpoint'
               AND has_table_privilege(oid, 'research_v1.run_controls', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.replay_controls TO r2p_checkpoint;
    END IF;
END
$$;
