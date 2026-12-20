"""Dated, local evidence for server-declared fictional research scenarios."""

from collections.abc import Iterable
from datetime import UTC, datetime
from itertools import pairwise
from typing import NamedTuple

import psycopg

from .market import Listing
from .research_contracts import SCENARIOS, ReadinessCheck, SourceRequirement
from .research_pool import Database, transaction
from .simulator import ValidationError


# Candidates are not enabled connectors. Never infer their health from a fixture.
SOURCE_GROUPS = (
    ("prices", "market", ("Licensed price feed",), "intraday or daily"),
    ("listing_lifecycle", "market", ("NSE", "BSE"), "daily and on change"),
    ("financials", "company", ("NSE XBRL", "BSE XBRL"), "on filing"),
    ("announcements_news", "company", ("NSE", "BSE", "Licensed news"), "on release"),
    ("ownership", "company", ("NSE", "BSE"), "on disclosure"),
    ("flows", "participants", ("NSDL", "Exchange reports"), "provisional and final"),
    ("domestic_macro", "macro", ("RBI", "FBIL", "MoSPI"), "on release"),
    ("global_macro", "macro", ("Federal Reserve", "EIA"), "on release"),
)


class _Sample(NamedTuple):
    source: str
    adapter: str
    observed: datetime
    auth: str
    permission: str
    configured: bool | None
    coverage: str
    failure: str | None
    receipt: datetime | None
    cadence: int
    limit: int
    stored: bool

    @property
    def allowed(self) -> bool:
        return (not self.failure and self.configured is True and self.permission == "permitted"
                and self.auth in ("authenticated", "not_required"))


def source_inventory(dsn: Database, *, at: datetime | None = None) -> dict:
    """Report local observations and matched journal deliveries, never probe providers."""
    now = at if at is not None else datetime.now(UTC)
    if now.utcoffset() is None:
        raise ValidationError("Source inventory requires a timezone-aware clock.")
    with transaction(dsn, read_only=True) as conn:
        rows = conn.execute("""
            WITH samples AS (
                SELECT o.*, row_number() OVER (
                    PARTITION BY source_id, adapter_version ORDER BY observed_at DESC
                ) AS n
                FROM research_v1.readiness_observations o
                WHERE data_class='fictional' AND purpose='paper' AND destination='local'
                  AND observed_at <= %s
            )
            SELECT s.source_id, s.adapter_version, s.observed_at, s.authentication, s.permission,
                   s.configured, s.coverage, s.failure_category, s.last_valid_receipt_at,
                   s.expected_cadence_seconds, s.max_age_seconds,
                   (SELECT count(*) = 1 FROM research_v1.market_events e
                    WHERE e.event_id=s.source_ref AND e.source_id=s.source_id
                      AND e.received_at=s.last_valid_receipt_at AND e.available_from <= s.observed_at
                      AND NOT EXISTS (SELECT 1 FROM research_v1.market_events other
                                      WHERE other.event_id=e.event_id AND other.content_hash<>e.content_hash))
            FROM samples s WHERE n <= 100
            ORDER BY s.source_id, s.adapter_version, s.observed_at
        """, (now,)).fetchall()
    streams: dict[tuple[str, str], list[_Sample]] = {}
    for row in rows:
        sample = _Sample(*row)
        streams.setdefault((sample.source, sample.adapter), []).append(sample)
    sources = []
    for (source, adapter), samples in streams.items():
        latest = samples[-1]
        deliveries = [(r.receipt, r.cadence) for r in samples if r.stored and r.receipt is not None]
        last = deliveries[-1][0] if deliveries else None
        gaps = sum(not 0 <= (b - a).total_seconds() <= cadence
                   for (a, cadence), (b, _) in pairwise(deliveries))
        age = (now - last).total_seconds() if last is not None else None
        fresh = "unknown" if age is None else "stale" if age >= latest.limit else "fresh"
        continuity = "insufficient_evidence"
        if not latest.allowed:
            continuity = "blocked"
        elif gaps or latest.coverage != "complete" or (age is not None and (age > latest.cadence or age >= latest.limit)):
            continuity = "gap"
        elif len({stamp for stamp, _ in deliveries}) >= 2 and all(
            r.stored and r.allowed and r.coverage == "complete" for r in samples
        ):
            continuity = "on_cadence"
        sources.append(dict(source_id=source, adapter_version=adapter, observed_at=latest.observed,
                            configured=latest.configured, authentication=latest.auth, permission=latest.permission,
                            coverage=latest.coverage, failure_category=latest.failure, last_valid_receipt_at=latest.receipt,
                            latest_storage_matched=latest.stored, last_matched_receipt_at=last,
                            expected_cadence_seconds=latest.cadence, max_age_seconds=latest.limit,
                            freshness=fresh, gap_intervals=gaps, samples=len(samples), continuity=continuity))
    return {"evaluated_at": now, "data_class": "fictional", "purpose": "paper", "destination": "local",
            "provider_access": "unverified", "groups": [
                dict(group=group, family=family, candidates=candidates, cadence=cadence)
                for group, family, candidates, cadence in SOURCE_GROUPS
            ], "sources": sources}


def _latest(conn: psycopg.Connection, requirement: SourceRequirement, at: datetime,
            before_cutoff: bool) -> ReadinessCheck:
    row = conn.execute("""
        SELECT observed_at, source_ref, configured, authentication, permission,
               COALESCE(last_valid_receipt_at, max(last_valid_receipt_at) OVER ()),
               expected_cadence_seconds, max_age_seconds, coverage, failure_category
        FROM research_v1.readiness_observations
        WHERE source_id = %(source_id)s AND adapter_version = %(adapter_version)s
          AND data_class = %(data_class)s AND purpose = %(purpose)s AND destination = %(destination)s
          AND observed_at <= %(at)s AND (NOT %(strict)s OR observed_at < %(at)s)
        ORDER BY observed_at DESC LIMIT 1
    """, {**requirement.model_dump(), "at": at, "strict": before_cutoff}).fetchall()
    if not row:
        return ReadinessCheck(requirement=requirement, evaluated_at=at)
    observed, ref, configured, auth, permission, receipt, cadence, limit, coverage, failure = row[0]
    return ReadinessCheck(
        requirement=requirement, evaluated_at=at, observed_at=observed, source_ref=ref,
        configured=configured, authentication=auth, permission=permission, last_valid_receipt_at=receipt,
        expected_cadence_seconds=cadence, max_age_seconds=limit, coverage=coverage, failure_category=failure,
    )


def scenario_checks(conn: psycopg.Connection, scenario: str, at: datetime, *,
                    before_cutoff: bool = False) -> tuple[ReadinessCheck, ...]:
    if at.utcoffset() is None:
        raise ValidationError("Readiness requires a timezone-aware clock.")
    return tuple(_latest(conn, requirement, at, before_cutoff) for requirement in SCENARIOS[scenario])


def readiness_summary(check: ReadinessCheck) -> dict:
    receipt = check.last_valid_receipt_at
    age = (check.evaluated_at - receipt).total_seconds() if receipt is not None else None
    freshness = "unknown"
    if age is not None and check.max_age_seconds is not None:
        freshness = "stale" if age >= check.max_age_seconds else "fresh"
    problems = []
    if check.observed_at is None:
        problems.append(("unverified", "No observation recorded"))
    else:
        if check.permission == "denied":
            problems.append(("denied", "Permission denied"))
        if check.failure_category:
            problems.append(("failed", f"Check failed: {check.failure_category}"))
        if check.authentication == "failed":
            problems.append(("failed", "Authentication failed"))
        if check.configured is False:
            problems.append(("unconfigured", "Not configured"))
        if freshness == "stale":
            problems.append(("stale", "Last valid receipt expired"))
        if check.configured is None:
            problems.append(("unverified", "Configuration unknown"))
        if check.authentication == "unknown":
            problems.append(("unverified", "Authentication unknown"))
        if check.permission == "unknown":
            problems.append(("unverified", "Permission unknown"))
        if freshness == "unknown":
            problems.append(("unverified", "Freshness unknown"))
    if check.coverage != "complete":
        problems.append(("unverified", f"{check.coverage.capitalize()} coverage"))

    status = problems[0][0] if problems else "verified"
    return {
        **check.requirement.model_dump(mode="json"),
        **check.model_dump(mode="json", exclude={"requirement", "source_ref"}),
        "status": status, "freshness": freshness, "age_seconds": age,
        "reason": "; ".join(reason for _, reason in problems) or "All scenario checks passed",
        "blocks_entry": check.requirement.required and status != "verified",
    }


def readiness_blocks(checks: tuple[ReadinessCheck, ...], listings: Iterable[Listing]) -> dict[tuple[str, str], str]:
    reasons: dict[str, list[str]] = {}
    for check in checks:
        summary = readiness_summary(check)
        if summary["blocks_entry"]:
            for code in check.requirement.securities:
                reasons.setdefault(code, []).append(f"{check.requirement.source_id}: {summary['reason']}")
    return {(row.security.code, row.venue): "; ".join(reasons[row.security.code])
            for row in listings if row.security.code in reasons}
