"""Verify Task 9.2: 10,000 fictional events across 5,000 securities under declared caps."""

import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.scale_benchmark import run_10k_scale_replay_benchmark


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class ScaleReplayBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        db_name = f"scale_10k_{uuid4().hex}"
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

    def test_replays_10000_events_across_5000_securities_with_zero_loss_zero_duplicates_and_subsecond_p95_status(self):
        report = run_10k_scale_replay_benchmark(
            self.dsn,
            total_events=10_000,
            total_securities=5_000,
            duplicate_sample=500,
        )
        # Print JSON summary for local report capture when run directly
        if os.environ.get("PRINT_SCALE_REPORT") == "1":
            print("\nSCALE_REPORT_JSON=" + report.model_dump_json())

        self.assertEqual(report.distinct_securities_touched, 5_000)
        self.assertEqual(report.accepted_events, 10_000)
        self.assertEqual(report.published_work_items, 10_000)
        self.assertEqual(report.duplicate_submissions_tested, 500)
        self.assertEqual(report.duplicate_effects_recorded, 0)
        self.assertEqual(report.lost_accepted_events, 0)
        self.assertEqual(report.failed_work_items, 0)
        self.assertEqual(report.shortlist_selected_count, 20)
        self.assertEqual(report.deferred_security_count, 4_980)
        self.assertTrue(report.backpressure_impact_cap_verified)
        self.assertTrue(report.backpressure_risk_slot_verified)
        self.assertLess(report.status_latency_p95_ms, 1000.0)
        self.assertTrue(report.status_p95_under_1s_target_met)


if __name__ == "__main__":
    unittest.main()
