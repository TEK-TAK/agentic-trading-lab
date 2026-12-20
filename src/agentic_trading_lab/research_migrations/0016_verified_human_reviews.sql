-- Traceable human review provenance and exclusion of unverified or demonstration approvals.
ALTER TABLE research_v1.trial_reviews
    ADD COLUMN recorded_by_role text NOT NULL DEFAULT current_user,
    ADD COLUMN review_origin text NOT NULL DEFAULT 'legacy_unverified'
        CHECK (review_origin IN ('human_review', 'demonstration', 'legacy_unverified'));

ALTER TABLE research_v1.evidence_documents
    ADD COLUMN verified_review_id research_v1.digest;

CREATE TABLE research_v1.drift_reviews (
    draft_id research_v1.digest NOT NULL REFERENCES research_v1.drift_drafts (draft_id),
    report_id research_v1.digest NOT NULL REFERENCES research_v1.drift_reports (report_id),
    review_id research_v1.digest NOT NULL,
    recorded_by_role text NOT NULL DEFAULT current_user,
    review_origin text NOT NULL CHECK (review_origin IN ('human_review', 'demonstration', 'legacy_unverified')),
    review research_v1.record_json NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(saved_at)),
    PRIMARY KEY (draft_id, review_id),
    CHECK (review @> jsonb_build_object(
        'version', 'drift-review.v1',
        'draft_id', draft_id,
        'report_id', report_id,
        'paper_only', true,
        'activates_change', false
    ))
);

CREATE OR REPLACE FUNCTION research_v1.guard_human_review_role() RETURNS trigger
    LANGUAGE plpgsql AS $$
BEGIN
    IF current_user IN ('r2p_trial', 'r2p_checkpoint', 'r2p_ingest', 'r2p_reader', 'r2p_tracking') THEN
        RAISE EXCEPTION 'Automated worker role % cannot record human reviews', current_user
            USING ERRCODE = '42501';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER enforce_reviewer_role BEFORE INSERT ON research_v1.trial_reviews
    FOR EACH ROW EXECUTE FUNCTION research_v1.guard_human_review_role();

CREATE TRIGGER enforce_reviewer_role BEFORE INSERT ON research_v1.drift_reviews
    FOR EACH ROW EXECUTE FUNCTION research_v1.guard_human_review_role();

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.drift_reviews
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.export_receipts', 'SELECT')) THEN
        GRANT SELECT ON research_v1.drift_reviews TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_trial'
               AND has_table_privilege(oid, 'research_v1.trial_results', 'INSERT')) THEN
        GRANT SELECT ON research_v1.drift_reviews TO r2p_trial;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_review'
               AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.drift_reviews TO r2p_review;
    END IF;
END
$$;
