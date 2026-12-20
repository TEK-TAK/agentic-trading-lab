-- Append-only MLflow reconciliation receipts for preregistered walk-forward trials.
CREATE TABLE research_v1.trial_export_receipts (
    trial_id research_v1.identifier PRIMARY KEY
        REFERENCES research_v1.trial_results (trial_id),
    result_hash research_v1.digest NOT NULL,
    payload_hash research_v1.digest NOT NULL,
    status text NOT NULL CHECK (status IN ('confirmed', 'conflict')),
    tracking_run_id research_v1.identifier UNIQUE,
    saved_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(saved_at)),
    CHECK ((status = 'confirmed') = (tracking_run_id IS NOT NULL))
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.trial_export_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.export_receipts', 'SELECT')) THEN
        GRANT SELECT ON
            research_v1.trials, research_v1.holdouts, research_v1.trial_results,
            research_v1.trial_reviews, research_v1.trial_export_receipts
        TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_trial'
               AND has_table_privilege(oid, 'research_v1.trial_results', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.trial_export_receipts TO r2p_trial;
    END IF;
END
$$;
