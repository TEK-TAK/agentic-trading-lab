"""Manual V2 operations. Long research runs never own the request thread."""

import asyncio
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
import logging
from threading import Lock

from fastapi import Depends, FastAPI, HTTPException, Response
from mlflow.exceptions import MlflowException
from pydantic import Field

from .market import market_json
from .research_contracts import Digest, Identifier, ResearchRunRequest, _Record
from .research_pool import RESEARCH_WORKERS, Database, ResearchBusy, transaction
from .research_runs import ControlRequest, ResearchLog, change_control, change_control_in, research_run
from .run_status import run_status, verified_export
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

    def __init__(self, dsn: Database, reader_dsn: Database, reader: ReaderPort | None):
        self.dsn = dsn
        self.reader_dsn = reader_dsn
        self.reader = reader
        self.executor = ThreadPoolExecutor(max_workers=RESEARCH_WORKERS, thread_name_prefix="paper-run")
        self.lock = Lock()
        self.active: set[tuple[str, int]] = set()
        self.failed_jobs = 0

    def metrics(self) -> bytes:
        with self.lock:
            failed = self.failed_jobs
        return research_metrics(self.reader_dsn, failed)

    def _execute(self, request: ResearchRunRequest, generation: int) -> None:
        asyncio.run(research_run(request, reader_dsn=self.reader_dsn, checkpoint_dsn=self.dsn,
                                 reader=self.reader, expected_generation=generation))

    def _finish(self, key: tuple[str, int], job: Future) -> None:
        error = None if job.cancelled() else job.exception()
        with self.lock:
            self.active.discard(key)
            if error is not None and not isinstance(error, IdempotencyConflictError):
                self.failed_jobs += 1
        if error is not None:
            logging.getLogger(__name__).warning("Research worker stopped: %s", type(error).__name__)

    def submit(self, request: ResearchRunRequest, *, resume: ControlRequest | None = None) -> dict | None:
        # Reject a full queue inside the transaction, before acknowledging a start
        # or resume. Never require a second checkout after committing either one.
        log = ResearchLog(self.dsn, request)
        admitted = None
        try:
            with transaction(self.dsn) as conn:
                if resume is None:
                    if not log.reserve_in(conn):
                        return None
                    generation = 0
                    response = {"run_id": request.run_id, "stage": "requested", "generation": generation}
                else:
                    updated = change_control_in(conn, resume)
                    response = updated.model_dump(mode="json")
                    step = log.load_in(conn)
                    if step and (step.estimates or step.stage == "blocked"):
                        return response
                    generation = updated.generation
                key = request.run_id, generation
                with self.lock:
                    if key in self.active:
                        return response
                    if len(self.active) >= 4:
                        raise ResearchBusy
                    self.active.add(key)
                    admitted = key
            job = self.executor.submit(self._execute, request, generation)
            admitted = None
        finally:
            if admitted is not None:
                with self.lock:
                    self.active.discard(admitted)
        job.add_done_callback(lambda finished: self._finish(key, finished))
        return response

    def status(self, run_id: str | None) -> dict:
        status = run_status(self.reader_dsn, run_id)
        if status is None:
            raise HTTPException(404, "No saved research run.")
        if run_id and not status["ready"] and status["control"] == "running":
            with self.lock:
                if (run_id, status["generation"]) in self.active:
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
    retry_tracking: Callable[[str, str], dict] | None,
) -> None:
    write = [Depends(operator)]

    @app.get("/market/v2/status", dependencies=[Depends(viewer)])
    def status(run_id: Identifier | None = None, export: bool = False) -> dict:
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
