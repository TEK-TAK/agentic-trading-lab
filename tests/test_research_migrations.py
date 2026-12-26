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
from agentic_trading_lab.connected_market import ExperimentLog, create_fixture_market_app as create_market_app
from agentic_trading_lab.event_journal import MarketEvent, ReplayScope, append_event, read_window
from agentic_trading_lab.event_queue import EventQueue, WorkSpec
from agentic_trading_lab.event_replay import ReplayControl, ReplayKey, ReplayStep, change_replay, replay_status, step_replay
from agentic_trading_lab.event_research import (
    ConnectedStageReceipt,
    EventResearchRequest,
    append_stage_receipt,
    read_connected_receipts,
    register_connected_run,
)
from agentic_trading_lab.event_scenarios import OIL_SCENARIO_ID
from agentic_trading_lab.evidence_records import FictionalEvidence
from agentic_trading_lab.exposure_graph import RelationshipPack, append_relationship, read_relationship_pack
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


READINESS_INSERT = """
    INSERT INTO research_v1.readiness_observations (
        source_id, adapter_version, data_class, purpose, destination, observed_at, source_ref,
        configured, authentication, permission, last_valid_receipt_at, expected_cadence_seconds,
        max_age_seconds, coverage, failure_category
    ) VALUES (
        'fixture', 'v1', 'fictional', 'paper', %(destination)s, %(observed)s, repeat('a', 64),
        true, 'not_required', 'permitted', %(receipt)s, 60, %(age)s, %(coverage)s, %(failure)s
    )
"""
OBSERVATION = {
    "destination": "local", "observed": "2026-12-17 08:59:00+05:30",
    "receipt": "2026-12-17 08:58:00+05:30", "age": 120, "coverage": "complete", "failure": None,
}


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
                "0006_readiness_observations.sql",
                "0007_ingestion_grants.sql",
                "0008_research_provenance.sql",
                "0009_market_events.sql",
                "0010_event_work.sql",
                "0011_replay_steps.sql",
                "0012_exposure_relationships.sql",
                "0013_advisory_findings.sql",
                "0014_trial_export_receipts.sql",
                "0015_drift_reports_and_drafts.sql",
                "0016_verified_human_reviews.sql",
                "0017_connected_event_research.sql",
                "0018_research_only_scopes.sql",
                "0019_collection_producers.sql",
                "0020_missions_and_leads.sql",
                "0021_positive_reviewer_governance.sql",
                "0022_market_events_lookup_idx.sql",
                "0023_virtual_trading_and_discovery.sql",
                "0024_shadow_and_skill_intelligence.sql",
            ],
        )
        self.assertEqual(migrate_research_database(self.dsn), [])
        legacy_replay_key = ReplayKey(experiment_id="demo", book_id="demo", replay_id="legacy-oil")
        legacy_replay = step_replay(
            self.dsn,
            ReplayStep(experiment_id="demo", book_id="demo", replay_id="legacy-oil", action="step", generation=0, step=0),
        )
        self.assertEqual(migrate_research_database(self.dsn), [])
        self.assertEqual(api.get("/runs/original").json(), original.json())
        self.assertEqual(service.count_events("original"), 2)
        self.assertEqual(client.post("/market", json={**scope, "stage": "book"}).json(), book)
        self.assertEqual(memory.history(), history)
        self.assertEqual(memory.reopen(reviewed_id, "next"), prior_review)
        self.assertEqual(replay_status(self.dsn, legacy_replay_key), legacy_replay)

    def test_research_scope_cannot_create_financial_state(self):
        migrate_research_database(self.dsn)
        with psycopg.connect(self.dsn) as conn:
            conn.execute(Path("src/agentic_trading_lab/migrations/0001_ledger.sql").read_text())

            def financial_state():
                tables = ("books", "book_classes", "decisions", "reviews", "portfolio_steps",
                          "positions", "pending_exports", "export_receipts")
                return [
                    conn.execute(sql.SQL("SELECT to_jsonb(t) FROM {} t ORDER BY 1").format(table)).fetchall()
                    for table in [sql.Identifier("research_v1", name) for name in tables]
                    + [sql.Identifier("public", "ledger_events")]
                ]

            def register(scope, purpose, policy="v1"):
                request = dict(version="r2p.v1", experiment_id="demo", book_id=scope,
                               run_id=scope, policy_version=policy)
                conn.execute("""
                    INSERT INTO research_v1.runs
                        (experiment_id, book_id, run_id, policy_version, request_hash, request, run_purpose)
                    VALUES ('demo',%s,%s,%s,repeat('a',64),%s,%s)
                """, (scope, scope, policy, Jsonb(request), purpose))
                frozen = dict(version="r2p.v1", request=request, screen_id="b" * 64,
                              snapshot_hash="c" * 64, manifest={"data_class": "fictional"})
                conn.execute("""
                    INSERT INTO research_v1.frozen_runs
                    VALUES ('demo',%s,%s,repeat('b',64),repeat('c',64),repeat('d',64),%s)
                """, (scope, scope, Jsonb(frozen)))

            decision = """
                INSERT INTO research_v1.decisions
                SELECT experiment_id, book_id, run_id, screen_id,
                       jsonb_build_object('decision_id',screen_id,'paper_only',true,'live_orders_enabled',false)
                FROM research_v1.frozen_runs WHERE run_id=%s
            """
            with self.assertRaises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                register("missing", "research_only")
            for scope in ("empty", "populated"):
                before = financial_state()
                if scope == "empty":
                    self.assertFalse(any(before))
                conn.execute("INSERT INTO research_v1.research_scopes VALUES ('demo',%s,'v1')", (scope,))
                for purpose, policy in (("paper_book", "v1"), ("research_only", "wrong")):
                    with self.assertRaises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                        register(scope, purpose, policy)
                register(scope, "research_only")
                with self.assertRaisesRegex(psycopg.errors.CheckViolation, "Research-only"), conn.transaction():
                    conn.execute(decision, (scope,))
                with self.assertRaisesRegex(psycopg.errors.CheckViolation, "Research-only"), conn.transaction():
                    conn.execute("""
                        INSERT INTO research_v1.portfolio_steps
                        VALUES ('demo',%s,%s,0,now(),NULL,100,0,'{}')
                    """, (scope, scope))
                self.assertEqual(financial_state(), before)
                if scope == "empty":
                    conn.execute("INSERT INTO research_v1.books VALUES ('demo','paper','v1','single_exit_first')")
                    with self.assertRaises(psycopg.errors.ForeignKeyViolation), conn.transaction():
                        register("paper", "paper_book", "wrong")
                    register("paper", "paper_book")
                    self.assertEqual(conn.execute(decision, ("paper",)).rowcount, 1)
            with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState), conn.transaction():
                conn.execute("DELETE FROM research_v1.research_scopes")

    def test_scope_collision_is_serialized_in_both_directions(self):
        migrate_research_database(self.dsn)
        book = "INSERT INTO research_v1.books VALUES ('demo',%s,'v1','single_exit_first')"
        scope = "INSERT INTO research_v1.research_scopes VALUES ('demo',%s,'v1')"
        for name, first, second in (("book", book, scope), ("research", scope, book)):
            with psycopg.connect(self.dsn) as writer, psycopg.connect(self.dsn) as other:
                writer.execute(first, (name,))
                other.execute("SET lock_timeout = '200ms'")
                with self.assertRaises(psycopg.errors.LockNotAvailable), other.transaction():
                    other.execute(second, (name,))
                writer.commit()
                with self.assertRaises(psycopg.errors.UniqueViolation), other.transaction():
                    other.execute(second, (name,))

    def test_drift_missing_history_and_failed_suffix(self):
        applied = migrate_research_database(self.dsn)
        self.assertEqual(applied[-1], "0024_shadow_and_skill_intelligence.sql")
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

    def test_upgrade_removes_old_ingest_self_registration_without_grandfathering_sources(self):
        with TemporaryDirectory() as temp:
            for migration in Path("src/agentic_trading_lab/research_migrations").glob("000[1-6]_*.sql"):
                shutil.copy(migration, temp)
            migrate_research_database(self.dsn, migration_dir=Path(temp))
        with psycopg.connect(self.dsn) as conn:
            conn.execute("""
                DO $$ BEGIN
                    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_ingest') THEN
                        CREATE ROLE r2p_ingest LOGIN NOINHERIT;
                    END IF;
                    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='r2p_reader') THEN
                        CREATE ROLE r2p_reader LOGIN NOINHERIT;
                    END IF;
                END $$;
                GRANT USAGE ON SCHEMA research_v1 TO r2p_ingest, r2p_reader;
                GRANT SELECT ON research_v1.evidence_documents TO r2p_reader;
                GRANT SELECT, INSERT ON research_v1.evidence_documents TO r2p_ingest;
                GRANT SELECT, INSERT ON research_v1.source_authorizations TO r2p_ingest;
                SET LOCAL ROLE r2p_ingest;
                INSERT INTO research_v1.source_authorizations
                    (authorization_id, source_id, data_class, permitted_uses, terms_sha256)
                VALUES ('legacy', 'demo', 'historical', ARRAY['paper'], repeat('f',64))
            """)
        self.assertEqual(migrate_research_database(self.dsn), [
            "0007_ingestion_grants.sql", "0008_research_provenance.sql", "0009_market_events.sql",
            "0010_event_work.sql", "0011_replay_steps.sql", "0012_exposure_relationships.sql",
            "0013_advisory_findings.sql", "0014_trial_export_receipts.sql",
            "0015_drift_reports_and_drafts.sql", "0016_verified_human_reviews.sql",
            "0017_connected_event_research.sql", "0018_research_only_scopes.sql",
            "0019_collection_producers.sql", "0020_missions_and_leads.sql",
            "0021_positive_reviewer_governance.sql", "0022_market_events_lookup_idx.sql",
            "0023_virtual_trading_and_discovery.sql", "0024_shadow_and_skill_intelligence.sql",
        ])
        with psycopg.connect(self.dsn) as conn:
            for role, can_append in (("r2p_ingest", True), ("r2p_reader", False)):
                self.assertEqual(conn.execute("""
                    SELECT has_table_privilege(%(role)s, 'research_v1.market_events', 'SELECT'),
                           has_table_privilege(%(role)s, 'research_v1.market_events', 'INSERT'),
                           has_table_privilege(%(role)s, 'research_v1.event_work', 'SELECT'),
                           has_column_privilege(%(role)s, 'research_v1.event_work', 'state', 'UPDATE')
                """, {"role": role}).fetchone(), (True, can_append, True, can_append))
            conn.execute("SET LOCAL ROLE r2p_ingest")
            self.assertEqual(conn.execute("SELECT authorization_id FROM research_v1.source_authorizations").fetchall(),
                             [("legacy",)])
            for table in ("ingestion_grants", "ingestion_revocations"):
                self.assertEqual(conn.execute(sql.SQL("SELECT * FROM research_v1.{}").format(
                    sql.Identifier(table))).fetchall(), [])
            with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                conn.execute("INSERT INTO research_v1.source_authorizations DEFAULT VALUES")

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

    def test_readiness_observations_are_scoped_dated_and_append_only(self):
        migrate_research_database(self.dsn)
        with psycopg.connect(self.dsn) as conn:
            conn.execute(READINESS_INSERT, OBSERVATION)
            conn.execute(READINESS_INSERT, {**OBSERVATION, "destination": "offline-reader"})
            conn.execute(READINESS_INSERT, {
                **OBSERVATION, "observed": "2026-12-17 09:00:00+05:30", "coverage": "missing", "failure": "timeout",
            })
            with self.assertRaises(psycopg.errors.UniqueViolation), conn.transaction():
                conn.execute(READINESS_INSERT, {**OBSERVATION, "observed": "2026-12-17 03:29:00+00"})
            for change in ({"receipt": "2026-12-17 09:01:00+05:30"}, {"receipt": None}, {"age": 0},
                           {"failure": "raw exception text"}, {"coverage": "ready"}, {"observed": "infinity"}):
                with self.subTest(change=change), self.assertRaises(psycopg.errors.CheckViolation), conn.transaction():
                    conn.execute(READINESS_INSERT, {**OBSERVATION, "destination": "invalid", **change})
            for statement in (
                "UPDATE research_v1.readiness_observations SET permission='denied'",
                "DELETE FROM research_v1.readiness_observations",
                "TRUNCATE research_v1.readiness_observations",
            ):
                with self.subTest(statement=statement), self.assertRaisesRegex(
                    psycopg.errors.ObjectNotInPrerequisiteState, "append-only"
                ), conn.transaction():
                    conn.execute(statement)
            self.assertEqual(conn.execute("""
                SELECT coverage, failure_category FROM research_v1.readiness_observations
                WHERE destination='local' ORDER BY observed_at
            """).fetchall(), [("complete", None), ("missing", "timeout")])

    def test_same_decision_in_distinct_scopes_cannot_share_steps_or_exports(self):
        # Create actual pre-readiness decisions and a tracking receipt before applying the suffix.
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for migration in Path("src/agentic_trading_lab/research_migrations").glob("000[1-5]_*.sql"):
                shutil.copy(migration, root)
            self.assertEqual(len(migrate_research_database(self.dsn, migration_dir=root)), 5)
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
            conn.execute("""
                INSERT INTO research_v1.export_receipts
                    (experiment_id, book_id, export_id, payload_hash, status, tracking_run_id)
                VALUES (%s, %s, %s, %s, 'confirmed', 'fixture-tracking')
            """, (*scope, export.export_id, export.digest()))
            receipts = """
                SELECT d.experiment_id, d.book_id, d.receipt::text, to_jsonb(r)::text
                FROM research_v1.decisions d
                LEFT JOIN research_v1.pending_exports p USING (experiment_id, book_id, decision_id)
                LEFT JOIN research_v1.export_receipts r USING (experiment_id, book_id, export_id)
                ORDER BY d.experiment_id, d.book_id
            """
            before = conn.execute(receipts).fetchall()
            self.assertEqual(len(before), 3)
            self.assertIn("fixture-tracking", before[-1][-1])

        self.assertEqual(migrate_research_database(self.dsn), [
            "0006_readiness_observations.sql", "0007_ingestion_grants.sql", "0008_research_provenance.sql",
            "0009_market_events.sql", "0010_event_work.sql", "0011_replay_steps.sql",
            "0012_exposure_relationships.sql", "0013_advisory_findings.sql", "0014_trial_export_receipts.sql",
            "0015_drift_reports_and_drafts.sql", "0016_verified_human_reviews.sql",
            "0017_connected_event_research.sql", "0018_research_only_scopes.sql",
            "0019_collection_producers.sql", "0020_missions_and_leads.sql",
            "0021_positive_reviewer_governance.sql", "0022_market_events_lookup_idx.sql",
            "0023_virtual_trading_and_discovery.sql", "0024_shadow_and_skill_intelligence.sql",
        ])
        self.assertEqual(migrate_research_database(self.dsn), [])
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute(receipts).fetchall(), before)
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.readiness_observations").fetchone(), (0,))

    def test_connected_event_research_upgrade_and_append_only_triggers(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            for migration in sorted(Path("src/agentic_trading_lab/research_migrations").glob("00[01][0-9]_*.sql")):
                if migration.name < "0017":
                    shutil.copy(migration, root)
            self.assertEqual(len(migrate_research_database(self.dsn, migration_dir=root)), 16)

        replay_key = ReplayKey(experiment_id="demo", book_id="demo", replay_id="pre-0017-oil")
        before_replay = step_replay(
            self.dsn,
            ReplayStep(experiment_id="demo", book_id="demo", replay_id="pre-0017-oil", action="step", generation=0, step=0),
        )
        with psycopg.connect(self.dsn) as conn:
            before_replay_rows = conn.execute(
                "SELECT scope_id, step, receipt::text, decision::text FROM research_v1.replay_steps ORDER BY scope_id, step"
            ).fetchall()

        self.assertEqual(migrate_research_database(self.dsn), [
            "0017_connected_event_research.sql", "0018_research_only_scopes.sql",
            "0019_collection_producers.sql", "0020_missions_and_leads.sql",
            "0021_positive_reviewer_governance.sql", "0022_market_events_lookup_idx.sql",
            "0023_virtual_trading_and_discovery.sql", "0024_shadow_and_skill_intelligence.sql",
        ])
        self.assertEqual(migrate_research_database(self.dsn), [])
        self.assertEqual(replay_status(self.dsn, replay_key), before_replay)

        connected_req = EventResearchRequest(
            version="r2p.v1",
            request=ResearchRunRequest(
                version="r2p.v1",
                experiment_id="conn-mig",
                book_id="paper",
                run_id="conn-mig-17",
                market="BOTH",
                session="2026-12-17",
                horizon="next_session",
                batch_id="candidate-market-17",
                policy_version="fictional-long-only-v1",
            ),
            event_scenario_id=OIL_SCENARIO_ID,
            window=0,
        )
        _, _, status = register_connected_run(self.dsn, connected_req)
        self.assertEqual(status, "admitted")

        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT scope_id, step, receipt::text, decision::text FROM research_v1.replay_steps ORDER BY scope_id, step"
                ).fetchall(),
                before_replay_rows,
            )
            for statement in (
                "UPDATE research_v1.connected_run_links SET run_id = run_id",
                "DELETE FROM research_v1.connected_run_links",
                "TRUNCATE research_v1.connected_run_links CASCADE",
                "UPDATE research_v1.connected_stage_receipts SET run_id = run_id",
                "DELETE FROM research_v1.connected_stage_receipts",
                "TRUNCATE research_v1.connected_stage_receipts CASCADE",
            ):
                with self.subTest(statement=statement), self.assertRaisesRegex(
                    psycopg.errors.ObjectNotInPrerequisiteState, "append-only"
                ), conn.transaction():
                    conn.execute(statement)
            self.assertEqual(
                conn.execute("SELECT count(*) FROM research_v1.connected_run_links").fetchone(),
                (1,),
            )
            self.assertEqual(
                conn.execute("SELECT count(*) FROM research_v1.connected_stage_receipts").fetchone(),
                (1,),
            )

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
            for table in ("source_authorizations", "book_classes", "vector_models", "passage_embeddings",
                          "ingestion_grants", "ingestion_revocations"):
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
            conn.commit()
            check_sql = (
                Path("scripts/check-supervised-access.sql")
                .read_text()
                .replace("\\set ON_ERROR_STOP on\n", "")
                .replace(
                    "current_setting('cluster_name') <> 'r2p-supervised-test'",
                    "current_setting('cluster_name') <> 'r2p-migration-test'",
                )
                .replace("current_database() <> 'postgres'", f"current_database() <> '{role_db}'")
                .replace("current_user <> session_user", "session_user NOT IN ('www-data', current_user)")
            )
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                opts = f"-c role={role}" + (" -c search_path=mlflow_tracking" if role == "r2p_tracking" else "")
                with self.subTest(check_supervised_access=role), psycopg.connect(
                    f"{role_dsn} options='{opts}'", autocommit=True
                ) as peer_conn:
                    peer_conn.execute(check_sql)
                    insert_scope = "INSERT INTO research_v1.research_scopes VALUES ('demo','notes','v1')"
                    if role == "r2p_checkpoint":
                        peer_conn.execute(insert_scope)
                    elif role == "r2p_reader":
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                            peer_conn.execute(insert_scope)

            connected_req = EventResearchRequest(
                version="r2p.v1",
                request=ResearchRunRequest(
                    version="r2p.v1",
                    experiment_id="conn-exp",
                    book_id="conn-book",
                    run_id="conn-role-17",
                    market="BOTH",
                    session="2026-12-17",
                    horizon="next_session",
                    batch_id="candidate-market-17",
                    policy_version="fictional-long-only-v1",
                ),
                event_scenario_id=OIL_SCENARIO_ID,
                window=0,
            )
            checkpoint_role_dsn = f"{role_dsn} options='-c role=r2p_checkpoint'"
            reader_role_dsn = f"{role_dsn} options='-c role=r2p_reader'"
            conn_link, conn_reserved, conn_status = register_connected_run(checkpoint_role_dsn, connected_req)
            self.assertEqual(conn_status, "admitted")
            conn_blocked = ConnectedStageReceipt.build(
                connected_req, stage="blocked", generation=0, blocked_reason="missing_oil_reference"
            )
            saved_blocked, blocked_status = append_stage_receipt(checkpoint_role_dsn, conn_blocked)
            self.assertEqual(blocked_status, "inserted")
            for allowed_dsn in (checkpoint_role_dsn, reader_role_dsn):
                self.assertEqual(
                    read_connected_receipts(
                        allowed_dsn, experiment_id="conn-exp", book_id="conn-book", run_id="conn-role-17"
                    ),
                    (conn_link, (conn_reserved, saved_blocked)),
                )
            denied_req = EventResearchRequest(
                version="r2p.v1",
                request=connected_req.request.model_copy(update={"run_id": "conn-denied-reader"}),
                event_scenario_id=OIL_SCENARIO_ID,
                window=0,
            )
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                register_connected_run(reader_role_dsn, denied_req)

            replay = ReplayScope(experiment_id="trial", book_id="sample", replay_id="test", calendar_version="dec-v1")
            evidence = FictionalEvidence.model_validate_json(
                Path("fixtures/research-to-paper/evidence-v1.json").read_bytes()
            ).records[0]
            event = MarketEvent(version="market-event.v1", data_class="fictional", observed_at=evidence.published_at,
                                affected_ids=("B",), payload=evidence)
            with conn.transaction():
                conn.execute("SET LOCAL ROLE r2p_ingest")
                conn.execute(READINESS_INSERT, OBSERVATION)
                self.assertEqual(append_event(conn, replay, event).status, "inserted")
                self.assertEqual(append_event(conn, replay, event).status, "duplicate")
                rel = RelationshipPack.model_validate_json(
                    Path("fixtures/research-to-paper/exposure-relationships-v1.json").read_bytes()
                ).relationships[0]
                self.assertEqual(append_relationship(conn, replay, rel).status, "inserted")
                self.assertEqual(append_relationship(conn, replay, rel).status, "duplicate")
                for table in ("source_authorizations", "ingestion_grants", "ingestion_revocations"):
                    conn.execute(sql.SQL("SELECT * FROM research_v1.{} LIMIT 0").format(sql.Identifier(table)))
                    with self.subTest(table=table), self.assertRaises(psycopg.errors.InsufficientPrivilege), \
                            conn.transaction():
                        conn.execute(sql.SQL("INSERT INTO research_v1.{} DEFAULT VALUES").format(sql.Identifier(table)))
            with conn.transaction():
                conn.execute("SET LOCAL ROLE r2p_reader")
                self.assertEqual(read_window(conn, replay, evidence.available_from + timedelta(seconds=1)).history,
                                 (event,))
                self.assertEqual(read_relationship_pack(conn, replay, rel.available_from + timedelta(seconds=1)).relationships,
                                 (rel,))
                self.assertEqual(conn.execute(
                    "SELECT source_id FROM research_v1.readiness_observations"
                ).fetchall(), [("fixture",)])
            queue = EventQueue(f"{role_dsn} options='-c role=r2p_ingest'", replay)
            spec = WorkSpec(cutoff=evidence.available_from + timedelta(seconds=1), kind="impact", rule_version="v1")
            job = queue.submit(event, spec)
            saved = queue.finish(queue.claim(), "fictional filing")
            reader = EventQueue(f"{role_dsn} options='-c role=r2p_reader'", replay)
            self.assertEqual(reader.status(job.work_id), saved)
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                reader.claim()
            selection = {"experiment_id": "demo", "book_id": "demo", "replay_id": "oil"}
            step = ReplayStep(**selection, action="step", generation=0, step=0)
            saved_step = step_replay(queue.database, step)
            self.assertEqual(replay_status(reader.database, ReplayKey(**selection)), saved_step)
            pause = ReplayControl(**selection, action="pause", generation=0)
            change_replay(f"{role_dsn} options='-c role=r2p_checkpoint'", pause)
            self.assertEqual(replay_status(reader.database, pause)["control"], "paused")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                step_replay(reader.database, step.model_copy(update={"replay_id": "denied"}))
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                with self.subTest(role=role), conn.transaction():
                    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                        conn.execute("UPDATE research_v1.event_work SET deadline=now()")
                    if role != "r2p_checkpoint":
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("INSERT INTO research_v1.replay_controls DEFAULT VALUES")
                    if role in ("r2p_ingest", "r2p_reader", "r2p_checkpoint"):
                        conn.execute("SELECT * FROM research_v1.advisory_assessments LIMIT 0")
                    else:
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("SELECT * FROM research_v1.advisory_assessments LIMIT 0")
                    if role not in ("r2p_ingest", "r2p_checkpoint"):
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("INSERT INTO research_v1.advisory_assessments DEFAULT VALUES")
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                        conn.execute("DELETE FROM research_v1.advisory_assessments")
                    if role in ("r2p_ingest", "r2p_reader"):
                        conn.execute("SELECT * FROM research_v1.market_events LIMIT 0")
                        conn.execute("SELECT * FROM research_v1.exposure_relationships LIMIT 0")
                    else:
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("SELECT * FROM research_v1.market_events LIMIT 0")
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("SELECT * FROM research_v1.exposure_relationships LIMIT 0")
                    if role != "r2p_ingest":
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("INSERT INTO research_v1.market_events DEFAULT VALUES")
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("INSERT INTO research_v1.exposure_relationships DEFAULT VALUES")
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute(READINESS_INSERT, {**OBSERVATION, "destination": "forbidden"})
                    if role != "r2p_reader":
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute("SELECT * FROM research_v1.readiness_observations")
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                        conn.execute("DELETE FROM research_v1.market_events")
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                        conn.execute("DELETE FROM research_v1.exposure_relationships")
                    with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                        conn.execute("DELETE FROM research_v1.readiness_observations")
                    for table, expected_rows in (("connected_run_links", 1), ("connected_stage_receipts", 2)):
                        if role in ("r2p_checkpoint", "r2p_reader"):
                            self.assertEqual(
                                conn.execute(
                                    sql.SQL("SELECT count(*) FROM research_v1.{}").format(sql.Identifier(table))
                                ).fetchone(),
                                (expected_rows,),
                            )
                        else:
                            with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                                conn.execute(
                                    sql.SQL("SELECT * FROM research_v1.{} LIMIT 0").format(sql.Identifier(table))
                                )
                        if role != "r2p_checkpoint":
                            with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                                conn.execute(
                                    sql.SQL("INSERT INTO research_v1.{} DEFAULT VALUES").format(sql.Identifier(table))
                                )
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute(
                                sql.SQL("UPDATE research_v1.{} SET run_id = run_id").format(sql.Identifier(table))
                            )
                        with self.assertRaises(psycopg.errors.InsufficientPrivilege), conn.transaction():
                            conn.execute(sql.SQL("DELETE FROM research_v1.{}").format(sql.Identifier(table)))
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
