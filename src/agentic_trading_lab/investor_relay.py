"""Loopback dashboard API. Only this server sees the read-only viewer credential."""

from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
import httpx
from pydantic import ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .investor import BookScope, RunList, Selection, Summary

_TOKEN = Path("/run/market/viewer/viewer_token")


def _fetch(action: Literal["runs", "summary"], scope: BookScope) -> httpx.Response:
    try:
        token = _TOKEN.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise HTTPException(503, "Viewer unavailable.") from exc
    if not token:
        raise HTTPException(503, "Viewer unavailable.")
    try:
        response = httpx.get(
            f"http://node-red:1880/market/v2/investor/{action}",
            params=scope.model_dump(mode="json"), headers={"Authorization": f"Bearer {token}"},
            trust_env=False, follow_redirects=False, timeout=15,
        )
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Dashboard relay unavailable.") from exc
    if not response.headers.get("x-market-flow", "").strip():
        raise HTTPException(502, "Unconfirmed dashboard response.")
    if response.status_code != 200:
        status = response.status_code if response.status_code in (401, 403, 404, 409, 422, 503) else 502
        raise HTTPException(status, "Dashboard data unavailable.")
    return response


def create_viewer_relay(*, allow_historical: bool = False) -> FastAPI:
    allowed_classes = ("fictional", "historical") if allow_historical else ("fictional",)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if (request.headers.get("sec-fetch-site") not in (None, "same-origin", "none")
                or (origin is not None and origin != str(request.base_url).rstrip("/"))
                or "authorization" in request.headers):
            return JSONResponse({"detail": "Local viewer only."}, 403)
        if len(request.query_params.multi_items()) != len(request.query_params):
            return JSONResponse({"detail": "Repeated dashboard parameter."}, 422)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    def invalid_scope(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Invalid dashboard selection."}, 422)

    @app.exception_handler(ValidationError)
    def invalid_payload(request: Request, exc: ValidationError) -> JSONResponse:
        return JSONResponse({"detail": "Invalid dashboard response."}, 502)

    @app.get("/api/investor/runs")
    def runs(scope: Annotated[BookScope, Query()]) -> RunList:
        result = RunList.model_validate_json(_fetch("runs", scope).content)
        if (result.experiment_id, result.book_id) != (scope.experiment_id, scope.book_id) or result.data_class not in allowed_classes:
            raise HTTPException(502, "Mismatched dashboard response.")
        return result

    @app.get("/api/investor/summary")
    def summary(scope: Annotated[Selection, Query()]) -> Summary:
        result = Summary.model_validate_json(_fetch("summary", scope).content)
        if any(getattr(result, key) != value for key, value in scope.model_dump().items()) or result.data_class not in allowed_classes:
            raise HTTPException(502, "Mismatched dashboard response.")
        return result

    return app


def create_dashboard(*, allow_historical: bool = False) -> FastAPI:
    """Opt-in same-origin host for the compiled client, never the project directory."""
    app = create_viewer_relay(allow_historical=allow_historical)
    app.mount("/", StaticFiles(directory="/opt/market/dashboard", html=True), name="dashboard")
    return app
