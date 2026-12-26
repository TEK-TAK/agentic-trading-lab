"""Local status for the standalone Upstox diagnostic. No provider calls or credentials."""

import argparse
from datetime import date
from hashlib import sha256
from html import escape
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import NamedTemporaryFile
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
import psycopg
from pydantic import AwareDatetime, Field, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .cli import upstox_check_digest
from .migration_runner import migrate_research_database
from .research_contracts import Digest, Identifier, _Record
from .research_pool import require_research_socket

_REPORT = Path("/var/tmp/upstox.json")

_ENDPOINT_LABELS = {
    "market_status_v2": "Market Status V2 (OAuth2)",
    "instruments_search_v2": "Instruments Search V2 (OAuth2)",
    "historical_candle_v3": "Historical Daily Candle V3",
    "market_quote_ltp_v3": "Market Quote LTP V3 (OAuth2)",
    "fundamentals_key_ratios_v2": "Company Key Ratios V2 (OAuth2)",
    "fundamentals_share_holdings_v2": "Quarterly Shareholding V2 (OAuth2)",
    "news_v2": "Instrument News V2 (OAuth2)",
    "fii_flows_v2": "FII Cash/FO Flows V2 (OAuth2)",
    "dii_flows_v2": "DII Cash Flows V2 (OAuth2)",
}


class SuiteCounts(_Record):
    matched_instruments: int = Field(ge=0)
    ltp_quotes: int = Field(default=0, ge=0)
    key_ratios: int = Field(default=0, ge=0)
    shareholding_categories: int = Field(default=0, ge=0)
    news_items: int = Field(default=0, ge=0)
    fii_rows: int = Field(default=0, ge=0)
    dii_rows: int = Field(default=0, ge=0)


class Delivery(_Record):
    source: Literal["upstox-analytics"]
    venue: Literal["NSE", "BSE"]
    isin: str = Field(pattern=r"^IN[A-Z0-9]{9}[0-9]$")
    session: date
    batch_id: Identifier
    delivery: Literal["validated"]
    received_at: AwareDatetime
    candle_at: AwareDatetime
    evidence_key: Digest
    request_digest: Digest
    stored: Literal[False]
    authentication: Literal["bearer_sent_not_independently_verified", "verified_oauth2"]
    market_status: str | None = Field(default=None, max_length=32, pattern=r"^[A-Z0-9_ -]+$")
    endpoints_verified: tuple[Identifier, ...] = ()
    suite_counts: SuiteCounts | None = None


def _publish(payload: bytes) -> None:
    with NamedTemporaryFile(dir=_REPORT.parent, delete=False) as tmp:
        tmp.write(payload)
    os.replace(tmp.name, _REPORT)


def grant(args: list[str]) -> int:
    """Owner-only local socket helper to authorize one exact Upstox diagnostic request."""
    parser = argparse.ArgumentParser(prog="upstox_status grant", allow_abbrev=False)
    parser.add_argument("--venue", choices=("NSE", "BSE"), required=True)
    parser.add_argument("--isin", required=True)
    parser.add_argument("--session", type=date.fromisoformat, required=True)
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--authorization-id", required=True)
    parser.add_argument("--verify-auth", action="store_true")
    parser.add_argument("--full-suite", action="store_true")
    parser.add_argument("--symbol", default=None)
    parsed = parser.parse_args(args)

    digest = upstox_check_digest(
        authorization_id=parsed.authorization_id,
        batch_id=parsed.batch_id,
        venue=parsed.venue,
        isin=parsed.isin,
        session=parsed.session,
        verify_auth=parsed.verify_auth,
        full_suite=parsed.full_suite,
        symbol=parsed.symbol,
    )
    terms_digest = sha256(f"owner-upstox-analytics:{parsed.authorization_id}".encode()).hexdigest()
    dsn = "host=/var/run/postgresql dbname=postgres user=postgres connect_timeout=3"
    with psycopg.connect(dsn) as conn:
        _check_target(conn, "postgres")
        conn.execute("""
            INSERT INTO research_v1.source_authorizations
                (authorization_id, source_id, data_class, permitted_uses, prohibited_uses, terms_sha256)
            VALUES (%s, 'upstox-analytics', 'historical', ARRAY['paper'], ARRAY['live_orders'], %s)
            ON CONFLICT (authorization_id) DO NOTHING
        """, (parsed.authorization_id, terms_digest))
        conn.execute("""
            INSERT INTO research_v1.ingestion_grants
                (authorization_id, batch_id, revision_sha256, purpose, destination)
            VALUES (%s, %s, %s, 'paper', 'local')
            ON CONFLICT (authorization_id, batch_id, purpose, destination, revision_sha256) DO NOTHING
        """, (parsed.authorization_id, parsed.batch_id, digest))
    print(json.dumps({
        "granted": True,
        "authorization_id": parsed.authorization_id,
        "batch_id": parsed.batch_id,
        "request_digest": digest,
        "full_suite": parsed.full_suite,
    }))
    return 0


def check(args: list[str]) -> int:
    if "--token-path" in args or any(arg.startswith(("--token-path=", "--report-html")) for arg in args):
        raise SystemExit("This deployment uses only its dedicated token mount and receipt.")
    command = ["agentic-lab", "ingest-market", "upstox-check", *args]
    if "--confirm-fetch" not in args:
        return subprocess.run(command).returncode
    _grant_count()
    _publish(b'{"delivery":"unconfirmed"}')
    result = subprocess.run(command, stdout=subprocess.PIPE)
    if result.returncode:
        return result.returncode
    try:
        receipt = Delivery.model_validate_json(result.stdout)
    except ValidationError:
        raise SystemExit("Invalid delivery receipt; check remains unconfirmed.") from None
    _publish(receipt.model_dump_json().encode())
    auth_out = "verified_oauth2" if receipt.authentication == "verified_oauth2" else "unverified"
    print(json.dumps({
        "delivery": receipt.delivery,
        "authentication": auth_out,
        "endpoints_verified": list(receipt.endpoints_verified),
    }))
    return 0


def _check_target(conn: psycopg.Connection, role: str) -> None:
    identity = conn.execute("""
        SELECT current_setting('cluster_name'), current_setting('listen_addresses'),
               inet_server_addr() IS NULL, current_database(), current_user, session_user,
               to_regnamespace('research') IS NULL AND NOT EXISTS (
                   SELECT FROM pg_catalog.pg_class
                   WHERE relnamespace=to_regnamespace('public') AND relname='runs'
               )
    """).fetchone()
    if identity != ("lab-upstox-check", "", True, "postgres", role, role, True):
        raise RuntimeError("Expected the dedicated socket-only Upstox registry.")


def bootstrap() -> None:
    dsn = "host=/var/run/postgresql dbname=postgres user=postgres connect_timeout=3"
    with psycopg.connect(dsn) as conn:
        _check_target(conn, "postgres")
    applied = migrate_research_database(dsn)
    with psycopg.connect(dsn) as conn:
        _check_target(conn, "postgres")
        conn.execute("""
            DO $$
            BEGIN
                IF EXISTS (SELECT FROM research_v1.books) OR EXISTS (SELECT FROM research_v1.runs) THEN
                    RAISE EXCEPTION 'Refusing a populated research store';
                END IF;
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest') THEN
                    CREATE ROLE r2p_ingest LOGIN NOINHERIT;
                END IF;
                IF EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest' AND
                    (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                     OR EXISTS (SELECT FROM pg_auth_members WHERE member=pg_roles.oid))) THEN
                    RAISE EXCEPTION 'Expected a restricted ingestion role';
                END IF;
            END $$;
            REVOKE ALL ON DATABASE postgres FROM PUBLIC;
            REVOKE ALL ON SCHEMA public, research_v1 FROM PUBLIC;
            GRANT CONNECT ON DATABASE postgres TO r2p_ingest;
            GRANT USAGE ON SCHEMA research_v1 TO r2p_ingest;
            GRANT SELECT ON research_v1.source_authorizations, research_v1.ingestion_grants,
                research_v1.ingestion_revocations, research_v1.active_research_grants TO r2p_ingest;
            ALTER ROLE r2p_ingest SET default_transaction_read_only = on;
        """)
    print(f"Upstox registry: {len(applied)} migrations applied. No source permissions issued.")


def _grant_count() -> int:
    try:
        dsn = os.environ.get("RESEARCH_INGEST_URL", "")
        require_research_socket(dsn)
        with psycopg.connect(dsn) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            _check_target(conn, "r2p_ingest")
            count, = conn.execute("""
                SELECT count(*) FROM research_v1.active_research_grants
                WHERE source_id='upstox-analytics' AND data_class='historical'
                  AND purpose='paper' AND destination='local'
            """).fetchone()
            return count
    except (psycopg.Error, RuntimeError, ValueError) as exc:
        raise HTTPException(503, "Upstox registry unavailable or incorrect target.") from exc


def status() -> dict:
    result: dict = {
        "registry": "connected",
        "active_grants": _grant_count(),
        "authentication": "unverified",
        "delivery": "not_tested",
        "live_orders_enabled": False,
    }
    try:
        raw = _REPORT.read_bytes()
        if raw == b'{"delivery":"unconfirmed"}':
            result["delivery"] = "unconfirmed"
        else:
            receipt = Delivery.model_validate_json(raw)
            result.update(receipt.model_dump(mode="json", include={"delivery", "received_at", "session", "venue"}))
            if receipt.authentication == "verified_oauth2":
                result["authentication"] = "verified_oauth2"
            if receipt.market_status is not None:
                result["market_status"] = receipt.market_status
            if receipt.endpoints_verified:
                result["endpoints_verified"] = list(receipt.endpoints_verified)
            if receipt.suite_counts is not None:
                result["suite_counts"] = receipt.suite_counts.model_dump(mode="json")
    except FileNotFoundError:
        pass
    except (OSError, ValidationError) as exc:
        raise HTTPException(503, "Unreadable delivery receipt.") from exc
    return result


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.get("/health")
def health() -> dict:
    return status()


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    try:
        state = status()
    except HTTPException as exc:
        return HTMLResponse(escape(exc.detail), status_code=503, headers={"Cache-Control": "no-store"})
    count = state["active_grants"]
    auth_label = "Verified (OAuth2)" if state["authentication"] == "verified_oauth2" else "Unverified"
    reason = ("No active Upstox request grants. The registry owner must approve the exact request."
              if not count else "Each request requires a matching, current grant. Live orders remain disabled.")
    delivery = {"not_tested": "Not tested", "unconfirmed": "Unconfirmed", "validated": "Validated"}[state["delivery"]]
    details = ""
    if state["delivery"] == "validated":
        market_badge = f" · Market status: {escape(str(state['market_status']))}" if state.get("market_status") else ""
        details = (
            f"<p>Last check: {escape(str(state['venue']))} session {escape(str(state['session']))}, "
            f"received {escape(str(state['received_at']))}{market_badge}.</p>"
        )
        if state.get("endpoints_verified"):
            items = "".join(
                f"<li>✓ {escape(_ENDPOINT_LABELS.get(ep, ep))}</li>"
                for ep in state["endpoints_verified"]
            )
            counts_html = ""
            if isinstance(state.get("suite_counts"), dict):
                sc = state["suite_counts"]
                counts_html = (
                    f"<p><small>Matched instruments: {sc.get('matched_instruments', 0)} · "
                    f"LTP quotes: {sc.get('ltp_quotes', 0)} · "
                    f"Key ratios: {sc.get('key_ratios', 0)} · "
                    f"Shareholding groups: {sc.get('shareholding_categories', 0)} · "
                    f"News items: {sc.get('news_items', 0)} · "
                    f"FII/DII rows: {sc.get('fii_rows', 0)}/{sc.get('dii_rows', 0)}</small></p>"
                )
            details += f"<h2>Verified Upstox APIs</h2><ul>{items}</ul>{counts_html}"
    return HTMLResponse(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Upstox | Trading Lab</title>
<style>body{{font:17px/1.55 system-ui;background:#eef5f5;color:#123849;margin:6vh auto;padding:1rem;max-width:46rem}}
main{{background:white;padding:2rem;border-radius:1rem}}h1,h2{{line-height:1.2}}h2{{font-size:1.15rem;margin-top:1.5rem}}
dl{{display:grid;grid-template-columns:1fr auto}}dt,dd{{padding:.7rem 0;border-bottom:1px solid #eee;margin:0}}
dd{{text-align:right;font-weight:bold}}ul{{padding-left:1.3rem}}aside{{padding:1rem;background:#fff4d9;color:#633e08}}</style>
<main><small>Trading Lab / Isolated worker</small><h1>Upstox connectivity</h1>
<dl><dt>Ingestion database</dt><dd>Connected</dd>
<dt>Active local grants</dt><dd>{count}</dd>
<dt>Token authentication</dt><dd>{auth_label}</dd>
<dt>Historical delivery</dt><dd>{delivery}</dd></dl>{details}
<aside>{reason}</aside><p>This page reads the database and saved receipt only.
It never requests prices, calls AI or places orders.</p></main></html>""",
                        headers={"Cache-Control": "no-store", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


if __name__ == "__main__":
    if sys.argv[1:2] == ["grant"]:
        raise SystemExit(grant(sys.argv[2:]))
    if sys.argv[1:2] == ["check"]:
        raise SystemExit(check(sys.argv[2:]))
    if sys.argv[1:] != ["bootstrap"]:
        raise SystemExit("Expected bootstrap.")
    bootstrap()
