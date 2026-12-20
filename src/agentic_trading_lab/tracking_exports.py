"""Manual, idempotent reconciliation of committed V2 reviews with the private MLflow service."""

from dataclasses import asdict
from math import isclose

from mlflow.entities import Metric, Param, ViewType
from mlflow.tracking import MlflowClient
import psycopg
from pydantic import TypeAdapter

from .market import Review, market_digest, market_json
from .research_contracts import ForecastScore, PendingExport
from .research_memory import _verified_decision
from .research_pool import Database, export_session
from .simulator import IdempotencyConflictError, ValidationError
from .trial_store import inspect_trial
from .walk_forward import TrialPlan


_REVIEW = TypeAdapter(Review)


def _pending(conn: psycopg.Connection, run_id: str, export_id: str) -> tuple[PendingExport, str]:
    row = conn.execute("""
        SELECT p.payload, p.experiment_id, p.book_id, p.step, p.decision_id, p.review_id,
               d.receipt, r.result, f.input_hash, a.request_hash, s.snapshot->>'pending_export_id'
        FROM research_v1.pending_exports p
        JOIN research_v1.reviews r USING (experiment_id, book_id, decision_id, review_id)
        JOIN research_v1.decisions d USING (experiment_id, book_id, decision_id)
        JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
        JOIN research_v1.runs a USING (experiment_id, book_id, run_id)
        JOIN research_v1.portfolio_steps s ON (s.experiment_id, s.book_id, s.step) =
                                             (p.experiment_id, p.book_id, p.step)
        WHERE d.run_id=%s AND p.export_id=%s
    """, (run_id, export_id)).fetchone()
    if not row:
        raise IdempotencyConflictError("No matching pending review for this run.")
    pending = PendingExport.model_validate_json(market_json(row[0]))
    score = pending.score
    request = score.run.request
    if (request.run_id != run_id or pending.export_id != export_id or row[10] != export_id
            or row[1:6] != (request.experiment_id, request.book_id, pending.book_step, score.decision_id, score.review_id)
            or score.run.digest() != row[8] or request.digest() != row[9]):
        raise IdempotencyConflictError("Outbox references do not match the original run and book.")
    decision = _verified_decision(score.run, row[6])
    review = _REVIEW.validate_json(market_json(row[7]), strict=True)
    if ForecastScore.from_review(score.run, review) != score or market_digest(asdict(review)) != score.review_id:
        raise IdempotencyConflictError("Review and outbox metrics differ.")
    return pending, decision.action


def _verify_metrics(client: MlflowClient, run, expected: dict[str, float]) -> None:
    for key, value in run.data.metrics.items():
        if key not in expected or not isclose(value, expected[key], rel_tol=1e-12, abs_tol=1e-15):
            raise IdempotencyConflictError("Conflicting tracking metric.")
        history = client.get_metric_history(run.info.run_id, key)
        if len(history) != 1 or history[0].step != 0 or history[0].value != value:
            raise IdempotencyConflictError("Ambiguous tracking metric history.")


def _publish(client: MlflowClient, pending: PendingExport, action: str) -> str:
    score = pending.score
    request = score.run.request
    tags = {
        "export_id": pending.export_id, "paper_experiment": request.experiment_id, "book_id": request.book_id,
        "research_run": request.run_id, "decision_id": score.decision_id, "review_id": score.review_id,
        "payload_hash": pending.digest(),
    }
    params = {
        "snapshot": score.run.snapshot_hash, "session": request.session, "scope": request.market,
        "policy": request.policy_version, "model": score.run.model_version, "horizon": request.horizon,
        "action": action, "data_class": "fictional", "verdict": "engineering only",
    }
    metrics = {key: float(value) for key, value in score.model_dump().items()
               if key in ("scored", "baseline_brier", "recent_brier", "observed_rise_rate") and value is not None}
    matches = client.search_runs(
        ["0"], filter_string=f"tags.export_id = '{pending.export_id}'",
        run_view_type=ViewType.ALL, max_results=2,
    )
    if len(matches) > 1:
        raise IdempotencyConflictError("More than one MLflow run claims this export.")
    run = matches[0] if matches else client.create_run(
        "0", tags=tags, run_name=f"paper-{pending.export_id[:12]}",
    )
    run_id = run.info.run_id
    if (run.info.experiment_id != "0" or run.info.lifecycle_stage != "active"
            or run.info.status not in ("RUNNING", "FINISHED")
            or any(run.data.tags.get(k) != v for k, v in tags.items())
            or not run.data.params.items() <= params.items()):
        raise IdempotencyConflictError("Tracking identity, status or parameters conflict.")
    _verify_metrics(client, run, metrics)
    if run.info.status == "RUNNING":
        # Retry a partial publish without ever appending the same metric twice.
        stamp = int(score.as_of.timestamp() * 1000)
        missing = [Metric(k, v, stamp, 0) for k, v in metrics.items() if k not in run.data.metrics]
        unset = [Param(k, v) for k, v in params.items() if k not in run.data.params]
        if missing or unset:
            client.log_batch(run_id, metrics=missing, params=unset, synchronous=True)
        client.set_terminated(run_id, "FINISHED")
        run = client.get_run(run_id)
        _verify_metrics(client, run, metrics)
    if (run.info.status != "FINISHED" or run.data.params != params
            or set(run.data.metrics) != set(metrics) or any(run.data.tags.get(k) != v for k, v in tags.items())):
        raise IdempotencyConflictError("Incomplete or changed tracking result.")
    return run_id


def _save_receipt(conn: psycopg.Connection, pending: PendingExport, tracking_id: str | None) -> None:
    request = pending.score.run.request
    conn.execute("""
        INSERT INTO research_v1.export_receipts
            (experiment_id,book_id,export_id,payload_hash,status,tracking_run_id)
        VALUES (%s,%s,%s,%s,%s,%s)
    """, (request.experiment_id, request.book_id, pending.export_id, pending.digest(),
          "confirmed" if tracking_id else "conflict", tracking_id))


def reconcile_export(dsn: Database, run_id: str, export_id: str, *, client: MlflowClient | None = None) -> dict:
    # A session lock on just this export spans remote I/O, never a book transaction.
    with export_session(dsn) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (f"export:{export_id}",))
        pending, action = _pending(conn, run_id, export_id)
        request = pending.score.run.request
        existing = conn.execute("""
            SELECT payload_hash,status,tracking_run_id FROM research_v1.export_receipts
            WHERE experiment_id=%s AND book_id=%s AND export_id=%s
        """, (request.experiment_id, request.book_id, export_id)).fetchone()
        if existing:
            if existing[0] != pending.digest() or existing[1] != "confirmed":
                raise IdempotencyConflictError("Manual tracking reconciliation required.")
            tracking_id = existing[2]
        else:
            tracker = client if client is not None else MlflowClient(tracking_uri="http://mlflow:5000")
            try:
                tracking_id = _publish(tracker, pending, action)
            except IdempotencyConflictError:
                _save_receipt(conn, pending, None)
                raise
            _save_receipt(conn, pending, tracking_id)
    return {"status": "confirmed", "export_id": export_id, "tracking_run_id": tracking_id}


def _trial_tracking_payload(plan: TrialPlan, result: dict, result_hash: str) -> tuple[str, dict[str, str], dict[str, str], dict[str, float], int]:
    from datetime import datetime, UTC

    tags = {
        "trial_id": plan.trial_id,
        "plan_hash": plan.digest(),
        "result_hash": result_hash,
    }
    params = {
        "baseline": plan.baseline,
        "candidate": plan.candidate,
        "features": plan.features,
        "shadow_feature_family": plan.shadow_feature_family or "none",
        "data_class": plan.data_class,
        "verdict": str(result.get("verdict", "engineering only")),
        "judgement": str(result.get("judgement", "inconclusive")),
    }
    forecasts = result.get("forecasts") or {}
    brier = forecasts.get("brier") or {}
    metrics: dict[str, float] = {}
    if forecasts.get("paired") is not None:
        metrics["paired"] = float(forecasts["paired"])
    if forecasts.get("skipped_scored") is not None:
        metrics["skipped_scored"] = float(forecasts["skipped_scored"])
    if brier.get("baseline") is not None:
        metrics["baseline_brier"] = float(brier["baseline"])
    if brier.get("candidate") is not None:
        metrics["candidate_brier"] = float(brier["candidate"])
    if result.get("paired_brier_gain") is not None:
        metrics["paired_brier_gain"] = float(result["paired_brier_gain"])
    payload_hash = market_digest({"tags": tags, "params": params, "metrics": metrics})
    tags["trial_export_id"] = payload_hash
    raw_as_of = result.get("as_of")
    stamp = int(datetime.fromisoformat(raw_as_of).timestamp() * 1000) if isinstance(raw_as_of, str) else int(datetime(2026, 12, 21, tzinfo=UTC).timestamp() * 1000)
    return payload_hash, tags, params, metrics, stamp


def _publish_trial(
    client: MlflowClient,
    trial_id: str,
    tags: dict[str, str],
    params: dict[str, str],
    metrics: dict[str, float],
    stamp: int,
) -> str:
    export_key = tags["trial_export_id"]
    matches = client.search_runs(
        ["0"], filter_string=f"tags.trial_export_id = '{export_key}'",
        run_view_type=ViewType.ALL, max_results=2,
    )
    if len(matches) > 1:
        raise IdempotencyConflictError("More than one MLflow run claims this trial export.")
    run = matches[0] if matches else client.create_run(
        "0", tags=tags, run_name=f"trial-{trial_id[:24]}",
    )
    run_id = run.info.run_id
    if (run.info.experiment_id != "0" or run.info.lifecycle_stage != "active"
            or run.info.status not in ("RUNNING", "FINISHED")
            or any(run.data.tags.get(k) != v for k, v in tags.items())
            or not run.data.params.items() <= params.items()):
        raise IdempotencyConflictError("Trial tracking identity, status or parameters conflict.")
    _verify_metrics(client, run, metrics)
    if run.info.status == "RUNNING":
        missing = [Metric(k, v, stamp, 0) for k, v in metrics.items() if k not in run.data.metrics]
        unset = [Param(k, v) for k, v in params.items() if k not in run.data.params]
        if missing or unset:
            client.log_batch(run_id, metrics=missing, params=unset, synchronous=True)
        client.set_terminated(run_id, "FINISHED")
        run = client.get_run(run_id)
        _verify_metrics(client, run, metrics)
    if (run.info.status != "FINISHED" or run.data.params != params
            or set(run.data.metrics) != set(metrics) or any(run.data.tags.get(k) != v for k, v in tags.items())):
        raise IdempotencyConflictError("Incomplete or changed trial tracking result.")
    return run_id


def _save_trial_receipt(
    conn: psycopg.Connection,
    trial_id: str,
    result_hash: str,
    payload_hash: str,
    tracking_id: str | None,
) -> None:
    conn.execute("""
        INSERT INTO research_v1.trial_export_receipts
            (trial_id, result_hash, payload_hash, status, tracking_run_id)
        VALUES (%s, %s, %s, %s, %s)
    """, (trial_id, result_hash, payload_hash, "confirmed" if tracking_id else "conflict", tracking_id))


def reconcile_trial_export(
    dsn: Database,
    trial_id: str,
    *,
    client: MlflowClient | None = None,
) -> dict:
    """Export a saved walk-forward trial result to MLflow with one receipt on retry and zero refit."""
    str_dsn = dsn if isinstance(dsn, str) else dsn.conninfo
    plan, result = inspect_trial(str_dsn, trial_id)
    if result is None:
        raise ValidationError("Evaluate and save the trial result before exporting to MLflow.")
    result_hash = market_digest(result)
    payload_hash, tags, params, metrics, stamp = _trial_tracking_payload(plan, result, result_hash)
    with export_session(dsn) as conn:
        conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (f"trial_export:{trial_id}",))
        existing = conn.execute("""
            SELECT result_hash, payload_hash, status, tracking_run_id
            FROM research_v1.trial_export_receipts
            WHERE trial_id = %s
        """, (trial_id,)).fetchone()
        if existing:
            if existing[0] != result_hash or existing[1] != payload_hash or existing[2] != "confirmed":
                raise IdempotencyConflictError("Manual trial tracking reconciliation required.")
            tracking_id = existing[3]
        else:
            tracker = client if client is not None else MlflowClient(tracking_uri="http://mlflow:5000")
            try:
                tracking_id = _publish_trial(tracker, trial_id, tags, params, metrics, stamp)
            except IdempotencyConflictError:
                _save_trial_receipt(conn, trial_id, result_hash, payload_hash, None)
                raise
            _save_trial_receipt(conn, trial_id, result_hash, payload_hash, tracking_id)
    return {
        "status": "confirmed",
        "trial_id": trial_id,
        "result_hash": result_hash,
        "tracking_run_id": tracking_id,
    }
