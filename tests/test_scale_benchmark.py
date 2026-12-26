"""Verify Task 4.2 [OPS-003]: single-scope 10,000-event / 5,000-security HTTP status & 503 backpressure benchmark."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.scale_benchmark import run_10k_scale_replay_benchmark


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class ScaleBenchmarkHttpTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No external network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        db_name = f"scale_single_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(
                owner.execute(
                    "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
                ).fetchone(),
                ("r2p-migration-test", "", True),
            )
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))
        self.dsn = f"{socket} dbname={db_name}"
        migrate_research_database(self.dsn)

    def test_single_scope_10k_events_5k_securities_concurrent_http_status_under_1s_and_503_backpressure(self):
        report = run_10k_scale_replay_benchmark(
            self.dsn,
            total_events=10_000,
            total_securities=5_000,
            duplicate_sample=500,
        )
        if os.environ.get("PRINT_SCALE_REPORT") == "1":
            print("\nSCALE_REPORT_JSON=" + report.model_dump_json())
        self.assertTrue(report.single_scope_verified)
        self.assertEqual(report.distinct_securities_touched, 5_000)
        self.assertEqual(report.accepted_events, 10_000)
        self.assertEqual(report.published_work_items, 10_000)
        self.assertEqual(report.duplicate_submissions_tested, 500)
        self.assertEqual(report.duplicate_effects_recorded, 0)
        self.assertEqual(report.lost_accepted_events, 0)
        self.assertEqual(report.failed_work_items, 0)
        self.assertTrue(report.backpressure_impact_cap_verified)
        self.assertTrue(report.backpressure_risk_slot_verified)
        self.assertTrue(report.http_backpressure_503_verified)
        self.assertGreater(report.status_poll_count, 0)
        self.assertLess(report.status_latency_p95_ms, 1000.0)
        self.assertTrue(report.status_p95_under_1s_target_met)
        self.assertGreater(int(report.peak_resources.get("process_rss_bytes", 0)), 0)


if __name__ == "__main__":
    unittest.main()
