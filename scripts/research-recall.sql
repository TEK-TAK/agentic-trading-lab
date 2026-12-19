-- Only for the separate recall project, after research-memory.sql.
BEGIN;
ALTER TABLE research.decisions ADD COLUMN recall jsonb NOT NULL
    CHECK (jsonb_typeof(recall) = 'array');
COMMIT;
