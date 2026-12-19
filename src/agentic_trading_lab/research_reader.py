"""Extractive research roles. The only HTTP transport is an in-process simulation."""

from datetime import datetime
import json
from pathlib import Path
from typing import Literal

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict

from .retrieval import read_markdown_fixture
from .simulator import ValidationError

Role = Literal["researcher", "analyst", "critic"]
MODEL = "fictional-extractive-v1"
ROUTE = "https://reader.invalid/v1/chat/completions"
ROLE_KINDS = {
    "researcher": {"filing", "note", "case"},
    "analyst": {"indicators"},
    "critic": {"challenge", "macro", "veto", "disagreement"},
}


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str
    revision_id: str
    supersedes_revision_id: str | None = None
    issuer_id: str
    publication_status: str
    access_roles: list[str]
    trading_horizon: str
    published_at: AwareDatetime
    received_at: AwareDatetime
    available_from: AwareDatetime


class Source(BaseModel):
    model_config = ConfigDict(frozen=True)
    ref: str
    issuer: str
    kind: str
    text: str
    known_at: AwareDatetime
    source: str
    sha256: str | None = None


def dated_notes(cutoff: datetime, codes: set[str]) -> list[Source]:
    folder = Path(__file__).with_name("research_notes")
    if folder.is_symlink() or not folder.is_dir():
        raise ValidationError("The bundled fictional notes directory is required.")
    revisions: dict[str, tuple[Note, Source]] = {}
    for path in sorted(folder.glob("*.md")):
        if path.is_symlink() or not path.is_file():
            raise ValidationError("Expected regular fictional note files only.")
        metadata, text, digest = read_markdown_fixture(path)
        note = Note.model_validate(metadata)
        known = max(note.published_at, note.received_at, note.available_from)
        if (known >= cutoff or note.publication_status != "approved"
                or (note.access_roles and "paper_analyst" not in note.access_roles)
                or note.issuer_id not in codes | {"GLOBAL"} or note.trading_horizon != "next_session"):
            continue
        if note.revision_id in revisions:
            raise ValidationError("Duplicate research note revision.")
        revisions[note.revision_id] = note, Source(
            ref=note.revision_id, issuer=note.issuer_id, kind="note", text=text,
            known_at=known, source=path.name, sha256=digest,
        )
    superseded = set()
    for note, _ in revisions.values():
        old = note.supersedes_revision_id
        if old and old in revisions:
            previous = revisions[old][0]
            if (previous.evidence_id, previous.issuer_id) != (note.evidence_id, note.issuer_id):
                raise ValidationError("Correction does not match the original note.")
            superseded.add(old)
    active = [(note, source) for ref, (note, source) in revisions.items() if ref not in superseded]
    documents = {(n.issuer_id, n.evidence_id) for n, _ in revisions.values()}
    if len(active) != len(documents) or {(n.issuer_id, n.evidence_id) for n, _ in active} != documents:
        raise ValidationError("Ambiguous or cyclic research note revisions.")
    return [source for _, source in active]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    role: Role
    citations: list[str]


def _simulate(request: httpx.Request) -> httpx.Response:
    payload = json.loads(request.content)
    role = payload["messages"][0]["content"]
    context = json.loads(payload["messages"][1]["content"])
    prior_refs = {ref for finding in context["prior"] for ref in finding["citations"]}
    covered = {s["issuer"] for s in context["sources"] if s["ref"] in prior_refs}
    refs = [s["ref"] for s in context["sources"] if s["kind"] in ROLE_KINDS[role]
            and (role == "researcher" or s["issuer"] == "GLOBAL" or s["issuer"] in covered)]
    content = Selection(role=role, citations=refs).model_dump_json()
    return httpx.Response(200, json={
        "model": MODEL, "choices": [{"index": 0, "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": content}}],
    })


def read_role(role: Role, sources: list[Source], prior: list[Selection]) -> Selection:
    context = {"sources": [item.model_dump(mode="json") for item in sources],
               "prior": [item.model_dump() for item in prior]}
    with httpx.Client(transport=httpx.MockTransport(_simulate), trust_env=False) as client:
        try:
            response = client.post(ROUTE, json={
                "model": MODEL, "temperature": 0, "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": role},
                             {"role": "user", "content": json.dumps(context)}],
            }).raise_for_status()
        except httpx.HTTPError as exc:
            raise ValidationError(f"Simulated {role} unavailable; no research report issued.") from exc
    try:
        data = response.json()
        choice, = data["choices"]
        message = choice["message"]
        if data["model"] != MODEL or choice["finish_reason"] != "stop" or message["role"] != "assistant":
            raise ValueError("Unexpected reader response")
        selection = Selection.model_validate_json(message["content"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValidationError(f"Invalid simulated {role} response.") from exc
    refs = set(selection.citations)
    allowed = {s.ref for s in sources if s.kind in ROLE_KINDS[role]}
    if (selection.role != role or not refs or len(refs) != len(selection.citations)
            or len({s.ref for s in sources}) != len(sources) or not refs <= allowed):
        raise ValidationError(f"Unverified {role} citations.")
    return selection
