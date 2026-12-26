"""Supervise one fictional research run. A research verdict is not a paper fill."""

import asyncio
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Callable, Self

from pydantic import Field, model_validator

from .llm_reader import DeepReview, LiveLLMReader, ReaderPermissionError, ReaderPlan, ReaderUnavailableError
from .market import finalize_market
from .offline_research import Estimate, estimate
from .pre_decision import PlanReview
from .research_context import FrozenResearchContext
from .research_contracts import RunCheckpoint, Text
from .research_pool import RESEARCH_WORKERS
from .simulator import ValidationError
from .specialists import Finding, MockReader, ReaderPort, dispatch, investigate, join_research


class ResearchStep(RunCheckpoint):
    """Restart record, including the exact inputs rather than a pointer to a live search."""

    context: FrozenResearchContext
    attempts: tuple[Finding, ...] = ()
    estimates: tuple[Estimate, ...] = ()
    warnings: tuple[Text, ...] = ()
    findings_only: bool = Field(default=False, exclude_if=lambda value: not value)
    reader_plan: ReaderPlan | None = Field(default=None, exclude_if=lambda value: value is None)
    deep_review: DeepReview | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def complete(self) -> bool:
        return bool(self.estimates) or self.findings_only

    @model_validator(mode="after")
    def validate_trace(self) -> Self:
        if self.run != self.context.run or self.packet_ids != tuple(row.digest() for row in self.attempts):
            raise ValueError("Checkpoint inputs or attempt references have changed.")
        if any(row.run != self.run or row.attempt > self.rechecks + 1 for row in self.attempts):
            raise ValueError("Attempt belongs to another run or exceeds the recorded budget.")
        if self.stage not in ("researching", "challenged", "blocked"):
            raise ValueError("Not a research checkpoint.")
        if self.deep_review and (not self.reader_plan or self.deep_review.requested_model != self.reader_plan.deep_model
                                 or self.deep_review.audit.tier != "deep"
                                 or self.deep_review.audit.requested_model != self.deep_review.requested_model
                                 or self.deep_review.snapshot_hash != self.context.run.snapshot_hash):
            raise ValueError("Critic and frozen research disagree.")
        if self.complete and self.reader_plan and self.reader_plan.deep_model and (
            not self.deep_review or self.deep_review.outcome != "pass"
        ):
            raise ValueError("Missing successful deep critique.")
        has_pending = any(self.context.questions(r) for r in self.context.active_roles())
        if self.findings_only and (self.stage != "challenged" or self.estimates or not self.attempts
                                   or self.context.run.manifest.coverage.market != "missing"):
            raise ValueError("Invalid price-independent research checkpoint.")
        if self.estimates and (self.stage != "challenged" or (has_pending and not self.attempts)):
            raise ValueError("Only a completed challenge can publish a forecast.")
        return self

    @classmethod
    def start(cls, context: FrozenResearchContext, at: datetime, budget: timedelta) -> Self:
        if budget <= timedelta(0):
            raise ValueError("Research needs a positive time budget.")
        return cls(version=context.run.version, run=context.run, context=context, generation=0,
                   stage="researching", recorded_at=at, deadline=at + budget, rechecks=0)

    def verdict(self, *, research_only: bool = False) -> PlanReview:
        if self.stage != "blocked" and not self.complete:
            raise ValidationError("Research is still pending.")
        decision = None
        if self.estimates and not research_only:
            decision = finalize_market(self.context.screen())
        stages = ["screen", "recall", "specialists"]
        if self.attempts:
            stages.extend(("join", "claim_check"))
        if self.rechecks:
            stages.append("recheck_reserved")
            if any(row.attempt == 2 for row in self.attempts):
                stages.extend(("focused_recheck", "join", "claim_check"))
        if decision is not None:
            stages.extend(("forecast", "critic", "coverage", "rank"))
        manifest = self.context.run.manifest
        reader_mode = (
            "live_llm"
            if self.reader_plan or any(row.model_audit is not None and row.model_audit.reader_mode == "live_llm"
                                       for row in self.attempts)
            else "mock"
        )
        data_class = manifest.data_class
        evaluation = "historical paper" if data_class == "historical" else "engineering only"
        audit = {
            "version": self.context.run.graph_version, "reader": reader_mode, "simulated": reader_mode == "mock",
            "data_class": data_class, "evaluation": evaluation, "stages": stages,
            "status": "COMPLETE" if self.complete else "BLOCKED", "reason": self.blocked_reason,
            "request": self.context.run.request.model_dump(mode="json"),
            "manifest": manifest.model_dump(mode="json"),
            "purpose": "research_only" if research_only or self.findings_only else "paper",
            "historical_ready": data_class == "historical",
            "snapshot_hash": self.context.run.snapshot_hash, "checkpoint_id": self.digest(),
            "packet_ids": list(self.packet_ids), "attempts": [r.model_dump(mode="json", exclude={"run"})
                                                             for r in self.attempts],
            "estimates": [asdict(e) for e in self.estimates], "warnings": list(self.warnings),
            "rechecks": self.rechecks, "deadline": self.deadline.isoformat(),
        }
        if self.context.selective_plan is not None:
            audit["selective_plan"] = self.context.selective_plan.model_dump(mode="json")
        if self.reader_plan:
            audit["reader_plan"] = self.reader_plan.model_dump(mode="json")
        if self.deep_review:
            audit["deep_review"] = self.deep_review.model_dump(mode="json")
        return PlanReview(decision, audit)


async def supervise(
    step: ResearchStep, reader: ReaderPort, save: Callable[[ResearchStep], None],
    *, clock: Callable[[], datetime] = lambda: datetime.now(UTC), check_active: Callable[[], None] | None = None,
) -> ResearchStep:
    """Reserve the sole recheck before dispatch. Storage failures must propagate."""
    if step.stage == "blocked" or step.complete:
        return step
    context = step.context
    attempts = step.attempts
    rechecks = step.rechecks
    plan = step.reader_plan
    deep_review = step.deep_review

    def reserve(value: ReaderPlan) -> None:
        nonlocal plan
        plan = value
        save(step.model_copy(update={"reader_plan": value, "recorded_at": clock()}))
        if check_active:
            check_active()

    def record(reason: str | None = None, forecasts: tuple[Estimate, ...] = (),
               *, findings_only: bool = False) -> ResearchStep:
        warnings = tuple(f"{e.code}: forecast disagreement" for e in forecasts
                         if (e.frequency_20 > 0.5) != (e.logistic > 0.5))
        if plan:
            warnings += tuple(f"Deferred optional role: {role}" for role in plan.deferred_roles)
        result = ResearchStep(
            version=step.version, run=context.run, context=context, generation=step.generation,
            stage="blocked" if reason else "challenged", blocked_reason=reason, recorded_at=clock(),
            deadline=step.deadline, rechecks=rechecks, attempts=attempts, estimates=forecasts, warnings=warnings,
            packet_ids=tuple(row.digest() for row in attempts), findings_only=findings_only,
            reader_plan=plan, deep_review=deep_review,
        )
        save(result)
        return result

    def remaining() -> float:
        return (step.deadline - clock()).total_seconds()

    if remaining() <= 0:
        return record("research deadline expired")
    if plan is not None:
        return record("Unconfirmed reader dispatch; reconcile the saved reservation before retry.")
    if context.run.manifest.readiness:
        if not isinstance(reader, MockReader):
            return record("Fictional readiness scenarios require the offline reader")
        if not context.screen().ranked and context.run.manifest.coverage.market != "missing":
            return record("No eligible entries after scenario screening")
    if not attempts and any(context.questions(r) for r in context.active_roles()):
        if rechecks:
            return record("research recheck already reserved")
        if check_active:
            check_active()
        try:
            async with asyncio.timeout(remaining()):
                attempts = await dispatch(context, reader, remaining=remaining, on_plan=reserve)
        except TimeoutError:
            return record("specialist deadline expired")
        except ReaderPermissionError as exc:
            return record(str(exc))
        except ReaderUnavailableError as exc:
            return record(f"ReaderUnavailableError: {exc}")

    if check_active:
        check_active()
    deferred = plan.deferred_roles if plan else ()
    joined = join_research(context, attempts, deferred=deferred)
    attempts = joined.attempts
    if len(joined.objections) == 1 and joined.objections[0].retryable and not rechecks:
        issue = joined.objections[0]
        if remaining() <= 0:
            return record("research deadline expired")
        rechecks = 1
        record()
        question = next(q for q in context.questions(issue.role) if q.subject == issue.subject)
        if check_active:
            check_active()
        if remaining() <= 0 or (isinstance(reader, LiveLLMReader) and remaining() < reader.timeout_seconds):
            return record("recheck deadline expired")
        try:
            async with asyncio.timeout(remaining()):
                corrected = await investigate(context.run, question, reader, objection=issue.reason)
        except TimeoutError:
            return record("recheck deadline expired")
        if check_active:
            check_active()
        joined = join_research(context, (*attempts, corrected), deferred=deferred)
        attempts = joined.attempts
    if joined.objections:
        return record("; ".join(f"{item.subject}/{item.role}: {item.reason}" for item in joined.objections))
    if remaining() <= 0:
        return record("research deadline expired")
    screen = context.screen()
    if not any(e.subject == "GLOBAL" and e.category == "macro" for e in context.excerpts):
        return record("missing market context")
    if isinstance(reader, LiveLLMReader) and plan:
        # Commit the validated fast replies before the non-idempotent remote critique.
        record()
        if check_active:
            check_active()
        if remaining() < reader.timeout_seconds:
            return record("critic deadline expired")
        questions = [q for role in context.active_roles() if role not in deferred for q in context.questions(role)]
        deep_review = await reader.critique(questions, attempts)
        if check_active:
            check_active()
        if deep_review.outcome != "pass":
            return record(f"Deep critique: {deep_review.outcome}")
        if remaining() <= 0:
            return record("critic deadline expired")
    if context.run.manifest.coverage.market == "missing":
        if not any(c.predicate == "filing" for a in attempts for c in a.claims):
            return record("missing issuer filing")
        return record(findings_only=True)
    if any(not any(e.subject == row.candidate.security.code and e.category == "filing"
                   for e in context.excerpts) for row in screen.ranked):
        return record("missing issuer filing")
    try:
        forecasts = tuple(estimate(screen))
    except ValidationError as exc:
        return record(str(exc))
    if remaining() <= 0:
        return record("forecast deadline expired")
    return record(forecasts=forecasts)


@dataclass(frozen=True)
class InvestigationJob:
    step: ResearchStep
    save: Callable[[ResearchStep], None]
    check_active: Callable[[], None] | None = None


async def supervise_concurrent(
    jobs: Sequence[InvestigationJob],
    reader: ReaderPort,
    *,
    max_concurrent: int = RESEARCH_WORKERS,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[ResearchStep, ...]:
    """Run multiple investigations with at most `max_concurrent` (default 2) in flight."""
    if isinstance(max_concurrent, bool) or not isinstance(max_concurrent, int) or not (1 <= max_concurrent <= RESEARCH_WORKERS):
        raise ValidationError(f"Concurrent investigations must be between 1 and {RESEARCH_WORKERS}.")
    gate = asyncio.Semaphore(max_concurrent)

    async def _run_one(job: InvestigationJob) -> ResearchStep:
        async with gate:
            return await supervise(
                job.step, reader, job.save, clock=clock, check_active=job.check_active,
            )

    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(_run_one(job)) for job in jobs]
    return tuple(task.result() for task in tasks)
