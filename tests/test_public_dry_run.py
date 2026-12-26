"""Only the dedicated socket-only dry-run test cluster is permitted here."""

from datetime import UTC, datetime, timedelta
import os
import unittest
from unittest.mock import patch

import httpx
import psycopg

from agentic_trading_lab.public_dry_run import collect
from agentic_trading_lab.simulator import ValidationError


@unittest.skipUnless(os.getenv("PUBLIC_DRY_RUN_TEST") == "1", "Requires a fresh public dry-run test cluster.")
class PublicDryRunTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = psycopg.connect(host="/run/public-dry-run", dbname="lab_public_dry_run",
                                  user="postgres", autocommit=True)
        self.addCleanup(self.db.close)
        self.assertEqual(self.db.execute(
            "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), "
            "inet_server_addr() IS NULL, current_setting('lab.disposable_test', true)"
        ).fetchone(), ("lab-public-dry-run", "", True, "yes"))
        self.source = "bse-corporate-announcements"
        self.db.execute("TRUNCATE dry_run.receipts, dry_run.permissions")
        self.db.execute("""
            INSERT INTO dry_run.permissions VALUES
            (%s,'https://api.bseindia.com/fixture',true,true,true,true,now()+interval '1 hour',3600)
        """, (self.source,))
        self.item = {"NEWSID": "notice-1", "HEADLINE": "Fictional filing",
                     "NEWS_DT": (datetime.now(UTC) - timedelta(minutes=2)).isoformat()}

    async def fetch(self, response):
        def send(request):
            self.assertEqual(request.method, "GET")
            self.assertNotIn("authorization", request.headers)
            if isinstance(response, Exception):
                raise response
            return response

        return await collect(self.source, transport=httpx.MockTransport(send))

    async def test_retry_and_conflict(self):
        first = await self.fetch(httpx.Response(200, json={"Table": [self.item]}))
        retry = await self.fetch(httpx.Response(200, json={"Table": [self.item]}))
        self.assertEqual((first["inserted"], retry["inserted"]), (1, 0))
        self.assertEqual(first["cursor"], retry["cursor"])
        changed = dict(self.item, HEADLINE="Conflicting version")
        with self.assertRaisesRegex(ValidationError, "conflict"):
            await self.fetch(httpx.Response(200, json={"Table": [dict(self.item, NEWSID="other"), changed]}))
        rows = self.db.execute("SELECT digest,summary_md FROM dry_run.receipts").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0][0]), 64)
        self.assertIn(rows[0][0], rows[0][1])

    async def test_rejections_leave_no_cursor(self):
        stale = dict(self.item, NEWS_DT=(datetime.now(UTC) - timedelta(days=1)).isoformat())
        for case, reason in (
            (httpx.ReadTimeout("private detail"), "timeout"),
            (httpx.Response(200, text="<html>Login</html>"), "JSON"),
            (httpx.Response(302, headers={"Location": "https://example.invalid"}), "HTTP"),
            (httpx.Response(200, json={"Table": [stale]}), "stale"),
            (httpx.Response(200, json={"Table": []}), "empty"),
            (httpx.Response(200, json={"login": True}), "schema"),
            (httpx.Response(200, content=b"x" * 524289, headers={"Content-Type": "application/json"}), "limit"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValidationError, reason):
                await self.fetch(case)
        self.assertEqual(self.db.execute("SELECT * FROM dry_run.cursors").fetchall(), [])

    async def test_target_and_rights_before_transport(self):
        with patch("httpx.AsyncClient.send", side_effect=AssertionError("Unexpected request")):
            with patch("psycopg.connect") as connect:
                connect.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = (
                    "postgres", "r2p-supervised-test", "", True, "lab_public_reader", False, False,
                )
                with self.assertRaisesRegex(ValidationError, "target"):
                    await collect(self.source)
            self.db.execute("UPDATE dry_run.permissions SET markdown=false")
            with self.assertRaisesRegex(ValidationError, "rights"):
                await collect(self.source)
            self.db.execute("UPDATE dry_run.permissions SET markdown=true, endpoint='https://example.invalid/'")
            with self.assertRaisesRegex(ValidationError, "endpoint"):
                await collect(self.source)

    async def test_macro_release_and_revocation_during_fetch(self):
        self.source = "rbi-dbie"
        self.db.execute("UPDATE dry_run.permissions SET source_id=%s, endpoint='https://dbie.rbi.org.in/test'",
                        (self.source,))
        row = {"series_id": "TEST", "observation_date": datetime.now(UTC).date().isoformat(),
               "revision": 1, "published_at": self.item["NEWS_DT"], "value": "4.5", "unit": "pct"}

        def revoke(request):
            self.db.execute("UPDATE dry_run.permissions SET retain=false")
            return httpx.Response(200, json=[row])

        with self.assertRaisesRegex(ValidationError, "rights"):
            await collect(self.source, transport=httpx.MockTransport(revoke))
        self.assertEqual(self.db.execute("SELECT * FROM dry_run.cursors").fetchall(), [])
        self.db.execute("UPDATE dry_run.permissions SET retain=true")
        self.assertEqual((await self.fetch(httpx.Response(200, json=[row])))["inserted"], 1)
