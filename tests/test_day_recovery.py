"""Verify Task 4.1 [OPS-002]: interrupted-day recovery catch-up and quarantined-conflict escalation."""

from decimal import Decimal
import os
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.day_recovery import rehearse_interrupted_day_recovery
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.mission_control import mission_status


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class DayRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network or gateway allowed")))
        socket = "host=/run/r2p-test connect_timeout=3"
        db_name = f"day_rec_{uuid4().hex}"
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

    def test_successful_catch_up_after_outage_across_0900_cutoff_reconciles_cursors_backlog_and_balances(self):
        summary = rehearse_interrupted_day_recovery(
            self.dsn,
            experiment_id="rec-clean-exp",
            book_id="rec-clean-book",
            inject_conflicting_revision=False,
        )
        self.assertTrue(summary.outage_simulated)
        self.assertEqual(summary.escalation_status, "clean_catch_up")
        self.assertEqual(summary.pre_cutoff_admitted_events, 2)
        self.assertEqual(summary.delayed_post_cutoff_journal_only, 1)
        self.assertEqual(summary.duplicate_deliveries_deduplicated, 1)
        self.assertGreaterEqual(summary.transient_retries_recovered, 1)
        self.assertEqual(summary.quarantined_conflict_count, 0)
        self.assertTrue(summary.cursor_reconciled)
        self.assertEqual(summary.final_cursor_seq, 2)
        self.assertEqual(summary.queue_backlog_remaining, 0)
        self.assertEqual(summary.expired_or_failed_deadlines, 0)
        self.assertEqual(summary.published_event_analyses, 3)
        self.assertTrue(summary.book_reconciled)
        self.assertGreater(summary.cash_inr, Decimal("0"))
        self.assertFalse(summary.copilot_or_gateway_used)

    def test_conflicting_source_revision_quarantines_stream_pauses_mission_and_withholds_book_mutation(self):
        summary = rehearse_interrupted_day_recovery(
            self.dsn,
            experiment_id="rec-conflict-exp",
            book_id="rec-conflict-book",
            inject_conflicting_revision=True,
        )
        self.assertTrue(summary.outage_simulated)
        self.assertEqual(summary.escalation_status, "quarantined_conflict_escalated")
        self.assertGreaterEqual(summary.quarantined_conflict_count, 1)
        self.assertTrue(summary.cursor_reconciled)
        self.assertEqual(summary.queue_backlog_remaining, 0)
        self.assertIsNone(summary.decision_id)
        self.assertEqual(summary.cash_inr, Decimal("100000.00"))
        self.assertEqual(summary.held_positions_count, 0)

        m_state = mission_status(self.dsn, summary.mission_id)
        self.assertEqual(m_state["lifecycle_state"], "paused")


if __name__ == "__main__":
    unittest.main()
