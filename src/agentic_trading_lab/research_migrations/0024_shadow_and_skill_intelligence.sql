-- Cognitive Agent Hypotheses, Horizon Promotions, Playbooks, 1024-D Semantic Vectors & Shadow Evaluations (0024).

ALTER TABLE research_v1.stock_analysis_rows
    DROP CONSTRAINT stock_analysis_rows_venue_check,
    ADD CONSTRAINT stock_analysis_rows_venue_check CHECK (venue IN ('NSE', 'BSE', 'MCX'));

ALTER TABLE research_v1.oms_orders
    DROP CONSTRAINT oms_orders_venue_check,
    ADD CONSTRAINT oms_orders_venue_check CHECK (venue IN ('NSE', 'BSE', 'MCX'));

INSERT INTO research_v1.vector_models (vector_version, dimensions, provider_mode, model_id)
VALUES
    ('local-hash-8d-v1', 8, 'local_approved', 'local-hash-8d-v1'),
    ('vio-titan-1024-v2', 1024, 'external_model', 'vio-amazon-titan-embed-text-v2')
ON CONFLICT (vector_version) DO NOTHING;

CREATE TABLE research_v1.agent_hypotheses (
    hypothesis_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    instrument_key text NOT NULL,
    security_id research_v1.identifier NOT NULL,
    venue text NOT NULL CHECK (venue IN ('NSE', 'BSE', 'MCX')),
    symbol text NOT NULL,
    issuer text NOT NULL,
    asset_class text NOT NULL CHECK (asset_class IN ('EQUITY', 'COMMODITY')),
    decision_ts timestamptz NOT NULL CHECK (isfinite(decision_ts)),
    stability_regime text NOT NULL,
    stability_score numeric(6,2) NOT NULL,
    lgbm_win_prob numeric(6,4) NOT NULL,
    chosen_horizon text NOT NULL CHECK (chosen_horizon IN ('intraday_15m', 'swing_1_5d', 'positional_5_20d', 'abstain')),
    approved boolean NOT NULL,
    confidence_pct integer NOT NULL CHECK (confidence_pct BETWEEN 0 AND 100),
    why_chosen text NOT NULL,
    bull_case text NOT NULL,
    bear_case text NOT NULL,
    critic_verdict text NOT NULL,
    rag_hits integer NOT NULL DEFAULT 0,
    ltp_at_decision numeric(18,2) NOT NULL CHECK (ltp_at_decision > 0),
    expected_net_inr numeric(18,2) NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    thesis research_v1.record_json NOT NULL
);

CREATE INDEX agent_hypotheses_lookup_idx
    ON research_v1.agent_hypotheses (experiment_id, book_id, decision_ts DESC);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.agent_hypotheses
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.position_horizon_transitions (
    transition_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    security_id research_v1.identifier NOT NULL,
    venue text NOT NULL CHECK (venue IN ('NSE', 'BSE', 'MCX')),
    from_horizon text NOT NULL,
    to_horizon text NOT NULL,
    action_taken text NOT NULL CHECK (action_taken IN ('PROMOTE_TO_SWING', 'EARLY_THESIS_EXIT', 'TRAILING_STOP_RAISE')),
    rationale text NOT NULL,
    decision_ts timestamptz NOT NULL CHECK (isfinite(decision_ts)),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    payload research_v1.record_json NOT NULL
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.position_horizon_transitions
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.skill_playbooks (
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    generation bigint NOT NULL CHECK (generation >= 0),
    playbook_version research_v1.identifier NOT NULL,
    rules_text text NOT NULL,
    evolved_from_reason text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    payload research_v1.record_json NOT NULL,
    PRIMARY KEY (experiment_id, book_id, generation)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.skill_playbooks
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.shadow_evaluations (
    shadow_eval_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    security_id research_v1.identifier NOT NULL,
    venue text NOT NULL CHECK (venue IN ('NSE', 'BSE', 'MCX')),
    issuer text NOT NULL,
    sector text NOT NULL,
    rejection_source text NOT NULL CHECK (rejection_source IN ('critic_veto', 'cost_hurdle', 'risk_cap', 'shortlist_cap', 'missed_market_mover')),
    horizon text NOT NULL CHECK (horizon IN ('intraday_15m', 'swing_1_5d', 'positional_5_20d', 'abstain')),
    eval_window text NOT NULL CHECK (eval_window IN ('mark_live', 'mark_15m', 'mark_60m', 'mark_1d', 'mark_5d')),
    decision_ts timestamptz NOT NULL CHECK (isfinite(decision_ts)),
    evaluated_at timestamptz NOT NULL CHECK (isfinite(evaluated_at) AND evaluated_at >= decision_ts),
    entry_price numeric(18,2) NOT NULL CHECK (entry_price > 0),
    mark_price numeric(18,2) NOT NULL CHECK (mark_price > 0),
    hypothetical_net_pnl_inr numeric(18,2) NOT NULL,
    hypothetical_net_bps numeric(12,2) NOT NULL,
    filter_helped boolean NOT NULL,
    lesson_written boolean NOT NULL DEFAULT false,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    payload research_v1.record_json NOT NULL
);

CREATE INDEX shadow_evaluations_lookup_idx
    ON research_v1.shadow_evaluations (experiment_id, book_id, evaluated_at DESC);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.shadow_evaluations
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.skill_intelligence_snapshots (
    snapshot_id research_v1.digest PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    book_id research_v1.identifier NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    active_champion_version research_v1.identifier NOT NULL,
    active_bandit_arm text NOT NULL,
    recommended_notional_inr numeric(18,2) NOT NULL CHECK (recommended_notional_inr >= 0),
    warmup_brier_score numeric(10,6) CHECK (warmup_brier_score IS NULL OR (warmup_brier_score >= 0 AND warmup_brier_score <= 1)),
    critic_precision_pct numeric(6,2) NOT NULL DEFAULT 0,
    filter_saved_inr numeric(18,2) NOT NULL DEFAULT 0,
    missed_winner_inr numeric(18,2) NOT NULL DEFAULT 0,
    realized_net_pnl_inr numeric(18,2) NOT NULL DEFAULT 0,
    summary research_v1.record_json NOT NULL
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.skill_intelligence_snapshots
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.runs', 'SELECT')) THEN
        GRANT SELECT ON
            research_v1.agent_hypotheses, research_v1.position_horizon_transitions,
            research_v1.skill_playbooks, research_v1.shadow_evaluations,
            research_v1.skill_intelligence_snapshots
        TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_checkpoint'
               AND has_table_privilege(oid, 'research_v1.runs', 'INSERT')) THEN
        GRANT SELECT, INSERT ON
            research_v1.agent_hypotheses, research_v1.position_horizon_transitions,
            research_v1.skill_playbooks, research_v1.shadow_evaluations,
            research_v1.skill_intelligence_snapshots
        TO r2p_checkpoint;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_trial'
               AND has_table_privilege(oid, 'research_v1.trials', 'INSERT')) THEN
        GRANT SELECT, INSERT ON
            research_v1.skill_playbooks, research_v1.shadow_evaluations,
            research_v1.skill_intelligence_snapshots
        TO r2p_trial;
    END IF;
END
$$;
