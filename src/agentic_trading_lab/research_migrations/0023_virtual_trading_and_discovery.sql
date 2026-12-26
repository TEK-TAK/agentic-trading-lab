-- Staged Paper -> Shadow -> Live OMS execution, rolling <= decision_ts discovery,
-- 30s broker reconciliation, and objective-gated autonomous Champion promotion (0023).

ALTER TABLE research_v1.source_authorizations
    DROP CONSTRAINT source_authorizations_data_class_check,
    ADD CONSTRAINT source_authorizations_data_class_check CHECK (
        data_class IN ('fictional', 'historical', 'forward_paper', 'shadow_live', 'live_broker')
    );

ALTER TABLE research_v1.book_classes
    ADD COLUMN execution_mode text NOT NULL DEFAULT 'fictional'
        CHECK (execution_mode IN ('fictional', 'forward_paper', 'shadow_live', 'live_broker')),
    DROP CONSTRAINT book_classes_data_class_check,
    DROP CONSTRAINT book_classes_check,
    ADD CONSTRAINT book_classes_data_class_check CHECK (
        data_class IN ('fictional', 'historical', 'forward_paper', 'shadow_live', 'live_broker')
    ),
    ADD CONSTRAINT book_classes_check CHECK (
        (data_class <> 'fictional') = (authorization_id IS NOT NULL)
        AND (data_class = 'fictional' OR execution_mode <> 'fictional' OR data_class = 'historical')
    );

ALTER TABLE research_v1.missions
    ADD COLUMN execution_mode text NOT NULL DEFAULT 'fictional'
        CHECK (execution_mode IN ('fictional', 'forward_paper', 'shadow_live', 'live_broker')),
    DROP CONSTRAINT missions_data_class_check,
    ADD CONSTRAINT missions_data_class_check CHECK (
        data_class IN ('fictional', 'historical', 'forward_paper', 'shadow_live', 'live_broker')
    );

ALTER TABLE research_v1.evidence_documents
    DROP CONSTRAINT evidence_documents_data_class_check,
    ADD CONSTRAINT evidence_documents_data_class_check CHECK (
        data_class IN ('fictional', 'historical', 'forward_paper', 'shadow_live', 'live_broker')
        AND (data_class <> 'fictional') = (authorization_id IS NOT NULL)
    );

ALTER TABLE research_v1.frozen_runs
    DROP CONSTRAINT frozen_runs_check,
    ADD CONSTRAINT frozen_runs_check CHECK (
        frozen @> jsonb_build_object(
            'version', 'r2p.v1', 'screen_id', screen_id, 'snapshot_hash', snapshot_hash,
            'request', jsonb_build_object('experiment_id', experiment_id, 'book_id', book_id, 'run_id', run_id)
        )
        AND (frozen#>>'{manifest,data_class}') IN ('fictional', 'historical', 'forward_paper', 'shadow_live', 'live_broker')
        AND ((frozen#>>'{manifest,data_class}') <> 'fictional') = ((frozen->'manifest') ? 'authorization_id')
    );

ALTER TABLE research_v1.decisions
    DROP CONSTRAINT decisions_check,
    ADD CONSTRAINT decisions_check CHECK (
        receipt @> jsonb_build_object('decision_id', decision_id)
        AND (
            receipt @> jsonb_build_object('paper_only', true, 'live_orders_enabled', false)
            OR (
                (receipt->>'execution_mode') IN ('fictional', 'forward_paper', 'shadow_live', 'live_broker')
                AND jsonb_typeof(receipt->'paper_only') = 'boolean'
                AND jsonb_typeof(receipt->'live_orders_enabled') = 'boolean'
                AND ((receipt->>'live_orders_enabled')::boolean = ((receipt->>'execution_mode') = 'live_broker'))
                AND ((receipt->>'paper_only')::boolean = ((receipt->>'execution_mode') <> 'live_broker'))
            )
        )
    );

ALTER TABLE research_v1.trials
    DROP CONSTRAINT trials_check,
    ADD CONSTRAINT trials_check CHECK (
        plan @> jsonb_build_object('trial_id', trial_id)
        AND (plan->>'data_class') IN ('fictional', 'historical', 'forward_paper', 'shadow_live', 'live_broker')
        AND ((plan->>'data_class') <> 'fictional') = (plan ? 'authorization_id')
    );

ALTER TABLE research_v1.trial_results
    DROP CONSTRAINT trial_results_check,
    ADD CONSTRAINT trial_results_check CHECK (
        result @> jsonb_build_object('trial_id', trial_id)
        AND (result->>'verdict') IN ('engineering only', 'historical paper', 'forward paper', 'shadow live', 'live broker')
        AND (((result->>'data_class') IS NULL OR (result->>'data_class') = 'fictional')
             = ((result->>'verdict') = 'engineering only'))
    );

CREATE OR REPLACE FUNCTION research_v1.enforce_class_and_embedding_guards() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    book_class text;
    auth_class text;
    auth_uses text[];
    expected_dims integer;
    v_mode text;
    doc_class text;
    doc_auth text;
    req_use text;
BEGIN
    IF TG_TABLE_NAME = 'book_classes' THEN
        IF NEW.data_class <> 'fictional' THEN
            req_use := CASE WHEN NEW.data_class = 'live_broker' OR NEW.execution_mode = 'live_broker'
                            THEN 'live_execution' ELSE 'paper' END;
            SELECT data_class, permitted_uses INTO auth_class, auth_uses
            FROM research_v1.source_authorizations WHERE authorization_id = NEW.authorization_id;
            IF auth_class IS DISTINCT FROM NEW.data_class OR NOT (req_use = ANY(auth_uses)) THEN
                RAISE EXCEPTION 'Book class % requires matching authorization with % permission',
                    NEW.data_class, req_use USING ERRCODE = '23514';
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
        IF doc_class <> 'fictional' THEN
            req_use := CASE WHEN doc_class = 'live_broker' THEN 'live_execution' ELSE 'paper' END;
            doc_auth := NEW.frozen#>>'{manifest,authorization_id}';
            SELECT data_class, permitted_uses INTO auth_class, auth_uses
            FROM research_v1.source_authorizations WHERE authorization_id = doc_auth;
            IF book_class IS DISTINCT FROM doc_class
               OR auth_class IS DISTINCT FROM doc_class
               OR NOT (req_use = ANY(auth_uses)) THEN
                RAISE EXCEPTION 'Run of class % requires matching book class and authorized % source',
                    doc_class, req_use USING ERRCODE = '23514';
            END IF;
        ELSIF book_class IS NOT NULL AND book_class <> 'fictional' THEN
            RAISE EXCEPTION 'Fictional run cannot enter a % book', book_class USING ERRCODE = '23514';
        END IF;
        IF EXISTS (
            SELECT 1 FROM research_v1.frozen_runs f
            WHERE f.experiment_id = NEW.experiment_id AND f.book_id = NEW.book_id
              AND (f.frozen#>>'{manifest,data_class}') IS DISTINCT FROM doc_class
        ) THEN
            RAISE EXCEPTION 'Mixed data_class runs in the same book' USING ERRCODE = '23514';
        END IF;
        RETURN NEW;
    ELSIF TG_TABLE_NAME = 'evidence_documents' THEN
        IF NEW.data_class <> 'fictional' THEN
            SELECT data_class INTO auth_class
            FROM research_v1.source_authorizations WHERE authorization_id = NEW.authorization_id;
            IF auth_class IS DISTINCT FROM NEW.data_class THEN
                RAISE EXCEPTION 'Non-fictional evidence requires a matching source authorization'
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
        doc_class := NEW.plan->>'data_class';
        IF doc_class <> 'fictional' THEN
            SELECT data_class INTO auth_class
            FROM research_v1.source_authorizations
            WHERE authorization_id = NEW.plan->>'authorization_id';
            IF auth_class IS DISTINCT FROM doc_class THEN
                RAISE EXCEPTION 'Non-fictional trial requires a matching authorization_id'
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
            IF doc_class <> 'fictional' AND (auth_uses IS NULL OR NOT ('external_model' = ANY(auth_uses))) THEN
                RAISE EXCEPTION 'External model embeddings require external_model source permission'
                    USING ERRCODE = '23514';
            END IF;
        END IF;
        RETURN NEW;
    END IF;
    RETURN NEW;
END
$$;

-- Rolling <= decision_ts Stage 1 universe analysis & shortlist tables
CREATE TABLE research_v1.discovery_shortlists (
    shortlist_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical', 'forward_paper', 'shadow_live', 'live_broker')),
    decision_ts timestamptz NOT NULL CHECK (isfinite(decision_ts)),
    universe_count integer NOT NULL CHECK (universe_count >= 0),
    eligible_count integer NOT NULL CHECK (eligible_count >= 0 AND eligible_count <= universe_count),
    shortlist_codes text[] NOT NULL DEFAULT '{}',
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    summary research_v1.record_json NOT NULL,
    CHECK (cardinality(shortlist_codes) <= 20)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.discovery_shortlists
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.stock_analysis_rows (
    shortlist_id research_v1.digest NOT NULL REFERENCES research_v1.discovery_shortlists,
    security_id research_v1.identifier NOT NULL,
    venue text NOT NULL CHECK (venue IN ('NSE', 'BSE')),
    decision_ts timestamptz NOT NULL CHECK (isfinite(decision_ts)),
    eligible boolean NOT NULL,
    exclusion_reason text,
    horizon text NOT NULL CHECK (horizon IN ('intraday_15m', 'swing_1_5d', 'positional_5_20d', 'abstain')),
    proposal_action text NOT NULL CHECK (proposal_action IN ('BUY', 'HOLD', 'REDUCE', 'EXIT', 'SKIP')),
    expected_net_inr numeric(18,2),
    analysis research_v1.record_json NOT NULL,
    PRIMARY KEY (shortlist_id, security_id, venue)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.stock_analysis_rows
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

-- Stale-work & live market status revalidation gatekeeper receipts
CREATE TABLE research_v1.action_revalidations (
    revalidation_id research_v1.digest PRIMARY KEY,
    mission_id research_v1.identifier NOT NULL REFERENCES research_v1.missions,
    action_key research_v1.digest NOT NULL,
    decision_ts timestamptz NOT NULL CHECK (isfinite(decision_ts)),
    market_status text NOT NULL CHECK (market_status IN ('open', 'closed', 'holiday', 'halted', 'stale', 'unknown')),
    price_drift_bps numeric(12,2),
    verdict text NOT NULL CHECK (verdict IN ('accept', 're_evaluate', 'decline_stale')),
    reason text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    receipt research_v1.record_json NOT NULL
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.action_revalidations
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

-- Warm-up & Paper-to-Live graduation receipts
CREATE TABLE research_v1.warmup_calibrations (
    calibration_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    stage text NOT NULL CHECK (stage IN ('historical_warmup', 'paper_graduation')),
    passed boolean NOT NULL,
    settled_trades integer NOT NULL CHECK (settled_trades >= 0),
    net_return_bps numeric(12,2) NOT NULL,
    brier_score numeric(10,6) NOT NULL CHECK (brier_score >= 0 AND brier_score <= 1),
    deflated_sharpe numeric(10,4) NOT NULL,
    max_drawdown_bps numeric(12,2) NOT NULL CHECK (max_drawdown_bps >= 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    receipt research_v1.record_json NOT NULL
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.warmup_calibrations
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

-- Dual-mode OMS order audit log (Paper L2, Shadow Live, and Live Broker OMS)
CREATE TABLE research_v1.oms_orders (
    oms_event_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    client_order_id research_v1.identifier NOT NULL,
    execution_mode text NOT NULL CHECK (execution_mode IN ('fictional', 'forward_paper', 'shadow_live', 'live_broker')),
    security_id research_v1.identifier NOT NULL,
    venue text NOT NULL CHECK (venue IN ('NSE', 'BSE')),
    side text NOT NULL CHECK (side IN ('BUY', 'SELL')),
    order_type text NOT NULL CHECK (order_type IN ('LIMIT', 'SL_M', 'GTT_OCO', 'MARKET_SQUARE_OFF')),
    horizon text NOT NULL CHECK (horizon IN ('intraday_15m', 'swing_1_5d', 'positional_5_20d')),
    quantity integer NOT NULL CHECK (quantity > 0),
    filled_quantity integer NOT NULL DEFAULT 0 CHECK (filled_quantity >= 0 AND filled_quantity <= quantity),
    limit_price numeric(18,2) CHECK (limit_price IS NULL OR limit_price > 0),
    trigger_price numeric(18,2) CHECK (trigger_price IS NULL OR trigger_price > 0),
    average_fill_price numeric(18,2) CHECK (average_fill_price IS NULL OR average_fill_price > 0),
    charges_inr numeric(18,2) NOT NULL DEFAULT 0 CHECK (charges_inr >= 0),
    status text NOT NULL CHECK (status IN ('ACCEPTED', 'PARTIAL', 'COMPLETE', 'CANCELLED', 'REJECTED', 'BLOCKED_RISK', 'BLOCKED_COMPLIANCE')),
    broker_order_id text,
    sebi_ops_count integer NOT NULL DEFAULT 1 CHECK (sebi_ops_count >= 0 AND sebi_ops_count < 10),
    static_ip_verified boolean NOT NULL DEFAULT false,
    decision_ts timestamptz NOT NULL CHECK (isfinite(decision_ts)),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    payload research_v1.record_json NOT NULL,
    CHECK (execution_mode <> 'live_broker' OR status IN ('BLOCKED_RISK', 'BLOCKED_COMPLIANCE') OR static_ip_verified IS TRUE)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.oms_orders
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

-- 30-second live broker position, margin & order-book reconciliation log
CREATE TABLE research_v1.oms_reconciliations (
    reconciliation_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    execution_mode text NOT NULL CHECK (execution_mode IN ('forward_paper', 'shadow_live', 'live_broker')),
    checked_at timestamptz NOT NULL CHECK (isfinite(checked_at)),
    matched boolean NOT NULL,
    protective_halt_triggered boolean NOT NULL DEFAULT false,
    discrepancy_summary text NOT NULL DEFAULT '',
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    snapshot research_v1.record_json NOT NULL
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.oms_reconciliations
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

-- Generation-ordered Active Champion Bindings (autonomous objective gate + auto-rollback)
CREATE TABLE research_v1.active_champion_bindings (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    champion_version research_v1.identifier NOT NULL,
    previous_champion_version research_v1.identifier,
    promotion_source text NOT NULL CHECK (promotion_source IN (
        'bootstrap', 'objective_auto_gate', 'human_review', 'auto_drift_rollback', 'manual_rollback'
    )),
    trial_id research_v1.identifier,
    settled_trades integer NOT NULL DEFAULT 0 CHECK (settled_trades >= 0),
    net_edge_bps numeric(12,2) NOT NULL DEFAULT 0,
    deflated_sharpe numeric(10,4) NOT NULL DEFAULT 0,
    brier_score numeric(10,6) CHECK (brier_score IS NULL OR (brier_score >= 0 AND brier_score <= 1)),
    max_drawdown_bps numeric(12,2) NOT NULL DEFAULT 0 CHECK (max_drawdown_bps >= 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    binding research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, generation),
    CHECK ((generation = 0) = (promotion_source = 'bootstrap' AND previous_champion_version IS NULL)),
    CHECK (promotion_source <> 'objective_auto_gate'
           OR (settled_trades >= 30 AND net_edge_bps > 0 AND deflated_sharpe > 0))
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.active_champion_bindings
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE FUNCTION research_v1.enforce_champion_binding_order() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prev_gen bigint;
    prev_champ text;
BEGIN
    SELECT generation, champion_version INTO prev_gen, prev_champ
    FROM research_v1.active_champion_bindings
    WHERE experiment_id = NEW.experiment_id AND book_id = NEW.book_id
    ORDER BY generation DESC LIMIT 1;

    IF NOT FOUND THEN
        IF NEW.generation <> 0 OR NEW.promotion_source <> 'bootstrap' THEN
            RAISE EXCEPTION 'Initial champion binding must be generation 0 bootstrap' USING ERRCODE = '23514';
        END IF;
    ELSE
        IF NEW.generation <> prev_gen + 1 THEN
            RAISE EXCEPTION 'Champion binding generation must advance by 1' USING ERRCODE = '23505';
        END IF;
        IF NEW.previous_champion_version IS DISTINCT FROM prev_champ THEN
            RAISE EXCEPTION 'previous_champion_version must match active champion %', prev_champ USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER enforce_champion_binding_order BEFORE INSERT ON research_v1.active_champion_bindings
    FOR EACH ROW EXECUTE FUNCTION research_v1.enforce_champion_binding_order();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.runs', 'SELECT')) THEN
        GRANT SELECT ON
            research_v1.discovery_shortlists, research_v1.stock_analysis_rows,
            research_v1.action_revalidations, research_v1.warmup_calibrations,
            research_v1.oms_orders, research_v1.oms_reconciliations,
            research_v1.active_champion_bindings
        TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_checkpoint'
               AND has_table_privilege(oid, 'research_v1.runs', 'INSERT')) THEN
        GRANT SELECT, INSERT ON
            research_v1.discovery_shortlists, research_v1.stock_analysis_rows,
            research_v1.action_revalidations, research_v1.warmup_calibrations,
            research_v1.oms_orders, research_v1.oms_reconciliations,
            research_v1.active_champion_bindings
        TO r2p_checkpoint;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_trial'
               AND has_table_privilege(oid, 'research_v1.trials', 'INSERT')) THEN
        GRANT SELECT, INSERT ON
            research_v1.warmup_calibrations, research_v1.active_champion_bindings
        TO r2p_trial;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_review'
               AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.active_champion_bindings TO r2p_review;
    END IF;
END
$$;
