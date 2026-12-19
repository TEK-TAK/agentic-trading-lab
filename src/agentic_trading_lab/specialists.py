"""Five bounded, read-only branches of the opt-in research graph."""

from datetime import date
from decimal import Decimal
from operator import add
from typing import Annotated, Literal, Protocol, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError as SchemaError

from .research_context import BRANCHES, Branch, Excerpt, FrozenResearchContext, Question
from .research_contracts import FrozenRun, Identifier, ResearchPacket, Text, _Record
from .simulator import IdempotencyConflictError


class PurchaseDisclosure(_Record):
    subject: Identifier
    party: Identifier
    party_type: Literal["institution"]
    side: Literal["buy"]
    period: date


class Claim(_Record):
    subject: Identifier
    predicate: Identifier
    statement: Text
    direction: Literal["reported", "up", "down", "flat", "level"]
    uncertainty: Literal["reported", "calculated", "provisional"]
    citation: Identifier
    value: Decimal | None = None
    unit: Text | None = None
    purchase: PurchaseDisclosure | None = None


class Reading(_Record):
    claims: tuple[Claim, ...]
    addressed: tuple[Identifier, ...]


class ReaderPort(Protocol):
    async def read(self, question: Question, *, objection: str | None) -> Reading: ...


class MockReader:
    """Extract only supplied observations. No connection, policy, balances or tools."""

    async def read(self, question: Question, *, objection: str | None) -> Reading:
        claims = []
        for item in question.excerpts:
            direction = "reported"
            uncertainty = "reported"
            if item.value is not None:
                direction = "up" if item.value > 0 else "down" if item.value < 0 else "flat"
                if item.category in ("liquidity", "volatility"):
                    direction = "level"
                uncertainty = "calculated"
            if item.granularity == "exchange_aggregate":
                uncertainty = "provisional"
            claims.append(Claim(
                subject=item.subject, predicate=item.category, statement=item.text,
                direction=direction, uncertainty=uncertainty, citation=item.evidence.ref,
                value=item.value, unit=item.unit,
            ))
        return Reading(claims=tuple(claims), addressed=tuple(
            e.evidence.ref for e in question.excerpts if e.category in ("challenge", "counterexample")
        ))


class Finding(ResearchPacket):
    role: Branch
    claims: tuple[Claim, ...]


class Objection(_Record):
    subject: Identifier
    role: Branch
    reason: Text
    retryable: bool


class JoinedResearch(_Record):
    attempts: tuple[Finding, ...]
    objections: tuple[Objection, ...]


def claim_error(claim: Claim, item: Excerpt) -> str | None:
    if claim.citation != item.evidence.ref:
        return "missing citation"
    if item.granularity == "exchange_aggregate" and (
        claim.subject != "GLOBAL" or claim.predicate == "institutional_buying"
    ):
        return "unsupported issuer attribution from aggregate flow"
    if claim.subject != item.subject or claim.statement != item.text:
        return "subject or statement differs from cited source"
    if claim.predicate == "institutional_buying":
        if item.granularity not in ("bulk_block_deal", "sast_disclosure") or item.subject == "GLOBAL":
            return "no issuer-specific purchase disclosure"
        try:
            record = PurchaseDisclosure.model_validate_json(item.text)
        except SchemaError:
            return "unverified buyer, side or period"
        if claim.purchase != record or record.subject != item.subject:
            return "buyer, issuer, side or period mismatch"
    elif claim.predicate != item.category or claim.purchase is not None:
        return "unsupported assertion"
    if claim.value != item.value or claim.unit != item.unit:
        return "number or units outside cited bounds"
    if item.value is None:
        expected = "reported"
        uncertainty = "provisional" if item.granularity == "exchange_aggregate" else "reported"
    else:
        expected = "up" if item.value > 0 else "down" if item.value < 0 else "flat"
        if item.category in ("liquidity", "volatility"):
            expected = "level"
        uncertainty = "calculated"
    if (claim.direction, claim.uncertainty) != (expected, uncertainty):
        return "direction or uncertainty contradicts cited evidence"
    return None


def _challenge(question: Question, finding: Finding) -> str | None:
    if finding.status == "blocked":
        return finding.blocked_reason
    allowed = {e.evidence.ref: e for e in question.excerpts}
    cited = set()
    for claim in finding.claims:
        item = allowed.get(claim.citation)
        if item is None:
            return "missing citation"
        error = claim_error(claim, item)
        if error:
            return error
        cited.add(claim.citation)
    contrary = {ref for ref, item in allowed.items() if item.category in ("challenge", "counterexample")}
    if set(finding.objections) != contrary or not contrary <= cited:
        return "unaddressed counterexample"
    if set(allowed) != cited:
        return "missing citation"
    return None


def join_research(context: FrozenResearchContext, replies: tuple[Finding, ...]) -> JoinedResearch:
    questions = {(q.subject, q.role): q for role in BRANCHES for q in context.questions(role)}
    attempts: dict[tuple[str, Branch, int], Finding] = {}
    for reply in replies:
        key = reply.subject, reply.role
        if reply.run != context.run or key not in questions:
            raise IdempotencyConflictError("Unrelated run, snapshot or specialist reply.")
        question = questions[key]
        evidence = tuple(sorted(reply.evidence, key=lambda e: (e.ref, e.revision_id)))
        if evidence != tuple(e.evidence for e in question.excerpts) or reply.unknowns != question.unknowns:
            raise IdempotencyConflictError("Specialist changed its frozen sources or unknowns.")
        canonical = reply.model_copy(update={
            "evidence": evidence, "objections": tuple(sorted(reply.objections)),
            "claims": tuple(sorted(reply.claims, key=lambda c: (c.citation, c.subject, c.predicate))),
        })
        if attempts.setdefault((*key, reply.attempt), canonical) != canonical:
            raise IdempotencyConflictError("Conflicting duplicate specialist reply.")
    if sum(attempt == 2 for _, _, attempt in attempts) > 1:
        raise IdempotencyConflictError("Only one focused recheck is permitted.")
    objections = []
    for key, question in sorted(questions.items()):
        first = attempts.get((*key, 1))
        second = attempts.get((*key, 2))
        if first is None:
            raise IdempotencyConflictError("Incomplete first specialist dispatch.")
        reason = _challenge(question, first)
        if second is not None:
            if reason not in ("missing citation", "unaddressed counterexample"):
                raise IdempotencyConflictError("Unrequested specialist recheck.")
            reason = _challenge(question, second)
        if reason:
            objections.append(Objection(
                subject=question.subject, role=question.role, reason=reason,
                retryable=second is None and reason in ("missing citation", "unaddressed counterexample"),
            ))
    return JoinedResearch(attempts=tuple(attempts[k] for k in sorted(attempts)), objections=tuple(objections))


async def investigate(
    run: FrozenRun, question: Question, reader: ReaderPort, *, objection: str | None = None,
) -> Finding:
    failure = None
    try:
        reading = Reading.model_validate(await reader.read(question, objection=objection))
    except (TimeoutError, ConnectionError, SchemaError, httpx.HTTPError) as exc:
        failure = f"{question.role} reader unavailable: {type(exc).__name__}"
        reading = Reading(claims=(), addressed=())
    hypotheses = ()
    if question.role == "macro_events" and not failure and any(
        e.category == "filing" and "fuel hedges" in e.text.lower() for e in question.excerpts
    ):
        hypotheses = ("Fuel hedges may reduce fuel exposure; they do not establish currency protection.",)
    return Finding(
        version=run.version, run=run, subject=question.subject, role=question.role,
        attempt=1 if objection is None else 2, status="blocked" if failure else "complete",
        blocked_reason=failure, claims=reading.claims, objections=reading.addressed,
        unknowns=question.unknowns, hypotheses=hypotheses, evidence=tuple(e.evidence for e in question.excerpts),
    )


class _Fanout(TypedDict):
    context: FrozenResearchContext
    findings: Annotated[tuple[Finding, ...], add]


async def dispatch(context: FrozenResearchContext, reader: ReaderPort) -> tuple[Finding, ...]:
    def branch(role: Branch):
        async def run(state: _Fanout) -> dict[str, tuple[Finding, ...]]:
            frozen = state["context"]
            findings = []
            for question in frozen.questions(role):
                findings.append(await investigate(frozen.run, question, reader))
            return {"findings": tuple(findings)}
        return run

    graph = StateGraph(_Fanout)
    for role in BRANCHES:
        graph.add_node(role, branch(role))
        graph.add_edge(START, role)
        graph.add_edge(role, END)
    state = await graph.compile().ainvoke({"context": context, "findings": ()}, config={"max_concurrency": 5})
    return state["findings"]
