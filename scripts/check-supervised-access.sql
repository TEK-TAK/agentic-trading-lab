-- Run through each actual peer connection. All probes roll back, even on unexpected access.
\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
    IF current_setting('cluster_name') <> 'r2p-supervised-test'
       OR current_setting('listen_addresses') <> '' OR inet_server_addr() IS NOT NULL
       OR current_database() <> 'postgres' OR current_user <> session_user
       OR current_user NOT IN (
           'r2p_checkpoint', 'r2p_reader', 'r2p_tracking', 'r2p_ingest', 'r2p_trial', 'r2p_review'
       )
       OR EXISTS (SELECT FROM pg_roles WHERE rolname = current_user
                  AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls))
       OR has_database_privilege(current_database(), 'CREATE, TEMPORARY')
       OR has_schema_privilege('public', 'CREATE') THEN
        RAISE EXCEPTION 'Expected a restricted peer on the isolated test cluster';
    END IF;

    IF current_user = 'r2p_tracking' THEN
        IF current_schema() IS DISTINCT FROM 'mlflow_tracking'
           OR has_schema_privilege('research_v1', 'USAGE, CREATE') THEN
            RAISE EXCEPTION 'Incorrect tracking schema isolation';
        END IF;
        CREATE TABLE mlflow_tracking.privilege_probe (id integer);
    ELSE
        IF has_schema_privilege('research_v1', 'CREATE')
           OR has_schema_privilege('mlflow_tracking', 'USAGE, CREATE')
           OR EXISTS (
               SELECT FROM pg_class c
               WHERE c.relnamespace = 'research_v1'::regnamespace AND c.relkind = 'r'
                 AND (has_table_privilege(c.oid, 'UPDATE, DELETE, TRUNCATE, TRIGGER')
                      OR c.relowner = current_user::regrole)
           ) THEN
            RAISE EXCEPTION 'Excess research privileges';
        END IF;
        IF current_user = 'r2p_reader' THEN
            PERFORM 1 FROM research_v1.portfolio_steps LIMIT 0;
            PERFORM 1 FROM research_v1.evidence_documents LIMIT 0;
            PERFORM 1 FROM research_v1.evidence_passages LIMIT 0;
            PERFORM 1 FROM research_v1.passage_embeddings LIMIT 0;
        ELSIF current_user = 'r2p_checkpoint' THEN
            PERFORM 1 FROM research_v1.portfolio_steps LIMIT 0;
            IF NOT has_table_privilege('research_v1.portfolio_steps', 'INSERT')
               OR NOT has_table_privilege('research_v1.export_receipts', 'INSERT')
               OR has_table_privilege('research_v1.source_authorizations', 'INSERT')
               OR has_table_privilege('research_v1.evidence_documents', 'INSERT')
               OR has_table_privilege('research_v1.trials', 'INSERT') THEN
                RAISE EXCEPTION 'Incorrect checkpoint privileges';
            END IF;
        ELSIF current_user = 'r2p_ingest' THEN
            IF NOT has_table_privilege('research_v1.source_authorizations', 'INSERT')
               OR NOT has_table_privilege('research_v1.evidence_documents', 'INSERT')
               OR NOT has_table_privilege('research_v1.passage_embeddings', 'INSERT')
               OR has_table_privilege('research_v1.books', 'SELECT, INSERT')
               OR has_table_privilege('research_v1.portfolio_steps', 'SELECT, INSERT')
               OR has_table_privilege('research_v1.trials', 'SELECT, INSERT') THEN
                RAISE EXCEPTION 'Incorrect ingest privileges';
            END IF;
        ELSIF current_user = 'r2p_trial' THEN
            PERFORM 1 FROM research_v1.portfolio_steps LIMIT 0;
            IF NOT has_table_privilege('research_v1.trials', 'INSERT')
               OR NOT has_table_privilege('research_v1.trial_results', 'INSERT')
               OR has_table_privilege('research_v1.evidence_documents', 'INSERT')
               OR has_table_privilege('research_v1.trial_reviews', 'INSERT') THEN
                RAISE EXCEPTION 'Incorrect trial privileges';
            END IF;
        ELSIF current_user = 'r2p_review' THEN
            IF NOT has_table_privilege('research_v1.trial_reviews', 'INSERT')
               OR NOT has_table_privilege('research_v1.evidence_documents', 'INSERT')
               OR has_table_privilege('research_v1.trials', 'INSERT')
               OR has_table_privilege('research_v1.portfolio_steps', 'SELECT, INSERT') THEN
                RAISE EXCEPTION 'Incorrect review privileges';
            END IF;
        END IF;
        BEGIN
            CREATE TABLE mlflow_tracking.privilege_probe (id integer);
            RAISE EXCEPTION 'Research peer can write tracking data';
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END;
    END IF;

    IF current_user <> 'r2p_checkpoint' THEN
        BEGIN
            INSERT INTO research_v1.books SELECT 'probe', 'probe', 'probe', 'single_exit_first' WHERE false;
            RAISE EXCEPTION 'Non-writer can append a book';
        EXCEPTION WHEN insufficient_privilege THEN NULL;
        END;
    END IF;
    BEGIN
        UPDATE research_v1.evidence_documents SET title = 'probe' WHERE false;
        RAISE EXCEPTION 'Evidence update allowed';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        DELETE FROM research_v1.evidence_passages WHERE false;
        RAISE EXCEPTION 'Evidence deletion allowed';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
END
$$;
ROLLBACK;
