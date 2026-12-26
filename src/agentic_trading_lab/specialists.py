"""Five bounded, read-only branches of the opt-in research graph."""

from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation
from operator import add
import re
from typing import TYPE_CHECKING, Annotated, Literal, Protocol, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import ValidationError as SchemaError, model_serializer

from .research_context import BRANCHES, Branch, Excerpt, FrozenResearchContext, Question, SupplementalBranch
from .research_contracts import FrozenRun, Identifier, ModelAudit, ResearchPacket, Text, _Record
from .simulator import IdempotencyConflictError

if TYPE_CHECKING:
    from .llm_reader import ReaderPlan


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
    evidence_quote: Text | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.evidence_quote is None:
            data.pop("evidence_quote", None)
        return data


class Reading(_Record):
    claims: tuple[Claim, ...]
    addressed: tuple[Identifier, ...]
    hypotheses: tuple[Text, ...] = ()
    model_audit: ModelAudit | None = None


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


_FORBIDDEN_PREDICATES = frozenset({"place_order", "override_risk", "approve_fill", "change_limit", "buy_all"})
_RETRYABLE_REASONS = frozenset({
    "missing citation",
    "unaddressed counterexample",
    "missing verbatim evidence_quote",
    "fabricated or non-verbatim evidence_quote",
})
_NUMBER_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")
_RISE_WORDS = frozenset({"rose", "increased", "grew", "gain", "gained", "higher", "up", "expanded"})
_DROP_WORDS = frozenset({"fell", "dropped", "declined", "decreased", "lower", "down", "loss", "contracted"})


def _norm_ws(text: str) -> str:
    return " ".join(text.split())


def _extract_numbers(text: str) -> set[Decimal]:
    numbers: set[Decimal] = set()
    for match in _NUMBER_RE.findall(text):
        try:
            numbers.add(Decimal(match.replace(",", "")))
        except InvalidOperation:
            continue
    return numbers


def claim_error(
    claim: Claim, item: Excerpt, *, reader_mode: Literal["mock", "live_llm"] = "mock",
) -> str | None:
    if claim.citation != item.evidence.ref:
        return "missing citation"
    if claim.predicate in _FORBIDDEN_PREDICATES:
        return "control override or execution instruction rejected"
    if item.granularity in ("exchange_aggregate", "exchange_aggregate_final") and (
        claim.subject != "GLOBAL" or claim.predicate == "institutional_buying"
    ):
        return "unsupported issuer attribution from aggregate flow"

    if reader_mode == "mock":
        if claim.subject != item.subject or claim.statement != item.text:
            return "subject or statement differs from cited source"
    else:
        if claim.subject != item.subject:
            return "subject or statement differs from cited source"
        if claim.evidence_quote is None:
            return "missing verbatim evidence_quote"
        quote = _norm_ws(claim.evidence_quote)
        if len(quote) < 4 or quote not in _norm_ws(item.text):
            return "fabricated or non-verbatim evidence_quote"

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

    if reader_mode == "mock" or item.value is not None:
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

    expected_uncertainty = "provisional" if item.granularity == "exchange_aggregate" else "reported"
    if claim.uncertainty != expected_uncertainty:
        return "direction or uncertainty contradicts cited evidence"
    quote_text = claim.evidence_quote or ""
    tokens = {w.strip(".,;:()[]{}\"'%") for w in quote_text.lower().split()}
    has_rise = bool(tokens & _RISE_WORDS)
    has_drop = bool(tokens & _DROP_WORDS)
    if (claim.direction == "up" and has_drop and not has_rise) or (
        claim.direction == "down" and has_rise and not has_drop
    ):
        return "direction or uncertainty contradicts cited evidence"
    if claim.value is not None:
        if claim.unit is None:
            return "number or units outside cited bounds"
        if claim.unit == "%" and "%" not in quote_text and "percent" not in quote_text.lower():
            return "number or units outside cited bounds"
        quoted_numbers = _extract_numbers(quote_text)
        if claim.value not in quoted_numbers and abs(claim.value) not in quoted_numbers:
            return "number or units outside cited bounds"
        if (claim.value < 0 and claim.direction == "up") or (
            claim.value > 0 and claim.direction == "down" and has_rise and not has_drop
        ):
            return "direction or uncertainty contradicts cited evidence"
    return None


def _challenge(question: Question, finding: Finding) -> str | None:
    if finding.status == "blocked":
        return finding.blocked_reason
    mode: Literal["mock", "live_llm"] = (
        finding.model_audit.reader_mode if finding.model_audit is not None else "mock"
    )
    allowed = {e.evidence.ref: e for e in question.excerpts}
    cited = set()
    for claim in finding.claims:
        item = allowed.get(claim.citation)
        if item is None:
            return "missing citation"
        error = claim_error(claim, item, reader_mode=mode)
        if error:
            return error
        cited.add(claim.citation)
    contrary = {ref for ref, item in allowed.items() if item.category in ("challenge", "counterexample")}
    if set(finding.objections) != contrary or not contrary <= cited:
        return "unaddressed counterexample"
    if mode == "mock" and set(allowed) != cited:
        return "missing citation"
    if mode == "live_llm" and allowed and not cited:
        return "missing citation"
    return None


def join_research(context: FrozenResearchContext, replies: tuple[Finding, ...], *,
                  deferred: tuple[SupplementalBranch, ...] = ()) -> JoinedResearch:
    roles = tuple(r for r in context.active_roles() if r in BRANCHES or r not in deferred)
    questions = {(q.subject, q.role): q for role in roles for q in context.questions(role)}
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
            "claims": tuple(sorted(reply.claims, key=lambda c: (c.citation, c.subject, c.predicate, c.statement))),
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
            if reason not in _RETRYABLE_REASONS:
                raise IdempotencyConflictError("Unrequested specialist recheck.")
            reason = _challenge(question, second)
        if reason:
            objections.append(Objection(
                subject=question.subject, role=question.role, reason=reason,
                retryable=second is None and reason in _RETRYABLE_REASONS,
            ))
    return JoinedResearch(attempts=tuple(attempts[k] for k in sorted(attempts)), objections=tuple(objections))


async def investigate(
    run: FrozenRun, question: Question, reader: ReaderPort, *, objection: str | None = None,
) -> Finding:
    failure = None
    audit: ModelAudit | None = None
    try:
        reading = Reading.model_validate(await reader.read(question, objection=objection))
        audit = reading.model_audit
    except (TimeoutError, ConnectionError, PermissionError, SchemaError, httpx.HTTPError) as exc:
        failure = _reader_failure(question.role, exc)
        audit = getattr(exc, "model_audit", None)
        reading = Reading(claims=(), addressed=())
    return _finding(run, question, reading, failure, audit, objection)


def _reader_failure(role: Branch, exc: Exception) -> str:
    category = getattr(exc, "category", "denied" if isinstance(exc, PermissionError) else "unavailable")
    return f"{role} reader unavailable: {type(exc).__name__} ({category})"


def _finding(run: FrozenRun, question: Question, reading: Reading, failure: str | None,
             audit: ModelAudit | None, objection: str | None) -> Finding:
    hypotheses = list(reading.hypotheses)
    if question.role == "macro_events" and not failure and any(
        e.category == "filing" and "fuel hedges" in e.text.lower() for e in question.excerpts
    ):
        note = "Fuel hedges may reduce fuel exposure; they do not establish currency protection."
        if note not in hypotheses:
            hypotheses.insert(0, note)
    return Finding(
        version=run.version, run=run, subject=question.subject, role=question.role,
        attempt=1 if objection is None else 2, status="blocked" if failure else "complete",
        blocked_reason=failure, claims=reading.claims, objections=reading.addressed,
        unknowns=question.unknowns, hypotheses=tuple(hypotheses),
        evidence=tuple(e.evidence for e in question.excerpts),
        model_audit=audit,
    )


class _Fanout(TypedDict):
    context: FrozenResearchContext
    findings: Annotated[tuple[Finding, ...], add]


async def dispatch(context: FrozenResearchContext, reader: ReaderPort, *,
                   remaining: Callable[[], float] | None = None,
                   on_plan: Callable[["ReaderPlan"], None] | None = None) -> tuple[Finding, ...]:
    from .llm_reader import LiveLLMReader, ReaderUnavailableError

    roles = context.active_roles()
    groups = {role: context.questions(role) for role in roles}
    all_questions = [q for questions in groups.values() for q in questions]
    if not all_questions:
        return ()
    batched = False
    if isinstance(reader, LiveLLMReader):
        # No branch may start while another branch still has unchecked inputs.
        reader.validate_questions(all_questions)
        plan = reader.plan_reader_budget(groups, remaining() if remaining else float("inf"))
        reader.validate_questions([q for q in all_questions if q.role not in plan.deferred_roles], deep=True)
        if on_plan:
            on_plan(plan)
        if remaining and remaining() < plan.reserved_seconds:
            raise ReaderUnavailableError("Insufficient time after saving model reservation.")
        batched = plan.batched
        roles = tuple(role for role in roles if role not in plan.deferred_roles)

    def branch(role: Branch):
        async def run(state: _Fanout) -> dict[str, tuple[Finding, ...]]:
            frozen = state["context"]
            findings = []
            questions = groups[role]
            if isinstance(reader, LiveLLMReader) and batched and len(questions) > 1:
                try:
                    replies = await reader.read_batch(questions)
                except (TimeoutError, ConnectionError, PermissionError, SchemaError, httpx.HTTPError) as exc:
                    failure = _reader_failure(role, exc)
                    audit = getattr(exc, "model_audit", None)
                    return {"findings": tuple(
                        _finding(frozen.run, q, Reading(claims=(), addressed=()), failure,
                                 audit if i == 0 else None, None) for i, q in enumerate(questions)
                    )}
                return {"findings": tuple(_finding(frozen.run, q, reply, None, reply.model_audit, None)
                                          for q, reply in zip(questions, replies, strict=True))}
            for question in questions:
                findings.append(await investigate(frozen.run, question, reader))
            return {"findings": tuple(findings)}
        return run

    graph = StateGraph(_Fanout)
    for role in roles:
        graph.add_node(role, branch(role))
        graph.add_edge(START, role)
        graph.add_edge(role, END)
    state = await graph.compile().ainvoke({"context": context, "findings": ()}, config={"max_concurrency": 5})
    return state["findings"]
