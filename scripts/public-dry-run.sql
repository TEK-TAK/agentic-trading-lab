-- Owner bootstrap for a separate, empty, socket-only cluster. Never a research migration.
\set ON_ERROR_STOP on
BEGIN;
DO $$
BEGIN
    IF current_database() <> 'lab_public_dry_run'
       OR current_setting('cluster_name') <> 'lab-public-dry-run'
       OR current_setting('listen_addresses') <> '' OR inet_server_addr() IS NOT NULL
       OR EXISTS (SELECT FROM pg_namespace WHERE nspname NOT LIKE 'pg_%'
                  AND nspname NOT IN ('information_schema', 'public'))
       OR EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace) THEN
        RAISE EXCEPTION 'Expected an empty dedicated public dry-run store';
    END IF;
END $$;
CREATE ROLE lab_public_reader LOGIN NOINHERIT;
REVOKE ALL ON DATABASE lab_public_dry_run FROM PUBLIC;
GRANT CONNECT ON DATABASE lab_public_dry_run TO lab_public_reader;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA dry_run;
CREATE TABLE dry_run.permissions (
    source_id text PRIMARY KEY,
    endpoint text NOT NULL,
    collect boolean NOT NULL DEFAULT false,
    retain boolean NOT NULL DEFAULT false,
    display boolean NOT NULL DEFAULT false,
    markdown boolean NOT NULL DEFAULT false,
    expires_at timestamptz NOT NULL CHECK (isfinite(expires_at)),
    max_age_seconds integer NOT NULL CHECK (max_age_seconds > 0)
);
-- Serialize changes to a source grant with receipt publication, not with the HTTP wait.
CREATE FUNCTION dry_run.fence_permission() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended(OLD.source_id, 0));
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER fence BEFORE UPDATE OR DELETE ON dry_run.permissions
    FOR EACH ROW EXECUTE FUNCTION dry_run.fence_permission();
CREATE TABLE dry_run.receipts (
    source_id text NOT NULL REFERENCES dry_run.permissions,
    event_id text NOT NULL,
    revision text NOT NULL,
    published_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    digest text NOT NULL CHECK (digest ~ '^[0-9a-f]{64}$'),
    payload jsonb NOT NULL,
    summary_md text NOT NULL,
    PRIMARY KEY (source_id, event_id, revision),
    CHECK (published_at <= received_at)
);
-- The high-water mark is derived from committed receipts, never advanced separately.
CREATE VIEW dry_run.cursors AS
    SELECT source_id, max(published_at) AS through_publication
    FROM dry_run.receipts GROUP BY source_id;
GRANT USAGE ON SCHEMA dry_run TO lab_public_reader;
GRANT SELECT ON dry_run.permissions, dry_run.receipts, dry_run.cursors TO lab_public_reader;
GRANT INSERT ON dry_run.receipts TO lab_public_reader;
COMMIT;
