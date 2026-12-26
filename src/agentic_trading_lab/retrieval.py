"""Deterministic local Markdown loading and point-in-time PostgreSQL retrieval."""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Sequence
from zoneinfo import ZoneInfo

if TYPE_CHECKING:
    import psycopg

    from .research_contracts import ResearchRunRequest


SYNTHETIC_VECTOR_VERSION = "d1-synthetic-v1"


class EvidenceFixtureError(ValueError):
    """Raised when a fictional evidence fixture is malformed or changed."""


def read_markdown_fixture(path: Path) -> tuple[dict[str, object], str, str]:
    raw = path.read_bytes()
    text = raw.decode("utf-8")
    if not text.startswith("---\n"):
        raise EvidenceFixtureError(f"{path.name} is missing its JSON metadata header.")
    try:
        _, metadata_text, body = text.split("---\n", 2)
        metadata, markdown = metadata_text, body
        metadata = json.loads(metadata)
    except (ValueError, json.JSONDecodeError) as exc:
        raise EvidenceFixtureError(f"{path.name} has invalid JSON metadata.") from exc
    if not isinstance(metadata, dict):
        raise EvidenceFixtureError(f"{path.name} metadata must be an object.")
    passage = markdown.strip()
    if not passage:
        raise EvidenceFixtureError(f"{path.name} has no Markdown passage.")
    return metadata, passage, sha256(raw).hexdigest()


def load_markdown_fixtures(admin_dsn: str, fixture_dir: Path) -> int:
    """Load only the supplied fictional fixture directory; refuse changed revisions."""
    import psycopg

    paths = sorted(fixture_dir.glob("*.md"))
    if not paths:
        raise EvidenceFixtureError(f"No Markdown fixtures found in {fixture_dir}.")
    records = [(read_markdown_fixture(path), path) for path in paths]
    records.sort(key=lambda item: str(item[0][0]["published_at"]))
    loaded = 0
    with psycopg.connect(admin_dsn) as conn:
        with conn.cursor() as cur:
            for (metadata, passage, digest), path in records:
                required = (
                    "evidence_id", "revision_id", "passage_id", "title", "publication_status",
                    "access_roles", "published_at", "received_at", "available_from",
                    "evidence_type", "issuer_id", "trading_horizon", "synthetic_vector",
                    "vector_version",
                )
                missing = [key for key in required if key not in metadata]
                if missing:
                    raise EvidenceFixtureError(f"{path.name} is missing fields: {', '.join(missing)}")
                vector = metadata["synthetic_vector"]
                if not isinstance(vector, list) or len(vector) != 3:
                    raise EvidenceFixtureError(f"{path.name} must contain a three-value synthetic vector.")
                source_path = path.relative_to(fixture_dir).as_posix()
                cur.execute(
                    """
                    INSERT INTO evidence_documents (
                        revision_id, evidence_id, supersedes_revision_id, source_path, title,
                        publication_status, access_roles, published_at, received_at, available_from,
                        evidence_type, settlement_status, settled_at, document_sha256,
                        issuer_id, trading_horizon
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (revision_id) DO NOTHING
                    """,
                    (
                        metadata["revision_id"], metadata["evidence_id"],
                        metadata.get("supersedes_revision_id"), source_path, metadata["title"],
                        metadata["publication_status"], metadata["access_roles"],
                        metadata["published_at"], metadata["received_at"], metadata["available_from"],
                        metadata["evidence_type"], metadata.get("settlement_status"),
                        metadata.get("settled_at"), digest, metadata["issuer_id"],
                        metadata["trading_horizon"],
                    ),
                )
                cur.execute(
                    "SELECT document_sha256 FROM evidence_documents WHERE revision_id = %s",
                    (metadata["revision_id"],),
                )
                existing_hash = str(cur.fetchone()[0]).strip()
                if existing_hash != digest:
                    raise EvidenceFixtureError(
                        f"Fixture revision {metadata['revision_id']} changed after it was loaded."
                    )
                vector_value = "[" + ",".join(str(float(value)) for value in vector) + "]"
                heading = passage.splitlines()[0].removeprefix("#").strip()
                cur.execute(
                    """
                    INSERT INTO evidence_passages (
                        passage_id, revision_id, heading, passage, synthetic_embedding, vector_version
                    ) VALUES (%s, %s, %s, %s, %s::vector, %s)
                    ON CONFLICT (passage_id) DO NOTHING
                    """,
                    (
                        metadata["passage_id"], metadata["revision_id"], heading, passage,
                        vector_value, metadata["vector_version"],
                    ),
                )
                cur.execute(
                    "SELECT revision_id, passage FROM evidence_passages WHERE passage_id = %s",
                    (metadata["passage_id"],),
                )
                existing = cur.fetchone()
                if existing is None or existing[0] != metadata["revision_id"] or existing[1] != passage:
                    raise EvidenceFixtureError(
                        f"Fixture passage {metadata['passage_id']} conflicts with loaded evidence."
                    )
                loaded += 1
    return loaded


_BASE_FILTERS = """
WITH eligible_documents AS MATERIALIZED (
    SELECT d.*
    FROM evidence_documents AS d
    WHERE d.publication_status = 'approved'
      AND (cardinality(d.access_roles) = 0 OR %s = ANY(d.access_roles))
      AND d.issuer_id = %s
      AND d.trading_horizon = %s
      AND (%s::text IS NULL OR d.evidence_id = %s)
      AND d.published_at < %s
      AND d.received_at < %s
      AND d.available_from < %s
      AND (
          d.evidence_type = 'note'
          OR (
              d.evidence_type = 'settled_case'
              AND d.settlement_status = 'settled'
              AND d.settled_at < %s
          )
      )
),
active_documents AS MATERIALIZED (
    SELECT d.*
    FROM eligible_documents AS d
    WHERE NOT EXISTS (
        SELECT 1
        FROM eligible_documents AS newer
        WHERE newer.evidence_id = d.evidence_id
          AND newer.supersedes_revision_id = d.revision_id
    )
),
eligible_passages AS MATERIALIZED (
    SELECT
        p.passage_id, d.evidence_id, d.revision_id, d.source_path, d.title,
        p.heading, p.passage, d.published_at, d.received_at, d.available_from,
        d.issuer_id, d.trading_horizon, p.vector_version,
        p.search_vector, p.synthetic_embedding
    FROM active_documents AS d
    JOIN evidence_passages AS p ON p.revision_id = d.revision_id
)
"""


_RESEARCH_FILTERS = """
WITH eligible_documents AS MATERIALIZED (
    SELECT d.*
    FROM research_v1.evidence_documents AS d
    WHERE d.batch_id = %s AND d.data_class = %s
      AND (
          (d.scope = 'shared_fixture' AND d.experiment_id IS NULL AND d.book_id IS NULL)
          OR (d.scope = 'experiment' AND d.experiment_id = %s AND d.book_id IS NULL)
          OR (d.scope = 'book' AND d.experiment_id = %s AND d.book_id IS NULL IS FALSE AND d.book_id = %s)
      )
      AND (d.evidence_type = 'note' OR d.scope = 'book')
      AND d.publication_status = 'approved'
      AND 'paper_analyst' = ANY(d.access_roles)
      AND d.trading_horizon = %s
      AND (
          (d.scope_level = 'issuer' AND d.issuer_id = ANY(%s::text[])
           AND d.granularity <> 'exchange_aggregate')
          OR (d.issuer_id = 'GLOBAL' AND d.scope_level IN ('market', 'global')
              AND (d.granularity <> 'exchange_aggregate' OR d.scope_level = 'market'))
      )
      AND d.granularity <> 'unverified_lead'
      AND left(d.source_path, 18) <> 'vault/human-notes/'
      AND d.published_at < %s AND d.received_at < %s AND d.available_from < %s
      AND (
          (NOT d.requires_settlement AND d.settlement_status IS NULL AND d.settled_at IS NULL)
          OR (d.settlement_status = 'settled' AND d.settled_at < %s)
      )
      AND (
          d.evidence_type <> 'lesson'
          OR (
              d.verified_review_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM research_v1.review_revocations rr
                  WHERE rr.review_id = d.verified_review_id
              )
              AND (
                  EXISTS (
                      SELECT 1 FROM research_v1.trial_reviews tr
                      WHERE tr.review_id = d.verified_review_id
                        AND tr.review_origin = 'human_review'
                        AND (
                            NOT EXISTS (
                                SELECT 1 FROM pg_roles
                                WHERE rolname = 'r2p_review'
                                  AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')
                            )
                            OR tr.recorded_by_role = 'r2p_review'
                        )
                  )
                  OR EXISTS (
                      SELECT 1 FROM research_v1.drift_reviews dr
                      WHERE dr.review_id = d.verified_review_id
                        AND dr.review_origin = 'human_review'
                        AND (
                            NOT EXISTS (
                                SELECT 1 FROM pg_roles
                                WHERE rolname = 'r2p_review'
                                  AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')
                            )
                            OR dr.recorded_by_role = 'r2p_review'
                        )
                  )
              )
          )
      )
),
active_documents AS MATERIALIZED (
    SELECT d.*
    FROM eligible_documents AS d
    WHERE NOT EXISTS (
        SELECT 1 FROM eligible_documents AS newer
        WHERE newer.scope = d.scope
          AND newer.experiment_id IS NOT DISTINCT FROM d.experiment_id
          AND newer.book_id IS NOT DISTINCT FROM d.book_id
          AND newer.issuer_id = d.issuer_id AND newer.scope_level = d.scope_level
          AND newer.evidence_type = d.evidence_type
          AND newer.evidence_id = d.evidence_id AND newer.supersedes_revision_id = d.revision_id
    )
),
eligible_passages AS MATERIALIZED (
    SELECT d.document_id, d.scope, d.issuer_id, d.evidence_id, d.revision_id, p.passage_id,
           d.authorization_id, d.ingestion_revision_sha256, g.source_id, g.permitted_uses, g.prohibited_uses,
           d.granularity, d.scope_level, p.heading, p.passage, d.document_sha256, d.evidence_type,
           d.published_at, d.received_at, d.available_from, d.settled_at,
           p.vector_version, p.search_vector, p.synthetic_embedding
    FROM active_documents AS d
    JOIN research_v1.evidence_passages AS p USING (document_id)
    LEFT JOIN research_v1.active_research_grants AS g
      ON g.authorization_id = d.authorization_id AND g.batch_id = d.batch_id
     AND g.data_class = d.data_class AND g.revision_sha256 = d.ingestion_revision_sha256
     AND g.purpose = 'paper' AND g.destination = 'local'
    WHERE d.data_class = 'fictional' OR g.authorization_id IS NOT NULL
)
"""


def session_cutoff_ist(session: str, cutoff_ist: str) -> datetime:
    """Combine an ISO market session and local cutoff in Asia/Kolkata."""
    try:
        session_date = date.fromisoformat(session)
        cutoff_time = time.fromisoformat(cutoff_ist)
    except ValueError as exc:
        raise ValueError("Session must be YYYY-MM-DD and cutoff must be a valid local time.") from exc
    if cutoff_time.tzinfo is not None:
        raise ValueError("cutoff_ist must be a local clock time without a timezone suffix.")
    return datetime.combine(session_date, cutoff_time, tzinfo=ZoneInfo("Asia/Kolkata"))


def _timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("The as-of cutoff must include a timezone, such as +05:30.")
    return value.astimezone(timezone.utc)


def _vector_literal(vector: Sequence[float] | None, *, expected_dims: int = 3) -> str | None:
    if vector is None:
        return None
    if len(vector) != expected_dims:
        if expected_dims == 3:
            raise ValueError("D1 synthetic vectors must have exactly three values.")
        raise ValueError(f"Vector length {len(vector)} does not match expected {expected_dims} dimensions.")
    values = [float(value) for value in vector]
    if not all(math.isfinite(value) for value in values):
        raise ValueError("Vector values must be finite numbers.")
    return "[" + ",".join(f"{value:.8f}" for value in values) + "]"


def _validate_search(query: str, vector: Sequence[float] | None, limit: int, *, expected_dims: int = 3) -> str | None:
    if not query.strip():
        raise ValueError("Search query cannot be empty.")
    if not 1 <= limit <= 100:
        raise ValueError("Result limit must be between 1 and 100.")
    return _vector_literal(vector, expected_dims=expected_dims)


def _rank_passages(
    conn: psycopg.Connection, filters: str, params: tuple, columns: str, key: tuple[str, ...],
    query: str, vector_value: str | None, limit: int,
    *, vector_version: str = SYNTHETIC_VECTOR_VERSION, use_passage_embeddings: bool = False,
) -> list[dict]:
    """Both stores rank the same materialized candidates in each search mode."""
    from psycopg.rows import dict_row

    # Only fixed column names and CTEs from this module enter the SQL.
    tie_break = ", ".join(key)
    merged = {}
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            filters + f"""
            SELECT {columns} FROM eligible_passages
            WHERE search_vector @@ plainto_tsquery('english', %s)
            ORDER BY ts_rank(search_vector, plainto_tsquery('english', %s)) DESC, {tie_break}
            LIMIT %s
            """,
            (*params, query, query, limit),
        )
        rows = {"text_rank": cur.fetchall()}
        if vector_value is not None:
            if use_passage_embeddings and vector_version != SYNTHETIC_VECTOR_VERSION:
                cur.execute(
                    filters + f""",
                    eligible_vectors AS MATERIALIZED (
                        SELECT ep.*, pe.embedding AS active_embedding
                        FROM eligible_passages AS ep
                        JOIN research_v1.passage_embeddings AS pe USING (document_id, passage_id)
                        WHERE pe.vector_version = %s
                    )
                    SELECT {columns} FROM eligible_vectors
                    ORDER BY active_embedding <=> %s::public.vector, {tie_break}
                    LIMIT %s
                    """,
                    (*params, vector_version, vector_value, limit),
                )
            elif use_passage_embeddings:
                cur.execute(
                    filters + f""",
                    eligible_vectors AS MATERIALIZED (
                        SELECT ep.*, COALESCE(pe.embedding, ep.synthetic_embedding) AS active_embedding
                        FROM eligible_passages AS ep
                        LEFT JOIN research_v1.passage_embeddings AS pe
                          ON pe.document_id = ep.document_id
                         AND pe.passage_id = ep.passage_id
                         AND pe.vector_version = %s
                        WHERE pe.embedding IS NOT NULL OR ep.vector_version = %s
                    )
                    SELECT {columns} FROM eligible_vectors
                    ORDER BY active_embedding <=> %s::public.vector, {tie_break}
                    LIMIT %s
                    """,
                    (*params, vector_version, vector_version, vector_value, limit),
                )
            else:
                cur.execute(
                    filters + f""",
                    eligible_vectors AS MATERIALIZED (
                        SELECT * FROM eligible_passages WHERE vector_version = %s
                    )
                    SELECT {columns} FROM eligible_vectors
                    ORDER BY synthetic_embedding <=> %s::vector, {tie_break}
                    LIMIT %s
                    """,
                    (*params, SYNTHETIC_VECTOR_VERSION, vector_value, limit),
                )
            rows["vector_rank"] = cur.fetchall()

    # Reciprocal-rank fusion keeps scores from the two engines comparable.
    for method, matches in rows.items():
        for rank, row in enumerate(matches, start=1):
            identity = tuple(row[name] for name in key)
            if identity not in merged:
                merged[identity] = {
                    name: value.isoformat() if isinstance(value, datetime) else value
                    for name, value in row.items()
                }
                merged[identity].update(text_rank=None, vector_rank=None, score=0.0)
            entry = merged[identity]
            entry[method] = rank
            entry["score"] += 1.0 / (60 + rank)
    ordered = sorted(merged, key=lambda identity: (-merged[identity]["score"], identity))
    return [merged[identity] for identity in ordered[:limit]]


def expand_dated_supplier_issuers(
    conn: psycopg.Connection,
    *,
    seed_issuers: Sequence[str],
    cutoff: datetime,
    max_hops: int = 3,
) -> tuple[str, ...]:
    """Traverse pre-cutoff supplier/customer company links with cycle termination."""
    cutoff_utc = _timestamp(cutoff)
    cutoff_ist_date = cutoff_utc.astimezone(ZoneInfo("Asia/Kolkata")).date()
    rows = conn.execute(
        """
        SELECT record
        FROM research_v1.exposure_relationships
        WHERE published_at < %s
          AND received_at < %s
          AND available_from < %s
          AND effective_from <= %s
          AND (effective_until IS NULL OR effective_until > %s)
        ORDER BY source_id, event_id, revision ASC
        """,
        (cutoff_utc, cutoff_utc, cutoff_utc, cutoff_ist_date, cutoff_ist_date),
    ).fetchall()

    latest_by_edge: dict[tuple[str, str], dict] = {}
    for (raw_rec,) in rows:
        rec = raw_rec if isinstance(raw_rec, dict) else json.loads(raw_rec)
        latest_by_edge[(str(rec.get("source_id")), str(rec.get("origin_id")))] = rec

    adjacency: dict[str, set[str]] = {}
    for rec in latest_by_edge.values():
        src = rec.get("source_node", {})
        tgt = rec.get("target_node", {})
        if src.get("kind") == "company" and tgt.get("kind") == "company":
            s_id = str(src["node_id"])
            t_id = str(tgt["node_id"])
            adjacency.setdefault(s_id, set()).add(t_id)
            adjacency.setdefault(t_id, set()).add(s_id)

    visited: list[str] = []
    seen: set[str] = set()
    frontier: list[str] = []
    for item in seed_issuers:
        if item and item not in seen:
            seen.add(item)
            visited.append(item)
            frontier.append(item)

    for _ in range(max(0, max_hops)):
        if not frontier:
            break
        next_frontier: list[str] = []
        for node in frontier:
            for nbr in sorted(adjacency.get(node, ())):
                if nbr not in seen:
                    seen.add(nbr)
                    visited.append(nbr)
                    next_frontier.append(nbr)
        frontier = next_frontier
    return tuple(visited)


def _research_passages(
    conn: psycopg.Connection, request: ResearchRunRequest, issuer_ids: list[str],
    query: str, vector: Sequence[float] | None, limit: int,
    *, data_class: str = "fictional", vector_version: str = SYNTHETIC_VECTOR_VERSION,
    vector_model_id: str = SYNTHETIC_VECTOR_VERSION,
    expand_supplier_graph: bool = False,
    ageing_half_life_days: float | None = None,
    active_regime: str | None = None,
) -> list[dict]:
    if data_class not in ("fictional", "historical"):
        raise ValueError("Unsupported evidence data_class.")
    expected_dims = 3
    if vector is not None:
        model_row = conn.execute(
            "SELECT dimensions, model_id FROM research_v1.vector_models WHERE vector_version = %s",
            (vector_version,),
        ).fetchone()
        if model_row is None:
            raise ValueError(f"Unknown vector_version: {vector_version}.")
        expected_dims = int(model_row[0])
        if model_row[1] != vector_model_id:
            raise ValueError("Query model does not match the registered vector space.")
    elif vector_version != SYNTHETIC_VECTOR_VERSION or vector_model_id != SYNTHETIC_VECTOR_VERSION:
        raise ValueError("A selected vector space requires a query vector; no text-only fallback.")
    vector_value = _validate_search(query, vector, limit, expected_dims=expected_dims)
    cutoff = _timestamp(request.cutoff)
    effective_issuers = (
        list(expand_dated_supplier_issuers(conn, seed_issuers=issuer_ids, cutoff=cutoff))
        if expand_supplier_graph
        else list(dict.fromkeys(issuer_ids))
    )
    params = (
        request.batch_id, data_class, request.experiment_id, request.experiment_id, request.book_id,
        request.horizon, effective_issuers, cutoff, cutoff, cutoff, cutoff,
    )
    columns = """
        scope, issuer_id, evidence_id, revision_id, passage_id, granularity, scope_level, heading,
        passage, document_sha256, evidence_type, published_at, received_at, available_from, settled_at,
        source_id, authorization_id, ingestion_revision_sha256, permitted_uses, prohibited_uses
    """
    # Within this batch there is at most one eligible owner of each scope.
    matches = _rank_passages(
        conn, _RESEARCH_FILTERS, params, columns, ("passage_id", "scope", "revision_id"),
        query, vector_value, limit,
        vector_version=vector_version, use_passage_embeddings=True,
    )
    for match in matches:
        if match["vector_rank"] is not None:
            match.update(vector_version=vector_version, vector_model_id=vector_model_id)
        if ageing_half_life_days is not None and ageing_half_life_days > 0:
            avail_dt = datetime.fromisoformat(str(match["available_from"]))
            age_days = max(0.0, (cutoff - avail_dt.astimezone(timezone.utc)).total_seconds() / 86400.0)
            match["score"] = float(match["score"]) * (0.5 ** (age_days / ageing_half_life_days))
        if active_regime:
            reg_token = active_regime.strip().lower()
            text_blob = f"{match.get('heading', '')} {match.get('passage', '')}".lower()
            if reg_token and reg_token in text_blob:
                match["score"] = float(match["score"]) * 1.15
    if ageing_half_life_days is not None or active_regime:
        matches.sort(key=lambda m: (-float(m["score"]), m["passage_id"], m["scope"], m["revision_id"]))
    return matches


def retrieve_separated_research(
    conn: psycopg.Connection,
    request: ResearchRunRequest,
    issuer_ids: list[str],
    query: str,
    *,
    vector: Sequence[float] | None = None,
    limit: int = 10,
    data_class: str = "fictional",
    expand_supplier_graph: bool = False,
    ageing_half_life_days: float | None = None,
    active_regime: str | None = None,
) -> dict[str, object]:
    """Return verified pre-cutoff passages strictly separated from unverified human_leads."""
    cutoff = _timestamp(request.cutoff)
    traversed = (
        expand_dated_supplier_issuers(conn, seed_issuers=issuer_ids, cutoff=cutoff)
        if expand_supplier_graph
        else tuple(dict.fromkeys(issuer_ids))
    )
    verified = _research_passages(
        conn,
        request,
        list(traversed),
        query,
        vector,
        limit,
        data_class=data_class,
        expand_supplier_graph=False,
        ageing_half_life_days=ageing_half_life_days,
        active_regime=active_regime,
    )
    has_leads = conn.execute("SELECT to_regclass('research_v1.human_leads')").fetchone()[0] is not None
    leads: list[dict] = []
    if has_leads and query.strip():
        lead_rows = conn.execute(
            """
            SELECT lead_id, origin, author, trust_level, verdict, prompt, as_of
            FROM research_v1.human_leads
            WHERE as_of <= %s
              AND to_tsvector('english', prompt) @@ plainto_tsquery('english', %s)
            ORDER BY as_of DESC, lead_id ASC
            LIMIT %s
            """,
            (cutoff, query, limit),
        ).fetchall()
        leads = [
            {
                "lead_id": r[0],
                "origin": r[1],
                "author": r[2],
                "trust_level": r[3],
                "verdict": r[4],
                "prompt": r[5],
                "as_of": r[6].isoformat(),
            }
            for r in lead_rows
        ]
    return {
        "verified_passages": verified,
        "unverified_leads": leads,
        "traversed_issuers": list(traversed),
    }


def search_evidence(
    reader_dsn: str,
    query: str,
    as_of: datetime,
    *,
    issuer_id: str,
    trading_horizon: str,
    role: str = "paper_analyst",
    evidence_id: str | None = None,
    vector: Sequence[float] | None = None,
    limit: int = 10,
) -> list[dict[str, object]]:
    """Search eligible local evidence with PostgreSQL full-text and optional pgvector."""
    import psycopg

    vector_value = _validate_search(query, vector, limit)
    cutoff = _timestamp(as_of)
    common = (
        role, issuer_id, trading_horizon, evidence_id, evidence_id,
        cutoff, cutoff, cutoff, cutoff,
    )
    select_columns = """
        passage_id, evidence_id, revision_id, source_path, title,
        heading, passage, published_at, received_at, available_from,
        issuer_id, trading_horizon, vector_version
    """
    with psycopg.connect(reader_dsn) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        return _rank_passages(
            conn, _BASE_FILTERS, common, select_columns, ("passage_id",), query, vector_value, limit,
        )
