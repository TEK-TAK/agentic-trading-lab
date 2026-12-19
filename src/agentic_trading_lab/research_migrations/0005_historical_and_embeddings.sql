CREATE TABLE research_v1.source_authorizations (
    authorization_id research_v1.identifier PRIMARY KEY,
    source_id research_v1.identifier NOT NULL,
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical')),
    permitted_uses text[] NOT NULL CHECK (cardinality(permitted_uses) >= 1),
    prohibited_uses text[] NOT NULL DEFAULT '{}',
    expires_at timestamptz,
    terms_sha256 research_v1.digest NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CHECK (NOT ('virtual_trading_prohibited' = ANY(prohibited_uses))),
    CHECK (NOT (permitted_uses && prohibited_uses))
);

CREATE TABLE research_v1.book_classes (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical')),
    authorization_id research_v1.identifier REFERENCES research_v1.source_authorizations,
    PRIMARY KEY (experiment_id, book_id),
    FOREIGN KEY (experiment_id, book_id) REFERENCES research_v1.books,
    CHECK ((data_class = 'historical') = (authorization_id IS NOT NULL))
);

ALTER TABLE research_v1.evidence_documents
    ADD COLUMN authorization_id research_v1.identifier REFERENCES research_v1.source_authorizations,
    DROP CONSTRAINT evidence_documents_data_class_check,
    ADD CONSTRAINT evidence_documents_data_class_check CHECK (
        data_class IN ('fictional', 'historical')
        AND (data_class = 'historical') = (authorization_id IS NOT NULL)
    );

ALTER TABLE research_v1.frozen_runs
    DROP CONSTRAINT frozen_runs_check,
    ADD CONSTRAINT frozen_runs_check CHECK (
        frozen @> jsonb_build_object(
            'version', 'r2p.v1', 'screen_id', screen_id, 'snapshot_hash', snapshot_hash,
            'request', jsonb_build_object('experiment_id', experiment_id, 'book_id', book_id, 'run_id', run_id)
        )
        AND (frozen#>>'{manifest,data_class}') IN ('fictional', 'historical')
        AND ((frozen#>>'{manifest,data_class}') = 'historical') = ((frozen->'manifest') ? 'authorization_id')
    );

ALTER TABLE research_v1.trials
    DROP CONSTRAINT trials_check,
    ADD CONSTRAINT trials_check CHECK (
        plan @> jsonb_build_object('trial_id', trial_id)
        AND (plan->>'data_class') IN ('fictional', 'historical')
        AND ((plan->>'data_class') = 'historical') = (plan ? 'authorization_id')
    );

ALTER TABLE research_v1.trial_results
    DROP CONSTRAINT trial_results_check,
    ADD CONSTRAINT trial_results_check CHECK (
        result @> jsonb_build_object('trial_id', trial_id)
        AND (result->>'verdict') IN ('engineering only', 'historical paper')
        AND ((result->>'data_class' IS DISTINCT FROM 'historical') = ((result->>'verdict') = 'engineering only'))
    );

CREATE TABLE research_v1.vector_models (
    vector_version research_v1.identifier PRIMARY KEY,
    dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 4096),
    provider_mode text NOT NULL CHECK (provider_mode IN ('synthetic', 'local_approved', 'external_model')),
    model_id research_v1.identifier NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO research_v1.vector_models (vector_version, dimensions, provider_mode, model_id)
VALUES ('d1-synthetic-v1', 3, 'synthetic', 'd1-synthetic-v1');

CREATE TABLE research_v1.passage_embeddings (
    document_id bigint NOT NULL,
    passage_id research_v1.identifier NOT NULL,
    vector_version research_v1.identifier NOT NULL REFERENCES research_v1.vector_models,
    embedding public.vector NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (document_id, passage_id, vector_version),
    FOREIGN KEY (document_id, passage_id) REFERENCES research_v1.evidence_passages
);

CREATE INDEX passage_embeddings_version_idx
    ON research_v1.passage_embeddings (vector_version, document_id);

CREATE FUNCTION research_v1.enforce_class_and_embedding_guards() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    book_class text;
    auth_class text;
    auth_uses text[];
    expected_dims integer;
    v_mode text;
    doc_class text;
    doc_auth text;
BEGIN
    IF TG_TABLE_NAME = 'book_classes' THEN
        IF NEW.data_class = 'historical' THEN
            SELECT data_class, permitted_uses INTO auth_class, auth_uses
            FROM research_v1.source_authorizations WHERE authorization_id = NEW.authorization_id;
            IF auth_class IS DISTINCT FROM 'historical' OR NOT ('paper' = ANY(auth_uses)) THEN
                RAISE EXCEPTION 'Historical book requires a historical authorization with paper permission'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        IF EXISTS (
            SELECT 1 FROM research_v1.frozen_runs f
            WHERE f.experiment_id = NEW.experiment_id AND f.book_id = NEW.book_id
              AND (f.frozen#>>'{manifest,data_class}') IS DISTINCT FROM NEW.data_class
        ) THEN
            RAISE EXCEPTION 'Cannot reclassify a book with existing runs' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    ELSIF TG_TABLE_NAME = 'frozen_runs' THEN
        SELECT bc.data_class INTO book_class
        FROM research_v1.book_classes bc
        WHERE bc.experiment_id = NEW.experiment_id AND bc.book_id = NEW.book_id;
        doc_class := NEW.frozen#>>'{manifest,data_class}';
        IF doc_class = 'historical' THEN
            doc_auth := NEW.frozen#>>'{manifest,authorization_id}';
            SELECT data_class, permitted_uses INTO auth_class, auth_uses
            FROM research_v1.source_authorizations WHERE authorization_id = doc_auth;
            IF book_class IS DISTINCT FROM 'historical'
               OR auth_class IS DISTINCT FROM 'historical'
               OR NOT ('paper' = ANY(auth_uses)) THEN
                RAISE EXCEPTION 'Historical run requires a historical book and authorized paper source'
                    USING ERRCODE = '23514';
            END IF;
        ELSIF book_class = 'historical' THEN
            RAISE EXCEPTION 'Fictional run cannot enter a historical book' USING ERRCODE = '23514';
        END IF;
        IF EXISTS (
            SELECT 1 FROM research_v1.frozen_runs f
            WHERE f.experiment_id = NEW.experiment_id AND f.book_id = NEW.book_id
              AND (f.frozen#>>'{manifest,data_class}') IS DISTINCT FROM doc_class
        ) THEN
            RAISE EXCEPTION 'Mixed fictional and historical runs in the same book' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    ELSIF TG_TABLE_NAME = 'evidence_documents' THEN
        IF NEW.data_class = 'historical' THEN
            SELECT data_class INTO auth_class
            FROM research_v1.source_authorizations WHERE authorization_id = NEW.authorization_id;
            IF auth_class IS DISTINCT FROM 'historical' THEN
                RAISE EXCEPTION 'Historical evidence requires a historical source authorization'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        IF NEW.book_id IS NOT NULL THEN
            SELECT coalesce(bc.data_class, 'fictional') INTO book_class
            FROM research_v1.books b
            LEFT JOIN research_v1.book_classes bc USING (experiment_id, book_id)
            WHERE b.experiment_id = NEW.experiment_id AND b.book_id = NEW.book_id;
            IF book_class IS NOT NULL AND book_class IS DISTINCT FROM NEW.data_class THEN
                RAISE EXCEPTION 'Book-scoped evidence data_class differs from its book'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NEW;
    ELSIF TG_TABLE_NAME = 'trials' THEN
        IF (NEW.plan->>'data_class') = 'historical' THEN
            SELECT data_class INTO auth_class
            FROM research_v1.source_authorizations
            WHERE authorization_id = NEW.plan->>'authorization_id';
            IF auth_class IS DISTINCT FROM 'historical' THEN
                RAISE EXCEPTION 'Historical trial requires a valid historical authorization_id'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NEW;
    ELSIF TG_TABLE_NAME = 'passage_embeddings' THEN
        SELECT dimensions, provider_mode INTO expected_dims, v_mode
        FROM research_v1.vector_models WHERE vector_version = NEW.vector_version;
        IF public.vector_dims(NEW.embedding) <> expected_dims THEN
            RAISE EXCEPTION 'Embedding dimension % differs from vector_version % (%)',
                public.vector_dims(NEW.embedding), NEW.vector_version, expected_dims
                USING ERRCODE = '23514';
        END IF;
        IF v_mode = 'external_model' THEN
            SELECT d.data_class, a.permitted_uses INTO doc_class, auth_uses
            FROM research_v1.evidence_documents d
            LEFT JOIN research_v1.source_authorizations a USING (authorization_id)
            WHERE d.document_id = NEW.document_id;
            IF doc_class = 'historical' AND (auth_uses IS NULL OR NOT ('external_model' = ANY(auth_uses))) THEN
                RAISE EXCEPTION 'External model embeddings require external_model source permission'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NEW;
    END IF;
    RETURN NEW;
END
$$;

DO $$
DECLARE
    relation text;
BEGIN
    FOREACH relation IN ARRAY ARRAY[
        'book_classes', 'frozen_runs', 'evidence_documents', 'trials', 'passage_embeddings'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER enforce_phase2_guards BEFORE INSERT ON research_v1.%I
             FOR EACH ROW EXECUTE FUNCTION research_v1.enforce_class_and_embedding_guards()', relation
        );
    END LOOP;
    FOREACH relation IN ARRAY ARRAY[
        'source_authorizations', 'book_classes', 'vector_models', 'passage_embeddings'
    ] LOOP
        EXECUTE format(
            'CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.%I
             FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation()', relation
        );
    END LOOP;
END
$$;
