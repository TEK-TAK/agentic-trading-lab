"""Two-way Obsidian Secondary Brain bridge (Task 1.4 / MEM-001, RES-001).

- Reads ONLY explicitly selected `vault/human-notes/*.md` files (without modifying them or
  traversing symlinks) into `research_v1.human_leads` as `trust_level='unverified_lead'`.
- Exports permitted company/event `AdvisoryAssessment` briefs and `r2p_review`-approved,
  non-revoked lessons with YAML provenance frontmatter and `[[WikiLinks]]` into
  `vault/agent-knowledge/` without ever re-ingesting exported briefs as primary evidence.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from typing import Any
from zoneinfo import ZoneInfo

from .advisory_findings import AdvisoryAssessment
from .market import market_digest, market_json
from .market_snapshot import SourcePolicy
from .mission_control import LeadQueryRequest, submit_lead_or_explanation
from .research_pool import Database, transaction
from .simulator import ValidationError

_IST = ZoneInfo("Asia/Kolkata")
_SAFE_NOTE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.md$")


def _verify_vault_root(vault_root: Path) -> Path:
    raw = Path(vault_root)
    if raw.is_symlink():
        raise ValidationError("Vault root cannot be a symlink.")
    try:
        resolved = raw.resolve(strict=True)
    except OSError as exc:
        raise ValidationError(f"Vault root directory does not exist: {vault_root}") from exc
    if not resolved.is_dir():
        raise ValidationError(f"Vault root is not a directory: {resolved}")
    return resolved


def _safe_human_note_path(vault_root: Path, relative_name: str) -> tuple[Path, str]:
    root = _verify_vault_root(vault_root)
    human_dir = root / "human-notes"
    if human_dir.is_symlink() or not human_dir.is_dir():
        raise ValidationError("vault/human-notes must be a real directory under vault_root.")
    cleaned = str(relative_name).strip()
    if (
        not cleaned
        or "\\" in cleaned
        or "/" in cleaned
        or ".." in cleaned
        or cleaned.startswith(".")
        or not _SAFE_NOTE_NAME_RE.fullmatch(cleaned)
    ):
        raise ValidationError(f"Unsafe or non-Markdown human note selection: {relative_name!r}.")
    candidate = human_dir / cleaned
    if candidate.is_symlink() or not candidate.is_file():
        raise ValidationError(f"Human note must be a regular non-symlink Markdown file: {cleaned}")
    resolved = candidate.resolve(strict=True)
    if not resolved.is_relative_to(human_dir.resolve(strict=True)):
        raise ValidationError("Human note path escapes vault/human-notes.")
    return resolved, f"vault/human-notes/{cleaned}"


def _ensure_agent_export_dir(vault_root: Path, subdir: str) -> Path:
    root = _verify_vault_root(vault_root)
    agent_root = root / "agent-knowledge"
    if agent_root.exists() and agent_root.is_symlink():
        raise ValidationError("vault/agent-knowledge cannot be a symlink.")
    agent_root.mkdir(parents=True, exist_ok=True)
    target_dir = agent_root / subdir
    if target_dir.exists() and target_dir.is_symlink():
        raise ValidationError(f"vault/agent-knowledge/{subdir} cannot be a symlink.")
    target_dir.mkdir(parents=True, exist_ok=True)
    if not target_dir.resolve(strict=True).is_relative_to(agent_root.resolve(strict=True)):
        raise ValidationError("Agent knowledge export target escapes vault/agent-knowledge.")
    return target_dir


def _atomic_write_if_changed(target: Path, content: str) -> bool:
    if target.exists():
        if target.is_symlink():
            raise ValidationError(f"Refusing to overwrite symlink: {target}")
        if target.read_bytes() == content.encode("utf-8"):
            return False
    encoded = content.encode("utf-8")
    with NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        tmp.write(encoded)
        tmp_name = tmp.name
    os.replace(tmp_name, target)
    return True


def ingest_human_vault_notes(
    dsn: Database,
    *,
    vault_root: Path,
    selected_notes: Sequence[str],
    as_of: datetime,
    author: str = "obsidian_owner",
    mission_id: str | None = None,
    target_issuers: Sequence[str] = (),
    reader_dsn: Database | None = None,
) -> dict[str, Any]:
    """Read only selected `vault/human-notes/*.md` files as attributed unverified leads."""
    if not selected_notes:
        raise ValidationError("Select at least one Markdown note under vault/human-notes.")
    inserted = 0
    reused = 0
    leads: list[dict[str, Any]] = []

    for name in dict.fromkeys(selected_notes):
        note_path, canonical_rel = _safe_human_note_path(vault_root, name)
        before_bytes = note_path.read_bytes()
        text = before_bytes.decode("utf-8-sig").strip()
        if not text:
            raise ValidationError(f"Human note {name!r} is empty.")
        note_sha = sha256(before_bytes).hexdigest()
        res = submit_lead_or_explanation(
            dsn,
            LeadQueryRequest(
                mode="lead",
                mission_id=mission_id,
                origin="obsidian_vault",
                author=author,
                prompt=text[:2000],
                as_of=as_of,
                target_issuers=tuple(target_issuers),
                source_path=f"{canonical_rel}#{note_sha[:12]}",
            ),
            reader_dsn=reader_dsn,
        )
        # Confirm source file remained completely untouched
        if note_path.read_bytes() != before_bytes:
            raise RuntimeError("Human note file was unexpectedly modified during read.")
        if res.get("idempotent_replay"):
            reused += 1
        else:
            inserted += 1
        leads.append(res)

    return {
        "selected_count": len(leads),
        "inserted": inserted,
        "reused": reused,
        "leads": leads,
    }


def _check_export_policy(source_policy: SourcePolicy | None, *, at: datetime) -> None:
    if source_policy is None:
        return
    if source_policy.expires_at is not None and source_policy.expires_at <= at:
        raise PermissionError("Source policy expired; Markdown export denied.")
    if "paper" not in source_policy.permitted_uses or "markdown_prohibited" in source_policy.prohibited_uses:
        raise PermissionError("Source policy does not permit Markdown brief export.")


def export_assessment_briefs(
    reader_dsn: Database,
    *,
    vault_root: Path,
    assessment_id: str,
    source_policy: SourcePolicy | None = None,
    at: datetime | None = None,
) -> dict[str, Any]:
    """Export verified AdvisoryAssessment event and company briefs with YAML provenance and WikiLinks."""
    now_at = at or datetime.now(UTC)
    _check_export_policy(source_policy, at=now_at)

    with transaction(reader_dsn, read_only=True) as conn:
        row = conn.execute(
            "SELECT assessment FROM research_v1.advisory_assessments WHERE assessment_id = %s",
            (assessment_id,),
        ).fetchone()
    if row is None:
        raise ValidationError(f"Unknown AdvisoryAssessment {assessment_id!r}.")
    adv = AdvisoryAssessment.model_validate_json(market_json(row[0]))
    expected_id = market_digest((
        "advisory-assessment-id.v1",
        adv.experiment_id,
        adv.book_id,
        adv.run_id,
        adv.cutoff.astimezone(UTC).isoformat(),
        adv.snapshot_hash,
        adv.config_version,
        adv.model_version,
        adv.evidence_digest,
    ))
    if adv.assessment_id != assessment_id or adv.assessment_id != expected_id:
        raise ValidationError("AdvisoryAssessment digest verification failed.")

    events_dir = _ensure_agent_export_dir(vault_root, "events")
    companies_dir = _ensure_agent_export_dir(vault_root, "companies")

    written_paths: list[str] = []
    unchanged_paths: list[str] = []

    cutoff_ist = adv.cutoff.astimezone(_IST).isoformat()
    company_links = ", ".join(f"[[companies/{o.subject}-{adv.assessment_id[:12]}\\|{o.issuer}]]" for o in adv.outlooks) or "none"
    event_md = "\n".join([
        "---",
        "derived_export: true",
        "primary_evidence: false",
        f"data_class: {adv.data_class}",
        f"policy_status: {adv.policy_status}",
        f"assessment_id: {adv.assessment_id}",
        f"experiment_id: {adv.experiment_id}",
        f"book_id: {adv.book_id}",
        f"run_id: {adv.run_id}",
        f"snapshot_hash: {adv.snapshot_hash}",
        f"evidence_digest: {adv.evidence_digest}",
        f"cutoff_ist: \"{cutoff_ist}\"",
        f"target_sector: \"{adv.target_sector}\"",
        f"sector_effect_direction: {adv.sector_effect_direction}",
        "---",
        f"# Event Assessment · {adv.target_sector} ({adv.sector_effect_direction})",
        "",
        f"- **Assessment ID:** `{adv.assessment_id}`",
        f"- **Cutoff (IST):** `{cutoff_ist}`",
        f"- **Sector Link:** [[sectors/{adv.target_sector}]]",
        f"- **Affected Companies:** {company_links}",
        *(
            ["- **Supersedes:** " + f"[[events/assessment-{adv.supersedes_assessment_id[:16]}]]"]
            if adv.supersedes_assessment_id else []
        ),
        "",
        "## Disagreements & Contradictions",
        *([f"- {d}" for d in adv.disagreements] or ["- None recorded."]),
        "",
    ])
    ev_file = events_dir / f"assessment-{adv.assessment_id[:16]}.md"
    if _atomic_write_if_changed(ev_file, event_md):
        written_paths.append(f"vault/agent-knowledge/events/{ev_file.name}")
    else:
        unchanged_paths.append(f"vault/agent-knowledge/events/{ev_file.name}")

    for out in adv.outlooks:
        refs = ", ".join(f"`{r}`" for r in out.evidence_refs)
        comp_md = "\n".join([
            "---",
            "derived_export: true",
            "primary_evidence: false",
            f"data_class: {adv.data_class}",
            f"policy_status: {adv.policy_status}",
            f"assessment_id: {adv.assessment_id}",
            f"subject: {out.subject}",
            f"issuer: \"{out.issuer}\"",
            f"sector: \"{out.sector}\"",
            f"apparent_direction: {out.apparent_direction}",
            f"cutoff_ist: \"{cutoff_ist}\"",
            "---",
            f"# {out.issuer} (`{out.subject}`) — {out.apparent_direction}",
            "",
            f"- **Parent Event Brief:** [[events/assessment-{adv.assessment_id[:16]}]]",
            f"- **Sector:** [[sectors/{out.sector}]]",
            f"- **Evidence Refs:** {refs}",
            "",
            "## Summary",
            out.summary,
            "",
            "## Unknowns",
            *([f"- {u}" for u in out.unknowns] or ["- None recorded."]),
            "",
        ])
        c_file = companies_dir / f"{out.subject}-{adv.assessment_id[:12]}.md"
        rel_c = f"vault/agent-knowledge/companies/{c_file.name}"
        if _atomic_write_if_changed(c_file, comp_md):
            written_paths.append(rel_c)
        else:
            unchanged_paths.append(rel_c)

    return {
        "assessment_id": adv.assessment_id,
        "written": written_paths,
        "unchanged": unchanged_paths,
    }


def export_approved_lesson(
    reader_dsn: Database,
    *,
    vault_root: Path,
    review_id: str,
    source_policy: SourcePolicy | None = None,
    at: datetime | None = None,
) -> dict[str, Any]:
    """Export only positively r2p_review-approved, non-revoked lessons to vault/agent-knowledge/lessons/."""
    now_at = at or datetime.now(UTC)
    _check_export_policy(source_policy, at=now_at)

    with transaction(reader_dsn, read_only=True) as conn:
        row = conn.execute(
            """
            SELECT d.document_id, d.data_class, d.experiment_id, d.book_id, d.issuer_id,
                   d.available_from, d.document_sha256,
                   COALESCE(tr.recorded_by_role, dr.recorded_by_role) AS reviewer_role,
                   COALESCE(tr.review_origin, dr.review_origin) AS review_origin,
                   EXISTS (
                       SELECT 1 FROM research_v1.review_revocations rr
                       WHERE rr.review_id = %s
                   ) AS revoked,
                   EXISTS (
                       SELECT 1 FROM pg_roles
                       WHERE rolname = 'r2p_review'
                         AND has_table_privilege(oid, 'research_v1.trial_reviews', 'INSERT')
                   ) AS role_sep
            FROM research_v1.evidence_documents d
            LEFT JOIN research_v1.trial_reviews tr ON tr.review_id = d.verified_review_id
            LEFT JOIN research_v1.drift_reviews dr ON dr.review_id = d.verified_review_id
            WHERE d.evidence_type = 'lesson' AND d.verified_review_id = %s
            """,
            (review_id, review_id),
        ).fetchone()
        if row is None:
            raise PermissionError("Only human-approved lesson documents with verified_review_id may be exported.")
        doc_id, data_class, exp_id, book_id, issuer_id, avail_from, doc_sha, rev_role, rev_origin, revoked, role_sep = row
        if revoked or rev_origin != "human_review" or (role_sep and rev_role != "r2p_review"):
            raise PermissionError("Unapproved, demonstration, non-reviewer, or revoked lessons cannot be exported.")
        passages = conn.execute(
            """
            SELECT passage_id, heading, passage
            FROM research_v1.evidence_passages
            WHERE document_id = %s
            ORDER BY passage_id ASC
            """,
            (doc_id,),
        ).fetchall()

    lessons_dir = _ensure_agent_export_dir(vault_root, "lessons")
    avail_ist = avail_from.astimezone(_IST).isoformat()
    lesson_body = next((p[2] for p in passages if p[0] == "lesson"), "")
    questions = [p[2] for p in passages if p[0].startswith("question-")]

    md = "\n".join([
        "---",
        "derived_export: true",
        "primary_evidence: false",
        f"data_class: {data_class}",
        f"verified_review_id: {review_id}",
        f"recorded_by_role: {rev_role}",
        f"experiment_id: {exp_id}",
        f"book_id: {book_id}",
        f"issuer_id: {issuer_id}",
        f"document_sha256: {doc_sha}",
        f"available_from_ist: \"{avail_ist}\"",
        "---",
        f"# Reviewed Lesson · [[companies/{issuer_id}]]",
        "",
        lesson_body,
        "",
        "## Follow-up Checklist",
        *([f"- {q}" for q in questions] or ["- None."]),
        "",
    ])
    target = lessons_dir / f"lesson-{review_id[:16]}.md"
    wrote = _atomic_write_if_changed(target, md)
    rel = f"vault/agent-knowledge/lessons/{target.name}"
    return {
        "review_id": review_id,
        "written": [rel] if wrote else [],
        "unchanged": [] if wrote else [rel],
    }
