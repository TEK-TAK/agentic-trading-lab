"""Portfolio integration only on newly created databases in the isolated fixture cluster."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
import os
from threading import Event
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
from mlflow.exceptions import MlflowException
from mlflow.tracking import MlflowClient
from prometheus_client.parser import text_string_to_metric_families
import psycopg
from psycopg import sql

from agentic_trading_lab.connected_market import ExperimentLog, create_market_app
from agentic_trading_lab.fictional_market import market_day, opening_observations
from agentic_trading_lab.market import Policy, scan_market
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.portfolio import plan_entry
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import ControlRequest, ResearchLog, change_control, research_run
from agentic_trading_lab.simulator import Balance, IdempotencyConflictError
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab import supervised_book, tracking_exports


def request_for(day=17, experiment="baseline", book="standard", policy="fictional-long-only-v1"):
    return ResearchRunRequest(
        version="r2p.v1", experiment_id=experiment, book_id=book, run_id=f"{experiment}-{book}-{day}",
        market="BOTH", session=f"2026-12-{day}", horizon="next_session",
        batch_id=f"candidate-market-{day}", policy_version=policy,
    )


class FrozenEntryTests(unittest.TestCase):
    def test_gross_gain_below_costs_and_issuer_cap_leave_cash_untouched(self):
        day = market_day("2026-12-17")
        listings = tuple(replace(row, security=replace(row.security, cost_inr=24))
                         if row.security.code == "A" else row for row in day.listings)
        history = tuple(replace(move, change_inr=Decimal(18)) if move.series == "A" else move
                        for move in day.history)
        decision = scan_market(replace(day, listings=listings, history=history),
                               policy=Policy(capped_issuers=("Baywing",)))
        rows = {r.candidate.security.code: r for r in decision.ranked}
        self.assertEqual(rows["A"].forecast.expected_net_inr, -6)
        self.assertIn("Issuer exposure cap reached", rows["B"].reasons)
        self.assertIsNone(plan_entry(Balance(Decimal(100000)), decision)[0])


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs a disposable migration cluster.")
class SupervisedBookTests(unittest.TestCase):
    def setUp(self):
        socket = "host=/run/r2p-test connect_timeout=3"
        database = f"portfolio_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses')"
            ).fetchone(), ("r2p-migration-test", ""))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{socket} dbname={database}"
        migrate_research_database(self.dsn)
        self.tracker = Mock(spec=ExperimentLog)
        self.client = self.open_client()

    def open_client(self):
        app = create_market_app(token="test", experiments=self.tracker, supervised_dsn=self.dsn)
        return TestClient(app, headers={"Authorization": "Bearer test"})

    def research(self, request, reader=None):
        return asyncio.run(research_run(request, reader_dsn=self.dsn, checkpoint_dsn=self.dsn, reader=reader))

    def post(self, request, step, generation=0):
        return self.client.post("/market/v2/advance", json={
            "request": request.model_dump(mode="json"), "step": step, "generation": generation,
        })

    def advance(self, request, step, generation=0):
        response = self.post(request, step, generation)
        self.assertEqual(response.status_code, 200, response.text[:300])
        return response.json()["checkpoint"]

    def control(self, request, action, generation):
        return self.client.post("/market/v2/control", json={
            "request": request.model_dump(mode="json"), "generation": generation, "action": action,
        })

    def test_async_start_is_durable_and_polls_never_repeat_a_reader(self):
        entered, release = Event(), Event()
        calls = []

        class DelayedReader(MockReader):
            async def read(self, question, *, objection):
                calls.append((question.subject, question.role))
                if len(calls) == 1:
                    entered.set()
                    await asyncio.wait_for(asyncio.to_thread(release.wait, 5), timeout=6)
                return await super().read(question, objection=objection)

        request = request_for()
        payload = request.model_dump(mode="json")
        path = "/market/v2"
        headers = {"Authorization": "Bearer test"}
        app = create_market_app(token="test", supervised_dsn=self.dsn, reader=DelayedReader(), experiments=self.tracker)
        with TestClient(app, headers=headers) as client:
            self.assertEqual(client.get(f"{path}/status").json(), {"runs": []})
            response = client.post(f"{path}/start", json=payload)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json()["run_id"], request.run_id)
            try:
                self.assertTrue(entered.wait(3))
                self.assertEqual(client.post(f"{path}/start", json=payload).status_code, 202)
                changed = {**payload, "batch_id": "other"}
                self.assertEqual(client.post(f"{path}/start", json=changed).status_code, 409)
                for _ in range(2):
                    status = client.get(f"{path}/status", params={"run_id": request.run_id}).json()
                    self.assertEqual(status["stages"], ["requested", "screened", "researching"])
                    self.assertFalse(status["ready"])
            finally:
                release.set()
        with TestClient(create_market_app(token="test", supervised_dsn=self.dsn, experiments=self.tracker),
                        headers=headers) as reopened:
            status = reopened.get(f"{path}/status", params={"run_id": request.run_id}).json()
            self.assertEqual(status["stage"], "challenged")
            self.assertTrue(status["ready"])
            self.assertEqual(len(status["research"]["findings"]), 15)
        self.assertEqual(len(calls), 15)
        self.assertEqual(len(set(calls)), 15)
        self.tracker.record.assert_not_called()

    def test_viewer_can_inspect_but_never_mutate_even_through_legacy_routes(self):
        request = request_for()
        self.research(request)
        self.advance(request, 0)
        app = create_market_app(token="operator", viewer_token="viewer",
                                supervised_dsn=self.dsn, experiments=self.tracker)
        with TestClient(app) as client:
            for credential in (None, "stale"):
                headers = {} if not credential else {"Authorization": f"Bearer {credential}"}
                self.assertEqual(client.get("/market/v2/status", headers=headers).status_code, 401)
            client.headers["Authorization"] = "Bearer viewer"
            route = f"/market/v2/status?run_id={request.run_id}"
            before = client.get(route)
            self.assertEqual(before.status_code, 200)
            self.assertEqual(before.json()["stage"], "planned")
            for action in ("start", "advance", "pause", "resume", "cancel", "tracking-retry", "control"):
                with self.subTest(action=action):
                    self.assertEqual(client.post(f"/market/v2/{action}", json={}).status_code, 403)
            self.assertEqual(client.post("/market", json={"stage": "advance"}).status_code, 403)
            self.assertEqual(client.get(route).json(), before.json())
            self.assertEqual(client.get("/market/v2/advance").status_code, 405)
            self.assertEqual(client.post("/market/v2/status").status_code, 405)
            self.tracker.record.assert_not_called()

    def test_verified_export_is_read_only_and_rejects_a_changed_filing(self):
        request = request_for()
        self.research(request)
        plan = self.advance(request, 0)
        self.advance(request, 1)
        app = create_market_app(token="operator", viewer_token="viewer", supervised_dsn=self.dsn,
                                experiments=self.tracker)
        url = f"/market/v2/status?run_id={request.run_id}"
        with TestClient(app, headers={"Authorization": "Bearer viewer"}) as client:
            before = client.get(url).json()
            with patch("agentic_trading_lab.supervised_research.dispatch", side_effect=AssertionError):
                response = client.get(url + "&export=true")
                self.assertEqual(response.status_code, 200, response.text[:200])
                note = response.json()["markdown"]
                self.assertIn(plan["decision_id"], note)
                self.assertIn(request.run_id, note)
                self.assertIn("F-B-R1", note)
                self.assertNotIn("Fuel hedges cover", note)
                self.assertNotIn("Bearer", note)
                self.assertNotIn("/run/", note)
                self.assertEqual(client.get(url + "&export=true").json(), response.json())
            day = market_day(request.session)
            changed = replace(day, facts=tuple(
                replace(f, text="different source") if f.document == "F-B" else f for f in day.facts
            ))
            with patch("agentic_trading_lab.market_snapshot.market_day", return_value=changed):
                refused = client.get(url + "&export=true")
                self.assertEqual(refused.status_code, 409)
                self.assertNotIn("markdown", refused.json())
            self.assertEqual(client.get(url).json(), before)
            self.tracker.record.assert_not_called()

    def test_identical_dates_are_isolated_and_concurrent_retries_reopen_the_same_fill(self):
        event_ids = set()
        for request in (request_for(), request_for(experiment="candidate"), request_for(book="second")):
            self.research(request)
            self.assertEqual(self.post(request, 1).status_code, 409)
            planned = self.post(request, 0)
            self.assertEqual(planned.status_code, 200)
            self.assertEqual(self.post(request, 0).content, planned.content)
            with ThreadPoolExecutor(max_workers=3) as pool:
                rows = list(pool.map(lambda _: self.advance(request, 1), range(3)))
            self.assertEqual(rows, [rows[0]] * 3)
            self.assertEqual(rows[0]["shares"], 12)
            self.assertEqual(rows[0]["fees"], "9.00")
            event_ids.add(rows[0]["fills"][0]["event_id"])
            self.assertEqual(self.post(request, 0).content, planned.content)
            for change in ({"run_id": "different"}, {"batch_id": "other"}, {"market": "NSE"}):
                self.assertEqual(self.post(request.model_copy(update=change), 0).status_code, 409)
        self.assertEqual(len(event_ids), 3)
        with psycopg.connect(self.dsn) as conn:
            for table, count in (("portfolio_steps", 6), ("positions", 3), ("decisions", 3)):
                query = sql.SQL("SELECT count(*) FROM research_v1.{}").format(sql.Identifier(table))
                self.assertEqual(conn.execute(query).fetchone(), (count,))

    def test_only_completed_research_can_plan_and_policy_cannot_change(self):
        for name in ("low-cash", "issuer-cap"):
            request = request_for(book=name, policy=f"fictional-{name}-v1")
            self.assertEqual(self.post(request, 0).status_code, 409)
            self.research(request)
            with patch("agentic_trading_lab.research_runs.freeze_research", side_effect=AssertionError):
                plan = self.advance(request, 0)
                self.assertIsNone(plan["intent"])
                self.assertEqual(plan["pre_decision"]["stages"][-3:], ["coverage", "rank", "portfolio"])
                opening = self.advance(request, 1)
                self.assertEqual((opening["fills"], opening["fees"]), ([], "0"))
            self.assertEqual(self.post(request_for(day=18, book=name), 2).status_code, 409)

    def test_blocked_reader_still_allows_exit_and_partial_sale_never_funds_replacement(self):
        for blocked in (False, True):
            book = "outage" if blocked else "partial"
            first, second = request_for(book=book), request_for(18, book=book)
            self.research(first)
            self.advance(first, 0)
            self.advance(first, 1)
            reader = Mock()
            reader.read.side_effect = ConnectionError("reader unavailable")
            self.research(second, reader=reader if blocked else None)
            plan = self.advance(second, 2)
            self.assertIn("Exit B first", plan["status"])
            self.assertEqual(plan["intent"] is None, blocked)
            quotes = opening_observations()
            if not blocked:
                key = (second.cutoff.date(), "B", "BSE")
                quotes[key] = replace(quotes[key], capacity=5)
            with patch("agentic_trading_lab.portfolio.opening_observations", return_value=quotes):
                opening = self.advance(second, 3)
            self.assertEqual(opening["fees"], "18.00")
            self.assertEqual(len(opening["fills"]), 1)
            self.assertEqual(opening["shares"], 0 if blocked else 7)
            self.assertEqual(opening["cash"], "100042.00" if blocked else "96507.00")
            self.assertEqual(self.advance(second, 3), opening)

    def test_held_stock_excluded_by_missing_filing_is_still_reviewed_for_sale(self):
        first, second = request_for(), request_for(18)
        self.research(first)
        self.advance(first, 0)
        self.advance(first, 1)
        day = market_day(second.session)
        without_filing = replace(day, facts=tuple(f for f in day.facts if f.document != "F-B"))
        with patch("agentic_trading_lab.market_snapshot.market_day", return_value=without_filing):
            verdict = self.research(second)
        self.assertIn("B", {r.candidate.security.code for r in verdict.decision.excluded})
        self.assertIn("Exit B first", self.advance(second, 2)["status"])
        fill = self.advance(second, 3)["fills"][0]
        self.assertEqual((fill["code"], fill["step"]["action"]), ("B", "EXIT"))

    def test_research_metrics_count_blocks_once_and_never_publish_run_or_source_details(self):
        def scrape():
            response = self.client.get("/metrics")
            self.assertEqual(response.status_code, 200)
            for private in ("private-test-book", "fuel hedges", "example-reader-error", "Bearer", "F-B-R1"):
                self.assertNotIn(private, response.text)
            return {(sample.name, tuple(sample.labels.items())): sample.value
                    for family in text_string_to_metric_families(response.text)
                    for sample in family.samples if sample.name.startswith("supervised_")}

        empty = scrape()
        self.assertNotIn(("supervised_last_cutoff_timestamp_seconds", ()), empty)
        self.assertNotIn(("supervised_max_evidence_age_seconds", ()), empty)
        request = request_for(experiment="private-test-book")
        reader = Mock()
        reader.read.side_effect = ConnectionError("example-reader-error")
        self.research(request, reader=reader)
        self.advance(request, 0)
        self.advance(request, 1)
        saved = scrape()
        self.assertEqual(saved, scrape())
        self.assertEqual(saved["supervised_blocked_runs", ()], 1)
        self.assertEqual(saved["supervised_failed_packets", ()], reader.read.call_count)
        self.assertEqual(saved["supervised_last_cutoff_timestamp_seconds", ()], request.cutoff.timestamp())
        self.assertGreater(saved["supervised_max_evidence_age_seconds", ()], 0)
        self.assertEqual(saved["supervised_open_positions", ()], 0)
        self.assertEqual(saved["supervised_exports", (("state", "pending"),)], 0)

    def test_deferred_commit_failure_rolls_back_every_table_and_retry_is_once(self):
        first, second = request_for(), request_for(18)
        self.research(first)
        self.advance(first, 0)
        self.advance(first, 1)
        self.research(second)
        plan = self.advance(second, 2)
        self.assertEqual(plan["intent"]["code"], "D")

        def state():
            with psycopg.connect(self.dsn) as conn:
                return {table: conn.execute(sql.SQL("SELECT * FROM research_v1.{} ORDER BY 1,2,3,4").format(
                    sql.Identifier(table))).fetchall() for table in (
                        "runs", "run_controls", "run_checkpoints", "decisions", "reviews", "portfolio_steps",
                        "positions", "pending_exports",
                    )}

        original = state()
        self.assertFalse(original["pending_exports"])
        with psycopg.connect(self.dsn) as conn:
            conn.execute("""
                CREATE FUNCTION reject_test_commit() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    RAISE EXCEPTION 'deliberate test rollback' USING ERRCODE = '40001';
                END $$;
                CREATE CONSTRAINT TRIGGER fail_commit AFTER INSERT ON research_v1.pending_exports
                DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION reject_test_commit();
            """)
        self.assertEqual(self.post(second, 3).status_code, 503)
        self.assertEqual(state(), original)
        self.tracker.record.assert_not_called()
        with psycopg.connect(self.dsn) as conn:
            conn.execute("DROP TRIGGER fail_commit ON research_v1.pending_exports")
        with patch("agentic_trading_lab.connected_market.MlflowClient", side_effect=AssertionError("tracker I/O")):
            row = self.advance(second, 3)
        self.assertEqual((row["cash"], row["shares"], row["unsettled"]), ("90087.00", 39, "6051.00"))
        self.assertEqual(row["fills"][0]["step"]["cash"], "100042.00")
        committed = state()
        self.assertEqual(len(committed["run_checkpoints"]), len(original["run_checkpoints"]) + 1)
        self.assertEqual(len(committed["portfolio_steps"]), 4)
        self.assertEqual(len(committed["reviews"]), 1)
        export, = committed["pending_exports"]
        self.assertEqual((export[2], export[3], export[5]), (row["pending_export_id"], 3, row["review_id"]))
        self.assertEqual(export[6]["score"]["run"]["request"]["run_id"], first.run_id)
        self.assertEqual(export[6]["score"]["review_id"], committed["reviews"][0][3])
        self.assertEqual(self.advance(second, 3), row)
        self.assertEqual(state(), committed)
        self.tracker.record.assert_not_called()

    def test_eight_steps_recall_the_prior_forecast_only_after_reveal(self):
        history = []
        for day in (17, 18, 21):
            request = request_for(day)
            self.research(request)
            history.append(self.advance(request, len(history)))
            history.append(self.advance(request, len(history)))
        history.extend([self.advance(request, 6), self.advance(request, 7)])
        self.assertEqual([row["step"] for row in history if row["pending_export_id"]], [3, 5])
        self.assertEqual((history[-1]["cash"], history[-1]["fees"], history[-1]["shares"]),
                         ("90087.00", "28.00", 39))
        self.assertIsNone(history[-1]["equity"])
        self.assertIn("EXIT BLOCKED", history[5]["status"])
        for day, expected in ((2, 0), (4, 3)):
            cases = {e["ref"] for f in history[day]["pre_decision"]["attempts"]
                     for e in f["evidence"] if e["ref"].startswith("PRIOR-")}
            self.assertEqual(len(cases), expected)
        self.assertEqual(self.research(request).audit["checkpoint_id"], history[4]["research_id"])
        self.tracker.record.assert_not_called()

    def pending_export(self):
        scope = f"tracking-{uuid4().hex}"
        first, second = request_for(experiment=scope), request_for(18, experiment=scope)
        for request, step in ((first, 0), (second, 2)):
            self.research(request)
            self.advance(request, step)
            opening = self.advance(request, step + 1)
        return first.run_id, opening["pending_export_id"]

    @unittest.skipUnless(os.environ.get("R2P_TRACKING_TEST") == "1", "Needs isolated PostgreSQL-backed MLflow.")
    def test_outbox_resumes_partial_write_and_crash_without_duplicate_scores(self):
        run, export = self.pending_export()
        status = f"/market/v2/status?run_id={run}"
        before = self.client.get(status).json()
        body = {"run_id": run, "export_id": export}
        retry = "/market/v2/tracking-retry"
        self.assertEqual(self.client.post(retry, json={**body, "run_id": "wrong"}).status_code, 409)
        with patch.object(tracking_exports, "MlflowClient", side_effect=MlflowException("offline")):
            self.assertEqual(self.client.post(retry, json=body).status_code, 503)

        tracker = MlflowClient("http://mlflow:5000")
        log_batch = tracker.log_batch

        def partial(run_id, *, metrics, params, synchronous):
            log_batch(run_id, metrics=metrics[:1], params=params[:1], synchronous=synchronous)
            raise MlflowException("lost response")

        with patch.object(tracker, "log_batch", side_effect=partial), self.assertRaises(MlflowException):
            tracking_exports.reconcile_export(self.dsn, run, export, client=tracker)
        with patch.object(tracking_exports, "_save_receipt", side_effect=InterruptedError), \
                self.assertRaises(InterruptedError):
            tracking_exports.reconcile_export(self.dsn, run, export, client=tracker)
        self.assertEqual(self.client.get(status).json(), before)

        with ThreadPoolExecutor(max_workers=3) as workers:
            replies = list(workers.map(lambda _: self.client.post(retry, json=body), range(3)))
        self.assertTrue(any(r.status_code == 200 for r in replies))
        for reply in replies:
            if reply.status_code == 503:
                self.assertEqual(reply.headers["Retry-After"], "1")
                reply = self.client.post(retry, json=body)
            self.assertEqual(reply.status_code, 200)
        after = self.client.get(status).json()
        self.assertEqual(after["book"], before["book"])
        self.assertEqual(after["tracking"][0]["status"], "confirmed")
        remote, = tracker.search_runs(["0"], filter_string=f"tags.export_id = '{export}'")
        self.assertEqual(remote.info.run_id, after["tracking"][0]["tracking_run_id"])
        self.assertEqual(remote.data.params["snapshot"], before["research"]["snapshot_hash"])
        self.assertEqual(remote.data.tags["review_id"], before["tracking"][0]["review_id"])
        self.assertEqual(remote.data.metrics["scored"], 3)
        for key in remote.data.metrics:
            self.assertEqual(len(tracker.get_metric_history(remote.info.run_id, key)), 1)

    @unittest.skipUnless(os.environ.get("R2P_TRACKING_TEST") == "1", "Needs isolated PostgreSQL-backed MLflow.")
    def test_outbox_persists_ambiguous_links_and_mismatches_without_overwriting(self):
        tracker = MlflowClient("http://mlflow:5000")
        for fault in ("ambiguous", "metric", "history", "parameter", "identity"):
            with self.subTest(fault=fault):
                run, export = self.pending_export()
                with patch.object(tracker, "log_batch", side_effect=MlflowException("interrupted")), \
                        self.assertRaises(MlflowException):
                    tracking_exports.reconcile_export(self.dsn, run, export, client=tracker)
                query = f"tags.export_id = '{export}'"
                original, = tracker.search_runs(["0"], filter_string=query)
                remote = original.info.run_id
                if fault == "ambiguous":
                    tracker.create_run("0", tags={"export_id": export})
                elif fault == "metric":
                    tracker.log_metric(remote, "scored", 99)
                elif fault == "history":
                    for timestamp in (1, 2):
                        tracker.log_metric(remote, "scored", 3, timestamp=timestamp, step=0)
                elif fault == "parameter":
                    tracker.log_param(remote, "scope", "BSE")
                else:
                    tracker.set_tag(remote, "book_id", "other")
                path = f"/market/v2/status?run_id={run}"
                before = self.client.get(path).json()
                for _ in range(2):
                    response = self.client.post("/market/v2/tracking-retry", json={"run_id": run, "export_id": export})
                    self.assertEqual(response.status_code, 409)
                after = self.client.get(path).json()
                self.assertEqual(after["tracking"][0]["status"], "conflict")
                self.assertIsNone(after["tracking"][0]["tracking_run_id"])
                self.assertEqual(after["book"], before["book"])
                self.assertEqual(len(tracker.search_runs(["0"], filter_string=query)), 2 if fault == "ambiguous" else 1)
                self.assertEqual(tracker.get_run(remote).info.status, "RUNNING")

    def test_paused_open_survives_restart_and_resume_is_idempotent(self):
        request = request_for()
        self.research(request)
        self.advance(request, 0)
        paused = self.control(request, "pause", 0)
        self.assertEqual(paused.json()["state"], "paused")
        self.client = self.open_client()
        self.assertEqual(self.post(request, 1).status_code, 409)
        self.assertEqual(self.post(request, 1, 1).status_code, 409)
        resume = self.control(request, "resume", 1)
        self.assertEqual(resume.json()["generation"], 2)
        self.assertEqual(self.control(request, "resume", 1).json(), resume.json())
        self.assertEqual(self.post(request, 1, 0).status_code, 409)
        self.assertEqual(self.advance(request, 1, 2)["shares"], 12)
        self.assertEqual(self.control(request, "pause", 0).status_code, 409)

    def test_cancel_wins_race_and_replacement_can_only_reduce(self):
        first, second = request_for(), request_for(18)
        self.research(first)
        self.advance(first, 0)
        self.advance(first, 1)
        self.research(second)
        self.assertEqual(self.advance(second, 2)["intent"]["code"], "D")
        entered, proceed = Event(), Event()
        original = supervised_book._history

        def delayed(*args):
            rows = original(*args)
            entered.set()
            self.assertTrue(proceed.wait(5))
            return rows

        with patch.object(supervised_book, "_history", delayed), ThreadPoolExecutor(max_workers=1) as pool:
            call = pool.submit(self.post, second, 3)
            self.assertTrue(entered.wait(5))
            try:
                cancelled = self.control(second, "cancel", 0)
                self.assertEqual(cancelled.json()["state"], "cancelled")
            finally:
                proceed.set()
            self.assertEqual(call.result().status_code, 409)
        self.client = self.open_client()
        self.assertEqual(self.control(second, "resume", 1).status_code, 409)
        self.assertEqual(self.post(second, 3, 1).status_code, 409)
        self.assertEqual(self.advance(first, 1)["shares"], 12)
        replacement = second.model_copy(update={"run_id": "exit-after-cancel"})
        self.research(replacement)
        reduced = self.advance(replacement, 3)
        self.assertEqual((reduced["cash"], reduced["shares"], reduced["decision_id"]), ("100042.00", 0, None))
        self.assertEqual([f["code"] for f in reduced["fills"]], ["B"])

    def test_control_generation_rejects_stale_replies_before_join(self):
        request = request_for()
        dsn = self.dsn

        class PauseOnFirstReply(MockReader):
            paused = False

            async def read(self, question, *, objection):
                if not self.paused:
                    self.paused = True
                    change_control(dsn, ControlRequest(request=request, action="pause", generation=0))
                return await super().read(question, objection=objection)

        with patch("agentic_trading_lab.supervised_research.join_research", side_effect=AssertionError):
            with self.assertRaises(IdempotencyConflictError):
                self.research(request, PauseOnFirstReply())
        with patch("agentic_trading_lab.supervised_research.dispatch", side_effect=AssertionError):
            with self.assertRaises(IdempotencyConflictError):
                self.research(request)
        frozen = ResearchLog(dsn, request).load()
        self.assertEqual((frozen.stage, frozen.attempts), ("researching", ()))
        self.assertEqual(self.control(request, "resume", 1).status_code, 200)
        with patch("agentic_trading_lab.research_runs.freeze_research", side_effect=AssertionError):
            resumed = self.research(request)
        self.assertEqual(resumed.audit["deadline"], frozen.deadline.isoformat())
        self.assertEqual(self.advance(request, 0, 2)["intent"]["code"], "B")

    def test_multi_position_is_fresh_only_and_persists_independent_holdings(self):
        original = request_for()
        self.research(original)
        self.advance(original, 0)
        wrong = request_for(18, policy="multi_position_v1")
        with self.assertRaises(IdempotencyConflictError):
            self.research(wrong)
        history = []
        for day in (17, 18, 21):
            request = request_for(day, book="pair", policy="multi_position_v1")
            self.research(request)
            plan = self.advance(request, len(history))
            history.append(plan)
            self.assertEqual(plan["book_mode"], "multi_position_v1")
            row = self.advance(request, len(history))
            history.append(row)
            self.client = self.open_client()
            self.assertEqual(self.advance(request, row["step"]), row)
        self.assertEqual(history[0]["cash"], "100000")
        self.assertEqual(history[1]["fees"], "10.75")
        self.assertEqual([(p["code"], p["shares"]) for p in history[3]["positions"]], [("B", 6), ("D", 39)])
        self.assertEqual(history[3]["fills"][0]["schedule_version"], "fictional-1")
        self.assertEqual(history[5]["fills"][0]["schedule_version"], "fictional-2")
        self.assertEqual(Decimal(history[4]["unsettled"]), 0)
        self.assertFalse(self.advance(request, 6)["reservations"])
        self.assertIsNone(self.advance(request, 7)["equity"])
        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("""
                SELECT security_id, shares FROM research_v1.positions
                WHERE experiment_id='baseline' AND book_id='pair' AND step=3 ORDER BY security_id
            """).fetchall(), [("B", 6), ("D", 39)])
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.pending_exports").fetchone(), (2,))
        self.tracker.record.assert_not_called()

    def test_multi_position_partial_sells_charge_once_and_retry_without_repricing(self):
        first, second = (request_for(d, book="pair", policy="multi_position_v1") for d in (17, 18))
        self.research(first)
        self.advance(first, 0)
        self.advance(first, 1)
        self.research(second)
        self.advance(second, 2)
        quotes = opening_observations()
        key = (second.cutoff.date(), "B", "BSE")
        quotes[key] = replace(quotes[key], capacity=5)
        with patch.object(supervised_book, "opening_observations", return_value=quotes):
            result = self.advance(second, 3)
        sales = [f for f in result["fills"] if f["code"] == "B"]
        self.assertEqual([f["quantity"] for f in sales], [3, 2])
        self.assertEqual([f["assessment"]["dp"] for f in sales], ["12", "0"])
        self.assertEqual(len({f["event_id"] for f in sales}), 2)
        with patch.object(supervised_book, "opening_observations", side_effect=AssertionError):
            self.assertEqual(self.advance(second, 3), result)
