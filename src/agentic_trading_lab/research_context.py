"""Freeze the screened universe and the permitted evidence before specialist dispatch."""

from collections import Counter
from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Literal, Self, Sequence

from pydantic import TypeAdapter, model_validator

from .market import MarketScreen, market_digest, market_json
from .market_snapshot import MarketSnapshot
from .offline_research import indicators
from .research_contracts import (
    EvidenceRef, FrozenRun, Identifier, ResearchRunRequest, Text, _Record,
)
from .simulator import ValidationError

if TYPE_CHECKING:
    from .research_pool import Database

Branch = Literal["company_ownership", "sector_peers", "macro_events", "technical_liquidity", "memory_cases"]
BRANCHES: tuple[Branch, ...] = (
    "company_ownership", "sector_peers", "macro_events", "technical_liquidity", "memory_cases",
)
_SCREEN = TypeAdapter(MarketScreen)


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


class Question(_Record):
    subject: Identifier
    role: Branch
    excerpts: tuple[Excerpt, ...]
    unknowns: tuple[Text, ...]
    reviewed_lessons: tuple[Excerpt, ...] = ()
    open_questions: tuple[Excerpt, ...] = ()
    permitted_uses: tuple[Identifier, ...] = ("paper",)
    data_class: Literal["fictional", "historical"] = "fictional"


class FrozenResearchContext(_Record):
    run: FrozenRun
    screen_json: str
    excerpts: tuple[Excerpt, ...]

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
        return self

    def questions(self, role: Branch) -> tuple[Question, ...]:
        screen = self.screen()
        companies = tuple(r.candidate.security for r in screen.ranked)
        result = []
        for stock in companies:
            own = [e for e in self.excerpts if e.subject == stock.code]
            unknowns = []
            if role == "company_ownership":
                selected = [e for e in own if e.category in ("filing", "ownership", "note")]
                if not any(e.category == "ownership" for e in selected):
                    unknowns.append("ownership not disclosed")
            elif role == "sector_peers":
                peers = {s.code for s in companies if s.industry == stock.industry}
                selected = [e for e in self.excerpts if e.subject in peers and e.category in ("filing", "sector")]
                if len(peers) < 2:
                    unknowns.append("no comparable eligible peer")
            elif role == "macro_events":
                selected = [e for e in self.excerpts if (e.subject == "GLOBAL" and e.category not in ("lesson", "review_question")) or
                            (e.subject == stock.code and e.category in ("challenge", "filing"))]
                unknowns.extend(("fuel hedge ratio unknown", "currency hedge ratio unknown"))
            elif role == "technical_liquidity":
                selected = [e for e in own if e.category in ("liquidity", "momentum", "volatility")]
            else:
                selected = [e for e in own if e.category in ("case", "counterexample")]
                if not selected:
                    unknowns.append("no settled case")
            if role != "memory_cases":
                selected.extend(e for e in own if e.category in ("case", "counterexample"))
            selected.sort(key=lambda e: (e.evidence.ref, e.evidence.revision_id))
            result.append(Question(
                subject=stock.code, role=role, excerpts=tuple(selected), unknowns=tuple(unknowns),
                reviewed_lessons=tuple(e for e in own if e.category == "lesson"),
                open_questions=tuple(e for e in own if e.category == "review_question"),
                permitted_uses=self.run.manifest.permitted_uses,
                data_class=self.run.manifest.data_class,
            ))
        return tuple(result)


def _market_excerpts(screen: MarketScreen) -> list[Excerpt]:
    records = []
    facts = [("GLOBAL", f) for f in screen.context]
    facts.extend((row.candidate.security.code, f) for row in screen.ranked for f in row.candidate.evidence)
    counts = Counter((f.document, f.revision) for _, f in facts)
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
        records.append(Excerpt(evidence=ref, subject=subject, category=fact.kind,
                               granularity=fact.kind, text=fact.text))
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
                                   text=f"{category}: {value} {unit}", value=Decimal(str(value)), unit=unit))
    return records


def freeze_research(
    request: ResearchRunRequest, snapshot: MarketSnapshot, reader_dsn: "Database", *,
    query: str = "fuel currency", vector: Sequence[float] | None = None,
    vector_version: str = "d1-synthetic-v1", allow_historical: bool = False,
) -> FrozenResearchContext:
    from .research_memory import read_research_memory

    screen = snapshot.screen
    run = FrozenRun.from_screen(request, snapshot.manifest, screen, "five-branch-v2")
    passages, cases = read_research_memory(
        reader_dsn, run, screen, query=query, vector=vector,
        vector_version=vector_version, allow_historical=allow_historical,
    )
    excerpts = _market_excerpts(screen)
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
            category="case" if kind == "settled_case" else kind,
            text_rank=item["text_rank"], vector_rank=item["vector_rank"],
        ))
    for case in cases:
        known = datetime.fromisoformat(case["known_at"])
        ref = EvidenceRef(
            ref=f"PRIOR-{case['source_id']}-{case['code']}", revision_id=case["source_id"],
            source_hash=market_digest(case), kind="settled_case", published_at=known, received_at=known,
            available_from=known, settled_at=known,
        )
        excerpts.append(Excerpt(
            evidence=ref, subject=case["code"], granularity="prior_forecast",
            category="counterexample" if case["comparison"] == "Counterexample" else "case",
            text=f"{case['comparison']}: {case['action']} at {case['venue']}; "
                 f"{case['entry_open']} to {case['following_open']} INR",
        ))
    return FrozenResearchContext(
        run=run, screen_json=market_json(asdict(screen)),
        excerpts=tuple(sorted(excerpts, key=lambda e: (e.subject, e.evidence.ref, e.evidence.revision_id))),
    )
