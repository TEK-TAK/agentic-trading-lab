-- Compare the small, quiesced fictional project before and after a cold restore.
\set ON_ERROR_STOP on
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL TIME ZONE 'UTC';
DO $$
BEGIN
    IF current_setting('cluster_name') <> 'r2p-supervised-test'
       OR current_setting('listen_addresses') <> '' OR inet_server_addr() IS NOT NULL
       OR current_database() <> 'postgres'
       OR to_regnamespace('mlflow_tracking') IS NULL OR to_regnamespace('research_v1') IS NULL
       OR NOT EXISTS (SELECT FROM research_v1.portfolio_steps) THEN
        RAISE EXCEPTION 'Expected a populated supervised test project';
    END IF;
END
$$;

-- Only relation names, counts and digests leave PostgreSQL. Include empty tables, too.
SELECT format($query$
    SELECT %L, count(*),
           encode(sha256(convert_to(coalesce(string_agg(row_text, E'\n' ORDER BY row_text COLLATE "C"), ''), 'UTF8')), 'hex')
    FROM (SELECT to_jsonb(t)::text AS row_text FROM %I.%I t) rows
$query$, schemaname || '.' || tablename, schemaname, tablename)
FROM pg_catalog.pg_tables
WHERE schemaname IN ('research_v1', 'mlflow_tracking')
ORDER BY schemaname, tablename
\gexec

SELECT DISTINCT ON (experiment_id, book_id) 'balance', step, cash, unsettled, snapshot->>'fees',
       jsonb_array_length(snapshot->'positions'), coalesce(snapshot->>'equity', 'unknown')
FROM research_v1.portfolio_steps
ORDER BY experiment_id, book_id, step DESC;
COMMIT;
