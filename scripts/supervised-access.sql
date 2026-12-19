-- Owner only, after migrate-research, in the same transaction as the fresh peer roles.
\set ON_ERROR_STOP on
DO $$
BEGIN
    IF current_setting('cluster_name') <> 'r2p-supervised-test'
       OR current_setting('listen_addresses') <> '' OR inet_server_addr() IS NOT NULL
       OR current_database() <> 'postgres' OR current_user <> 'postgres'
       OR EXISTS (SELECT FROM research_v1.books)
       OR to_regnamespace('research') IS NOT NULL OR to_regclass('public.runs') IS NOT NULL THEN
        RAISE EXCEPTION 'Expected a fresh, socket-only supervised test project';
    END IF;
    IF (SELECT count(*) FROM pg_roles
        WHERE rolname IN ('r2p_checkpoint', 'r2p_reader', 'r2p_tracking')
          AND rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid)) <> 3 THEN
        RAISE EXCEPTION 'Expected three restricted peer roles with no memberships';
    END IF;
END
$$;

REVOKE ALL ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE postgres TO r2p_checkpoint, r2p_reader, r2p_tracking;
REVOKE ALL ON SCHEMA public, research_v1 FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO r2p_reader;
GRANT USAGE ON SCHEMA research_v1 TO r2p_reader, r2p_checkpoint;
GRANT SELECT ON research_v1.evidence_documents, research_v1.evidence_passages TO r2p_reader;
GRANT SELECT ON
    research_v1.books, research_v1.runs, research_v1.frozen_runs,
    research_v1.run_controls, research_v1.run_checkpoints, research_v1.research_packets,
    research_v1.decisions, research_v1.reviews, research_v1.portfolio_steps,
    research_v1.positions, research_v1.pending_exports, research_v1.export_receipts
TO r2p_reader, r2p_checkpoint;
GRANT INSERT ON
    research_v1.books, research_v1.runs, research_v1.frozen_runs,
    research_v1.run_controls, research_v1.run_checkpoints, research_v1.research_packets,
    research_v1.decisions, research_v1.reviews, research_v1.portfolio_steps,
    research_v1.positions, research_v1.pending_exports, research_v1.export_receipts
TO r2p_checkpoint;

CREATE SCHEMA mlflow_tracking AUTHORIZATION r2p_tracking;
ALTER ROLE r2p_tracking IN DATABASE postgres SET search_path TO mlflow_tracking;
