"""Replay the shared contract examples, not a deployed five-branch workflow."""

from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

from pydantic import ValidationError

from agentic_trading_lab.fictional_market import market_day, opening_observations, review_times
from agentic_trading_lab.market import finalize_market, market_digest, review_decision, screen_market
from agentic_trading_lab.portfolio import plan_entry
from agentic_trading_lab.pre_decision import prepare_plan
from agentic_trading_lab.research_contracts import (
    ControlState, EvidenceRef, FamilyCoverage, ForecastScore, FrozenRun, MarketManifest,
    PendingExport, ResearchPacket, ResearchRunRequest, RunCheckpoint,
)
from agentic_trading_lab.research_memory import ResearchMemory
from agentic_trading_lab.simulator import Balance, simulate_portfolio_open


EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


def branch_packets(run, screen, branches):
    refs = {}
    facts = [*screen.context, *(fact for row in screen.ranked for fact in row.candidate.evidence)]
    for fact in facts:
        ref = f"{fact.document}-R{fact.revision}"
        refs[ref] = EvidenceRef(
            ref=ref, revision_id=ref, source_hash=market_digest(asdict(fact)),
            kind="settled_case" if fact.kind == "case" else "passage",
            published_at=fact.published_at, received_at=fact.received_at,
            available_from=fact.available_at, settled_at=fact.settled_at,
        )
    for row in screen.ranked:
        for listing in row.candidate.venues:
            ref = f"{listing.security.code}-{listing.venue}"
            refs[ref] = EvidenceRef(
                ref=ref, revision_id=ref, source_hash=market_digest(asdict(listing)), kind="observation",
                published_at=listing.observed_at, received_at=listing.observed_at, available_from=listing.observed_at,
            )
    return tuple(
        ResearchPacket(
            version=run.version, run=run, role=role, subject="B", attempt=1, status="complete",
            evidence=tuple(refs[ref] for ref in citations),
        )
        for role, citations in sorted(branches.items())
    )


class ResearchHandoffTests(unittest.TestCase):
    def replay(self, graph):
        example = json.loads((EXAMPLES / f"{graph}.json").read_text(encoding="utf-8"))
        self.assertEqual(example["graph_version"], graph)
        request = ResearchRunRequest.model_validate(example["request"])
        day = market_day(request.session)
        if graph == "five-branch-v2":
            prior = example["prior_liquidity"]
            day = replace(day, listings=tuple(
                replace(item, liquidity=prior["value"])
                if (item.security.code, item.venue) == (prior["code"], prior["venue"]) else item
                for item in day.listings
            ))
        screen = screen_market(day, request.market)
        manifest = MarketManifest(
            version=request.version, batch_id=request.batch_id, source_id=graph, data_class="fictional",
            content_hash=market_digest(asdict(day)), calendar_version="dec-v1", retrieved_at=request.cutoff,
            permitted_uses=("paper",), expires_at=None, retention_scope="test", backup_scope="local",
            universe="six fictional issuers", coverage=FamilyCoverage(
                market="complete", company="partial", participants="missing", macro="partial",
            ),
        )
        run = FrozenRun.from_screen(request, manifest, screen, graph)
        if graph == "predecision-v1":
            memory = Mock(spec=ResearchMemory)
            memory.cases_before_selection.return_value = memory.confirm_decision.return_value = []
            plan = prepare_plan(request.session, request.market, "standard", memory)
            self.assertEqual([item["role"] for item in plan.audit["findings"]], example["roles"])
            self.assertEqual(plan.audit["snapshot_hash"], run.snapshot_hash)
            decision = plan.decision
            if decision is None:
                self.fail(f"Baseline research unexpectedly blocked: {plan.audit['reason']}")
            packet_ids = tuple(market_digest(item) for item in plan.audit["findings"])
        else:
            packets = branch_packets(run, screen, example["branches"])
            self.assertEqual({p.role for p in packets}, {
                "company_ownership", "sector_peers", "macro_events", "technical_liquidity", "memory_cases",
            })
            self.assertTrue(all(p.run == run and p.evidence for p in packets))
            packet_ids = tuple(p.digest() for p in packets)
            decision = finalize_market(screen)

        control = ControlState(version=run.version, request=request, generation=0,
                               state="running", updated_at=request.cutoff)
        checkpoint = RunCheckpoint(
            version=run.version, run=run, generation=control.generation, stage="planned", recorded_at=request.cutoff,
            deadline=request.cutoff + timedelta(minutes=1), rechecks=0, packet_ids=packet_ids,
            decision_id=decision.decision_id,
        )
        times = review_times(day)
        quotes = opening_observations()
        start = Balance(Decimal(decision.policy.cash_inr))
        intent, _ = plan_entry(start, decision)
        today = {(code, venue): q for (date, code, venue), q in quotes.items() if date == day.session}
        after, _, _ = simulate_portfolio_open(start, intent, today, decision.cutoff, times["first"])
        hold = ForecastScore.from_review(run, review_decision(decision, quotes, times["hold"]))
        self.assertEqual((hold.scored, hold.baseline_brier), (0, None))
        review = review_decision(decision, quotes, times["next"])
        score = ForecastScore.from_review(run, review)
        export = PendingExport(version=run.version, book_step=3, score=score)
        retry = PendingExport.model_validate_json(export.model_dump_json())
        self.assertEqual(retry.score.run, checkpoint.run)
        self.assertEqual(retry.score.run.request, control.request)
        self.assertEqual(retry.score.decision_id, checkpoint.decision_id)
        self.assertEqual({
            "snapshot_hash": run.snapshot_hash, "decision_id": checkpoint.decision_id,
            "checkpoint_id": checkpoint.digest(),
            "cash_after_open_inr": str(after.cash), "shares_after_open": after.shares,
            "scored": score.scored, "review_id": score.review_id, "export_id": retry.export_id,
            "verdict": "engineering only",
        }, example["expected"])
        return checkpoint, review

    def test_original_and_five_branch_references_are_not_interchangeable(self):
        original, review = self.replay("predecision-v1")
        candidate, _ = self.replay("five-branch-v2")
        for field in ("run_id", "batch_id", "book_id", "experiment_id"):
            self.assertNotEqual(getattr(original.run.request, field), getattr(candidate.run.request, field))
        self.assertNotEqual(original.run.snapshot_hash, candidate.run.snapshot_hash)
        self.assertTrue(set(original.packet_ids).isdisjoint(candidate.packet_ids))
        with self.assertRaisesRegex(ValidationError, "different screen"):
            ForecastScore.from_review(candidate.run, review)
