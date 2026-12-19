-- Owner setup for the standalone, socket-only fictional research cluster.
-- The restricted peer login must already exist. Never apply to a D1 database.
BEGIN;
REVOKE CREATE, TEMPORARY ON DATABASE postgres FROM PUBLIC;
CREATE SCHEMA research;
CREATE TABLE research.decisions (
    decision_id text PRIMARY KEY CHECK (decision_id ~ '^[0-9a-f]{64}$'),
    portfolio text NOT NULL,
    receipt jsonb NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((receipt->>'decision_id' = decision_id AND
            receipt->>'paper_only' = 'true' AND
            receipt->>'live_orders_enabled' = 'false') IS TRUE)
);
CREATE TABLE research.reviews (
    decision_id text NOT NULL REFERENCES research.decisions(decision_id),
    stage text NOT NULL CHECK (stage IN ('first', 'hold', 'next')),
    result jsonb NOT NULL,
    mlflow_run_id text,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (decision_id, stage),
    CHECK ((result->>'decision_id' = decision_id) IS TRUE),
    CHECK (((result->>'scored')::int > 0) = (mlflow_run_id IS NOT NULL))
);
GRANT USAGE ON SCHEMA research TO "www-data";
GRANT SELECT, INSERT ON research.decisions, research.reviews TO "www-data";
COMMIT;
