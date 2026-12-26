"""V2 admission and connection ownership. SQL checks use a new disposable database only."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
import os
from threading import Event
from time import monotonic, sleep
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql

from agentic_trading_lab import supervised_book, supervised_research
from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_pool import ACQUIRE_SECONDS, LOCK_MS, ResearchPools, export_session
from agentic_trading_lab.research_runs import ResearchLog, research_run
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.market_snapshot import FictionalMarket
from agentic_trading_lab.supervised_api import ManualRuns


SOCKET = "host=/run/r2p-test connect_timeout=3"
OPERATOR = {"Authorization": "Bearer operator"}
VIEWER = {"Authorization": "Bearer viewer"}
API = "/market/v2"


def request_for(name="pool"):
    return ResearchRunRequest(
        version="r2p.v1", experiment_id=name, book_id="standard", run_id=name,
        market="BOTH", session="2026-12-17", horizon="next_session",
        batch_id="candidate-market-17", policy_version="fictional-long-only-v1",
    )


def make_app(dsn, reader=None):
    return create_market_app(
        token="operator", viewer_token="viewer", reader=reader,
        supervised_dsn=f"{dsn} application_name=pool_writer",
        reader_dsn=f"{dsn} application_name=pool_reader",
    )


class PoolBoundaryTests(unittest.TestCase):
    def test_completion_during_a_status_read_is_not_a_worker_interruption(self):
        jobs = ManualRuns(SOCKET, SOCKET, None)
        self.addCleanup(jobs.executor.shutdown)
        pending = {"control": "running", "generation": 0, "ready": False, "error": None}
        finished = {**pending, "ready": True}
        with patch("agentic_trading_lab.supervised_api.run_status", side_effect=[pending.copy(), finished]):
            self.assertEqual(jobs.status("pool"), finished)
        with patch("agentic_trading_lab.supervised_api.run_status", return_value=pending):
            self.assertIn("interrupted", jobs.status("pool")["error"])

    def test_deployed_without_lifespan_fails_closed_after_authentication(self):
        with patch.dict(os.environ, MARKET_MEMORY="supervised"), \
                patch("psycopg.connect", side_effect=AssertionError("unpooled checkout")), \
                patch("agentic_trading_lab.connected_market.MlflowClient", side_effect=AssertionError):
            app = make_app(SOCKET)
            with closing(TestClient(app)) as client:
                self.assertEqual(client.get(f"{API}/status").status_code, 401)
                self.assertEqual(client.post(f"{API}/start", headers=VIEWER, json={}).status_code, 403)
                for response in (
                    client.get(f"{API}/status", headers=VIEWER),
                    client.post(f"{API}/start", headers=OPERATOR, json=request_for().model_dump(mode="json")),
                    client.post(f"{API}/tracking-retry", headers=OPERATOR,
                                json={"run_id": "pool", "export_id": "a" * 64}),
                ):
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.headers["Retry-After"], "1")

    def test_direct_factory_without_lifespan_still_closes_the_requested_reader(self):
        with patch.dict(os.environ, MARKET_MEMORY=""), patch("psycopg.connect") as connect:
            connect.return_value.execute.return_value.fetchall.return_value = []
            with closing(TestClient(make_app(SOCKET))) as client:
                self.assertEqual(client.get(f"{API}/status", headers=VIEWER).json(), {"runs": []})
            connect.assert_called_once_with(f"{SOCKET} application_name=pool_reader")
            connect.return_value.close.assert_called_once()

    def test_readiness_is_read_only_and_configuration_is_not_delivery(self):
        with patch.dict(os.environ, MARKET_MEMORY="", MARKET_READER="live_llm",
                        READER_MODEL="vio/reader", EMBEDDING_MODEL="vio/vector",
                        READER_DEEP_MODEL="vio/critic", OMNIROUTE_DEEP_MODEL="vio/critic",
                        READER_API_BASE="https://omniroute-runtime:20128/v1",
                        EMBEDDING_API_BASE="https://omniroute-runtime:20128/v1",
                        OMNIROUTE_READER_MODEL="vio/reader", OMNIROUTE_EMBEDDING_MODEL="vio/vector",
                        EMBEDDING_VECTOR_VERSION="demo-v1",
                        READER_API_KEY_FILE="/run/secrets/omniroute_reader",
                        EMBEDDING_API_KEY_FILE="/run/secrets/omniroute_embedding",
                        UPSTOX_TOKEN_FILE=__file__), \
                patch("psycopg.connect") as connect, \
                patch("socket.socket.connect", side_effect=AssertionError("Unexpected network request")), \
                patch("agentic_trading_lab.db_config.read_secret", side_effect=AssertionError("Secret read")), \
                closing(TestClient(make_app(SOCKET))) as client:
            conn = connect.return_value
            cursor = conn.execute.return_value
            cursor.fetchall.return_value = []
            def aggregate():
                if "research_packets" in conn.execute.call_args.args[0]:
                    return (45, 1800, 24000)
                return (1,)

            cursor.fetchone.side_effect = aggregate
            url = f"{API}/status?readiness=true"
            self.assertEqual(client.get(url).status_code, 401)
            self.assertEqual(client.get(url + "&run_id=trial", headers=VIEWER).status_code, 422)
            self.assertEqual(client.get(url + "&export=true", headers=OPERATOR).status_code, 422)
            connect.assert_not_called()
            for role in (VIEWER, OPERATOR):
                response = client.get(url, headers=role)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn(__file__, response.text)
                body = response.json()
                self.assertEqual(body["reader_socket"]["live_packets"], 45)
                market = body["market_socket"]
                self.assertTrue(market["upstox_analytics"]["configured"])
                for source in (body["reader_socket"], body["embedding_socket"],
                               market["upstox_analytics"], market["public_macro_and_disclosures"]):
                    self.assertEqual(source["status"], "unverified")
                    self.assertIsNone(source["observed_at"])
                    self.assertTrue(source["reason"])

            with patch.dict(os.environ, UPSTOX_TOKEN_FILE="/not-mounted/example", READER_MODEL=__file__):
                response = client.get(url, headers=VIEWER)
                self.assertFalse(response.json()["reader_socket"]["configured"])
                self.assertNotIn(__file__, response.text)
                self.assertNotIn("/not-mounted", response.text)
                self.assertEqual(response.json()["market_socket"]["upstox_analytics"], market["upstox_analytics"])
            with patch.dict(os.environ, UPSTOX_TOKEN_FILE=" ", MARKET_READER="mock", EMBEDDING_MODEL=""):
                body = client.get(url, headers=VIEWER).json()
                for source in (body["market_socket"]["upstox_analytics"], body["reader_socket"],
                               body["embedding_socket"]):
                    self.assertFalse(source["configured"])
                    self.assertEqual(source["status"], "unconfigured")
            self.assertEqual(client.get(f"{API}/status", headers=VIEWER).json(), {"runs": []})
            self.assertTrue(all(c.args == (f"{SOCKET} application_name=pool_reader",)
                                for c in connect.call_args_list))
            statements = [c.args[0].strip() for c in conn.execute.call_args_list]
            self.assertEqual(statements.count("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"),
                             connect.call_count)
            self.assertTrue(all(s.startswith(("SET ", "SELECT ")) for s in statements))

    def test_network_and_mixed_dsn_are_not_supervised_socket_pools(self):
        for dsn in ("host=localhost", "host=/run/r2p-test,localhost", f"{SOCKET} hostaddr=127.0.0.1"):
            with self.subTest(dsn=dsn), self.assertRaises(ValueError):
                ResearchPools(dsn, SOCKET)

    def test_failed_publication_closes_the_dedicated_session_and_releases_its_slot(self):
        writer = ResearchPools(f"{SOCKET} application_name=pool_writer", SOCKET).writer
        with patch.object(type(writer), "closed", False), patch("psycopg.connect") as connect:
            with self.assertRaises(ConnectionError), export_session(writer):
                raise ConnectionError("tracker unavailable")
            connect.return_value.close.assert_called_once()
            with export_session(writer):
                self.assertEqual(connect.call_args.args[0], f"{SOCKET} application_name=pool_writer")
            self.assertEqual(connect.return_value.close.call_count, 2)


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs a disposable migration cluster.")
class ResearchPoolTests(unittest.TestCase):
    def setUp(self):
        database = f"pool_test_{uuid4().hex}"
        with psycopg.connect(f"{SOCKET} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses')"
            ).fetchone(), ("r2p-migration-test", ""))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{SOCKET} dbname={database}"
        migrate_research_database(self.dsn)
        self.request = request_for()
        self.body = {"request": self.request.model_dump(mode="json"), "generation": 0}
        self.enterContext(patch("agentic_trading_lab.connected_market.MlflowClient", side_effect=AssertionError))

    def counts(self):
        with psycopg.connect(self.dsn) as conn:
            return {table: conn.execute(sql.SQL("SELECT count(*) FROM research_v1.{}").format(
                sql.Identifier(table))).fetchone()[0] for table in (
                    "books", "runs", "run_controls", "run_checkpoints", "portfolio_steps",
                    "positions", "decisions", "reviews", "pending_exports", "export_receipts",
                )}

    def assert_idle(self, pools):
        for pool in (pools.reader, pools.writer):
            stats = pool.get_stats()
            self.assertEqual(stats["requests_waiting"], 0)
            self.assertEqual(stats["pool_available"], stats["pool_size"], stats)

    def assert_busy(self, response, started, expected):
        elapsed = monotonic() - started
        self.assertEqual(response.status_code, 503, response.text[:200])
        self.assertEqual(response.headers["Retry-After"], "1")
        self.assertGreaterEqual(elapsed, expected * 0.85)
        self.assertLess(elapsed, expected + 1.5)
        return round(elapsed * 1000)

    def test_five_branches_release_both_roles_for_operator_viewer_and_pause_then_drain(self):
        ready, release = Event(), Event()
        roles = set()

        class DelayedReader(MockReader):
            async def read(self, question, *, objection):
                roles.add(question.role)
                if len(roles) == 5:
                    ready.set()
                await asyncio.to_thread(release.wait, 10)
                return await super().read(question, objection=objection)

        app = make_app(self.dsn, DelayedReader())
        pools = app.state.research_pools
        with TestClient(app, headers=OPERATOR) as operator, closing(TestClient(app, headers=VIEWER)) as viewer:
            try:
                response = operator.post(f"{API}/start", json=self.body["request"])
                self.assertEqual(response.status_code, 202)
                self.assertTrue(ready.wait(5), roles)
                self.assert_idle(pools)
                started = monotonic()
                with ThreadPoolExecutor(3) as clients:
                    calls = [
                        clients.submit(operator.get, f"{API}/status?run_id=pool"),
                        clients.submit(viewer.get, f"{API}/status?run_id=pool"),
                        clients.submit(operator.post, f"{API}/pause", json=self.body),
                    ]
                    responses = [f.result(timeout=3) for f in calls]
                elapsed = monotonic() - started
                self.assertLess(elapsed, 3)
                self.assertEqual([r.status_code for r in responses], [200, 200, 200])
                self.assertEqual(responses[-1].json()["state"], "paused")
            finally:
                started = monotonic()
                release.set()
        drain = monotonic() - started
        self.assertLess(drain, 5)
        self.assertTrue(pools.reader.closed and pools.writer.closed)
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            deadline = monotonic() + 1
            while conn.execute("""
                SELECT count(*) FROM pg_stat_activity WHERE datname=current_database()
                AND application_name IN ('pool_writer', 'pool_reader')
            """).fetchone()[0]:
                self.assertLess(monotonic(), deadline, "Pool sessions survived shutdown")
                sleep(0.01)
        counts = self.counts()
        self.assertEqual((counts["run_controls"], counts["run_checkpoints"], counts["portfolio_steps"]),
                         (2, 3, 0))
        print(f"V2 five branches, operator/viewer/pause {elapsed*1000:.0f} ms, drain {drain*1000:.0f} ms")

    def test_reader_and_writer_saturation_and_advisory_lock_are_bounded_and_retryable(self):
        app = make_app(self.dsn)
        pools = app.state.research_pools
        with TestClient(app, headers=OPERATOR) as client:
            for pool, name, mode in ((pools.reader, "pool_reader", "on"), (pools.writer, "pool_writer", "off")):
                with pool.connection() as conn:
                    self.assertEqual(conn.execute("""
                        SELECT current_setting('application_name'), current_setting('transaction_read_only')
                    """).fetchone(), (name, mode))

            def outside_pool(function):
                def checked(*args, **kwargs):
                    self.assert_idle(pools)
                    return function(*args, **kwargs)
                return checked

            with patch.object(supervised_research, "estimate", outside_pool(supervised_research.estimate)):
                asyncio.run(research_run(self.request, reader_dsn=pools.reader, checkpoint_dsn=pools.writer,
                                         port=FictionalMarket(self.request.session), reader=MockReader()))
            baseline = self.counts()
            advance = {**self.body, "step": 0}
            with ExitStack() as stack:
                for _ in range(pools.reader.max_size):
                    stack.enter_context(pools.reader.connection())
                started = monotonic()
                read_ms = self.assert_busy(client.get(f"{API}/status", headers=VIEWER), started, ACQUIRE_SECONDS)
                self.assertEqual(client.post(f"{API}/advance", headers=VIEWER, json=advance).status_code, 403)
            with ExitStack() as stack:
                for _ in range(pools.writer.max_size):
                    stack.enter_context(pools.writer.connection())
                self.assertEqual(client.get(f"{API}/status", headers=VIEWER).status_code, 200)
                started = monotonic()
                write_ms = self.assert_busy(client.post(f"{API}/advance", json=advance), started, ACQUIRE_SECONDS)
                busy = client.post(f"{API}/start", json=request_for("excess").model_dump(mode="json"))
                self.assertEqual(busy.status_code, 503)
            with psycopg.connect(self.dsn) as blocker:
                blocker.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (self.request.run_id,))
                started = monotonic()
                lock_ms = self.assert_busy(client.post(f"{API}/pause", json=self.body), started, LOCK_MS / 1000)
            self.assertEqual(self.counts(), baseline)
            self.assert_idle(pools)
            changed = {**self.body["request"], "batch_id": "other"}
            self.assertEqual(client.post(f"{API}/start", json=changed).status_code, 409)
            with patch.object(supervised_book, "_single_step", outside_pool(supervised_book._single_step)):
                self.assertEqual(client.post(f"{API}/advance", json=advance).status_code, 200)
            self.assertEqual(self.counts()["portfolio_steps"], 1)
            self.assert_idle(pools)
            print(f"V2 acquisition reader {read_ms} ms, writer {write_ms} ms, lock {lock_ms} ms")

    def test_full_worker_queue_rolls_back_start_and_resume(self):
        ResearchLog(self.dsn, self.request).reserve(port=FictionalMarket(self.request.session))
        release = Event()
        with patch.object(ManualRuns, "_execute", side_effect=lambda *_: release.wait(10)), \
                TestClient(make_app(self.dsn), headers=OPERATOR) as client:
            try:
                self.assertEqual(client.post(f"{API}/pause", json=self.body).status_code, 200)
                for i in range(4):
                    payload = request_for(f"job{i}").model_dump(mode="json")
                    self.assertEqual(client.post(f"{API}/start", json=payload).status_code, 202)
                baseline = self.counts()
                excess = request_for("excess").model_dump(mode="json")
                self.assertEqual(client.post(f"{API}/start", json=excess).status_code, 503)
                self.assertEqual(client.post(f"{API}/resume", json={**self.body, "generation": 1}).status_code, 503)
                self.assertEqual(self.counts(), baseline)
                self.assertEqual(client.get(f"{API}/status?run_id=pool").json()["control"], "paused")
                self.assertEqual(client.post(f"{API}/start", json=payload).status_code, 202)
            finally:
                release.set()

    def test_outbox_is_single_slot_and_never_leaves_a_session_lock_in_the_pool(self):
        app = make_app(self.dsn)
        pools = app.state.research_pools
        command = {"run_id": "pool", "export_id": "b" * 64}
        with TestClient(app, headers=OPERATOR) as client:
            with export_session(pools.writer):
                self.assertEqual(client.post(f"{API}/tracking-retry", json=command).status_code, 503)
                self.assert_idle(pools)
            self.assertEqual(client.post(f"{API}/tracking-retry", json=command).status_code, 409)
            with psycopg.connect(self.dsn) as conn:
                self.assertEqual(conn.execute("SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
                                              (f"export:{command['export_id']}",)).fetchone(), (True,))
            self.assert_idle(pools)
