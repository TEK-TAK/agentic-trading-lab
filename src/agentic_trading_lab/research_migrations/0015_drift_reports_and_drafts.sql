-- Append-only recurring-error drift reports and deduplicated draft hypotheses.
CREATE TABLE research_v1.drift_reports (
    report_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    window_start date NOT NULL,
    window_end date NOT NULL CHECK (window_end >= window_start),
    as_of timestamptz NOT NULL CHECK (isfinite(as_of)),
    rule_version research_v1.identifier NOT NULL,
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    report research_v1.record_json NOT NULL,
    UNIQUE (experiment_id, book_id, window_start, window_end, as_of, rule_version),
    CHECK (report @> jsonb_build_object(
        'version', 'drift-report.v1',
        'report_id', report_id,
        'experiment_id', experiment_id,
        'book_id', book_id,
        'rule_version', rule_version,
        'data_class', data_class
    )),
    CHECK (((report->>'as_of')::timestamptz = as_of) IS TRUE)
);

CREATE TABLE research_v1.drift_drafts (
    draft_id research_v1.digest PRIMARY KEY,
    report_id research_v1.digest NOT NULL REFERENCES research_v1.drift_reports (report_id),
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    window_start date NOT NULL,
    window_end date NOT NULL CHECK (window_end >= window_start),
    sector text NOT NULL CHECK (btrim(sector) <> ''),
    regime text NOT NULL CHECK (regime IN ('rising', 'declining', 'sideways', 'volatile', 'unknown', 'all')),
    rule_version research_v1.identifier NOT NULL,
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical')),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    draft research_v1.record_json NOT NULL,
    UNIQUE (experiment_id, book_id, window_start, window_end, sector, regime, rule_version),
    CHECK (draft @> jsonb_build_object(
        'version', 'drift-draft.v1',
        'policy_status', 'draft_proposal_only',
        'draft_id', draft_id,
        'report_id', report_id,
        'experiment_id', experiment_id,
        'book_id', book_id,
        'sector', sector,
        'regime', regime,
        'rule_version', rule_version,
        'data_class', data_class,
        'activates_change', false,
        'reuses_reserved_holdouts', false
    ))
);

CREATE INDEX drift_drafts_scope_idx
    ON research_v1.drift_drafts (experiment_id, book_id, window_end DESC, recorded_at DESC);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.drift_reports
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.drift_drafts
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.export_receipts', 'SELECT')) THEN
        GRANT SELECT ON research_v1.drift_reports, research_v1.drift_drafts TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_trial'
               AND has_table_privilege(oid, 'research_v1.trial_results', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.drift_reports, research_v1.drift_drafts TO r2p_trial;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_review'
               AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')) THEN
        GRANT SELECT ON research_v1.drift_reports, research_v1.drift_drafts TO r2p_review;
    END IF;
END
$$;
