-- Durable standing missions, Autonomous/Assisted controls, and unverified human leads (Tasks 3.1-3.4).
CREATE TABLE research_v1.missions (
    mission_id research_v1.identifier PRIMARY KEY,
    experiment_id research_v1.identifier NOT NULL,
    scope_id research_v1.identifier NOT NULL,
    replay_id research_v1.identifier NOT NULL,
    calendar_version research_v1.identifier NOT NULL DEFAULT 'nse-bse-v1',
    data_class text NOT NULL CHECK (data_class IN ('fictional', 'historical')),
    objective text NOT NULL CHECK (length(btrim(objective)) > 0),
    allowed_issuers text[] NOT NULL DEFAULT '{}',
    max_actions integer NOT NULL CHECK (max_actions > 0),
    max_model_calls integer NOT NULL CHECK (max_model_calls >= 0),
    objective_digest research_v1.digest NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    spec research_v1.record_json NOT NULL
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.missions
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.mission_controls (
    mission_id research_v1.identifier NOT NULL REFERENCES research_v1.missions,
    generation bigint NOT NULL CHECK (generation >= 0),
    lifecycle_state text NOT NULL CHECK (lifecycle_state IN ('unarmed', 'armed', 'paused', 'stopped')),
    interaction_mode text CHECK (interaction_mode IS NULL OR interaction_mode IN ('autonomous', 'assisted')),
    active_assignment_id research_v1.identifier,
    actions_completed integer NOT NULL DEFAULT 0 CHECK (actions_completed >= 0),
    model_calls_used integer NOT NULL DEFAULT 0 CHECK (model_calls_used >= 0),
    current_work_id research_v1.digest,
    next_action text,
    reason text NOT NULL DEFAULT '',
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    PRIMARY KEY (mission_id, generation),
    CHECK ((lifecycle_state = 'armed') = (interaction_mode IS NOT NULL)),
    CHECK ((interaction_mode = 'assisted') = (active_assignment_id IS NOT NULL))
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.mission_controls
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE FUNCTION research_v1.enforce_mission_control_order() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    prev_gen bigint;
    prev_state text;
BEGIN
    SELECT generation, lifecycle_state INTO prev_gen, prev_state
    FROM research_v1.mission_controls
    WHERE mission_id = NEW.mission_id
    ORDER BY generation DESC LIMIT 1;

    IF NOT FOUND THEN
        IF NEW.generation <> 0 OR NEW.lifecycle_state <> 'unarmed' THEN
            RAISE EXCEPTION 'Initial mission control must be generation 0 and unarmed' USING ERRCODE = '23514';
        END IF;
    ELSE
        IF NEW.generation <> prev_gen + 1 THEN
            RAISE EXCEPTION 'Mission control generation must advance by 1' USING ERRCODE = '23505';
        END IF;
        IF prev_state = 'stopped' THEN
            RAISE EXCEPTION 'Stopped mission is terminal and cannot advance' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END
$$;

CREATE TRIGGER enforce_mission_control_order BEFORE INSERT ON research_v1.mission_controls
    FOR EACH ROW EXECUTE FUNCTION research_v1.enforce_mission_control_order();

CREATE TABLE research_v1.mission_action_receipts (
    receipt_id research_v1.digest PRIMARY KEY,
    mission_id research_v1.identifier NOT NULL REFERENCES research_v1.missions,
    action_key research_v1.digest NOT NULL,
    action_kind text NOT NULL CHECK (action_kind IN ('event_investigation', 'held_risk_review', 'assisted_focus')),
    generation bigint NOT NULL CHECK (generation >= 0),
    work_id research_v1.digest,
    status text NOT NULL CHECK (status IN ('completed', 'unavailable', 'deferred_budget', 'skipped')),
    model_calls integer NOT NULL DEFAULT 0 CHECK (model_calls >= 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    receipt research_v1.record_json NOT NULL,
    FOREIGN KEY (mission_id, generation) REFERENCES research_v1.mission_controls (mission_id, generation)
);

CREATE UNIQUE INDEX mission_completed_action_idx
    ON research_v1.mission_action_receipts (mission_id, action_key)
    WHERE status = 'completed';

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.mission_action_receipts
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.assisted_assignments (
    assignment_id research_v1.identifier PRIMARY KEY,
    parent_mission_id research_v1.identifier NOT NULL REFERENCES research_v1.missions,
    parent_generation bigint NOT NULL CHECK (parent_generation >= 0),
    assisted_generation bigint NOT NULL CHECK (assisted_generation > parent_generation),
    origin text NOT NULL CHECK (length(btrim(origin)) > 0),
    prompt text NOT NULL CHECK (length(btrim(prompt)) > 0),
    target_issuers text[] NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL CHECK (isfinite(created_at)),
    expires_at timestamptz NOT NULL CHECK (isfinite(expires_at) AND expires_at > created_at),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    assignment research_v1.record_json NOT NULL,
    FOREIGN KEY (parent_mission_id, parent_generation)
        REFERENCES research_v1.mission_controls (mission_id, generation),
    FOREIGN KEY (parent_mission_id, assisted_generation)
        REFERENCES research_v1.mission_controls (mission_id, generation)
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.assisted_assignments
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.assisted_resolutions (
    assignment_id research_v1.identifier PRIMARY KEY REFERENCES research_v1.assisted_assignments,
    resolution text NOT NULL CHECK (resolution IN ('completed', 'cancelled', 'expired')),
    restored_parent boolean NOT NULL,
    resolved_generation bigint CHECK (resolved_generation IS NULL OR resolved_generation >= 0),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at))
);

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.assisted_resolutions
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

CREATE TABLE research_v1.human_leads (
    lead_id research_v1.identifier PRIMARY KEY,
    mission_id research_v1.identifier REFERENCES research_v1.missions,
    origin text NOT NULL CHECK (origin IN ('operator_api', 'operator_ui', 'obsidian_vault')),
    author text NOT NULL CHECK (length(btrim(author)) > 0),
    trust_level text NOT NULL DEFAULT 'unverified_lead' CHECK (trust_level = 'unverified_lead'),
    prompt text NOT NULL CHECK (length(btrim(prompt)) > 0),
    as_of timestamptz NOT NULL CHECK (isfinite(as_of)),
    verdict text NOT NULL CHECK (verdict IN ('confirmed', 'contradicted', 'unknown')),
    source_path text,
    content_sha256 research_v1.digest NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp() CHECK (isfinite(recorded_at)),
    payload research_v1.record_json NOT NULL
);

CREATE UNIQUE INDEX human_leads_vault_dedup_idx
    ON research_v1.human_leads (origin, source_path, content_sha256)
    WHERE source_path IS NOT NULL;

CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON research_v1.human_leads
    FOR EACH STATEMENT EXECUTE FUNCTION research_v1.reject_mutation();

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_reader'
               AND has_table_privilege(oid, 'research_v1.runs', 'SELECT')) THEN
        GRANT SELECT ON
            research_v1.missions, research_v1.mission_controls, research_v1.mission_action_receipts,
            research_v1.assisted_assignments, research_v1.assisted_resolutions, research_v1.human_leads
        TO r2p_reader;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_checkpoint'
               AND has_table_privilege(oid, 'research_v1.runs', 'INSERT')) THEN
        GRANT SELECT, INSERT ON
            research_v1.missions, research_v1.mission_controls, research_v1.mission_action_receipts,
            research_v1.assisted_assignments, research_v1.assisted_resolutions, research_v1.human_leads
        TO r2p_checkpoint;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_ingest'
               AND has_table_privilege(oid, 'research_v1.evidence_documents', 'INSERT')) THEN
        GRANT SELECT, INSERT ON research_v1.human_leads TO r2p_ingest;
    END IF;
END
$$;
