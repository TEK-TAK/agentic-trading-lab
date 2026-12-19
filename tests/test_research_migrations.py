"""Opt-in checks on the socket-only, disposable research migration cluster."""

from dataclasses import asdict
from datetime import timedelta
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from agentic_trading_lab.api import create_app
from agentic_trading_lab.connected_market import ExperimentLog, create_market_app
from agentic_trading_lab.fictional_market import market_day, opening_observations, review_times
from agentic_trading_lab.market import finalize_market, market_json, review_decision, screen_market
from agentic_trading_lab.migration_runner import MigrationError, migrate_research_database
from agentic_trading_lab.research_contracts import (
    FamilyCoverage, ForecastScore, FrozenRun, MarketManifest, PendingExport, ResearchPacket,
    ResearchRunRequest, RunCheckpoint,
)
from agentic_trading_lab.research_memory import ResearchMemory
from agentic_trading_lab.service import PaperLedgerService
from agentic_trading_lab.storage import PostgresLedgerStore


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs a disposable migration cluster.")
class ResearchMigrationTests(unittest.TestCase):
    def setUp(self):
        socket = "host=/run/r2p-test connect_timeout=3"
        database = f"migration_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses')"
            ).fetchone(), ("r2p-migration-test", ""))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{socket} dbname={database}"

    def test_repeat_preserves_legacy_ledger_and_research(self):
        # Only the ledger tables, not the D1 migration command that manages login roles.
        ledger = Path("src/agentic_trading_lab/migrations")
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute((ledger / "0001_ledger.sql").read_text())
            conn.execute("ALTER TABLE public.runs ADD COLUMN snapshot_hash text")
            for name in ("memory", "recall", "portfolio"):
                conn.execute(Path(f"scripts/research-{name}.sql").read_text())

        service = PaperLedgerService(PostgresLedgerStore(self.dsn))
        api = TestClient(create_app(service, api_token="test"))
        api.headers["Authorization"] = "Bearer test"
        self.assertEqual(api.post("/runs", json={"run_id": "original", "trade": {}}).status_code, 201)
        original = api.get("/runs/original")
        self.assertEqual(original.status_code, 200)
        tracker = Mock(spec=ExperimentLog)
        tracker.record.return_value = "fictional-run"
        memory = ResearchMemory(self.dsn, recall=True)
        client = TestClient(create_market_app(token="test", experiments=tracker, memory=memory, portfolio_enabled=True))
        client.headers["Authorization"] = "Bearer test"
        scope = {"market": "BOTH", "portfolio": "standard"}
        for step in range(4):
            response = client.post("/market", json={**scope, "stage": "advance", "step": step})
            self.assertEqual(response.status_code, 200, response.text)
        book = response.json()
        history = memory.history()
        self.assertEqual(len(history), 2)
        self.assertTrue(any("next" in row["checkpoints"] for row in history))
        reviewed_id = book["book"]["history"][0]["decision_id"]
        prior_review = memory.reopen(reviewed_id, "next")
        self.assertIn("review", prior_review)

        applied = migrate_research_database(self.dsn)
        self.assertEqual(
            applied,
            [
                "0001_runs.sql",
                "0002_evidence.sql",
                "0003_portfolio.sql",
                "0004_evaluation.sql",
                "0005_historical_and_embeddings.sql",
            ],
        )
        self.assertEqual(migrate_research_database(self.dsn), [])
        self.assertEqual(api.get("/runs/original").json(), original.json())
        self.assertEqual(service.count_events("original"), 2)
        self.assertEqual(client.post("/market", json={**scope, "stage": "book"}).json(), book)
        self.assertEqual(memory.history(), history)
        self.assertEqual(memory.reopen(reviewed_id, "next"), prior_review)

    def test_drift_missing_history_and_failed_suffix(self):
        applied = migrate_research_database(self.dsn)
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for name in applied:
                shutil.copy(Path("src/agentic_trading_lab/research_migrations") / name, root)
            last = root / applied[-1]
            contents = last.read_text()
            last.write_text(contents + "\n-- drift\n")
            with self.assertRaisesRegex(MigrationError, "history differs"):
                migrate_research_database(self.dsn, migration_dir=root)
            last.unlink()
            with self.assertRaisesRegex(MigrationError, "history differs"):
                migrate_research_database(self.dsn, migration_dir=root)
            last.write_text(contents)
            next_number = len(applied) + 1
            (root / f"{next_number + 1:04d}_failure.sql").write_text("INVALID SQL;")
            with self.assertRaisesRegex(MigrationError, f"Expected research migration {next_number:04d}"):
                migrate_research_database(self.dsn, migration_dir=root)
            (root / f"{next_number:04d}_probe.sql").write_text("CREATE TABLE research_v1.probe (id int);")
            with self.assertRaises(psycopg.errors.SyntaxError):
                migrate_research_database(self.dsn, migration_dir=root)
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT to_regclass('research_v1.probe')").fetchone(), (None,))
        self.assertEqual(migrate_research_database(self.dsn), [])

    def test_evidence_requires_explicit_scope_and_cannot_be_rewritten(self):
        migrate_research_database(self.dsn)
        insert = """
            INSERT INTO research_v1.evidence_documents (
                batch_id, scope, experiment_id, book_id, data_class, evidence_id, revision_id,
                evidence_type, issuer_id, trading_horizon, scope_level, granularity, source_path,
                title, document_sha256, publication_status, access_roles, published_at, received_at,
                available_from, requires_settlement
            ) VALUES ('fixture', %s, %s, %s, 'fictional', 'e1', 'r1', %s, 'B', 'next_session',
                      'issuer', 'filing', 'fictional.md', 'Test', repeat('a',64), 'approved',
                      ARRAY['paper_analyst'], now(), now(), now(), false)
        """
        with psycopg.connect(self.dsn) as conn:
            conn.execute("INSERT INTO research_v1.books VALUES ('trial', 'book', 'v1', 'single_exit_first')")
            conn.execute(insert, ("shared_fixture", None, None, "note"))
            conn.execute(insert, ("experiment", "trial", None, "note"))
            conn.execute(insert, ("book", "trial", "book", "lesson"))
            for values in (
                (None, None, None, "note"), ("book", None, None, "note"),
                ("book", "trial", "missing", "note"), ("shared_fixture", None, None, "lesson"),
                ("shared_fixture", "trial", "book", "note"),
            ):
                with self.subTest(values=values), self.assertRaises(psycopg.IntegrityError), conn.transaction():
                    conn.execute(insert, values)
            for statement in (
                "UPDATE research_v1.evidence_documents SET title = 'changed'",
                "DELETE FROM research_v1.evidence_documents",
                "TRUNCATE research_v1.evidence_documents CASCADE",
            ):
                with self.assertRaisesRegex(psycopg.errors.ObjectNotInPrerequisiteState, "append-only"), \
                        conn.transaction():
                    conn.execute(statement)

    def test_same_decision_in_distinct_scopes_cannot_share_steps_or_exports(self):
        migrate_research_database(self.dsn)
        day = market_day("2026-12-17")
        screen = screen_market(day)
        decision = finalize_market(screen)
        review = review_decision(decision, opening_observations(), review_times(day)["next"])
        manifest = MarketManifest(
            version="r2p.v1", batch_id="fixture", source_id="fictional", data_class="fictional",
            calendar_version="v1", content_hash="a" * 64, retrieved_at=screen.cutoff,
            permitted_uses=("paper",), expires_at=None, retention_scope="test", backup_scope="local",
            universe="six issuers", coverage=FamilyCoverage(
                market="complete", company="partial", participants="missing", macro="partial",
            ),
        )
        with psycopg.connect(self.dsn) as conn:
            for scope in (("a", "main"), ("b", "main"), ("b", "other")):
                request = ResearchRunRequest(
                    version="r2p.v1", experiment_id=scope[0], book_id=scope[1], run_id="-".join(scope),
                    market="BOTH", session="2026-12-17", horizon="next_session", batch_id="fixture",
                    policy_version=screen.policy.version,
                )
                run = FrozenRun.from_screen(request, manifest, screen, "three-role-v1")
                key = (*scope, request.run_id)
                conn.execute("INSERT INTO research_v1.books VALUES (%s,%s,%s,'single_exit_first')",
                             (*scope, request.policy_version))
                conn.execute("INSERT INTO research_v1.runs VALUES (%s,%s,%s,%s,%s,%s)",
                             (*key, request.policy_version, request.digest(), Jsonb(request.model_dump(mode="json"))))
                conn.execute("INSERT INTO research_v1.frozen_runs VALUES (%s,%s,%s,%s,%s,%s,%s)",
                             (*key, run.screen_id, run.snapshot_hash, run.digest(), Jsonb(run.model_dump(mode="json"))))
                conn.execute("INSERT INTO research_v1.run_controls VALUES (%s,%s,%s,0,'running',now())", key)
                packet = ResearchPacket(
                    version="r2p.v1", run=run, role="memory_cases", subject="B",
                    attempt=1, status="complete", evidence=(),
                )
                conn.execute("INSERT INTO research_v1.research_packets VALUES (%s,%s,%s,%s,%s)",
                             (*key, packet.digest(), packet.model_dump_json()))
                checkpoint = RunCheckpoint(
                    version="r2p.v1", run=run, stage="planned", generation=0, recorded_at=screen.cutoff,
                    deadline=screen.cutoff + timedelta(minutes=1), rechecks=0,
                    decision_id=decision.decision_id, packet_ids=(packet.digest(),),
                )
                conn.execute("INSERT INTO research_v1.run_checkpoints VALUES (%s,%s,%s,0,0,'planned',%s)",
                             (*key, checkpoint.model_dump_json()))
                conn.execute("INSERT INTO research_v1.decisions VALUES (%s,%s,%s,%s,%s)",
                             (*key, decision.decision_id, market_json(asdict(decision))))
                conn.execute("INSERT INTO research_v1.portfolio_steps VALUES (%s,%s,%s,3,%s,%s,90087,6051,'{}')",
                             (*key, review.as_of, decision.decision_id))
                conn.execute("INSERT INTO research_v1.positions VALUES (%s,%s,3,'D','NSE',39,9955)", scope)
            score = ForecastScore.from_review(run, review)
            export = PendingExport(version="r2p.v1", book_step=3, score=score)
            conn.execute("INSERT INTO research_v1.reviews VALUES (%s,%s,%s,%s,%s)",
                         (*scope, score.decision_id, score.review_id, market_json(asdict(review))))
            insert = "INSERT INTO research_v1.pending_exports VALUES (%s,%s,%s,3,%s,%s,%s)"
            params = (*scope, export.export_id, score.decision_id, score.review_id, export.model_dump_json())
            conn.execute(insert, params)
            with self.assertRaises(psycopg.errors.UniqueViolation), conn.transaction():
                conn.execute(insert, params)
            with self.assertRaises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                conn.execute("INSERT INTO research_v1.positions VALUES ('b','main',4,'B','BSE',12,6000)")
            with self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute(insert, ("b", "main", *params[2:]))
            # Matching payload scope alone cannot authorize an export of another book's review.
            sibling = export.model_dump(mode="json")
            sibling["score"]["run"]["request"]["book_id"] = "main"
            sibling["score"]["run"]["request"]["run_id"] = "b-main"
            with self.assertRaises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                conn.execute(insert, ("b", "main", *params[2:-1], Jsonb(sibling)))
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (3,))

    def test_historical_authorizations_embeddings_and_restricted_roles_fail_closed(self):
        migrate_research_database(self.dsn)
        day = market_day("2026-12-17")
        screen = screen_market(day)
        hist_manifest = MarketManifest(
            version="r2p.v1", batch_id="hist-17", source_id="upstox", data_class="historical",
            authorization_id="auth-local", calendar_version="v1", content_hash="b" * 64,
            retrieved_at=screen.cutoff, permitted_uses=("paper", "replay"), expires_at=None,
            retention_scope="local", backup_scope="local", universe="fixed sample: six issuers",
            coverage=FamilyCoverage(
                market="complete", company="complete", participants="partial", macro="complete",
            ),
        )
        fict_manifest = hist_manifest.model_copy(update={"data_class": "fictional", "authorization_id": None})
        req = ResearchRunRequest(
            version="r2p.v1", experiment_id="hist-exp", book_id="hist-book", run_id="hist-run-17",
            market="BOTH", session="2026-12-17", horizon="next_session", batch_id="hist-17",
            policy_version=screen.policy.version,
        )
        hist_run = FrozenRun.from_screen(req, hist_manifest, screen, "five-branch-v2")
        fict_run = FrozenRun.from_screen(req.model_copy(update={"run_id": "fict-run-17"}), fict_manifest, screen, "five-branch-v2")

        with psycopg.connect(self.dsn) as conn:
            with self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute("""
                    INSERT INTO research_v1.source_authorizations
                        (authorization_id, source_id, data_class, permitted_uses, prohibited_uses, terms_sha256)
                    VALUES ('bad-fyers', 'fyers', 'historical', ARRAY['paper'], ARRAY['virtual_trading_prohibited'], repeat('c', 64))
                """)
            conn.execute("""
                INSERT INTO research_v1.source_authorizations
                    (authorization_id, source_id, data_class, permitted_uses, terms_sha256)
                VALUES ('auth-local', 'upstox', 'historical', ARRAY['paper', 'replay'], repeat('d', 64)),
                       ('auth-ext', 'nse-public', 'historical', ARRAY['paper', 'external_model'], repeat('e', 64))
            """)
            conn.execute("INSERT INTO research_v1.books VALUES ('hist-exp', 'hist-book', %s, 'single_exit_first')",
                         (req.policy_version,))
            conn.execute("INSERT INTO research_v1.runs VALUES ('hist-exp','hist-book',%s,%s,%s,%s)",
                         (req.run_id, req.policy_version, req.digest(), Jsonb(req.model_dump(mode="json"))))
            with self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute("INSERT INTO research_v1.frozen_runs VALUES ('hist-exp','hist-book',%s,%s,%s,%s,%s)",
                             (req.run_id, hist_run.screen_id, hist_run.snapshot_hash, hist_run.digest(),
                              Jsonb(hist_run.model_dump(mode="json"))))
            conn.execute("INSERT INTO research_v1.book_classes VALUES ('hist-exp','hist-book','historical','auth-local')")
            conn.execute("INSERT INTO research_v1.frozen_runs VALUES ('hist-exp','hist-book',%s,%s,%s,%s,%s)",
                         (req.run_id, hist_run.screen_id, hist_run.snapshot_hash, hist_run.digest(),
                          Jsonb(hist_run.model_dump(mode="json"))))
            conn.execute("INSERT INTO research_v1.runs VALUES ('hist-exp','hist-book','fict-run-17',%s,%s,%s)",
                         (req.policy_version, fict_run.request.digest(), Jsonb(fict_run.request.model_dump(mode="json"))))
            with self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute("INSERT INTO research_v1.frozen_runs VALUES ('hist-exp','hist-book','fict-run-17',%s,%s,%s,%s)",
                             (fict_run.screen_id, fict_run.snapshot_hash, fict_run.digest(),
                              Jsonb(fict_run.model_dump(mode="json"))))

            doc_local, = conn.execute("""
                INSERT INTO research_v1.evidence_documents (
                    batch_id, scope, experiment_id, book_id, data_class, authorization_id, evidence_id, revision_id,
                    evidence_type, issuer_id, trading_horizon, scope_level, granularity, source_path,
                    title, document_sha256, publication_status, access_roles, published_at, received_at,
                    available_from, requires_settlement
                ) VALUES ('hist-17', 'book', 'hist-exp', 'hist-book', 'historical', 'auth-local', 'e-h1', 'r-h1',
                          'note', 'B', 'next_session', 'issuer', 'filing', 'filing.xml', 'Q2', repeat('1', 64),
                          'approved', ARRAY['paper_analyst'], now(), now(), now(), false)
                RETURNING document_id
            """).fetchone()
            doc_ext, = conn.execute("""
                INSERT INTO research_v1.evidence_documents (
                    batch_id, scope, experiment_id, book_id, data_class, authorization_id, evidence_id, revision_id,
                    evidence_type, issuer_id, trading_horizon, scope_level, granularity, source_path,
                    title, document_sha256, publication_status, access_roles, published_at, received_at,
                    available_from, requires_settlement
                ) VALUES ('hist-17', 'book', 'hist-exp', 'hist-book', 'historical', 'auth-ext', 'e-h2', 'r-h2',
                          'note', 'B', 'next_session', 'issuer', 'filing', 'filing2.xml', 'Q3', repeat('2', 64),
                          'approved', ARRAY['paper_analyst'], now(), now(), now(), false)
                RETURNING document_id
            """).fetchone()
            for doc_id in (doc_local, doc_ext):
                conn.execute("INSERT INTO research_v1.evidence_passages (document_id, passage_id, heading, passage) VALUES (%s, 'p1', 'H', 'Text')", (doc_id,))

            conn.execute("""
                INSERT INTO research_v1.vector_models (vector_version, dimensions, provider_mode, model_id)
                VALUES ('ext-embed-8d', 8, 'external_model', 'approved-embed-v1')
            """)
            with self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute("""
                    INSERT INTO research_v1.passage_embeddings (document_id, passage_id, vector_version, embedding)
                    VALUES (%s, 'p1', 'ext-embed-8d', '[1,0,0]'::public.vector)
                """, (doc_ext,))
            with self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute("""
                    INSERT INTO research_v1.passage_embeddings (document_id, passage_id, vector_version, embedding)
                    VALUES (%s, 'p1', 'ext-embed-8d', '[1,0,0,0,0,0,0,0]'::public.vector)
                """, (doc_local,))
            conn.execute("""
                INSERT INTO research_v1.passage_embeddings (document_id, passage_id, vector_version, embedding)
                VALUES (%s, 'p1', 'ext-embed-8d', '[1,0,0,0,0,0,0,0]'::public.vector)
            """, (doc_ext,))
            for table in ("source_authorizations", "book_classes", "vector_models", "passage_embeddings"):
                with self.subTest(table=table), self.assertRaisesRegex(
                    psycopg.errors.ObjectNotInPrerequisiteState, "append-only"
                ), conn.transaction():
                    conn.execute(sql.SQL("DELETE FROM research_v1.{}").format(sql.Identifier(table)))

        role_db = f"role_probe_{uuid4().hex}"
        with psycopg.connect("host=/run/r2p-test connect_timeout=3 dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(role_db)))
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                owner.execute(sql.SQL("DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$").format(
                    sql.Literal(role), sql.Identifier(role),
                ))
        role_dsn = f"host=/run/r2p-test connect_timeout=3 dbname={role_db}"
        migrate_research_database(role_dsn)
        access_sql = Path("scripts/supervised-access.sql").read_text()
        # Strip psql meta-command and adapt database/cluster guard for disposable role_db
        sql_body = access_sql.replace("\\set ON_ERROR_STOP on\n", "").replace(
            "current_setting('cluster_name') <> 'r2p-supervised-test'",
            "current_setting('cluster_name') <> 'r2p-migration-test'",
        ).replace(
            "current_database() <> 'postgres'", f"current_database() <> '{role_db}'"
        ).replace(
            "current_user <> 'postgres'", "current_user <> 'www-data'"
        ).replace(
            "ON DATABASE postgres", f"ON DATABASE {role_db}"
        ).replace(
            "IN DATABASE postgres", f"IN DATABASE {role_db}"
        )
        with psycopg.connect(role_dsn) as conn:
            conn.execute(sql_body)
            with conn.transaction():
                conn.execute("SET LOCAL ROLE r2p_ingest")
                conn.execute("""
                    INSERT INTO research_v1.source_authorizations
                        (authorization_id, source_id, data_class, permitted_uses, terms_sha256)
                    VALUES ('ingest-auth', 'upstox', 'historical', ARRAY['paper'], repeat('f', 64))
                """)
            for role, forbidden in (
                ("r2p_ingest", "INSERT INTO research_v1.books VALUES ('x','y','v1','single_exit_first')"),
                ("r2p_ingest", "UPDATE research_v1.source_authorizations SET source_id='other'"),
                ("r2p_checkpoint", "INSERT INTO research_v1.source_authorizations (authorization_id, source_id, data_class, permitted_uses, terms_sha256) VALUES ('a2','s','historical',ARRAY['paper'],repeat('1',64))"),
                ("r2p_trial", "INSERT INTO research_v1.trial_reviews (trial_id, review_id, review) VALUES ('t','r','{}')"),
                ("r2p_review", "INSERT INTO research_v1.trials (trial_id, plan_hash, plan) VALUES ('t',repeat('1',64),'{}')"),
            ):
                with self.subTest(role=role, forbidden=forbidden), \
                        self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
                    conn.execute(forbidden)
