"""Current-session advisory research. No order, portfolio or fixture routes."""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
import logging
from math import isfinite
from urllib.parse import quote

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Response
from fastapi.responses import JSONResponse
from starlette.types import Lifespan
import psycopg
from psycopg.types.json import Jsonb
from pydantic import ValidationError as SchemaError
from sklearn.linear_model import LogisticRegression

from .api import bearer_guard, configure_local_api
from .historical_market import UpstoxCandles
from .llm_reader import LiveLLMReader
from .market import market_digest
from .market_records import IST
from .market_snapshot import MarketSnapshotPort
from .mission_control import (
    MissionCommand, MissionSpec, MissionTick, SessionRefresh, control_mission, mission_status,
    register_mission, session_control_in,
)
from .research_context import BRANCHES
from .research_pool import Database, ResearchBusy, transaction
from .retrieval import session_cutoff_ist
from .session_acquisition import SessionFeed, refresh_session
from .simulator import IdempotencyConflictError, ValidationError
from .specialists import dispatch, join_research
from .stock_bank import prepare_stock_bank


def intraday_path(key: str) -> str:
    return f"/v3/historical-candle/intraday/{quote(key, safe='')}/minutes/1"


def minute_forecast(payload: object, *, opening: datetime, cutoff: datetime) -> dict:
    """Estimate the next five-minute direction using only closed one-minute bars."""
    prices: dict[datetime, float] = {}
    minute = timedelta(minutes=1)
    for row in UpstoxCandles().candles(payload):
        if not isinstance(row, list) or len(row) < 6 or not isinstance(row[0], str):
            raise ValidationError("Malformed intraday candle.")
        try:
            start = datetime.fromisoformat(row[0])
        except ValueError as exc:
            raise ValidationError("Invalid intraday timestamp.") from exc
        if start.utcoffset() is None or start.second or start.microsecond or not opening <= start <= cutoff:
            raise ValidationError("Candle outside current session.")
        end = start + minute
        if end > cutoff:
            continue
        values = row[1:5]
        if (end in prices or not all(type(v) in (int, float) and 0.001 <= v < 1e12 and isfinite(v) for v in values)
                or min(values) != row[3] or max(values) != row[2] or type(row[5]) is not int or row[5] <= 0):
            raise ValidationError("Invalid, duplicate or illiquid intraday candle.")
        prices[end] = row[4]
    last = cutoff.replace(second=0, microsecond=0)
    times = sorted(prices)
    if len(times) < 60 or times[-1] != last or any(b - a != minute for a, b in zip(times, times[1:])):
        raise ValidationError("Need at least 60 consecutive, current closed minutes.")
    closes = [prices[t] for t in times]

    def features(i: int) -> list[float]:
        return [100 * (closes[i] / closes[i - lag] - 1) for lag in (1, 5, 15)]

    origins = range(15, len(closes) - 5)
    labels = [int(closes[i + 5] > closes[i]) for i in origins]
    if len(set(labels)) < 2:
        raise ValidationError("Insufficient directional variation for logistic regression.")
    model = LogisticRegression(max_iter=500).fit([features(i) for i in origins], labels)
    probability = float(model.predict_proba([features(len(closes) - 1)])[0, 1])
    return {
        "model": "intraday-logistic-5m-v1", "calibrated": False, "training_rows": len(labels),
        "as_of": last.isoformat(), "target_at": (last + 5 * minute).isoformat(),
        "probability_up": probability, "input_digest": market_digest([(t.isoformat(), prices[t]) for t in times]),
    }


@dataclass(frozen=True)
class CurrentResearch:
    """Trusted server bindings. Historical evidence and current prices have separate permissions."""

    mission: MissionSpec
    feed: SessionFeed
    reader: LiveLLMReader
    bank_for: Callable[[date], MarketSnapshotPort]
    authorize_prices: Callable[[str], bool]

    def __post_init__(self) -> None:
        if (self.mission.data_class != "historical" or self.feed.data_class != "historical"
                or self.feed.mission_id != self.mission.mission_id
                or self.feed.calendar_version != self.mission.calendar_version
                or not isinstance(self.reader, LiveLLMReader) or not self.reader.deep_model_id):
            raise ValidationError("Current research requires scoped evidence, a session feed and a two-tier live reader.")

    def check_prices(self, key: str) -> None:
        if self.authorize_prices(key) is not True:
            raise PermissionError("No current price permission for this instrument.")

    async def analyse(
        self, tick: MissionTick, reader: LiveLLMReader, check_active: Callable[[], None],
        revalidate: Callable[[], MissionTick], reader_dsn: Database, morning_digest: str | None,
    ) -> dict:
        check_active()
        now = datetime.now(UTC)
        phase = tick.next_activity(now)
        if phase not in ("prepare_research", "monitor_market") or not tick.opens_at or not tick.closes_at:
            raise ValidationError("Fresh market session required.")
        bank = self.bank_for(now.astimezone(IST).date())
        ctx, summary = prepare_stock_bank(self.mission, bank, reader_dsn, now)
        if morning_digest is None:
            return {"stage": "morning_screen", **summary}
        if phase != "monitor_market" or summary["evidence_digest"] != morning_digest:
            raise ValidationError("Morning evidence changed. Reconcile before dispatch.")
        keys = {row["isin"]: f"{row['venue']}_EQ|{row['isin']}" for row in summary["shortlist"]}
        for key in keys.values():
            self.check_prices(key)

        # Only already-approved, dated evidence goes to the models. Current prices stay local.
        check_active()
        close = tick.closes_at
        attempts = await dispatch(ctx, reader, remaining=lambda: min(300, (close - datetime.now(UTC)).total_seconds()))
        check_active()
        joined = join_research(ctx, attempts)
        if (joined.objections or not all(a.model_audit and a.model_audit.reader_mode == "live_llm"
                                          and a.model_audit.model_id != "unverified" for a in attempts)
                or {(a.role, a.subject) for a in attempts} != {(role, code) for role in BRANCHES for code in keys}):
            raise ValidationError("Incomplete or disputed specialist evidence.")
        questions = [q for role in BRANCHES for q in ctx.questions(role)]
        review = await reader.critique(questions, attempts)
        if review.outcome != "pass" or review.audit.model_id == "unverified":
            raise ValidationError("No accepted deep critique.")

        check_active()
        current = revalidate()
        cutoff = datetime.now(UTC)
        if (current.next_activity(cutoff) != "monitor_market"
                or (current.opens_at, current.closes_at) != (tick.opens_at, tick.closes_at)
                or cutoff + timedelta(minutes=5) >= tick.closes_at):
            raise ValidationError("Exchange session changed or horizon exceeds close.")
        forecasts = {}
        for code, key in keys.items():
            check_active()
            self.check_prices(key)
            payload = self.feed.request_json("GET", intraday_path(key))
            forecasts[code] = {"instrument": key, **minute_forecast(payload, opening=tick.opens_at, cutoff=cutoff)}
        if (current.next_activity(datetime.now(UTC)) != "monitor_market"
                or datetime.now(UTC).replace(second=0, microsecond=0) != cutoff.replace(second=0, microsecond=0)):
            raise ValidationError("Session observation expired during forecasting.")
        return {
            "purpose": "research_only", "evidence_cutoff": summary["evidence_cutoff"],
            "stage": "intraday_research", "morning_digest": morning_digest,
            "snapshot_hash": ctx.run.snapshot_hash, "forecasts": forecasts,
            "critic": review.model_dump(mode="json"),
            "findings": [a.model_dump(mode="json", exclude={"run"}) for a in joined.attempts],
        }


def _reserve(dsn: Database, tick: MissionTick, armed: int, state: dict) -> tuple[str, int, str | None] | None:
    # A restart must not re-send unconfirmed model calls, even after a generation change.
    session = tick.observed_at.astimezone(IST).date().isoformat()
    morning_key = market_digest(("morning-screen.v1", tick.mission_id, session))
    if tick.observed_at < session_cutoff_ist(session, "09:00"):
        state["research"] = "await_evidence_cutoff"
        return None
    with transaction(dsn) as conn:
        _, current = session_control_in(conn, tick, armed)
        phase = current["next_action"]
        if current["interaction_mode"] != "autonomous" or phase not in ("prepare_research", "monitor_market"):
            return None
        morning = next((r for r in current["receipts"] if r["action_key"] == morning_key), None)
        key = morning_key
        digest = None
        if morning:
            if morning["status"] != "completed":
                state["research"] = "pending_reconciliation"
                return None
            if not morning["detail"]["shortlist"]:
                state["research"] = "no_candidates"
                return None
            assert tick.opens_at and tick.closes_at
            if phase != "monitor_market" or not (
                tick.opens_at + timedelta(hours=1) <= tick.observed_at < tick.closes_at - timedelta(minutes=5)
            ):
                state["research"] = "outside_forecast_window"
                return None
            digest = morning["detail"]["evidence_digest"]
            slot = int(tick.observed_at.timestamp()) // 300
            key = market_digest(("current-research.v1", tick.mission_id, slot))
        previous = conn.execute(
            """SELECT r.status FROM research_v1.mission_controls c
               LEFT JOIN research_v1.mission_action_receipts r
                 ON r.mission_id=c.mission_id AND r.action_key=c.current_work_id
               WHERE c.mission_id=%s AND c.current_work_id IS NOT NULL
                 AND (c.current_work_id=%s OR r.status IS NULL)
               ORDER BY c.generation DESC LIMIT 1""", (tick.mission_id, key),
        ).fetchone()
        if previous:
            state["research"] = "already_requested" if previous[0] else "pending_reconciliation"
            return None
        if not current["actions_remaining"] or (morning and current["model_calls_remaining"] < len(BRANCHES) + 2):
            state["research"] = "budget_exhausted"
            return None
        generation = current["generation"] + 1
        recorded_at = conn.execute(
            """INSERT INTO research_v1.mission_controls
               (mission_id,generation,lifecycle_state,interaction_mode,current_work_id,
                actions_completed,model_calls_used,next_action,reason)
               VALUES (%s,%s,'armed','autonomous',%s,%s,%s,%s,%s)
               RETURNING recorded_at""",
            (tick.mission_id, generation, key, current["actions_completed"], current["model_calls_used"],
             phase, current["reason"]),
        ).fetchone()[0]
        state.update(generation=generation, current_work_id=key, updated_at=recorded_at.isoformat(),
                     research="reserved" if morning else "screening")
        return key, current["model_calls_remaining"], digest


def _execute(
    runtime: CurrentResearch, dsn: Database, reader_dsn: Database, tick: MissionTick,
    armed: int, key: str, remaining: int, morning_digest: str | None,
) -> None:
    reader = runtime.reader.for_run(reader_dsn=reader_dsn)
    reader.budget.max_requests = min(reader.budget.max_requests, remaining)

    def check_active() -> None:
        with transaction(dsn) as conn:
            session_control_in(conn, tick, armed)

    def revalidate() -> MissionTick:
        command = SessionRefresh(action="refresh_session", mission_id=tick.mission_id,
                                 expected_generation=tick.expected_generation)
        state = refresh_session(dsn, command, feed=runtime.feed, armed_generation=armed)
        if state["generation"] != tick.expected_generation:
            raise IdempotencyConflictError("Mission changed during analysis.")
        return MissionTick.model_validate(state["session_observation"])

    async def run() -> dict:
        async with asyncio.timeout(300):
            return await runtime.analyse(tick, reader, check_active, revalidate, reader_dsn, morning_digest)

    try:
        result = asyncio.run(run())
    except (ValidationError, SchemaError, PermissionError, ConnectionError, TimeoutError,
            IdempotencyConflictError, ResearchBusy) as exc:
        logging.getLogger(__name__).warning("Current research blocked: %s", type(exc).__name__)
        result = {"purpose": "research_only", "blocked": type(exc).__name__}
    with transaction(dsn) as conn:
        try:
            session_control_in(conn, tick, armed)
        except IdempotencyConflictError:
            result = {"purpose": "research_only", "blocked": "mission_changed"}
        conn.execute(
            """INSERT INTO research_v1.mission_action_receipts
               (receipt_id,mission_id,action_key,action_kind,generation,work_id,status,model_calls,receipt)
               VALUES (%s,%s,%s,'event_investigation',%s,%s,%s,%s,%s)""",
            (key, tick.mission_id, key, tick.expected_generation, key,
             "unavailable" if "blocked" in result else "completed", reader.budget.requests_used, Jsonb(result)),
        )


def create_current_research_app(
    runtime: CurrentResearch, *, dsn: Database, reader_dsn: Database, token: str, viewer_token: str,
    lifespan: Lifespan[FastAPI] | None = None,
    readiness: Callable[[], dict[str, bool]] | None = None,
) -> FastAPI:
    """Only the server-bound mission may be registered. Never accept data or models over HTTP."""
    app = FastAPI(title="Current market research", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    operator = configure_local_api(app, token, viewer_token)
    viewer = bearer_guard(token, viewer_token, read_only=True)
    armed: int | None = None
    mission_id = runtime.mission.mission_id

    @app.get("/health")
    def health() -> dict:
        return {"status": "alive", "mode": "current-research", "live_orders_enabled": False}

    def local_checks() -> tuple[dict[str, bool], bool]:
        checks = readiness() if readiness else {"configured": False}
        return checks, bool(checks) and all(checks.values())

    @app.get("/ready")
    @app.get("/market/v2/status", dependencies=[Depends(viewer)])
    def ready() -> JSONResponse:
        checks, ok = local_checks()
        return JSONResponse({"status": "locally_ready" if ok else "not_ready", "checks": checks,
                             "provider_access": "unverified", "model_access": "unverified",
                             "live_orders_enabled": False}, 200 if ok else 503, headers={"Cache-Control": "no-store"})

    @app.exception_handler(ResearchBusy)
    @app.exception_handler(psycopg.Error)
    def unavailable(request, exc):
        return JSONResponse({"detail": "Research storage unavailable."}, 503)

    @app.get("/market/v2/missions", dependencies=[Depends(viewer)])
    def status(response: Response, mission_id: str) -> dict:
        response.headers["Cache-Control"] = "no-store"
        if mission_id != runtime.mission.mission_id:
            raise HTTPException(404, "Unknown mission.")
        return mission_status(reader_dsn, mission_id)

    @app.post("/market/v2/missions", dependencies=[Depends(operator)])
    def update(command: MissionCommand | SessionRefresh, tasks: BackgroundTasks, response: Response) -> dict:
        nonlocal armed
        response.headers["Cache-Control"] = "no-store"
        if command.mission_id != mission_id:
            raise HTTPException(404, "Unknown mission.")
        try:
            if isinstance(command, SessionRefresh):
                generation = armed
                state = refresh_session(dsn, command, feed=runtime.feed, armed_generation=generation)
                if (generation is not None and state["lifecycle_state"] == "armed"
                        and state["interaction_mode"] == "autonomous"
                        and state["next_action"] in ("prepare_research", "monitor_market")):
                    tick = MissionTick.model_validate(state["session_observation"]).model_copy(
                        update={"expected_generation": state["generation"]})
                    reservation = _reserve(dsn, tick, generation, state)
                    if reservation:
                        tick = tick.model_copy(update={"expected_generation": state["generation"]})
                        tasks.add_task(_execute, runtime, dsn, reader_dsn, tick, generation, *reservation)
                return state
            if command.action == "register" and command.spec == runtime.mission:
                return register_mission(dsn, runtime.mission)
            if command.action not in ("arm", "pause", "resume", "stop") or command.expected_generation is None:
                raise HTTPException(422, "Only the bound mission and its controls are accepted.")
            if command.action in ("arm", "resume"):
                if readiness is not None and not local_checks()[1]:
                    raise HTTPException(503, "Current research is not locally ready. Check /ready.")
                saved = mission_status(reader_dsn, mission_id)
                if saved.get("objective_digest") != runtime.mission.objective_digest():
                    raise HTTPException(409, "Register the configured mission first.")
            state = control_mission(dsn, mission_id=mission_id, action=command.action,
                                    expected_generation=command.expected_generation, reason=command.reason)
            armed = state["generation"] if command.action in ("arm", "resume") else None
            return state
        except IdempotencyConflictError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        except ConnectionError as exc:
            raise HTTPException(503, "Current session unavailable.") from exc

    return app
