CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;

CREATE TABLE research_v1.evidence_documents (
    document_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id research_v1.identifier NOT NULL,
    scope text NOT NULL,
    experiment_id research_v1.identifier,
    book_id research_v1.identifier,
    data_class text NOT NULL CHECK (data_class = 'fictional'),
    evidence_id research_v1.identifier NOT NULL,
    revision_id research_v1.identifier NOT NULL,
    supersedes_revision_id research_v1.identifier,
    evidence_type text NOT NULL CHECK (evidence_type IN ('note', 'settled_case', 'lesson')),
    issuer_id research_v1.identifier NOT NULL,
    trading_horizon research_v1.identifier NOT NULL,
    scope_level text NOT NULL CHECK (scope_level IN ('issuer', 'sector', 'market', 'global')),
    granularity research_v1.identifier NOT NULL,
    source_path text NOT NULL,
    title text NOT NULL,
    document_sha256 research_v1.digest NOT NULL,
    publication_status text NOT NULL CHECK (publication_status IN ('draft', 'approved')),
    access_roles text[] NOT NULL,
    observation_date date,
    published_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL,
    available_from timestamptz NOT NULL,
    requires_settlement boolean NOT NULL,
    settlement_status text CHECK (settlement_status IN ('settled', 'unsettled')),
    settled_at timestamptz,
    FOREIGN KEY (experiment_id, book_id) REFERENCES research_v1.books,
    UNIQUE NULLS NOT DISTINCT (batch_id, experiment_id, book_id, revision_id),
    CHECK (
        (scope = 'shared_fixture' AND experiment_id IS NULL AND book_id IS NULL) OR
        (scope = 'experiment' AND experiment_id IS NOT NULL AND book_id IS NULL) OR
        (scope = 'book' AND experiment_id IS NOT NULL AND book_id IS NOT NULL)
    ),
    CHECK (evidence_type = 'note' OR scope = 'book'),
    CHECK (available_from >= published_at AND available_from >= received_at),
    CHECK (evidence_type <> 'settled_case' OR requires_settlement),
    CHECK (NOT requires_settlement OR settlement_status IS NOT NULL),
    CHECK ((settlement_status IS NOT DISTINCT FROM 'settled') = (settled_at IS NOT NULL)),
    CHECK (settled_at IS NULL OR settled_at <= available_from)
);

CREATE INDEX evidence_scope_time_idx ON research_v1.evidence_documents
    (batch_id, experiment_id, book_id, issuer_id, trading_horizon, available_from);

-- References are local to a revision. A text match cannot bind a sibling book's revision.
CREATE TABLE research_v1.evidence_passages (
    document_id bigint NOT NULL REFERENCES research_v1.evidence_documents,
    passage_id research_v1.identifier NOT NULL,
    heading text NOT NULL,
    passage text NOT NULL,
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english', heading || ' ' || passage)) STORED,
    synthetic_embedding public.vector(3),
    vector_version research_v1.identifier,
    PRIMARY KEY (document_id, passage_id),
    CHECK ((synthetic_embedding IS NULL) = (vector_version IS NULL))
);
CREATE INDEX evidence_text_idx ON research_v1.evidence_passages USING gin (search_vector);
