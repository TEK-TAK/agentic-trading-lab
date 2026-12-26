import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import psycopg
from psycopg import sql
from pydantic import ValidationError

from agentic_trading_lab.evidence_records import FictionalEvidence
from agentic_trading_lab.exposure_graph import (
    EventShock,
    NodeRef,
    RelationshipPack,
    RelationshipRevision,
)
from agentic_trading_lab.fundamental_features import FundamentalMacroPack
from agentic_trading_lab.market_snapshot import FictionalMarket, Surveillance, read_snapshot
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_context import (
    BRANCHES,
    SUPPLEMENTAL_BRANCHES,
    FrozenResearchContext,
    freeze_research,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import ControlRequest, ResearchLog, change_control, research_run
from agentic_trading_lab.research_worklist import WorklistConfig, attach_selective_plan
from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError as SimValidationError
from agentic_trading_lab.specialists import (
    Claim, MockReader, PurchaseDisclosure, claim_error, dispatch, join_research,
)
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.supervised_research import (
    InvestigationJob,
    ResearchStep,
    supervise,
    supervise_concurrent,
)


def frozen_example():
    example = Path(__file__).resolve().parents[1] / "fixtures/research-to-paper/five-branch-v2.json"
    request = ResearchRunRequest.model_validate(json.loads(example.read_text())["request"])
    snapshot = read_snapshot(request, FictionalMarket(request.session), at=request.cutoff)
    with patch("agentic_trading_lab.research_memory.read_research_memory", return_value=([], [])) as read:
        context = freeze_research(request, snapshot, "fixture")
        read.assert_called_once()
    return context


class SpecialistTests(unittest.IsolatedAsyncioTestCase):
    async def test_fictional_news_is_not_a_filing_and_market_flows_are_not_company_purchases(self):
        fixture = Path(__file__).resolve().parents[1] / "fixtures/research-to-paper/evidence-v1.json"
        pack = FictionalEvidence.model_validate_json(fixture.read_bytes())
        request = frozen_example().run.request
        port = FictionalMarket(request.session)
        batch = port.read(request.session)

        def snapshot(rows):
            delivered = replace(batch, day=replace(batch.day, facts=rows))
            with patch.object(FictionalMarket, "read", return_value=delivered):
                return read_snapshot(request, port, at=request.cutoff)

        publications = pack.at(request.cutoff).publications
        without_filing = snapshot(tuple(f for f in publications if f.kind != "filing"))
        self.assertFalse(without_filing.screen.ranked)
        with patch("agentic_trading_lab.research_memory.read_research_memory", return_value=([], [])):
            context = freeze_research(request, snapshot(publications), "fixture")
        company, = context.questions("company_ownership")
        self.assertEqual(sorted(e.category for e in company.excerpts), ["filing", "news", "ownership"])
        macro, = context.questions("macro_events")
        flow, = [e for e in macro.excerpts if e.granularity == "exchange_aggregate"]
        self.assertEqual(flow.subject, "GLOBAL")
        self.assertIn("1850", flow.text)
        reading = await MockReader().read(macro, objection=None)
        claim = next(c for c in reading.claims if c.citation == flow.evidence.ref)
        self.assertEqual(claim.uncertainty, "provisional")
        self.assertIn("aggregate flow", claim_error(claim.model_copy(update={"subject": "B"}), flow))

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


class SelectiveSupervisorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.examples = Path(__file__).resolve().parents[1] / "fixtures/research-to-paper"
        sample = json.loads((self.examples / "five-branch-v2.json").read_text())
        self.request = ResearchRunRequest.model_validate(sample["request"])
        self.port = FictionalMarket(self.request.session)
        self.snapshot = read_snapshot(self.request, self.port, at=self.request.cutoff)
        with patch("agentic_trading_lab.research_memory.read_research_memory", return_value=([], [])):
            self.base_context = freeze_research(self.request, self.snapshot, "fixture")
        self.fundamentals = FundamentalMacroPack.model_validate_json(
            (self.examples / "fundamentals-macro-v1.json").read_bytes()
        )
        base_rels = RelationshipPack.model_validate_json(
            (self.examples / "exposure-relationships-v1.json").read_bytes()
        )
        # Add an active supplier link G -> A before cutoff so A has a supplier dependency alongside exposure.
        stamp = self.request.cutoff - timedelta(days=5)
        supplier_a = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-supplier-ga",
            origin_id="supplier-g-to-a",
            revision=1,
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            source_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            target_node=NodeRef(kind="company", node_id="A", label="Aster Air"),
            channel="supply_chain",
            direction="negative",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.65"),
            uncertainty="medium",
            evidence_ref="DOC-SUPPLIER-GA",
            rationale="Fuel supply contract indexed to crude oil.",
        )
        self.relationships = RelationshipPack(relationships=(*base_rels.relationships, supplier_a))
        shock_ts = self.request.cutoff - timedelta(minutes=15)
        self.shock = EventShock(
            factor_id="oil",
            direction="up",
            magnitude_pct=6.0,
            source_id="fixture-statistics",
            event_id="oil-shock-17",
            revision=1,
            published_at=shock_ts,
            received_at=shock_ts,
            available_from=shock_ts,
        )

    async def test_supplemental_role_selection_mandatory_branches_frozen_citations_and_unchanged_reuse(self):
        # Cap shortlist at 2 so C is recorded as deferred while A and B are selected.
        selective_ctx = attach_selective_plan(
            self.base_context,
            self.snapshot,
            relationships=self.relationships,
            shock=self.shock,
            fundamentals_pack=self.fundamentals,
            config=WorklistConfig(shortlist_cap=2),
        )
        plan = selective_ctx.selective_plan
        self.assertIsNotNone(plan)
        by_sub = {p.subject: p for p in plan.selected}
        self.assertEqual(set(by_sub), {"A", "B"})
        self.assertEqual([d.subject for d in plan.deferred], ["C"])

        # Both A and B preserve all 5 mandatory roles; A gets exposure + supply_chain, B gets exposure + governance (institutional shift +2.5pp) + missing fx_hedge.
        self.assertEqual(by_sub["A"].mandatory_roles, BRANCHES)
        self.assertEqual(by_sub["B"].mandatory_roles, BRANCHES)
        self.assertEqual({s.role for s in by_sub["A"].supplemental}, {"exposure_analysis", "supply_chain"})
        self.assertEqual({s.role for s in by_sub["B"].supplemental}, {"exposure_analysis", "governance_review"})
        self.assertIn("missing fx_hedge", by_sub["B"].missing_evidence)
        self.assertEqual(set(selective_ctx.active_roles()), {*BRANCHES, *SUPPLEMENTAL_BRANCHES})

        now = datetime.now(UTC)
        step = ResearchStep.start(selective_ctx, now, timedelta(seconds=30))
        saved: list[ResearchStep] = []
        with patch("socket.socket.connect", side_effect=AssertionError("No network")):
            completed = await supervise(step, MockReader(), saved.append)

        self.assertEqual(completed.stage, "challenged")
        self.assertEqual(completed.verdict().decision.selected, "B")
        self.assertIn("selective_plan", completed.verdict().audit)
        # 2 companies * 5 mandatory roles (10) + A(2) + B(2) = 14 frozen specialist packets.
        self.assertEqual(len(completed.attempts), 14)
        for code in ("A", "B"):
            roles_ran = {a.role for a in completed.attempts if a.subject == code}
            self.assertTrue(set(BRANCHES) <= roles_ran)

        # Every citation in supplemental findings must match the frozen context excerpts.
        sc_finding = next(a for a in completed.attempts if (a.subject, a.role) == ("A", "supply_chain"))
        with self.assertRaisesRegex(IdempotencyConflictError, "frozen sources"):
            join_research(
                selective_ctx,
                tuple(a.model_copy(update={"evidence": ()}) if a is sc_finding else a for a in completed.attempts),
            )

        # Unchanged company deduplication: on the same snapshot & policy, add a supplier link on B only; A is unchanged and reused!
        b_sup = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-supplier-gb",
            origin_id="supplier-g-to-b",
            revision=1,
            published_at=self.request.cutoff - timedelta(days=2),
            received_at=self.request.cutoff - timedelta(days=2),
            available_from=self.request.cutoff - timedelta(days=2),
            source_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            target_node=NodeRef(kind="company", node_id="B", label="Baywing"),
            channel="supply_chain",
            direction="negative",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.40"),
            uncertainty="medium",
            evidence_ref="DOC-SUPPLIER-GB",
            rationale="Secondary fuel supply contract.",
        )
        next_req = self.request.model_copy(update={"run_id": "run-17-followup"})
        next_base = self.base_context.model_copy(update={
            "run": self.base_context.run.model_copy(update={"request": next_req}),
        })
        reused_ctx = attach_selective_plan(
            next_base,
            self.snapshot,
            relationships=RelationshipPack(relationships=(*self.relationships.relationships, b_sup)),
            shock=self.shock,
            fundamentals_pack=self.fundamentals,
            prior_steps=(completed,),
            config=WorklistConfig(shortlist_cap=2),
        )
        reused_by_sub = {p.subject: p for p in reused_ctx.selective_plan.selected}
        self.assertEqual(reused_by_sub["A"].reused_from_run_id, self.request.run_id)
        self.assertIsNone(reused_by_sub["B"].reused_from_run_id)

        seen_subjects: set[str] = set()

        class TrackingReader(MockReader):
            async def read(self, question, *, objection):
                seen_subjects.add(question.subject)
                return await super().read(question, objection=objection)

        followup = await supervise(ResearchStep.start(reused_ctx, now, timedelta(seconds=30)), TrackingReader(), [].append)
        self.assertEqual(followup.stage, "challenged")
        self.assertEqual(seen_subjects, {"B"})

    async def test_two_concurrent_investigations_and_one_retry_maximum_across_all_roles(self):
        selective_ctx = attach_selective_plan(
            self.base_context,
            self.snapshot,
            relationships=self.relationships,
            shock=self.shock,
            fundamentals_pack=self.fundamentals,
        )
        now = datetime.now(UTC)

        # 1. Single retry shared across mandatory + supplemental roles: supplemental failure consumes the sole retry.
        class SupplementalGlitchReader(MockReader):
            def __init__(self):
                self.calls = 0

            async def read(self, question, *, objection):
                self.calls += 1
                reading = await super().read(question, objection=objection)
                if (question.subject, question.role, objection) == ("A", "supply_chain", None):
                    return reading.model_copy(update={"claims": ()})
                return reading

        glitch_reader = SupplementalGlitchReader()
        saved_one: list[ResearchStep] = []
        start_step = ResearchStep.start(selective_ctx, now, timedelta(seconds=30))
        recovered = await supervise(start_step, glitch_reader, saved_one.append)
        self.assertEqual((recovered.stage, recovered.rechecks, recovered.deadline), ("challenged", 1, start_step.deadline))

        # Two simultaneous retryable failures (one mandatory, one supplemental) do NOT retry and block the run.
        class DoubleGlitchReader(MockReader):
            async def read(self, question, *, objection):
                reading = await super().read(question, objection=objection)
                if objection is None and (question.subject, question.role) in {
                    ("B", "company_ownership"), ("A", "supply_chain"),
                }:
                    return reading.model_copy(update={"claims": ()})
                return reading

        blocked = await supervise(start_step, DoubleGlitchReader(), [].append)
        self.assertEqual((blocked.stage, blocked.rechecks), ("blocked", 0))

        # 2. Four investigations submitted together execute at most 2 concurrently (RESEARCH_WORKERS == 2).
        jobs: list[InvestigationJob] = []
        for idx in range(4):
            req_i = self.request.model_copy(update={"run_id": f"conc-{idx}"})
            ctx_i = selective_ctx.model_copy(update={"run": selective_ctx.run.model_copy(update={"request": req_i})})
            jobs.append(InvestigationJob(
                step=ResearchStep.start(ctx_i, now, timedelta(seconds=20 + idx)),
                save=lambda _s: None,
            ))

        in_flight = 0
        max_seen = 0
        first_pair = asyncio.Event()

        class ConcurrencyReader(MockReader):
            async def read(self, question, *, objection):
                await asyncio.sleep(0.005)
                return await super().read(question, objection=objection)

        orig_supervise = supervise

        async def tracked_supervise(step, reader, save, **kwargs):
            nonlocal in_flight, max_seen
            in_flight += 1
            max_seen = max(max_seen, in_flight)
            if max_seen == 2:
                first_pair.set()
            try:
                await asyncio.wait_for(first_pair.wait(), timeout=2)
                return await orig_supervise(step, reader, save, **kwargs)
            finally:
                in_flight -= 1

        with patch("agentic_trading_lab.supervised_research.supervise", side_effect=tracked_supervise), \
                patch("socket.socket.connect", side_effect=AssertionError("No network")):
            results = await supervise_concurrent(jobs, ConcurrencyReader())

        self.assertEqual(max_seen, 2)
        self.assertEqual(len(results), 4)
        for job, res in zip(jobs, results, strict=True):
            self.assertEqual(res.stage, "challenged")
            self.assertEqual(res.deadline, job.step.deadline)

        with self.assertRaises(SimValidationError):
            await supervise_concurrent(jobs, MockReader(), max_concurrent=3)


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class SelectivePauseRestartBookTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        socket = "host=/run/r2p-test connect_timeout=3"
        database = f"selective_sup_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
            ).fetchone(), ("r2p-migration-test", "", True))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{socket} dbname={database}"
        migrate_research_database(self.dsn)
        self.examples = Path(__file__).resolve().parents[1] / "fixtures/research-to-paper"

    async def test_pause_after_retry_reservation_rejects_stale_reply_blocks_entry_and_retains_exit_review(self):
        # Step 1: Establish a held position (12 shares of B on BSE) on 2026-12-17.
        req_17 = ResearchRunRequest(
            version="r2p.v1", experiment_id="selective-exp", book_id="book-1", run_id="run-17",
            market="BOTH", session="2026-12-17", horizon="next_session",
            batch_id="candidate-market-17", policy_version="fictional-long-only-v1",
        )
        verdict_17 = await research_run(req_17, reader_dsn=self.dsn, checkpoint_dsn=self.dsn,
                                        port=FictionalMarket(req_17.session), reader=MockReader())
        self.assertEqual(verdict_17.decision.selected, "B")
        advance_book(self.dsn, AdvanceRequest(request=req_17, step=0, generation=0), reader_dsn=self.dsn)
        step1_cp = advance_book(self.dsn, AdvanceRequest(request=req_17, step=1, generation=0), reader_dsn=self.dsn)
        self.assertEqual(step1_cp["shares"], 12)
        self.assertEqual(step1_cp["positions"][0]["code"], "B")

        # Step 2: On 2026-12-18, run a selective investigation with supplemental exposure_analysis.
        req_18 = ResearchRunRequest(
            version="r2p.v1", experiment_id="selective-exp", book_id="book-1", run_id="run-18",
            market="BOTH", session="2026-12-18", horizon="next_session",
            batch_id="candidate-market-18", policy_version="fictional-long-only-v1",
        )
        port_18 = FictionalMarket("2026-12-18")
        snap_18 = read_snapshot(req_18, port_18, at=req_18.cutoff)
        base_ctx_18 = freeze_research(req_18, snap_18, self.dsn)
        rels = RelationshipPack.model_validate_json((self.examples / "exposure-relationships-v1.json").read_bytes())
        funds = FundamentalMacroPack.model_validate_json((self.examples / "fundamentals-macro-v1.json").read_bytes())
        shock_ts = req_18.cutoff - timedelta(minutes=10)
        shock = EventShock(
            factor_id="oil", direction="up", magnitude_pct=5.0,
            source_id="fixture-statistics", event_id="oil-18", revision=1,
            published_at=shock_ts, received_at=shock_ts, available_from=shock_ts,
        )
        sel_ctx_18 = attach_selective_plan(
            base_ctx_18, snap_18, relationships=rels, shock=shock, fundamentals_pack=funds,
        )

        log_18 = ResearchLog(self.dsn, req_18)
        now = datetime.now(UTC)
        initial_step = ResearchStep.start(sel_ctx_18, now, timedelta(seconds=30))
        original_deadline = initial_step.deadline
        log_18.save(initial_step)

        class PauseOnRetryReader(MockReader):
            def __init__(self, dsn: str):
                self.dsn = dsn

            async def read(self, question, *, objection):
                reading = await super().read(question, objection=objection)
                if (question.subject, question.role, objection) == ("A", "exposure_analysis", None):
                    return reading.model_copy(update={"claims": ()})
                if objection is not None:
                    # Operator pauses (gen -> 1) and resumes (gen -> 2) while retry is in flight!
                    change_control(self.dsn, ControlRequest(request=req_18, generation=0, action="pause"))
                    change_control(self.dsn, ControlRequest(request=req_18, generation=1, action="resume"))
                return reading

        # Generation-0 worker finishes retry read, but check_active / save rejects its stale generation-0 reply!
        def check_gen0() -> None:
            with psycopg.connect(self.dsn) as c:
                from agentic_trading_lab.research_runs import require_running
                require_running(c, req_18, 0)

        with self.assertRaises(IdempotencyConflictError):
            await supervise(initial_step, PauseOnRetryReader(self.dsn), log_18.save, check_active=check_gen0)

        # Persisted checkpoint in PostgreSQL has stage='challenged', rechecks=1, empty estimates, and unchanged deadline!
        reloaded_log = ResearchLog(self.dsn, req_18)
        persisted = reloaded_log.load(self.dsn)
        self.assertIsNotNone(persisted)
        self.assertEqual((persisted.stage, persisted.rechecks, persisted.estimates, persisted.deadline),
                         ("challenged", 1, (), original_deadline))

        # Stale generation-0 save attempt directly on ResearchLog is also rejected.
        with self.assertRaises(IdempotencyConflictError):
            reloaded_log.save(persisted.model_copy(update={"stage": "blocked", "blocked_reason": "stale"}))

        # Resume under generation=2 after deadline expiry: consumed retry is NOT replenished, deadline unchanged, run blocked.
        resumed_step = persisted.model_copy(update={"generation": 2})
        never_called = AsyncMock()
        final_step = await supervise(
            resumed_step, never_called, reloaded_log.save, clock=lambda: original_deadline,
        )
        never_called.read.assert_not_awaited()
        self.assertEqual((final_step.stage, final_step.rechecks, final_step.deadline),
                         ("blocked", 1, original_deadline))
        self.assertIsNone(final_step.verdict().decision)

        # Step 3: Even though 2026-12-18 new entries are blocked, eligible exit review of held B succeeds!
        plan_18 = advance_book(self.dsn, AdvanceRequest(request=req_18, step=2, generation=2), reader_dsn=self.dsn)
        self.assertIsNone(plan_18["decision_id"])
        exit_18 = advance_book(self.dsn, AdvanceRequest(request=req_18, step=3, generation=2), reader_dsn=self.dsn)
        self.assertEqual(exit_18["shares"], 0)
        self.assertEqual(exit_18["positions"], [])
        self.assertEqual(exit_18["fills"][0]["step"]["action"], "EXIT")
