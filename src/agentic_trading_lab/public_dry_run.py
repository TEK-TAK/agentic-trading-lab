"""One explicitly requested public JSON window, isolated from research and trading."""

import argparse
import asyncio
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
import json
import re

import httpx
import psycopg
from psycopg.types.json import Jsonb

from .market import market_digest
from .public_feeds import IST
from .simulator import ValidationError


_HOSTS = {
    "bse-corporate-announcements": ("api.bseindia.com", "www.bseindia.com"),
    "rbi-dbie": ("dbie.rbi.org.in", "www.rbi.org.in"),
    "fbil-reference-rates": ("www.fbil.org.in",),
}
_LIMIT = 512 * 1024


def verify_target(identity: tuple | None) -> None:
    if identity != ("lab_public_dry_run", "lab-public-dry-run", "", True, "lab_public_reader", False, False):
        raise ValidationError("Refusing non-isolated dry-run target.")


def _permission(conn: psycopg.Connection, source: str) -> tuple[str, int]:
    row = conn.execute("""
        SELECT endpoint, max_age_seconds FROM dry_run.permissions
        WHERE source_id=%s AND collect AND retain AND display AND markdown
          AND expires_at > clock_timestamp()
    """, (source,)).fetchone()
    if not row:
        raise ValidationError("Missing or expired collection, retention, display or Markdown rights.")
    url = httpx.URL(row[0])
    if (url.scheme != "https" or url.host not in _HOSTS[source] or url.port not in (None, 443)
            or url.userinfo or url.fragment or url.path == "/"):
        raise ValidationError("Unapproved public endpoint.")
    return row[0], row[1]


async def _fetch(endpoint: str, transport: httpx.AsyncBaseTransport | None) -> bytes:
    try:
        async with asyncio.timeout(15), httpx.AsyncClient(
            transport=transport, timeout=5, trust_env=False, follow_redirects=False,
        ) as client:
            async with client.stream("GET", endpoint, headers={
                "Accept": "application/json", "Accept-Encoding": "identity",
            }) as response:
                if response.status_code != 200:
                    raise ValidationError(f"Public feed HTTP {response.status_code}.")
                if (response.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
                        or response.headers.get("content-encoding", "identity").lower() != "identity"):
                    raise ValidationError("Expected uncompressed JSON, not a login page or other content.")
                body = bytearray()
                async for part in response.aiter_bytes():
                    if len(body) + len(part) > _LIMIT:
                        raise ValidationError("Public response exceeds size limit.")
                    body.extend(part)
                return bytes(body)
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise ValidationError("Public feed timeout.") from exc
    except httpx.HTTPError as exc:
        raise ValidationError("Public feed transport failed.") from exc


def _identifier(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", value):
        raise ValidationError("Invalid source record identifier.")
    return value


def _records(source: str, body: bytes, now: datetime, max_age: int) -> Iterator[tuple[str, str, datetime, str, dict]]:
    try:
        data = json.loads(body)
        bse = source == "bse-corporate-announcements"
        rows = data["Table"] if bse else data
        if not isinstance(rows, list) or not 1 <= len(rows) <= 250:
            raise ValidationError("Invalid schema, empty window or record limit exceeded.")
        for row in rows:
            if not isinstance(row, dict):
                raise ValidationError("Invalid public record schema.")
            if bse:
                event = _identifier(row["NEWSID"])
                if not isinstance(row["HEADLINE"], str) or not row["HEADLINE"].strip():
                    raise ValidationError("Missing filing headline.")
                stamp = datetime.fromisoformat(row["NEWS_DT"])
                if stamp.tzinfo is None:
                    stamp = stamp.replace(tzinfo=IST)
            else:
                day = date.fromisoformat(row["observation_date"])
                event = f"{_identifier(row['series_id'])}:{day}"
                stamp = datetime.fromisoformat(row["published_at"])
                if (stamp.utcoffset() is None or day > stamp.astimezone(IST).date()
                        or not isinstance(row["unit"], str) or not row["unit"].strip()
                        or not Decimal(str(row["value"])).is_finite()):
                    raise ValidationError("Invalid macro release schema.")
            revision = row.get("revision", 1) if bse else row["revision"]
            if type(revision) is not int or revision < 1:
                raise ValidationError("Invalid source revision.")
            if not 0 <= (now - stamp).total_seconds() < max_age:
                raise ValidationError("Rejected stale or future publication.")
            yield event, str(revision), stamp, market_digest(row), row
    except ValidationError:
        raise
    except (KeyError, TypeError, ValueError, InvalidOperation, OverflowError, RecursionError) as exc:
        raise ValidationError("Invalid public JSON schema.") from exc


async def collect(source: str, *, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    if source not in _HOSTS:
        raise ValidationError("Unsupported public source.")
    with psycopg.connect(
        host="/run/public-dry-run", dbname="lab_public_dry_run", user="lab_public_reader",
        connect_timeout=3, autocommit=True, options="-c statement_timeout=5000 -c lock_timeout=2000",
    ) as conn:
        verify_target(conn.execute("""
            SELECT current_database(), current_setting('cluster_name'), current_setting('listen_addresses'),
                   inet_server_addr() IS NULL, current_user, rolsuper,
                   to_regnamespace('research_v1') IS NOT NULL OR to_regnamespace('research') IS NOT NULL
            FROM pg_roles WHERE rolname=current_user
        """).fetchone())
        endpoint, max_age = _permission(conn, source)
        body = await _fetch(endpoint, transport)
        inserted = 0
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (source,))
            if _permission(conn, source) != (endpoint, max_age):
                raise ValidationError("Collection policy changed during retrieval.")
            now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
            for event, revision, stamp, digest, row in _records(source, body, now, max_age):
                key = (source, event, revision)
                saved = conn.execute("""
                    SELECT digest FROM dry_run.receipts WHERE source_id=%s AND event_id=%s AND revision=%s
                """, key).fetchone()
                if saved:
                    if saved[0] != digest:
                        raise ValidationError("Revision conflict; window rolled back.")
                    continue
                summary = f"# {source} / {event}\n\nRevision {revision} · {stamp.isoformat()}\n\nSHA-256: `{digest}`\n"
                conn.execute("""
                    INSERT INTO dry_run.receipts
                        (source_id,event_id,revision,published_at,digest,payload,summary_md)
                    VALUES (%s,%s,%s,%s,%s,%s,%s)
                """, (*key, stamp, digest, Jsonb(row), summary))
                inserted += 1
            cursor = conn.execute("SELECT through_publication FROM dry_run.cursors WHERE source_id=%s",
                                  (source,)).fetchone()[0]
            _permission(conn, source)
        return {"source": source, "inserted": inserted, "cursor": cursor.isoformat()}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--source", required=True, choices=tuple(_HOSTS))
    parser.add_argument("--confirm-isolated-fetch", action="store_true", required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(asyncio.run(collect(args.source))))
    except ValidationError as exc:
        parser.error(str(exc))
    except httpx.InvalidURL:
        parser.error("Invalid approved endpoint.")
    except psycopg.Error:
        parser.error("Isolated store unavailable or transaction rejected.")


if __name__ == "__main__":
    main()
