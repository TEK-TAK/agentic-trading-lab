-- Scenario checkpoints are not book steps or executable instructions.
CREATE TABLE research_v1.replay_steps (
    scope_id research_v1.digest NOT NULL,
    step integer NOT NULL CHECK (step BETWEEN 0 AND 2),
    generation bigint NOT NULL CHECK (generation >= 0),
    cutoff timestamptz NOT NULL CHECK (isfinite(cutoff)),
    snapshot_id research_v1.digest NOT NULL,
    receipt research_v1.record_json NOT NULL,
    decision research_v1.record_json,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (scope_id, step),
    UNIQUE (scope_id, cutoff),
    CHECK (receipt @> jsonb_build_object('version', 'oil-fx.v1', 'step', step,
        'snapshot_id', snapshot_id, 'generation', generation)),
    CHECK (((receipt->>'cutoff')::timestamptz = cutoff) IS TRUE),
    CHECK ((step = 0) = (decision IS NOT NULL)),
    CHECK (step <> 0 OR (decision @> jsonb_build_object('decision_id', receipt->>'decision_id',
        'paper_only', true, 'live_orders_enabled', false)))
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.replay_steps
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_reader'
               AND has_table_privilege(oid, 'research_v1.event_work', 'SELECT')) THEN
        GRANT SELECT ON research_v1.replay_steps TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest'
               AND has_column_privilege(oid, 'research_v1.event_work', 'work_id', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.replay_steps TO r2p_ingest;
    END IF;
END
$$;
