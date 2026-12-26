"""Shadow advisory findings persisted apart from canonical scanner rankings and paper portfolios."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
import re
from typing import Literal

import psycopg
from psycopg.types.json import Jsonb

from .event_journal import MarketEvent
from .evidence_records import EvidenceRevision, Filing
from .exposure_graph import ExposureReport
from .market import Security, market_digest, market_json
from .research_context import SUPPLEMENTAL_BRANCHES
from .research_contracts import Digest, FrozenRun, Identifier, Text, _Record
from .research_pool import Database, transaction
from .simulator import IdempotencyConflictError, ValidationError
from .specialists import Finding

EffectDirection = Literal["tailwind", "headwind", "mixed_competing", "ambiguous", "neutral"]


def _is_opposing(first: EffectDirection | None, second: EffectDirection) -> bool:
    if first is None or first == second:
        return False
    return {first, second} == {"tailwind", "headwind"} or (
        first in ("tailwind", "headwind") and second == "mixed_competing"
    )


class SubjectOutlook(_Record):
    subject: Identifier
    issuer: Text
    sector: Text
    apparent_direction: EffectDirection
    prior_direction: EffectDirection | None = None
    direction_reversed: bool = False
    disagreement_reasons: tuple[Text, ...] = ()
    evidence_refs: tuple[str, ...]
    unknowns: tuple[Text, ...] = ()
    summary: Text


class AdvisoryAssessment(_Record):
    version: Literal["advisory-assessment.v1"] = "advisory-assessment.v1"
    data_class: Literal["fictional"] = "fictional"
    policy_status: Literal["shadow_advisory_only"] = "shadow_advisory_only"
    assessment_id: Digest
    experiment_id: Identifier
    book_id: Identifier
    run_id: Identifier
    cutoff: datetime
    snapshot_hash: Digest
    canonical_decision_id: Digest
    config_version: Identifier
    model_version: Identifier
    evidence_digest: Digest
    supersedes_assessment_id: Digest | None = None
    target_sector: Text
    sector_effect_direction: EffectDirection
    prior_sector_direction: EffectDirection | None = None
    outlook_reversed: bool
    disagreements: tuple[Text, ...]
    outlooks: tuple[SubjectOutlook, ...]
    supplemental_packets: tuple[dict, ...] = ()


def build_advisory_assessment(
    run: FrozenRun,
    *,
    exposure_report: ExposureReport,
    supplemental_findings: tuple[Finding, ...] = (),
    prior_assessment: AdvisoryAssessment | None = None,
    baseline_assessment: AdvisoryAssessment | None = None,
    config_version: str = "shadow-advisory.v1",
    target_sector: str | None = None,
) -> AdvisoryAssessment:
    """Construct an immutable shadow explanation bound to its cutoff, run, config and evidence."""
    if run.manifest.data_class != "fictional" or exposure_report.data_class != "fictional":
        raise ValidationError("Advisory assessments require fictional inputs.")
    if exposure_report.snapshot_hash != run.snapshot_hash:
        raise ValidationError("ExposureReport snapshot_hash must match FrozenRun snapshot_hash.")
    if exposure_report.cutoff < run.request.cutoff:
        raise ValidationError("Advisory cutoff cannot precede the run cutoff.")

    if prior_assessment is not None:
        if (
            prior_assessment.experiment_id != run.request.experiment_id
            or prior_assessment.book_id != run.request.book_id
            or prior_assessment.run_id != run.request.run_id
            or prior_assessment.snapshot_hash != run.snapshot_hash
        ):
            raise ValidationError("Prior assessment belongs to a different run or snapshot.")
        if exposure_report.cutoff < prior_assessment.cutoff:
            raise ValidationError("Follow-up advisory cutoff cannot precede prior assessment cutoff.")

    if baseline_assessment is not None:
        if (
            baseline_assessment.experiment_id != run.request.experiment_id
            or baseline_assessment.book_id != run.request.book_id
            or baseline_assessment.run_id != run.request.run_id
            or baseline_assessment.snapshot_hash != run.snapshot_hash
        ):
            raise ValidationError("Baseline assessment belongs to a different run or snapshot.")
        if exposure_report.cutoff < baseline_assessment.cutoff:
            raise ValidationError("Follow-up advisory cutoff cannot precede baseline assessment cutoff.")

    supp_serialized = []
    supp_by_subject: dict[str, list[Finding]] = {}
    for pkt in sorted(supplemental_findings, key=lambda f: (f.subject, f.role, f.attempt)):
        if pkt.run != run:
            raise ValidationError("Supplemental finding does not belong to this FrozenRun.")
        if pkt.role in SUPPLEMENTAL_BRANCHES:
            supp_serialized.append(pkt.model_dump(mode="json", exclude={"run"}))
            supp_by_subject.setdefault(pkt.subject, []).append(pkt)

    prior_by_subject = (
        {o.subject: o for o in prior_assessment.outlooks}
        if prior_assessment is not None else {}
    )
    baseline_by_subject = (
        {o.subject: o for o in baseline_assessment.outlooks}
        if baseline_assessment is not None else {}
    )
    use_baseline = (
        prior_assessment is not None
        and prior_assessment.sector_effect_direction == "neutral"
        and baseline_assessment is not None
    )

    outlooks: list[SubjectOutlook] = []
    disagreements: list[str] = list(exposure_report.conflicting_evidence)

    sector_counts: Counter[str] = Counter()
    sector_dirs: dict[str, list[EffectDirection]] = {}

    for imp in exposure_report.impacts:
        sector_counts[imp.industry] += 1
        app_dir: EffectDirection = imp.hypothesis.net_direction
        sector_dirs.setdefault(imp.industry, []).append(app_dir)

        prior_sub = prior_by_subject.get(imp.code)
        prior_dir = prior_sub.apparent_direction if prior_sub is not None else None
        rev_flag = _is_opposing(prior_dir, app_dir)
        sub_disagreements: list[str] = []
        if rev_flag and prior_assessment is not None:
            msg = (
                f"{imp.code} ({imp.issuer}) outlook changed from {prior_dir} "
                f"(as of {prior_assessment.cutoff.isoformat()}) to {app_dir}."
            )
            sub_disagreements.append(msg)
            disagreements.append(msg)
        elif use_baseline and baseline_assessment is not None:
            base_sub = baseline_by_subject.get(imp.code)
            if base_sub is not None and _is_opposing(base_sub.apparent_direction, app_dir):
                rev_flag = True
                msg = (
                    f"{imp.code} ({imp.issuer}) outlook reversed from {base_sub.apparent_direction} "
                    f"(as of {baseline_assessment.cutoff.isoformat()}) to {app_dir}."
                )
                sub_disagreements.append(msg)
                disagreements.append(msg)
        if imp.hypothesis.contrary_pathways:
            c_msg = f"{imp.code} ({imp.issuer}) has competing tailwind and headwind pathways."
            sub_disagreements.append(c_msg)
            disagreements.append(c_msg)

        for s_pkt in supp_by_subject.get(imp.code, ()):
            if s_pkt.objections:
                o_msg = f"{imp.code}/{s_pkt.role} addressed counterexamples: {', '.join(s_pkt.objections)}"
                sub_disagreements.append(o_msg)
                disagreements.append(o_msg)

        outlooks.append(SubjectOutlook(
            subject=imp.code,
            issuer=imp.issuer,
            sector=imp.industry,
            apparent_direction=app_dir,
            prior_direction=prior_dir,
            direction_reversed=rev_flag,
            disagreement_reasons=tuple(dict.fromkeys(sub_disagreements)),
            evidence_refs=imp.unique_evidence_refs,
            unknowns=imp.unknowns,
            summary=imp.hypothesis.summary,
        ))

    chosen_sector = target_sector or (
        prior_assessment.target_sector
        if prior_assessment is not None
        else (sector_counts.most_common(1)[0][0] if sector_counts else "ALL")
    )
    dirs_in_sector = set(sector_dirs.get(chosen_sector, []))
    if not dirs_in_sector:
        sec_dir: EffectDirection = "neutral"
    elif "tailwind" in dirs_in_sector and "headwind" in dirs_in_sector:
        sec_dir = "mixed_competing"
    elif len(dirs_in_sector) == 1:
        sec_dir = next(iter(dirs_in_sector))
    else:
        sec_dir = "ambiguous"

    prior_sec_dir = prior_assessment.sector_effect_direction if prior_assessment is not None else None
    base_sec_reversed = (
        use_baseline
        and baseline_assessment is not None
        and _is_opposing(baseline_assessment.sector_effect_direction, sec_dir)
    )
    sec_reversed = (
        _is_opposing(prior_sec_dir, sec_dir)
        or base_sec_reversed
        or any(o.direction_reversed for o in outlooks)
    )
    if _is_opposing(prior_sec_dir, sec_dir) and prior_assessment is not None:
        disagreements.insert(
            0,
            f"Sector {chosen_sector} outlook reversed from {prior_sec_dir} "
            f"(as of {prior_assessment.cutoff.isoformat()}) to {sec_dir}.",
        )
    elif base_sec_reversed and baseline_assessment is not None:
        disagreements.insert(
            0,
            f"Sector {chosen_sector} outlook reversed from {baseline_assessment.sector_effect_direction} "
            f"(as of {baseline_assessment.cutoff.isoformat()}) to {sec_dir}.",
        )

    ev_digest_inputs: tuple = (
        (
            exposure_report.report_id,
            supp_serialized,
            prior_assessment.assessment_id if prior_assessment is not None else None,
        )
        if baseline_assessment is None
        else (
            exposure_report.report_id,
            supp_serialized,
            prior_assessment.assessment_id if prior_assessment is not None else None,
            baseline_assessment.assessment_id,
        )
    )
    ev_digest = market_digest(ev_digest_inputs)
    cutoff_utc = exposure_report.cutoff.astimezone(UTC)
    assessment_id = market_digest((
        "advisory-assessment-id.v1",
        run.request.experiment_id,
        run.request.book_id,
        run.request.run_id,
        cutoff_utc.isoformat(),
        run.snapshot_hash,
        config_version,
        run.model_version,
        ev_digest,
    ))

    return AdvisoryAssessment(
        assessment_id=assessment_id,
        experiment_id=run.request.experiment_id,
        book_id=run.request.book_id,
        run_id=run.request.run_id,
        cutoff=exposure_report.cutoff,
        snapshot_hash=run.snapshot_hash,
        canonical_decision_id=run.screen_id,
        config_version=config_version,
        model_version=run.model_version,
        evidence_digest=ev_digest,
        supersedes_assessment_id=prior_assessment.assessment_id if prior_assessment is not None else None,
        target_sector=chosen_sector,
        sector_effect_direction=sec_dir,
        prior_sector_direction=prior_sec_dir,
        outlook_reversed=sec_reversed,
        disagreements=tuple(dict.fromkeys(disagreements)),
        outlooks=tuple(outlooks),
        supplemental_packets=tuple(supp_serialized),
    )


def build_disclosure_assessment(
    run: FrozenRun, *, event: MarketEvent, security: Security,
    cutoff: datetime, journal_snapshot_id: str, event_id: str, citation: str,
    config_version: str, prior: AdvisoryAssessment | None = None,
) -> AdvisoryAssessment:
    """Interpret only the registered fictional guidance format, not arbitrary prose."""
    req = run.request
    delivery = event.payload
    if not isinstance(delivery, EvidenceRevision) or not isinstance(delivery.data, Filing):
        raise ValidationError("Expected a company filing.")
    match = re.fullmatch(r"Passenger growth guidance: ([+-]\d+)%\.", delivery.data.text)
    if (not match or run.manifest.data_class != "fictional" or cutoff < req.cutoff
            or delivery.available_from >= cutoff or delivery.data.issuer != security.issuer
            or event.affected_ids != (security.code,)):
        raise ValidationError("Invalid disclosure evidence or cutoff.")
    if prior and (
        (prior.experiment_id, prior.book_id, prior.run_id) != (req.experiment_id, req.book_id, req.run_id)
        or prior.snapshot_hash != run.snapshot_hash or prior.cutoff >= cutoff
        or len(prior.outlooks) != 1 or prior.outlooks[0].subject != security.code
    ):
        raise ValidationError("Disclosure correction must follow the same issuer and frozen run.")
    growth = Decimal(match[1])
    direction: EffectDirection = "tailwind" if growth > 0 else "headwind" if growth < 0 else "neutral"
    previous = prior.outlooks[0].apparent_direction if prior else None
    reversed_view = _is_opposing(previous, direction)
    conflicts = (
        (f"{security.issuer} guidance revision {delivery.revision} contradicts "
         f"revision {delivery.revision - 1}: {previous} to {direction}.",)
        if reversed_view else ()
    )
    outlook = SubjectOutlook(
        subject=security.code, issuer=security.issuer, sector=security.industry,
        apparent_direction=direction, prior_direction=previous, direction_reversed=reversed_view,
        disagreement_reasons=conflicts, evidence_refs=(citation, event_id, event.content_hash),
        summary=f"Passenger growth guidance: {growth:+}%. Not a share-price forecast.",
        unknowns=("Profitability and share-price impact unknown.",),
    )
    predecessor = prior.assessment_id if prior else None
    digest = market_digest(("disclosure.v1", journal_snapshot_id, outlook.model_dump(mode="json"), predecessor))
    return AdvisoryAssessment(
        assessment_id=market_digest(("advisory-assessment-id.v1", req.experiment_id, req.book_id,
                                     req.run_id, cutoff.astimezone(UTC).isoformat(), run.snapshot_hash,
                                     config_version, run.model_version, digest)),
        experiment_id=req.experiment_id, book_id=req.book_id, run_id=req.run_id, cutoff=cutoff,
        snapshot_hash=run.snapshot_hash, canonical_decision_id=run.screen_id, config_version=config_version,
        model_version=run.model_version, evidence_digest=digest, supersedes_assessment_id=predecessor,
        target_sector=security.industry, sector_effect_direction="neutral", outlook_reversed=reversed_view,
        disagreements=conflicts, outlooks=(outlook,),
    )


def build_neutral_advisory_assessment(
    run: FrozenRun,
    *,
    cutoff: datetime,
    journal_snapshot_id: str,
    observation_event_id: str,
    observation_revision: int,
    supplemental_findings: tuple[Finding, ...] = (),
    prior_assessment: AdvisoryAssessment | None = None,
    config_version: str = "shadow-advisory.v1",
    target_sector: str = "Passenger airlines",
) -> AdvisoryAssessment:
    """Construct a deterministic neutral shadow assessment for a flat (0% change) event window."""
    if run.manifest.data_class != "fictional":
        raise ValidationError("Advisory assessments require fictional inputs.")
    if cutoff.tzinfo is None or cutoff.utcoffset() is None:
        raise ValidationError("Advisory cutoff requires an explicit timezone.")
    if cutoff < run.request.cutoff:
        raise ValidationError("Advisory cutoff cannot precede the run cutoff.")
    if not journal_snapshot_id or not observation_event_id or observation_revision < 1:
        raise ValidationError("Neutral advisory assessment requires valid journal provenance.")

    if prior_assessment is not None:
        if (
            prior_assessment.experiment_id != run.request.experiment_id
            or prior_assessment.book_id != run.request.book_id
            or prior_assessment.run_id != run.request.run_id
            or prior_assessment.snapshot_hash != run.snapshot_hash
        ):
            raise ValidationError("Prior assessment belongs to a different run or snapshot.")
        if cutoff < prior_assessment.cutoff:
            raise ValidationError("Follow-up advisory cutoff cannot precede prior assessment cutoff.")

    supp_serialized = []
    for pkt in sorted(supplemental_findings, key=lambda f: (f.subject, f.role, f.attempt)):
        if pkt.run != run:
            raise ValidationError("Supplemental finding does not belong to this FrozenRun.")
        if pkt.role in SUPPLEMENTAL_BRANCHES:
            supp_serialized.append(pkt.model_dump(mode="json", exclude={"run"}))

    chosen_sector = target_sector or (
        prior_assessment.target_sector if prior_assessment is not None else "Passenger airlines"
    )
    prior_sec_dir = prior_assessment.sector_effect_direction if prior_assessment is not None else None
    ev_digest = market_digest((
        "neutral-advisory-evidence.v1",
        journal_snapshot_id,
        observation_event_id,
        observation_revision,
        supp_serialized,
        prior_assessment.assessment_id if prior_assessment is not None else None,
    ))
    cutoff_utc = cutoff.astimezone(UTC)
    assessment_id = market_digest((
        "advisory-assessment-id.v1",
        run.request.experiment_id,
        run.request.book_id,
        run.request.run_id,
        cutoff_utc.isoformat(),
        run.snapshot_hash,
        config_version,
        run.model_version,
        ev_digest,
    ))

    return AdvisoryAssessment(
        assessment_id=assessment_id,
        experiment_id=run.request.experiment_id,
        book_id=run.request.book_id,
        run_id=run.request.run_id,
        cutoff=cutoff,
        snapshot_hash=run.snapshot_hash,
        canonical_decision_id=run.screen_id,
        config_version=config_version,
        model_version=run.model_version,
        evidence_digest=ev_digest,
        supersedes_assessment_id=prior_assessment.assessment_id if prior_assessment is not None else None,
        target_sector=chosen_sector,
        sector_effect_direction="neutral",
        prior_sector_direction=prior_sec_dir,
        outlook_reversed=False,
        disagreements=("No directional shock relative to registered reference (0% change).",),
        outlooks=(),
        supplemental_packets=tuple(supp_serialized),
    )


def append_advisory_assessment_in(
    conn: psycopg.Connection,
    assessment: AdvisoryAssessment,
) -> tuple[AdvisoryAssessment, Literal["inserted", "duplicate"]]:
    """Persist an advisory assessment idempotently inside a caller-managed transaction."""
    verified = AdvisoryAssessment.model_validate_json(assessment.model_dump_json())
    conn.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (verified.assessment_id,),
    )
    existing = conn.execute(
        "SELECT assessment FROM research_v1.advisory_assessments WHERE assessment_id = %s",
        (verified.assessment_id,),
    ).fetchone()
    if existing is not None:
        saved = AdvisoryAssessment.model_validate_json(market_json(existing[0]))
        if saved != verified:
            raise IdempotencyConflictError("Conflicting advisory assessment under existing assessment_id.")
        return saved, "duplicate"

    try:
        conn.execute(
            """
            INSERT INTO research_v1.advisory_assessments (
                assessment_id, experiment_id, book_id, run_id, cutoff,
                snapshot_hash, canonical_decision_id, config_version, model_version,
                evidence_digest, supersedes_assessment_id, assessment
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                verified.assessment_id,
                verified.experiment_id,
                verified.book_id,
                verified.run_id,
                verified.cutoff.astimezone(UTC),
                verified.snapshot_hash,
                verified.canonical_decision_id,
                verified.config_version,
                verified.model_version,
                verified.evidence_digest,
                verified.supersedes_assessment_id,
                Jsonb(verified.model_dump(mode="json")),
            ),
        )
    except psycopg.errors.UniqueViolation as exc:
        raise IdempotencyConflictError("Conflicting advisory assessment under existing assessment_id.") from exc
    return verified, "inserted"


def append_advisory_assessment(
    dsn: Database,
    assessment: AdvisoryAssessment,
) -> tuple[AdvisoryAssessment, Literal["inserted", "duplicate"]]:
    """Persist an advisory assessment idempotently without touching decisions or portfolio tables."""
    with transaction(dsn) as conn:
        return append_advisory_assessment_in(conn, assessment)


def read_advisory_assessments(
    reader_dsn: Database,
    *,
    experiment_id: str,
    book_id: str,
    run_id: str | None = None,
    until: datetime | None = None,
) -> tuple[AdvisoryAssessment, ...]:
    """Read saved shadow assessments up to an optional cutoff without mutating state."""
    if until is not None and (until.tzinfo is None or until.utcoffset() is None):
        raise ValidationError("Advisory `until` filter requires a timezone.")
    until_utc = until.astimezone(UTC) if until is not None else None
    with transaction(reader_dsn, read_only=True) as conn:
        rows = conn.execute(
            """
            SELECT assessment_id, assessment
            FROM research_v1.advisory_assessments
            WHERE experiment_id = %s AND book_id = %s
              AND (%s::text IS NULL OR run_id = %s)
              AND (%s::timestamptz IS NULL OR cutoff <= %s)
            ORDER BY cutoff, recorded_at, assessment_id
            """,
            (experiment_id, book_id, run_id, run_id, until_utc, until_utc),
        ).fetchall()
    result: list[AdvisoryAssessment] = []
    for a_id, payload in rows:
        item = AdvisoryAssessment.model_validate_json(market_json(payload))
        if item.assessment_id != a_id:
            raise IdempotencyConflictError("Stored advisory assessment differs from its assessment_id.")
        result.append(item)
    return tuple(result)
