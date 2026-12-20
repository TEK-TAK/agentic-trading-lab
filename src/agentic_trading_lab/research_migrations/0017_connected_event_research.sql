-- Append-only connected event-research run links and stage receipts.
CREATE TABLE research_v1.connected_run_links (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL UNIQUE,
    event_scenario_id research_v1.identifier NOT NULL,
    link_digest research_v1.digest NOT NULL UNIQUE,
    request_hash research_v1.digest NOT NULL,
    replay_id research_v1.identifier NOT NULL UNIQUE,
    calendar_version research_v1.identifier NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    link research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, run_id),
    FOREIGN KEY (experiment_id, book_id, run_id)
        REFERENCES research_v1.runs (experiment_id, book_id, run_id),
    CHECK (link @> jsonb_build_object(
        'version', 'connected-run-link.v1',
        'data_class', 'fictional',
        'experiment_id', experiment_id,
        'book_id', book_id,
        'run_id', run_id,
        'event_scenario_id', event_scenario_id,
        'link_digest', link_digest,
        'request_hash', request_hash,
        'replay_id', replay_id,
        'calendar_version', calendar_version
    ))
);

CREATE TABLE research_v1.connected_stage_receipts (
    receipt_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    event_scenario_id research_v1.identifier NOT NULL,
    window_no integer NOT NULL CHECK (window_no >= 0 AND window_no < 3),
    stage text NOT NULL CHECK (stage IN ('reserved', 'journal_published', 'plan_frozen', 'published', 'blocked')),
    window_digest research_v1.digest NOT NULL,
    cutoff timestamptz NOT NULL CHECK (isfinite(cutoff)),
    generation bigint NOT NULL CHECK (generation >= 0),
    event_id research_v1.digest,
    event_revision integer CHECK (event_revision IS NULL OR event_revision >= 1),
    work_id research_v1.digest,
    journal_snapshot_id research_v1.digest,
    snapshot_hash research_v1.digest,
    assessment_id research_v1.digest,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    receipt research_v1.record_json NOT NULL,
    FOREIGN KEY (experiment_id, book_id, run_id)
        REFERENCES research_v1.connected_run_links (experiment_id, book_id, run_id),
    FOREIGN KEY (experiment_id, book_id, run_id, generation)
        REFERENCES research_v1.run_controls (experiment_id, book_id, run_id, generation),
    UNIQUE (experiment_id, book_id, run_id, window_no, stage),
    CHECK ((stage = 'published') = (assessment_id IS NOT NULL)),
    CHECK (
        stage NOT IN ('journal_published', 'published')
        OR (
            event_id IS NOT NULL
            AND event_revision IS NOT NULL
            AND work_id IS NOT NULL
            AND journal_snapshot_id IS NOT NULL
        )
    ),
    CHECK (stage NOT IN ('plan_frozen', 'published') OR snapshot_hash IS NOT NULL),
    CHECK (receipt @> jsonb_build_object(
        'version', 'connected-stage-receipt.v1',
        'data_class', 'fictional',
        'receipt_id', receipt_id,
        'experiment_id', experiment_id,
        'book_id', book_id,
        'run_id', run_id,
        'event_scenario_id', event_scenario_id,
        'window', window_no,
        'stage', stage,
        'window_digest', window_digest,
        'generation', generation
    )),
    CHECK (((receipt->>'cutoff')::timestamptz = cutoff) IS TRUE)
);

CREATE INDEX connected_stage_receipts_scope_window_idx
    ON research_v1.connected_stage_receipts (experiment_id, book_id, run_id, window_no, recorded_at);

CREATE FUNCTION research_v1.verify_connected_stage_assessment() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.assessment_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM research_v1.advisory_assessments a
        WHERE a.assessment_id = NEW.assessment_id
          AND a.experiment_id = NEW.experiment_id
          AND a.book_id = NEW.book_id
          AND a.run_id = NEW.run_id
    ) THEN
        RAISE EXCEPTION 'Missing or cross-run advisory assessment % for connected receipt', NEW.assessment_id
            USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER verify_assessment_link BEFORE INSERT ON research_v1.connected_stage_receipts
    FOR EACH ROW EXECUTE FUNCTION research_v1.verify_connected_stage_assessment();

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.connected_run_links
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.connected_stage_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.research_packets', 'SELECT')) THEN
        GRANT SELECT ON
            research_v1.connected_run_links, research_v1.connected_stage_receipts
        TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_checkpoint'
               AND has_table_privilege(oid, 'research_v1.research_packets', 'INSERT')) THEN
        GRANT SELECT, INSERT ON
            research_v1.connected_run_links, research_v1.connected_stage_receipts
        TO r2p_checkpoint;
    END IF;
END
$$;
