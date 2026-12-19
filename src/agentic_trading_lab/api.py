"""Internal HTTP API contract (FastAPI when installed) for paper worker calls."""

from collections.abc import Callable
from decimal import Decimal
import hmac
import os

from .db_config import connection_dsn, read_secret
from .models import PaperTradeInput, RunRequest
from .service import PaperLedgerService
from .simulator import IdempotencyConflictError, ValidationError
from .storage import PostgresLedgerStore
from .vault_index import search_vault_notes
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest

_API_REQUESTS = Counter(
    "agentic_lab_http_requests_total",
    "HTTP requests handled by the local paper worker API.",
    ("method", "route", "status"),
)


def build_default_service() -> PaperLedgerService:
    """Build the operational API only against the durable PostgreSQL ledger."""
    dsn = os.getenv("DATABASE_URL", "").strip() or connection_dsn("LEDGER_DB")
    store = PostgresLedgerStore(dsn)
    store.initialize()
    return PaperLedgerService(store)


def create_app(service: PaperLedgerService | None = None, *, api_token: str | None = None):
    """Create the FastAPI application exposing /health, POST /runs, and GET /runs/{run_id}."""
    try:
        from fastapi import Depends, FastAPI, HTTPException, Query, Response  # type: ignore[import-not-found]
        from pydantic import BaseModel, Field  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "FastAPI dependencies are not installed. Install optional extra: "
            "pip install -e '.[api]'"
        ) from exc

    svc = service or build_default_service()
    app = FastAPI(
        title="Agentic Trading Lab Worker (Paper Only)",
        version="0.1.0",
        description="Deterministic Milestone 1 paper-trading worker for local simulation.",
    )
    require_local_token = configure_local_api(app, api_token or read_secret("WORKER_API_TOKEN"))

    class TradePayload(BaseModel):
        book: str = Field(default="paper-exercise")
        session: str = Field(default="2026-12-17")
        instrument: str = Field(default="EXAMPLE_EQ")
        starting_cash: Decimal = Field(default=Decimal("100000"))
        quantity: int = Field(default=10, gt=0)
        buy_fill: Decimal = Field(default=Decimal("500"), gt=0)
        sell_fill: Decimal = Field(default=Decimal("502"), gt=0)
        entry_charges: Decimal = Field(default=Decimal("12"), ge=0)
        exit_charges: Decimal = Field(default=Decimal("12"), ge=0)
        cutoff_ist: str = Field(default="09:00")
        mode: str = Field(default="exercise")
        experiment_version: str = Field(default="milestone-1-fixture")

    class RunPayload(BaseModel):
        run_id: str = Field(min_length=1)
        snapshot_hash: str | None = None
        trade: TradePayload

    @app.get("/health")
    def health() -> dict[str, object]:
        return svc.health()

    @app.get("/vault/search", dependencies=[Depends(require_local_token)])
    def vault_search(
        query: str = Query(min_length=1, max_length=512),
        limit: int = 10,
    ) -> dict[str, object]:
        try:
            results = search_vault_notes(connection_dsn("RETRIEVAL_DB"), query, limit=limit)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"query": query, "results": results}

    @app.post("/runs", dependencies=[Depends(require_local_token)])
    def post_run(payload: RunPayload, response: Response) -> dict[str, object]:
        req = RunRequest(
            run_id=payload.run_id,
            snapshot_hash=payload.snapshot_hash,
            trade=PaperTradeInput(**payload.trade.model_dump()),
        )
        try:
            result = svc.execute_run(req)
        except IdempotencyConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        response.status_code = 200 if result.idempotent_replay else 201
        return result.to_dict()

    @app.get("/runs/{run_id}", dependencies=[Depends(require_local_token)])
    def get_run(run_id: str) -> dict[str, object]:
        result = svc.get_run(run_id)
        if result is None:
            raise HTTPException(status_code=404, detail=f"Run {run_id!r} not found.")
        return result.to_dict()

    return app


def bearer_guard(token: str | None, viewer_token: str | None = None, *, read_only: bool = False):
    from fastapi import Header, HTTPException

    if not token or viewer_token == "" or token == viewer_token:
        raise RuntimeError("API credentials must be non-empty and distinct.")

    def require_local_token(authorization: str | None = Header(default=None)) -> None:
        supplied = (authorization or "").encode()
        if hmac.compare_digest(supplied, f"Bearer {token}".encode()):
            return
        if viewer_token and hmac.compare_digest(supplied, f"Bearer {viewer_token}".encode()):
            if read_only:
                return
            raise HTTPException(403, "Operator authority required.")
        raise HTTPException(
            status_code=401, detail="A valid local bearer token is required.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return require_local_token


def configure_local_api(
    app, token: str | None, viewer_token: str | None = None, *, extra_metrics: Callable[[], bytes] | None = None,
):
    """Share authentication and request metrics, never service credentials or ledger access."""
    from fastapi import Response

    require_local_token = bearer_guard(token, viewer_token)

    @app.middleware("http")
    async def collect_metrics(request, call_next):
        response = await call_next(request)
        route = request.scope.get("route")
        route_name = getattr(route, "path", "unmatched")
        _API_REQUESTS.labels(request.method, route_name, str(response.status_code)).inc()
        return response

    @app.get("/metrics")
    def metrics() -> Response:
        content = generate_latest()
        if extra_metrics:
            content += extra_metrics()
        return Response(content=content, media_type=CONTENT_TYPE_LATEST)

    return require_local_token
