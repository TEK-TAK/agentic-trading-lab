-- Old document checksums do not prove which normalized passages the owner approved.
ALTER TABLE research_v1.evidence_documents
    ADD COLUMN ingestion_revision_sha256 research_v1.digest;

CREATE VIEW research_v1.active_research_grants AS
SELECT a.source_id, a.data_class, a.authorization_id, a.permitted_uses, a.prohibited_uses,
       g.batch_id, g.revision_sha256, g.purpose, g.destination
FROM research_v1.ingestion_grants g
JOIN research_v1.source_authorizations a USING (authorization_id)
WHERE a.recorded_at <= statement_timestamp()
  AND g.granted_at <= statement_timestamp()
  AND (a.expires_at IS NULL OR a.expires_at > statement_timestamp())
  AND (g.expires_at IS NULL OR g.expires_at > statement_timestamp())
  AND 'paper' = ANY(a.permitted_uses) AND g.purpose = ANY(a.permitted_uses)
  AND NOT (a.prohibited_uses && ARRAY['paper', 'virtual_trading_prohibited', g.purpose])
  AND NOT EXISTS (
      SELECT FROM research_v1.ingestion_revocations r
      WHERE r.grant_id = g.grant_id AND r.revoked_at <= statement_timestamp()
  );

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.evidence_documents', 'SELECT')) THEN
        GRANT SELECT ON research_v1.active_research_grants TO r2p_reader;
    END IF;
END
$$;
