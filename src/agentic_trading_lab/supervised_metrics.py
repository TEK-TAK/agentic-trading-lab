"""Aggregate-only observations from one read-only snapshot of the supervised project."""

from prometheus_client import CollectorRegistry, Gauge, generate_latest

from .research_pool import Database, transaction


MODEL_USAGE = """
    SELECT packet->'model_audit' AS audit FROM research_v1.research_packets
    WHERE packet#>>'{model_audit,reader_mode}' = 'live_llm'
    UNION ALL
    SELECT checkpoint#>'{deep_review,audit}' FROM research_v1.run_checkpoints
    WHERE checkpoint ? 'deep_review'
"""


def research_metrics(reader: Database, failed_jobs: int) -> bytes:
    with transaction(reader, read_only=True) as conn:
        stages = dict(conn.execute("""
            SELECT stage, count(DISTINCT run_id) FROM research_v1.run_checkpoints
            WHERE stage <> 'blocked' OR checkpoint ? 'context'
            GROUP BY stage
        """).fetchall())
        failed_packets, = conn.execute("""
            SELECT count(*) FROM research_v1.research_packets WHERE packet->>'status' = 'blocked'
        """).fetchone()
        reader_modes = dict(conn.execute("""
            SELECT coalesce(packet#>>'{model_audit,reader_mode}', 'mock'), count(*)
            FROM research_v1.research_packets GROUP BY 1
        """).fetchall())
        in_tokens, out_tokens = conn.execute(f"""
            SELECT coalesce(sum((audit->>'input_tokens')::bigint), 0),
                   coalesce(sum((audit->>'output_tokens')::bigint), 0)
            FROM ({MODEL_USAGE}) usage_rows
        """).fetchone()
        exports = dict(conn.execute("""
            SELECT coalesce(r.status, 'pending'), count(*) FROM research_v1.pending_exports p
            LEFT JOIN research_v1.export_receipts r USING (experiment_id, book_id, export_id)
            GROUP BY 1
        """).fetchall())
        # Use the fictional cutoff, not wall time. An exit-only session has no new research.
        cutoff, age = conn.execute("""
            WITH latest AS (
                SELECT experiment_id, book_id, run_id, as_of FROM research_v1.portfolio_steps
                WHERE step % 2 = 0 AND snapshot->>'pre_decision' IS NOT NULL
                ORDER BY as_of DESC FETCH FIRST 1 ROW WITH TIES
            )
            SELECT extract(epoch FROM max(l.as_of)),
                   extract(epoch FROM max(l.as_of - (ref->>'available_from')::timestamptz))
            FROM latest l LEFT JOIN research_v1.research_packets p USING (experiment_id, book_id, run_id)
            LEFT JOIN LATERAL jsonb_array_elements(p.packet->'evidence') ref ON true
        """).fetchone()
        # A pre-open plan intentionally has no new mark. Only compare actual openings.
        held, unpriced = conn.execute("""
            WITH latest AS (
                SELECT DISTINCT ON (experiment_id, book_id) snapshot
                FROM research_v1.portfolio_steps WHERE step % 2 = 1
                ORDER BY experiment_id, book_id, step DESC
            )
            SELECT count(*), count(*) FILTER (WHERE CASE WHEN position ? 'mark'
                THEN position->>'mark' IS NULL ELSE snapshot->>'equity' IS NULL END)
            FROM latest CROSS JOIN LATERAL jsonb_array_elements(snapshot->'positions') position
        """).fetchone()

    registry = CollectorRegistry()
    reached = Gauge("supervised_stage_runs", "Distinct runs reaching a saved stage.", ["stage"], registry=registry)
    for stage, count in stages.items():
        reached.labels(stage).set(count)
    outbox = Gauge("supervised_exports", "Eligible reviews by receipt state.", ["state"], registry=registry)
    for state in ("pending", "confirmed", "conflict"):
        outbox.labels(state).set(exports.get(state, 0))
    packets_by_reader = Gauge(
        "supervised_reader_packets", "Specialist packets grouped by reader mode.", ["reader_mode"], registry=registry,
    )
    for r_mode in ("mock", "live_llm"):
        packets_by_reader.labels(r_mode).set(reader_modes.get(r_mode, 0))
    llm_tokens = Gauge(
        "supervised_llm_tokens", "Recorded specialist and deep critique tokens.", ["direction"],
        registry=registry,
    )
    llm_tokens.labels("input").set(in_tokens)
    llm_tokens.labels("output").set(out_tokens)
    for name, description, value in (
        ("failed_jobs", "Background research errors excluding control conflicts since API start.", failed_jobs),
        ("failed_packets", "Specialist attempts returning a blocked finding.", failed_packets),
        ("blocked_runs", "Runs blocked by research, not ordinary skips or exit-only sessions.", stages.get("blocked", 0)),
        ("last_cutoff_timestamp_seconds", "Latest committed research plan or block, Unix time.", cutoff),
        ("max_evidence_age_seconds", "Oldest cited input at the latest completed cutoff.", age),
        ("open_positions", "Holdings still open after each book's latest opening.", held),
        ("unpriced_positions", "Open holdings missing an opening mark.", unpriced),
    ):
        if value is not None:
            Gauge(f"supervised_{name}", description, registry=registry).set(value)
    return generate_latest(registry)
