"""Freeze the screened universe and the permitted evidence before specialist dispatch."""

from collections import Counter
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Self, Sequence

from pydantic import Field, TypeAdapter, model_serializer, model_validator

from .market import MarketScreen, market_digest, market_json
from .market_snapshot import MarketSnapshot, research_candidates
from .offline_research import indicators
from .research_contracts import (
    ConstituentRevision, Digest, EvidenceRef, FrozenRun, Identifier, Instant, MarketManifest, ResearchRunRequest, Text, _Record,
)
from .simulator import ValidationError

if TYPE_CHECKING:
    from .research_pool import Database

CoreBranch = Literal["company_ownership", "sector_peers", "macro_events", "technical_liquidity", "memory_cases"]
SupplementalBranch = Literal["exposure_analysis", "governance_review", "supply_chain"]
Branch = CoreBranch | SupplementalBranch
BRANCHES: tuple[CoreBranch, ...] = (
    "company_ownership", "sector_peers", "macro_events", "technical_liquidity", "memory_cases",
)
SUPPLEMENTAL_BRANCHES: tuple[SupplementalBranch, ...] = (
    "exposure_analysis", "governance_review", "supply_chain",
)
_SCREEN = TypeAdapter(MarketScreen)


class ResearchSource(_Record):
    source_id: Identifier
    batch_id: Identifier
    data_class: Literal["fictional", "historical"]
    authorization_id: Identifier | None
    origin: Text
    permitted_uses: tuple[Identifier, ...]
    permitted_destinations: tuple[Identifier, ...] | None = Field(default=None, exclude_if=lambda v: v is None)
    constituent_revisions: tuple[ConstituentRevision, ...] = Field(default=(), exclude_if=lambda v: not v)
    prohibited_uses: tuple[Identifier, ...] = ()
    expires_at: Instant | None = None
    local_revision: Digest | None = None
    vector_version: Identifier | None = None
    vector_model_id: Identifier | None = None

    @classmethod
    def from_manifest(cls, manifest: MarketManifest, origin: str) -> Self:
        return cls(source_id=manifest.source_id, batch_id=manifest.batch_id, data_class=manifest.data_class,
                   authorization_id=manifest.authorization_id, origin=origin, permitted_uses=manifest.permitted_uses,
                   permitted_destinations=manifest.permitted_destinations, constituent_revisions=manifest.constituent_revisions,
                   expires_at=manifest.expires_at)

    def allows(self, use: str) -> bool:
        return (use in self.permitted_uses and use not in self.prohibited_uses
                and "virtual_trading_prohibited" not in self.prohibited_uses)


class Excerpt(_Record):
    evidence: EvidenceRef
    subject: Identifier
    category: Identifier
    granularity: Identifier
    text: Text
    value: Decimal | None = None
    unit: Text | None = None
    text_rank: int | None = None
    vector_rank: int | None = None
    source: ResearchSource | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.source is None:
            data.pop("source", None)
        return data

    def reader_revision(self) -> str:
        return market_digest(("research-excerpt-v1", self.model_dump(mode="json", exclude={"text_rank", "vector_rank"})))


class Question(_Record):
    subject: Identifier
    role: Branch
    excerpts: tuple[Excerpt, ...]
    unknowns: tuple[Text, ...]
    reviewed_lessons: tuple[Excerpt, ...] = ()
    open_questions: tuple[Excerpt, ...] = ()
    permitted_uses: tuple[Identifier, ...] = ("paper",)
    data_class: Literal["fictional", "historical"] = "fictional"
    market_source: ResearchSource | None = None
    snapshot_hash: Digest | None = None

    @property
    def inputs(self) -> tuple[Excerpt, ...]:
        return self.excerpts + self.reviewed_lessons + self.open_questions

    def reader_inputs(self) -> tuple[tuple[ResearchSource, str], ...]:
        if self.market_source is None or self.snapshot_hash is None:
            raise PermissionError("Missing screen provenance.")
        screen = market_digest(("research-screen-v1", self.snapshot_hash, self.subject))
        inputs = [(self.market_source, screen)]
        for item in self.inputs:
            if item.source is None:
                raise PermissionError("Missing excerpt provenance.")
            inputs.append((item.source, item.reader_revision()))
        return tuple(inputs)


class SupplementalRoleAssignment(_Record):
    role: SupplementalBranch
    reasons: tuple[Text, ...] = Field(min_length=1)


class DeferredWorkItem(_Record):
    subject: Identifier
    rank: int = Field(ge=1)
    deferral_reason: Text
    in_audit_sample: bool


class HeldRiskItem(_Record):
    """Held-position risk review, kept outside the new-investigation shortlist cap."""

    code: Identifier
    issuer: Text
    industry: Text
    held_venues: tuple[str, ...]
    total_shares: int = Field(gt=0)
    exit_restrictions: dict[str, str | None]
    tradable_exit_venues: tuple[str, ...]
    fill_promised: Literal[False] = False
    exposure_direction: str | None
    hedge_status: str | None
    anomaly_flags: tuple[str, ...]
    unknowns: tuple[str, ...]
    review_reasons: tuple[str, ...]
    execution_note: Text


class CompanyResearchPlan(_Record):
    subject: Identifier
    selection_reasons: tuple[Text, ...] = Field(min_length=1)
    mandatory_roles: tuple[CoreBranch, ...] = BRANCHES
    supplemental: tuple[SupplementalRoleAssignment, ...] = ()
    missing_evidence: tuple[Text, ...] = ()
    reused_from_run_id: Identifier | None = None

    @model_validator(mode="after")
    def check_mandatory(self) -> Self:
        if self.mandatory_roles != BRANCHES:
            raise ValueError("All five mandatory research branches must be preserved.")
        roles = [s.role for s in self.supplemental]
        if len(set(roles)) != len(roles):
            raise ValueError("Duplicate supplemental role assignment.")
        return self


class SelectiveResearchPlan(_Record):
    rules_version: Literal["selective-routing.v1"] = "selective-routing.v1"
    selected: tuple[CompanyResearchPlan, ...]
    deferred: tuple[DeferredWorkItem, ...] = ()
    held_risk_review: tuple[HeldRiskItem, ...] = ()

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if not self.held_risk_review:
            data.pop("held_risk_review", None)
        return data


class FrozenResearchContext(_Record):
    run: FrozenRun
    screen_json: str
    excerpts: tuple[Excerpt, ...]
    selective_plan: SelectiveResearchPlan | None = None

    @model_serializer(mode="wrap")
    def _serialize(self, handler):
        data = handler(self)
        if self.selective_plan is None:
            data.pop("selective_plan", None)
        return data

    def screen(self) -> MarketScreen:
        # Rehydrate a private copy: the legacy screen contains mutable dictionaries.
        return _SCREEN.validate_json(self.screen_json)

    @model_validator(mode="after")
    def validate_identity(self) -> Self:
        screen = self.screen()
        if FrozenRun.from_screen(self.run.request, self.run.manifest, screen, self.run.graph_version) != self.run:
            raise ValueError("Frozen screen and run identity disagree.")
        refs = set()
        for item in self.excerpts:
            ref = item.evidence
            if ref.ref in refs:
                raise ValueError("A frozen citation must identify exactly one source.")
            refs.add(ref.ref)
            if max(ref.available_from, ref.settled_at or ref.available_from) >= self.run.request.cutoff:
                raise ValueError("Late evidence cannot enter a frozen context.")
        if self.selective_plan is not None:
            ranked_codes = {c.security.code for c in research_candidates(screen, self.run.manifest)}
            seen_sel: set[str] = set()
            for item in self.selective_plan.selected:
                if item.subject in seen_sel or item.subject not in ranked_codes:
                    raise ValueError("Selective plan subject must be unique and present in the screened candidates.")
                seen_sel.add(item.subject)
        return self

    def active_roles(self) -> tuple[Branch, ...]:
        if self.selective_plan is None:
            return BRANCHES
        pending = [item for item in self.selective_plan.selected if item.reused_from_run_id is None]
        if not pending:
            return ()
        supp = tuple(
            role for role in SUPPLEMENTAL_BRANCHES
            if any(any(s.role == role for s in item.supplemental) for item in pending)
        )
        return (*BRANCHES, *supp)

    def questions(self, role: Branch) -> tuple[Question, ...]:
        screen = self.screen()
        all_companies = tuple(c.security for c in research_candidates(screen, self.run.manifest))
        by_code = {s.code: s for s in all_companies}

        if self.selective_plan is None:
            if role in SUPPLEMENTAL_BRANCHES:
                return ()
            target_stocks = list(all_companies)
            plan_by_code: dict[str, CompanyResearchPlan] = {}
        else:
            plan_by_code = {
                item.subject: item for item in self.selective_plan.selected
                if item.reused_from_run_id is None
            }
            if role in SUPPLEMENTAL_BRANCHES:
                target_stocks = [
                    by_code[code] for code, item in plan_by_code.items()
                    if any(s.role == role for s in item.supplemental)
                ]
            else:
                target_stocks = [by_code[code] for code in plan_by_code]

        result = []
        for stock in target_stocks:
            own = [e for e in self.excerpts if e.subject == stock.code]
            plan_item = plan_by_code.get(stock.code)
            unknowns: list[str] = []
            if role == "company_ownership":
                selected = [e for e in own if e.category in ("filing", "ownership", "note", "news")]
                if not any(e.category == "ownership" for e in selected):
                    unknowns.append("ownership not disclosed")
            elif role == "sector_peers":
                peers = {s.code for s in all_companies if s.industry == stock.industry}
                selected = [e for e in self.excerpts if e.subject in peers and e.category in ("filing", "sector")]
                if len(peers) < 2:
                    unknowns.append("no comparable eligible peer")
            elif role == "macro_events":
                selected = [e for e in self.excerpts if (e.subject == "GLOBAL" and e.category not in ("lesson", "review_question")) or
                            (e.subject == stock.code and e.category in ("challenge", "filing"))]
                unknowns.extend(("fuel hedge ratio unknown", "currency hedge ratio unknown"))
            elif role == "technical_liquidity":
                selected = [e for e in own if e.category in ("liquidity", "momentum", "volatility")]
                if self.run.manifest.coverage.market == "missing":
                    unknowns.append("prices unavailable")
            elif role == "memory_cases":
                selected = [e for e in own if e.category in ("case", "counterexample")]
                if not selected:
                    unknowns.append("no settled case")
            elif role == "exposure_analysis":
                selected = [
                    e for e in self.excerpts
                    if (e.subject == stock.code and e.category in ("exposure", "filing", "challenge"))
                    or (e.subject == "GLOBAL" and e.category == "macro")
                ]
                if plan_item is not None:
                    unknowns.extend(
                        u for u in plan_item.missing_evidence
                        if any(tok in u for tok in ("hedge", "debt", "revenue_share", "exposure"))
                    )
            elif role == "governance_review":
                selected = [e for e in own if e.category in ("governance", "ownership", "filing")]
                if plan_item is not None:
                    unknowns.extend(
                        u for u in plan_item.missing_evidence
                        if any(tok in u for tok in ("pledge", "ownership", "governance"))
                    )
            else:  # supply_chain
                selected = [e for e in own if e.category in ("supply_chain", "exposure", "filing")]
                if plan_item is not None:
                    unknowns.extend(
                        u for u in plan_item.missing_evidence
                        if any(tok in u for tok in ("supplier", "supply_chain"))
                    )
            if role != "memory_cases":
                selected.extend(e for e in own if e.category in ("case", "counterexample"))
            selected.sort(key=lambda e: (e.evidence.ref, e.evidence.revision_id))
            lessons = tuple(e for e in own if e.category == "lesson")
            questions = tuple(e for e in own if e.category == "review_question")
            inputs = (*selected, *lessons, *questions)
            manifest = self.run.manifest
            uses = tuple(use for use in manifest.permitted_uses
                         if all(e.source is not None and e.source.allows(use) for e in inputs))
            result.append(Question(
                subject=stock.code, role=role, excerpts=tuple(selected), unknowns=tuple(dict.fromkeys(unknowns)),
                reviewed_lessons=lessons, open_questions=questions, permitted_uses=uses,
                data_class=manifest.data_class, market_source=ResearchSource.from_manifest(manifest, "screen"),
                snapshot_hash=self.run.snapshot_hash,
            ))
        return tuple(result)


def _market_excerpts(screen: MarketScreen, manifest: MarketManifest) -> list[Excerpt]:
    records = []
    facts = [("GLOBAL", f) for f in screen.context]
    facts.extend((c.security.code, f) for c in research_candidates(screen, manifest) for f in c.evidence)
    counts = Counter((f.document, f.revision) for _, f in facts)
    granularity = {"participant": "exchange_aggregate", "participant_final": "exchange_aggregate_final"}
    for subject, fact in facts:
        key = f"{fact.document}-R{fact.revision}"
        if counts[fact.document, fact.revision] > 1:
            key = f"{subject}-{key}"
        ref = EvidenceRef(
            ref=key, revision_id=key, source_hash=market_digest(asdict(fact)),
            kind="settled_case" if fact.kind == "case" else "passage",
            published_at=fact.published_at, received_at=fact.received_at,
            available_from=fact.available_at, settled_at=fact.settled_at,
        )
        if fact.kind in ("participant", "participant_final") and subject != "GLOBAL":
            raise ValidationError("Aggregate flow must have market-wide scope.")
        records.append(Excerpt(evidence=ref, subject=subject, category=fact.kind,
                               source=ResearchSource.from_manifest(manifest, fact.source),
                               granularity=granularity.get(fact.kind, fact.kind),
                               text=fact.text))
    for row in screen.ranked:
        candidate = row.candidate
        code = candidate.security.code
        listing = next(v for v in candidate.venues if v.venue == candidate.chosen_venue)
        values = indicators(candidate.history, screen.benchmarks["sector"], screen.cutoff)
        known = max(m.known_at for m in (*candidate.history[-5:], *screen.benchmarks["sector"][-5:]))
        for category, value, unit, at in (
            ("liquidity", listing.liquidity, "units", listing.observed_at),
            ("momentum", values.momentum_5_pct, "%", known),
            ("volatility", values.volatility_5_pct, "%", known),
            ("sector", values.sector_excess_5_pp, "pp", known),
        ):
            key = f"{code}-{listing.venue}" if category == "liquidity" else f"{code}-{listing.venue}-{category}"
            ref = EvidenceRef(ref=key, revision_id=key, source_hash=screen.snapshot_hash, kind="observation",
                              published_at=at, received_at=at, available_from=at)
            records.append(Excerpt(evidence=ref, subject=code, category=category, granularity="calculation",
                                   source=ResearchSource.from_manifest(manifest, "calculation"),
                                   text=f"{category}: {value} {unit}", value=Decimal(str(value)), unit=unit))
    return records


def freeze_research(
    request: ResearchRunRequest, snapshot: MarketSnapshot, reader_dsn: "Database", *,
    query: str = "fuel currency", vector: Sequence[float] | None = None,
    vector_version: str = "d1-synthetic-v1", allow_historical: bool = False,
    vector_model_id: str = "d1-synthetic-v1",
) -> FrozenResearchContext:
    from .research_memory import read_research_memory

    screen = snapshot.screen
    run = FrozenRun.from_screen(request, snapshot.manifest, screen, "five-branch-v2")
    passages, cases = read_research_memory(
        reader_dsn, run, screen, query=query, vector=vector,
        vector_version=vector_version, vector_model_id=vector_model_id, allow_historical=allow_historical,
    )
    excerpts = _market_excerpts(screen, run.manifest)
    for item in passages:
        subject = item["issuer_id"]
        if item["granularity"] == "exchange_aggregate" and subject != "GLOBAL":
            raise ValidationError("Aggregate flow must have market-wide scope.")
        kind = item["evidence_type"]
        if kind == "lesson" and item["passage_id"].startswith("question-"):
            kind = "review_question"
        ref = EvidenceRef.model_validate_json(market_json({
            "ref": "DB-" + market_digest((item["scope"], item["revision_id"], item["passage_id"],
                                         item["document_sha256"])),
            "revision_id": item["revision_id"], "source_hash": item["document_sha256"],
            "kind": "settled_case" if kind == "settled_case" else "passage",
            "published_at": item["published_at"], "received_at": item["received_at"],
            "available_from": item["available_from"], "settled_at": item["settled_at"],
        }))
        excerpts.append(Excerpt(
            evidence=ref, subject=subject, text=item["passage"], granularity=item["granularity"],
            source=ResearchSource(
                source_id=item["source_id"] or item["evidence_id"], batch_id=request.batch_id,
                data_class=run.manifest.data_class, authorization_id=item["authorization_id"],
                origin=market_digest((item["scope"], request.experiment_id, request.book_id,
                                      item["evidence_id"], item["passage_id"])),
                permitted_uses=tuple(item["permitted_uses"] or ("paper",)),
                prohibited_uses=tuple(item["prohibited_uses"] or ()),
                local_revision=item["ingestion_revision_sha256"],
                vector_version=item.get("vector_version"), vector_model_id=item.get("vector_model_id"),
            ),
            category="case" if kind == "settled_case" else kind,
            text_rank=item["text_rank"], vector_rank=item["vector_rank"],
        ))
    for case in cases:
        prior = case["prior_manifest"]
        known = datetime.fromisoformat(case["known_at"])
        ref = EvidenceRef(
            ref=f"PRIOR-{case['source_id']}-{case['code']}", revision_id=case["source_id"],
            source_hash=market_digest({k: v for k, v in case.items() if k != "prior_manifest"}),
            kind="settled_case", published_at=known, received_at=known,
            available_from=known, settled_at=known,
        )
        excerpts.append(Excerpt(
            evidence=ref, subject=case["code"], granularity="prior_forecast",
            source=ResearchSource.from_manifest(prior, market_digest((request.experiment_id, request.book_id,
                                                                      case["source_id"]))),
            category="counterexample" if case["comparison"] == "Counterexample" else "case",
            text=f"{case['comparison']}: {case['action']} at {case['venue']}; "
                 f"{case['entry_open']} to {case['following_open']} INR",
        ))
    return FrozenResearchContext(
        run=run, screen_json=market_json(asdict(screen)),
        excerpts=tuple(sorted(excerpts, key=lambda e: (e.subject, e.evidence.ref, e.evidence.revision_id))),
    )
