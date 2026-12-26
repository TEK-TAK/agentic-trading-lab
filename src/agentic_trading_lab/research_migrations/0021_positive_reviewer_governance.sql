-- Positive r2p_review human-reviewer identity, DB clock_timestamp() enforcement, and lesson revocations (Task 6.1 / GOV-002).
CREATE TABLE research_v1.review_revocations (
    review_id research_v1.digest PRIMARY KEY,
    recorded_by_role text NOT NULL DEFAULT current_user,
    reason text NOT NULL CHECK (length(btrim(reason)) > 0),
    revoked_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(revoked_at))
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.review_revocations
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE OR REPLACE FUNCTION research_v1.guard_human_review_role() RETURNS trigger
    LANGUAGE plpgsql AS $$
DECLARE
    role_separation_installed boolean;
BEGIN
    SELECT EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = 'r2p_review'
          AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')
    ) INTO role_separation_installed;

    IF current_user IN ('r2p_trial', 'r2p_checkpoint', 'r2p_ingest', 'r2p_reader', 'r2p_tracking') THEN
        RAISE EXCEPTION 'Automated worker role % cannot record human reviews', current_user
            USING ERRCODE = '42501';
    END IF;

    IF role_separation_installed AND current_user <> 'r2p_review' THEN
        RAISE EXCEPTION 'Positive reviewer role r2p_review required; % is not authorized', current_user
            USING ERRCODE = '42501';
    END IF;

    NEW.recorded_by_role := current_user;
    IF TG_TABLE_NAME = 'review_revocations' THEN
        NEW.revoked_at := clock_timestamp();
    ELSE
        NEW.saved_at := clock_timestamp();
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER enforce_reviewer_role BEFORE INSERT ON research_v1.review_revocations
    FOR EACH ROW EXECUTE FUNCTION research_v1.guard_human_review_role();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.drift_reviews', 'SELECT')) THEN
        GRANT SELECT ON research_v1.review_revocations TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_trial'
               AND has_table_privilege(oid, 'research_v1.drift_reviews', 'SELECT')) THEN
        GRANT SELECT ON research_v1.review_revocations TO r2p_trial;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_review'
               AND has_table_privilege(oid, 'research_v1.drift_reviews', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.review_revocations TO r2p_review;
    END IF;
END
$$;
