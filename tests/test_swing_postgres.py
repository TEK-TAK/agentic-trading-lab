"""Swing book checks on real PostgreSQL (skipped when credentials are absent)."""

from __future__ import annotations

import unittest
import uuid

from agentic_trading_lab.db_config import connection_dsn
from agentic_trading_lab.simulator import IdempotencyConflictError
from agentic_trading_lab.swing_example import run_swing_example
from agentic_trading_lab.swing_storage import PostgresSwingStore, SQLiteTestSwingStore, SwingEvent

try:
    import psycopg
except ImportError:
    psycopg = None


class SwingPostgresTests(unittest.TestCase):
    def setUp(self) -> None:
        if psycopg is None:
            self.skipTest("psycopg is unavailable outside the D1 worker image.")
        try:
            self.dsn = connection_dsn("LEDGER_DB")
        except RuntimeError as exc:
            self.skipTest(f"D1 database credentials are not configured: {exc}")
        self.store = PostgresSwingStore(self.dsn)
        self.book = f"swing-test-{uuid.uuid4().hex[:10]}"

    def test_postgres_matches_sqlite_and_a_rerun_adds_nothing(self) -> None:
        first = run_swing_example(self.store, self.book)
        self.assertEqual(run_swing_example(self.store, self.book), first)
        sqlite = run_swing_example(SQLiteTestSwingStore(), self.book)
        self.assertEqual({**first, "backend": ""}, {**sqlite, "backend": ""})

    def test_clash_rolls_back_the_whole_batch(self) -> None:
        self.store.append(self.book, [SwingEvent(1, "X", "a", {})])
        with self.assertRaises(IdempotencyConflictError):
            self.store.append(self.book, [SwingEvent(2, "X", "b", {}), SwingEvent(3, "X", "a", {})])
        self.assertEqual(len(self.store.load(self.book)), 1)

    def test_ledger_login_cannot_change_or_delete_events(self) -> None:
        for statement in ("UPDATE swing_events SET payload = '{}'", "DELETE FROM swing_events"):
            with self.subTest(statement=statement), psycopg.connect(self.dsn) as conn:
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    conn.execute(statement)


if __name__ == "__main__":
    unittest.main()
