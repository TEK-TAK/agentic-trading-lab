CREATE DOMAIN research_v1.identifier AS text
    CHECK (VALUE ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$');
CREATE DOMAIN research_v1.digest AS text CHECK (VALUE ~ '^[0-9a-f]{64}$');
CREATE DOMAIN research_v1.record_json AS jsonb CHECK (jsonb_typeof(VALUE) = 'object');

CREATE TABLE research_v1.books (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    policy_version research_v1.identifier NOT NULL,
    book_mode text NOT NULL CHECK (book_mode IN ('single_exit_first', 'multi_position_v1')),
    PRIMARY KEY (experiment_id, book_id),
    UNIQUE (experiment_id, book_id, policy_version)
);

CREATE TABLE research_v1.runs (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL UNIQUE,
    policy_version research_v1.identifier NOT NULL,
    request_hash research_v1.digest NOT NULL,
    request research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, run_id),
    FOREIGN KEY (experiment_id, book_id, policy_version)
        REFERENCES research_v1.books (experiment_id, book_id, policy_version),
    CHECK (request @> jsonb_build_object(
        'version', 'r2p.v1', 'experiment_id', experiment_id, 'book_id', book_id,
        'run_id', run_id, 'policy_version', policy_version
    ))
);

-- A request exists before screening. Freeze the input once, never update the request.
CREATE TABLE research_v1.frozen_runs (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    screen_id research_v1.digest NOT NULL,
    snapshot_hash research_v1.digest NOT NULL,
    input_hash research_v1.digest NOT NULL,
    frozen research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, run_id),
    UNIQUE (experiment_id, book_id, run_id, screen_id),
    FOREIGN KEY (experiment_id, book_id, run_id) REFERENCES research_v1.runs,
    CHECK (frozen @> jsonb_build_object(
        'version', 'r2p.v1', 'screen_id', screen_id, 'snapshot_hash', snapshot_hash,
        'manifest', jsonb_build_object('data_class', 'fictional'),
        'request', jsonb_build_object('experiment_id', experiment_id, 'book_id', book_id, 'run_id', run_id)
    ))
);

CREATE TABLE research_v1.run_controls (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    state text NOT NULL CHECK (state IN ('running', 'pause_requested', 'paused', 'cancelled')),
    updated_at timestamptz NOT NULL,
    PRIMARY KEY (experiment_id, book_id, run_id, generation),
    FOREIGN KEY (experiment_id, book_id, run_id) REFERENCES research_v1.runs
);

CREATE TABLE research_v1.run_checkpoints (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    sequence_no integer NOT NULL CHECK (sequence_no >= 0),
    generation bigint NOT NULL,
    stage text NOT NULL CHECK (stage IN (
        'requested', 'screened', 'researching', 'challenged', 'planned', 'blocked', 'observed', 'evaluated'
    )),
    checkpoint research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, run_id, sequence_no),
    FOREIGN KEY (experiment_id, book_id, run_id, generation) REFERENCES research_v1.run_controls,
    CHECK (checkpoint @> jsonb_build_object('version', 'r2p.v1', 'stage', stage, 'generation', generation)),
    CHECK ((CASE WHEN stage = 'requested' THEN checkpoint->'run' ELSE checkpoint#>'{run,request}' END
        @> jsonb_build_object('experiment_id', experiment_id, 'book_id', book_id, 'run_id', run_id)) IS TRUE)
);

CREATE TABLE research_v1.research_packets (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    run_id research_v1.identifier NOT NULL,
    packet_id research_v1.digest NOT NULL,
    packet research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, run_id, packet_id),
    FOREIGN KEY (experiment_id, book_id, run_id) REFERENCES research_v1.frozen_runs,
    CHECK (packet @> jsonb_build_object('version', 'r2p.v1', 'run', jsonb_build_object(
        'request', jsonb_build_object('experiment_id', experiment_id, 'book_id', book_id, 'run_id', run_id)
    )))
);
