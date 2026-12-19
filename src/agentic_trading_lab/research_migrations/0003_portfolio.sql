CREATE TABLE research_v1.decisions (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    decision_id research_v1.digest NOT NULL,
    receipt research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, decision_id),
    UNIQUE (experiment_id, book_id, run_id, decision_id),
    FOREIGN KEY (experiment_id, book_id, run_id, decision_id)
        REFERENCES research_v1.frozen_runs (experiment_id, book_id, run_id, screen_id),
    CHECK (receipt @> jsonb_build_object(
        'decision_id', decision_id, 'paper_only', true, 'live_orders_enabled', false
    ))
);

CREATE TABLE research_v1.reviews (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    decision_id research_v1.digest NOT NULL,
    review_id research_v1.digest NOT NULL,
    result research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, decision_id, review_id),
    FOREIGN KEY (experiment_id, book_id, decision_id) REFERENCES research_v1.decisions,
    CHECK (result @> jsonb_build_object('decision_id', decision_id))
);

CREATE TABLE research_v1.portfolio_steps (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    step integer NOT NULL CHECK (step >= 0),
    as_of timestamptz NOT NULL,
    decision_id research_v1.digest,
    cash numeric(18,2) NOT NULL CHECK (cash >= 0 AND cash <> 'NaN'),
    unsettled numeric(18,2) NOT NULL CHECK (unsettled BETWEEN 0 AND cash),
    snapshot research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, step),
    UNIQUE (experiment_id, book_id, as_of),
    FOREIGN KEY (experiment_id, book_id, run_id) REFERENCES research_v1.runs,
    FOREIGN KEY (experiment_id, book_id, run_id, decision_id)
        REFERENCES research_v1.decisions (experiment_id, book_id, run_id, decision_id)
);

CREATE TABLE research_v1.positions (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    step integer NOT NULL,
    security_id research_v1.identifier NOT NULL,
    venue text NOT NULL CHECK (venue IN ('NSE', 'BSE')),
    shares integer NOT NULL CHECK (shares > 0),
    basis_inr numeric(18,2) NOT NULL CHECK (basis_inr >= 0 AND basis_inr <> 'NaN'),
    PRIMARY KEY (experiment_id, book_id, step, security_id, venue),
    FOREIGN KEY (experiment_id, book_id, step) REFERENCES research_v1.portfolio_steps
);

-- The score may belong to an earlier session than the step that revealed it.
CREATE TABLE research_v1.pending_exports (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    export_id research_v1.digest NOT NULL,
    step integer NOT NULL,
    decision_id research_v1.digest NOT NULL,
    review_id research_v1.digest NOT NULL,
    payload research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, export_id),
    UNIQUE (experiment_id, book_id, decision_id, review_id),
    FOREIGN KEY (experiment_id, book_id, step) REFERENCES research_v1.portfolio_steps,
    FOREIGN KEY (experiment_id, book_id, decision_id, review_id) REFERENCES research_v1.reviews,
    CHECK (payload @> jsonb_build_object(
        'version', 'r2p.v1', 'book_step', step, 'score', jsonb_build_object(
            'decision_id', decision_id, 'review_id', review_id,
            'run', jsonb_build_object('request', jsonb_build_object('experiment_id', experiment_id, 'book_id', book_id))
        )
    )),
    CHECK (((payload#>>'{score,scored}')::integer > 0) IS TRUE)
);

CREATE FUNCTION research_v1.reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'research_v1.% is append-only', TG_TABLE_NAME USING ERRCODE = '55000';
END
$$;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY[
        'books', 'runs', 'frozen_runs', 'run_controls', 'run_checkpoints', 'research_packets',
        'evidence_documents', 'evidence_passages', 'decisions', 'reviews', 'portfolio_steps',
        'positions', 'pending_exports'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.%I
             FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation()', relation
        );
    END LOOP;
END
$$;
