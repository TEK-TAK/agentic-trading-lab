"""Read-only projections of committed research. Never dispatch work from a poll."""

from collections.abc import Callable
from datetime import UTC, datetime
import os
import re

import psycopg

from .llm_reader import runtime_route_ready
from .market import market_digest, market_json
from .market_snapshot import FictionalMarket, read_snapshot
from .portfolio import CLOCK
from .research_context import freeze_research
from .readiness import readiness_summary, scenario_checks
from .research_contracts import SCENARIOS, ResearchRunRequest
from .research_memory import _verified_decision
from .research_pool import Database, transaction
from .research_runs import ResearchLog, book_policy, read_control
from .simulator import IdempotencyConflictError
from .supervised_book import _history
from .supervised_metrics import MODEL_USAGE
from .supervised_research import ResearchStep


def list_runs(conn: psycopg.Connection) -> list[dict]:
    rows = conn.execute("""
        SELECT r.run_id, r.request,
               CASE WHEN EXISTS (
                   SELECT 1 FROM research_v1.pending_exports p JOIN research_v1.decisions d
                       USING (experiment_id, book_id, decision_id)
                   WHERE d.run_id=r.run_id
               ) THEN 'evaluated' ELSE c.stage END, state.state, state.generation
        FROM research_v1.runs r
        JOIN LATERAL (SELECT stage, sequence_no, checkpoint FROM research_v1.run_checkpoints
                      WHERE run_id=r.run_id ORDER BY sequence_no DESC LIMIT 1) c ON true
        JOIN LATERAL (SELECT state, generation FROM research_v1.run_controls
                      WHERE run_id=r.run_id ORDER BY generation DESC LIMIT 1) state ON true
        ORDER BY (c.checkpoint->>'recorded_at')::timestamptz DESC, r.run_id
    """).fetchall()
    return [dict(run_id=run_id, request=request, stage=stage, control=state, generation=generation)
            for run_id, request, stage, state, generation in rows]


def research_summary(step: ResearchStep) -> dict:
    screen = step.context.screen()
    findings = []
    for f in step.attempts:
        item = {
            "subject": f.subject, "role": f.role, "attempt": f.attempt, "status": f.status,
            "unknowns": f.unknowns, "objections": f.objections,
            "citations": [{"ref": e.ref, "revision_id": e.revision_id, "available_from": e.available_from}
                          for e in f.evidence],
        }
        if f.model_audit is not None:
            item["model_audit"] = f.model_audit.model_dump(mode="json")
        findings.append(item)
    return {
        "snapshot_hash": screen.snapshot_hash, "coverage": screen.coverage,
        "families": step.context.run.manifest.coverage.model_dump(),
        "readiness": [readiness_summary(c) for c in step.context.run.manifest.readiness],
        "candidates": [{"code": c.candidate.security.code, "issuer": c.candidate.security.issuer,
                        "venue": c.candidate.chosen_venue} for c in screen.ranked],
        "exclusions": [{"code": c.candidate.security.code, "reasons": c.reasons} for c in screen.excluded],
        "findings": findings,
        **({"reader_plan": step.reader_plan.model_dump(mode="json")} if step.reader_plan else {}),
        **({"deep_review": step.deep_review.model_dump(mode="json")} if step.deep_review else {}),
        "warnings": step.warnings, "reason": step.blocked_reason,
    }


def _public_step(row: dict) -> dict:
    # The original audit can include raw excerpts. Return only committed public fields.
    result = {key: row[key] for key in (
        "step", "as_of", "status", "cash", "unsettled", "fees", "equity", "positions",
        "decision_id", "run_id", "pending_export_id",
    )}
    result["fills"] = [
        {"code": f["code"], "venue": f["venue"],
         **{k: f.get("step", f)[k] for k in ("action", "quantity", "price", "charges")}}
        for f in row["fills"]
    ]
    return result


def _request(conn: psycopg.Connection, run_id: str) -> ResearchRunRequest | None:
    row = conn.execute("SELECT request FROM research_v1.runs WHERE run_id=%s", (run_id,)).fetchone()
    if row is None:
        return None
    request = ResearchRunRequest.model_validate_json(market_json(row[0]))
    if request.run_id != run_id:
        raise IdempotencyConflictError("Stored run identity changed.")
    return request


def run_status(dsn: Database, run_id: str | None) -> dict | None:
    with transaction(dsn, read_only=True) as conn:
        if run_id is None:
            return {"runs": list_runs(conn)}
        request = _request(conn, run_id)
        if request is None:
            return None
        log = ResearchLog(dsn, request)
        row = log.fetch_in(conn)
        control = read_control(conn, request)
        stages = [r[0] for r in conn.execute("""
            SELECT stage FROM research_v1.run_checkpoints
            WHERE experiment_id=%s AND book_id=%s AND run_id=%s ORDER BY sequence_no
        """, log.key)]
        history = _history(conn, log.key[:2])
        exports = conn.execute("""
            SELECT p.export_id, p.decision_id, p.review_id, p.payload->'score',
                   COALESCE(r.status,'pending'), r.tracking_run_id
            FROM research_v1.pending_exports p JOIN research_v1.decisions d
              USING (experiment_id, book_id, decision_id)
            LEFT JOIN research_v1.export_receipts r USING (experiment_id, book_id, export_id)
            WHERE p.experiment_id=%s AND p.book_id=%s AND d.run_id=%s ORDER BY p.step
        """, log.key).fetchall()
        connected_link = conn.execute(
            """
            SELECT event_scenario_id, link_digest
            FROM research_v1.connected_run_links
            WHERE experiment_id=%s AND book_id=%s AND run_id=%s
            """,
            log.key,
        ).fetchone()
        connected_stages = (
            conn.execute(
                """
                SELECT window_no, stage, assessment_id
                FROM research_v1.connected_stage_receipts
                WHERE experiment_id=%s AND book_id=%s AND run_id=%s
                ORDER BY window_no ASC, recorded_at ASC, receipt_id ASC
                """,
                log.key,
            ).fetchall()
            if connected_link is not None
            else []
        )
    step = log.restore(row)
    tracking = []
    for export_id, decision_id, review_id, score, status, tracking_id in exports:
        tracking.append({
            "export_id": export_id, "decision_id": decision_id, "review_id": review_id,
            "status": status, "tracking_run_id": tracking_id,
            "scored": score["scored"], "baseline_brier": score["baseline_brier"],
            "recent_brier": score["recent_brier"],
        })
    if tracking and stages[-1] != "evaluated":
        stages.append("evaluated")
    data_class = step.context.run.manifest.data_class if step else "fictional"
    reader_mode = (
        "live_llm"
        if step and (step.reader_plan or any(f.model_audit is not None and f.model_audit.reader_mode == "live_llm"
                                             for f in step.attempts))
        else "mock"
    )
    evaluation = "historical paper" if data_class == "historical" else "engineering only"
    ready = bool(step and (step.complete or step.stage == "blocked"))
    book_info = {
        "history": [_public_step(item) for item in history],
        "next_step": len(history) if len(history) < len(CLOCK) else None,
    }
    connected_summary = None
    if log.saved_purpose == "research_only":
        book_info = {"history": [], "next_step": None}
    if connected_link is not None:
        latest_window = max((w for w, _, _ in connected_stages), default=0)
        win_stages = [s for w, s, _ in connected_stages if w == latest_window]
        ready = any(s in ("published", "blocked") for s in win_stages)
        book_info = {"history": [], "next_step": None}
        connected_summary = {
            "event_scenario_id": connected_link[0],
            "link_digest": connected_link[1],
            "latest_window": latest_window,
            "window_stage": win_stages[-1] if win_stages else "reserved",
            "published_windows": [w for w, s, _ in connected_stages if s == "published"],
            "assessment_ids": [a for _, s, a in connected_stages if s == "published" and a is not None],
        }
    out = {
        "run_id": run_id, "request": request.model_dump(mode="json"), "stage": stages[-1], "stages": stages,
        "control": control.state, "generation": control.generation,
        "ready": ready,
        "data_class": data_class, "reader": reader_mode, "evaluation": evaluation,
        "research": research_summary(step) if step else None, "tracking": tracking, "error": None,
        "book": book_info,
    }
    if connected_summary is not None:
        out["event_research"] = connected_summary
    return out


def verified_export(
    dsn: Database, reader_dsn: Database, run_id: str, *, market_port=None, vector_version: str = "d1-synthetic-v1",
) -> dict[str, str] | None:
    """Check source identities before rendering a references-only local note."""
    with transaction(dsn, read_only=True) as conn:
        request = _request(conn, run_id)
        if request is None:
            return None
        log = ResearchLog(dsn, request)
        row = log.fetch_in(conn)
        packets = dict(conn.execute("""
            SELECT packet_id, packet FROM research_v1.research_packets
            WHERE experiment_id=%s AND book_id=%s AND run_id=%s
        """, log.key).fetchall())
        decisions = conn.execute("""
            SELECT d.decision_id, d.receipt, r.review_id, r.result
            FROM research_v1.decisions d LEFT JOIN research_v1.reviews r
            USING (experiment_id, book_id, decision_id)
            WHERE d.experiment_id=%s AND d.book_id=%s AND d.run_id=%s ORDER BY r.review_id
        """, log.key).fetchall()
    step = log.restore(row)
    if not step or not (step.complete or step.stage == "blocked"):
        raise IdempotencyConflictError("Research has not completed.")
    run = step.context.run
    if packets != {p.digest(): p.model_dump(mode="json") for p in step.attempts}:
        raise IdempotencyConflictError("Stored specialist references have changed.")
    for decision_id, receipt, review_id, result in decisions:
        if (_verified_decision(run, receipt).decision_id != decision_id
                or (review_id and (market_digest(result) != review_id or result["decision_id"] != decision_id))):
            raise IdempotencyConflictError("Stored outcome does not match this run.")
    data_class = run.manifest.data_class
    reader_mode = (
        "live_llm"
        if step.reader_plan or any(p.model_audit is not None and p.model_audit.reader_mode == "live_llm"
                                   for p in step.attempts)
        else "mock"
    )
    if data_class == "fictional":
        port = market_port if market_port is not None else FictionalMarket(request.session)
        snapshot = read_snapshot(request, port, at=run.manifest.retrieved_at,
                                 purpose="research_only" if log.saved_purpose == "research_only" else "paper_book",
                                 policy=book_policy(request.policy_version), readiness=run.manifest.readiness)
        verified = freeze_research(request, snapshot, reader_dsn, query="fuel currency exchange flow",
                                   vector=(1.0, 0.0, 0.0), vector_version=vector_version)
        if all(item.source is None for item in step.context.excerpts):
            # Pre-provenance checkpoints retain their original, local-only representation.
            verified = verified.model_copy(update={
                "excerpts": tuple(item.model_copy(update={"source": None}) for item in verified.excerpts),
            })
        if verified != step.context:
            raise IdempotencyConflictError("Source verification failed. No export was prepared.")
    elif market_port is not None:
        snapshot = read_snapshot(
            request, market_port, at=run.manifest.retrieved_at,
            policy=book_policy(request.policy_version), allow_historical=True,
        )
        if snapshot.manifest.content_hash != run.manifest.content_hash or snapshot.screen.snapshot_hash != run.snapshot_hash:
            raise IdempotencyConflictError("Historical source verification failed. No export was prepared.")
    heading = "Historical paper research" if data_class == "historical" else "Fictional paper research"
    banner = (
        f"Historical paper ({reader_mode} reader). Five specialist branches. Not a live order instruction."
        if data_class == "historical"
        else f"Engineering only ({reader_mode} reader). Five specialist branches. Not a trading instruction."
    )
    lines = [
        f"# {heading} | {request.session} | {request.market}",
        "", banner,
        "", f"- Run: `{run_id}`", f"- Data class: `{data_class}`", f"- Reader: `{reader_mode}`",
        f"- Experiment: `{request.experiment_id}`",
        f"- Book: `{request.book_id}`", f"- Batch: `{request.batch_id}`",
        f"- Cutoff: {request.cutoff.isoformat()}", f"- Policy: `{request.policy_version}`",
        f"- Snapshot: `{run.snapshot_hash}`", f"- Research checkpoint: `{step.digest()}`",
        f"- Evidence check: {'blocked' if step.stage == 'blocked' else 'complete'}",
    ]
    if run.manifest.authorization_id:
        lines.append(f"- Authorization: `{run.manifest.authorization_id}`")
    for decision_id, _, review_id, _ in decisions:
        lines.append(f"- Decision: `{decision_id}`; review: `{review_id or 'pending'}`")
    if step.deep_review:
        review = step.deep_review
        lines.append(f"- Deep critique: {review.outcome}; requested `{review.requested_model}`; "
                     f"reported `{review.audit.model_id}` (upstream unverified)")
    lines.extend(("", "## Original source references", ""))
    for packet in step.attempts:
        lines.append(f"### {packet.subject} / {packet.role} / attempt {packet.attempt}")
        lines.append(f"Packet: `{packet.digest()}`")
        if packet.model_audit is not None:
            ma = packet.model_audit
            lines.append(
                f"Model: `{ma.model_id}` (`{ma.route_class}`, prompt `{ma.prompt_version}`, "
                f"{ma.input_tokens}+{ma.output_tokens} tokens, {ma.latency_ms} ms)"
            )
        for ref in packet.evidence:
            lines.append(f"- `{ref.ref}` revision `{ref.revision_id}` at {ref.available_from.isoformat()} "
                         f"(`{ref.source_hash}`)")
    return {"filename": f"research-{request.digest()[:16]}.md", "markdown": "\n".join(lines) + "\n"}


def _configuration_status(configured: bool | None, reason: str) -> dict:
    return {
        "configured": configured,
        "status": "unconfigured" if configured is False else "unverified",
        "observed_at": None,
        "reason": reason,
    }


def _configuration_label(name: str, default: str) -> str:
    """Display identifiers, including provider/model pairs, but not URLs or file paths."""
    value = os.getenv(name, "").strip() or default
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}(?:/[A-Za-z0-9][A-Za-z0-9._:-]{0,127})?", value):
        return value
    return "redacted"


def system_readiness(dsn: Database, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> dict:
    """Describe configuration and stored totals, without probing external services."""
    from .rust_accel import RUST_ACCEL_AVAILABLE, RUST_ACCEL_VERSION

    at = clock()
    with transaction(dsn, read_only=True) as conn:
        scenarios = {
            name: [readiness_summary(check) for check in scenario_checks(conn, name, at)]
            for name in SCENARIOS
        }
        books_count, = conn.execute("SELECT count(*) FROM research_v1.books").fetchone()
        runs_count, = conn.execute("SELECT count(*) FROM research_v1.runs").fetchone()
        docs_count, = conn.execute("SELECT count(*) FROM research_v1.evidence_documents").fetchone()
        passages_count, = conn.execute("SELECT count(*) FROM research_v1.evidence_passages").fetchone()
        embeddings_count, = conn.execute("SELECT count(*) FROM research_v1.passage_embeddings").fetchone()
        auths_count, = conn.execute("SELECT count(*) FROM research_v1.source_authorizations").fetchone()
        vector_models = [
            {"vector_version": v, "dimensions": d, "provider_mode": m}
            for v, d, m in conn.execute(
                "SELECT vector_version, dimensions, provider_mode FROM research_v1.vector_models ORDER BY vector_version"
            ).fetchall()
        ]
        llm_row = conn.execute(f"""
            SELECT count(*) FILTER (WHERE audit->>'tier' IS DISTINCT FROM 'deep'),
                   COALESCE(round(avg((audit->>'latency_ms')::numeric))::int, 0),
                   COALESCE(sum((audit->>'input_tokens')::bigint + (audit->>'output_tokens')::bigint), 0)
            FROM ({MODEL_USAGE}) usage_rows
        """).fetchone()
        exp_confirmed, = conn.execute(
            "SELECT count(*) FROM research_v1.export_receipts WHERE status = 'confirmed'"
        ).fetchone()
        exp_pending, = conn.execute("""
            SELECT count(*)
            FROM research_v1.pending_exports p
            LEFT JOIN research_v1.export_receipts r USING (experiment_id, book_id, export_id)
            WHERE COALESCE(r.status, 'pending') <> 'confirmed'
        """).fetchone()

    reader_mode = _configuration_label("MARKET_READER", "unconfigured")
    mock = reader_mode == "mock"
    live = reader_mode == "live_llm"
    reader_ready = live and runtime_route_ready("READER")
    embedding = runtime_route_ready("EMBEDDING")
    upstox = bool(os.getenv("UPSTOX_TOKEN_FILE", "").strip())

    return {
        "recorded_at": at.astimezone(UTC).isoformat(),
        "scenarios": scenarios,
        "rust_engine": {
            "available": RUST_ACCEL_AVAILABLE,
            "version": RUST_ACCEL_VERSION or "python-fallback",
        },
        "reader_socket": {
            **_configuration_status(reader_ready,
                                    "Runtime OmniRoute configuration only; no verified response."
                                    if reader_ready else "No approved runtime reader route."),
            "mode": reader_mode,
            "route_class": _configuration_label("READER_ROUTE_CLASS", "omniroute") if live else "in_process" if mock else None,
            "model": _configuration_label("READER_MODEL", "unspecified") if live else "MockReader" if mock else None,
            "deep_model": _configuration_label("READER_DEEP_MODEL", "unspecified") if live else None,
            "prompt_version": _configuration_label("READER_PROMPT_VERSION", "r2p-specialist-v1") if live else "mock-v1" if mock else None,
            "live_packets": int(llm_row[0]),
            "avg_latency_ms": int(llm_row[1]),
            "total_tokens": int(llm_row[2]),
        },
        "embedding_socket": {
            **_configuration_status(embedding,
                                    "Runtime OmniRoute configuration only; no verified response."
                                    if embedding else "No approved embedding route."),
            "model": _configuration_label("EMBEDDING_MODEL", "d1-synthetic-v1"),
            "vector_version": _configuration_label("EMBEDDING_VECTOR_VERSION", "unspecified")
                              if os.getenv("EMBEDDING_MODEL", "").strip() else "d1-synthetic-v1",
            "registered_models": vector_models,
        },
        "market_socket": {
            "upstox_analytics": _configuration_status(
                upstox, "No verified market delivery." if upstox else "No token path configured."
            ),
            "public_macro_and_disclosures": _configuration_status(None, "No verified public feed delivery."),
            "authorizations_count": int(auths_count),
        },
        "storage": {
            "books": int(books_count),
            "runs": int(runs_count),
            "documents": int(docs_count),
            "passages": int(passages_count),
            "embeddings": int(embeddings_count),
            "exports_confirmed": int(exp_confirmed),
            "exports_pending": int(exp_pending),
        },
    }
