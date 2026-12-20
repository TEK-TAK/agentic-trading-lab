-- Existing source terms are necessary but do not approve any batch or destination.
CREATE TABLE research_v1.ingestion_grants (
    grant_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    authorization_id research_v1.identifier NOT NULL REFERENCES research_v1.source_authorizations,
    batch_id research_v1.identifier NOT NULL,
    revision_sha256 research_v1.digest NOT NULL,
    purpose text NOT NULL CHECK (purpose IN ('paper', 'external_model')),
    destination text NOT NULL,
    granted_at timestamptz NOT NULL DEFAULT now() CHECK (isfinite(granted_at)),
    expires_at timestamptz CHECK (isfinite(expires_at) AND expires_at > granted_at),
    CHECK ((purpose = 'paper' AND destination = 'local')
        OR (purpose = 'external_model' AND destination ~ '^[0-9a-f]{64}$')),
    UNIQUE (authorization_id, batch_id, purpose, destination, revision_sha256)
);

CREATE TABLE research_v1.ingestion_revocations (
    grant_id bigint PRIMARY KEY REFERENCES research_v1.ingestion_grants,
    revoked_at timestamptz NOT NULL DEFAULT now() CHECK (isfinite(revoked_at))
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.ingestion_grants
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.ingestion_revocations
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

-- Remove the old self-registration privilege on previously bootstrapped test stores.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_ingest'
               AND has_table_privilege(oid, 'research_v1.source_authorizations', 'INSERT')) THEN
        REVOKE INSERT ON research_v1.source_authorizations FROM r2p_ingest;
        GRANT SELECT ON research_v1.ingestion_grants, research_v1.ingestion_revocations TO r2p_ingest;
    END IF;
END
$$;
