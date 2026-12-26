"""Fictional, manually supplied events on a disposable socket-only store."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, timedelta
from decimal import Decimal
import os
from pathlib import Path
from threading import Event
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from fastapi.testclient import TestClient
from psycopg import sql
from pydantic import ValidationError as SchemaError

from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app
from agentic_trading_lab.event_journal import MarketEvent, ReplayScope, append_event, read_window
from agentic_trading_lab.event_queue import EventQueue, JournalOnly, QueueFull, RetryAnalysis, WorkSpec
from agentic_trading_lab.evidence_records import Economic, EvidenceRevision, FictionalEvidence
from agentic_trading_lab.market_records import FixtureMarket
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError


FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"
SCOPE = ReplayScope(experiment_id="demo", book_id="paper", replay_id="morning", calendar_version="dec-v1")


def at(clock):
    return session_cutoff_ist("2026-12-17", clock)


def oil(revision, clock, value):
    stamp = at(clock)
    return MarketEvent(
        version="market-event.v1", data_class="fictional", observed_at=at("08:40"),
        affected_ids=("fuel", "transport"),
        payload=EvidenceRevision(
            source_id="fixture-statistics", event_id="oil-17", origin_id="oil-index",
            revision=revision, supersedes_revision=revision - 1 if revision > 1 else None,
            observation_date=stamp.date(), published_at=stamp, received_at=stamp, available_from=stamp,
            data=Economic(family="economic", issuer="GLOBAL", series_id="oil", value=Decimal(value), unit="INR"),
        ),
    )


class EventContractTests(unittest.TestCase):
    def test_canonical_identity_and_caller_cannot_supply_approval_or_hash(self):
        original = oil(1, "08:45", 100)
        raw = original.model_dump()
        raw["observed_at"] = at("08:40").astimezone(UTC)
        raw["affected_ids"] = tuple(reversed(raw["affected_ids"]))
        retry = MarketEvent.model_validate(raw)
        self.assertEqual(original, retry)
        self.assertEqual(original.event_id(SCOPE), retry.event_id(SCOPE))
        self.assertEqual(original.content_hash, retry.content_hash)
        self.assertNotEqual(original.event_id(SCOPE), oil(2, "09:00", 105).event_id(SCOPE))
        for changes in ({"version": "market-event.v2"}, {"data_class": "historical"},
                        {"observed_at": at("09:00")}, {"observed_at": at("08:40").replace(tzinfo=None)},
                        {"affected_ids": ()}, {"affected_ids": ("fuel", "fuel")},
                        {"content_hash": "0" * 64}, {"approved": True}):
            with self.subTest(changes=changes), self.assertRaises(SchemaError):
                MarketEvent.model_validate({**raw, **changes})
        with self.assertRaisesRegex(SchemaError, "suggested source"):
            MarketEvent.model_validate({**raw, "payload": {**raw["payload"], "source_id": "unregistered"}})
        pack = FictionalEvidence.model_validate_json((FIXTURES / "evidence-v1.json").read_bytes())
        flow = next(row for row in pack.records if row.data.family == "participant")
        with self.assertRaisesRegex(SchemaError, "GLOBAL"):
            MarketEvent.model_validate({**raw, "payload": flow, "observed_at": flow.published_at})


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class JournalDatabase(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No upstream calls")))
        socket = "host=/run/r2p-test connect_timeout=3"
        name = f"journal_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute("""
                SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL
            """).fetchone(), ("r2p-migration-test", "", True))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        self.dsn = f"{socket} dbname={name}"
        migrate_research_database(self.dsn)
        self.conn = self.enterContext(psycopg.connect(self.dsn, autocommit=True))


class EventJournalTests(JournalDatabase):
    def test_out_of_order_correction_keeps_history_and_strict_cutoff(self):
        first, update, correction = oil(1, "08:45", 100), oil(2, "09:00", 105), oil(3, "11:30", 103)
        append_event(self.conn, SCOPE, first)
        frozen = read_window(self.conn, SCOPE, at("09:00"))
        self.assertEqual(frozen.history, (first,))
        append_event(self.conn, SCOPE, correction)
        incomplete = read_window(self.conn, SCOPE, at("11:31"))
        self.assertEqual(incomplete.quarantined, (correction,))
        self.assertFalse(incomplete.evidence.reports)
        append_event(self.conn, SCOPE, update)
        for clock, expected in (("08:45", None), ("09:00", first), ("11:30", update), ("11:31", correction)):
            window = read_window(self.conn, SCOPE, at(clock))
            self.assertFalse(window.quarantined)
            self.assertEqual(window.evidence.reports, ((expected.payload,),) if expected else ())
        self.assertEqual(window.history, (first, update, correction))
        self.assertEqual(window.history[-1].payload.supersedes_revision, window.history[-2].delivery.revision)
        self.assertEqual(read_window(self.conn, SCOPE, at("09:00")).snapshot_id, frozen.snapshot_id)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.books").fetchone(), (0,))
        with self.assertRaisesRegex(ValidationError, "timezone"):
            read_window(self.conn, SCOPE, at("09:00").replace(tzinfo=None))

    def test_duplicate_and_syndicated_news_preserve_references_and_quarantine_conflicts(self):
        pack = FictionalEvidence.model_validate_json((FIXTURES / "evidence-v1.json").read_bytes())
        news = [MarketEvent(version="market-event.v1", data_class="fictional", observed_at=r.published_at,
                            affected_ids=("B",), payload=r) for r in pack.records if r.data.family == "news"]
        receipts = [append_event(self.conn, SCOPE, event) for event in reversed(news)]
        self.assertEqual(len({r.event_id for r in receipts}), 3)
        first = news[0]
        retry = first.payload.model_copy(update={"received_at": at("09:15"), "available_from": at("09:15")})
        repeated = append_event(self.conn, SCOPE, first.model_copy(update={"payload": retry}))
        self.assertEqual(repeated.status, "duplicate")
        self.assertEqual(repeated.event_id, receipts[-1].event_id)
        morning = read_window(self.conn, SCOPE, at("09:00"))
        report, = morning.evidence.reports
        self.assertEqual(len(report), 3)
        self.assertEqual(report[0].received_at, first.delivery.received_at)
        changed = retry.model_copy(update={"data": retry.data.model_copy(update={"headline": "Disputed story"})})
        disputed = first.model_copy(update={"payload": changed})
        receipt = append_event(self.conn, SCOPE, disputed)
        self.assertEqual(receipt.status, "conflict")
        self.assertEqual(receipt.event_id, repeated.event_id)
        self.assertNotEqual(receipt.content_hash, repeated.content_hash)
        self.assertEqual(append_event(self.conn, SCOPE, disputed), receipt)
        later = read_window(self.conn, SCOPE, at("09:16"))
        self.assertEqual(len(later.history), 4)
        self.assertEqual(set(later.quarantined), {first, disputed})
        self.assertEqual(later.evidence.coverage["news"], 1)
        self.assertEqual(len(later.evidence.reports[0]), 2)
        self.assertIn("news: quarantined evidence", later.evidence.exceptions)
        self.assertEqual(read_window(self.conn, SCOPE, at("09:00")), morning)

    def test_retries_across_connections_and_independent_replay_scopes(self):
        event = oil(1, "08:45", 100)

        def send(_):
            with psycopg.connect(self.dsn) as conn:
                return append_event(conn, SCOPE, event)

        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = [result.status for result in pool.map(send, range(4))]
        self.assertEqual(sorted(statuses), ["duplicate", "duplicate", "duplicate", "inserted"])
        baseline = read_window(self.conn, SCOPE, at("09:00"))
        for field in ("experiment_id", "book_id", "replay_id", "calendar_version"):
            other = SCOPE.model_copy(update={field: "other"})
            self.assertFalse(read_window(self.conn, other, at("09:00")).history)
            receipt = append_event(self.conn, other, oil(1, "08:45", 200))
            self.assertEqual(receipt.status, "inserted")
            self.assertNotEqual(receipt.event_id, event.event_id(SCOPE))
            self.assertNotEqual(read_window(self.conn, other, at("09:00")).snapshot_id, baseline.snapshot_id)
        self.assertEqual(read_window(self.conn, SCOPE, at("09:00")), baseline)

    def test_wrong_series_is_not_a_correction_and_announced_splits_wait_for_effect(self):
        first = oil(1, "08:45", 100)
        correction = oil(2, "09:00", 110)
        changed = correction.payload.data.model_copy(update={"series_id": "currency"})
        wrong = correction.model_copy(update={"payload": correction.payload.model_copy(update={"data": changed})})
        append_event(self.conn, SCOPE, first)
        append_event(self.conn, SCOPE, wrong)
        window = read_window(self.conn, SCOPE, at("09:01"))
        self.assertEqual(window.quarantined, (wrong,))
        self.assertFalse(window.evidence.reports)
        self.assertEqual(read_window(self.conn, SCOPE, at("09:00")).history, (first,))
        fixture = FixtureMarket(FIXTURES / "generic-v1.json", "generic-v1")
        split = next(r for r in fixture.window(at("10:00")).records if r.economics.kind == "split")
        announcement = MarketEvent(version="market-event.v1", data_class="fictional",
                                   observed_at=split.provenance.published_at,
                                   affected_ids=(split.economics.isin,), payload=split)
        append_event(self.conn, SCOPE, announcement)
        self.assertIn(announcement, read_window(self.conn, SCOPE, at("09:00")).history)
        self.assertFalse(read_window(self.conn, SCOPE, at("09:15")).observations)
        self.assertEqual(read_window(self.conn, SCOPE, at("09:16")).observations, (split,))

    def test_market_observation_roundtrip_rollback_and_immutable_statement_guards(self):
        fixture = FixtureMarket(FIXTURES / "generic-v1.json", "generic-v1")
        observation = next(r for r in fixture.window(at("10:00")).records if r.economics.kind == "opening")
        event = MarketEvent(version="market-event.v1", data_class="fictional",
                            observed_at=observation.provenance.published_at,
                            affected_ids=(observation.economics.isin,), payload=observation)
        early = event.model_dump()
        early["observed_at"] = early["payload"]["provenance"]["published_at"] = at("08:45")
        with self.assertRaisesRegex(SchemaError, "before the session opened"):
            MarketEvent.model_validate(early)
        with self.assertRaisesRegex(ValidationError, "calendar"):
            append_event(self.conn, SCOPE.model_copy(update={"calendar_version": "other"}), event)
        with self.assertRaisesRegex(RuntimeError, "rollback"), self.conn.transaction():
            append_event(self.conn, SCOPE, event)
            raise RuntimeError("rollback")
        self.assertFalse(read_window(self.conn, SCOPE, at("10:00")).history)
        append_event(self.conn, SCOPE, event)
        self.assertFalse(read_window(self.conn, SCOPE, observation.provenance.available_from).observations)
        for command in ("UPDATE research_v1.market_events SET revision=2", "DELETE FROM research_v1.market_events",
                        "TRUNCATE research_v1.market_events, research_v1.event_work"):
            with self.assertRaisesRegex(psycopg.errors.ObjectNotInPrerequisiteState, "append-only"):
                self.conn.execute(command)
        self.assertEqual(read_window(self.conn, SCOPE, at("10:00")).observations, (observation,))
        changed = observation.economics.model_copy(update={"isin": "INE000X01022"})
        other = observation.model_copy(update={"economics": changed,
                                               "provenance": observation.provenance.model_copy(update={"revision": 2})})
        wrong = event.model_copy(update={"payload": other, "affected_ids": (changed.isin,)})
        append_event(self.conn, SCOPE, wrong)
        window = read_window(self.conn, SCOPE, at("10:00"))
        self.assertEqual(window.quarantined, (wrong,))
        self.assertFalse(window.observations)


class EventQueueTests(JournalDatabase):
    def setUp(self):
        super().setUp()
        self.queue = EventQueue(f"{self.dsn} application_name=event_worker", SCOPE)
        self.spec = WorkSpec(cutoff=at("09:00"), kind="impact", rule_version="fixture-v1")
        self.event = oil(1, "08:45", 100)

    def test_competing_consumers_release_connections_and_restart_after_publication(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            admissions = list(pool.map(lambda _: self.queue.submit(self.event, self.spec), range(4)))
        self.assertEqual(len(set(admissions)), 1)
        job = admissions[0]
        calls = []

        async def analyze(work):
            calls.append(work.work_id)
            self.assertEqual(work.event, self.event)
            self.assertEqual(work.work_id, job.work_id)
            self.assertIsNone(await asyncio.to_thread(self.queue.claim))
            self.assertEqual(self.queue.status(job.work_id).state, "leased")
            return "Fictional oil observation: 100 INR"

        finish = self.queue.finish

        def lose_reply(lease, report):
            finish(lease, report)
            raise ConnectionError("lost reply after commit")

        with patch.object(EventQueue, "finish", side_effect=lose_reply), self.assertRaises(ExceptionGroup) as error:
            asyncio.run(self.queue.consume(analyze))
        self.assertIsInstance(error.exception.exceptions[0], ConnectionError)
        restarted = EventQueue(self.dsn, SCOPE)
        result = restarted.submit(self.event, self.spec)
        self.assertEqual((result.state, result.attempts, result.report),
                         ("published", 1, "Fictional oil observation: 100 INR"))
        self.assertEqual(asyncio.run(restarted.consume(analyze)), ())
        self.assertEqual(calls, [job.work_id])
        self.assertEqual(restarted.backlog(), 0)
        self.assertIsNone(EventQueue(self.dsn, SCOPE.model_copy(update={"book_id": "other"})).status(job.work_id))
        self.assertEqual(self.conn.execute("""
            SELECT (SELECT count(*) FROM research_v1.market_events),
                   (SELECT count(report) FROM research_v1.event_work),
                   (SELECT count(*) FROM research_v1.books), (SELECT count(*) FROM research_v1.portfolio_steps)
        """).fetchone(), (1, 1, 0, 0))
        with self.assertRaisesRegex(psycopg.errors.ObjectNotInPrerequisiteState, "append-only"):
            self.conn.execute("UPDATE research_v1.event_work SET report='rewritten'")

    def test_two_analyses_overlap_without_open_connections_and_leave_next_page(self):
        for version in ("first", "second", "third"):
            self.queue.submit(self.event, self.spec.model_copy(update={"rule_version": version}))
        both = asyncio.Barrier(2)

        async def analyze(work):
            await asyncio.wait_for(both.wait(), timeout=5)
            self.assertEqual(self.conn.execute("""
                SELECT count(*) FROM pg_stat_activity
                WHERE datname=current_database() AND application_name='event_worker'
            """).fetchone(), (0,))
            self.assertEqual(self.queue.status(work.work_id).state, "leased")
            await asyncio.wait_for(both.wait(), timeout=5)
            return work.spec.rule_version

        page = asyncio.run(self.queue.consume(analyze))
        self.assertEqual({result.report for result in page}, {"first", "second"})
        self.assertEqual(self.queue.backlog(), 1)

    def test_capacity_race_rolls_back_input_and_reserves_risk_and_status(self):
        first = self.queue.submit(self.event, self.spec)
        for i in range(18):
            self.queue.submit(self.event, self.spec.model_copy(update={"rule_version": f"v{i}"}))

        def submit_other(name):
            scope = SCOPE.model_copy(update={"replay_id": name})
            try:
                return EventQueue(self.dsn, scope).submit(self.event, self.spec)
            except QueueFull as exc:
                self.assertEqual(exc.backlog, 20)
                self.assertFalse(read_window(self.conn, scope, self.spec.cutoff).history)
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(submit_other, ("left", "right"))).count(None), 1)
        risk = self.queue.submit(self.event, self.spec.model_copy(update={"kind": "risk"}))
        self.assertEqual(self.queue.backlog(), 21)
        self.assertEqual(self.queue.submit(self.event, self.spec), first)
        with self.assertRaisesRegex(QueueFull, "retry later"):
            self.queue.submit(self.event, WorkSpec(cutoff=at("09:01"), kind="risk", rule_version="next"))
        with ThreadPoolExecutor(max_workers=4) as pool:
            leases = [lease for lease in pool.map(lambda _: self.queue.claim(), range(4)) if lease]
        self.assertEqual(len({lease.work.work_id for lease in leases}), 2)
        self.assertEqual(len(leases), 2)
        self.assertIn(risk.work_id, {lease.work.work_id for lease in leases})
        self.assertEqual(self.queue.status(risk.work_id).state, "leased")

    def test_expiry_fences_late_worker_and_exhausts_crashed_attempts(self):
        job = self.queue.submit(self.event, self.spec)
        first = self.queue.claim()
        with patch("agentic_trading_lab.event_queue._now", return_value=first.until) as clock:
            with self.assertRaisesRegex(IdempotencyConflictError, "Expired"):
                self.queue.finish(first, "late")
            second = self.queue.claim()
            with self.assertRaisesRegex(IdempotencyConflictError, "superseded"):
                self.queue.finish(first, "stale")
            self.assertEqual(self.queue.status(job.work_id).last_error, "lease_expired")
            clock.return_value = second.until
            third = self.queue.claim()
            clock.return_value = third.until
            self.assertIsNone(self.queue.claim())
        result = self.queue.status(job.work_id)
        self.assertEqual((result.state, result.attempts, result.last_error, result.report),
                         ("failed", 3, "lease_expired", None))
        self.assertEqual(self.queue.submit(self.event, self.spec), result)

    def test_reclaimed_lease_can_commit_only_one_of_two_racing_replies(self):
        job = self.queue.submit(self.event, self.spec)
        abandoned = self.queue.claim()
        restarted = EventQueue(self.dsn, SCOPE)
        with patch("agentic_trading_lab.event_queue._now", return_value=abandoned.until):
            lease = restarted.claim()
            self.assertEqual(lease.attempt, 2)

            def deliver(report):
                try:
                    return restarted.finish(lease, report)
                except IdempotencyConflictError:
                    return None

            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(deliver, ("first reply", "second reply")))
        self.assertEqual(results.count(None), 1)
        saved = restarted.status(job.work_id)
        self.assertEqual(saved.state, "published")
        self.assertIn(saved, results)
        self.assertEqual(self.queue.submit(self.event, self.spec), saved)

    def test_transient_analysis_has_bounded_backoff_and_terminal_failure(self):
        job = self.queue.submit(self.event, self.spec)
        calls = []

        async def unavailable(work):
            calls.append(work.work_id)
            raise RetryAnalysis("fixture not ready")

        start = self.conn.execute("SELECT clock_timestamp()").fetchone()[0]
        with patch("agentic_trading_lab.event_queue._now", return_value=start) as clock:
            for seconds, expected in ((0, "ready"), (1, "ready"), (3, "failed")):
                clock.return_value = start + timedelta(seconds=seconds)
                result, = asyncio.run(self.queue.consume(unavailable))
                self.assertEqual(result.state, expected)
                self.assertEqual(result.last_error, "analysis_failed")
                self.assertEqual(asyncio.run(self.queue.consume(unavailable)), ())
        self.assertEqual(calls, [job.work_id] * 3)
        self.assertEqual(self.queue.backlog(), 0)

    def test_deadline_and_control_generation_cannot_be_reset_by_restart(self):
        job = self.queue.submit(self.event, self.spec)
        lease = self.queue.claim()
        self.conn.execute("""
            INSERT INTO research_v1.replay_controls (scope_id, generation, state)
            VALUES (%s,1,'paused'), (%s,2,'running')
        """, (SCOPE.scope_id, SCOPE.scope_id))
        with self.assertRaisesRegex(IdempotencyConflictError, "generation"):
            self.queue.finish(lease, "stale")
        deadline = self.conn.execute("SELECT deadline FROM research_v1.event_work").fetchone()[0]
        with patch("agentic_trading_lab.event_queue._now", return_value=deadline):
            self.assertIsNone(EventQueue(self.dsn, SCOPE).claim())
        status = self.queue.status(job.work_id)
        self.assertEqual((status.state, status.last_error, status.report), ("failed", "deadline", None))

    def test_snapshot_conflict_blocks_publish_but_later_evidence_does_not(self):
        job = self.queue.submit(self.event, self.spec)
        lease = self.queue.claim()
        self.assertIsInstance(self.queue.submit(oil(2, "09:00", 105), self.spec), JournalOnly)
        self.assertEqual(self.queue.finish(lease, "original").state, "published")
        other = self.spec.model_copy(update={"cutoff": at("09:01")})
        update = self.queue.submit(oil(2, "09:00", 105), other)
        utc = WorkSpec(cutoff=at("09:01").astimezone(UTC), kind="impact", rule_version="fixture-v1")
        self.assertEqual(self.queue.submit(oil(2, "09:00", 105), utc), update)
        lease = self.queue.claim()
        self.assertIsInstance(self.queue.submit(oil(2, "09:00", 104), other), JournalOnly)
        rejected = self.queue.finish(lease, "untrusted")
        self.assertEqual((rejected.state, rejected.last_error, rejected.report), ("failed", "snapshot_changed", None))
        self.assertEqual(self.queue.status(job.work_id).report, "original")


class ManualReplayTests(JournalDatabase):
    path = "/market/v2/replay"
    key = SCOPE.model_dump(exclude={"calendar_version"})
    operator = {"Authorization": "Bearer operator"}
    viewer = {"Authorization": "Bearer viewer"}

    def client(self, enabled=True):
        return TestClient(create_market_app(
            token="operator", viewer_token="viewer", supervised_dsn=self.dsn,
            reader_dsn=self.dsn, replay_dsn=self.dsn if enabled else None,
        ))

    def command(self, client, action="step", generation=0, **fields):
        return client.post(self.path, headers=self.operator, json={
            **self.key, "action": action, "generation": generation, **fields,
        })

    def test_replay_is_opt_in_operator_only_and_rejects_forged_outcomes(self):
        with self.client(enabled=False) as client:
            self.assertEqual(self.command(client, step=0).status_code, 404)
        with self.client() as client:
            self.assertEqual(client.get(self.path, params=self.key).status_code, 401)
            self.assertEqual(client.get(self.path, params=self.key, headers=self.viewer).status_code, 403)
            for action in ("step", "pause", "resume", "cancel"):
                body = {**self.key, "action": action, "generation": 0}
                if action == "step":
                    body["step"] = 0
                self.assertEqual(client.post(self.path, headers=self.viewer, json=body).status_code, 403)
            for extra in ({"price": 500}, {"cutoff": "11:31"}, {"decision_id": "mine"}):
                self.assertEqual(self.command(client, step=0, **extra).status_code, 422)
            self.assertEqual(self.command(client, step=1).status_code, 409)
            self.assertEqual(self.command(client, "resume").status_code, 409)
        for table in ("market_events", "event_work", "replay_steps", "replay_controls"):
            self.assertEqual(self.conn.execute(sql.SQL("SELECT count(*) FROM research_v1.{}").format(
                sql.Identifier(table))).fetchone(), (0,))

    def test_frozen_morning_plan_and_corrected_advisory_survive_restart(self):
        with self.client() as client:
            first = self.command(client, step=0)
            self.assertEqual(first.status_code, 200, first.text)
            morning, = first.json()["history"]
            self.assertEqual(morning["kind"], "plan")
            self.assertEqual(morning["snapshot_id"], read_window(self.conn, SCOPE, at("09:00")).snapshot_id)
            self.assertEqual(morning["updates"][0]["report"], "OIL: 100 index points, revision 1.")
            plan = self.conn.execute("SELECT decision FROM research_v1.replay_steps WHERE step=0").fetchone()[0]
            self.assertEqual(plan["decision_id"], morning["decision_id"])
            self.assertEqual([r["revision"] for r in plan["context"] if r["source"].startswith("fixture-")], [1])
            self.assertEqual(self.command(client, "pause").json()["generation"], 1)
            self.assertEqual(self.command(client, generation=1, step=1).status_code, 409)
            self.assertEqual(self.command(client, "resume", generation=1).json()["generation"], 2)
            self.assertEqual(self.command(client, step=1).status_code, 409)
            self.assertEqual(self.command(client, "cancel", generation=1).status_code, 409)

        with patch("agentic_trading_lab.event_replay._analyze", side_effect=AssertionError("automatic work")), \
                patch("agentic_trading_lab.event_replay.screen_market", side_effect=AssertionError("replanned")), \
                self.client() as client:
            status = client.get(self.path, params=self.key, headers=self.operator)
            self.assertEqual(status.headers["cache-control"], "no-store")
            self.assertEqual(status.json()["next_step"], 1)
            self.assertEqual(status.json()["history"], [morning])
            self.assertEqual(self.command(client, generation=2, step=0).json(), status.json())
            self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.event_work").fetchone(), (1,))

        with self.client() as client:
            update = self.command(client, generation=2, step=1).json()["history"][1]
            self.assertEqual([u["revision"] for u in update["updates"]], [2, 1])
            self.assertIn("82.40 INR/USD", update["updates"][1]["report"])
            final = self.command(client, generation=2, step=2).json()
            self.assertIsNone(final["next_step"])
            self.assertEqual(final["history"][:2], [morning, update])
            later = final["history"][2]
            self.assertEqual(later["decision_id"], morning["decision_id"])
            self.assertEqual(later["kind"], "advisory")
            self.assertNotEqual(later["snapshot_id"], morning["snapshot_id"])
            self.assertEqual(later["snapshot_id"], read_window(self.conn, SCOPE, at("11:31")).snapshot_id)
            self.assertEqual([u["supersedes_revision"] for u in later["updates"]], [2, 1])
            self.assertIn("103 index points", later["updates"][0]["report"])
            self.assertIn("82.60 INR/USD", later["updates"][1]["report"])
            self.assertEqual(self.command(client, generation=2, step=2).json(), final)
            other = client.get(self.path, params={**self.key, "book_id": "other"}, headers=self.operator)
            self.assertEqual(other.json()["history"], [])
        self.assertEqual(self.conn.execute("SELECT decision FROM research_v1.replay_steps WHERE step=0").fetchone(),
                         (plan,))
        self.assertEqual(self.conn.execute("""
            SELECT (SELECT count(*) FROM research_v1.replay_steps), (SELECT count(*) FROM research_v1.market_events),
                   (SELECT count(*) FROM research_v1.event_work WHERE state='published'),
                   (SELECT count(*) FROM research_v1.books), (SELECT count(*) FROM research_v1.portfolio_steps)
        """).fetchone(), (3, 5, 5, 0, 0))
        with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState):
            self.conn.execute("DELETE FROM research_v1.replay_steps")

    def test_cancel_is_terminal_and_does_not_touch_the_saved_plan(self):
        with self.client() as client:
            saved = self.command(client, step=0).json()["history"]
            self.assertEqual(self.command(client, "cancel").json()["control"], "cancelled")
            self.assertEqual(self.command(client, "resume", generation=1).status_code, 409)
            self.assertEqual(self.command(client, generation=1, step=1).status_code, 409)
            result = client.get(self.path, params=self.key, headers=self.operator).json()
            self.assertEqual(result["history"], saved)
            self.assertIsNone(result["next_step"])

    def test_restart_leaves_unfinished_input_idle_until_explicit_step(self):
        with self.client() as client, patch.object(EventQueue, "consume", return_value=()):
            response = self.command(client, step=0)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.headers["retry-after"], "1")
        with self.client() as client:
            saved = client.get(self.path, params=self.key, headers=self.operator).json()
            self.assertEqual((saved["next_step"], saved["history"]), (0, []))
            self.assertEqual(self.conn.execute("SELECT state, attempts FROM research_v1.event_work").fetchall(),
                             [("ready", 0)])
            self.assertEqual(self.command(client, step=0).status_code, 200)
            self.assertEqual(self.conn.execute("SELECT state, attempts FROM research_v1.event_work").fetchall(),
                             [("published", 1)])

    def test_pause_during_analysis_fences_the_reply_even_after_resume(self):
        started, release = Event(), Event()

        async def delayed(work):
            started.set()
            self.assertTrue(await asyncio.to_thread(release.wait, 10))
            return "stale analysis"

        with self.client() as client, patch("agentic_trading_lab.event_replay._analyze", delayed), \
                ThreadPoolExecutor(max_workers=1) as worker:
            pending = worker.submit(self.command, client, step=0)
            try:
                self.assertTrue(started.wait(5))
                self.assertEqual(self.command(client, "pause").status_code, 200)
                self.assertEqual(self.command(client, "resume", generation=1).status_code, 200)
            finally:
                release.set()
            self.assertEqual(pending.result(timeout=10).status_code, 409)
            saved = client.get(self.path, params=self.key, headers=self.operator).json()
            self.assertEqual((saved["generation"], saved["history"]), (2, []))
            self.assertEqual(self.conn.execute("SELECT count(report) FROM research_v1.event_work").fetchone(), (0,))
