"""Deterministic NSE/BSE disclosure, participant-flow, and macro collectors + research_v1 writer."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import contextlib
import csv
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import re
from typing import Any, Literal
import xml.etree.ElementTree as ET

import httpx
import psycopg

from .historical_market import merge_batch_notices, merge_batch_releases
from .market import market_json
from .market_observations import Release, Vintage
from .market_snapshot import SourcePolicy, Surveillance
from .research_pool import Database, transaction
from .simulator import IdempotencyConflictError, ValidationError
from .specialists import PurchaseDisclosure

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MISSING_MACRO_TOKENS = frozenset({"", "ND", ".", "NA", "N/A", "NULL", "NONE", "--"})

_APPROVED_MACRO_PROVIDERS = frozenset({
    "RBI_DBIE",
    "FBIL",
    "FED_BOARD",
    "US_EIA",
    "FRED",
})

_DOMESTIC_MACRO_PROVIDERS = frozenset({"RBI_DBIE", "FBIL"})


def _to_utc(value: datetime | str, *, field_name: str) -> datetime:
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
        raise ValidationError(f"{field_name} must include an explicit timezone.")
    return parsed.astimezone(UTC)


def _to_date(value: date | str, *, field_name: str) -> date:
    if isinstance(value, datetime):
        raise ValidationError(f"{field_name} must be a calendar date, not datetime.")
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip())
        except ValueError as exc:
            raise ValidationError(f"Invalid ISO date for {field_name}: {value!r}.") from exc
    raise ValidationError(f"Expected date or ISO string for {field_name}.")


def _validate_identifier(value: str, *, field_name: str) -> str:
    cleaned = str(value).strip()
    if not _IDENTIFIER_RE.match(cleaned):
        raise ValidationError(f"Invalid identifier for {field_name}: {cleaned!r}.")
    return cleaned


def _slug_identifier(value: str, *, field_name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._:-]+", "-", str(value).strip()).strip("._:-")
    if not cleaned:
        raise ValidationError(f"Cannot derive valid identifier for {field_name} from {value!r}.")
    return _validate_identifier(cleaned[:128], field_name=field_name)


def _validate_digest(value: str, *, field_name: str = "sha256") -> str:
    cleaned = str(value).strip().lower()
    if not _DIGEST_RE.match(cleaned):
        raise ValidationError(f"Invalid SHA-256 hex digest for {field_name}.")
    return cleaned


def _to_decimal(value: object, *, field_name: str) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValidationError(f"Missing or boolean numeric field {field_name}.")
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"Invalid numeric value for {field_name}.") from exc
    if not dec.is_finite():
        raise ValidationError(f"Non-finite numeric value for {field_name}.")
    return dec


def _parse_nullable_macro_decimal(value: object, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValidationError(f"Boolean is not a valid macro value for {field_name}.")
    if isinstance(value, str):
        token = value.strip()
        if token.upper() in _MISSING_MACRO_TOKENS:
            return None
        return _to_decimal(token, field_name=field_name)
    if isinstance(value, float) and math.isnan(value):
        return None
    return _to_decimal(value, field_name=field_name)


def _format_decimal(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _stamp_times(
    published_at: datetime | str,
    received_at: datetime | str,
    *,
    declared_delay: timedelta = timedelta(0),
) -> tuple[datetime, datetime, datetime]:
    if declared_delay < timedelta(0):
        raise ValidationError("declared_delay cannot be negative.")
    pub_utc = _to_utc(published_at, field_name="published_at")
    rec_utc = _to_utc(received_at, field_name="received_at")
    avail_utc = max(pub_utc + declared_delay, rec_utc)
    return pub_utc, rec_utc, avail_utc


def _validate_source_policy(
    source_policy: SourcePolicy,
    *,
    at: datetime,
    requested_uses: Sequence[str] = ("paper",),
) -> None:
    if at.tzinfo is None or at.utcoffset() is None:
        raise ValidationError("Permission checks require an aware timestamp.")
    if not requested_uses:
        raise ValidationError("At least one requested data use must be specified.")
    reasons: list[str] = []
    if "virtual_trading_prohibited" in source_policy.prohibited_uses:
        reasons.append("Prohibited use: virtual_trading_prohibited")
    for use in requested_uses:
        if use in source_policy.prohibited_uses:
            reasons.append(f"Prohibited use: {use}")
        if use not in source_policy.permitted_uses:
            reasons.append(f"Missing permission: {use}")
    if set(source_policy.permitted_uses) & set(source_policy.prohibited_uses):
        reasons.append("Conflicting permitted_uses and prohibited_uses")
    if source_policy.expires_at is not None:
        if (
            source_policy.expires_at.tzinfo is None
            or source_policy.expires_at.utcoffset() is None
            or source_policy.expires_at <= at
        ):
            reasons.append("Permission expired or expiry unknown")
    if source_policy.data_class != "historical":
        reasons.append("Indian ingestion collectors require data_class='historical'")
    if not (source_policy.authorization_id or "").strip():
        reasons.append("Missing historical authorization_id")
    if reasons:
        raise ValidationError("; ".join(reasons))


def _canonical_sha256(raw_bytes: bytes | str | None, fallback_payload: Mapping[str, Any]) -> str:
    if isinstance(raw_bytes, bytes):
        return sha256(raw_bytes).hexdigest()
    if isinstance(raw_bytes, str):
        return sha256(raw_bytes.encode("utf-8")).hexdigest()
    stable = {k: v for k, v in fallback_payload.items() if k != "received_at"}
    return sha256(market_json(stable).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DocumentChunk:
    passage_id: str
    heading: str
    passage: str
    chunk_index: int
    passage_sha256: str


@dataclass(frozen=True)
class IngestedDocument:
    batch_id: str
    scope: Literal["shared_fixture", "experiment", "book"]
    experiment_id: str | None
    book_id: str | None
    data_class: Literal["historical"]
    authorization_id: str
    evidence_id: str
    revision_id: str
    supersedes_revision_id: str | None
    evidence_type: Literal["note"]
    issuer_id: str
    trading_horizon: str
    scope_level: Literal["issuer", "sector", "market", "global"]
    granularity: str
    source_path: str
    title: str
    document_sha256: str
    publication_status: Literal["draft", "approved"]
    access_roles: tuple[str, ...]
    observation_date: date | None
    published_at: datetime
    received_at: datetime
    available_from: datetime
    chunks: tuple[DocumentChunk, ...]


@dataclass(frozen=True)
class SurveillanceIngestResult:
    notices: tuple[Surveillance, ...]
    documents: tuple[IngestedDocument, ...]


@dataclass(frozen=True)
class MacroObservation:
    series_id: str
    provider: str
    scope_level: Literal["market", "global"]
    observation_date: date
    value: Decimal | None
    unit: str
    revision: int
    supersedes_revision_id: str | None
    published_at: datetime | None
    received_at: datetime
    available_from: datetime | None


@dataclass(frozen=True)
class MacroIngestResult:
    observations: tuple[MacroObservation, ...]
    releases: tuple[Release, ...]
    documents: tuple[IngestedDocument, ...]


@dataclass(frozen=True)
class EmbeddingBatchSpec:
    vector_version: str
    dimensions: int
    provider_mode: Literal["local_approved", "external_model"]
    model_id: str
    embed_fn: Callable[[Sequence[str]], Sequence[Sequence[float]]]


@dataclass(frozen=True)
class EvidenceWriteReceipt:
    authorization_id: str
    inserted_documents: int
    skipped_documents: int
    inserted_passages: int
    skipped_passages: int
    inserted_embeddings: int


def _split_long_block(block: str, max_chars: int) -> list[str]:
    if len(block) <= max_chars:
        return [block]
    lines = block.split("\n")
    pieces: list[str] = []
    current_lines: list[str] = []
    current_len = 0

    def flush_lines() -> None:
        nonlocal current_lines, current_len
        if current_lines:
            pieces.append("\n".join(current_lines))
            current_lines = []
            current_len = 0

    for line in lines:
        if len(line) > max_chars:
            flush_lines()
            sentences = re.split(r"(?<=[.!?])\s+", line)
            buf = ""
            for sent in sentences:
                if not sent:
                    continue
                candidate = f"{buf} {sent}".strip() if buf else sent
                if len(candidate) <= max_chars:
                    buf = candidate
                else:
                    if buf:
                        pieces.append(buf)
                        buf = ""
                    if len(sent) <= max_chars:
                        buf = sent
                    else:
                        words = sent.split(" ")
                        wbuf = ""
                        for word in words:
                            wcand = f"{wbuf} {word}".strip() if wbuf else word
                            if len(wcand) <= max_chars:
                                wbuf = wcand
                            else:
                                if wbuf:
                                    pieces.append(wbuf)
                                while len(word) > max_chars:
                                    pieces.append(word[:max_chars])
                                    word = word[max_chars:]
                                wbuf = word
                        buf = wbuf
            if buf:
                pieces.append(buf)
        else:
            added = len(line) if not current_lines else len(line) + 1
            if current_lines and current_len + added > max_chars:
                flush_lines()
            current_lines.append(line)
            current_len += len(line) if len(current_lines) == 1 else len(line) + 1
    flush_lines()
    return [p for p in pieces if p.strip()]


def chunk_document(
    text: str,
    *,
    default_heading: str = "Disclosure",
    max_chars: int = 1200,
) -> tuple[DocumentChunk, ...]:
    """Deterministically chunk a document into section- and paragraph-preserving passages."""
    if not isinstance(text, str) or not text.strip():
        raise ValidationError("Document text cannot be empty.")
    heading_fallback = str(default_heading).strip() or "Disclosure"
    if max_chars < 64:
        raise ValidationError("max_chars must be at least 64.")

    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    sections: list[tuple[str, list[str]]] = []
    current_heading = heading_fallback
    current_lines: list[str] = []

    for line in normalized.split("\n"):
        match = _HEADING_RE.match(line)
        if match:
            if current_lines:
                body = "\n".join(current_lines).strip()
                if body:
                    sections.append((current_heading, [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]))
                current_lines = []
            current_heading = match.group(2).strip() or heading_fallback
        else:
            current_lines.append(line)

    if current_lines:
        body = "\n".join(current_lines).strip()
        if body:
            sections.append((current_heading, [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]))

    if not sections:
        raise ValidationError("Document contains headings only and no body text.")

    chunks: list[DocumentChunk] = []
    index = 1
    for sec_heading, paragraphs in sections:
        packed = ""
        for para in paragraphs:
            for piece in _split_long_block(para, max_chars):
                candidate = f"{packed}\n\n{piece}" if packed else piece
                if packed and len(candidate) > max_chars:
                    passage_id = f"p-{index:04d}"
                    chunks.append(
                        DocumentChunk(
                            passage_id=passage_id,
                            heading=sec_heading,
                            passage=packed,
                            chunk_index=index,
                            passage_sha256=sha256(packed.encode("utf-8")).hexdigest(),
                        )
                    )
                    index += 1
                    packed = piece
                else:
                    packed = candidate
        if packed:
            passage_id = f"p-{index:04d}"
            chunks.append(
                DocumentChunk(
                    passage_id=passage_id,
                    heading=sec_heading,
                    passage=packed,
                    chunk_index=index,
                    passage_sha256=sha256(packed.encode("utf-8")).hexdigest(),
                )
            )
            index += 1
    return tuple(chunks)


def _validate_scope_args(
    scope: Literal["shared_fixture", "experiment", "book"],
    experiment_id: str | None,
    book_id: str | None,
) -> tuple[str | None, str | None]:
    if scope == "shared_fixture":
        if experiment_id is not None or book_id is not None:
            raise ValidationError("shared_fixture scope must omit experiment_id and book_id.")
        return None, None
    if scope == "experiment":
        if experiment_id is None or book_id is not None:
            raise ValidationError("experiment scope requires experiment_id and no book_id.")
        return _validate_identifier(experiment_id, field_name="experiment_id"), None
    if scope == "book":
        if experiment_id is None or book_id is None:
            raise ValidationError("book scope requires both experiment_id and book_id.")
        return (
            _validate_identifier(experiment_id, field_name="experiment_id"),
            _validate_identifier(book_id, field_name="book_id"),
        )
    raise ValidationError(f"Unsupported evidence scope: {scope!r}.")


def _build_document(
    *,
    source_policy: SourcePolicy,
    scope: Literal["shared_fixture", "experiment", "book"],
    experiment_id: str | None,
    book_id: str | None,
    evidence_id: str,
    revision_id: str,
    supersedes_revision_id: str | None,
    issuer_id: str,
    trading_horizon: str,
    scope_level: Literal["issuer", "sector", "market", "global"],
    granularity: str,
    source_path: str,
    title: str,
    document_sha256: str,
    published_at: datetime | str,
    received_at: datetime | str,
    declared_delay: timedelta,
    chunks: Sequence[DocumentChunk],
    observation_date: date | None = None,
    publication_status: Literal["draft", "approved"] = "approved",
    access_roles: Sequence[str] = ("paper_analyst",),
) -> IngestedDocument:
    exp_id, bk_id = _validate_scope_args(scope, experiment_id, book_id)
    auth_id = _validate_identifier(source_policy.authorization_id or "", field_name="authorization_id")
    ev_id = _validate_identifier(evidence_id, field_name="evidence_id")
    rev_id = _validate_identifier(revision_id, field_name="revision_id")
    sup_id = (
        _validate_identifier(supersedes_revision_id, field_name="supersedes_revision_id")
        if supersedes_revision_id is not None else None
    )
    if sup_id == rev_id:
        raise ValidationError("supersedes_revision_id cannot reference itself.")
    iss_id = _validate_identifier(issuer_id, field_name="issuer_id")
    horizon = _validate_identifier(trading_horizon, field_name="trading_horizon")
    gran = _validate_identifier(granularity, field_name="granularity")
    if gran == "exchange_aggregate" and (iss_id != "GLOBAL" or scope_level != "market"):
        raise ValidationError("exchange_aggregate documents must have issuer_id='GLOBAL' and scope_level='market'.")
    if scope_level in ("market", "global") and iss_id != "GLOBAL":
        raise ValidationError(f"{scope_level} scope documents must have issuer_id='GLOBAL'.")
    if scope_level == "issuer" and iss_id == "GLOBAL":
        raise ValidationError("issuer scope documents require a specific issuer_id, not 'GLOBAL'.")
    src_path = str(source_path).strip()
    doc_title = str(title).strip()
    if not src_path or not doc_title:
        raise ValidationError("Document requires non-empty source_path and title.")
    digest = _validate_digest(document_sha256, field_name="document_sha256")
    pub_utc, rec_utc, avail_utc = _stamp_times(published_at, received_at, declared_delay=declared_delay)
    if not chunks:
        raise ValidationError("IngestedDocument requires at least one chunk.")
    seen_pids: set[str] = set()
    validated_chunks: list[DocumentChunk] = []
    for chunk in chunks:
        pid = _validate_identifier(chunk.passage_id, field_name="passage_id")
        if pid in seen_pids:
            raise ValidationError(f"Duplicate passage_id {pid} in document {rev_id}.")
        seen_pids.add(pid)
        if not chunk.heading.strip() or not chunk.passage.strip():
            raise ValidationError(f"Empty heading or passage in {rev_id}/{pid}.")
        validated_chunks.append(chunk)
    roles = tuple(str(r).strip() for r in access_roles if str(r).strip())
    if not roles:
        raise ValidationError("At least one access role is required.")
    return IngestedDocument(
        batch_id=_validate_identifier(source_policy.batch_id, field_name="batch_id"),
        scope=scope,
        experiment_id=exp_id,
        book_id=bk_id,
        data_class="historical",
        authorization_id=auth_id,
        evidence_id=ev_id,
        revision_id=rev_id,
        supersedes_revision_id=sup_id,
        evidence_type="note",
        issuer_id=iss_id,
        trading_horizon=horizon,
        scope_level=scope_level,
        granularity=gran,
        source_path=src_path,
        title=doc_title,
        document_sha256=digest,
        publication_status=publication_status,
        access_roles=roles,
        observation_date=observation_date,
        published_at=pub_utc,
        received_at=rec_utc,
        available_from=avail_utc,
        chunks=tuple(validated_chunks),
    )


def _safe_parse_xbrl_xml(xml_content: str | bytes) -> dict[str, str]:
    text = xml_content.decode("utf-8") if isinstance(xml_content, bytes) else str(xml_content)
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValidationError("DTD and XML entity declarations are forbidden in XBRL inputs.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValidationError("Malformed or truncated XBRL XML document.") from exc

    extracted: dict[str, str] = {}
    for elem in root.iter():
        local_name = elem.tag.split("}", 1)[-1] if "}" in elem.tag else elem.tag
        if list(elem):
            continue
        val = (elem.text or "").strip()
        if not val:
            continue
        unit_ref = elem.attrib.get("unitRef", "").strip()
        context_ref = elem.attrib.get("contextRef", "").strip()
        key = local_name if not context_ref else f"{local_name}[{context_ref}]"
        extracted[key] = f"{val} ({unit_ref})" if unit_ref else val
    if not extracted:
        raise ValidationError("XBRL XML contained no extractable fact elements.")
    return extracted


class ExchangeDisclosureCollector:
    """Deterministic NSE/BSE corporate, XBRL, shareholding/pledge, deal, and ASM/GSM collector."""

    def __init__(
        self,
        source_policy: SourcePolicy,
        *,
        declared_delay: timedelta = timedelta(0),
        scope: Literal["shared_fixture", "experiment", "book"] = "shared_fixture",
        experiment_id: str | None = None,
        book_id: str | None = None,
        trading_horizon: str = "next_session",
        max_chunk_chars: int = 1200,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        at: datetime | None = None,
    ) -> None:
        check_at = at if at is not None else clock()
        _validate_source_policy(source_policy, at=check_at, requested_uses=("paper",))
        if source_policy.coverage.company == "missing":
            raise ValidationError("Missing required coverage: company")
        _validate_scope_args(scope, experiment_id, book_id)
        self.source_policy = source_policy
        self.declared_delay = declared_delay
        self.scope = scope
        self.experiment_id = experiment_id
        self.book_id = book_id
        self.trading_horizon = _validate_identifier(trading_horizon, field_name="trading_horizon")
        self.max_chunk_chars = max_chunk_chars
        self._clock = clock

    def collect_corporate_announcements(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        received_at: datetime | None = None,
    ) -> tuple[IngestedDocument, ...]:
        _validate_source_policy(self.source_policy, at=self._clock(), requested_uses=("paper",))
        docs: list[IngestedDocument] = []
        for idx, raw in enumerate(records, start=1):
            if not isinstance(raw, Mapping):
                raise ValidationError(f"Corporate announcement #{idx} must be an object.")
            venue = str(raw.get("venue") or raw.get("exchange") or "").strip().upper()
            if venue not in ("NSE", "BSE"):
                raise ValidationError(f"Corporate announcement #{idx} requires venue NSE or BSE.")
            issuer_id = _validate_identifier(
                str(raw.get("issuer_id") or raw.get("code") or raw.get("isin") or ""),
                field_name="issuer_id",
            )
            evidence_id = _validate_identifier(
                str(raw.get("evidence_id") or raw.get("announcement_id") or ""),
                field_name="evidence_id",
            )
            revision_id = _validate_identifier(
                str(raw.get("revision_id") or f"{evidence_id}-r{int(raw.get('revision', 1))}"),
                field_name="revision_id",
            )
            title = str(raw.get("title") or raw.get("subject") or "").strip()
            body = str(raw.get("body") or raw.get("text") or "").strip()
            if not title or not body:
                raise ValidationError(f"Corporate announcement {revision_id} requires title and body.")
            category = str(raw.get("category") or "Corporate Announcement").strip()
            formatted = f"# {title}\n\nExchange: {venue} | Category: {category} | Issuer: {issuer_id}\n\n{body}"
            chunks = chunk_document(formatted, default_heading=title, max_chars=self.max_chunk_chars)
            rec_time = received_at or raw.get("received_at") or self._clock()
            obs_date = (
                _to_date(raw["observation_date"], field_name="observation_date")
                if raw.get("observation_date") is not None else None
            )
            sha = (
                _validate_digest(raw["document_sha256"])
                if raw.get("document_sha256") is not None
                else _canonical_sha256(raw.get("raw_bytes"), raw)
            )
            docs.append(
                _build_document(
                    source_policy=self.source_policy,
                    scope=self.scope,
                    experiment_id=self.experiment_id,
                    book_id=self.book_id,
                    evidence_id=evidence_id,
                    revision_id=revision_id,
                    supersedes_revision_id=raw.get("supersedes_revision_id"),
                    issuer_id=issuer_id,
                    trading_horizon=self.trading_horizon,
                    scope_level="issuer",
                    granularity=str(raw.get("granularity") or "corporate_announcement"),
                    source_path=str(raw.get("source_path") or f"{venue.lower()}/announcements/{revision_id}.txt"),
                    title=title,
                    document_sha256=sha,
                    published_at=raw.get("published_at"),
                    received_at=rec_time,
                    declared_delay=self.declared_delay,
                    chunks=chunks,
                    observation_date=obs_date,
                )
            )
        return tuple(docs)

    def collect_xbrl_financials(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        received_at: datetime | None = None,
    ) -> tuple[IngestedDocument, ...]:
        _validate_source_policy(self.source_policy, at=self._clock(), requested_uses=("paper",))
        docs: list[IngestedDocument] = []
        for idx, raw in enumerate(records, start=1):
            if not isinstance(raw, Mapping):
                raise ValidationError(f"XBRL filing #{idx} must be an object.")
            venue = str(raw.get("venue") or raw.get("exchange") or "").strip().upper()
            if venue not in ("NSE", "BSE"):
                raise ValidationError(f"XBRL filing #{idx} requires venue NSE or BSE.")
            issuer_id = _validate_identifier(
                str(raw.get("issuer_id") or raw.get("code") or raw.get("isin") or ""),
                field_name="issuer_id",
            )
            evidence_id = _validate_identifier(
                str(raw.get("evidence_id") or raw.get("filing_id") or ""),
                field_name="evidence_id",
            )
            revision_id = _validate_identifier(
                str(raw.get("revision_id") or f"{evidence_id}-r{int(raw.get('revision', 1))}"),
                field_name="revision_id",
            )
            period_end = _to_date(raw.get("period_end"), field_name="period_end")
            period_start = (
                _to_date(raw["period_start"], field_name="period_start")
                if raw.get("period_start") is not None else None
            )
            if period_start is not None and period_start > period_end:
                raise ValidationError(f"XBRL period_start follows period_end for {revision_id}.")
            audited = "Audited" if bool(raw.get("audited", False)) else "Unaudited"
            unit = str(raw.get("unit") or "INR Crore").strip()

            xml_payload = raw.get("xbrl_xml")
            facts_map: dict[str, str] = {}
            if xml_payload is not None:
                facts_map.update(_safe_parse_xbrl_xml(xml_payload))
            raw_facts = raw.get("facts")
            if isinstance(raw_facts, Mapping):
                for key, val in raw_facts.items():
                    dec = _to_decimal(val, field_name=f"facts.{key}")
                    facts_map[str(key)] = f"{_format_decimal(dec)} {unit}"
            if not facts_map:
                raise ValidationError(f"XBRL filing {revision_id} requires xbrl_xml or structured facts.")

            title = str(raw.get("title") or f"{issuer_id} Financial Results ({period_end.isoformat()})").strip()
            period_label = (
                f"{period_start.isoformat()} to {period_end.isoformat()}"
                if period_start is not None else period_end.isoformat()
            )
            lines = [
                f"# {title}",
                "",
                f"Exchange: {venue} | Issuer: {issuer_id} | Period: {period_label} | Basis: {audited}",
                "",
                "## XBRL Financial Facts",
                "",
                "| Metric | Reported Value |",
                "| --- | --- |",
            ]
            for metric_key in sorted(facts_map):
                lines.append(f"| {metric_key} | {facts_map[metric_key]} |")
            if raw.get("notes"):
                lines.extend(["", "## Notes", "", str(raw["notes"]).strip()])

            text = "\n".join(lines)
            chunks = chunk_document(text, default_heading=title, max_chars=self.max_chunk_chars)
            rec_time = received_at or raw.get("received_at") or self._clock()
            raw_source = xml_payload if xml_payload is not None else raw.get("raw_bytes")
            sha = (
                _validate_digest(raw["document_sha256"])
                if raw.get("document_sha256") is not None
                else _canonical_sha256(raw_source, raw)
            )
            docs.append(
                _build_document(
                    source_policy=self.source_policy,
                    scope=self.scope,
                    experiment_id=self.experiment_id,
                    book_id=self.book_id,
                    evidence_id=evidence_id,
                    revision_id=revision_id,
                    supersedes_revision_id=raw.get("supersedes_revision_id"),
                    issuer_id=issuer_id,
                    trading_horizon=self.trading_horizon,
                    scope_level="issuer",
                    granularity="xbrl_financial",
                    source_path=str(raw.get("source_path") or f"{venue.lower()}/xbrl/{revision_id}.xml"),
                    title=title,
                    document_sha256=sha,
                    published_at=raw.get("published_at"),
                    received_at=rec_time,
                    declared_delay=self.declared_delay,
                    chunks=chunks,
                    observation_date=period_end,
                )
            )
        return tuple(docs)

    def collect_shareholding_disclosures(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        received_at: datetime | None = None,
    ) -> tuple[IngestedDocument, ...]:
        _validate_source_policy(self.source_policy, at=self._clock(), requested_uses=("paper",))
        docs: list[IngestedDocument] = []
        for idx, raw in enumerate(records, start=1):
            if not isinstance(raw, Mapping):
                raise ValidationError(f"Shareholding disclosure #{idx} must be an object.")
            venue = str(raw.get("venue") or raw.get("exchange") or "").strip().upper()
            if venue not in ("NSE", "BSE"):
                raise ValidationError(f"Shareholding disclosure #{idx} requires venue NSE or BSE.")
            issuer_id = _validate_identifier(
                str(raw.get("issuer_id") or raw.get("code") or raw.get("isin") or ""),
                field_name="issuer_id",
            )
            evidence_id = _validate_identifier(
                str(raw.get("evidence_id") or raw.get("disclosure_id") or ""),
                field_name="evidence_id",
            )
            revision_id = _validate_identifier(
                str(raw.get("revision_id") or f"{evidence_id}-r{int(raw.get('revision', 1))}"),
                field_name="revision_id",
            )
            period = _to_date(raw.get("period"), field_name="period")
            party = str(raw.get("party") or raw.get("holder_category") or "Promoter & Promoter Group").strip()
            side = str(raw.get("side") or "pledge_update").strip().lower()
            quantity_raw = raw.get("quantity", raw.get("pledged_shares", raw.get("shares")))
            if isinstance(quantity_raw, bool) or quantity_raw is None or int(quantity_raw) < 0:
                raise ValidationError(f"Shareholding disclosure {revision_id} requires non-negative quantity/shares.")
            quantity = int(quantity_raw)

            details = [
                f"Exchange: {venue}",
                f"Issuer: {issuer_id}",
                f"Period: {period.isoformat()}",
                f"Party: {party}",
                f"Side: {side}",
                f"Quantity: {quantity} shares",
            ]
            for pct_field, label in (
                ("promoter_pct", "Promoter Holding"),
                ("pledged_pct_of_promoter", "Pledged Share of Promoter Holding"),
                ("fii_pct", "FII/FPI Holding"),
                ("dii_pct", "DII Holding"),
                ("public_pct", "Public Holding"),
            ):
                if raw.get(pct_field) is not None:
                    pct_val = _to_decimal(raw[pct_field], field_name=pct_field)
                    if pct_val < 0 or pct_val > 100:
                        raise ValidationError(f"{pct_field} must be between 0 and 100.")
                    details.append(f"{label}: {_format_decimal(pct_val)}%")

            title = str(
                raw.get("title") or f"{issuer_id} Shareholding & Pledge Disclosure ({period.isoformat()})"
            ).strip()
            extra_notes = str(raw.get("text") or raw.get("notes") or "").strip()
            body = f"# {title}\n\n" + " | ".join(details)
            if extra_notes:
                body += f"\n\n{extra_notes}"
            chunks = chunk_document(body, default_heading=title, max_chars=self.max_chunk_chars)
            rec_time = received_at or raw.get("received_at") or self._clock()
            sha = (
                _validate_digest(raw["document_sha256"])
                if raw.get("document_sha256") is not None
                else _canonical_sha256(raw.get("raw_bytes"), raw)
            )
            docs.append(
                _build_document(
                    source_policy=self.source_policy,
                    scope=self.scope,
                    experiment_id=self.experiment_id,
                    book_id=self.book_id,
                    evidence_id=evidence_id,
                    revision_id=revision_id,
                    supersedes_revision_id=raw.get("supersedes_revision_id"),
                    issuer_id=issuer_id,
                    trading_horizon=self.trading_horizon,
                    scope_level="issuer",
                    granularity="ownership_disclosure",
                    source_path=str(raw.get("source_path") or f"{venue.lower()}/ownership/{revision_id}.json"),
                    title=title,
                    document_sha256=sha,
                    published_at=raw.get("published_at"),
                    received_at=rec_time,
                    declared_delay=self.declared_delay,
                    chunks=chunks,
                    observation_date=period,
                )
            )
        return tuple(docs)

    def collect_deal_disclosures(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        received_at: datetime | None = None,
    ) -> tuple[IngestedDocument, ...]:
        """Collect Bulk/Block deals ('bulk_block_deal') and SEBI SAST disclosures ('sast_disclosure')."""
        _validate_source_policy(self.source_policy, at=self._clock(), requested_uses=("paper",))
        docs: list[IngestedDocument] = []
        for idx, raw in enumerate(records, start=1):
            if not isinstance(raw, Mapping):
                raise ValidationError(f"Deal disclosure #{idx} must be an object.")
            venue = str(raw.get("venue") or raw.get("exchange") or "").strip().upper()
            if venue not in ("NSE", "BSE"):
                raise ValidationError(f"Deal disclosure #{idx} requires venue NSE or BSE.")
            granularity = str(raw.get("granularity") or raw.get("disclosure_kind") or "bulk_block_deal").strip()
            if granularity not in ("bulk_block_deal", "sast_disclosure"):
                raise ValidationError(
                    f"Deal disclosure granularity must be 'bulk_block_deal' or 'sast_disclosure'; got {granularity!r}."
                )
            issuer_id = _validate_identifier(
                str(raw.get("issuer_id") or raw.get("code") or raw.get("isin") or ""),
                field_name="issuer_id",
            )
            if issuer_id == "GLOBAL":
                raise ValidationError("Bulk/Block/SAST deal disclosures require an issuer-specific issuer_id.")
            evidence_id = _validate_identifier(
                str(raw.get("evidence_id") or raw.get("deal_id") or ""),
                field_name="evidence_id",
            )
            revision_id = _validate_identifier(
                str(raw.get("revision_id") or f"{evidence_id}-r{int(raw.get('revision', 1))}"),
                field_name="revision_id",
            )
            period = _to_date(raw.get("period") or raw.get("trade_date"), field_name="period")
            party_name = str(raw.get("party") or raw.get("client_name") or "").strip()
            if not party_name:
                raise ValidationError(f"Deal disclosure {revision_id} requires party.")
            party_id = _slug_identifier(str(raw.get("party_id") or party_name), field_name="party")
            party_type = str(raw.get("party_type") or "other").strip().lower()
            if party_type not in ("institution", "promoter", "other"):
                raise ValidationError(f"Unsupported party_type {party_type!r} in {revision_id}.")
            side = str(raw.get("side") or "").strip().lower()
            if side not in ("buy", "sell"):
                raise ValidationError(f"Deal side must be 'buy' or 'sell' in {revision_id}.")
            qty_raw = raw.get("quantity")
            if isinstance(qty_raw, bool) or qty_raw is None or int(qty_raw) <= 0:
                raise ValidationError(f"Deal disclosure {revision_id} requires positive integer quantity.")
            quantity = int(qty_raw)
            price_dec = (
                _to_decimal(raw["price"], field_name="price")
                if raw.get("price") is not None else None
            )
            if price_dec is not None and price_dec <= 0:
                raise ValidationError(f"Deal price must be positive in {revision_id}.")

            price_str = f" at INR {_format_decimal(price_dec)}" if price_dec is not None else ""
            readable = (
                f"Exchange: {venue} | Granularity: {granularity} | Issuer: {issuer_id} | "
                f"Party: {party_name} ({party_id}, {party_type}) | Side: {side} | "
                f"Quantity: {quantity} shares{price_str} | Period: {period.isoformat()}"
            )
            if raw.get("notes"):
                readable += f"\n\n{str(raw['notes']).strip()}"

            chunks_list: list[DocumentChunk] = []
            next_idx = 1
            if party_type == "institution" and side == "buy":
                purchase = PurchaseDisclosure(
                    subject=issuer_id,
                    party=party_id,
                    party_type="institution",
                    side="buy",
                    period=period,
                )
                purchase_json = purchase.model_dump_json()
                chunks_list.append(
                    DocumentChunk(
                        passage_id=f"p-{next_idx:04d}",
                        heading="PurchaseDisclosure",
                        passage=purchase_json,
                        chunk_index=next_idx,
                        passage_sha256=sha256(purchase_json.encode("utf-8")).hexdigest(),
                    )
                )
                next_idx += 1

            for text_chunk in chunk_document(
                readable, default_heading="Deal Disclosure Summary", max_chars=self.max_chunk_chars
            ):
                chunks_list.append(
                    DocumentChunk(
                        passage_id=f"p-{next_idx:04d}",
                        heading=text_chunk.heading,
                        passage=text_chunk.passage,
                        chunk_index=next_idx,
                        passage_sha256=text_chunk.passage_sha256,
                    )
                )
                next_idx += 1

            title = str(
                raw.get("title") or f"{issuer_id} {granularity} ({party_name} {side} on {period.isoformat()})"
            ).strip()
            rec_time = received_at or raw.get("received_at") or self._clock()
            sha = (
                _validate_digest(raw["document_sha256"])
                if raw.get("document_sha256") is not None
                else _canonical_sha256(raw.get("raw_bytes"), raw)
            )
            docs.append(
                _build_document(
                    source_policy=self.source_policy,
                    scope=self.scope,
                    experiment_id=self.experiment_id,
                    book_id=self.book_id,
                    evidence_id=evidence_id,
                    revision_id=revision_id,
                    supersedes_revision_id=raw.get("supersedes_revision_id"),
                    issuer_id=issuer_id,
                    trading_horizon=self.trading_horizon,
                    scope_level="issuer",
                    granularity=granularity,
                    source_path=str(raw.get("source_path") or f"{venue.lower()}/deals/{revision_id}.json"),
                    title=title,
                    document_sha256=sha,
                    published_at=raw.get("published_at"),
                    received_at=rec_time,
                    declared_delay=self.declared_delay,
                    chunks=chunks_list,
                    observation_date=period,
                )
            )
        return tuple(docs)

    def collect_surveillance_circulars(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        received_at: datetime | None = None,
        batch_dir: Path | str | None = None,
    ) -> SurveillanceIngestResult:
        """Collect ASM/GSM surveillance circulars into Surveillance notices + evidence documents."""
        _validate_source_policy(self.source_policy, at=self._clock(), requested_uses=("paper",))
        notices: list[Surveillance] = []
        docs: list[IngestedDocument] = []
        for idx, raw in enumerate(records, start=1):
            if not isinstance(raw, Mapping):
                raise ValidationError(f"Surveillance circular #{idx} must be an object.")
            venue = str(raw.get("venue") or raw.get("exchange") or "").strip().upper()
            if venue not in ("NSE", "BSE"):
                raise ValidationError(f"Surveillance circular #{idx} requires venue NSE or BSE.")
            stage = str(raw.get("stage") or "").strip().upper()
            if stage not in ("ASM_STAGE_1", "ASM_STAGE_4", "GSM", "NONE"):
                raise ValidationError(f"Unsupported surveillance stage {stage!r}.")
            issuer_id = _validate_identifier(
                str(raw.get("issuer_id") or raw.get("code") or raw.get("isin") or ""),
                field_name="issuer_id",
            )
            circular = str(raw.get("circular") or raw.get("circular_id") or "").strip()
            if not circular:
                raise ValidationError(f"Surveillance circular #{idx} requires circular identifier.")
            evidence_id = _validate_identifier(
                str(raw.get("evidence_id") or _slug_identifier(f"surv-{venue}-{issuer_id}-{circular}", field_name="evidence_id")),
                field_name="evidence_id",
            )
            revision_id = _validate_identifier(
                str(raw.get("revision_id") or f"{evidence_id}-r{int(raw.get('revision', 1))}"),
                field_name="revision_id",
            )
            rec_time = received_at or raw.get("received_at") or self._clock()
            pub_utc, rec_utc, avail_utc = _stamp_times(
                raw.get("published_at"), rec_time, declared_delay=self.declared_delay
            )
            notices.append(
                Surveillance(
                    code=issuer_id,
                    venue=venue,
                    stage=stage,
                    circular=circular,
                    available_at=avail_utc,
                )
            )

            title = str(raw.get("title") or f"{venue} Surveillance Circular {circular}: {issuer_id} -> {stage}").strip()
            extra_text = str(raw.get("text") or raw.get("reason") or "").strip()
            body = (
                f"# {title}\n\n"
                f"Exchange: {venue} | Circular: {circular} | Security: {issuer_id} | Surveillance Stage: {stage}"
            )
            if extra_text:
                body += f"\n\n{extra_text}"
            chunks = chunk_document(body, default_heading=title, max_chars=self.max_chunk_chars)
            obs_date = (
                _to_date(raw["observation_date"], field_name="observation_date")
                if raw.get("observation_date") is not None else pub_utc.date()
            )
            sha = (
                _validate_digest(raw["document_sha256"])
                if raw.get("document_sha256") is not None
                else _canonical_sha256(raw.get("raw_bytes"), raw)
            )
            docs.append(
                _build_document(
                    source_policy=self.source_policy,
                    scope=self.scope,
                    experiment_id=self.experiment_id,
                    book_id=self.book_id,
                    evidence_id=evidence_id,
                    revision_id=revision_id,
                    supersedes_revision_id=raw.get("supersedes_revision_id"),
                    issuer_id=issuer_id,
                    trading_horizon=self.trading_horizon,
                    scope_level="issuer",
                    granularity="surveillance_circular",
                    source_path=str(raw.get("source_path") or f"{venue.lower()}/surveillance/{revision_id}.txt"),
                    title=title,
                    document_sha256=sha,
                    published_at=pub_utc,
                    received_at=rec_utc,
                    declared_delay=timedelta(0),
                    chunks=chunks,
                    observation_date=obs_date,
                )
            )
        if batch_dir is not None and notices:
            merge_batch_notices(batch_dir, notices)
        return SurveillanceIngestResult(notices=tuple(notices), documents=tuple(docs))


class ParticipantFlowCollector:
    """Deterministic NSDL/exchange FII/FPI & DII aggregate flow collector ('GLOBAL' / 'exchange_aggregate')."""

    def __init__(
        self,
        source_policy: SourcePolicy,
        *,
        declared_delay: timedelta = timedelta(0),
        scope: Literal["shared_fixture", "experiment", "book"] = "shared_fixture",
        experiment_id: str | None = None,
        book_id: str | None = None,
        trading_horizon: str = "next_session",
        max_chunk_chars: int = 1200,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        at: datetime | None = None,
    ) -> None:
        check_at = at if at is not None else clock()
        _validate_source_policy(source_policy, at=check_at, requested_uses=("paper",))
        _validate_scope_args(scope, experiment_id, book_id)
        self.source_policy = source_policy
        self.declared_delay = declared_delay
        self.scope = scope
        self.experiment_id = experiment_id
        self.book_id = book_id
        self.trading_horizon = _validate_identifier(trading_horizon, field_name="trading_horizon")
        self.max_chunk_chars = max_chunk_chars
        self._clock = clock

    def collect_flows(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        received_at: datetime | None = None,
    ) -> tuple[IngestedDocument, ...]:
        _validate_source_policy(self.source_policy, at=self._clock(), requested_uses=("paper",))
        docs: list[IngestedDocument] = []
        for idx, raw in enumerate(records, start=1):
            if not isinstance(raw, Mapping):
                raise ValidationError(f"Participant flow record #{idx} must be an object.")
            supplied_issuer = raw.get("issuer_id")
            if supplied_issuer not in (None, "", "GLOBAL"):
                raise ValidationError(
                    f"Participant aggregate flows must have issuer_id='GLOBAL'; got {supplied_issuer!r}."
                )
            supplied_scope = raw.get("scope_level")
            if supplied_scope not in (None, "", "market"):
                raise ValidationError(
                    f"Participant aggregate flows must have scope_level='market'; got {supplied_scope!r}."
                )
            obs_date = _to_date(raw.get("observation_date") or raw.get("session"), field_name="observation_date")
            participant = str(raw.get("participant") or "FII_DII").strip().upper()
            if participant not in ("FII", "FPI", "FII_FPI", "DII", "FII_DII"):
                raise ValidationError(f"Unsupported participant category {participant!r}.")
            segment = _slug_identifier(str(raw.get("segment") or "cash"), field_name="segment").lower()
            status = str(raw.get("status") or "provisional").strip().lower()
            if status not in ("provisional", "revised", "final"):
                raise ValidationError(f"Unsupported participant flow status {status!r}.")
            gross_buy = _to_decimal(raw.get("gross_buy_crore"), field_name="gross_buy_crore")
            gross_sell = _to_decimal(raw.get("gross_sell_crore"), field_name="gross_sell_crore")
            if gross_buy < 0 or gross_sell < 0:
                raise ValidationError("Participant gross_buy_crore and gross_sell_crore must be non-negative.")
            net_flow = (
                _to_decimal(raw["net_flow_crore"], field_name="net_flow_crore")
                if raw.get("net_flow_crore") is not None
                else gross_buy - gross_sell
            )
            if net_flow != gross_buy - gross_sell:
                raise ValidationError("net_flow_crore does not reconcile with gross_buy_crore - gross_sell_crore.")

            default_ev_id = f"flow-{participant.lower().replace('_', '-')}-{segment}-{obs_date.isoformat()}"
            evidence_id = _validate_identifier(
                str(raw.get("evidence_id") or default_ev_id), field_name="evidence_id"
            )
            revision_num = int(raw.get("revision", 1 if status == "provisional" else 2))
            if revision_num < 1:
                raise ValidationError("Participant flow revision must be >= 1.")
            revision_id = _validate_identifier(
                str(raw.get("revision_id") or f"{evidence_id}-{status}-r{revision_num}"),
                field_name="revision_id",
            )
            supersedes = raw.get("supersedes_revision_id")

            source_label = str(raw.get("source") or "NSDL/Exchange").strip()
            title = str(
                raw.get("title")
                or f"{participant} {segment} aggregate flow ({status}) for {obs_date.isoformat()}"
            ).strip()
            body = (
                f"# {title}\n\n"
                f"Scope: GLOBAL market-wide aggregate ({source_label}) | Observation Date: {obs_date.isoformat()} | "
                f"Status: {status} | Participant: {participant} | Segment: {segment} | "
                f"Gross Buy: INR {_format_decimal(gross_buy)} Crore | "
                f"Gross Sell: INR {_format_decimal(gross_sell)} Crore | "
                f"Net Flow: INR {_format_decimal(net_flow)} Crore"
            )
            chunks = chunk_document(body, default_heading=title, max_chars=self.max_chunk_chars)
            rec_time = received_at or raw.get("received_at") or self._clock()
            sha = (
                _validate_digest(raw["document_sha256"])
                if raw.get("document_sha256") is not None
                else _canonical_sha256(raw.get("raw_bytes"), raw)
            )
            docs.append(
                _build_document(
                    source_policy=self.source_policy,
                    scope=self.scope,
                    experiment_id=self.experiment_id,
                    book_id=self.book_id,
                    evidence_id=evidence_id,
                    revision_id=revision_id,
                    supersedes_revision_id=supersedes,
                    issuer_id="GLOBAL",
                    trading_horizon=self.trading_horizon,
                    scope_level="market",
                    granularity="exchange_aggregate",
                    source_path=str(raw.get("source_path") or f"participants/{revision_id}.json"),
                    title=title,
                    document_sha256=sha,
                    published_at=raw.get("published_at"),
                    received_at=rec_time,
                    declared_delay=self.declared_delay,
                    chunks=chunks,
                    observation_date=obs_date,
                )
            )
        return tuple(docs)


class MacroReleaseCollector:
    """Deterministic RBI DBIE / FBIL and direct Federal Reserve / EIA macro collector."""

    def __init__(
        self,
        source_policy: SourcePolicy,
        *,
        declared_delay: timedelta = timedelta(0),
        scope: Literal["shared_fixture", "experiment", "book"] = "shared_fixture",
        experiment_id: str | None = None,
        book_id: str | None = None,
        trading_horizon: str = "next_session",
        max_chunk_chars: int = 1200,
        requested_uses: Sequence[str] = ("paper",),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        at: datetime | None = None,
    ) -> None:
        check_at = at if at is not None else clock()
        self.requested_uses = tuple(requested_uses)
        _validate_source_policy(source_policy, at=check_at, requested_uses=self.requested_uses)
        if source_policy.coverage.macro == "missing":
            raise ValidationError("Missing required coverage: macro")
        if "fred" in source_policy.source_id.lower() and "training" in self.requested_uses:
            if "training" not in source_policy.permitted_uses or "training" in source_policy.prohibited_uses:
                raise ValidationError("FRED intermediary sources lack model-training rights; use direct Fed/EIA feeds.")
        _validate_scope_args(scope, experiment_id, book_id)
        self.source_policy = source_policy
        self.declared_delay = declared_delay
        self.scope = scope
        self.experiment_id = experiment_id
        self.book_id = book_id
        self.trading_horizon = _validate_identifier(trading_horizon, field_name="trading_horizon")
        self.max_chunk_chars = max_chunk_chars
        self._clock = clock

    def collect_releases(
        self,
        records: Sequence[Mapping[str, Any]],
        *,
        requested_uses: Sequence[str] | None = None,
        emit_documents: bool = True,
        received_at: datetime | None = None,
        batch_dir: Path | str | None = None,
    ) -> MacroIngestResult:
        uses = tuple(requested_uses) if requested_uses is not None else self.requested_uses
        _validate_source_policy(self.source_policy, at=self._clock(), requested_uses=uses)

        observations: list[MacroObservation] = []
        releases: list[Release] = []
        documents: list[IngestedDocument] = []

        for idx, raw in enumerate(records, start=1):
            if not isinstance(raw, Mapping):
                raise ValidationError(f"Macro record #{idx} must be an object.")
            provider = str(raw.get("provider") or "").strip().upper()
            if provider not in _APPROVED_MACRO_PROVIDERS:
                raise ValidationError(
                    f"Unsupported macro provider {provider!r}; expected one of {sorted(_APPROVED_MACRO_PROVIDERS)}."
                )
            if provider == "FRED":
                provider_grants = tuple(raw.get("permitted_uses") or ())
                if "training" in uses and "training" not in provider_grants:
                    raise ValidationError(
                        "FRED intermediary series rejected: training permission requested without explicit training rights."
                    )

            series_id = _validate_identifier(str(raw.get("series_id") or ""), field_name="series_id")
            obs_date = _to_date(raw.get("observation_date"), field_name="observation_date")
            unit = str(raw.get("unit") or "").strip()
            if not unit:
                raise ValidationError(f"Macro series {series_id} requires unit.")
            revision = int(raw.get("revision", 1))
            if revision < 1:
                raise ValidationError("Macro revision must be >= 1.")
            supersedes = raw.get("supersedes_revision_id")
            scope_level: Literal["market", "global"] = (
                "market" if provider in _DOMESTIC_MACRO_PROVIDERS else "global"
            )
            value = _parse_nullable_macro_decimal(raw.get("value"), field_name=f"{series_id}.value")
            rec_utc = _to_utc(received_at or raw.get("received_at") or self._clock(), field_name="received_at")

            if value is None:
                # Missing holiday observation: preserve None explicitly, never coerce to 0 or fabricate a release.
                pub_opt = (
                    _to_utc(raw["published_at"], field_name="published_at")
                    if raw.get("published_at") is not None else None
                )
                avail_opt = (
                    max(pub_opt + self.declared_delay, rec_utc)
                    if pub_opt is not None else None
                )
                observations.append(
                    MacroObservation(
                        series_id=series_id,
                        provider=provider,
                        scope_level=scope_level,
                        observation_date=obs_date,
                        value=None,
                        unit=unit,
                        revision=revision,
                        supersedes_revision_id=supersedes,
                        published_at=pub_opt,
                        received_at=rec_utc,
                        available_from=avail_opt,
                    )
                )
                continue

            if raw.get("published_at") is None:
                raise ValidationError(
                    f"Observed macro release {series_id} on {obs_date} requires an explicit published_at timestamp."
                )
            pub_utc, rec_utc, avail_utc = _stamp_times(
                raw["published_at"], rec_utc, declared_delay=self.declared_delay
            )
            observations.append(
                MacroObservation(
                    series_id=series_id,
                    provider=provider,
                    scope_level=scope_level,
                    observation_date=obs_date,
                    value=value,
                    unit=unit,
                    revision=revision,
                    supersedes_revision_id=supersedes,
                    published_at=pub_utc,
                    received_at=rec_utc,
                    available_from=avail_utc,
                )
            )

            label = str(raw.get("title") or series_id).strip()
            summary = (
                f"{provider} {label}: {_format_decimal(value)} {unit} "
                f"(observation_date={obs_date.isoformat()}, revision={revision})"
            )
            if raw.get("text"):
                summary = f"{summary}. {str(raw['text']).strip()}"

            releases.append(
                Release(
                    observation_date=obs_date,
                    vintage=Vintage(
                        source=series_id,
                        revision=revision,
                        published_at=pub_utc,
                        received_at=rec_utc,
                        available_from=avail_utc,
                        approved=bool(raw.get("approved", True)),
                    ),
                    text=summary,
                )
            )

            if emit_documents:
                evidence_id = _validate_identifier(
                    str(raw.get("evidence_id") or f"macro-{series_id}-{obs_date.isoformat()}"),
                    field_name="evidence_id",
                )
                revision_id = _validate_identifier(
                    str(raw.get("revision_id") or f"{evidence_id}-r{revision}"),
                    field_name="revision_id",
                )
                doc_body = f"# {label} ({obs_date.isoformat()})\n\n{summary}"
                chunks = chunk_document(doc_body, default_heading=label, max_chars=self.max_chunk_chars)
                sha = (
                    _validate_digest(raw["document_sha256"])
                    if raw.get("document_sha256") is not None
                    else _canonical_sha256(raw.get("raw_bytes"), raw)
                )
                documents.append(
                    _build_document(
                        source_policy=self.source_policy,
                        scope=self.scope,
                        experiment_id=self.experiment_id,
                        book_id=self.book_id,
                        evidence_id=evidence_id,
                        revision_id=revision_id,
                        supersedes_revision_id=supersedes,
                        issuer_id="GLOBAL",
                        trading_horizon=self.trading_horizon,
                        scope_level=scope_level,
                        granularity="macro_release",
                        source_path=str(raw.get("source_path") or f"macro/{provider.lower()}/{revision_id}.json"),
                        title=f"{label} ({obs_date.isoformat()})",
                        document_sha256=sha,
                        published_at=pub_utc,
                        received_at=rec_utc,
                        declared_delay=timedelta(0),
                        chunks=chunks,
                        observation_date=obs_date,
                    )
                )

        if batch_dir is not None and releases:
            merge_batch_releases(batch_dir, releases)

        return MacroIngestResult(
            observations=tuple(observations),
            releases=tuple(releases),
            documents=tuple(documents),
        )

    def parse_csv_series(
        self,
        csv_text: str,
        *,
        series_id: str,
        provider: str,
        unit: str,
        release_lag: timedelta = timedelta(days=1),
        release_hour_utc: int = 12,
        release_minute_utc: int = 0,
        received_at: datetime | None = None,
    ) -> MacroIngestResult:
        """Parse two-column CSV (observation_date, value[, published_at]) preserving ND/empty as None."""
        reader = csv.DictReader(io.StringIO(csv_text))
        if not reader.fieldnames or "observation_date" not in reader.fieldnames or "value" not in reader.fieldnames:
            raise ValidationError("Macro CSV requires 'observation_date' and 'value' columns.")
        records: list[dict[str, Any]] = []
        for row in reader:
            obs_str = (row.get("observation_date") or "").strip()
            obs_d = _to_date(obs_str, field_name="observation_date")
            raw_val = row.get("value")
            parsed_val = _parse_nullable_macro_decimal(raw_val, field_name=f"{series_id}.value")
            pub_raw = (row.get("published_at") or "").strip() if row.get("published_at") else ""
            if pub_raw:
                pub_dt: datetime | str | None = pub_raw
            elif parsed_val is not None:
                base_day = obs_d + release_lag
                pub_dt = datetime(
                    base_day.year, base_day.month, base_day.day,
                    release_hour_utc, release_minute_utc, tzinfo=UTC,
                )
            else:
                pub_dt = None
            records.append({
                "series_id": series_id,
                "provider": provider,
                "observation_date": obs_d,
                "value": parsed_val,
                "unit": unit,
                "published_at": pub_dt,
            })
        return self.collect_releases(records, received_at=received_at)


def fetch_readonly_payload(
    url: str,
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: float = 15.0,
    headers: Mapping[str, str] | None = None,
) -> bytes:
    """Read-only HTTPS GET helper with trust_env=False and zero redirect following."""
    if not str(url).lower().startswith("https://"):
        raise ValidationError("Only HTTPS URLs are permitted for exchange/macro feeds.")
    try:
        with httpx.Client(transport=transport, trust_env=False, timeout=timeout, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        raise ConnectionError(f"Read-only feed fetch failed ({type(exc).__name__}).") from exc
    if response.status_code != 200:
        raise ValidationError(f"Feed returned HTTP {response.status_code}.")
    return response.content


def _format_pg_vector(values: Sequence[float], *, expected_dims: int) -> str:
    if len(values) != expected_dims:
        raise ValidationError(f"Embedding dimension {len(values)} does not match expected {expected_dims}.")
    floats = [float(v) for v in values]
    if not all(math.isfinite(v) for v in floats):
        raise ValidationError("Embedding values must be finite numbers.")
    return "[" + ",".join(f"{v:.8f}" for v in floats) + "]"


@contextlib.contextmanager
def _writer_tx(target: Database | psycopg.Connection):
    if isinstance(target, psycopg.Connection):
        with target.transaction():
            yield target
    else:
        with transaction(target) as conn:
            yield conn


class ResearchEvidenceWriter:
    """Idempotent atomic PostgreSQL writer for research_v1 authorizations, documents, passages, and embeddings."""

    def __init__(self, dsn: Database | psycopg.Connection) -> None:
        self.dsn = dsn

    def write(
        self,
        *,
        source_policy: SourcePolicy,
        terms_sha256: str,
        documents: Sequence[IngestedDocument],
        embedding_spec: EmbeddingBatchSpec | None = None,
        at: datetime | None = None,
    ) -> EvidenceWriteReceipt:
        check_at = at if at is not None else datetime.now(UTC)
        required_uses = ("paper", "external_model") if (
            embedding_spec is not None and embedding_spec.provider_mode == "external_model"
        ) else ("paper",)
        _validate_source_policy(source_policy, at=check_at, requested_uses=required_uses)

        auth_id = _validate_identifier(source_policy.authorization_id or "", field_name="authorization_id")
        source_id = _validate_identifier(source_policy.source_id, field_name="source_id")
        terms_digest = _validate_digest(terms_sha256, field_name="terms_sha256")

        for doc in documents:
            if doc.authorization_id != auth_id or doc.batch_id != source_policy.batch_id:
                raise ValidationError(
                    f"Document {doc.revision_id} authorization_id or batch_id does not match source_policy."
                )
            if doc.available_from < max(doc.published_at, doc.received_at):
                raise ValidationError(f"Document {doc.revision_id} available_from precedes published_at/received_at.")

        precomputed_vectors: dict[tuple[str, str], str] = {}
        if embedding_spec is not None:
            _validate_identifier(embedding_spec.vector_version, field_name="vector_version")
            _validate_identifier(embedding_spec.model_id, field_name="model_id")
            if not (1 <= embedding_spec.dimensions <= 4096):
                raise ValidationError("Embedding dimensions must be between 1 and 4096.")
            if embedding_spec.provider_mode not in ("local_approved", "external_model"):
                raise ValidationError(f"Unsupported embedding provider_mode {embedding_spec.provider_mode!r}.")
            all_keys: list[tuple[str, str]] = []
            all_texts: list[str] = []
            for doc in documents:
                for chunk in doc.chunks:
                    all_keys.append((doc.revision_id, chunk.passage_id))
                    all_texts.append(chunk.passage)
            if all_texts:
                raw_vectors = embedding_spec.embed_fn(all_texts)
                if len(raw_vectors) != len(all_texts):
                    raise ValidationError("Embedding callback returned mismatched vector count.")
                for key, vec in zip(all_keys, raw_vectors, strict=True):
                    precomputed_vectors[key] = _format_pg_vector(vec, expected_dims=embedding_spec.dimensions)

        inserted_docs = 0
        skipped_docs = 0
        inserted_passages = 0
        skipped_passages = 0
        inserted_embeddings = 0

        with _writer_tx(self.dsn) as conn:
            self._ensure_authorization(conn, source_policy, auth_id, source_id, terms_digest)
            if embedding_spec is not None:
                self._ensure_vector_model(conn, embedding_spec)

            for doc in documents:
                existing = conn.execute(
                    """
                    SELECT document_id, document_sha256, evidence_id, issuer_id,
                           scope_level, granularity, supersedes_revision_id
                    FROM research_v1.evidence_documents
                    WHERE batch_id = %s
                      AND experiment_id IS NOT DISTINCT FROM %s
                      AND book_id IS NOT DISTINCT FROM %s
                      AND revision_id = %s
                    """,
                    (doc.batch_id, doc.experiment_id, doc.book_id, doc.revision_id),
                ).fetchone()

                if existing is not None:
                    doc_id, saved_sha, saved_ev, saved_issuer, saved_scope_lvl, saved_gran, saved_sup = existing
                    if (
                        str(saved_sha).strip() != doc.document_sha256
                        or saved_ev != doc.evidence_id
                        or saved_issuer != doc.issuer_id
                        or saved_scope_lvl != doc.scope_level
                        or saved_gran != doc.granularity
                        or saved_sup != doc.supersedes_revision_id
                    ):
                        raise IdempotencyConflictError(
                            f"Existing evidence revision {doc.revision_id} differs from incoming document."
                        )
                    skipped_docs += 1
                    saved_passages = dict(
                        conn.execute(
                            """
                            SELECT passage_id, heading || E'\n' || passage
                            FROM research_v1.evidence_passages
                            WHERE document_id = %s
                            """,
                            (doc_id,),
                        ).fetchall()
                    )
                    for chunk in doc.chunks:
                        expected_text = f"{chunk.heading}\n{chunk.passage}"
                        if chunk.passage_id in saved_passages:
                            if saved_passages[chunk.passage_id] != expected_text:
                                raise IdempotencyConflictError(
                                    f"Existing passage {doc.revision_id}/{chunk.passage_id} content differs."
                                )
                            skipped_passages += 1
                        else:
                            conn.execute(
                                """
                                INSERT INTO research_v1.evidence_passages (document_id, passage_id, heading, passage)
                                VALUES (%s, %s, %s, %s)
                                """,
                                (doc_id, chunk.passage_id, chunk.heading, chunk.passage),
                            )
                            inserted_passages += 1
                else:
                    row = conn.execute(
                        """
                        INSERT INTO research_v1.evidence_documents (
                            batch_id, scope, experiment_id, book_id, data_class, authorization_id,
                            evidence_id, revision_id, supersedes_revision_id, evidence_type,
                            issuer_id, trading_horizon, scope_level, granularity, source_path,
                            title, document_sha256, publication_status, access_roles,
                            observation_date, published_at, received_at, available_from,
                            requires_settlement, settlement_status, settled_at
                        ) VALUES (
                            %s, %s, %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s, %s, %s, %s,
                            false, NULL, NULL
                        )
                        RETURNING document_id
                        """,
                        (
                            doc.batch_id,
                            doc.scope,
                            doc.experiment_id,
                            doc.book_id,
                            doc.data_class,
                            doc.authorization_id,
                            doc.evidence_id,
                            doc.revision_id,
                            doc.supersedes_revision_id,
                            doc.evidence_type,
                            doc.issuer_id,
                            doc.trading_horizon,
                            doc.scope_level,
                            doc.granularity,
                            doc.source_path,
                            doc.title,
                            doc.document_sha256,
                            doc.publication_status,
                            list(doc.access_roles),
                            doc.observation_date,
                            doc.published_at,
                            doc.received_at,
                            doc.available_from,
                        ),
                    ).fetchone()
                    doc_id = row[0]
                    inserted_docs += 1
                    for chunk in doc.chunks:
                        conn.execute(
                            """
                            INSERT INTO research_v1.evidence_passages (document_id, passage_id, heading, passage)
                            VALUES (%s, %s, %s, %s)
                            """,
                            (doc_id, chunk.passage_id, chunk.heading, chunk.passage),
                        )
                        inserted_passages += 1

                if embedding_spec is not None:
                    for chunk in doc.chunks:
                        vec_literal = precomputed_vectors[(doc.revision_id, chunk.passage_id)]
                        existing_emb = conn.execute(
                            """
                            SELECT embedding::text
                            FROM research_v1.passage_embeddings
                            WHERE document_id = %s AND passage_id = %s AND vector_version = %s
                            """,
                            (doc_id, chunk.passage_id, embedding_spec.vector_version),
                        ).fetchone()
                        if existing_emb is None:
                            conn.execute(
                                """
                                INSERT INTO research_v1.passage_embeddings (
                                    document_id, passage_id, vector_version, embedding
                                ) VALUES (%s, %s, %s, %s::public.vector)
                                """,
                                (doc_id, chunk.passage_id, embedding_spec.vector_version, vec_literal),
                            )
                            inserted_embeddings += 1

        return EvidenceWriteReceipt(
            authorization_id=auth_id,
            inserted_documents=inserted_docs,
            skipped_documents=skipped_docs,
            inserted_passages=inserted_passages,
            skipped_passages=skipped_passages,
            inserted_embeddings=inserted_embeddings,
        )

    @staticmethod
    def _ensure_authorization(
        conn: psycopg.Connection,
        policy: SourcePolicy,
        auth_id: str,
        source_id: str,
        terms_digest: str,
    ) -> None:
        conn.execute(
            """
            INSERT INTO research_v1.source_authorizations (
                authorization_id, source_id, data_class, permitted_uses,
                prohibited_uses, expires_at, terms_sha256
            ) VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (authorization_id) DO NOTHING
            """,
            (
                auth_id,
                source_id,
                policy.data_class,
                list(policy.permitted_uses),
                list(policy.prohibited_uses),
                policy.expires_at,
                terms_digest,
            ),
        )
        saved = conn.execute(
            """
            SELECT source_id, data_class, permitted_uses, prohibited_uses, expires_at, terms_sha256
            FROM research_v1.source_authorizations
            WHERE authorization_id = %s
            """,
            (auth_id,),
        ).fetchone()
        if saved is None:
            raise ValidationError(f"Failed to verify source_authorization {auth_id}.")
        saved_src, saved_cls, saved_perm, saved_proh, saved_exp, saved_terms = saved
        exp_match = (
            (saved_exp is None and policy.expires_at is None)
            or (
                saved_exp is not None
                and policy.expires_at is not None
                and saved_exp.astimezone(UTC) == policy.expires_at.astimezone(UTC)
            )
        )
        if (
            saved_src != source_id
            or saved_cls != policy.data_class
            or tuple(saved_perm) != tuple(policy.permitted_uses)
            or tuple(saved_proh) != tuple(policy.prohibited_uses)
            or not exp_match
            or str(saved_terms).strip() != terms_digest
        ):
            raise IdempotencyConflictError(
                f"Stored source_authorization {auth_id} conflicts with supplied SourcePolicy."
            )

    @staticmethod
    def _ensure_vector_model(conn: psycopg.Connection, spec: EmbeddingBatchSpec) -> None:
        conn.execute(
            """
            INSERT INTO research_v1.vector_models (vector_version, dimensions, provider_mode, model_id)
            VALUES (%s, %s, %s, %s)
            ON CONFLICT (vector_version) DO NOTHING
            """,
            (spec.vector_version, spec.dimensions, spec.provider_mode, spec.model_id),
        )
        saved = conn.execute(
            """
            SELECT dimensions, provider_mode, model_id
            FROM research_v1.vector_models
            WHERE vector_version = %s
            """,
            (spec.vector_version,),
        ).fetchone()
        if saved != (spec.dimensions, spec.provider_mode, spec.model_id):
            raise IdempotencyConflictError(
                f"Stored vector_model {spec.vector_version} conflicts with supplied EmbeddingBatchSpec."
            )
