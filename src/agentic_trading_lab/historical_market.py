"""Read-only Upstox Analytics market collector and DuckDB/Parquet MarketSnapshotPort."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time as clock_time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import unquote, urlsplit
from uuid import uuid4
from zoneinfo import ZoneInfo

import duckdb
import httpx
import pyarrow as pa
import pyarrow.parquet as pq

from .market import Fact, Listing, MarketDay, Move, NOTIONAL_INR, Security, market_json
from .market_observations import Bar, BarSeries, Release, Split, Vintage
from .market_snapshot import (
    ListingPeriod, MarketBatch, SourcePolicy, Surveillance, Universe,
)
from .research_contracts import FamilyCoverage
from .retrieval import session_cutoff_ist
from .simulator import IdempotencyConflictError, Opening, PAISE, ValidationError

IST = ZoneInfo("Asia/Kolkata")

_INTERVAL_MAX_DAYS: dict[str, int] = {
    "1m": 30,
    "5m": 30,
    "15m": 30,
    "30m": 90,
    "60m": 90,
    "1d": 3650,
}

_INTERVAL_DURATION: dict[str, timedelta | None] = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "30m": timedelta(minutes=30),
    "60m": timedelta(minutes=60),
    "1d": None,
}

_FORBIDDEN_SCOPE_TOKENS = (
    "order",
    "portfolio",
    "write",
    "trade",
    "trading",
    "gtt",
    "margin",
    "fund",
    "position",
    "holding",
)

_FORBIDDEN_URL_SEGMENTS = (
    "/order",
    "/orders",
    "/portfolio",
    "/positions",
    "/holdings",
    "/gtt",
    "/trade",
    "/trades",
    "/margins",
    "/user/fund",
)

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

PARQUET_FILES: tuple[str, ...] = (
    "instruments.parquet",
    "bars.parquet",
    "splits.parquet",
    "notices.parquet",
    "releases.parquet",
    "openings.parquet",
)

INSTRUMENTS_SCHEMA = pa.schema([
    ("code", pa.string()),
    ("isin", pa.string()),
    ("issuer", pa.string()),
    ("industry", pa.string()),
    ("venue", pa.string()),
    ("instrument_key", pa.string()),
    ("symbol", pa.string()),
    ("series", pa.string()),
    ("cost_inr", pa.int64()),
    ("liquidity", pa.int64()),
    ("suspended", pa.bool_()),
    ("valid_from", pa.date32()),
    ("valid_until", pa.date32()),
    ("published_at", pa.timestamp("us", tz="UTC")),
    ("received_at", pa.timestamp("us", tz="UTC")),
    ("available_from", pa.timestamp("us", tz="UTC")),
])

BARS_SCHEMA = pa.schema([
    ("code", pa.string()),
    ("venue", pa.string()),
    ("isin", pa.string()),
    ("interval", pa.string()),
    ("session", pa.date32()),
    ("candle_at", pa.timestamp("us", tz="UTC")),
    ("source", pa.string()),
    ("revision", pa.int64()),
    ("opening", pa.string()),
    ("high", pa.string()),
    ("low", pa.string()),
    ("close", pa.string()),
    ("volume", pa.int64()),
    ("corporate_action_factor", pa.int64()),
    ("published_at", pa.timestamp("us", tz="UTC")),
    ("received_at", pa.timestamp("us", tz="UTC")),
    ("available_from", pa.timestamp("us", tz="UTC")),
    ("approved", pa.bool_()),
])

SPLITS_SCHEMA = pa.schema([
    ("code", pa.string()),
    ("venue", pa.string()),
    ("source", pa.string()),
    ("revision", pa.int64()),
    ("effective_at", pa.timestamp("us", tz="UTC")),
    ("factor", pa.int64()),
    ("published_at", pa.timestamp("us", tz="UTC")),
    ("received_at", pa.timestamp("us", tz="UTC")),
    ("available_from", pa.timestamp("us", tz="UTC")),
    ("approved", pa.bool_()),
])

NOTICES_SCHEMA = pa.schema([
    ("code", pa.string()),
    ("venue", pa.string()),
    ("stage", pa.string()),
    ("circular", pa.string()),
    ("published_at", pa.timestamp("us", tz="UTC")),
    ("received_at", pa.timestamp("us", tz="UTC")),
    ("available_at", pa.timestamp("us", tz="UTC")),
])

RELEASES_SCHEMA = pa.schema([
    ("observation_date", pa.date32()),
    ("source", pa.string()),
    ("revision", pa.int64()),
    ("text", pa.string()),
    ("published_at", pa.timestamp("us", tz="UTC")),
    ("received_at", pa.timestamp("us", tz="UTC")),
    ("available_from", pa.timestamp("us", tz="UTC")),
    ("approved", pa.bool_()),
])

OPENINGS_SCHEMA = pa.schema([
    ("session", pa.date32()),
    ("code", pa.string()),
    ("venue", pa.string()),
    ("price", pa.string()),
    ("capacity", pa.int64()),
    ("comparable", pa.bool_()),
    ("published_at", pa.timestamp("us", tz="UTC")),
    ("received_at", pa.timestamp("us", tz="UTC")),
    ("available_from", pa.timestamp("us", tz="UTC")),
])

_SCHEMAS: dict[str, pa.Schema] = {
    "instruments.parquet": INSTRUMENTS_SCHEMA,
    "bars.parquet": BARS_SCHEMA,
    "splits.parquet": SPLITS_SCHEMA,
    "notices.parquet": NOTICES_SCHEMA,
    "releases.parquet": RELEASES_SCHEMA,
    "openings.parquet": OPENINGS_SCHEMA,
}


def _to_utc(value: datetime | str, *, field_name: str = "timestamp") -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValidationError(f"Invalid ISO datetime for {field_name}.") from exc
    elif isinstance(value, datetime):
        parsed = value
    else:
        raise ValidationError(f"Expected aware datetime or ISO string for {field_name}.")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValidationError(f"{field_name} must include a timezone offset.")
    return parsed.astimezone(UTC)


def _to_date(value: date | str, *, field_name: str = "date") -> date:
    if isinstance(value, datetime):
        raise ValidationError(f"{field_name} must be a calendar date, not datetime.")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise ValidationError(f"Invalid ISO date for {field_name}: {value!r}.") from exc
    raise ValidationError(f"Expected date or ISO string for {field_name}.")


def _to_decimal(value: object, *, field_name: str = "price", positive: bool = True) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"Missing or boolean {field_name}.")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"Invalid numeric {field_name}.") from exc
    if not dec.is_finite():
        raise ValidationError(f"Non-finite {field_name} is not allowed.")
    if positive and dec <= 0:
        raise ValidationError(f"{field_name} must be strictly positive.")
    return dec


def _decimal_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _validate_identifier(value: str, *, field_name: str) -> str:
    cleaned = str(value).strip()
    if not _IDENTIFIER_RE.match(cleaned):
        raise ValidationError(f"Invalid identifier for {field_name}: {cleaned!r}.")
    return cleaned


def _normalize_venue(raw: str) -> str:
    token = str(raw).strip().upper()
    if token in ("NSE", "NSE_EQ"):
        return "NSE"
    if token in ("BSE", "BSE_EQ"):
        return "BSE"
    raise ValidationError(f"Unsupported non-equity or unknown venue segment: {raw!r}.")


def _stamp_availability(
    published_at: datetime,
    received_at: datetime,
    declared_delay: timedelta = timedelta(0),
) -> tuple[datetime, datetime, datetime]:
    if declared_delay < timedelta(0):
        raise ValidationError("declared_delay cannot be negative.")
    pub_utc = _to_utc(published_at, field_name="published_at")
    rec_utc = _to_utc(received_at, field_name="received_at")
    avail_utc = max(pub_utc + declared_delay, rec_utc)
    return pub_utc, rec_utc, avail_utc


class RateLimiter:
    """Thread-safe sliding-window / token-bucket limiter for Upstox Analytics ceilings."""

    def __init__(
        self,
        *,
        per_second: int = 50,
        per_minute: int = 500,
        per_30_minutes: int = 2_000,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if any(type(v) is not int or v <= 0 for v in (per_second, per_minute, per_30_minutes)):
            raise ValidationError("RateLimiter ceilings must be positive integers.")
        self.per_second = per_second
        self.per_minute = per_minute
        self.per_30_minutes = per_30_minutes
        self._clock = clock
        self._sleep = sleep
        self._virtual_offset = 0.0
        self._total_calls = 0
        self._lock = threading.Lock()
        self._windows: tuple[tuple[int, float, deque[float]], ...] = (
            (per_second, 1.0, deque()),
            (per_minute, 60.0, deque()),
            (per_30_minutes, 1800.0, deque()),
        )

    @property
    def total_calls(self) -> int:
        with self._lock:
            return self._total_calls

    def _now(self) -> float:
        return float(self._clock()) + self._virtual_offset

    def acquire(self) -> float:
        waited = 0.0
        with self._lock:
            while True:
                now = self._now()
                wait_needed = 0.0
                for limit, span, history in self._windows:
                    cutoff = now - span
                    while history and history[0] <= cutoff:
                        history.popleft()
                    if len(history) >= limit:
                        candidate_wait = (history[0] + span) - now
                        if candidate_wait > wait_needed:
                            wait_needed = candidate_wait
                if wait_needed <= 0.0:
                    for _, _, history in self._windows:
                        history.append(now)
                    self._total_calls += 1
                    return waited
                before = float(self._clock())
                self._sleep(wait_needed)
                after = float(self._clock())
                if after < before + wait_needed - 1e-12:
                    self._virtual_offset += (before + wait_needed) - after
                waited += wait_needed


def split_candle_windows(
    start_date: date | str,
    end_date: date | str,
    interval: str,
) -> tuple[tuple[date, date], ...]:
    """Split [start_date, end_date] into contiguous inclusive windows obeying Upstox limits."""
    start = _to_date(start_date, field_name="start_date")
    end = _to_date(end_date, field_name="end_date")
    if start > end:
        raise ValidationError("start_date must not follow end_date.")
    max_days = _INTERVAL_MAX_DAYS.get(interval)
    if max_days is None:
        raise ValidationError(
            f"Unsupported candle interval {interval!r}; expected one of {sorted(_INTERVAL_MAX_DAYS)}."
        )
    step = timedelta(days=max_days - 1)
    windows: list[tuple[date, date]] = []
    cursor = start
    while cursor <= end:
        chunk_end = min(end, cursor + step)
        windows.append((cursor, chunk_end))
        cursor = chunk_end + timedelta(days=1)
    return tuple(windows)


def _atomic_write_bytes(target: Path, payload: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.parent / f".{target.name}.part.{os.getpid()}.{uuid4().hex}"
    try:
        with staging.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(staging, target)
    finally:
        if staging.exists():
            staging.unlink(missing_ok=True)


def _serialize_parquet(rows: Sequence[Mapping[str, Any]], schema: pa.Schema) -> tuple[bytes, str]:
    columns: dict[str, pa.Array] = {}
    for field in schema:
        values = [row.get(field.name) for row in rows]
        columns[field.name] = pa.array(values, type=field.type)
    table = pa.table(columns, schema=schema)
    buf = io.BytesIO()
    pq.write_table(table, buf, compression="snappy", write_statistics=True)
    raw = buf.getvalue()
    canonical = sha256(market_json(list(rows)).encode("utf-8")).hexdigest()
    return raw, canonical


def _read_existing_rows(path: Path, expected_sha256: str | None = None) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    raw = path.read_bytes()
    if expected_sha256 is not None and sha256(raw).hexdigest() != expected_sha256:
        raise ValidationError(f"Checksum mismatch on existing Parquet file {path.name}.")
    table = pq.read_table(io.BytesIO(raw))
    rows = table.to_pylist()
    for row in rows:
        for key, val in list(row.items()):
            if isinstance(val, datetime):
                row[key] = val.astimezone(UTC)
    return rows


def _canonical_sort_keys() -> dict[str, Callable[[Mapping[str, Any]], tuple]]:
    return {
        "instruments.parquet": lambda r: (
            r["code"], r["venue"], r["symbol"], r["series"], r["valid_from"],
        ),
        "bars.parquet": lambda r: (
            r["code"], r["venue"], r["interval"], r["session"], r["candle_at"], r["revision"],
        ),
        "splits.parquet": lambda r: (
            r["code"], r["venue"], r["source"], r["revision"],
        ),
        "notices.parquet": lambda r: (
            r["code"], r["venue"], r["circular"], r["available_at"],
        ),
        "releases.parquet": lambda r: (
            r["source"], r["observation_date"], r["revision"],
        ),
        "openings.parquet": lambda r: (
            r["session"], r["code"], r["venue"],
        ),
    }


def _dedupe_rows(
    existing: Sequence[Mapping[str, Any]],
    incoming: Sequence[Mapping[str, Any]],
    *,
    key_fn: Callable[[Mapping[str, Any]], tuple],
    immutable_fields: tuple[str, ...],
    table_name: str,
) -> list[dict[str, Any]]:
    by_key: dict[tuple, dict[str, Any]] = {}
    for row in existing:
        item = dict(row)
        by_key[key_fn(item)] = item
    for row in incoming:
        item = dict(row)
        key = key_fn(item)
        prior = by_key.get(key)
        if prior is None:
            by_key[key] = item
            continue
        for field in immutable_fields:
            if prior.get(field) != item.get(field):
                raise IdempotencyConflictError(
                    f"Conflicting {table_name} payload for canonical key {key} on field {field!r}."
                )
        # Preserve original receipt/availability stamps on idempotent replay/resume.
    return [by_key[k] for k in sorted(by_key)]


def _verify_daily_uniqueness(bar_rows: Sequence[Mapping[str, Any]]) -> None:
    seen_daily: dict[tuple, datetime] = {}
    for row in bar_rows:
        if row["interval"] == "1d":
            daily_key = (row["code"], row["venue"], row["interval"], row["session"], row["revision"])
            prev_ts = seen_daily.setdefault(daily_key, row["candle_at"])
            if prev_ts != row["candle_at"]:
                raise ValidationError(
                    f"Duplicate daily bar candle timestamps for {daily_key}."
                )


def _write_batch_tables(
    batch_dir: Path,
    *,
    source_policy: SourcePolicy,
    calendar_version: str,
    sessions: Sequence[date],
    expected_listings: int | None,
    declared_delay_seconds: int,
    tables: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, Any]:
    _validate_identifier(calendar_version, field_name="calendar_version")
    ordered_sessions = tuple(sorted({_to_date(d, field_name="session") for d in sessions}))
    if not ordered_sessions or len(ordered_sessions) != len(sessions) or tuple(sessions) != ordered_sessions:
        raise ValidationError("Batch sessions must be a non-empty, strictly ascending unique sequence.")

    existing_manifest: dict[str, Any] | None = None
    manifest_path = batch_dir / "manifest.json"
    if manifest_path.exists():
        try:
            existing_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValidationError("Existing manifest.json is malformed.") from exc

    key_fns = _canonical_sort_keys()
    immutable_map: dict[str, tuple[str, ...]] = {
        "instruments.parquet": (
            "isin", "issuer", "industry", "instrument_key", "cost_inr",
            "liquidity", "suspended", "valid_until", "published_at",
        ),
        "bars.parquet": (
            "isin", "source", "opening", "high", "low", "close", "volume",
            "corporate_action_factor", "published_at", "approved",
        ),
        "splits.parquet": ("effective_at", "factor", "published_at", "approved"),
        "notices.parquet": ("stage", "published_at"),
        "releases.parquet": ("text", "published_at", "approved"),
        "openings.parquet": ("price", "capacity", "comparable", "published_at"),
    }

    merged_tables: dict[str, list[dict[str, Any]]] = {}
    for filename in PARQUET_FILES:
        expected_sha = None
        if existing_manifest is not None:
            file_meta = existing_manifest.get("files", {}).get(filename)
            if isinstance(file_meta, dict):
                expected_sha = file_meta.get("sha256")
        existing_rows = _read_existing_rows(batch_dir / filename, expected_sha256=expected_sha)
        incoming_rows = tables.get(filename, ())
        merged_tables[filename] = _dedupe_rows(
            existing_rows,
            incoming_rows,
            key_fn=key_fns[filename],
            immutable_fields=immutable_map[filename],
            table_name=filename,
        )

    _verify_daily_uniqueness(merged_tables["bars.parquet"])

    serialized: dict[str, bytes] = {}
    files_meta: dict[str, dict[str, Any]] = {}
    for filename in PARQUET_FILES:
        raw, canonical_sha = _serialize_parquet(merged_tables[filename], _SCHEMAS[filename])
        serialized[filename] = raw
        files_meta[filename] = {
            "rows": len(merged_tables[filename]),
            "sha256": sha256(raw).hexdigest(),
            "canonical_sha256": canonical_sha,
        }

    canonical_bundle = {
        "source_id": source_policy.source_id,
        "batch_id": source_policy.batch_id,
        "data_class": source_policy.data_class,
        "authorization_id": source_policy.authorization_id,
        "calendar_version": calendar_version,
        "sessions": [d.isoformat() for d in ordered_sessions],
        "expected_listings": expected_listings,
        "tables": {name: meta["canonical_sha256"] for name, meta in files_meta.items()},
    }
    content_hash = sha256(market_json(canonical_bundle).encode("utf-8")).hexdigest()

    manifest = {
        "version": "r2p.market.v1",
        "source_id": source_policy.source_id,
        "batch_id": source_policy.batch_id,
        "data_class": source_policy.data_class,
        "authorization_id": source_policy.authorization_id,
        "calendar_version": calendar_version,
        "sessions": [d.isoformat() for d in ordered_sessions],
        "expected_listings": expected_listings,
        "declared_delay_seconds": declared_delay_seconds,
        "permitted_uses": list(source_policy.permitted_uses),
        "prohibited_uses": list(source_policy.prohibited_uses),
        "expires_at": (
            source_policy.expires_at.astimezone(UTC).isoformat()
            if source_policy.expires_at is not None else None
        ),
        "universe": source_policy.universe,
        "coverage": source_policy.coverage.model_dump(mode="json"),
        "content_hash": content_hash,
        "files": files_meta,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    for filename in PARQUET_FILES:
        _atomic_write_bytes(batch_dir / filename, serialized[filename])
    _atomic_write_bytes(manifest_path, manifest_bytes)
    return manifest


def merge_batch_notices(
    batch_dir: Path | str,
    notices: Sequence[Surveillance],
    *,
    published_at: datetime | None = None,
    received_at: datetime | None = None,
) -> dict[str, Any]:
    """Idempotently merge ASM/GSM Surveillance records into an existing batch directory."""
    root = Path(batch_dir)
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        raise ValidationError("Cannot merge notices into an uninitialized batch directory.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    policy = _policy_from_manifest(manifest)
    rows = []
    for notice in notices:
        avail = _to_utc(notice.available_at, field_name="available_at")
        pub = _to_utc(published_at, field_name="published_at") if published_at else avail
        rec = _to_utc(received_at, field_name="received_at") if received_at else avail
        rows.append({
            "code": _validate_identifier(notice.code, field_name="code"),
            "venue": _normalize_venue(notice.venue),
            "stage": notice.stage,
            "circular": str(notice.circular).strip(),
            "published_at": min(pub, avail),
            "received_at": min(rec, avail),
            "available_at": avail,
        })
    return _write_batch_tables(
        root,
        source_policy=policy,
        calendar_version=manifest["calendar_version"],
        sessions=[date.fromisoformat(s) for s in manifest["sessions"]],
        expected_listings=manifest.get("expected_listings"),
        declared_delay_seconds=int(manifest.get("declared_delay_seconds", 0)),
        tables={"notices.parquet": rows},
    )


def merge_batch_releases(
    batch_dir: Path | str,
    releases: Sequence[Release],
) -> dict[str, Any]:
    """Idempotently merge macro Release records into an existing batch directory."""
    root = Path(batch_dir)
    manifest_path = root / "manifest.json"
    if not manifest_path.exists():
        raise ValidationError("Cannot merge releases into an uninitialized batch directory.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    policy = _policy_from_manifest(manifest)
    rows = []
    for rel in releases:
        v = rel.vintage
        if v.available_from is None:
            raise ValidationError("Release vintage requires available_from.")
        pub = _to_utc(v.published_at, field_name="published_at")
        rec = _to_utc(v.received_at, field_name="received_at")
        avail = _to_utc(v.available_from, field_name="available_from")
        if avail < max(pub, rec):
            raise ValidationError("Release available_from cannot precede published_at or received_at.")
        rows.append({
            "observation_date": _to_date(rel.observation_date, field_name="observation_date"),
            "source": _validate_identifier(v.source, field_name="source"),
            "revision": int(v.revision),
            "text": str(rel.text),
            "published_at": pub,
            "received_at": rec,
            "available_from": avail,
            "approved": bool(v.approved),
        })
    return _write_batch_tables(
        root,
        source_policy=policy,
        calendar_version=manifest["calendar_version"],
        sessions=[date.fromisoformat(s) for s in manifest["sessions"]],
        expected_listings=manifest.get("expected_listings"),
        declared_delay_seconds=int(manifest.get("declared_delay_seconds", 0)),
        tables={"releases.parquet": rows},
    )


def _validate_collector_policy(source: SourcePolicy, *, at: datetime) -> None:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValidationError("Permission checks require an aware timestamp.")
    reasons: list[str] = []
    if "virtual_trading_prohibited" in source.prohibited_uses:
        reasons.append("Prohibited use: virtual_trading_prohibited")
    if "paper" in source.prohibited_uses:
        reasons.append("Prohibited use: paper")
    if "paper" not in source.permitted_uses:
        reasons.append("Missing permission: paper")
    if source.expires_at is not None:
        if source.expires_at.tzinfo is None or source.expires_at.utcoffset() is None or source.expires_at <= at:
            reasons.append("Permission expired or expiry unknown")
    if source.data_class != "historical":
        reasons.append("UpstoxAnalyticsCollector requires data_class='historical'")
    if not (source.authorization_id or "").strip():
        reasons.append("Missing historical authorization_id")
    if source.coverage.market == "missing":
        reasons.append("Missing required coverage: market")
    if reasons:
        raise ValidationError("; ".join(reasons))


def _validate_scopes(scopes: Sequence[str]) -> tuple[str, ...]:
    if not scopes:
        raise ValidationError("At least one explicit read-only analytics scope is required.")
    normalized: list[str] = []
    for raw in scopes:
        scope = str(raw).strip().lower()
        if not scope:
            raise ValidationError("Empty credential scope is not allowed.")
        if any(bad in scope for bad in _FORBIDDEN_SCOPE_TOKENS):
            raise ValidationError(
                f"Forbidden order/portfolio mutation scope {raw!r}; only read-only analytics is permitted."
            )
        normalized.append(scope)
    return tuple(normalized)


def _validate_http_target(method: str, url_or_path: str, *, allowed_host: str | None = None) -> None:
    verb = str(method).strip().upper()
    if verb != "GET":
        raise ValidationError(
            f"Forbidden HTTP method {verb!r}: UpstoxAnalyticsCollector is strictly read-only (GET only)."
        )
    parsed = urlsplit(url_or_path)
    if parsed.scheme and parsed.scheme.lower() != "https":
        raise ValidationError(f"Only HTTPS endpoints are allowed; got scheme {parsed.scheme!r}.")
    if allowed_host and parsed.netloc and parsed.netloc.lower() != allowed_host.lower():
        raise ValidationError(f"Unexpected endpoint host {parsed.netloc!r}; expected {allowed_host!r}.")
    decoded_path = unquote(parsed.path or url_or_path).lower()
    while "//" in decoded_path:
        decoded_path = decoded_path.replace("//", "/")
    if not decoded_path.startswith("/"):
        decoded_path = "/" + decoded_path
    for forbidden in _FORBIDDEN_URL_SEGMENTS:
        if decoded_path == forbidden or decoded_path.startswith(forbidden + "/") or (forbidden + "/") in decoded_path or decoded_path.endswith(forbidden):
            raise ValidationError(
                f"Forbidden order or portfolio endpoint path {parsed.path or url_or_path!r}."
            )


class UpstoxAnalyticsCollector:
    """Deterministic, read-only Upstox Analytics collector with rate limiting and Parquet output."""

    def __init__(
        self,
        source_policy: SourcePolicy,
        *,
        token: str | None = None,
        token_path: Path | str | None = None,
        scopes: Sequence[str] = ("read_only_analytics",),
        base_url: str = "https://api.upstox.com",
        declared_delay: timedelta = timedelta(0),
        rate_limiter: RateLimiter | None = None,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        at: datetime | None = None,
    ) -> None:
        check_at = at if at is not None else clock()
        # Reject prohibited feeds, missing paper permissions, expired licences, or order scopes/paths
        # strictly BEFORE reading any token file or opening any network client.
        _validate_collector_policy(source_policy, at=check_at)
        self.scopes = _validate_scopes(scopes)
        _validate_http_target("GET", base_url)
        parsed_base = urlsplit(base_url)
        if parsed_base.scheme.lower() != "https" or not parsed_base.netloc:
            raise ValidationError("base_url must be an explicit HTTPS origin.")
        if declared_delay < timedelta(0):
            raise ValidationError("declared_delay cannot be negative.")

        self.source_policy = source_policy
        self.base_url = base_url.rstrip("/")
        self._allowed_host = parsed_base.netloc
        self.declared_delay = declared_delay
        self.rate_limiter = rate_limiter or RateLimiter()
        self._transport = transport
        self._timeout = timeout
        self._clock = clock
        self._inline_token = token
        self._token_path = Path(token_path) if token_path is not None else None
        self._cached_token: str | None = None

    def __repr__(self) -> str:
        return (
            f"UpstoxAnalyticsCollector(source_id={self.source_policy.source_id!r}, "
            f"batch_id={self.source_policy.batch_id!r}, base_url={self.base_url!r})"
        )

    def _load_token(self) -> str:
        if self._cached_token is not None:
            return self._cached_token
        raw = self._inline_token
        if raw is None and self._token_path is not None:
            try:
                raw = self._token_path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ValidationError("Unable to read Analytics Token secret file.") from exc
        if raw is None or not raw.strip():
            raise ValidationError("Read-only Analytics Token is missing or empty.")
        cleaned = raw.strip()
        if cleaned.startswith("{"):
            try:
                meta = json.loads(cleaned)
            except json.JSONDecodeError as exc:
                raise ValidationError("Malformed JSON token file.") from exc
            if isinstance(meta, dict):
                token_scopes = meta.get("scopes") or meta.get("scope")
                if isinstance(token_scopes, str):
                    _validate_scopes(token_scopes.split())
                elif isinstance(token_scopes, list):
                    _validate_scopes([str(s) for s in token_scopes])
                token_val = meta.get("access_token") or meta.get("token")
                if not isinstance(token_val, str) or not token_val.strip():
                    raise ValidationError("Token JSON missing access_token.")
                cleaned = token_val.strip()
        self._cached_token = cleaned
        return cleaned

    def request_json(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str] | None = None,
    ) -> Any:
        """Execute a strictly read-only GET request after enforcing policy, URL, and rate guards."""
        _validate_collector_policy(self.source_policy, at=self._clock())
        _validate_http_target(method, path, allowed_host=self._allowed_host)
        token = self._load_token()
        self.rate_limiter.acquire()
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        }
        try:
            with httpx.Client(
                base_url=self.base_url,
                transport=self._transport,
                trust_env=False,
                timeout=self._timeout,
                follow_redirects=False,
            ) as client:
                response = client.request("GET", path, params=params, headers=headers)
        except httpx.HTTPError as exc:
            raise ConnectionError(f"Upstream Upstox request failed ({type(exc).__name__}).") from exc

        if response.status_code != 200:
            raise ValidationError(
                f"Upstream Upstox endpoint returned HTTP {response.status_code} for {path}."
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise ValidationError(f"Upstream Upstox response for {path} is not valid JSON.") from exc
        if isinstance(payload, dict) and payload.get("status") not in (None, "success"):
            raise ValidationError(f"Upstream Upstox response reported non-success status for {path}.")
        return payload

    def fetch_instruments(
        self,
        segments: Sequence[str] = ("NSE_EQ", "BSE_EQ"),
        *,
        path: str = "/v2/market-quote/instruments",
        received_at: datetime | None = None,
    ) -> list[dict[str, Any]]:
        if not segments:
            raise ValidationError("At least one cash-equity segment is required.")
        normalized_segments = []
        for seg in segments:
            if seg not in ("NSE_EQ", "BSE_EQ"):
                raise ValidationError(f"Unsupported Upstox segment {seg!r}; only NSE_EQ and BSE_EQ are allowed.")
            normalized_segments.append(seg)

        rows: list[dict[str, Any]] = []
        for seg in normalized_segments:
            payload = self.request_json("GET", path, params={"segment": seg})
            rec_time = _to_utc(received_at or self._clock(), field_name="received_at")
            items = payload.get("data") if isinstance(payload, dict) else payload
            if not isinstance(items, list):
                raise ValidationError(f"Malformed instruments payload for {seg}.")
            for raw in items:
                rows.append(self._normalize_instrument(raw, default_segment=seg, received_at=rec_time))
        return rows

    def _normalize_instrument(
        self,
        raw: Any,
        *,
        default_segment: str,
        received_at: datetime,
    ) -> dict[str, Any]:
        if not isinstance(raw, Mapping):
            raise ValidationError("Instrument entry must be an object.")
        segment = str(raw.get("segment") or raw.get("venue") or raw.get("exchange") or default_segment)
        venue = _normalize_venue(segment)
        inst_type = str(raw.get("instrument_type") or raw.get("series") or "EQ").strip().upper()
        if inst_type in ("FUT", "CE", "PE", "OPTIDX", "OPTSTK", "FUTIDX", "FUTSTK"):
            raise ValidationError(f"Derivatives instrument type {inst_type!r} is disallowed in cash-equity ingestion.")
        isin = _validate_identifier(str(raw.get("isin") or ""), field_name="isin")
        code = _validate_identifier(str(raw.get("code") or isin), field_name="code")
        symbol = str(raw.get("trading_symbol") or raw.get("symbol") or "").strip()
        issuer = str(raw.get("issuer") or raw.get("name") or "").strip()
        industry = str(raw.get("industry") or "General").strip()
        series = str(raw.get("series") or inst_type or "EQ").strip()
        if not all((symbol, issuer, industry, series)):
            raise ValidationError(f"Instrument {code} is missing symbol, issuer, industry, or series.")
        instrument_key = str(raw.get("instrument_key") or f"{venue}_EQ|{isin}").strip()
        valid_from = _to_date(raw.get("valid_from") or "2000-01-01", field_name="valid_from")
        valid_until_raw = raw.get("valid_until")
        valid_until = _to_date(valid_until_raw, field_name="valid_until") if valid_until_raw is not None else None
        if valid_until is not None and valid_until <= valid_from:
            raise ValidationError(f"Invalid validity interval for {code} on {venue}.")
        cost_raw = raw.get("cost_inr", 25)
        if cost_raw is not None and (isinstance(cost_raw, bool) or int(cost_raw) < 0):
            raise ValidationError(f"Invalid cost_inr for {code}.")
        cost_inr = int(cost_raw) if cost_raw is not None else None
        liq_raw = raw.get("liquidity")
        if liq_raw is not None and (isinstance(liq_raw, bool) or int(liq_raw) < 0):
            raise ValidationError(f"Invalid liquidity for {code}.")
        liquidity = int(liq_raw) if liq_raw is not None else None
        pub_raw = raw.get("published_at")
        if pub_raw is not None:
            pub_time = _to_utc(pub_raw, field_name="published_at")
        else:
            pub_time = datetime.combine(valid_from, clock_time(8, 0), tzinfo=IST).astimezone(UTC)
        pub_utc, rec_utc, avail_utc = _stamp_availability(pub_time, received_at, self.declared_delay)
        return {
            "code": code,
            "isin": isin,
            "issuer": issuer,
            "industry": industry,
            "venue": venue,
            "instrument_key": instrument_key,
            "symbol": symbol,
            "series": series,
            "cost_inr": cost_inr,
            "liquidity": liquidity,
            "suspended": bool(raw.get("suspended", False)),
            "valid_from": valid_from,
            "valid_until": valid_until,
            "published_at": pub_utc,
            "received_at": rec_utc,
            "available_from": avail_utc,
        }

    def fetch_candles(
        self,
        instrument_key: str,
        *,
        code: str,
        venue: str,
        isin: str,
        start_date: date | str,
        end_date: date | str,
        interval: str = "1d",
        path_template: str = "/v2/historical-candle/{instrument_key}/{interval}/{to_date}/{from_date}",
        received_at: datetime | None = None,
        staging_dir: Path | None = None,
    ) -> list[dict[str, Any]]:
        norm_code = _validate_identifier(code, field_name="code")
        norm_isin = _validate_identifier(isin, field_name="isin")
        norm_venue = _normalize_venue(venue)
        windows = split_candle_windows(start_date, end_date, interval)
        rows: list[dict[str, Any]] = []

        for win_start, win_end in windows:
            stage_file: Path | None = None
            if staging_dir is not None:
                stage_key = sha256(
                    f"{instrument_key}|{norm_code}|{norm_venue}|{interval}|{win_start.isoformat()}|{win_end.isoformat()}".encode()
                ).hexdigest()
                stage_file = staging_dir / f"{stage_key}.json"
                if stage_file.exists():
                    cached = json.loads(stage_file.read_text(encoding="utf-8"))
                    for item in cached:
                        rows.append({
                            **item,
                            "session": date.fromisoformat(item["session"]),
                            "candle_at": _to_utc(item["candle_at"], field_name="candle_at"),
                            "published_at": _to_utc(item["published_at"], field_name="published_at"),
                            "received_at": _to_utc(item["received_at"], field_name="received_at"),
                            "available_from": _to_utc(item["available_from"], field_name="available_from"),
                        })
                    continue

            path = path_template.format(
                instrument_key=instrument_key,
                interval=interval,
                to_date=win_end.isoformat(),
                from_date=win_start.isoformat(),
            )
            payload = self.request_json("GET", path)
            rec_time = _to_utc(received_at or self._clock(), field_name="received_at")
            candles = self._extract_candles_list(payload, path=path)
            window_rows = [
                self._normalize_candle(
                    entry,
                    code=norm_code,
                    venue=norm_venue,
                    isin=norm_isin,
                    interval=interval,
                    window_start=win_start,
                    window_end=win_end,
                    received_at=rec_time,
                )
                for entry in candles
            ]
            if stage_file is not None:
                serializable = [
                    {
                        **r,
                        "session": r["session"].isoformat(),
                        "candle_at": r["candle_at"].isoformat(),
                        "published_at": r["published_at"].isoformat(),
                        "received_at": r["received_at"].isoformat(),
                        "available_from": r["available_from"].isoformat(),
                    }
                    for r in window_rows
                ]
                _atomic_write_bytes(stage_file, json.dumps(serializable, sort_keys=True).encode("utf-8"))
            rows.extend(window_rows)
        return rows

    @staticmethod
    def _extract_candles_list(payload: Any, *, path: str) -> list[Any]:
        if isinstance(payload, Mapping):
            data = payload.get("data")
            if isinstance(data, Mapping) and isinstance(data.get("candles"), list):
                return data["candles"]
            if isinstance(payload.get("candles"), list):
                return payload["candles"]
        raise ValidationError(f"Malformed candle payload structure for {path}.")

    def _normalize_candle(
        self,
        entry: Any,
        *,
        code: str,
        venue: str,
        isin: str,
        interval: str,
        window_start: date,
        window_end: date,
        received_at: datetime,
    ) -> dict[str, Any]:
        revision = 1
        corp_factor: int | None = None
        explicit_pub: Any = None
        approved = True

        if isinstance(entry, (list, tuple)):
            if len(entry) < 6:
                raise ValidationError(f"Candle array for {code} requires at least 6 elements.")
            raw_ts, raw_open, raw_high, raw_low, raw_close, raw_vol = entry[:6]
        elif isinstance(entry, Mapping):
            raw_ts = entry.get("timestamp") or entry.get("candle_at")
            raw_open = entry.get("open", entry.get("opening"))
            raw_high = entry.get("high")
            raw_low = entry.get("low")
            raw_close = entry.get("close")
            raw_vol = entry.get("volume")
            revision = int(entry.get("revision", 1))
            if revision < 1:
                raise ValidationError("Candle revision must be >= 1.")
            if entry.get("corporate_action_factor") is not None:
                corp_factor = int(entry["corporate_action_factor"])
            explicit_pub = entry.get("published_at")
            approved = bool(entry.get("approved", True))
        else:
            raise ValidationError(f"Unsupported candle item type for {code}.")

        candle_utc = _to_utc(raw_ts, field_name="candle_timestamp")
        session_ist = candle_utc.astimezone(IST).date()
        if not (window_start <= session_ist <= window_end):
            raise ValidationError(
                f"Candle session {session_ist} for {code} falls outside requested window {window_start}..{window_end}."
            )

        open_dec = _to_decimal(raw_open, field_name="opening") if raw_open is not None else None
        high_dec = _to_decimal(raw_high, field_name="high")
        low_dec = _to_decimal(raw_low, field_name="low")
        close_dec = _to_decimal(raw_close, field_name="close")
        check_prices = (open_dec, high_dec, low_dec, close_dec) if open_dec is not None else (high_dec, low_dec, close_dec)
        if min(check_prices) != low_dec or max(check_prices) != high_dec:
            raise ValidationError(f"Invalid OHLC range in upstream candle for {code} on {session_ist}.")
        if isinstance(raw_vol, bool) or not isinstance(raw_vol, int) or raw_vol < 0:
            raise ValidationError(f"Invalid volume in upstream candle for {code} on {session_ist}.")

        if explicit_pub is not None:
            pub_base = _to_utc(explicit_pub, field_name="published_at")
        else:
            duration = _INTERVAL_DURATION[interval]
            if duration is None:
                pub_base = datetime.combine(session_ist, clock_time(15, 30), tzinfo=IST).astimezone(UTC)
            else:
                pub_base = candle_utc + duration

        pub_utc, rec_utc, avail_utc = _stamp_availability(pub_base, received_at, self.declared_delay)
        return {
            "code": code,
            "venue": venue,
            "isin": isin,
            "interval": interval,
            "session": session_ist,
            "candle_at": candle_utc,
            "source": self.source_policy.source_id,
            "revision": revision,
            "opening": _decimal_str(open_dec),
            "high": _decimal_str(high_dec),
            "low": _decimal_str(low_dec),
            "close": _decimal_str(close_dec),
            "volume": raw_vol,
            "corporate_action_factor": corp_factor,
            "published_at": pub_utc,
            "received_at": rec_utc,
            "available_from": avail_utc,
            "approved": approved,
        }

    def fetch_corporate_actions(
        self,
        *,
        path: str = "/v2/corporate-actions",
        received_at: datetime | None = None,
    ) -> list[dict[str, Any]]:
        payload = self.request_json("GET", path)
        rec_time = _to_utc(received_at or self._clock(), field_name="received_at")
        items = payload.get("data") if isinstance(payload, Mapping) else payload
        if not isinstance(items, list):
            raise ValidationError("Malformed corporate-actions payload.")
        rows: list[dict[str, Any]] = []
        for raw in items:
            if not isinstance(raw, Mapping):
                raise ValidationError("Corporate action item must be an object.")
            code = _validate_identifier(str(raw.get("code") or raw.get("isin") or ""), field_name="code")
            venue = _normalize_venue(str(raw.get("venue") or raw.get("segment") or ""))
            action_id = _validate_identifier(
                str(raw.get("action_id") or raw.get("source") or ""), field_name="action_id"
            )
            revision = int(raw.get("revision", 1))
            if revision < 1:
                raise ValidationError("Corporate action revision must be >= 1.")
            effective_at = _to_utc(raw.get("effective_at"), field_name="effective_at")
            factor_raw = raw.get("factor")
            if factor_raw is not None and (isinstance(factor_raw, bool) or not isinstance(factor_raw, int)):
                raise ValidationError("Split factor must be an integer or null.")
            pub_raw = raw.get("published_at")
            if pub_raw is None:
                raise ValidationError("Corporate action requires published_at.")
            pub_utc, rec_utc, avail_utc = _stamp_availability(pub_raw, rec_time, self.declared_delay)
            rows.append({
                "code": code,
                "venue": venue,
                "source": action_id,
                "revision": revision,
                "effective_at": effective_at,
                "factor": factor_raw,
                "published_at": pub_utc,
                "received_at": rec_utc,
                "available_from": avail_utc,
                "approved": bool(raw.get("approved", True)),
            })
        return rows

    def fetch_openings(
        self,
        sessions: Sequence[date | str],
        *,
        path: str = "/v2/market-quote/openings",
        received_at: datetime | None = None,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for s in sessions:
            sess_date = _to_date(s, field_name="session")
            payload = self.request_json("GET", path, params={"session": sess_date.isoformat()})
            rec_time = _to_utc(received_at or self._clock(), field_name="received_at")
            items = payload.get("data") if isinstance(payload, Mapping) else payload
            if not isinstance(items, list):
                raise ValidationError(f"Malformed openings payload for {sess_date}.")
            for raw in items:
                if not isinstance(raw, Mapping):
                    raise ValidationError("Opening quote item must be an object.")
                code = _validate_identifier(str(raw.get("code") or raw.get("isin") or ""), field_name="code")
                venue = _normalize_venue(str(raw.get("venue") or raw.get("segment") or ""))
                row_session = _to_date(raw.get("session") or sess_date, field_name="session")
                price = _to_decimal(raw.get("price"), field_name="opening_price", positive=True)
                cap_raw = raw.get("capacity", 0)
                if isinstance(cap_raw, bool) or not isinstance(cap_raw, int) or cap_raw < 0:
                    raise ValidationError(f"Invalid opening capacity for {code}.")
                pub_raw = raw.get("published_at")
                if pub_raw is not None:
                    pub_base = _to_utc(pub_raw, field_name="published_at")
                else:
                    pub_base = datetime.combine(row_session, clock_time(9, 16), tzinfo=IST).astimezone(UTC)
                pub_utc, rec_utc, avail_utc = _stamp_availability(pub_base, rec_time, self.declared_delay)
                rows.append({
                    "session": row_session,
                    "code": code,
                    "venue": venue,
                    "price": _decimal_str(price),
                    "capacity": cap_raw,
                    "comparable": bool(raw.get("comparable", True)),
                    "published_at": pub_utc,
                    "received_at": rec_utc,
                    "available_from": avail_utc,
                })
        return rows

    def collect_batch(
        self,
        batch_dir: Path | str,
        *,
        start_date: date | str,
        end_date: date | str,
        sessions: Sequence[date | str],
        intervals: Sequence[str] = ("1d",),
        segments: Sequence[str] = ("NSE_EQ", "BSE_EQ"),
        calendar_version: str = "nse-bse-v1",
        expected_listings: int | None = None,
        include_corporate_actions: bool = True,
        opening_sessions: Sequence[date | str] = (),
        notices: Sequence[Surveillance] = (),
        releases: Sequence[Release] = (),
        received_at: datetime | None = None,
        resume: bool = True,
    ) -> dict[str, Any]:
        """Collect instruments, candles, splits, and openings and persist atomically to Parquet."""
        _validate_collector_policy(self.source_policy, at=self._clock())
        if not intervals:
            raise ValidationError("At least one candle interval is required.")
        root = Path(batch_dir)
        staging_dir = (root / ".staging") if resume else None

        instruments = self.fetch_instruments(segments, received_at=received_at)
        bars: list[dict[str, Any]] = []
        seen_inst = set()
        for inst in sorted(instruments, key=lambda r: (r["code"], r["venue"], r["instrument_key"])):
            inst_id = (inst["code"], inst["venue"], inst["instrument_key"])
            if inst_id in seen_inst:
                continue
            seen_inst.add(inst_id)
            for interval in intervals:
                bars.extend(
                    self.fetch_candles(
                        inst["instrument_key"],
                        code=inst["code"],
                        venue=inst["venue"],
                        isin=inst["isin"],
                        start_date=start_date,
                        end_date=end_date,
                        interval=interval,
                        received_at=received_at,
                        staging_dir=staging_dir,
                    )
                )

        splits = self.fetch_corporate_actions(received_at=received_at) if include_corporate_actions else []
        openings = self.fetch_openings(opening_sessions, received_at=received_at) if opening_sessions else []

        notice_rows = []
        for notice in notices:
            avail = _to_utc(notice.available_at, field_name="available_at")
            notice_rows.append({
                "code": _validate_identifier(notice.code, field_name="code"),
                "venue": _normalize_venue(notice.venue),
                "stage": notice.stage,
                "circular": str(notice.circular).strip(),
                "published_at": avail,
                "received_at": avail,
                "available_at": avail,
            })

        release_rows = []
        for rel in releases:
            v = rel.vintage
            if v.available_from is None:
                raise ValidationError("Release vintage requires available_from.")
            release_rows.append({
                "observation_date": _to_date(rel.observation_date, field_name="observation_date"),
                "source": _validate_identifier(v.source, field_name="source"),
                "revision": int(v.revision),
                "text": str(rel.text),
                "published_at": _to_utc(v.published_at, field_name="published_at"),
                "received_at": _to_utc(v.received_at, field_name="received_at"),
                "available_from": _to_utc(v.available_from, field_name="available_from"),
                "approved": bool(v.approved),
            })

        parsed_sessions = [_to_date(s, field_name="session") for s in sessions]
        manifest = _write_batch_tables(
            root,
            source_policy=self.source_policy,
            calendar_version=calendar_version,
            sessions=parsed_sessions,
            expected_listings=expected_listings,
            declared_delay_seconds=int(self.declared_delay.total_seconds()),
            tables={
                "instruments.parquet": instruments,
                "bars.parquet": bars,
                "splits.parquet": splits,
                "notices.parquet": notice_rows,
                "releases.parquet": release_rows,
                "openings.parquet": openings,
            },
        )
        if staging_dir is not None and staging_dir.exists():
            for child in staging_dir.glob("*.json"):
                child.unlink(missing_ok=True)
            try:
                staging_dir.rmdir()
            except OSError:
                pass
        return manifest


def _policy_from_manifest(manifest: Mapping[str, Any]) -> SourcePolicy:
    try:
        coverage = FamilyCoverage.model_validate(manifest["coverage"])
        expires_raw = manifest.get("expires_at")
        expires_at = _to_utc(expires_raw, field_name="expires_at") if expires_raw is not None else None
        return SourcePolicy(
            source_id=str(manifest["source_id"]),
            batch_id=str(manifest["batch_id"]),
            data_class=manifest["data_class"],
            coverage=coverage,
            permitted_uses=tuple(manifest["permitted_uses"]),
            prohibited_uses=tuple(manifest.get("prohibited_uses", ())),
            expires_at=expires_at,
            universe=str(manifest["universe"]),
            authorization_id=manifest.get("authorization_id"),
        )
    except Exception as exc:
        raise ValidationError("Invalid batch manifest metadata.") from exc


@dataclass(frozen=True)
class HistoricalMarket:
    """Read-only DuckDB/Parquet adapter implementing MarketSnapshotPort."""

    batch_dir: Path
    source_policy: SourcePolicy | None = None
    facts: tuple[Fact, ...] = ()
    benchmarks: tuple[Move, ...] = ()

    def __init__(
        self,
        batch_dir: Path | str,
        *,
        source_policy: SourcePolicy | None = None,
        facts: Sequence[Fact] = (),
        benchmarks: Sequence[Move] = (),
    ) -> None:
        object.__setattr__(self, "batch_dir", Path(batch_dir))
        object.__setattr__(self, "source_policy", source_policy)
        object.__setattr__(self, "facts", tuple(facts))
        object.__setattr__(self, "benchmarks", tuple(benchmarks))

    @property
    def source(self) -> SourcePolicy:
        if self.source_policy is not None:
            return self.source_policy
        manifest = self._load_manifest(verify_parquet_hashes=False)
        return _policy_from_manifest(manifest)

    def _load_manifest(self, *, verify_parquet_hashes: bool) -> dict[str, Any]:
        manifest_path = self.batch_dir / "manifest.json"
        if not manifest_path.exists():
            raise ValidationError(f"Missing manifest.json in {self.batch_dir}.")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValidationError("Malformed manifest.json in batch directory.") from exc
        if not isinstance(manifest, dict) or "files" not in manifest or "sessions" not in manifest:
            raise ValidationError("Incomplete manifest.json in batch directory.")
        if verify_parquet_hashes:
            files_meta = manifest["files"]
            for filename in PARQUET_FILES:
                file_path = self.batch_dir / filename
                if not file_path.exists() or filename not in files_meta:
                    raise ValidationError(f"Missing required Parquet file {filename}.")
                digest = sha256(file_path.read_bytes()).hexdigest()
                if digest != files_meta[filename].get("sha256"):
                    raise ValidationError(f"Parquet checksum verification failed for {filename}.")
        return manifest

    def read(self, session: str) -> MarketBatch:
        session_date = _to_date(session, field_name="session")
        cutoff = session_cutoff_ist(session_date.isoformat(), "09:00")
        cutoff_utc = cutoff.astimezone(UTC)

        manifest = self._load_manifest(verify_parquet_hashes=True)
        policy = self.source
        if manifest.get("batch_id") != policy.batch_id or manifest.get("source_id") != policy.source_id:
            raise ValidationError("Batch manifest does not match configured SourcePolicy.")

        sessions = tuple(_to_date(d, field_name="session") for d in manifest["sessions"])
        if session_date not in sessions:
            raise ValidationError(f"Decision date {session} is not in the declared batch calendar.")
        idx = sessions.index(session_date)
        if idx == 0 or idx >= len(sessions) - 1:
            raise ValidationError(
                f"Session {session} requires both a previous and next session in the batch calendar."
            )
        previous_session = sessions[idx - 1]
        next_session = sessions[idx + 1]

        inst_path = str(self.batch_dir / "instruments.parquet")
        bars_path = str(self.batch_dir / "bars.parquet")
        splits_path = str(self.batch_dir / "splits.parquet")
        notices_path = str(self.batch_dir / "notices.parquet")
        releases_path = str(self.batch_dir / "releases.parquet")

        con = duckdb.connect(":memory:")
        try:
            inst_rows = con.execute(
                """
                SELECT code, isin, issuer, industry, venue, symbol, series, cost_inr,
                       liquidity, suspended, valid_from, valid_until,
                       published_at, received_at, available_from
                FROM read_parquet(?)
                WHERE published_at < ? AND received_at < ? AND available_from < ?
                ORDER BY code, venue, valid_from, symbol, series
                """,
                [inst_path, cutoff_utc, cutoff_utc, cutoff_utc],
            ).fetchall()

            bar_rows = con.execute(
                """
                SELECT code, venue, session, source, revision, opening, high, low, close,
                       volume, published_at, received_at, available_from, approved
                FROM read_parquet(?)
                WHERE interval = '1d'
                  AND session < ?
                  AND published_at < ?
                  AND received_at < ?
                  AND available_from < ?
                ORDER BY code, venue, session, revision
                """,
                [bars_path, session_date, cutoff_utc, cutoff_utc, cutoff_utc],
            ).fetchall()

            split_rows = con.execute(
                """
                SELECT code, venue, source, revision, effective_at, factor,
                       published_at, received_at, available_from, approved
                FROM read_parquet(?)
                WHERE effective_at < ?
                  AND published_at < ?
                  AND received_at < ?
                  AND available_from < ?
                ORDER BY code, venue, source, revision
                """,
                [splits_path, cutoff_utc, cutoff_utc, cutoff_utc, cutoff_utc],
            ).fetchall()

            notice_rows = con.execute(
                """
                SELECT code, venue, stage, circular, available_at
                FROM read_parquet(?)
                WHERE published_at < ?
                  AND received_at < ?
                  AND available_at < ?
                ORDER BY code, venue, available_at, circular
                """,
                [notices_path, cutoff_utc, cutoff_utc, cutoff_utc],
            ).fetchall()

            release_rows = con.execute(
                """
                SELECT observation_date, source, revision, text,
                       published_at, received_at, available_from, approved
                FROM read_parquet(?)
                WHERE published_at < ?
                  AND received_at < ?
                  AND available_from < ?
                ORDER BY source, observation_date, revision
                """,
                [releases_path, cutoff_utc, cutoff_utc, cutoff_utc],
            ).fetchall()
        finally:
            con.close()

        bars_by_listing: dict[tuple[str, str], list[Bar]] = defaultdict(list)
        latest_bar_by_listing: dict[tuple[str, str], Bar] = {}
        for (
            code, venue, bar_session, src, rev, opening, high, low, close,
            vol, pub, rec, avail, approved,
        ) in bar_rows:
            vintage = Vintage(
                source=src,
                revision=int(rev),
                published_at=pub.astimezone(UTC),
                received_at=rec.astimezone(UTC),
                available_from=avail.astimezone(UTC),
                approved=bool(approved),
            )
            bar = Bar(
                session=bar_session,
                vintage=vintage,
                opening=Decimal(opening) if opening is not None else None,
                high=Decimal(high),
                low=Decimal(low),
                close=Decimal(close),
                volume=int(vol),
            )
            bars_by_listing[(code, venue)].append(bar)
            prior_latest = latest_bar_by_listing.get((code, venue))
            if prior_latest is None or (bar.session, bar.vintage.revision) >= (
                prior_latest.session, prior_latest.vintage.revision
            ):
                latest_bar_by_listing[(code, venue)] = bar

        splits_by_listing: dict[tuple[str, str], list[Split]] = defaultdict(list)
        for code, venue, src, rev, eff, factor, pub, rec, avail, approved in split_rows:
            vintage = Vintage(
                source=src,
                revision=int(rev),
                published_at=pub.astimezone(UTC),
                received_at=rec.astimezone(UTC),
                available_from=avail.astimezone(UTC),
                approved=bool(approved),
            )
            splits_by_listing[(code, venue)].append(
                Split(
                    vintage=vintage,
                    effective_at=eff.astimezone(UTC),
                    factor=int(factor) if factor is not None else None,
                )
            )

        listing_periods: list[ListingPeriod] = []
        active_start_by_listing: dict[tuple[str, str], date] = {}
        for (
            code, _isin, issuer, industry, venue, symbol, series, cost_inr,
            liquidity, suspended, valid_from, valid_until,
            _pub, _rec, avail,
        ) in inst_rows:
            latest_bar = latest_bar_by_listing.get((code, venue))
            inst_avail = avail.astimezone(UTC)
            observed_at = inst_avail
            if latest_bar is not None and latest_bar.vintage.available_from is not None:
                observed_at = max(observed_at, latest_bar.vintage.available_from)
            resolved_liquidity = (
                int(liquidity)
                if liquidity is not None
                else (latest_bar.volume if latest_bar is not None else 0)
            )
            sec = Security(
                code=code,
                issuer=issuer,
                industry=industry,
                cost_inr=int(cost_inr) if cost_inr is not None else None,
            )
            listing = Listing(
                security=sec,
                venue=venue,
                liquidity=resolved_liquidity,
                observed_at=observed_at,
                suspended=bool(suspended),
            )
            listing_periods.append(
                ListingPeriod(
                    listing=listing,
                    symbol=symbol,
                    series=series,
                    valid_from=valid_from,
                    valid_until=valid_until,
                )
            )
            if valid_from <= session_date and (valid_until is None or session_date < valid_until):
                first_expected = next((d for d in sessions if d >= valid_from), sessions[0])
                active_start_by_listing[(code, venue)] = first_expected

        notices = tuple(
            Surveillance(
                code=code,
                venue=venue,
                stage=stage,
                circular=circular,
                available_at=avail.astimezone(UTC),
            )
            for code, venue, stage, circular, avail in notice_rows
        )

        releases = tuple(
            Release(
                observation_date=obs_date,
                vintage=Vintage(
                    source=src,
                    revision=int(rev),
                    published_at=pub.astimezone(UTC),
                    received_at=rec.astimezone(UTC),
                    available_from=avail.astimezone(UTC),
                    approved=bool(approved),
                ),
                text=text,
            )
            for obs_date, src, rev, text, pub, rec, avail, approved in release_rows
        )

        series_list: list[BarSeries] = []
        all_listing_keys = sorted(set(active_start_by_listing) | set(bars_by_listing))
        for code, venue in all_listing_keys:
            if venue not in ("NSE", "BSE"):
                continue
            listing_bars = tuple(bars_by_listing.get((code, venue), ()))
            listing_splits = tuple(splits_by_listing.get((code, venue), ()))
            default_start = active_start_by_listing.get((code, venue), sessions[0])
            if listing_bars:
                min_bar = min(b.session for b in listing_bars)
                start_session = max(sessions[0], min(default_start, min_bar))
            else:
                start_session = max(sessions[0], default_start)
            if start_session <= previous_session:
                series_list.append(
                    BarSeries(
                        code=code,
                        venue=venue,
                        start=start_session,
                        end=previous_session,
                        bars=listing_bars,
                        splits=listing_splits,
                    )
                )

        eligible_facts = tuple(f for f in self.facts if f.eligible(cutoff))
        eligible_benchmarks = tuple(
            m for m in self.benchmarks if m.end_session < session_date and m.known_at < cutoff
        )
        universe = Universe(
            calendar_version=str(manifest["calendar_version"]),
            sessions=sessions,
            listings=tuple(listing_periods),
            notices=notices,
            expected_listings=manifest.get("expected_listings"),
        )
        day_listings = tuple(
            lp.listing
            for lp in listing_periods
            if lp.valid_from <= session_date and (lp.valid_until is None or session_date < lp.valid_until)
        )
        day = MarketDay(
            session=session_date,
            previous_session=previous_session,
            next_session=next_session,
            listings=day_listings,
            facts=eligible_facts,
            history=eligible_benchmarks,
        )
        return MarketBatch(
            day=day,
            universe=universe,
            bars=tuple(series_list),
            releases=releases,
        )

    def opening_quotes(
        self,
        session: date | str,
        *,
        as_of: datetime | None = None,
    ) -> dict[tuple[str, str], Opening]:
        """Read session opening observations for (code, venue) via DuckDB."""
        target_session = _to_date(session, field_name="session")
        self._load_manifest(verify_parquet_hashes=True)
        openings_path = str(self.batch_dir / "openings.parquet")
        as_of_utc = _to_utc(as_of, field_name="as_of") if as_of is not None else None

        con = duckdb.connect(":memory:")
        try:
            if as_of_utc is not None:
                rows = con.execute(
                    """
                    SELECT code, venue, price, capacity, comparable, available_from
                    FROM read_parquet(?)
                    WHERE session = ? AND available_from <= ?
                    ORDER BY code, venue
                    """,
                    [openings_path, target_session, as_of_utc],
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT code, venue, price, capacity, comparable, available_from
                    FROM read_parquet(?)
                    WHERE session = ?
                    ORDER BY code, venue
                    """,
                    [openings_path, target_session],
                ).fetchall()
        finally:
            con.close()

        return {
            (code, venue): Opening(
                known_at=avail.astimezone(IST),
                price=Decimal(price),
                capacity=int(capacity),
                comparable=bool(comparable),
            )
            for code, venue, price, capacity, comparable, avail in rows
        }

    def all_opening_quotes(
        self,
        *,
        as_of: datetime | None = None,
    ) -> dict[tuple[date, str, str], Opening]:
        """Return (session, code, venue) opening quotes compatible with review_decision()."""
        self._load_manifest(verify_parquet_hashes=True)
        openings_path = str(self.batch_dir / "openings.parquet")
        as_of_utc = _to_utc(as_of, field_name="as_of") if as_of is not None else None

        con = duckdb.connect(":memory:")
        try:
            if as_of_utc is not None:
                rows = con.execute(
                    """
                    SELECT session, code, venue, price, capacity, comparable, available_from
                    FROM read_parquet(?)
                    WHERE available_from <= ?
                    ORDER BY session, code, venue
                    """,
                    [openings_path, as_of_utc],
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT session, code, venue, price, capacity, comparable, available_from
                    FROM read_parquet(?)
                    ORDER BY session, code, venue
                    """,
                    [openings_path],
                ).fetchall()
        finally:
            con.close()

        return {
            (sess, code, venue): Opening(
                known_at=avail.astimezone(IST),
                price=Decimal(price),
                capacity=int(capacity),
                comparable=bool(comparable),
            )
            for sess, code, venue, price, capacity, comparable, avail in rows
        }
