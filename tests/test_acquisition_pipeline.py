"""Disposable-PostgreSQL tests for Task 2.2 recoverable producer collection and cursor reconciliation."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
from fastapi.testclient import TestClient
from psycopg import sql

from agentic_trading_lab.acquisition import PreviewRequest, collect_adapter_window
from agentic_trading_lab.event_journal import MarketEvent, ReplayScope
from agentic_trading_lab.evidence_records import Economic, EvidenceRevision
from agentic_trading_lab.market import market_digest
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.readiness import source_inventory

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable socket PostgreSQL cluster.")
class AcquisitionPipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"r2p_acq_{uuid4().hex[:12]}"
        with psycopg.connect(f"{self.socket} dbname=postgres", autocommit=True) as bootstrap:
            identity = bootstrap.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
            ).fetchone()
            self.assertEqual(identity, ("r2p-migration-test", "", True))
            bootstrap.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
            for role in ("r2p_checkpoint", "r2p_reader", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                bootstrap.execute(
                    sql.SQL(
                        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) "
                        "THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$"
                    ).format(sql.Literal(role), sql.Identifier(role))
                )
        self.owner_dsn = f"{self.socket} dbname={self.db_name}"
        applied = migrate_research_database(self.owner_dsn)
        self.assertIn("0019_collection_producers.sql", applied)

        access_sql = (
            (ROOT / "scripts" / "supervised-access.sql")
            .read_text()
            .replace("\\set ON_ERROR_STOP on\n", "")
            .replace("current_setting('cluster_name') <> 'r2p-supervised-test'",
                     "current_setting('cluster_name') <> 'r2p-migration-test'")
            .replace("current_database() <> 'postgres'", f"current_database() <> '{self.db_name}'")
            .replace("current_user <> 'postgres'", "current_user <> 'www-data'")
            .replace("ON DATABASE postgres", f"ON DATABASE {self.db_name}")
            .replace("IN DATABASE postgres", f"IN DATABASE {self.db_name}")
        )
        with psycopg.connect(self.owner_dsn, autocommit=True) as owner:
            owner.execute(access_sql)

        self.ingest_dsn = f"{self.owner_dsn} user=r2p_ingest"
        self.reader_dsn = f"{self.owner_dsn} user=r2p_reader"

    def tearDown(self) -> None:
        with psycopg.connect(f"{self.socket} dbname=postgres", autocommit=True) as bootstrap:
            bootstrap.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(self.db_name))
            )

    def test_current_startup_uses_private_roles_and_never_polls_for_readiness(self):
        from agentic_trading_lab import current_startup
        from agentic_trading_lab.connected_market import start_private_api
        from agentic_trading_lab.historical_market import _write_batch_tables
        from agentic_trading_lab.market_snapshot import SourcePolicy
        from agentic_trading_lab.mission_control import MissionSpec
        from agentic_trading_lab.research_contracts import FamilyCoverage
        from tests.test_llm_reader import GATEWAY, RUNTIME

        spec = MissionSpec(mission_id="demo", experiment_id="test", scope_id="bank", replay_id="session",
                           objective="Observe only", data_class="historical")
        config = current_startup.CurrentSettings(mission=spec, feed_authorization_id="test", feed_batch_id="batch")
        env = {
            **RUNTIME, "READER_API_BASE": GATEWAY, "READER_MODEL": "vio/analyst", "MARKET_READER": "live_llm",
            "MARKET_MEMORY": "supervised", "MARKET_DATA_MODE": "current-research",
            "CURRENT_RESEARCH_JSON": config.model_dump_json(),
            "RESEARCH_V2_READER_URL": self.reader_dsn,
            "RESEARCH_V2_CHECKPOINT_URL": self.owner_dsn + " user=r2p_checkpoint",
        }
        with TemporaryDirectory() as root, patch.dict(os.environ, env, clear=True), \
                patch.object(current_startup, "_BASE", Path(root)), \
                patch.object(current_startup, "_UPSTOX", Path(root) / "missing"), \
                patch.object(current_startup, "_READER", Path(root) / "absent"), \
                patch.object(current_startup.CurrentSources, "request_json", side_effect=AssertionError), \
                patch("agentic_trading_lab.llm_reader.read_secret", side_effect=AssertionError), \
                patch("agentic_trading_lab.connected_market._rotate_token", side_effect=["operator", "viewer"]):
            for directory in ("operator", "viewer"):
                (Path(root) / directory).mkdir()
            with TestClient(start_private_api()) as client:
                self.assertEqual(client.get("/health").json()["status"], "alive")
                self.assertEqual(client.get("/market/v2/status").status_code, 401)
                response = client.get("/ready")
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["checks"], {
                    "storage": True, "bank": False, "credential_mounts": False,
                    "reader_configuration": True, "session_grants": False,
                })
                self.assertNotIn(root, response.text)
                self.assertEqual(client.post("/market/v2/advance").status_code, 404)
                url = "/market/v2/missions"
                register = {"action": "register", "mission_id": spec.mission_id, "spec": spec.model_dump(mode="json")}
                op = {"Authorization": "Bearer operator"}
                viewer = {"Authorization": "Bearer viewer"}
                self.assertEqual(client.post(url, json=register, headers=viewer).status_code, 403)
                self.assertEqual(client.post(url, json=register, headers=op).status_code, 200)
                arm = {"action": "arm", "mission_id": spec.mission_id, "expected_generation": 0}
                self.assertEqual(client.post(url, json=arm, headers=op).status_code, 503)
                status = client.get(url, params={"mission_id": spec.mission_id}, headers=viewer).json()
                self.assertEqual(status["lifecycle_state"], "unarmed")
                self.assertEqual(status["receipts"], [])

                day = datetime.now(IST).date()
                for name in ("missing", "absent"):
                    (Path(root) / name).write_text("fictional")
                directory = Path(root) / "bank" / day.isoformat()
                directory.mkdir(parents=True)
                yesterday = datetime.now(IST) - timedelta(days=1)
                policy = SourcePolicy(
                    source_id="upstox-analytics", authorization_id="test", batch_id="batch",
                    data_class="historical", permitted_uses=("paper", "external_model"), universe="test",
                    coverage=FamilyCoverage(market="complete", company="complete", participants="partial",
                                            macro="complete"), expires_at=None,
                )
                manifest = _write_batch_tables(
                    directory, source_policy=policy, calendar_version=spec.calendar_version,
                    sessions=[day + timedelta(days=i) for i in (-1, 0, 1)], expected_listings=2,
                    declared_delay_seconds=0, tables={
                        "instruments.parquet": [dict(code="A", venue=v, symbol="A", series="EQ",
                                                     valid_from=yesterday.date()) for v in ("NSE", "BSE")],
                        "bars.parquet": [dict(code="A", venue=v, interval="1d", session=yesterday.date(),
                                              revision=1, candle_at=yesterday) for v in ("NSE", "BSE")],
                    },
                )
                at = yesterday.isoformat()
                evidence = json.dumps({
                    "facts": [dict(issuer="A", document="report", revision=1, kind="filing", text="Test",
                                   source="test", published_at=at, received_at=at, available_at=at)],
                    "benchmarks": [dict(series="sector", end_session=at[:10], known_at=at, change_inr="10")],
                }).encode()
                (directory / "evidence.json").write_bytes(evidence)
                digest = spec.objective_digest()
                paths = [f"/v2/market/timings/{day}", "/v2/market/status/NSE", "/v2/market/status/BSE",
                         "/v2/market/holidays"]
                revisions = [market_digest(("current-get.v1", digest, day.isoformat(), path)) for path in paths]
                revisions.append(market_digest(("current-bank.v1", digest, day.isoformat(), manifest,
                                                sha256(evidence).hexdigest())))
                with psycopg.connect(self.owner_dsn) as owner:
                    owner.execute("""
                        INSERT INTO research_v1.source_authorizations
                            (authorization_id,source_id,data_class,permitted_uses,prohibited_uses,terms_sha256)
                        VALUES ('test','upstox-analytics','historical',ARRAY['paper','external_model'],
                                ARRAY['live_orders'],repeat('a',64))
                    """)
                    for revision in revisions:
                        owner.execute("""
                            INSERT INTO research_v1.ingestion_grants
                                (authorization_id,batch_id,revision_sha256,purpose,destination)
                            VALUES ('test','batch',%s,'paper','local')
                        """, (revision,))
                ready = client.get("/market/v2/status", headers=viewer)
                self.assertEqual(ready.status_code, 200, ready.text)
                self.assertEqual(ready.json()["provider_access"], "unverified")
                self.assertEqual(ready.json()["model_access"], "unverified")
                bars = directory / "bars.parquet"
                original = bars.read_bytes()
                bars.write_bytes(b"truncated")
                self.assertEqual(client.get("/ready").status_code, 503)
                bars.write_bytes(original)
                self.assertEqual(client.post(url, json=arm, headers=op).status_code, 200)
                with psycopg.connect(self.owner_dsn) as owner:
                    owner.execute("""
                        INSERT INTO research_v1.ingestion_revocations (grant_id)
                        SELECT grant_id FROM research_v1.ingestion_grants WHERE revision_sha256=%s
                    """, (revisions[1],))
                self.assertFalse(client.get("/ready").json()["checks"]["session_grants"])
                pause = dict(arm, action="pause", expected_generation=1)
                self.assertEqual(client.post(url, json=pause, headers=op).status_code, 200)
                self.assertEqual(client.post(url, json=dict(pause, action="resume", expected_generation=2),
                                             headers=op).status_code, 503)

    def _counts(self) -> dict[str, int]:
        with psycopg.connect(self.owner_dsn) as conn:
            row = conn.execute("""
                SELECT (SELECT count(*) FROM research_v1.collection_revisions),
                       (SELECT count(*) FROM research_v1.collection_revisions WHERE quarantined),
                       (SELECT count(*) FROM research_v1.readiness_observations),
                       (SELECT count(*) FROM research_v1.market_events),
                       (SELECT count(*) FROM research_v1.event_work),
                       (SELECT count(*) FROM research_v1.collection_cursors),
                       (SELECT count(*) FROM research_v1.books),
                       (SELECT count(*) FROM research_v1.portfolio_steps)
            """).fetchone()
        assert row is not None
        keys = (
            "revisions",
            "quarantined",
            "readiness",
            "events",
            "work",
            "cursors",
            "books",
            "steps",
        )
        return dict(zip(keys, row, strict=True))

    def test_mid_flight_crash_recovery_writes_once_and_conflicting_digest_is_quarantined(self) -> None:
        scope = ReplayScope(
            experiment_id="acq-exp",
            book_id="acq-scope",
            replay_id="oil-producer",
            calendar_version="nse-bse-v1",
        )
        cutoff_1 = datetime(2026, 12, 17, 9, 0, tzinfo=IST)
        rev_1 = EvidenceRevision(
            source_id="fixture-statistics",
            event_id="oil-brent-17",
            origin_id="brent-spot-17",
            revision=1,
            observation_date=cutoff_1.date() - timedelta(days=1),
            published_at=datetime(2026, 12, 17, 8, 30, tzinfo=IST),
            received_at=datetime(2026, 12, 17, 8, 31, tzinfo=IST),
            available_from=datetime(2026, 12, 17, 8, 32, tzinfo=IST),
            data=Economic(
                family="economic",
                issuer="GLOBAL",
                series_id="BRENT_USD",
                value=Decimal("74.50"),
                unit="USD/bbl",
            ),
        )
        event_1 = MarketEvent(
            version="market-event.v1",
            data_class="fictional",
            observed_at=datetime(2026, 12, 16, 0, 0, tzinfo=IST),
            affected_ids=("GLOBAL",),
            payload=rev_1,
        )
        req_1 = PreviewRequest(adapter="evidence-v1", cutoff=cutoff_1)

        def crash_before_cursor() -> None:
            raise RuntimeError("injected crash before collection_cursors commit")

        # 1. Crash after revision, journal, readiness, and work persistence, before cursor commit.
        with patch("socket.socket.connect", side_effect=AssertionError("No network")), \
                self.assertRaisesRegex(RuntimeError, "injected crash"):
            collect_adapter_window(
                self.ingest_dsn,
                scope,
                req_1,
                events=(event_1,),
                before_cursor_commit=crash_before_cursor,
            )

        mid_counts = self._counts()
        self.assertEqual(
            mid_counts,
            {
                "revisions": 1,
                "quarantined": 0,
                "readiness": 1,
                "events": 1,
                "work": 1,
                "cursors": 0,
                "books": 0,
                "steps": 0,
            },
        )

        # 2. Retry with identical inputs reconciles stored rows and commits cursor_seq=1 once.
        recovered = collect_adapter_window(
            self.ingest_dsn,
            scope,
            req_1,
            events=(event_1,),
        )
        self.assertEqual(recovered.status, "committed")
        self.assertTrue(recovered.cursor_advanced)
        self.assertEqual(recovered.cursor_seq, 1)
        self.assertEqual(
            self._counts(),
            {
                "revisions": 1,
                "quarantined": 0,
                "readiness": 1,
                "events": 1,
                "work": 1,
                "cursors": 1,
                "books": 0,
                "steps": 0,
            },
        )

        # Verify source_inventory sees the matched storage receipt.
        inv = source_inventory(self.reader_dsn, at=cutoff_1)
        self.assertEqual(len(inv["sources"]), 1)
        self.assertTrue(inv["sources"][0]["latest_storage_matched"])

        # 3. Repeating after cursor commit does not advance the cursor twice or duplicate effects.
        repeated = collect_adapter_window(
            self.ingest_dsn,
            scope,
            req_1,
            events=(event_1,),
        )
        self.assertEqual(repeated.status, "already_committed")
        self.assertFalse(repeated.cursor_advanced)
        self.assertEqual(repeated.cursor_seq, 1)
        self.assertEqual(self._counts()["cursors"], 1)
        self.assertEqual(self._counts()["work"], 1)

        # 4. Delivering a conflicting digest under the same (source_id, event_id, revision)
        #    quarantines the variant, preserves the original revision, adds zero work, and leaves cursor at 1.
        cutoff_2 = cutoff_1 + timedelta(minutes=15)
        conflicting_rev = rev_1.model_copy(
            update={
                "received_at": datetime(2026, 12, 17, 9, 5, tzinfo=IST),
                "available_from": datetime(2026, 12, 17, 9, 6, tzinfo=IST),
                "data": rev_1.data.model_copy(update={"value": Decimal("81.25")}),
            }
        )
        conflicting_event = event_1.model_copy(update={"payload": conflicting_rev})
        req_2 = PreviewRequest(adapter="evidence-v1", cutoff=cutoff_2)

        quarantined_res = collect_adapter_window(
            self.ingest_dsn,
            scope,
            req_2,
            events=(conflicting_event,),
        )
        self.assertEqual(quarantined_res.status, "quarantined_conflict")
        self.assertFalse(quarantined_res.cursor_advanced)
        self.assertEqual(quarantined_res.cursor_seq, 1)
        self.assertEqual(len(quarantined_res.quarantined_event_ids), 1)
        self.assertEqual(
            self._counts(),
            {
                "revisions": 2,
                "quarantined": 1,
                "readiness": 2,
                "events": 2,
                "work": 1,
                "cursors": 1,
                "books": 0,
                "steps": 0,
            },
        )
        with psycopg.connect(self.reader_dsn) as rconn:
            variants = rconn.execute(
                "SELECT content_hash, quarantined FROM research_v1.collection_revisions ORDER BY quarantined"
            ).fetchall()
        self.assertEqual(variants, [(event_1.content_hash, False), (conflicting_event.content_hash, True)])
        inv_after = source_inventory(self.reader_dsn, at=cutoff_2)
        self.assertFalse(inv_after["sources"][0]["latest_storage_matched"])

    def test_builtin_fixture_adapters_collect_under_restricted_ingest_role(self) -> None:
        cutoff = datetime(2026, 12, 17, 9, 0, tzinfo=IST)
        for adapter, cal in (("evidence-v1", "dec-v1"), ("upstox-shaped-v1", "dec-v1")):
            scope = ReplayScope(
                experiment_id="acq-builtin",
                book_id="acq-book",
                replay_id=f"run-{adapter}",
                calendar_version=cal,
            )
            res = collect_adapter_window(
                self.ingest_dsn,
                scope,
                PreviewRequest(adapter=adapter, cutoff=cutoff),
            )
            self.assertEqual(res.status, "committed")
            self.assertTrue(res.cursor_advanced)
            self.assertEqual(res.cursor_seq, 1)
            self.assertGreater(res.admitted_count, 0)
            self.assertGreater(res.work_enqueued_count, 0)
        self.assertEqual(self._counts()["books"], 0)
        self.assertEqual(self._counts()["steps"], 0)
