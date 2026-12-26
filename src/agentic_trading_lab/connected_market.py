"""Private, request-driven fictional research API. No operational database or provider."""

from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import asdict
from decimal import Decimal
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile
import threading
import time
from typing import Annotated, Literal, TypedDict
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from langgraph.graph import END, START, StateGraph
from mlflow.entities import Metric, Param
from mlflow.exceptions import MlflowException
from mlflow.tracking import MlflowClient
from prometheus_client import Counter
import psycopg
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .api import bearer_guard, configure_local_api
from .db_config import connection_dsn
from .fictional_market import PORTFOLIOS, SESSIONS, market_day, opening_observations, review_times
from .market import Decision, MarketDay, Review, market_digest, market_json, review_decision, scan_market
from .portfolio import CLOCK, portfolio_book
from .pre_decision import PlanReview, prepare_plan
from .research_memory import ResearchMemory
from .research_pool import ResearchBusy, ResearchPools
from .session_acquisition import SessionFeed
from .simulator import IdempotencyConflictError, ReconciliationError, ValidationError
from .specialists import MockReader, ReaderPort
from .supervised_api import ManualRuns, install_routes

_STAGES = Counter("market_stage_completed_total", "Completed fictional graph steps.", ("stage",))
DecisionId = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class HistoryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    stage: Literal["history"]


class ReopenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    stage: Literal["reopen"]
    decision_id: DecisionId
    checkpoint: Literal["scan", "first", "hold", "next"] = "scan"


class PortfolioRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    stage: Literal["book", "advance"]
    market: Literal["BOTH", "NSE", "BSE"]
    portfolio: str
    step: int | None = Field(default=None, ge=0, lt=len(CLOCK))

    @model_validator(mode="after")
    def validate_step(self):
        if self.portfolio not in PORTFOLIOS or (self.stage == "advance") != (self.step is not None):
            raise ValueError("Choose a fictional book and provide a step only when advancing.")
        return self


class MarketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    session: str
    market: Literal["BOTH", "NSE", "BSE"]
    portfolio: str
    stage: Literal["scan", "first", "hold", "next"] = "scan"
    decision_id: DecisionId | None = None

    @model_validator(mode="after")
    def validate_selection(self):
        if self.session not in SESSIONS or self.portfolio not in PORTFOLIOS:
            raise ValueError("Select a supported fictional session and portfolio.")
        if (self.stage == "scan") != (self.decision_id is None):
            raise ValueError("Only a review must include the original decision ID.")
        return self


class MarketState(TypedDict, total=False):
    request: MarketRequest
    day: MarketDay
    decision: Decision
    recall: list[dict] | None
    review: Review


def _prepare(state: MarketState) -> MarketState:
    return {"day": market_day(state["request"].session)}


def _rank(state: MarketState) -> MarketState:
    request = state["request"]
    decision = scan_market(state["day"], request.market, PORTFOLIOS[request.portfolio])
    if request.decision_id is not None and request.decision_id != decision.decision_id:
        raise IdempotencyConflictError("The scenario changed. Run a new scan before revealing prices.")
    return {"decision": decision}


def _review(state: MarketState) -> MarketState:
    clock = review_times(state["day"])[state["request"].stage]
    return {"review": review_decision(state["decision"], opening_observations(), clock)}


def _workflow(memory: ResearchMemory | None):
    graph = StateGraph(MarketState)
    graph.add_node("prepare", _prepare)
    graph.add_node("rank", _rank)
    graph.add_node("reveal", _review)
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "rank")
    last = "rank"
    if memory is not None:
        def remember(state: MarketState) -> MarketState:
            request = state["request"]
            cases = memory.confirm_decision(state["decision"], request.portfolio, insert=request.stage == "scan")
            return {"recall": cases}

        last = "recall" if memory.recall else "confirm"
        graph.add_node(last, remember)
        graph.add_edge("rank", last)
    graph.add_conditional_edges(last, lambda s: END if s["request"].stage == "scan" else "reveal")
    graph.add_edge("reveal", END)
    return graph.compile()


class ExperimentLog:
    """One API process serializes identical final reviews in this temporary lab."""

    def __init__(self, client: MlflowClient | None):
        self.client = client
        self.lock = threading.Lock()

    def record(self, decision: Decision, review: Review) -> str:
        result_id = market_digest(asdict(review))
        metrics: dict[str, Decimal | int | None] = {
            "scored": review.scored,
            "baseline_brier": review.baseline_brier,
            "recent_brier": review.recent_brier,
            "observed_rise_rate": review.observed_rise_rate,
        }
        if review.closed_window:
            metrics["paper_net_inr"] = review.closed_window.net_inr
        params = {
            "session": decision.cutoff.date().isoformat(),
            "scope": decision.market,
            "policy": decision.policy.version,
            "model": decision.model,
            "snapshot": decision.snapshot_hash,
            "action": decision.action,
        }
        with self.lock:
            if self.client is None:
                self.client = MlflowClient(tracking_uri="http://mlflow:5000")
            previous = self.client.search_runs(
                ["0"], filter_string=f"tags.review_id = '{result_id}' AND attributes.status = 'FINISHED'",
                max_results=1,
            )
            if previous:
                return previous[0].info.run_id
            run = self.client.create_run(
                "0", tags={"review_id": result_id, "decision_id": decision.decision_id},
                run_name=f"fictional-{decision.decision_id[:12]}",
            )
            run_id = run.info.run_id
            now = int(time.time() * 1000)
            try:
                self.client.log_batch(
                    run_id,
                    metrics=[Metric(k, float(v), now, 0) for k, v in metrics.items() if v is not None],
                    params=[Param(k, v) for k, v in params.items()],
                    synchronous=True,
                )
            except MlflowException:
                self.client.set_terminated(run_id, "FAILED")
                raise
            self.client.set_terminated(run_id, "FINISHED")
            return run_id


def create_fixture_market_app(
    *, token: str, experiments: ExperimentLog | None = None, memory: ResearchMemory | None = None,
    portfolio_enabled: bool = False, supervised_dsn: str | None = None,
    reader_dsn: str | None = None, reader: ReaderPort | None = None,
    retry_tracking: Callable[[str, str], dict] | None = None, viewer_token: str | None = None,
    replay_dsn: str | None = None, session_feed: SessionFeed | None = None,
) -> FastAPI:
    if portfolio_enabled and (memory is None or not memory.recall):
        raise RuntimeError("Portfolio mode requires the isolated recall database.")
    pools = jobs = None
    if supervised_dsn:
        deployed = os.getenv("MARKET_MEMORY") == "supervised"
        if deployed and not reader_dsn:
            raise RuntimeError("Both isolated research connections are required.")
        if reader_dsn is None:
            reader_dsn = supervised_dsn
        pools = ResearchPools(supervised_dsn, reader_dsn, replay_dsn)
        # Direct factory tests can omit ASGI lifespan. The private deployment
        # always uses the pools and fails closed if lifespan was disabled.
        jobs = ManualRuns(pools.writer if deployed else supervised_dsn,
                          pools.reader if deployed else reader_dsn, reader if reader is not None else MockReader(),
                          replay_dsn=pools.replay if deployed else replay_dsn)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if jobs is None or pools is None:
            yield
            return
        jobs.dsn, jobs.reader_dsn, jobs.replay_dsn = pools.writer, pools.reader, pools.replay
        with pools.open():
            try:
                yield
            finally:
                jobs.executor.shutdown(wait=True)

    app = FastAPI(title="Fictional market research", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    guard = configure_local_api(app, token, viewer_token, extra_metrics=jobs.metrics if jobs else None)
    workflow = _workflow(memory)
    tracker = experiments or ExperimentLog(None if jobs else MlflowClient(tracking_uri="http://mlflow:5000"))

    @app.exception_handler(psycopg.Error)
    def database_error(request: Request, exc: psycopg.Error) -> JSONResponse:
        return JSONResponse({"detail": "Research memory unavailable. Retry after checking PostgreSQL."}, 503)

    @app.exception_handler(IdempotencyConflictError)
    def conflicting_result(request: Request, exc: IdempotencyConflictError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(ReconciliationError)
    def invalid_book(request: Request, exc: ReconciliationError) -> JSONResponse:
        return JSONResponse({"detail": "Portfolio failed reconciliation. No checkpoint committed."}, 409)

    @app.get("/health")
    def health():
        if memory is not None:
            memory.check(portfolio=portfolio_enabled)
        return {"status": "ok", "fictional": True, "live_orders_enabled": False, "llm_enabled": False}

    if jobs:
        app.state.research_pools = pools
        app.state.manual_runs = jobs

        @app.exception_handler(ResearchBusy)
        def research_busy(request: Request, exc: ResearchBusy) -> JSONResponse:
            return JSONResponse({"detail": "Research capacity exhausted. Retry later."}, 503,
                                headers={"Retry-After": "1"})

        install_routes(app, jobs, guard, bearer_guard(token, viewer_token, read_only=True), retry_tracking,
                       replay=pools.replay, session_feed=session_feed)

    @app.post("/market", dependencies=[Depends(guard)])
    def analyse(request: MarketRequest | HistoryRequest | ReopenRequest | PortfolioRequest) -> Response:
        if isinstance(request, PortfolioRequest):
            if not portfolio_enabled or memory is None:
                raise HTTPException(404, "Continuous portfolios are not enabled.")

            def research(session: str) -> PlanReview:
                result = prepare_plan(session, request.market, request.portfolio, memory)
                for stage in result.audit["stages"]:
                    _STAGES.labels(stage).inc()
                if result.decision is None:
                    _STAGES.labels("research_blocked").inc()
                return result

            def score(session: str, previous: str) -> str | None:
                _, data = run_market(MarketRequest(
                    session=session, market=request.market, portfolio=request.portfolio,
                    stage="next", decision_id=previous,
                ))
                run_id = data.get("mlflow_run_id")
                return run_id if isinstance(run_id, str) else None

            book = portfolio_book(memory.dsn, request.market, request.portfolio, request.step, research, score)
            return Response(market_json({"book": book}), media_type="application/json")

        if isinstance(request, (HistoryRequest, ReopenRequest)):
            if memory is None:
                raise HTTPException(404, "Research memory is not enabled.")
            if isinstance(request, HistoryRequest):
                return Response(market_json({"history": memory.history()}), media_type="application/json")
            saved = memory.reopen(request.decision_id, request.checkpoint)
            if saved is None:
                raise HTTPException(404, "No saved decision or checkpoint found.")
            return Response(market_json(saved), media_type="application/json")

        _, body = run_market(request)
        return Response(market_json(body), media_type="application/json")

    def run_market(request: MarketRequest) -> tuple[Decision, dict[str, object]]:
        result: MarketState = {}
        stages: list[str] = []
        try:
            for update in workflow.stream({"request": request}, stream_mode="updates"):
                for name, values in update.items():
                    stages.append(name)
                    _STAGES.labels(name).inc()
                    result.update(values)
        except ValidationError as exc:
            raise HTTPException(422, str(exc)) from exc
        decision = result["decision"]
        body: dict[str, object] = {
            "request_id": uuid4().hex, "stages": stages, "decision": asdict(decision),
        }
        if memory is not None:
            body["stored"] = True
            if result["recall"] is not None:
                body["recall"] = result["recall"]
        if "review" in result:
            review = result["review"]
            body["review"] = asdict(review)
            run_id = None
            if review.scored:
                try:
                    run_id = tracker.record(decision, review)
                    body["mlflow_run_id"] = run_id
                except MlflowException as exc:
                    raise HTTPException(503, "Could not confirm MLflow tracking. Retry the review.") from exc
            if memory is not None:
                memory.save_review(request.stage, review, run_id)
        return decision, body

    return app


def _rotate_token(path: Path) -> str:
    token = secrets.token_hex(32)
    with NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as temp:
        temp.write(token)
    Path(temp.name).replace(path)
    return token


def start_private_api() -> FastAPI:
    """Rotate credentials in the isolated project's in-memory volumes on each start."""
    if os.getenv("MARKET_DATA_MODE") == "current-research":
        from .current_startup import start_current_api

        return start_current_api(_rotate_token)

    if os.getenv("MARKET_DATA_MODE") in ("forward_paper", "shadow_live"):
        from .virtual_market_runtime import start_virtual_paper_api

        return start_virtual_paper_api(_rotate_token)

    # The existing manual API is a fixture lab, not a source of market observations.
    # Keep process liveness separate from readiness to serve financial data.
    if os.getenv("MARKET_DATA_MODE") != "fixture-test":
        app = FastAPI(title="Market worker", docs_url=None, redoc_url=None, openapi_url=None)
        reason = "No authorized market source connected. Research and paper execution are unavailable."

        @app.get("/health")
        def health():
            return {"status": "unconfigured", "data_ready": False, "reason": reason,
                    "llm_enabled": False, "live_orders_enabled": False}

        @app.get("/ready")
        def readiness():
            return JSONResponse(health(), 503, headers={"Cache-Control": "no-store"})

        @app.api_route("/market/{path:path}", methods=["GET", "POST"])
        @app.post("/market")
        def unavailable():
            raise HTTPException(503, reason, headers={"Cache-Control": "no-store"})

        return app
    if os.getenv("MARKET_READER") != "mock":
        raise RuntimeError("The isolated fixture test requires an explicit mock reader.")
    mode = os.getenv("MARKET_MEMORY")
    if mode == "supervised":
        writer = connection_dsn("RESEARCH_V2_CHECKPOINT")
        reader = connection_dsn("RESEARCH_V2_READER")
        if not writer or not reader:
            raise RuntimeError("Both isolated research connections are required.")
        operator_dir = Path("/run/market/operator")
        viewer_dir = Path("/run/market/viewer")
        if operator_dir.samefile(viewer_dir):
            raise RuntimeError("The operator and viewer require separate credential mounts.")
        replay_mode = os.getenv("MARKET_REPLAY", "off")
        if replay_mode not in ("off", "oil-fx.v1"):
            raise RuntimeError("Only oil-fx.v1 with the offline reader supports replay.")
        replay = connection_dsn("RESEARCH_V2_REPLAY") if replay_mode == "oil-fx.v1" else None
        return create_fixture_market_app(
            token=_rotate_token(operator_dir / "operator_token"),
            viewer_token=_rotate_token(viewer_dir / "viewer_token"),
            supervised_dsn=writer, reader_dsn=reader, replay_dsn=replay,
        )
    token = _rotate_token(Path("/run/market/token"))
    if mode is None:
        return create_fixture_market_app(token=token)
    if mode not in ("postgres", "recall", "portfolio"):
        raise RuntimeError("Unsupported MARKET_MEMORY mode.")
    dsn = connection_dsn("RESEARCH_DB")
    if not dsn:
        raise RuntimeError("Research database configuration required.")
    memory = ResearchMemory(dsn, recall=mode in ("recall", "portfolio"))
    return create_fixture_market_app(token=token, memory=memory, portfolio_enabled=mode == "portfolio")
