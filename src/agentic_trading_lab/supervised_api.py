"""Manual V2 operations. Long research runs never own the request thread."""

import asyncio
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
import logging
from threading import Lock
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from mlflow.exceptions import MlflowException
from pydantic import Field, ValidationError as SchemaError

from .acquisition import PreviewRequest, preview_acquisition
from .event_replay import ReplayControl, ReplayKey, ReplayStep, change_replay, replay_status, step_replay
from .event_research import (
    EventResearchQuery,
    EventResearchRequest,
    connected_event_status,
    execute_connected_window,
    read_connected_receipts_in,
    register_connected_run_in,
)
from .investor import BookScope, RunList, Selection, Summary, investor_runs, investor_summary
from .market import market_json
from .market_snapshot import FictionalMarket
from .mission_control import (
    AssistedCommand,
    LeadQueryRequest,
    MissionCommand,
    MissionTick,
    SessionRefresh,
    control_mission,
    list_human_leads,
    mission_status,
    register_mission,
    resolve_assisted_focus,
    start_assisted_focus,
    step_mission,
    submit_lead_or_explanation,
    tick_mission,
)
from .readiness import source_inventory
from .research_contracts import Digest, Identifier, ResearchRunRequest, _Record
from .research_pool import RESEARCH_WORKERS, Database, ResearchBusy, transaction
from .research_runs import (
    ControlRequest, ResearchLog, change_control, change_control_in, read_control, require_running, research_run,
)
from .run_status import run_status, system_readiness, verified_export
from .session_acquisition import SessionFeed, refresh_session
from .simulator import IdempotencyConflictError, ValidationError
from .specialists import ReaderPort
from .supervised_book import AdvanceRequest, advance_book
from .supervised_metrics import research_metrics
from .tracking_exports import reconcile_export


class ControlBody(_Record):
    request: ResearchRunRequest
    generation: int = Field(ge=0)


class RetryBody(_Record):
    run_id: Identifier
    export_id: Digest


class ManualRuns:
    """One local API process. Durable generations, not this executor, authorize writes."""

    def __init__(
        self, dsn: Database, reader_dsn: Database, reader: ReaderPort | None,
        *, replay_dsn: Database | None = None,
        before_advisory_commit: Callable[[], None] | None = None,
    ):
        self.dsn = dsn
        self.reader_dsn = reader_dsn
        self.replay_dsn = replay_dsn
        self.reader = reader
        self.before_advisory_commit = before_advisory_commit
        self.executor = ThreadPoolExecutor(max_workers=RESEARCH_WORKERS, thread_name_prefix="paper-run")
        self.lock = Lock()
        self.active: set[tuple[str, int, int | None]] = set()
        self.failed_jobs = 0

    def metrics(self) -> bytes:
        with self.lock:
            failed = self.failed_jobs
        return research_metrics(self.reader_dsn, failed)

    def _execute(self, request: ResearchRunRequest, generation: int) -> None:
        asyncio.run(research_run(request, reader_dsn=self.reader_dsn, checkpoint_dsn=self.dsn,
                                 port=FictionalMarket(request.session), reader=self.reader,
                                 expected_generation=generation))

    def _execute_connected(self, req: EventResearchRequest, generation: int) -> None:
        if self.replay_dsn is None:
            raise RuntimeError("Connected event research requires an isolated replay connection.")
        asyncio.run(
            execute_connected_window(
                req,
                checkpoint_dsn=self.dsn,
                ingest_dsn=self.replay_dsn,
                reader_dsn=self.reader_dsn,
                reader=self.reader,
                expected_generation=generation,
                before_advisory_commit=self.before_advisory_commit,
            )
        )

    def _finish(self, key: tuple[str, int, int | None], job: Future) -> None:
        error = None if job.cancelled() else job.exception()
        with self.lock:
            self.active.discard(key)
            if error is not None and not isinstance(error, IdempotencyConflictError):
                self.failed_jobs += 1
        if error is not None:
            logging.getLogger(__name__).warning("Research worker stopped: %s", type(error).__name__)

    def submit(self, request: ResearchRunRequest, *, resume: ControlRequest | None = None) -> dict | None:
        if self.reader is None:
            raise HTTPException(503, "Research reader not configured.")
        # Reject a full queue inside the transaction, before acknowledging a start
        # or resume. Never require a second checkout after committing either one.
        log = ResearchLog(self.dsn, request)
        admitted = None
        connected_req: EventResearchRequest | None = None
        try:
            with transaction(self.dsn) as conn:
                if resume is None:
                    if conn.execute(
                        "SELECT 1 FROM research_v1.connected_run_links WHERE run_id = %s",
                        (request.run_id,),
                    ).fetchone() is not None:
                        raise IdempotencyConflictError("The run ID is bound to connected event research.")
                    if not log.reserve_in(conn, port=FictionalMarket(request.session)):
                        return None
                    generation = 0
                    response = {"run_id": request.run_id, "stage": "requested", "generation": generation}
                else:
                    updated = change_control_in(conn, resume)
                    response = updated.model_dump(mode="json")
                    link, receipts = read_connected_receipts_in(
                        conn,
                        experiment_id=request.experiment_id,
                        book_id=request.book_id,
                        run_id=request.run_id,
                    )
                    if link is not None:
                        if self.replay_dsn is None:
                            raise IdempotencyConflictError("Connected event research is not enabled.")
                        latest_window = max((r.window for r in receipts), default=0)
                        win_stages = {r.stage for r in receipts if r.window == latest_window}
                        if "published" in win_stages or "blocked" in win_stages:
                            return response
                        connected_req = EventResearchRequest(
                            version=request.version,
                            request=request,
                            event_scenario_id=link.event_scenario_id,
                            window=latest_window,
                        )
                    else:
                        step = log.load_in(conn)
                        if step and (step.complete or step.stage == "blocked"):
                            return response
                    generation = updated.generation
                key = (
                    req_key := (request.run_id, generation, connected_req.window if connected_req is not None else None)
                )
                with self.lock:
                    if req_key in self.active:
                        return response
                    if len(self.active) >= 4:
                        raise ResearchBusy
                    self.active.add(req_key)
                    admitted = req_key
            if connected_req is not None:
                job = self.executor.submit(self._execute_connected, connected_req, generation)
            else:
                job = self.executor.submit(self._execute, request, generation)
            admitted = None
        finally:
            if admitted is not None:
                with self.lock:
                    self.active.discard(admitted)
        job.add_done_callback(lambda finished: self._finish(key, finished))
        return response

    def submit_connected(self, req: EventResearchRequest) -> dict:
        if self.reader is None:
            raise HTTPException(503, "Research reader not configured.")
        if self.replay_dsn is None:
            raise HTTPException(404, "Connected event research is not enabled.")
        admitted = None
        try:
            with transaction(self.dsn) as conn:
                link, _, decision = register_connected_run_in(conn, req)
                _, receipts = read_connected_receipts_in(
                    conn,
                    experiment_id=req.request.experiment_id,
                    book_id=req.request.book_id,
                    run_id=req.request.run_id,
                )
                ctrl = read_control(conn, req.request)
                win_items = [r for r in receipts if r.window == req.window]
                terminal = next((r for r in reversed(win_items) if r.stage in ("published", "blocked")), None)
                if terminal is not None:
                    return {
                        "run_id": req.request.run_id,
                        "experiment_id": req.request.experiment_id,
                        "book_id": req.request.book_id,
                        "event_scenario_id": link.event_scenario_id,
                        "window": req.window,
                        "cutoff": req.cutoff.isoformat(),
                        "link_digest": link.link_digest,
                        "window_digest": req.window_digest(),
                        "stage": terminal.stage,
                        "generation": ctrl.generation,
                        "ready": True,
                        "assessment_id": terminal.assessment_id,
                        "idempotent_replay": True,
                    }
                generation = require_running(conn, req.request, None)
                latest_stage = win_items[-1].stage if win_items else "reserved"
                response = {
                    "run_id": req.request.run_id,
                    "experiment_id": req.request.experiment_id,
                    "book_id": req.request.book_id,
                    "event_scenario_id": link.event_scenario_id,
                    "window": req.window,
                    "cutoff": req.cutoff.isoformat(),
                    "link_digest": link.link_digest,
                    "window_digest": req.window_digest(),
                    "stage": latest_stage,
                    "generation": generation,
                    "ready": False,
                    "assessment_id": None,
                    "idempotent_replay": decision == "retry",
                }
                key = req.request.run_id, generation, req.window
                with self.lock:
                    if key in self.active:
                        response["idempotent_replay"] = True
                        return response
                    if len(self.active) >= 4:
                        raise ResearchBusy
                    self.active.add(key)
                    admitted = key
            job = self.executor.submit(self._execute_connected, req, generation)
            admitted = None
        finally:
            if admitted is not None:
                with self.lock:
                    self.active.discard(admitted)
        job.add_done_callback(lambda finished: self._finish(key, finished))
        return response

    def connected_status(self, key: EventResearchQuery) -> dict:
        status = connected_event_status(
            self.reader_dsn,
            experiment_id=key.experiment_id,
            book_id=key.book_id,
            run_id=key.run_id,
        )
        if status is None:
            raise HTTPException(404, "No saved connected event research run.")
        if not status["ready"] and status["control"] == "running":
            with self.lock:
                if (key.run_id, status["generation"], status["latest_window"]) in self.active:
                    return status
            latest = connected_event_status(
                self.reader_dsn,
                experiment_id=key.experiment_id,
                book_id=key.book_id,
                run_id=key.run_id,
            )
            if latest is None:
                raise HTTPException(404, "No saved connected event research run.")
            if not latest["ready"] and latest["control"] == "running" and latest["generation"] == status["generation"]:
                latest["error"] = "Worker interrupted. Pause then resume to reclaim incomplete work."
            return latest
        return status

    def status(self, run_id: str | None) -> dict:
        status = run_status(self.reader_dsn, run_id)
        if status is None:
            raise HTTPException(404, "No saved research run.")
        if run_id and not status["ready"] and status["control"] == "running":
            with self.lock:
                if any(r == run_id and g == status["generation"] for r, g, _ in self.active):
                    return status
            # The worker may have committed and retired during the first read-only snapshot.
            latest = run_status(self.reader_dsn, run_id)
            if latest is None:
                raise HTTPException(404, "No saved research run.")
            if not latest["ready"] and latest["control"] == "running" and latest["generation"] == status["generation"]:
                latest["error"] = "Worker interrupted. Pause then resume to reclaim incomplete work."
            return latest
        return status


def install_routes(
    app: FastAPI, jobs: ManualRuns, operator: Callable, viewer: Callable,
    retry_tracking: Callable[[str, str], dict] | None, *, replay: Database | None = None,
    session_feed: SessionFeed | None = None,
) -> None:
    write = [Depends(operator)]
    armed_here: dict[str, int] = {}

    def investor_read(request: Request, response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"
        if len(request.query_params.multi_items()) != len(request.query_params):
            raise HTTPException(422, "Repeated dashboard parameter.")

    dashboard = [Depends(viewer), Depends(investor_read)]

    if replay is not None:
        @app.get("/market/v2/replay", dependencies=write)
        def inspect_replay(request: Request, response: Response, key: Annotated[ReplayKey, Query()]) -> dict:
            response.headers["Cache-Control"] = "no-store"
            if len(request.query_params.multi_items()) != len(request.query_params):
                raise HTTPException(422, "Repeated replay parameter.")
            return replay_status(jobs.reader_dsn, key)

        @app.post("/market/v2/replay", dependencies=write)
        def manual_replay(command: ReplayStep | ReplayControl) -> dict:
            if isinstance(command, ReplayControl):
                return change_replay(jobs.dsn, command)
            return step_replay(replay, command)

        @app.get("/market/v2/event-research", dependencies=write)
        def inspect_event_research(
            request: Request, response: Response, key: Annotated[EventResearchQuery, Query()],
        ) -> dict:
            response.headers["Cache-Control"] = "no-store"
            if len(request.query_params.multi_items()) != len(request.query_params):
                raise HTTPException(422, "Repeated event-research parameter.")
            return jobs.connected_status(key)

        @app.post("/market/v2/event-research", dependencies=write, status_code=202)
        def start_event_research(command: EventResearchRequest) -> dict:
            try:
                return jobs.submit_connected(command)
            except ValidationError as exc:
                raise HTTPException(422, str(exc)) from exc

    @app.get("/market/v2/investor/runs", dependencies=dashboard)
    def saved_runs(scope: Annotated[BookScope, Query()]) -> RunList:
        return investor_runs(jobs.reader_dsn, scope)

    @app.get("/market/v2/investor/summary", dependencies=dashboard)
    def saved_summary(scope: Annotated[Selection, Query()]) -> Summary:
        result = investor_summary(jobs.reader_dsn, scope)
        if result is None:
            raise HTTPException(404, "No matching saved fictional checkpoint.")
        return result

    @app.post("/market/v2/collections/preview", dependencies=write)
    def preview(command: PreviewRequest, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        try:
            return preview_acquisition(command)
        except OSError as exc:
            raise HTTPException(503, "Registered acquisition sample unavailable.") from exc
        except (SchemaError, ValidationError) as exc:
            raise HTTPException(422, "Acquisition sample failed validation.") from exc

    @app.get("/market/v2/sources", dependencies=dashboard)
    def sources(request: Request) -> dict:
        if request.query_params:
            raise HTTPException(422, "Source inventory takes no parameters.")
        return source_inventory(jobs.reader_dsn)

    @app.get("/market/v2/missions", dependencies=dashboard)
    def inspect_missions(mission_id: Identifier | None = None) -> dict:
        return mission_status(jobs.reader_dsn, mission_id)

    @app.post("/market/v2/missions", dependencies=write)
    def manage_missions(command: MissionCommand | MissionTick | SessionRefresh, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        try:
            if isinstance(command, SessionRefresh):
                try:
                    return refresh_session(
                        jobs.dsn, command, feed=session_feed, armed_generation=armed_here.get(command.mission_id),
                    )
                except ConnectionError as exc:
                    raise HTTPException(503, str(exc)) from exc
            if isinstance(command, MissionTick):
                if session_feed is not None and command.mission_id == session_feed.mission_id:
                    raise HTTPException(409, "Use refresh_session for a feed-bound mission.")
                return tick_mission(jobs.dsn, command, armed_generation=armed_here.get(command.mission_id))
            if command.action == "register":
                assert command.spec is not None
                return register_mission(jobs.dsn, command.spec)
            if command.action == "step":
                assert command.cutoff is not None
                return step_mission(
                    jobs.dsn,
                    mission_id=command.mission_id,
                    cutoff=command.cutoff,
                    ingest_dsn=replay if replay is not None else jobs.reader_dsn,
                    held_issuers=command.held_issuers,
                    max_steps=command.max_steps,
                )
            assert command.expected_generation is not None
            result = control_mission(
                jobs.dsn,
                mission_id=command.mission_id,
                action=command.action,
                expected_generation=command.expected_generation,
                reason=command.reason,
            )
            if command.action in ("arm", "resume"):
                armed_here[command.mission_id] = result["generation"]
            return result
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.post("/market/v2/missions/assisted", dependencies=write)
    def manage_assisted_mission(command: AssistedCommand, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        try:
            if command.action == "start":
                return start_assisted_focus(jobs.dsn, command)
            res_kind = "completed" if command.action == "complete" else "cancelled"
            return resolve_assisted_focus(
                jobs.dsn,
                mission_id=command.mission_id,
                assignment_id=command.assignment_id,
                resolution=res_kind,
            )
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/market/v2/leads", dependencies=dashboard)
    def inspect_leads(mission_id: Identifier | None = None) -> dict:
        return {"leads": list_human_leads(jobs.reader_dsn, mission_id=mission_id)}

    @app.post("/market/v2/leads", dependencies=write)
    def submit_lead(command: LeadQueryRequest, response: Response) -> dict:
        response.headers["Cache-Control"] = "no-store"
        try:
            return submit_lead_or_explanation(jobs.dsn, command, reader_dsn=jobs.reader_dsn)
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/market/v2/status", dependencies=[Depends(viewer)])
    def status(run_id: Identifier | None = None, export: bool = False, readiness: bool = False) -> dict:
        if readiness:
            if run_id is not None or export:
                raise HTTPException(422, "Readiness snapshot takes no run_id or export flag.")
            return system_readiness(jobs.reader_dsn)
        if export:
            if not run_id:
                raise HTTPException(422, "A saved run is required for export.")
            result = verified_export(jobs.reader_dsn, jobs.reader_dsn, run_id)
            if not result:
                raise HTTPException(404, "No saved research run.")
            return result
        return jobs.status(run_id)

    @app.post("/market/v2/start", dependencies=write, status_code=202)
    def start(request: ResearchRunRequest) -> dict:
        try:
            accepted = jobs.submit(request)
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        if accepted:
            return accepted
        saved = jobs.status(request.run_id)
        return {"run_id": request.run_id, "stage": saved["stage"], "generation": saved["generation"]}

    @app.post("/market/v2/advance", dependencies=write)
    def advance(command: AdvanceRequest) -> Response:
        checkpoint = advance_book(jobs.dsn, command, reader_dsn=jobs.reader_dsn)
        return Response(market_json({"checkpoint": checkpoint}), media_type="application/json")

    @app.post("/market/v2/control", dependencies=write)
    def control(command: ControlRequest) -> dict:
        return change_control(jobs.dsn, command).model_dump(mode="json")

    def control_route(action: str):
        def execute(body: ControlBody) -> dict:
            command = ControlRequest.model_validate({**body.model_dump(), "action": action})
            if action == "resume":
                return jobs.submit(body.request, resume=command)
            return control(command)
        return execute

    for action in ("pause", "resume", "cancel"):
        app.add_api_route(f"/market/v2/{action}", control_route(action), name=action,
                          methods=["POST"], dependencies=write)

    @app.post("/market/v2/tracking-retry", dependencies=write)
    def retry(command: RetryBody) -> dict:
        try:
            if retry_tracking is not None:
                return retry_tracking(command.run_id, command.export_id)
            return reconcile_export(jobs.dsn, command.run_id, command.export_id)
        except MlflowException as exc:
            raise HTTPException(503, "Tracking unavailable. The export remains pending.") from exc
