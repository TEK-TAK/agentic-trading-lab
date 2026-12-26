"""Task 4.3 [UI-001]: Investor viewer projection truthfulness and route boundary tests."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
import json
import os
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql

from agentic_trading_lab.connected_market import create_fixture_market_app
from agentic_trading_lab.investor import BookScope, Selection, investor_runs, investor_summary
from agentic_trading_lab.market import market_json
from agentic_trading_lab.market_snapshot import FictionalMarket
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import research_run
from agentic_trading_lab.specialists import MockReader


class UnpricedFictionalMarket(FictionalMarket):
    """Strip history moves and benchmark moves so the run has zero price history."""

    def read(self, session: str):
        batch = super().read(session)
        return replace(batch, day=replace(batch.day, history=()))


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Requires disposable migration test cluster")
class InvestorApiAndProjectionTests(unittest.TestCase):
    def setUp(self) -> None:
        socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"inv_api_{uuid4().hex[:12]}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
        self.addCleanup(self._drop_db, socket, self.db_name)
        self.dsn = f"{socket} dbname={self.db_name}"
        migrate_research_database(self.dsn)

    @staticmethod
    def _drop_db(socket: str, db_name: str) -> None:
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))

    def test_pending_outcomes_map_to_pending_next_open_and_unpriced_runs_return_null_marks(self) -> None:
        req = ResearchRunRequest(
            version="r2p.v1",
            experiment_id="exp-ui-001",
            book_id="scope-unpriced",
            run_id="run-unpriced-17",
            market="BOTH",
            session="2026-12-17",
            horizon="next_session",
            batch_id="candidate-market-17",
            policy_version="fictional-long-only-v1",
        )
        asyncio.run(
            research_run(
                req,
                reader_dsn=self.dsn,
                checkpoint_dsn=self.dsn,
                port=UnpricedFictionalMarket("2026-12-17"),
                reader=MockReader(),
                purpose="research_only",
            )
        )
        summary = investor_summary(
            self.dsn,
            Selection(
                experiment_id=req.experiment_id,
                book_id=req.book_id,
                run_id=req.run_id,
                as_of=req.cutoff,
            ),
        )
        self.assertIsNotNone(summary)
        assert summary is not None
        self.assertEqual(summary.markets.price_series, [])
        self.assertIsNone(summary.benchmark)
        for mover in summary.markets.movers:
            self.assertEqual(mover.direction, "unpriced")
            self.assertIsNone(mover.last_pct)
            self.assertIsNone(mover.momentum_5_pct)

        # Run a paper_book run, advance steps 0 and 1, and verify PENDING, UNPRICED, and EXCLUDED review mapping
        from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book

        paper_req = ResearchRunRequest(
            version="r2p.v1",
            experiment_id="exp-ui-001",
            book_id="book-outcomes",
            run_id="run-outcomes-17",
            market="BOTH",
            session="2026-12-17",
            horizon="next_session",
            batch_id="candidate-market-17",
            policy_version="fictional-long-only-v1",
        )
        asyncio.run(
            research_run(
                paper_req,
                reader_dsn=self.dsn,
                checkpoint_dsn=self.dsn,
                port=FictionalMarket("2026-12-17"),
                reader=MockReader(),
            )
        )
        advance_book(self.dsn, AdvanceRequest(request=paper_req, generation=0, step=0))
        saved_step1 = advance_book(self.dsn, AdvanceRequest(request=paper_req, generation=0, step=1))
        review_as_of = saved_step1["as_of"]
        review_as_of_iso = review_as_of.isoformat() if hasattr(review_as_of, "isoformat") else str(review_as_of)

        with psycopg.connect(self.dsn) as conn:
            dec_row = conn.execute(
                "SELECT decision_id, receipt FROM research_v1.decisions WHERE run_id = %s",
                (paper_req.run_id,),
            ).fetchone()
            self.assertIsNotNone(dec_row)
            dec_id, raw_dec = dec_row
            dec_obj = raw_dec if isinstance(raw_dec, dict) else json.loads(market_json(raw_dec))
            codes = [item["candidate"]["security"]["code"] for item in dec_obj["ranked"]]
            self.assertGreaterEqual(len(codes), 3)
            fake_review = {
                "decision_id": dec_id,
                "as_of": review_as_of_iso,
                "outcomes": [
                    {"code": codes[0], "status": "PENDING", "rose": None},
                    {"code": codes[1], "status": "UNPRICED", "rose": None},
                    {"code": codes[2], "status": "EXCLUDED", "rose": None},
                ],
            }
            conn.execute(
                """
                INSERT INTO research_v1.reviews (experiment_id, book_id, decision_id, review_id, result)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (
                    paper_req.experiment_id,
                    paper_req.book_id,
                    dec_id,
                    "d" * 64,
                    json.dumps(fake_review),
                ),
            )

        later_summary = investor_summary(
            self.dsn,
            Selection(
                experiment_id=paper_req.experiment_id,
                book_id=paper_req.book_id,
                run_id=paper_req.run_id,
                as_of=review_as_of,
            ),
        )
        self.assertIsNotNone(later_summary)
        assert later_summary is not None
        by_code = {u.code: u.reason for u in later_summary.learning.unresolved}
        self.assertEqual(by_code[codes[0]], "pending_next_open")
        self.assertEqual(by_code[codes[1]], "unpriced")
        self.assertEqual(by_code[codes[2]], "excluded")

        run_list = investor_runs(self.dsn, BookScope(experiment_id=paper_req.experiment_id, book_id=paper_req.book_id))
        self.assertEqual(run_list.data_class, "fictional")
        self.assertEqual(len(run_list.runs), 1)

    def test_viewer_and_operator_route_boundaries_on_supervised_api(self) -> None:
        app = create_fixture_market_app(
            token="operator-secret",
            viewer_token="viewer-secret",
            supervised_dsn=self.dsn,
            reader_dsn=self.dsn,
            replay_dsn=self.dsn,
        )
        client = TestClient(app, base_url="http://127.0.0.1")
        viewer_headers = {"Authorization": "Bearer viewer-secret"}
        op_headers = {"Authorization": "Bearer operator-secret"}

        # Unauthenticated calls fail with 401
        self.assertEqual(client.get("/market/v2/sources").status_code, 401)
        self.assertEqual(client.post("/market/v2/start", json={}).status_code, 401)

        # Viewer can read sources and investor endpoints
        res_sources = client.get("/market/v2/sources", headers=viewer_headers)
        self.assertEqual(res_sources.status_code, 200)
        self.assertEqual(len(res_sources.json()["groups"]), 8)

        res_runs = client.get(
            "/market/v2/investor/runs",
            params={"experiment_id": "exp-ui-001", "book_id": "none"},
            headers=viewer_headers,
        )
        self.assertEqual(res_runs.status_code, 200)
        self.assertEqual(res_runs.json()["runs"], [])

        # Viewer is denied (403) on all operator read and write endpoints
        for method, path, params in (
            ("GET", "/market/v2/replay", {"experiment_id": "a", "book_id": "b", "replay_id": "c"}),
            ("GET", "/market/v2/event-research", {"experiment_id": "a", "book_id": "b", "run_id": "c"}),
            ("POST", "/market/v2/replay", None),
            ("POST", "/market/v2/event-research", None),
            ("POST", "/market/v2/collections/preview", None),
            ("POST", "/market/v2/start", None),
            ("POST", "/market/v2/advance", None),
            ("POST", "/market/v2/control", None),
            ("POST", "/market/v2/pause", None),
            ("POST", "/market/v2/resume", None),
            ("POST", "/market/v2/cancel", None),
            ("POST", "/market/v2/tracking-retry", None),
        ):
            resp = client.request(method, path, params=params, json={} if method == "POST" else None, headers=viewer_headers)
            self.assertEqual(resp.status_code, 403, f"Expected 403 for viewer on {method} {path}, got {resp.status_code}")

        # Operator succeeds on preview
        prev = client.post(
            "/market/v2/collections/preview",
            json={"adapter": "evidence-v1", "cutoff": "2026-12-17T09:00:00+05:30"},
            headers=op_headers,
        )
        self.assertEqual(prev.status_code, 200)
        self.assertEqual(prev.json()["status"], "validated")


if __name__ == "__main__":
    unittest.main()
