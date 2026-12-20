-- Append-only shadow advisory assessments, isolated from canonical decisions and ledger steps.
CREATE TABLE research_v1.advisory_assessments (
    assessment_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    cutoff timestamptz NOT NULL CHECK (isfinite(cutoff)),
    snapshot_hash research_v1.digest NOT NULL,
    canonical_decision_id research_v1.digest NOT NULL,
    config_version research_v1.identifier NOT NULL,
    model_version research_v1.identifier NOT NULL,
    evidence_digest research_v1.digest NOT NULL,
    supersedes_assessment_id research_v1.digest
        REFERENCES research_v1.advisory_assessments (assessment_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    assessment research_v1.record_json NOT NULL,
    FOREIGN KEY (experiment_id, book_id, run_id)
        REFERENCES research_v1.frozen_runs (experiment_id, book_id, run_id),
    UNIQUE (
        experiment_id, book_id, run_id, cutoff, snapshot_hash,
        config_version, model_version, evidence_digest
    ),
    CHECK (supersedes_assessment_id IS NULL OR supersedes_assessment_id <> assessment_id),
    CHECK (assessment @> jsonb_build_object(
        'version', 'advisory-assessment.v1',
        'data_class', 'fictional',
        'policy_status', 'shadow_advisory_only',
        'assessment_id', assessment_id,
        'experiment_id', experiment_id,
        'book_id', book_id,
        'run_id', run_id,
        'snapshot_hash', snapshot_hash,
        'canonical_decision_id', canonical_decision_id,
        'config_version', config_version,
        'model_version', model_version,
        'evidence_digest', evidence_digest
    )),
    CHECK (((assessment->>'cutoff')::timestamptz = cutoff) IS TRUE)
);

CREATE INDEX advisory_assessments_scope_cutoff_idx
    ON research_v1.advisory_assessments (experiment_id, book_id, run_id, cutoff, recorded_at);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.advisory_assessments
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_reader'
               AND has_table_privilege(oid, 'research_v1.research_packets', 'SELECT')) THEN
        GRANT SELECT ON research_v1.advisory_assessments TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_checkpoint'
               AND has_table_privilege(oid, 'research_v1.research_packets', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.advisory_assessments TO r2p_checkpoint;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest'
               AND has_table_privilege(oid, 'research_v1.market_events', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.advisory_assessments TO r2p_ingest;
    END IF;
END
$$;
