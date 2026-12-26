"""Dated fictional research memory. PostgreSQL tests require the disposable socket cluster."""

import asyncio
from dataclasses import asdict, replace
from datetime import datetime, timedelta
import json
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from agentic_trading_lab import research_memory
from agentic_trading_lab.fictional_market import opening_observations
from agentic_trading_lab.llm_reader import LiveLLMReader, ReaderPermissionError
from agentic_trading_lab.market import finalize_market, market_digest, market_json, review_decision
from agentic_trading_lab.market_snapshot import FictionalMarket, read_snapshot
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_context import freeze_research
from agentic_trading_lab.research_contracts import FrozenRun, ResearchRunRequest
from agentic_trading_lab.research_memory import read_research_memory
from agentic_trading_lab.research_runs import ResearchLog, research_run
from agentic_trading_lab.retrieval import SYNTHETIC_VECTOR_VERSION, session_cutoff_ist
from agentic_trading_lab.simulator import IdempotencyConflictError
from agentic_trading_lab.specialists import MockReader, dispatch


def frozen(day=17, experiment="trial", book="main"):
    session = f"2026-12-{day}"
    port = FictionalMarket(session)
    request = ResearchRunRequest(
        version="r2p.v1", experiment_id=experiment, book_id=book, run_id=f"{experiment}-{book}-{day}",
        market="BOTH", session=session, horizon="next_session", batch_id=port.source.batch_id,
        policy_version="fictional-long-only-v1",
    )
    snapshot = read_snapshot(request, port, at=request.cutoff)
    return FrozenRun.from_screen(request, snapshot.manifest, snapshot.screen, "five-branch-v2"), snapshot.screen


class ResearchMemoryFailureTests(unittest.TestCase):
    def test_conflicting_screen_does_not_open_reader_and_store_failure_is_not_empty_recall(self):
        run, screen = frozen()
        with patch("psycopg.connect", side_effect=psycopg.OperationalError("unavailable")) as connect:
            with self.assertRaises(IdempotencyConflictError):
                read_research_memory("test", run, replace(screen, snapshot_hash="0" * 64), query="fuel")
            connect.assert_not_called()
            with self.assertRaises(psycopg.OperationalError):
                read_research_memory("test", run, screen, query="fuel")


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs a disposable migration cluster.")
class ScopedRetrievalTests(unittest.TestCase):
    def setUp(self):
        socket = "host=/run/r2p-test connect_timeout=3"
        database = f"migration_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses')"
            ).fetchone(), ("r2p-migration-test", ""))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{socket} dbname={database}"
        migrate_research_database(self.dsn)
        self.run, self.screen = frozen()
        self.early = self.screen.cutoff - timedelta(minutes=20)
        with psycopg.connect(self.dsn) as conn:
            for scope in (("trial", "main"), ("sibling", "main"), ("trial", "other")):
                conn.execute("INSERT INTO research_v1.books VALUES (%s,%s,%s,'single_exit_first')",
                             (*scope, self.run.request.policy_version))

    def document(
        self, conn, revision, *, passage="reserve reserve reserve", vector="[1.0,0.0,0.0]",
        version=SYNTHETIC_VECTOR_VERSION, **overrides,
    ):
        fields = dict(
            batch_id=self.run.request.batch_id, scope="book", experiment_id="trial", book_id="main",
            evidence_id=revision, revision_id=revision, supersedes_revision_id=None,
            evidence_type="note", issuer_id="B", trading_horizon="next_session",
            scope_level="issuer", granularity="filing", document_sha256=market_digest(passage),
            publication_status="approved", access_roles=["paper_analyst"], published_at=self.early,
            received_at=self.early, available_from=self.early, requires_settlement=False,
            settlement_status=None, settled_at=None,
        )
        fields["verified_review_id"] = None
        fields.update(overrides)
        document_id, = conn.execute(
            """INSERT INTO research_v1.evidence_documents (
                   batch_id, scope, experiment_id, book_id, data_class, evidence_id, revision_id,
                   supersedes_revision_id, evidence_type, issuer_id, trading_horizon, scope_level,
                   granularity, source_path, title, document_sha256, publication_status, access_roles,
                   published_at, received_at, available_from, requires_settlement, settlement_status, settled_at,
                   verified_review_id
               ) VALUES (
                   %(batch_id)s, %(scope)s, %(experiment_id)s, %(book_id)s, 'fictional',
                   %(evidence_id)s, %(revision_id)s, %(supersedes_revision_id)s, %(evidence_type)s,
                   %(issuer_id)s, %(trading_horizon)s, %(scope_level)s, %(granularity)s, 'fixture.md',
                   'Fictional', %(document_sha256)s, %(publication_status)s, %(access_roles)s,
                   %(published_at)s, %(received_at)s, %(available_from)s, %(requires_settlement)s,
                   %(settlement_status)s, %(settled_at)s, %(verified_review_id)s
               ) RETURNING document_id""",
            fields,
        ).fetchone()
        conn.execute(
            """INSERT INTO research_v1.evidence_passages
                   (document_id, passage_id, heading, passage, synthetic_embedding, vector_version)
               VALUES (%s, 'p1', 'Fictional', %s, %s::vector, %s)""",
            (document_id, passage, vector, version),
        )

    def lookup(self, **kwargs):
        return read_research_memory(self.dsn, self.run, self.screen, **kwargs)[0]

    def test_one_read_only_snapshot_survives_a_concurrent_review(self):
        with psycopg.connect(self.dsn) as conn:
            prior = self.save_prior(conn, self.run, self.screen)
        search = research_memory._research_passages

        def publish_after_search(reader, *args, **kwargs):
            self.assertEqual(reader.execute("SHOW transaction_isolation").fetchone(), ("repeatable read",))
            self.assertEqual(reader.execute("SHOW transaction_read_only").fetchone(), ("on",))
            matches = search(reader, *args, **kwargs)
            with psycopg.connect(self.dsn) as writer:
                self.save_review(writer, self.run, prior)
            return matches

        with patch.object(research_memory, "_research_passages", side_effect=publish_after_search):
            self.assertEqual(self.recall(21), [])
        self.assertEqual(len(self.recall(21)), 3)

    def test_top_one_text_vector_and_fusion_are_unchanged_by_stronger_ineligible_matches(self):
        with psycopg.connect(self.dsn) as conn:
            self.document(conn, "eligible", passage="reserve", vector="[0.7,0.3,0.0]")
        vector = [1.0, 0.0, 0.0]
        modes = (("reserve", None, 1, None), ("unrelated", vector, None, 1), ("reserve", vector, 1, 1))
        baseline = []
        for query, embedding, text_rank, vector_rank in modes:
            row, = self.lookup(query=query, vector=embedding, limit=1)
            self.assertEqual((row["revision_id"], row["text_rank"], row["vector_rank"]),
                             ("eligible", text_rank, vector_rank))
            self.assertAlmostEqual(row["score"], ((text_rank or 0) + (vector_rank or 0)) / 61)
            baseline.append(row)
        cutoff = self.screen.cutoff
        with psycopg.connect(self.dsn) as conn:
            for name, fields in (
                ("draft", dict(publication_status="draft")),
                ("late", dict(available_from=cutoff + timedelta(minutes=4))),
                ("other_trial", dict(experiment_id="sibling")),
                ("other_book", dict(book_id="other", evidence_type="lesson")),
                ("other_batch", dict(batch_id="foreign")),
                ("role", dict(access_roles=["manager"])),
                ("other_issuer", dict(issuer_id="D")),
                ("wrong_subject", dict(issuer_id="GLOBAL")),
                ("wrong_level", dict(scope_level="market")),
                ("wrong_term", dict(trading_horizon="month")),
                ("publication", dict(published_at=cutoff, available_from=cutoff)),
                ("receipt", dict(received_at=cutoff, available_from=cutoff)),
                ("availability", dict(available_from=cutoff)),
                ("settlement", dict(settlement_status="settled", settled_at=cutoff, available_from=cutoff)),
                ("pending_note", dict(requires_settlement=True, settlement_status="unsettled")),
                ("pending_case", dict(evidence_type="settled_case", requires_settlement=True,
                                      settlement_status="unsettled")),
            ):
                self.document(conn, name, **fields)
            self.document(conn, "wrong_version", passage="different", version="other")
        for (query, embedding, _, _), original in zip(modes, baseline, strict=True):
            with self.subTest(query=query, vector=embedding):
                self.assertEqual(self.lookup(query=query, vector=embedding, limit=1), [original])
                self.assertEqual(self.lookup(query=query, vector=embedding, limit=100), [original])

    def test_scoped_revisions_and_passage_ids_cannot_suppress_or_fuse_across_owners(self):
        with psycopg.connect(self.dsn) as conn:
            self.document(conn, "v1", evidence_id="note", passage="reserve old")
            self.document(conn, "v1", evidence_id="note", scope="experiment", book_id=None,
                          passage="reserve experiment")
            self.document(conn, "v1", evidence_id="note", scope="shared_fixture", experiment_id=None,
                          book_id=None, passage="reserve public", vector="[0,1,0]")
            self.document(conn, "v2", evidence_id="note", supersedes_revision_id="v1",
                          passage="reserve current", vector="[0.8,0.2,0]")
            for version, fields in (
                ("v3", dict(available_from=self.screen.cutoff + timedelta(minutes=4))),
                ("v4", dict(publication_status="draft")),
                ("v5", dict(book_id="other")),
            ):
                self.document(conn, version, evidence_id="note", supersedes_revision_id="v2", **fields)
        matches = self.lookup(query="reserve", vector=[1, 0, 0])
        self.assertEqual([(r["scope"], r["revision_id"], r["text_rank"], r["vector_rank"], r["passage"])
                          for r in matches], [
            ("book", "v2", 1, 2, "reserve current"),
            ("experiment", "v1", 2, 1, "reserve experiment"),
            ("shared_fixture", "v1", 3, 3, "reserve public"),
        ])
        self.assertTrue(all(r["passage_id"] == "p1" and r["evidence_id"] == "note" for r in matches))
        self.assertAlmostEqual(matches[0]["score"], 1 / 61 + 1 / 62)

    def test_aggregate_fii_flow_is_provisional_market_context_only(self):
        passage = "16 December 2026 provisional net foreign portfolio buying: INR 1850 crore."
        with psycopg.connect(self.dsn) as conn:
            self.document(conn, "aggregate_fii_flow", scope="shared_fixture", experiment_id=None,
                          book_id=None, issuer_id="GLOBAL", scope_level="market",
                          granularity="exchange_aggregate", passage=passage)
            self.document(conn, "misattribution", granularity="exchange_aggregate",
                          passage="Institutions bought issuer B.")
        row, = self.lookup(query="buying", vector=[1, 0, 0])
        self.assertEqual((row["issuer_id"], row["scope_level"], row["granularity"], row["passage"]),
                         ("GLOBAL", "market", "exchange_aggregate", passage))
        self.assertEqual(row["document_sha256"], market_digest(passage))
        self.assertIsNone(row["settled_at"])
        for name in ("published_at", "received_at", "available_from"):
            self.assertEqual(datetime.fromisoformat(row[name]), self.early)
        self.assertEqual(self.lookup(query="issuer"), [])

    def test_supervisor_restarts_at_the_reserved_attempt_without_rereading_sources(self):
        class MissingCitation(MockReader):
            async def read(self, question, *, objection):
                result = await super().read(question, objection=objection)
                if (question.subject, question.role) == ("A", "company_ownership") and objection is None:
                    return result.model_copy(update={"claims": ()})
                return result

        def execute(request):
            return asyncio.run(research_run(request, reader_dsn=self.dsn, checkpoint_dsn=self.dsn,
                                            port=FictionalMarket(request.session), reader=MissingCitation()))

        with psycopg.connect(self.dsn) as conn:
            self.document(conn, "aggregate_fii_flow", scope="shared_fixture", experiment_id=None,
                          book_id=None, issuer_id="GLOBAL", scope_level="market",
                          granularity="exchange_aggregate", passage="Provisional exchange flow: INR 1850 crore.")
        request = self.run.request
        complete = execute(request)
        self.assertEqual(complete.audit["rechecks"], 1)
        self.assertEqual(complete.decision.selected, "B")
        self.assertEqual(len(complete.audit["attempts"]), 16)
        self.assertTrue(any(c["uncertainty"] == "provisional" for row in complete.audit["attempts"]
                            for c in row["claims"]))
        second = request.model_copy(update={"run_id": "crashed-before-recheck"})
        with patch("agentic_trading_lab.supervised_research.investigate", side_effect=InterruptedError):
            with self.assertRaises(InterruptedError):
                execute(second)
        reserved = ResearchLog(self.dsn, second).load()
        self.assertEqual((reserved.rechecks, len(reserved.attempts)), (1, 15))
        with patch("agentic_trading_lab.research_runs.freeze_research", side_effect=AssertionError), \
                patch("agentic_trading_lab.specialists.MockReader.read", side_effect=AssertionError):
            self.assertEqual(execute(request), complete)
            restarted = execute(second)
            self.assertIsNone(restarted.decision)
            self.assertEqual(restarted.audit["deadline"], reserved.deadline.isoformat())
            with self.assertRaises(IdempotencyConflictError):
                execute(request.model_copy(update={"book_id": "other"}))
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.research_packets").fetchone(), (31,))
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))

    def reviewed_lesson(self, conn, revision, passage):
        plan = {"trial_id": "memory", "data_class": "fictional"}
        review = {"trial_id": "memory", "action": "approve_lesson", "reference": market_digest(passage)}
        conn.execute("INSERT INTO research_v1.trials VALUES ('memory', %s, %s)", (market_digest(plan), Jsonb(plan)))
        conn.execute("""
            INSERT INTO research_v1.trial_reviews (trial_id, review_id, review, review_origin, saved_at)
            VALUES ('memory', %s, %s, 'human_review', %s)
        """, (market_digest(review), Jsonb(review), self.early))
        self.document(conn, revision, evidence_type="lesson", passage=passage, verified_review_id=market_digest(review))

    def test_reviewed_lesson_and_open_question_are_local_even_with_external_market(self):
        with psycopg.connect(self.dsn) as conn:
            self.reviewed_lesson(conn, "reviewed", "Reserve check")
            conn.execute("""
                INSERT INTO research_v1.evidence_passages (document_id, passage_id, heading, passage)
                SELECT document_id, 'question-1', 'Review', 'Reserve still adequate?'
                FROM research_v1.evidence_documents WHERE revision_id='reviewed'
            """)
        request = self.run.request
        snapshot = read_snapshot(request, FictionalMarket(request.session), at=request.cutoff)
        snapshot = replace(snapshot, manifest=snapshot.manifest.model_copy(update={
            "permitted_uses": ("paper", "external_model"),
        }))
        ctx = freeze_research(request, snapshot, self.dsn, query="reserve")
        question = next(q for q in ctx.questions("company_ownership") if q.subject == "B")
        self.assertEqual(question.permitted_uses, ("paper",))
        self.assertEqual(question.reviewed_lessons[0].source.source_id, "reviewed")
        self.assertEqual(question.open_questions[0].source.permitted_uses, ("paper",))
        before = asyncio.run(dispatch(ctx, MockReader()))
        reader = LiveLLMReader(api_base="https://omniroute-runtime:20128/v1", model_id="vio/demo", reader_dsn=self.dsn)
        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                patch.object(MockReader, "read", side_effect=AssertionError("No fallback")), \
                patch.object(reader, "read", side_effect=AssertionError("No partial fan-out")), \
                self.assertRaisesRegex(ReaderPermissionError, "external_model"):
            asyncio.run(dispatch(ctx, reader))
        for field in ("reviewed_lessons", "open_questions"):
            forged = question.model_copy(update={"permitted_uses": ("paper", "external_model"), field: ()})
            with self.assertRaisesRegex(ReaderPermissionError, "prohibited"):
                asyncio.run(reader.read(forged, objection=None))
        self.assertEqual(reader.budget.requests_used, 0)
        self.assertEqual(asyncio.run(dispatch(ctx, MockReader())), before)
        self.assertEqual(freeze_research(request, snapshot, self.dsn, query="reserve"), ctx)

    def test_book_lessons_and_confirmed_cases_are_not_ordinary_shared_notes(self):
        with psycopg.connect(self.dsn) as conn:
            self.document(conn, "case", evidence_type="settled_case", requires_settlement=True,
                          settlement_status="settled", settled_at=self.early)
            self.reviewed_lesson(conn, "lesson", "Reserve check")
            self.document(conn, "draft", evidence_type="lesson", publication_status="draft")
        matches = {r["evidence_type"]: r for r in self.lookup(query="reserve")}
        self.assertEqual(set(matches), {"settled_case", "lesson"})
        self.assertEqual(datetime.fromisoformat(matches["settled_case"]["settled_at"]), self.early)

    def save_prior(self, conn, run, screen, *, damage=None):
        request = run.request
        key = (request.experiment_id, request.book_id, request.run_id)
        conn.execute("INSERT INTO research_v1.runs VALUES (%s,%s,%s,%s,%s,%s)",
                     (*key, request.policy_version, request.digest(), Jsonb(request.model_dump(mode="json"))))
        conn.execute("INSERT INTO research_v1.frozen_runs VALUES (%s,%s,%s,%s,%s,%s,%s)",
                     (*key, run.screen_id, run.snapshot_hash, "0" * 64 if damage == "run" else run.digest(),
                      Jsonb(run.model_dump(mode="json"))))
        decision = finalize_market(screen)
        receipt = json.loads(market_json(asdict(decision)))
        if damage == "receipt":
            receipt["ranked"][0]["forecast"]["probability"] = "0.01"
        conn.execute("INSERT INTO research_v1.decisions VALUES (%s,%s,%s,%s,%s)",
                     (*key, decision.decision_id, Jsonb(receipt)))
        return decision

    def save_review(self, conn, run, decision, *, time="09:16", unclosed=False, bad_hash=False):
        quotes = opening_observations()
        if unclosed:
            key = (decision.next_session, "B", "BSE")
            quotes[key] = replace(quotes[key], capacity=0)
        at = session_cutoff_ist(decision.next_session.isoformat(), time)
        review = review_decision(decision, quotes, at)
        digest = "0" * 64 if bad_hash else market_digest(asdict(review))
        conn.execute("INSERT INTO research_v1.reviews VALUES (%s,%s,%s,%s,%s)",
                     (run.request.experiment_id, run.request.book_id, decision.decision_id,
                      digest, market_json(asdict(review))))

    def recall(self, day, **scope):
        return read_research_memory(self.dsn, *frozen(day, **scope), query="fuel")[1]

    def test_only_earlier_v2_reviews_from_this_book_qualify_and_skips_remain_observations(self):
        self.assertEqual(self.recall(21), [])
        with psycopg.connect(self.dsn) as conn:
            for scope in (("sibling", "main"), ("trial", "other")):
                run, screen = frozen(17, *scope)
                decision = self.save_prior(conn, run, screen)
                self.save_review(conn, run, decision)
            prior = self.save_prior(conn, self.run, self.screen)
            self.save_review(conn, self.run, prior, time="09:00")
        self.assertEqual(self.recall(21), [])
        with psycopg.connect(self.dsn) as conn:
            self.save_review(conn, self.run, prior)
        self.assertEqual(self.recall(18), [])
        cases = self.recall(21)
        self.assertEqual([(r["code"], r["action"], r["comparison"]) for r in cases], [
            ("B", "CONSIDER", "Consistent"), ("A", "SKIP", "Counterexample"), ("C", "SKIP", "Counterexample"),
        ])
        self.assertTrue(all(r["source_id"] == self.run.screen_id for r in cases))
        self.assertEqual(cases[0]["known_at"], "2026-12-18T09:16:00+05:30")
        self.assertIn("F-A v1", cases[1]["citations"])
        self.assertNotIn("F-A v2", cases[1]["citations"])

    def test_unclosed_holding_does_not_become_a_settled_trade(self):
        with psycopg.connect(self.dsn) as conn:
            prior = self.save_prior(conn, self.run, self.screen)
            self.save_review(conn, self.run, prior, unclosed=True)
        self.assertEqual([r["code"] for r in self.recall(21)], ["A", "C"])
        with psycopg.connect(self.dsn) as conn:
            self.save_review(conn, self.run, prior)
        with self.assertRaisesRegex(IdempotencyConflictError, "Conflicting prior reviews"):
            self.recall(21)

    def test_frozen_run_receipt_and_review_conflicts_fail_instead_of_returning_zero(self):
        for damage, scope in (("run", {}), ("receipt", {"book": "other"}), ("review", {"experiment": "sibling"})):
            run, screen = frozen(**scope)
            with psycopg.connect(self.dsn) as conn:
                prior = self.save_prior(conn, run, screen, damage=damage)
                self.save_review(conn, run, prior, bad_hash=damage == "review")
            with self.subTest(damage=damage), self.assertRaises(IdempotencyConflictError):
                self.recall(21, **scope)
        with self.assertRaises(IdempotencyConflictError):
            self.lookup(query="fuel")

    def test_multi_dimension_passage_embeddings_never_mix_with_synthetic_vectors_and_reject_mismatches(self):
        cutoff = self.screen.cutoff
        with psycopg.connect(self.dsn) as conn:
            conn.execute("""
                INSERT INTO research_v1.vector_models (vector_version, dimensions, provider_mode, model_id)
                VALUES ('local-embed-8d', 8, 'local_approved', 'approved-8d-v1')
            """)
            self.document(conn, "synthetic-only", passage="synthetic reserve", vector="[1.0,0.0,0.0]")
            for rev, passage, vec, extra in (
                ("eligible-8d", "hedged aviation fuel", "[0.8,0.6,0,0,0,0,0,0]", {}),
                ("late-8d", "hedged aviation fuel", "[1,0,0,0,0,0,0,0]", {"available_from": cutoff + timedelta(minutes=4)}),
                ("draft-8d", "hedged aviation fuel", "[1,0,0,0,0,0,0,0]", {"publication_status": "draft"}),
                ("sibling-8d", "hedged aviation fuel", "[1,0,0,0,0,0,0,0]", {"experiment_id": "sibling"}),
            ):
                self.document(conn, rev, passage=passage, vector=None, version=None, **extra)
                doc_id, = conn.execute(
                    "SELECT document_id FROM research_v1.evidence_documents WHERE revision_id = %s AND experiment_id = %s",
                    (rev, extra.get("experiment_id", "trial")),
                ).fetchone()
                conn.execute(
                    "INSERT INTO research_v1.passage_embeddings (document_id, passage_id, vector_version, embedding) VALUES (%s, 'p1', 'local-embed-8d', %s::public.vector)",
                    (doc_id, vec),
                )

        query_8d = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
        space = dict(vector_version="local-embed-8d", vector_model_id="approved-8d-v1")
        row, = self.lookup(query="unrelated", vector=query_8d, **space, limit=1)
        self.assertEqual((row["revision_id"], row["text_rank"], row["vector_rank"]), ("eligible-8d", None, 1))

        fused, = self.lookup(query="aviation", vector=query_8d, **space, limit=5)
        self.assertEqual(fused["vector_model_id"], "approved-8d-v1")
        self.assertEqual((fused["revision_id"], fused["text_rank"], fused["vector_rank"]), ("eligible-8d", 1, 1))

        syn, = self.lookup(query="unrelated", vector=[1.0, 0.0, 0.0], limit=5)
        self.assertEqual(syn["revision_id"], "synthetic-only")

        with self.assertRaisesRegex(ValueError, "8 dimensions"):
            self.lookup(query="aviation", vector=[1.0, 0.0, 0.0], **space)
        with self.assertRaisesRegex(ValueError, "registered vector space"):
            self.lookup(query="aviation", vector=query_8d, vector_version="local-embed-8d", vector_model_id="other-8d")
        with self.assertRaisesRegex(ValueError, "no text-only fallback"):
            self.lookup(query="aviation", vector=None, **space)
        with self.assertRaisesRegex(ValueError, "Unknown vector_version"):
            self.lookup(query="aviation", vector=query_8d, vector_version="missing-version")
