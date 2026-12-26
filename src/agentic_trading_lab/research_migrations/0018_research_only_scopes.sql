CREATE TABLE research_v1.research_scopes (
    experiment_id research_v1.identifier NOT NULL,
    scope_id research_v1.identifier NOT NULL,
    policy_version research_v1.identifier NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    PRIMARY KEY (experiment_id, scope_id)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.research_scopes
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

-- A shared unique key prevents concurrent inserts into different tables from
-- claiming the same namespace. AFTER INSERT ignores ON CONFLICT DO NOTHING.
CREATE TABLE research_v1.scope_keys (
    experiment_id research_v1.identifier NOT NULL,
    scope_id research_v1.identifier NOT NULL,
    PRIMARY KEY (experiment_id, scope_id)
);
CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.scope_keys
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

LOCK TABLE research_v1.books IN SHARE ROW EXCLUSIVE MODE;
INSERT INTO research_v1.scope_keys SELECT experiment_id, book_id FROM research_v1.books;

CREATE FUNCTION research_v1.reserve_scope_key() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    IF TG_RELID = 'research_v1.books'::regclass THEN
        INSERT INTO research_v1.scope_keys VALUES (NEW.experiment_id, NEW.book_id);
    ELSIF TG_RELID = 'research_v1.research_scopes'::regclass THEN
        INSERT INTO research_v1.scope_keys VALUES (NEW.experiment_id, NEW.scope_id);
    END IF;
    RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION research_v1.reserve_scope_key() FROM PUBLIC;

CREATE TRIGGER reserve_scope AFTER INSERT ON research_v1.books
    FOR EACH ROW EXECUTE FUNCTION research_v1.reserve_scope_key();
CREATE TRIGGER reserve_scope AFTER INSERT ON research_v1.research_scopes
    FOR EACH ROW EXECUTE FUNCTION research_v1.reserve_scope_key();

-- Keep a real foreign key for every paper run, including pre-upgrade rows.
ALTER TABLE research_v1.runs
    ADD COLUMN run_purpose text NOT NULL DEFAULT 'paper_book'
        CHECK (run_purpose IN ('paper_book', 'research_only')),
    ADD COLUMN paper_book_id research_v1.identifier GENERATED ALWAYS AS
        (CASE WHEN run_purpose = 'paper_book' THEN book_id END) STORED,
    DROP CONSTRAINT runs_experiment_id_book_id_policy_version_fkey,
    ADD FOREIGN KEY (experiment_id, paper_book_id, policy_version)
        REFERENCES research_v1.books (experiment_id, book_id, policy_version);

CREATE FUNCTION research_v1.enforce_run_scope_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (
        SELECT FROM research_v1.research_scopes
        WHERE experiment_id = NEW.experiment_id AND scope_id = NEW.book_id
          AND policy_version = NEW.policy_version
    ) THEN
        RAISE EXCEPTION 'Missing research scope or mismatched policy' USING ERRCODE = '23503';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER bind_research_scope BEFORE INSERT ON research_v1.runs
    FOR EACH ROW WHEN (NEW.run_purpose = 'research_only')
    EXECUTE FUNCTION research_v1.enforce_run_scope_binding();

CREATE FUNCTION research_v1.require_paper_run() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    purpose text;
BEGIN
    SELECT run_purpose INTO purpose FROM research_v1.runs
    WHERE experiment_id = NEW.experiment_id AND book_id = NEW.book_id AND run_id = NEW.run_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Missing scoped paper run' USING ERRCODE = '23503';
    ELSIF purpose <> 'paper_book' THEN
        RAISE EXCEPTION 'Research-only runs cannot write %', TG_TABLE_NAME USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER require_paper_run BEFORE INSERT ON research_v1.decisions
    FOR EACH ROW EXECUTE FUNCTION research_v1.require_paper_run();
-- Steps without a decision are valid in paper books and bypass the decision FK.
CREATE TRIGGER require_paper_run BEFORE INSERT ON research_v1.portfolio_steps
    FOR EACH ROW EXECUTE FUNCTION research_v1.require_paper_run();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.runs', 'SELECT')) THEN
        GRANT SELECT ON research_v1.research_scopes TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_checkpoint'
               AND has_table_privilege(oid, 'research_v1.runs', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.research_scopes TO r2p_checkpoint;
    END IF;
END
$$;
