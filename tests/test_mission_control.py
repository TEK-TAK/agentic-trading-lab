"""Tasks 3.1-3.4 [MIS-001, MOD-001, MOD-002, HUM-001]: Mission controller, modes, and human leads."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import json
import os
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
import psycopg
from psycopg import sql

from agentic_trading_lab.connected_market import create_fixture_market_app
from agentic_trading_lab.current_research import CurrentResearch, create_current_research_app, minute_forecast
from agentic_trading_lab.event_journal import MarketEvent, ReplayScope, append_event
from agentic_trading_lab.evidence_records import EvidenceRevision, Filing
from agentic_trading_lab.llm_reader import LiveLLMReader, ReaderUnavailableError
from agentic_trading_lab.market_records import IST
from agentic_trading_lab.market_snapshot import FictionalMarket, MarketSnapshotPort
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.mission_control import (
    AssistedCommand,
    LeadQueryRequest,
    MissionActionItem,
    MissionSpec,
    MissionTick,
    SessionRefresh,
    control_mission,
    mission_status,
    register_mission,
    resolve_assisted_focus,
    start_assisted_focus,
    step_mission,
    submit_lead_or_explanation,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import research_run
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.session_acquisition import SessionFeed
from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.stock_bank import research_queue


def _make_filing_event(*, source_event_id: str, issuer: str, available_at: datetime, text: str) -> MarketEvent:
    rev = EvidenceRevision(
        source_id="fixture-exchange",
        origin_id=f"orig-{source_event_id}",
        event_id=source_event_id,
        revision=1,
        observation_date=available_at.astimezone(IST).date(),
        published_at=available_at - timedelta(minutes=5),
        received_at=available_at - timedelta(minutes=1),
        available_from=available_at,
        data=Filing(
            family="filing",
            issuer=issuer,
            text=text,
        ),
    )
    return MarketEvent(
        version="market-event.v1",
        data_class="fictional",
        observed_at=available_at - timedelta(minutes=10),
        affected_ids=(issuer,),
        payload=rev,
    )


class SessionPhaseTests(unittest.TestCase):
    def test_research_queue_caps_candidates_after_vetoes_and_breaks_ties_by_isin(self):
        from tests.test_llm_reader import _permitted_context

        screen = _permitted_context().screen()
        eligible = next(row for row in screen.ranked if not row.reasons)
        spec = MissionSpec(mission_id="cap", experiment_id="exp", scope_id="scope", replay_id="rep",
                           objective="Compare", allowed_issuers=(eligible.candidate.security.issuer,))
        rows = []
        for i in range(23):
            stock = replace(eligible.candidate.security, code=f"INE{i:09d}")
            if i == 0:
                stock = replace(stock, issuer="outside")
            rows.append(replace(eligible, candidate=replace(eligible.candidate, security=stock),
                                reasons=("cost hurdle",) if i == 1 else ()))
        plan, summary = research_queue(replace(screen, ranked=tuple(reversed(rows))), spec)
        self.assertEqual([s.subject for s in plan.selected], [r.candidate.security.code for r in rows[2:22]])
        self.assertEqual((summary["deferred"], summary["vetoed_after_screen"]), (1, 2))
        empty, summary = research_queue(replace(screen, ranked=tuple(rows[:2])), spec)
        self.assertFalse(empty.selected)
        self.assertEqual(summary["shortlist"], [])

    def test_intraday_model_ignores_forming_candle_and_rejects_gaps(self):
        opening = datetime(2026, 12, 17, 9, 15, tzinfo=IST)
        cutoff = opening + timedelta(minutes=60, seconds=10)
        rows = [[(opening + timedelta(minutes=i)).isoformat(), 100, 110, 90, 100 + i % 7, 200]
                for i in range(61)]

        def forecast(bars):
            return minute_forecast({"status": "success", "data": {"candles": bars}},
                                   opening=opening, cutoff=cutoff)

        result = forecast(rows[:-1])
        rows[-1][4] = 105
        self.assertEqual(forecast(rows[::-1]), result)
        self.assertEqual(result["training_rows"], 40)
        self.assertTrue(0 <= result["probability_up"] <= 1)
        for invalid in (rows[:-2], rows[:30] + rows[31:], rows + [rows[1]]):
            with self.assertRaises(ValidationError):
                forecast(invalid)

    def test_session_feed_requires_both_venues_or_explicit_holiday(self) -> None:
        at = datetime(2026, 2, 10, 10, tzinfo=IST)
        command = SessionRefresh(action="refresh_session", mission_id="m", expected_generation=1)
        request = Mock()
        feed = SessionFeed("m", "calendar", "fictional", request)
        timing = {"exchange": "NSE", "start_time": int(at.timestamp() * 1000),
                  "end_time": int((at + timedelta(hours=1)).timestamp() * 1000)}
        for rows in ([timing], [timing, timing], [{**timing, "start_time": False}],
                     [{**timing, "start_time": 0}], [timing, {**timing, "exchange": "BSE",
                                                              "end_time": timing["end_time"] + 1000}]):
            request.return_value = {"status": "success", "data": rows}
            with self.subTest(rows=rows), self.assertRaises(ValidationError):
                feed.observe(command, at)
        holiday = {"date": "2026-02-10", "holiday_type": "TRADING_HOLIDAY",
                   "closed_exchanges": ["NSE", "BSE"], "open_exchanges": []}
        for data in ([], [{**holiday, "closed_exchanges": ["NSE"]}],
                     [{**holiday, "open_exchanges": [{"exchange": "NSE"}]}], [holiday]):
            request.side_effect = [{"status": "success", "data": []}, {"status": "success", "data": data}]
            if data == [holiday]:
                self.assertEqual(feed.observe(command, at).next_activity(at), "standby")
            else:
                with self.assertRaises(ValidationError):
                    feed.observe(command, at)

    def test_special_session_boundaries_and_stale_status(self) -> None:
        opening = datetime(2026, 12, 17, 18, 0, tzinfo=IST)
        closing = opening + timedelta(hours=1)
        for status, observed, now, expected in (
            ("closed", -1, -1, "prepare_research"),
            ("closed", -1, 0, "await_fresh_session"),
            ("open", 0, 0, "monitor_market"),
            ("open", 0, 61, "await_fresh_session"),
            ("open", 2, 1, "await_fresh_session"),
            ("open", 3599, 3600, "await_fresh_session"),
            ("closed", 3600, 3600, "review_session"),
            ("holiday", 0, 0, "standby"),
            ("unknown", 0, 0, "await_fresh_session"),
        ):
            with self.subTest(status=status, observed=observed, now=now):
                tick = MissionTick.model_validate({
                    "action": "tick", "mission_id": "test", "expected_generation": 1,
                    "calendar_version": "special", "market_status": status,
                    "opens_at": opening, "closes_at": closing,
                    "observed_at": opening + timedelta(seconds=observed),
                })
                self.assertEqual(tick.next_activity(opening + timedelta(seconds=now)), expected)


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Requires disposable migration test cluster")
class MissionControlTests(unittest.TestCase):
    def setUp(self) -> None:
        socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"mission_{uuid4().hex[:12]}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
        self.addCleanup(self._drop_db, socket, self.db_name)
        self.dsn = f"{socket} dbname={self.db_name}"
        migrate_research_database(self.dsn)

    @staticmethod
    def _drop_db(socket: str, db_name: str) -> None:
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))

    def test_current_worker_refresh_dispatches_once_and_never_exposes_manual_execution(self):
        from tests.test_llm_reader import GATEWAY, RUNTIME, _critic_response, _permitted_context, _valid_llm_payload_for_question

        base = _permitted_context()
        req = base.run.request
        spec = MissionSpec(mission_id="current", experiment_id=req.experiment_id, scope_id=req.book_id,
                           replay_id="current", objective="Research only", data_class="historical",
                           calendar_version=base.run.manifest.calendar_version)
        opening = req.cutoff.astimezone(IST) + timedelta(minutes=15)
        now = opening + timedelta(minutes=75, seconds=5)
        fixture = FictionalMarket(req.session)
        batch = fixture.read(req.session)
        codes = {letter: f"INE100{letter}01010" for letter in "ABCDEF"}
        code = codes["B"]
        periods = tuple(replace(p, listing=replace(p.listing, security=replace(
            p.listing.security, code=codes[p.listing.security.code]))) for p in batch.universe.listings)
        day = replace(batch.day, listings=tuple(p.listing for p in periods),
                      history=tuple(replace(m, series=codes.get(m.series, m.series)) for m in batch.day.history))
        bank = Mock(spec=MarketSnapshotPort)
        bank.source = replace(fixture.source, data_class="historical", authorization_id="test-only",
                              permitted_uses=("paper", "external_model"),
                              coverage=fixture.source.coverage.model_copy(update={"market": "complete"}))
        bank.read.return_value = replace(batch, day=day, universe=replace(
            batch.universe, listings=periods, expected_listings=len(periods)))
        paths = []
        halt_after_review = False
        market_status = "NORMAL_OPEN"

        def market(method, path):
            paths.append(path)
            self.assertEqual(method, "GET")
            start = int(opening.timestamp() * 1000)
            if path.startswith("/v2/market/timings/"):
                data = [{"exchange": v, "start_time": start, "end_time": start + 21600000} for v in ("NSE", "BSE")]
            elif path.startswith("/v2/market/status/"):
                updated = start - 900000 if market_status == "PRE_OPEN_START" else start
                data = {"exchange": path.split("/")[-1], "status": market_status, "last_updated": updated}
            else:
                self.assertEqual(path, f"/v3/historical-candle/intraday/BSE_EQ%7C{code}/minutes/1")
                data = {"candles": [[(opening + timedelta(minutes=i)).isoformat(), 100, 110, 90, 100 + i % 7, 100]
                                    for i in range(75)]}
            return {"status": "success", "data": data}

        def gateway(request):
            nonlocal market_status
            body = json.loads(request.content)
            data = json.loads(body["messages"][-1]["content"])
            if body["model"] == "vio/critic":
                if halt_after_review:
                    market_status = "HALTED"
                return _critic_response(data)
            return httpx.Response(200, json={
                "model": "vio/analyst", "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                "choices": [{"message": {"content": json.dumps(_valid_llm_payload_for_question(data))}}],
            })

        feed = SessionFeed(spec.mission_id, spec.calendar_version, spec.data_class, market)
        reader = LiveLLMReader(api_base=GATEWAY, model_id="vio/analyst", deep_model_id="vio/critic",
                               transport=httpx.MockTransport(gateway))
        source = Mock(return_value=bank)
        permission = Mock(return_value=True)
        runtime = CurrentResearch(spec, feed, reader, source, permission)
        with self.assertRaises(ValidationError):
            replace(runtime, reader=MockReader())
        app = create_current_research_app(runtime, dsn=self.dsn, reader_dsn=self.dsn,
                                          token="operator", viewer_token="viewer")
        url = "/market/v2/missions"
        with (patch.dict(os.environ, RUNTIME), patch("agentic_trading_lab.llm_reader.read_secret", return_value="test"),
              patch.object(LiveLLMReader, "_check_grants"), patch("agentic_trading_lab.current_research.datetime", wraps=datetime) as clock,
              patch("agentic_trading_lab.session_acquisition.datetime", wraps=datetime) as feed_clock,
              patch("agentic_trading_lab.mission_control.datetime", wraps=datetime) as control_clock,
              TestClient(app, headers={"Authorization": "Bearer operator"}) as client):
            clock.now.return_value = feed_clock.now.return_value = control_clock.now.return_value = now
            self.assertEqual(client.post("/market/v2/advance", json={}).status_code, 404)
            register = dict(action="register", mission_id="current", spec=spec.model_dump(mode="json"))
            self.assertEqual(client.post(url, json=register).status_code, 200)
            command = dict(action="refresh_session", mission_id="current", expected_generation=0)
            self.assertEqual(client.post(url, json=command, headers={"Authorization": "Bearer viewer"}).status_code, 403)
            self.assertFalse(client.post(url, json=command).json()["transitioned"])
            self.assertEqual(paths, [])
            self.assertEqual(client.post(url, json=dict(command, action="arm")).status_code, 200)
            market_status = "PRE_OPEN_START"
            early = opening - timedelta(minutes=12)
            clock.now.return_value = feed_clock.now.return_value = control_clock.now.return_value = early
            morning = client.post(url, json=dict(command, expected_generation=1)).json()
            self.assertEqual(morning["research"], "screening")
            saved = client.get(url, params={"mission_id": "current"}).json()
            self.assertEqual(saved["model_calls_used"], 0)
            self.assertEqual(saved["receipts"][0]["status"], "completed", saved["receipts"])
            summary = saved["receipts"][0]["detail"]
            self.assertEqual(summary["coverage"]["listings"], 8)
            self.assertEqual([s["isin"] for s in summary["shortlist"]], [code])
            duplicate = client.post(url, json=dict(command, expected_generation=saved["generation"])).json()
            self.assertEqual(duplicate["research"], "outside_forecast_window")
            source.assert_called_once()
            permission.assert_not_called()
            market_status = "NORMAL_OPEN"
            clock.now.return_value = feed_clock.now.return_value = control_clock.now.return_value = now
            first_run = client.post(url, json=dict(command, expected_generation=saved["generation"])).json()
            self.assertEqual(first_run["research"], "reserved")
            status = client.get(url, params={"mission_id": "current"}).json()
            self.assertEqual(status["model_calls_used"], 6, status["receipts"])
            detail = status["receipts"][-1]["detail"]
            self.assertEqual(detail["morning_digest"], summary["evidence_digest"])
            self.assertEqual(detail["critic"]["outcome"], "pass")
            self.assertEqual(len(detail["findings"]), 5)
            self.assertEqual(detail["forecasts"][code]["instrument"], f"BSE_EQ|{code}")
            repeated = client.post(url, json=dict(command, expected_generation=status["generation"])).json()
            self.assertEqual(repeated["research"], "already_requested")
            self.assertEqual(source.call_count, 2)
            clock.now.return_value = feed_clock.now.return_value = control_clock.now.return_value = now + timedelta(minutes=5)
            source.return_value = fixture
            client.post(url, json=dict(command, expected_generation=status["generation"]))
            after = client.get(url, params={"mission_id": "current"}).json()
            self.assertEqual(after["receipts"][-1]["status"], "unavailable")
            self.assertEqual(after["model_calls_used"], 6)
            source.return_value = bank
            permission.return_value = False
            clock.now.return_value = feed_clock.now.return_value = control_clock.now.return_value = now + timedelta(minutes=10)
            client.post(url, json=dict(command, expected_generation=after["generation"]))
            denied = client.get(url, params={"mission_id": "current"}).json()
            self.assertEqual(denied["receipts"][-1]["detail"]["blocked"], "PermissionError")
            self.assertEqual(denied["model_calls_used"], 6)
            self.assertEqual(sum("/intraday/" in path for path in paths), 1)
            permission.return_value = True
            clock.now.return_value = feed_clock.now.return_value = control_clock.now.return_value = now + timedelta(minutes=15)
            original = bank.read.return_value
            bank.read.return_value = replace(original, day=replace(day, facts=tuple(
                replace(f, text="Updated filing") if f.kind == "filing" else f for f in day.facts)))
            client.post(url, json=dict(command, expected_generation=denied["generation"]))
            drift = client.get(url, params={"mission_id": "current"}).json()
            self.assertEqual(drift["receipts"][-1]["status"], "unavailable")
            self.assertEqual(drift["model_calls_used"], 6)
            bank.read.return_value = original
            halt_after_review = True
            clock.now.return_value = feed_clock.now.return_value = control_clock.now.return_value = now + timedelta(minutes=20)
            client.post(url, json=dict(command, expected_generation=drift["generation"]))
            halted = client.get(url, params={"mission_id": "current"}).json()
            self.assertEqual((halted["lifecycle_state"], halted["next_action"]), ("paused", "protective_halt"))
            self.assertEqual(halted["receipts"][-1]["detail"]["blocked"], "mission_changed")
            self.assertEqual(sum("/intraday/" in path for path in paths), 1)

    def test_31_durable_mission_persistence_checkpoint_recovery_and_conflict_rejection(self) -> None:
        spec = MissionSpec(
            mission_id="m-alpha-01",
            experiment_id="exp-m3",
            scope_id="scope-m3",
            replay_id="rep-m3",
            objective="Monitor fictional airline and cargo disclosures before 09:00 IST.",
            allowed_issuers=("A", "B"),
            max_actions=5,
            max_model_calls=10,
        )
        reg = register_mission(self.dsn, spec)
        self.assertEqual(reg["lifecycle_state"], "unarmed")
        self.assertIsNone(reg["interaction_mode"])
        self.assertEqual(reg["generation"], 0)

        # Idempotent re-register succeeds; conflicting objective or scope raises IdempotencyConflictError
        self.assertTrue(register_mission(self.dsn, spec)["idempotent_replay"])
        with self.assertRaises(IdempotencyConflictError):
            register_mission(
                self.dsn,
                spec.model_copy(update={"objective": "Mutated objective under existing ID"}),
            )
        with self.assertRaises(IdempotencyConflictError):
            register_mission(
                self.dsn,
                spec.model_copy(update={"allowed_issuers": ("A", "B", "C")}),
            )

        cutoff = session_cutoff_ist("2026-12-17", "09:00")
        rscope = ReplayScope(
            experiment_id=spec.experiment_id,
            book_id=spec.scope_id,
            replay_id=spec.replay_id,
            calendar_version=spec.calendar_version,
        )
        ev1 = _make_filing_event(
            source_event_id="ann-a-01", issuer="A", available_at=cutoff - timedelta(minutes=30), text="A fleet update",
        )
        ev2 = _make_filing_event(
            source_event_id="ann-b-01", issuer="B", available_at=cutoff - timedelta(minutes=20), text="B fuel update",
        )
        with psycopg.connect(self.dsn) as conn:
            append_event(conn, rscope, ev1)
            append_event(conn, rscope, ev2)

        armed = control_mission(self.dsn, mission_id=spec.mission_id, action="arm", expected_generation=0)
        self.assertEqual((armed["lifecycle_state"], armed["interaction_mode"], armed["generation"]), ("armed", "autonomous", 1))

        executed_keys: list[str] = []

        def tracked_runner(item: MissionActionItem):
            executed_keys.append(item.action_key)
            return {"summary": item.summary, "model_calls": 1}

        # Simulate interruption after completing only 1 of the 2 eligible actions
        step1 = step_mission(self.dsn, mission_id=spec.mission_id, cutoff=cutoff, max_steps=1, action_runner=tracked_runner)
        self.assertEqual(step1["actions_completed"], 1)
        self.assertEqual(len(executed_keys), 1)

        # Simulate cold worker restart: reload saved state without launching automatic work, pause then resume
        reloaded = mission_status(self.dsn, spec.mission_id)
        self.assertEqual(reloaded["actions_completed"], 1)
        self.assertEqual(len(reloaded["receipts"]), 1)

        paused = control_mission(self.dsn, mission_id=spec.mission_id, action="pause", expected_generation=1)
        self.assertEqual(paused["lifecycle_state"], "paused")
        # Stepping while paused executes zero actions
        idle_step = step_mission(self.dsn, mission_id=spec.mission_id, cutoff=cutoff, action_runner=tracked_runner)
        self.assertEqual(idle_step["executed"], [])
        self.assertEqual(len(executed_keys), 1)

        resumed = control_mission(self.dsn, mission_id=spec.mission_id, action="resume", expected_generation=2)
        self.assertEqual((resumed["lifecycle_state"], resumed["interaction_mode"]), ("armed", "autonomous"))
        step2 = step_mission(self.dsn, mission_id=spec.mission_id, cutoff=cutoff, action_runner=tracked_runner)
        self.assertEqual(step2["actions_completed"], 2)
        # Total runner invocations across both runs is 2 (the first completed action was NOT re-executed!)
        self.assertEqual(len(executed_keys), 2)
        self.assertEqual(len(set(executed_keys)), 2)

    def test_32_unarmed_default_autonomous_rehearsal_and_api_auth_boundaries(self) -> None:
        app = create_fixture_market_app(
            token="op-token",
            viewer_token="view-token",
            supervised_dsn=self.dsn,
            reader_dsn=self.dsn,
            replay_dsn=self.dsn,
        )
        with TestClient(app, base_url="http://127.0.0.1") as client:
            op = {"Authorization": "Bearer op-token"}
            vw = {"Authorization": "Bearer view-token"}

            # Unauthenticated -> 401; viewer GET -> 200 unarmed with zero automatic work; viewer POST -> 403
            self.assertEqual(client.get("/market/v2/missions").status_code, 401)
            initial = client.get("/market/v2/missions", headers=vw)
            self.assertEqual(initial.status_code, 200, initial.text)
            self.assertEqual(initial.json()["lifecycle_state"], "unarmed")
            self.assertFalse(initial.json()["configured"])

            spec_payload = {
                "mission_id": "m-api-01",
                "experiment_id": "exp-api",
                "scope_id": "scope-api",
                "replay_id": "rep-api",
                "objective": "Autonomous rehearsal within scoped issuers",
                "allowed_issuers": ["A"],
                "max_actions": 3,
                "max_model_calls": 6,
            }
            self.assertEqual(
                client.post("/market/v2/missions", json={"action": "register", "mission_id": "m-api-01", "spec": spec_payload}, headers=vw).status_code,
                403,
            )
            reg = client.post("/market/v2/missions", json={"action": "register", "mission_id": "m-api-01", "spec": spec_payload}, headers=op)
            self.assertEqual(reg.status_code, 200, reg.text)
            self.assertEqual(reg.json()["lifecycle_state"], "unarmed")

            cutoff = session_cutoff_ist("2026-12-17", "09:00")
            rscope = ReplayScope(experiment_id="exp-api", book_id="scope-api", replay_id="rep-api", calendar_version="nse-bse-v1")
            # Queue one in-scope event ('A') and one out-of-scope event ('Z')
            with psycopg.connect(self.dsn) as conn:
                append_event(conn, rscope, _make_filing_event(source_event_id="ev-in", issuer="A", available_at=cutoff - timedelta(minutes=15), text="In scope"))
                append_event(conn, rscope, _make_filing_event(source_event_id="ev-out", issuer="Z", available_at=cutoff - timedelta(minutes=10), text="Out of scope"))

            # Unarmed step performs zero work
            unarmed_step = client.post(
                "/market/v2/missions",
                json={"action": "step", "mission_id": "m-api-01", "cutoff": cutoff.isoformat()},
                headers=op,
            )
            self.assertEqual(unarmed_step.status_code, 200, unarmed_step.text)
            self.assertEqual(unarmed_step.json()["executed"], [])

            # Explicit arm + step processes only eligible scoped event ('A') without per-event start calls
            arm = client.post(
                "/market/v2/missions",
                json={"action": "arm", "mission_id": "m-api-01", "expected_generation": 0},
                headers=op,
            )
            self.assertEqual(arm.status_code, 200, arm.text)
            self.assertEqual(arm.json()["interaction_mode"], "autonomous")
            ran_resp = client.post(
                "/market/v2/missions",
                json={"action": "step", "mission_id": "m-api-01", "cutoff": cutoff.isoformat()},
                headers=op,
            )
            self.assertEqual(ran_resp.status_code, 200, ran_resp.text)
            ran = ran_resp.json()
            self.assertEqual(ran["actions_completed"], 1)
            self.assertEqual(len(ran["executed"]), 1)

    def test_session_refresh_fetches_scoped_evidence_and_rechecks_controls(self) -> None:
        spec = MissionSpec(mission_id="refresh", experiment_id="exp", scope_id="scope",
                           replay_id="rep", objective="Monitor both venues")
        register_mission(self.dsn, spec)
        opening = datetime(2026, 12, 17, 18, 0, tzinfo=IST)
        now = opening + timedelta(minutes=10)
        start = int(opening.timestamp() * 1000)
        timings = [{"exchange": venue, "start_time": start, "end_time": start + 3600000}
                   for venue in ("NSE", "BSE")]
        payloads = {
            "/v2/market/timings/2026-12-17": timings,
            "/v2/market/status/NSE": {"exchange": "NSE", "status": "NORMAL_OPEN", "last_updated": start},
            "/v2/market/status/BSE": {"exchange": "BSE", "status": "NORMAL_OPEN", "last_updated": start},
        }
        calls = []

        def read(method, path):
            self.assertEqual(method, "GET")
            calls.append(path)
            return {"status": "success", "data": payloads[path]}

        feed = SessionFeed(spec.mission_id, spec.calendar_version, spec.data_class, read)

        def worker(source: SessionFeed | None) -> TestClient:
            app = create_fixture_market_app(
                token="op-token", viewer_token="view-token", supervised_dsn=self.dsn,
                reader_dsn=self.dsn, replay_dsn=self.dsn, session_feed=source,
            )
            return TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer op-token"})

        url = "/market/v2/missions"
        refresh = dict(action="refresh_session", mission_id=spec.mission_id, expected_generation=0)
        with worker(feed) as client, patch("agentic_trading_lab.session_acquisition.datetime", wraps=datetime) as clock, \
                patch("agentic_trading_lab.mission_control.datetime", wraps=datetime) as worker_clock:
            clock.now.return_value = worker_clock.now.return_value = now
            self.assertFalse(client.post(url, json=refresh).json()["transitioned"])
            self.assertEqual(client.post(url, json={**refresh, "action": "arm"}).status_code, 200)
            self.assertEqual(client.post(url, json=refresh).status_code, 409)
            refresh["expected_generation"] = 1
            self.assertEqual(client.post(url, json=refresh, headers={"Authorization": "Bearer view-token"}).status_code, 403)
            self.assertEqual(client.post(url, json={**refresh, "market_status": "open"}).status_code, 422)
            manual = dict(refresh, action="tick", calendar_version=spec.calendar_version,
                          market_status="holiday", observed_at=now.isoformat())
            self.assertEqual(client.post(url, json=manual).status_code, 409)
            self.assertEqual(calls, [])
            result = client.post(url, json=refresh).json()
            self.assertEqual((result["generation"], result["next_action"]), (2, "monitor_market"))
            self.assertEqual(calls, list(payloads))
            refresh["expected_generation"] = 2
            self.assertFalse(client.post(url, json=refresh).json()["transitioned"])
            payloads["/v2/market/status/BSE"]["exchange"] = "NSE"
            self.assertEqual(client.post(url, json=refresh).status_code, 503)
            state = mission_status(self.dsn, spec.mission_id)
            self.assertEqual((state["generation"], state["next_action"]), (3, "await_fresh_session"))
            refresh["expected_generation"] = 3
        calls.clear()
        with worker(feed) as restarted:
            self.assertEqual(restarted.post(url, json=refresh).status_code, 409)
            self.assertEqual(calls, [])
        with worker(None) as disabled:
            for action, generation in (("pause", 3), ("resume", 4)):
                body = dict(refresh, action=action, expected_generation=generation)
                self.assertEqual(disabled.post(url, json=body).status_code, 200)
            self.assertEqual(disabled.post(url, json=dict(refresh, expected_generation=5)).status_code, 503)

    def test_pause_during_session_acquisition_cannot_be_overwritten(self) -> None:
        spec = MissionSpec(mission_id="interrupted", experiment_id="exp", scope_id="scope",
                           replay_id="rep", objective="Respect concurrent pause")
        register_mission(self.dsn, spec)

        def interrupt(method, path):
            control_mission(self.dsn, mission_id=spec.mission_id, action="pause", expected_generation=1)
            raise ConnectionError("private transport details")

        app = create_fixture_market_app(
            token="op-token", viewer_token="view-token", supervised_dsn=self.dsn,
            reader_dsn=self.dsn, replay_dsn=self.dsn,
            session_feed=SessionFeed(spec.mission_id, spec.calendar_version, spec.data_class, interrupt),
        )
        with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer op-token"}) as client:
            url = "/market/v2/missions"
            self.assertEqual(client.post(url, json=dict(action="arm", mission_id=spec.mission_id,
                                                        expected_generation=0)).status_code, 200)
            response = client.post(url, json=dict(action="refresh_session", mission_id=spec.mission_id,
                                                  expected_generation=1))
            self.assertEqual(response.status_code, 409)
            self.assertNotIn("private transport details", response.text)
        state = mission_status(self.dsn, spec.mission_id)
        self.assertEqual((state["generation"], state["lifecycle_state"]), (2, "paused"))

    def test_session_tick_restart_halt_and_terminal_stop(self) -> None:
        spec = MissionSpec(mission_id="session-test", experiment_id="exp", scope_id="scope",
                           replay_id="rep", objective="Monitor session")
        register_mission(self.dsn, spec)

        def worker() -> TestClient:
            app = create_fixture_market_app(
                token="op-token", viewer_token="view-token", supervised_dsn=self.dsn,
                reader_dsn=self.dsn, replay_dsn=self.dsn,
            )
            return TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer op-token"})

        url = "/market/v2/missions"
        tick = dict(action="tick", mission_id=spec.mission_id, calendar_version=spec.calendar_version,
                    market_status="unknown", observed_at=datetime.now(IST).isoformat(), expected_generation=0)

        def control(client: TestClient, action: str, generation: int) -> None:
            response = client.post(url, json=dict(action=action, mission_id=spec.mission_id,
                                                   expected_generation=generation))
            self.assertEqual(response.status_code, 200, response.text)

        with worker() as client:
            self.assertEqual(client.post(url, json=tick, headers={"Authorization": "Bearer view-token"}).status_code, 403)
            self.assertFalse(client.post(url, json=tick).json()["transitioned"])
            control(client, "arm", 0)
            tick["expected_generation"] = 1
            self.assertEqual(client.post(url, json={**tick, "calendar_version": "old"}).status_code, 409)
            changed = client.post(url, json=tick).json()
            self.assertEqual((changed["generation"], changed["next_action"]), (2, "await_fresh_session"))
            self.assertEqual(client.post(url, json=tick).status_code, 409)
            tick["expected_generation"] = 2
            self.assertFalse(client.post(url, json=tick).json()["transitioned"])
        with worker() as restarted:
            self.assertEqual(restarted.post(url, json=tick).status_code, 409)
            control(restarted, "pause", 2)
            control(restarted, "resume", 3)
            tick.update(expected_generation=4, market_status="halted")
            halted = restarted.post(url, json=tick).json()
            self.assertEqual((halted["lifecycle_state"], halted["next_action"]), ("paused", "protective_halt"))
            tick.update(expected_generation=5, market_status="holiday")
            self.assertFalse(restarted.post(url, json=tick).json()["transitioned"])
            control(restarted, "stop", 5)
            tick.update(expected_generation=6)
            final = restarted.post(url, json=tick).json()
            self.assertEqual((final["lifecycle_state"], final["receipts"]), ("stopped", []))

    def test_33_assisted_focus_preserves_held_risk_restores_once_and_respects_intervening_stop(self) -> None:
        spec = MissionSpec(
            mission_id="m-assist-01",
            experiment_id="exp-a3",
            scope_id="scope-a3",
            replay_id="rep-a3",
            objective="Standing autonomous monitor with held position B",
            allowed_issuers=("A", "B"),
        )
        register_mission(self.dsn, spec)
        control_mission(self.dsn, mission_id=spec.mission_id, action="arm", expected_generation=0)

        cutoff = session_cutoff_ist("2026-12-17", "09:00")
        rscope = ReplayScope(experiment_id="exp-a3", book_id="scope-a3", replay_id="rep-a3", calendar_version="nse-bse-v1")
        with psycopg.connect(self.dsn) as conn:
            append_event(
                conn,
                rscope,
                _make_filing_event(source_event_id="risk-b-alert", issuer="B", available_at=cutoff - timedelta(minutes=5), text="Urgent margin pressure on B"),
            )

        entered = start_assisted_focus(
            self.dsn,
            AssistedCommand(
                action="start",
                mission_id=spec.mission_id,
                assignment_id="focus-01",
                expected_generation=1,
                prompt="Explain supplier exposure for issuer A",
                target_issuers=("A",),
                created_at=cutoff - timedelta(minutes=10),
                expires_at=cutoff + timedelta(minutes=30),
            ),
        )
        self.assertEqual((entered["lifecycle_state"], entered["interaction_mode"]), ("armed", "assisted"))

        # Even if runtime AI fails on Assisted focus, held-risk review runs FIRST and stays active!
        order_seen: list[str] = []

        def flaky_ai_runner(item: MissionActionItem):
            order_seen.append(item.action_kind)
            if item.action_kind == "assisted_focus":
                raise ReaderUnavailableError("Runtime gateway timeout", category="timeout")
            return {"summary": item.summary, "model_calls": 0}

        during = step_mission(
            self.dsn,
            mission_id=spec.mission_id,
            cutoff=cutoff,
            held_issuers=("B",),
            action_runner=flaky_ai_runner,
        )
        self.assertEqual(order_seen, ["held_risk_review", "assisted_focus"])
        statuses = {e["action_kind"]: e["status"] for e in during["executed"]}
        self.assertEqual(statuses["held_risk_review"], "completed")
        self.assertEqual(statuses["assisted_focus"], "unavailable")

        # Complete Assisted assignment -> restores Autonomous ONCE
        restored1 = resolve_assisted_focus(
            self.dsn, mission_id=spec.mission_id, assignment_id="focus-01", resolution="completed",
        )
        self.assertTrue(restored1["restored_parent"])
        self.assertEqual((restored1["lifecycle_state"], restored1["interaction_mode"]), ("armed", "autonomous"))
        gen_after_restore = restored1["generation"]

        # Calling resolve again is idempotent and does NOT restore or increment generation a second time
        restored2 = resolve_assisted_focus(
            self.dsn, mission_id=spec.mission_id, assignment_id="focus-01", resolution="completed",
        )
        self.assertEqual(restored2["generation"], gen_after_restore)

        # Start second Assisted assignment, then operator STOPS parent mission before Assisted expires/completes
        entered2 = start_assisted_focus(
            self.dsn,
            AssistedCommand(
                action="start",
                mission_id=spec.mission_id,
                assignment_id="focus-02",
                expected_generation=gen_after_restore,
                prompt="Second temporary focus",
                created_at=cutoff,
                expires_at=cutoff + timedelta(minutes=15),
            ),
        )
        stopped = control_mission(
            self.dsn,
            mission_id=spec.mission_id,
            action="stop",
            expected_generation=entered2["generation"],
            reason="operator_emergency_stop",
        )
        self.assertEqual(stopped["lifecycle_state"], "stopped")

        # After cold restart, completing or expiring focus-02 MUST NOT re-arm the stopped parent mission!
        after_stop = resolve_assisted_focus(
            self.dsn, mission_id=spec.mission_id, assignment_id="focus-02", resolution="expired",
        )
        self.assertFalse(after_stop["restored_parent"])
        self.assertEqual(after_stop["lifecycle_state"], "stopped")
        self.assertIsNone(after_stop["interaction_mode"])

    def test_34_import_duty_human_lead_and_zero_mutation_explanation_query(self) -> None:
        # Seed a saved research_only run so we can also verify zero-mutation explain_only queries
        req = ResearchRunRequest(
            version="r2p.v1",
            experiment_id="exp-hum",
            book_id="scope-hum",
            run_id="run-hum-17",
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
                port=FictionalMarket("2026-12-17"),
                reader=MockReader(),
                purpose="research_only",
            )
        )
        spec = MissionSpec(
            mission_id="m-hum-01",
            experiment_id="exp-hum",
            scope_id="scope-hum",
            replay_id="rep-hum",
            objective="Monitor holdings A and B",
            allowed_issuers=("A", "B"),
        )
        register_mission(self.dsn, spec)
        cutoff = session_cutoff_ist("2026-12-17", "09:00")

        def table_counts() -> dict[str, int]:
            tables = (
                "evidence_documents", "books", "decisions", "reviews",
                "portfolio_steps", "positions", "mission_controls", "human_leads",
            )
            with psycopg.connect(self.dsn) as conn:
                return {
                    t: conn.execute(sql.SQL("SELECT count(*) FROM research_v1.{}").format(sql.Identifier(t))).fetchone()[0]
                    for t in tables
                }

        before_lead = table_counts()

        # Import-duty reference journey: unconfirmed import duty lead at 09:00 IST
        lead_res = submit_lead_or_explanation(
            self.dsn,
            LeadQueryRequest(
                mode="lead",
                mission_id=spec.mission_id,
                origin="operator_api",
                author="analyst-1",
                prompt="How does the proposed 15% solar wafer import duty affect our holdings?",
                as_of=cutoff,
                target_issuers=("A", "B"),
            ),
        )
        self.assertEqual(lead_res["trust_level"], "unverified_lead")
        self.assertEqual(lead_res["verdict"], "unknown")
        self.assertTrue(lead_res["evidence_gaps"])
        self.assertEqual(len(lead_res["supplier_gaps"]), 2)
        self.assertEqual(lead_res["facts_created"], 0)
        self.assertEqual(lead_res["orders_created"], 0)

        after_lead = table_counts()
        # Only human_leads incremented by 1; zero facts, books, decisions, or controls created!
        self.assertEqual(after_lead["human_leads"], before_lead["human_leads"] + 1)
        for unchanged in ("evidence_documents", "books", "decisions", "reviews", "portfolio_steps", "positions", "mission_controls"):
            self.assertEqual(after_lead[unchanged], before_lead[unchanged])

        # Explanation-only query mutates ZERO state across ALL tables (including human_leads and mission_controls)
        expl = submit_lead_or_explanation(
            self.dsn,
            LeadQueryRequest(
                mode="explain_only",
                prompt="Explain the saved 09:00 checkpoint for run-hum-17",
                as_of=cutoff,
                experiment_id=req.experiment_id,
                book_id=req.book_id,
                run_id=req.run_id,
            ),
        )
        self.assertEqual(expl["mode"], "explain_only")
        self.assertFalse(expl["mutated"])
        self.assertEqual(table_counts(), after_lead)


if __name__ == "__main__":
    unittest.main()
