import asyncio
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from agentic_trading_lab.market_snapshot import FictionalMarket, read_snapshot
from agentic_trading_lab.research_context import BRANCHES, FrozenResearchContext, freeze_research
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.simulator import IdempotencyConflictError
from agentic_trading_lab.specialists import (
    Claim, MockReader, PurchaseDisclosure, claim_error, dispatch, join_research,
)
from agentic_trading_lab.supervised_research import ResearchStep, supervise


def frozen_example():
    example = Path(__file__).resolve().parents[1] / "fixtures/research-to-paper/five-branch-v2.json"
    request = ResearchRunRequest.model_validate(json.loads(example.read_text())["request"])
    snapshot = read_snapshot(request, FictionalMarket(request.session), at=request.cutoff)
    with patch("agentic_trading_lab.research_memory.read_research_memory", return_value=([], [])) as read:
        context = freeze_research(request, snapshot, "fixture")
        read.assert_called_once()
    return context


class SpecialistTests(unittest.IsolatedAsyncioTestCase):
    async def test_reviewed_lessons_and_questions_are_not_trusted_claims(self):
        context = frozen_example()
        source = next(e for e in context.excerpts if e.subject == "B")
        extras = tuple(source.model_copy(update={
            "category": kind, "text": "Review this exposure",
            "evidence": source.evidence.model_copy(update={"ref": kind}),
        }) for kind in ("lesson", "review_question"))
        augmented = context.model_copy(update={"excerpts": context.excerpts + extras})
        question = next(q for q in augmented.questions("memory_cases") if q.subject == "B")
        self.assertEqual(question.reviewed_lessons, extras[:1])
        self.assertEqual(question.open_questions, extras[1:])
        self.assertEqual(await dispatch(augmented, MockReader()), await dispatch(context, MockReader()))

    async def test_parallel_readers_share_only_frozen_sources_and_distinguish_fuel_from_currency(self):
        context = frozen_example()
        original = context.model_dump_json()
        barrier = asyncio.Barrier(5)
        started = set()

        class ConcurrentReader(MockReader):
            async def read(self, question, *, objection):
                if question.role not in started:
                    started.add(question.role)
                    await asyncio.wait_for(barrier.wait(), 3)
                return await super().read(question, objection=objection)

        with patch("agentic_trading_lab.research_memory.read_research_memory", side_effect=AssertionError), \
                patch("socket.socket.connect", side_effect=AssertionError):
            rows = await dispatch(context, ConcurrentReader())
        self.assertEqual(started, set(BRANCHES))
        self.assertEqual(len(rows), 15)
        self.assertTrue(all(r.run == context.run and r.attempt == 1 for r in rows))
        self.assertEqual(context.model_dump_json(), original)
        self.assertEqual(FrozenResearchContext.model_validate_json(original), context)
        with self.assertRaises(ValidationError):
            context.excerpts[0].text = "changed"
        by_key = {(r.subject, r.role): r for r in rows}
        example = Path(__file__).resolve().parents[1] / "fixtures/research-to-paper/five-branch-v2.json"
        for role, required in json.loads(example.read_text())["branches"].items():
            self.assertLessEqual(set(required), {e.ref for e in by_key["B", role].evidence})
        bay = by_key["B", "macro_events"]
        self.assertIn("do not establish currency protection", bay.hypotheses[0])
        self.assertIn("currency hedge ratio unknown", bay.unknowns)
        self.assertTrue(any("lease costs" in c.statement for c in bay.claims))
        self.assertTrue(any("unhedged" in c.statement for c in by_key["A", "macro_events"].claims))
        self.assertIn("no settled case", by_key["A", "memory_cases"].unknowns)
        self.assertTrue(all(any(e.kind == "settled_case" for e in by_key["B", role].evidence)
                            for role in BRANCHES))
        self.assertEqual({c.subject for c in by_key["A", "sector_peers"].claims}, {"A", "B", "C"})
        self.assertEqual({c.unit for c in by_key["A", "technical_liquidity"].claims}, {"%", "units"})

    async def test_join_is_canonical_and_refuses_conflicts_or_unrelated_replies(self):
        context = frozen_example()
        rows = await dispatch(context, MockReader())
        expected = join_research(context, rows)
        self.assertEqual(expected.objections, ())
        reversed_rows = tuple(r.model_copy(update={"claims": r.claims[::-1], "evidence": r.evidence[::-1]})
                              for r in rows[::-1])
        self.assertEqual(join_research(context, reversed_rows + (rows[0],)), expected)
        other = context.run.request.model_copy(update={"book_id": "sibling"})
        for run in (context.run.model_copy(update={"request": other}),
                    context.run.model_copy(update={"snapshot_hash": "0" * 64})):
            with self.assertRaises(IdempotencyConflictError):
                join_research(context, rows + (rows[0].model_copy(update={"run": run}),))
        with self.assertRaisesRegex(IdempotencyConflictError, "Conflicting duplicate"):
            join_research(context, rows + (rows[0].model_copy(update={"claims": ()}),))

    async def test_wrong_numeric_claims_are_blocked_even_with_the_expected_citation(self):
        context = frozen_example()
        rows = await dispatch(context, MockReader())
        target = next(r for r in rows if r.role == "technical_liquidity" and r.subject == "A")
        first, *rest = target.claims
        for changes in ({"value": -first.value}, {"unit": "INR"}, {"direction": "down"},
                        {"uncertainty": "reported"}, {"statement": "False conclusion"}):
            with self.subTest(changes=changes):
                altered = target.model_copy(update={"claims": (first.model_copy(update=changes), *rest)})
                joined = join_research(context, tuple(altered if r is target else r for r in rows))
                self.assertEqual(len(joined.objections), 1)
                self.assertFalse(joined.objections[0].retryable)

    async def test_aggregate_is_not_a_disclosure_of_a_buy_in_one_stock(self):
        context = frozen_example()
        original = next(e for e in context.excerpts if e.subject == "B" and e.category == "ownership")
        deal = PurchaseDisclosure(subject="B", party="FIC-FUND", party_type="institution", side="buy",
                                  period=date(2026, 12, 16))
        claim = Claim(subject="B", predicate="institutional_buying", statement=deal.model_dump_json(),
                      citation=original.evidence.ref, purchase=deal, direction="reported", uncertainty="reported")
        aggregate = original.model_copy(update={"granularity": "exchange_aggregate", "subject": "GLOBAL"})
        self.assertIn("aggregate flow", claim_error(claim, aggregate))
        self.assertIn("issuer-specific", claim_error(claim.model_copy(update={"statement": original.text}), original))
        for kind in ("bulk_block_deal", "sast_disclosure"):
            item = original.model_copy(update={"granularity": kind, "text": deal.model_dump_json()})
            self.assertIsNone(claim_error(claim, item))
            wrong = deal.model_copy(update={"party": "another-fund"})
            self.assertIn("mismatch", claim_error(claim.model_copy(update={"purchase": wrong}), item))


class RecheckTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = frozen_example()
        self.now = datetime.now(UTC)
        self.start = ResearchStep.start(self.context, self.now, timedelta(seconds=30))
        self.saved = []

    async def test_one_focused_repair_then_no_more_work_on_reopen(self):
        calls = []

        class MissingCitation(MockReader):
            async def read(self, question, *, objection):
                calls.append((question, objection))
                reading = await super().read(question, objection=objection)
                if (question.subject, question.role, objection) == ("B", "company_ownership", None):
                    return reading.model_copy(update={"claims": reading.claims[1:]})
                return reading

        with patch("agentic_trading_lab.research_memory.read_research_memory", side_effect=AssertionError), \
                patch("agentic_trading_lab.research_reader.dated_notes", side_effect=AssertionError):
            result = await supervise(self.start, MissingCitation(), self.saved.append)
            restored = ResearchStep.model_validate_json(result.model_dump_json())
            self.assertEqual(await supervise(restored, MissingCitation(), self.saved.append), result)
        self.assertEqual(len(calls), 16)
        self.assertEqual(calls[-1][1], "missing citation")
        self.assertIn((calls[-1][0], None), calls[:-1])
        self.assertEqual(result.rechecks, 1)
        self.assertTrue(all(step.deadline == self.start.deadline for step in self.saved))
        self.assertEqual([len(step.attempts) for step in self.saved], [15, 16])
        self.assertEqual(result.verdict().decision.selected, "B")
        self.assertTrue(result.warnings)
        self.assertEqual(result.verdict().audit["stages"][-1], "rank")

    async def test_unresolved_counterexample_blocks_and_restart_cannot_replenish_budget(self):
        class IgnoresRisk(MockReader):
            async def read(self, question, *, objection):
                reading = await super().read(question, objection=objection)
                return reading.model_copy(update={"addressed": ()})

        with patch("agentic_trading_lab.supervised_research.finalize_market", side_effect=AssertionError):
            failed = await supervise(self.start, IgnoresRisk(), self.saved.append)
            self.assertIsNone(failed.verdict().decision)
            self.assertIn("unaddressed counterexample", failed.blocked_reason)
            self.assertEqual([a.attempt for a in failed.attempts if a.role == "macro_events" and a.subject == "B"],
                             [1, 2])
            reserved = ResearchStep.model_validate_json(self.saved[0].model_dump_json())
            reader = AsyncMock()
            restarted = await supervise(reserved, reader, self.saved.append)
            reader.read.assert_not_awaited()
            self.assertEqual((restarted.stage, restarted.rechecks, restarted.deadline),
                             ("blocked", 1, self.start.deadline))

    async def test_expired_deadline_timeout_and_reader_outage_are_not_empty_successes(self):
        expired = await supervise(self.start, AsyncMock(), self.saved.append, clock=lambda: self.start.deadline)
        self.assertEqual(expired.stage, "blocked")
        self.assertFalse(expired.attempts)

        class SlowReader(MockReader):
            async def read(self, question, *, objection):
                await asyncio.sleep(10)

        short = ResearchStep.start(self.context, datetime.now(UTC), timedelta(milliseconds=50))
        slow = await asyncio.wait_for(supervise(short, SlowReader(), self.saved.append), timeout=3)
        self.assertIn("deadline", slow.blocked_reason)
        reader = AsyncMock()
        reader.read.side_effect = ConnectionError("private transport detail")
        unavailable = await supervise(self.start, reader, self.saved.append)
        self.assertIsNone(unavailable.verdict().decision)
        self.assertIn("reader unavailable", unavailable.blocked_reason)
        self.assertNotIn("private transport detail", unavailable.blocked_reason)
        self.assertEqual(unavailable.rechecks, 0)
        with self.assertRaisesRegex(RuntimeError, "persistence"):
            await supervise(self.start, MockReader(), Mock(side_effect=RuntimeError("persistence failed")))
