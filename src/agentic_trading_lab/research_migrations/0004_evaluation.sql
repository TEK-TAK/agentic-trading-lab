CREATE TABLE research_v1.trials (
    trial_id research_v1.identifier PRIMARY KEY,
    plan_hash research_v1.digest NOT NULL,
    plan research_v1.record_json NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT now(),
    CHECK (plan @> jsonb_build_object('trial_id', trial_id, 'data_class', 'fictional'))
);

-- A new trial name, book or candidate cannot make an inspected period unseen again.
CREATE TABLE research_v1.holdouts (
    session_date date PRIMARY KEY,
    trial_id research_v1.identifier NOT NULL REFERENCES research_v1.trials
);

CREATE TABLE research_v1.trial_results (
    trial_id research_v1.identifier PRIMARY KEY REFERENCES research_v1.trials,
    result_hash research_v1.digest NOT NULL,
    result research_v1.record_json NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    CHECK (result @> jsonb_build_object('trial_id', trial_id, 'verdict', 'engineering only'))
);

CREATE TABLE research_v1.trial_reviews (
    trial_id research_v1.identifier NOT NULL REFERENCES research_v1.trials,
    review_id research_v1.digest NOT NULL,
    review research_v1.record_json NOT NULL,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (trial_id, review_id),
    CHECK (review @> jsonb_build_object('trial_id', trial_id))
);

CREATE TABLE research_v1.export_receipts (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    export_id research_v1.digest NOT NULL,
    payload_hash research_v1.digest NOT NULL,
    status text NOT NULL CHECK (status IN ('confirmed', 'conflict')),
    tracking_run_id research_v1.identifier UNIQUE,
    saved_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (experiment_id, book_id, export_id),
    FOREIGN KEY (experiment_id, book_id, export_id) REFERENCES research_v1.pending_exports,
    CHECK ((status = 'confirmed') = (tracking_run_id IS NOT NULL))
);

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY['trials', 'holdouts', 'trial_results', 'trial_reviews', 'export_receipts'] LOOP
        EXECUTE format(
            'CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.%I
             FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation()', relation
        );
    END LOOP;
END
$$;
