-- Owner only, after migrate-research, in the same transaction as the fresh peer roles.
\set ON_ERROR_STOP on
DO $$
BEGIN
    IF current_setting('cluster_name') <> 'r2p-supervised-test'
       OR current_setting('listen_addresses') <> '' OR inet_server_addr() IS NOT NULL
       OR current_database() <> 'postgres' OR current_user <> 'postgres'
       OR EXISTS (SELECT FROM research_v1.books)
       OR EXISTS (SELECT FROM research_v1.research_scopes)
       OR to_regnamespace('research') IS NOT NULL OR to_regclass('public.runs') IS NOT NULL THEN
        RAISE EXCEPTION 'Expected a fresh, socket-only supervised test project';
    END IF;
    IF (SELECT count(*) FROM pg_roles
        WHERE rolname IN ('r2p_checkpoint', 'r2p_reader', 'r2p_tracking')
          AND rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
          AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid)) <> 3 THEN
        RAISE EXCEPTION 'Expected three restricted peer roles with no memberships';
    END IF;
    IF EXISTS (
        SELECT FROM pg_roles
        WHERE rolname IN ('r2p_ingest', 'r2p_trial', 'r2p_review')
          AND (NOT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
               OR EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid))
    ) THEN
        RAISE EXCEPTION 'Optional Phase 2 roles must be restricted login roles with no memberships';
    END IF;
END
$$;

REVOKE ALL ON DATABASE postgres FROM PUBLIC;
GRANT CONNECT ON DATABASE postgres TO r2p_checkpoint, r2p_reader, r2p_tracking;
REVOKE ALL ON SCHEMA public, research_v1 FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO r2p_reader;
GRANT USAGE ON SCHEMA research_v1 TO r2p_reader, r2p_checkpoint;
GRANT SELECT ON
    research_v1.evidence_documents, research_v1.evidence_passages,
    research_v1.readiness_observations, research_v1.market_events,
    research_v1.collection_revisions, research_v1.collection_cursors,
    research_v1.event_work, research_v1.replay_controls, research_v1.replay_steps,
    research_v1.exposure_relationships, research_v1.advisory_assessments,
    research_v1.trials, research_v1.holdouts, research_v1.trial_results,
    research_v1.trial_reviews, research_v1.trial_export_receipts,
    research_v1.drift_reports, research_v1.drift_drafts, research_v1.drift_reviews,
    research_v1.review_revocations,
    research_v1.active_research_grants,
    research_v1.source_authorizations, research_v1.book_classes,
    research_v1.vector_models, research_v1.passage_embeddings
TO r2p_reader;
GRANT SELECT ON
    research_v1.source_authorizations, research_v1.book_classes, research_v1.vector_models,
    research_v1.books, research_v1.runs, research_v1.frozen_runs,
    research_v1.run_controls, research_v1.run_checkpoints, research_v1.research_packets,
    research_v1.decisions, research_v1.reviews, research_v1.portfolio_steps,
    research_v1.positions, research_v1.pending_exports, research_v1.export_receipts,
    research_v1.connected_run_links, research_v1.connected_stage_receipts, research_v1.research_scopes,
    research_v1.missions, research_v1.mission_controls, research_v1.mission_action_receipts,
    research_v1.assisted_assignments, research_v1.assisted_resolutions, research_v1.human_leads,
    research_v1.discovery_shortlists, research_v1.stock_analysis_rows,
    research_v1.action_revalidations, research_v1.warmup_calibrations,
    research_v1.oms_orders, research_v1.oms_reconciliations,
    research_v1.active_champion_bindings,
    research_v1.agent_hypotheses, research_v1.position_horizon_transitions,
    research_v1.skill_playbooks, research_v1.shadow_evaluations, research_v1.skill_intelligence_snapshots
TO r2p_reader, r2p_checkpoint;
GRANT INSERT ON
    research_v1.books, research_v1.book_classes, research_v1.runs, research_v1.frozen_runs,
    research_v1.run_controls, research_v1.run_checkpoints, research_v1.research_packets,
    research_v1.decisions, research_v1.reviews, research_v1.portfolio_steps,
    research_v1.positions, research_v1.pending_exports, research_v1.export_receipts,
    research_v1.connected_run_links, research_v1.connected_stage_receipts, research_v1.research_scopes,
    research_v1.missions, research_v1.mission_controls, research_v1.mission_action_receipts,
    research_v1.assisted_assignments, research_v1.assisted_resolutions, research_v1.human_leads,
    research_v1.discovery_shortlists, research_v1.stock_analysis_rows,
    research_v1.action_revalidations, research_v1.warmup_calibrations,
    research_v1.oms_orders, research_v1.oms_reconciliations,
    research_v1.active_champion_bindings,
    research_v1.agent_hypotheses, research_v1.position_horizon_transitions,
    research_v1.skill_playbooks, research_v1.shadow_evaluations, research_v1.skill_intelligence_snapshots
TO r2p_checkpoint;
GRANT SELECT, INSERT ON research_v1.replay_controls, research_v1.advisory_assessments TO r2p_checkpoint;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_ingest') THEN
        GRANT CONNECT ON DATABASE postgres TO r2p_ingest;
        GRANT USAGE ON SCHEMA public, research_v1 TO r2p_ingest;
        GRANT USAGE, SELECT ON SEQUENCE research_v1.evidence_documents_document_id_seq TO r2p_ingest;
        GRANT SELECT ON research_v1.book_classes, research_v1.source_authorizations,
            research_v1.ingestion_grants, research_v1.ingestion_revocations TO r2p_ingest;
        GRANT INSERT ON research_v1.readiness_observations TO r2p_ingest;
        GRANT SELECT ON research_v1.event_work, research_v1.replay_controls TO r2p_ingest;
        GRANT INSERT (work_id, scope_id, snapshot_id, event_id, content_hash, cutoff, kind, rule_version,
                      queued_at, deadline, available_at),
              UPDATE (state, attempts, available_at, generation, lease_until, last_error, report, published_at)
            ON research_v1.event_work TO r2p_ingest;
        GRANT SELECT, INSERT ON
            research_v1.market_events, research_v1.replay_steps,
            research_v1.collection_revisions, research_v1.collection_cursors,
            research_v1.exposure_relationships, research_v1.advisory_assessments,
            research_v1.evidence_documents,
            research_v1.evidence_passages, research_v1.vector_models, research_v1.passage_embeddings,
            research_v1.human_leads
        TO r2p_ingest;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_trial') THEN
        GRANT CONNECT ON DATABASE postgres TO r2p_trial;
        GRANT USAGE ON SCHEMA public, research_v1 TO r2p_trial;
        GRANT SELECT ON
            research_v1.source_authorizations, research_v1.book_classes,
            research_v1.evidence_documents, research_v1.evidence_passages,
            research_v1.vector_models, research_v1.passage_embeddings,
            research_v1.books, research_v1.runs, research_v1.frozen_runs,
            research_v1.run_controls, research_v1.run_checkpoints, research_v1.research_packets,
            research_v1.decisions, research_v1.reviews, research_v1.portfolio_steps,
            research_v1.positions, research_v1.pending_exports, research_v1.export_receipts,
            research_v1.trials, research_v1.holdouts, research_v1.trial_results,
            research_v1.trial_reviews, research_v1.trial_export_receipts,
            research_v1.drift_reports, research_v1.drift_drafts, research_v1.drift_reviews,
            research_v1.review_revocations,
            research_v1.warmup_calibrations, research_v1.active_champion_bindings,
            research_v1.skill_playbooks, research_v1.shadow_evaluations, research_v1.skill_intelligence_snapshots
        TO r2p_trial;
        GRANT INSERT ON
            research_v1.trials, research_v1.holdouts, research_v1.trial_results,
            research_v1.trial_export_receipts,
            research_v1.drift_reports, research_v1.drift_drafts,
            research_v1.warmup_calibrations, research_v1.active_champion_bindings,
            research_v1.skill_playbooks, research_v1.shadow_evaluations, research_v1.skill_intelligence_snapshots
        TO r2p_trial;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'r2p_review') THEN
        GRANT CONNECT ON DATABASE postgres TO r2p_review;
        GRANT USAGE ON SCHEMA public, research_v1 TO r2p_review;
        GRANT USAGE, SELECT ON SEQUENCE research_v1.evidence_documents_document_id_seq TO r2p_review;
        GRANT SELECT ON
            research_v1.books, research_v1.source_authorizations, research_v1.book_classes,
            research_v1.trials, research_v1.holdouts, research_v1.trial_results, research_v1.trial_reviews,
            research_v1.drift_reports, research_v1.drift_drafts, research_v1.drift_reviews,
            research_v1.review_revocations,
            research_v1.reviews, research_v1.evidence_documents, research_v1.evidence_passages,
            research_v1.active_champion_bindings
        TO r2p_review;
        GRANT INSERT ON
            research_v1.trial_reviews, research_v1.drift_reviews, research_v1.review_revocations,
            research_v1.evidence_documents, research_v1.evidence_passages,
            research_v1.active_champion_bindings
        TO r2p_review;
    END IF;
END
$$;

CREATE SCHEMA mlflow_tracking AUTHORIZATION r2p_tracking;
ALTER ROLE r2p_tracking IN DATABASE postgres SET search_path TO mlflow_tracking;
