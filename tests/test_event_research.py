"""Derive fictional oil changes from the journal, not the latest delivery."""

import asyncio
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import unittest
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb
from pydantic import ValidationError as PydanticValidationError

from agentic_trading_lab.advisory_findings import (
    append_advisory_assessment,
    append_advisory_assessment_in,
    build_advisory_assessment,
    read_advisory_assessments,
)
from agentic_trading_lab.event_journal import ReplayScope, append_event, read_window
from agentic_trading_lab.event_queue import CAPACITY, EventQueue, QueueFull, WorkSpec
from agentic_trading_lab.event_replay import ReplayKey, ReplayStep, replay_status, step_replay
from agentic_trading_lab.event_research import (
    CONNECTED_WORK_RULE_VERSION,
    ConnectedJournalStageResult,
    ConnectedQueueReport,
    ConnectedRunLink,
    ConnectedStageReceipt,
    ConnectedSupervisionResult,
    ConnectedWindowOutcome,
    ConnectedWindowRecord,
    EventResearchRequest,
    OilComparison,
    append_stage_receipt,
    append_stage_receipt_in,
    check_connected_window,
    derive_oil_shock,
    execute_connected_window,
    process_connected_journal_window,
    publish_connected_window_zero,
    read_connected_receipts,
    read_connected_receipts_in,
    register_connected_run,
    register_connected_run_in,
    run_connected_journal_window,
    run_connected_supervision,
    run_connected_window,
    run_connected_window_zero,
    supervise_connected_concurrent,
    supervise_connected_research,
    validate_connected_sequence,
)
from agentic_trading_lab.event_scenarios import (
    CONNECTED_CUTOFFS,
    EVENT_SCENARIOS,
    OIL_DECLINE_REFERENCE,
    OIL_DECLINE_RELEASES,
    OIL_DECLINE_SCENARIO_ID,
    OIL_REFERENCE,
    OIL_RELEASES,
    OIL_SCENARIO_ID,
)
from agentic_trading_lab.exposure_graph import (
    EventShock,
    HeldPosition,
    NodeRef,
    RelationshipPack,
    RelationshipRevision,
    explain_event_exposure,
)
from agentic_trading_lab.fictional_market import market_day
from agentic_trading_lab.fundamental_features import FundamentalMacroPack
from agentic_trading_lab.market import Fact, Listing, Security, finalize_market, screen_market
from agentic_trading_lab.market_snapshot import FictionalMarket, ListingPeriod, MarketSnapshotPort, read_snapshot
from agentic_trading_lab.research_context import (
    BRANCHES,
    SUPPLEMENTAL_BRANCHES,
    Excerpt,
    Question,
    freeze_research,
)
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_pool import RESEARCH_WORKERS, ResearchBusy, transaction
from agentic_trading_lab.research_runs import ControlRequest, ResearchLog, change_control, research_run
from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from tests.test_event_journal import FIXTURES, JournalDatabase, SCOPE, at


def with_data(event, **changes):
    data = event.payload.data.model_copy(update=changes)
    return event.model_copy(update={"payload": event.payload.model_copy(update={"data": data})})


class OilShockTests(JournalDatabase):
    def test_strict_cutoffs_preserve_selected_revision_and_provenance(self):
        for event in (OIL_REFERENCE, *OIL_RELEASES):
            append_event(self.conn, SCOPE, event)
        first, update, correction = OIL_RELEASES
        with self.assertRaises(ValidationError):
            derive_oil_shock(read_window(self.conn, SCOPE, at("08:45")))
        for clock, observation, change, direction in (
            ("09:00", first, Decimal("7.5"), "up"),
            ("09:01", update, Decimal("0"), None),
            ("11:31", correction, Decimal("-5"), "down"),
        ):
            with self.subTest(clock=clock):
                window = read_window(self.conn, SCOPE, at(clock))
                result = derive_oil_shock(window)
                self.assertEqual(result.snapshot_id, window.snapshot_id)
                self.assertEqual(result.reference, OIL_REFERENCE)
                self.assertEqual(result.observation, observation)
                self.assertIsInstance(result.change_pct, Decimal)
                self.assertEqual(result.change_pct, change)
                if direction is None:
                    self.assertIsNone(result.shock)
                else:
                    self.assertEqual(result.shock, EventShock.from_market_event(
                        observation, direction=direction, magnitude_pct=float(abs(change)),
                    ))

    def test_changed_update_uses_original_reference_not_previous_release(self):
        update = with_data(OIL_RELEASES[1], value=Decimal("90.25"))
        for event in (OIL_REFERENCE, OIL_RELEASES[0], update):
            append_event(self.conn, SCOPE, event)
        result = derive_oil_shock(read_window(self.conn, SCOPE, at("09:01")))
        self.assertEqual(result.change_pct, Decimal("-9.75"))
        self.assertEqual(result.shock, EventShock.from_market_event(update, direction="down", magnitude_pct=9.75))

    def test_missing_or_invalid_reference_blocks_comparison(self):
        for case, reference in (
            ("missing", None),
            ("zero", with_data(OIL_REFERENCE, value=Decimal("0"))),
            ("negative", with_data(OIL_REFERENCE, value=Decimal("-1"))),
            ("replaced", with_data(OIL_REFERENCE, value=Decimal("101"))),
            ("unit", with_data(OIL_REFERENCE, unit="INR")),
            ("series", with_data(OIL_REFERENCE, series_id="currency")),
        ):
            with self.subTest(case=case):
                scope = SCOPE.model_copy(update={"replay_id": case})
                if reference is not None:
                    append_event(self.conn, scope, reference)
                append_event(self.conn, scope, OIL_RELEASES[0])
                window = read_window(self.conn, scope, at("09:00"))
                with self.assertRaises(ValidationError):
                    derive_oil_shock(window)

    def test_disputed_update_cannot_fall_back_to_first_release(self):
        first, update, _ = OIL_RELEASES
        disputed = with_data(update, value=Decimal("103"))
        for event in (OIL_REFERENCE, first, update, disputed):
            append_event(self.conn, SCOPE, event)
        window = read_window(self.conn, SCOPE, at("09:01"))
        with self.assertRaises(ValidationError):
            derive_oil_shock(window)

    def test_decline_scenario_derives_opposite_signed_changes(self):
        for event in (OIL_DECLINE_REFERENCE, *OIL_DECLINE_RELEASES):
            append_event(self.conn, SCOPE, event)
        first, update, correction = OIL_DECLINE_RELEASES
        with self.assertRaises(ValidationError):
            derive_oil_shock(read_window(self.conn, SCOPE, at("08:45")), OIL_DECLINE_SCENARIO_ID)
        for clock, observation, change, direction in (
            ("09:00", first, Decimal("-7.5"), "down"),
            ("09:01", update, Decimal("0"), None),
            ("11:31", correction, Decimal("5"), "up"),
        ):
            with self.subTest(clock=clock):
                window = read_window(self.conn, SCOPE, at(clock))
                result = derive_oil_shock(window, OIL_DECLINE_SCENARIO_ID)
                self.assertIsInstance(result, OilComparison)
                self.assertEqual(result.snapshot_id, window.snapshot_id)
                self.assertEqual(result.reference, OIL_DECLINE_REFERENCE)
                self.assertEqual(result.observation, observation)
                self.assertIsInstance(result.change_pct, Decimal)
                self.assertEqual(result.change_pct, change)
                if direction is None:
                    self.assertIsNone(result.shock)
                else:
                    self.assertEqual(result.shock, EventShock.from_market_event(
                        observation, direction=direction, magnitude_pct=float(abs(change)),
                    ))


class EventResearchRequestTests(unittest.TestCase):
    def setUp(self):
        self.run_request = ResearchRunRequest(
            version="r2p.v1",
            run_id="oil-event-17",
            experiment_id="demo",
            book_id="paper",
            market="BOTH",
            session="2026-12-17",
            horizon="next_session",
            batch_id="candidate-market-17",
            policy_version="fictional-long-only-v1",
        )
        self.windows = tuple(
            EventResearchRequest(
                version="r2p.v1",
                request=self.run_request,
                event_scenario_id=OIL_SCENARIO_ID,
                window=index,
            )
            for index in range(3)
        )

    def test_digests_cutoffs_and_replay_scope_are_stable_and_isolated(self):
        self.assertEqual(CONNECTED_CUTOFFS, ("09:00", "09:01", "11:31"))
        self.assertIn(OIL_SCENARIO_ID, EVENT_SCENARIOS)
        self.assertIn(OIL_DECLINE_SCENARIO_ID, EVENT_SCENARIOS)
        w0, w1, w2 = self.windows
        ist = ZoneInfo("Asia/Kolkata")
        for window, clock in zip(self.windows, ("09:00", "09:01", "11:31"), strict=True):
            with self.subTest(window=window.window):
                self.assertEqual(window.scenario_spec, EVENT_SCENARIOS[OIL_SCENARIO_ID])
                self.assertEqual(window.cutoff, at(clock))
                self.assertEqual(window.cutoff.astimezone(ist).strftime("%Y-%m-%d %H:%M"), f"2026-12-17 {clock}")
                dumped = window.model_dump(mode="json")
                reordered = {
                    **dict(reversed(dumped.items())),
                    "request": dict(reversed(dumped["request"].items())),
                }
                retry = EventResearchRequest.model_validate(reordered)
                self.assertEqual(retry, window)
                self.assertEqual(retry.digest(), window.digest())
                self.assertEqual(retry.window_digest(), window.window_digest())
                self.assertEqual(retry.link_digest(), window.link_digest())
                self.assertEqual(window.digest(), window.window_digest())

        self.assertEqual(w0.link_digest(), w1.link_digest())
        self.assertEqual(w1.link_digest(), w2.link_digest())
        self.assertEqual(len({w0.digest(), w1.digest(), w2.digest()}), 3)
        self.assertEqual(len({w0.window_digest(), w1.window_digest(), w2.window_digest()}), 3)

        self.assertIsInstance(w0.replay_scope, ReplayScope)
        self.assertEqual(w0.replay_scope, w1.replay_scope)
        self.assertEqual(w1.replay_scope, w2.replay_scope)
        manual_scope = ReplayKey(
            experiment_id=self.run_request.experiment_id,
            book_id=self.run_request.book_id,
            replay_id="morning",
        ).scope
        self.assertNotEqual(w0.replay_scope, manual_scope)
        self.assertNotEqual(w0.replay_scope.scope_id, manual_scope.scope_id)

    def test_window_ordering_admits_sequentially_and_retries_identically(self):
        w0, w1, w2 = self.windows
        run_id = self.run_request.run_id

        self.assertEqual(check_connected_window((), w0), "admit")
        self.assertEqual(validate_connected_sequence({}, w0), "admit")
        for skipped in (w1, w2):
            with self.subTest(start_window=skipped.window):
                with self.assertRaises(IdempotencyConflictError):
                    check_connected_window((), skipped)
                with self.assertRaises(IdempotencyConflictError):
                    validate_connected_sequence({}, skipped)

        incomplete_0 = (ConnectedWindowRecord(w0, completed=False),)
        self.assertEqual(check_connected_window(incomplete_0, w0), "retry")
        self.assertEqual(validate_connected_sequence({run_id: incomplete_0}, w0), "retry")
        for premature in (w1, w2):
            with self.subTest(premature_window=premature.window):
                with self.assertRaises(IdempotencyConflictError):
                    check_connected_window(incomplete_0, premature)
                with self.assertRaises(IdempotencyConflictError):
                    validate_connected_sequence({run_id: incomplete_0}, premature)

        completed_0 = (ConnectedWindowRecord(w0, completed=True),)
        self.assertEqual(check_connected_window(completed_0, w0), "retry")
        self.assertEqual(validate_connected_sequence({run_id: completed_0}, w0), "retry")
        with self.assertRaises(IdempotencyConflictError):
            check_connected_window(completed_0, w2)
        with self.assertRaises(IdempotencyConflictError):
            validate_connected_sequence({run_id: completed_0}, w2)
        self.assertEqual(check_connected_window(completed_0, w1), "admit")
        self.assertEqual(validate_connected_sequence({run_id: completed_0}, w1), "admit")

        incomplete_1 = (*completed_0, ConnectedWindowRecord(w1, completed=False))
        self.assertEqual(check_connected_window(incomplete_1, w1), "retry")
        with self.assertRaises(IdempotencyConflictError):
            check_connected_window(incomplete_1, w2)

        completed_1 = (*completed_0, ConnectedWindowRecord(w1, completed=True))
        self.assertEqual(check_connected_window(completed_1, w1), "retry")
        self.assertEqual(check_connected_window(completed_1, w2), "admit")
        self.assertEqual(validate_connected_sequence({run_id: completed_1}, w2), "admit")

        completed_2 = (*completed_1, ConnectedWindowRecord(w2, completed=True))
        self.assertEqual(check_connected_window(completed_2, w2), "retry")
        self.assertEqual(validate_connected_sequence({run_id: completed_2}, w2), "retry")

    def test_conflicting_scenario_versions_raise_idempotency_conflict(self):
        w0 = self.windows[0]
        run_id = self.run_request.run_id
        decline_w0 = EventResearchRequest(
            version="r2p.v1",
            request=self.run_request,
            event_scenario_id=OIL_DECLINE_SCENARIO_ID,
            window=0,
        )
        decline_w1 = EventResearchRequest(
            version="r2p.v1",
            request=self.run_request,
            event_scenario_id=OIL_DECLINE_SCENARIO_ID,
            window=1,
        )
        self.assertNotEqual(decline_w0.link_digest(), w0.link_digest())

        for completed in (False, True):
            prior = (ConnectedWindowRecord(w0, completed=completed),)
            with self.subTest(completed=completed):
                with self.assertRaises(IdempotencyConflictError):
                    check_connected_window(prior, decline_w0)
                with self.assertRaises(IdempotencyConflictError):
                    validate_connected_sequence({run_id: prior}, decline_w0)

        done_0 = (ConnectedWindowRecord(w0, completed=True),)
        with self.assertRaises(IdempotencyConflictError):
            check_connected_window(done_0, decline_w1)
        with self.assertRaises(IdempotencyConflictError):
            validate_connected_sequence({run_id: done_0}, decline_w1)
        with self.assertRaises(IdempotencyConflictError):
            check_connected_window((), decline_w0, bound_link_digest=w0.link_digest())

    def test_reusing_run_id_across_book_experiment_market_or_policy_conflicts(self):
        w0 = self.windows[0]
        run_id = self.run_request.run_id
        prior = (ConnectedWindowRecord(w0, completed=True),)
        for label, updates in (
            ("book", {"book_id": "other"}),
            ("experiment", {"experiment_id": "other"}),
            ("market", {"market": "NSE"}),
            ("policy", {"policy_version": "multi_position_v1"}),
        ):
            changed_run = self.run_request.model_copy(update=updates)
            for window in (0, 1):
                candidate = EventResearchRequest(
                    version="r2p.v1",
                    request=changed_run,
                    event_scenario_id=OIL_SCENARIO_ID,
                    window=window,
                )
                with self.subTest(change=label, window=window):
                    with self.assertRaises(IdempotencyConflictError):
                        check_connected_window(prior, candidate)
                    with self.assertRaises(IdempotencyConflictError):
                        validate_connected_sequence({run_id: prior}, candidate)

    def test_rejects_historical_inputs_and_caller_supplied_conclusions(self):
        base = self.windows[0].model_dump(mode="json")
        invalid_payloads = (
            ("historical_batch", {**base, "request": {**base["request"], "batch_id": "historical-upstox-17"}}),
            ("unknown_scenario", {**base, "event_scenario_id": "unknown-oil.v1"}),
            ("session_mismatch", {**base, "request": {**base["request"], "session": "2026-12-18"}}),
            ("negative_window", {**base, "window": -1}),
            ("window_out_of_range", {**base, "window": 3}),
            ("top_data_class", {**base, "data_class": "historical"}),
            ("nested_data_class", {**base, "request": {**base["request"], "data_class": "historical"}}),
            ("top_authorization_id", {**base, "authorization_id": "auth-1"}),
            ("nested_authorization_id", {**base, "request": {**base["request"], "authorization_id": "auth-1"}}),
        )
        for label, payload in invalid_payloads:
            with self.subTest(case=label), self.assertRaises(PydanticValidationError):
                EventResearchRequest.model_validate(payload)

        forbidden_fields = {
            "shock": {"direction": "up", "magnitude_pct": 7.5},
            "change_pct": "7.5",
            "advisory": "reduce airline exposure",
            "assessment": {"status": "complete"},
            "findings": [{"role": "critic"}],
            "selected": "B",
            "action": "BUY",
            "approved": True,
            "fills": [{"price": "500"}],
            "cash": "100000",
            "prices": {"B": "500"},
            "api_key": "secret-token",
        }
        for field, value in forbidden_fields.items():
            with self.subTest(field=field, location="top"), self.assertRaises(PydanticValidationError):
                EventResearchRequest.model_validate({**base, field: value})
            with self.subTest(field=field, location="request"), self.assertRaises(PydanticValidationError):
                EventResearchRequest.model_validate({**base, "request": {**base["request"], field: value}})


class ConnectedPersistenceTests(JournalDatabase):
    def _make_windows(
        self,
        run_id: str,
        *,
        experiment_id: str = "demo",
        book_id: str = "paper",
        policy_version: str = "fictional-long-only-v1",
        scenario_id: str = OIL_SCENARIO_ID,
    ) -> tuple[EventResearchRequest, EventResearchRequest, EventResearchRequest]:
        run_req = ResearchRunRequest(
            version="r2p.v1",
            run_id=run_id,
            experiment_id=experiment_id,
            book_id=book_id,
            market="BOTH",
            session="2026-12-17",
            horizon="next_session",
            batch_id="candidate-market-17",
            policy_version=policy_version,
        )
        return tuple(
            EventResearchRequest(
                version="r2p.v1",
                request=run_req,
                event_scenario_id=scenario_id,
                window=index,
            )
            for index in range(3)
        )

    def _prepare_window_zero_artifacts(self, w0: EventResearchRequest):
        for event in (OIL_REFERENCE, OIL_RELEASES[0]):
            append_event(self.conn, w0.replay_scope, event)
        journal_window = read_window(self.conn, w0.replay_scope, w0.cutoff)
        comparison = derive_oil_shock(journal_window, w0.event_scenario_id)
        queue = EventQueue(self.dsn, w0.replay_scope)
        job = queue.submit(OIL_RELEASES[0], WorkSpec(cutoff=w0.cutoff, kind="impact", rule_version="v1"))
        queue.finish(queue.claim(), "oil +7.5%")

        port = FictionalMarket(w0.request.session)
        snap = read_snapshot(w0.request, port, at=w0.request.cutoff)
        frozen_run = freeze_research(w0.request, snap, self.dsn).run
        self.conn.execute(
            """
            INSERT INTO research_v1.frozen_runs
                (experiment_id, book_id, run_id, screen_id, snapshot_hash, input_hash, frozen)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT DO NOTHING
            """,
            (
                frozen_run.request.experiment_id,
                frozen_run.request.book_id,
                frozen_run.request.run_id,
                frozen_run.screen_id,
                frozen_run.snapshot_hash,
                frozen_run.digest(),
                Jsonb(frozen_run.model_dump(mode="json")),
            ),
        )
        relationships = RelationshipPack.model_validate_json(
            (FIXTURES / "exposure-relationships-v1.json").read_bytes()
        )
        fundamentals = FundamentalMacroPack.model_validate_json(
            (FIXTURES / "fundamentals-macro-v1.json").read_bytes()
        )
        exposure_report = explain_event_exposure(
            snap,
            relationships=relationships,
            shock=comparison.shock,
            fundamentals_pack=fundamentals,
        )
        assessment = build_advisory_assessment(frozen_run, exposure_report=exposure_report)
        return (
            OIL_RELEASES[0].event_id(w0.replay_scope),
            job.work_id,
            journal_window.snapshot_id,
            frozen_run,
            exposure_report,
            assessment,
        )

    def test_register_connected_run_admits_window_zero_retries_cleanly_and_rejects_conflicts(self):
        w0, w1, _ = self._make_windows("oil-conn-17")
        self.assertEqual(
            read_connected_receipts(self.dsn, experiment_id="demo", book_id="paper", run_id="oil-conn-17"),
            (None, ()),
        )

        link, reserved, status = register_connected_run(self.dsn, w0)
        self.assertEqual(status, "admitted")
        self.assertEqual(link, ConnectedRunLink.from_request(w0))
        self.assertEqual(reserved, ConnectedStageReceipt.build(w0, stage="reserved", generation=0))

        self.assertEqual(
            self.conn.execute(
                "SELECT experiment_id, book_id, run_id, policy_version, request_hash "
                "FROM research_v1.runs WHERE run_id = %s",
                ("oil-conn-17",),
            ).fetchall(),
            [("demo", "paper", "oil-conn-17", "fictional-long-only-v1", w0.request.digest())],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT generation, state FROM research_v1.run_controls "
                "WHERE experiment_id = 'demo' AND book_id = 'paper' AND run_id = 'oil-conn-17'"
            ).fetchall(),
            [(0, "running")],
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_run_links WHERE run_id = 'oil-conn-17'"
            ).fetchone(),
            (1,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_stage_receipts WHERE run_id = 'oil-conn-17'"
            ).fetchone(),
            (1,),
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))

        self.assertEqual(register_connected_run(self.dsn, w0), (link, reserved, "retry"))
        with self.conn.transaction():
            self.assertEqual(register_connected_run_in(self.conn, w0), (link, reserved, "retry"))
        for table in ("runs", "run_controls", "connected_run_links", "connected_stage_receipts"):
            self.assertEqual(
                self.conn.execute(f"SELECT count(*) FROM research_v1.{table} WHERE run_id = 'oil-conn-17'").fetchone(),
                (1,),
            )

        for label, candidate in (
            (
                "scenario",
                EventResearchRequest(
                    version="r2p.v1",
                    request=w0.request,
                    event_scenario_id=OIL_DECLINE_SCENARIO_ID,
                    window=0,
                ),
            ),
            (
                "book",
                EventResearchRequest(
                    version="r2p.v1",
                    request=w0.request.model_copy(update={"book_id": "other-book"}),
                    event_scenario_id=OIL_SCENARIO_ID,
                    window=0,
                ),
            ),
            (
                "experiment",
                EventResearchRequest(
                    version="r2p.v1",
                    request=w0.request.model_copy(update={"experiment_id": "other-exp"}),
                    event_scenario_id=OIL_SCENARIO_ID,
                    window=0,
                ),
            ),
            (
                "policy",
                EventResearchRequest(
                    version="r2p.v1",
                    request=w0.request.model_copy(update={"policy_version": "multi_position_v1"}),
                    event_scenario_id=OIL_SCENARIO_ID,
                    window=0,
                ),
            ),
        ):
            with self.subTest(conflict=label), self.assertRaises(IdempotencyConflictError):
                register_connected_run(self.dsn, candidate)

        _, skip_w1, _ = self._make_windows("oil-skip-17")
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, skip_w1)
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, w1)

    def test_ordinary_reserved_run_cannot_be_hijacked_as_connected(self):
        ordinary_req = ResearchRunRequest(
            version="r2p.v1",
            run_id="ordinary-run-17",
            experiment_id="demo",
            book_id="paper",
            market="BOTH",
            session="2026-12-17",
            horizon="next_session",
            batch_id="candidate-market-17",
            policy_version="fictional-long-only-v1",
        )
        self.assertTrue(ResearchLog(self.dsn, ordinary_req).reserve(port=FictionalMarket(ordinary_req.session)))

        hijack_req = EventResearchRequest(
            version="r2p.v1",
            request=ordinary_req,
            event_scenario_id=OIL_SCENARIO_ID,
            window=0,
        )
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, hijack_req)
        with self.assertRaises(IdempotencyConflictError), self.conn.transaction():
            register_connected_run_in(self.conn, hijack_req)

        self.assertEqual(
            read_connected_receipts(self.dsn, experiment_id="demo", book_id="paper", run_id="ordinary-run-17"),
            (None, ()),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_run_links WHERE run_id = 'ordinary-run-17'"
            ).fetchone(),
            (0,),
        )

    def test_stage_receipts_idempotency_conflicts_blocked_and_published_window_progression(self):
        # 1. Blocked window-0 path: idempotent stage receipts, conflict rejection, and blocked window-1 admission.
        b_w0, b_w1, _ = self._make_windows("oil-blocked-17")
        b_link, b_reserved, b_status = register_connected_run(self.dsn, b_w0)
        self.assertEqual(b_status, "admitted")
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, b_w1)

        b_event_id, b_work_id, b_journal_snap, b_frozen_run, _, _ = self._prepare_window_zero_artifacts(b_w0)

        b_journal = ConnectedStageReceipt.build(
            b_w0,
            stage="journal_published",
            generation=0,
            event_id=b_event_id,
            event_revision=1,
            work_id=b_work_id,
            journal_snapshot_id=b_journal_snap,
        )
        self.assertEqual(append_stage_receipt(self.dsn, b_journal), (b_journal, "inserted"))
        self.assertEqual(append_stage_receipt(self.dsn, b_journal), (b_journal, "duplicate"))
        with self.assertRaises(IdempotencyConflictError):
            append_stage_receipt(
                self.dsn,
                ConnectedStageReceipt.build(
                    b_w0,
                    stage="journal_published",
                    generation=0,
                    event_id=b_event_id,
                    event_revision=1,
                    work_id=b_work_id,
                    journal_snapshot_id="b" * 64,
                ),
            )
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, b_w1)

        b_frozen = ConnectedStageReceipt.build(
            b_w0,
            stage="plan_frozen",
            generation=0,
            event_id=b_event_id,
            event_revision=1,
            work_id=b_work_id,
            journal_snapshot_id=b_journal_snap,
            snapshot_hash=b_frozen_run.snapshot_hash,
        )
        self.assertEqual(append_stage_receipt(self.dsn, b_frozen), (b_frozen, "inserted"))
        with self.conn.transaction():
            self.assertEqual(append_stage_receipt_in(self.conn, b_frozen), (b_frozen, "duplicate"))
        with self.assertRaises(IdempotencyConflictError):
            append_stage_receipt(
                self.dsn,
                ConnectedStageReceipt.build(
                    b_w0,
                    stage="plan_frozen",
                    generation=0,
                    event_id=b_event_id,
                    event_revision=1,
                    work_id=b_work_id,
                    journal_snapshot_id=b_journal_snap,
                    snapshot_hash="c" * 64,
                ),
            )
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, b_w1)

        b_blocked = ConnectedStageReceipt.build(
            b_w0,
            stage="blocked",
            generation=0,
            event_id=b_event_id,
            event_revision=1,
            work_id=b_work_id,
            journal_snapshot_id=b_journal_snap,
            snapshot_hash=b_frozen_run.snapshot_hash,
            blocked_reason="critic_unresolved_objection",
        )
        self.assertEqual(append_stage_receipt(self.dsn, b_blocked), (b_blocked, "inserted"))
        self.assertEqual(append_stage_receipt(self.dsn, b_blocked), (b_blocked, "duplicate"))
        with self.assertRaises(IdempotencyConflictError):
            append_stage_receipt(
                self.dsn,
                ConnectedStageReceipt.build(
                    b_w0,
                    stage="blocked",
                    generation=0,
                    event_id=b_event_id,
                    event_revision=1,
                    work_id=b_work_id,
                    journal_snapshot_id=b_journal_snap,
                    snapshot_hash=b_frozen_run.snapshot_hash,
                    blocked_reason="disputed_oil_release",
                ),
            )
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, b_w1)
        self.assertEqual(
            read_connected_receipts(self.dsn, experiment_id="demo", book_id="paper", run_id="oil-blocked-17"),
            (b_link, (b_reserved, b_journal, b_frozen, b_blocked)),
        )

        # 2. Published window-0 path: admits window 1 once 'published' references a real AdvisoryAssessment.
        p_w0, p_w1, p_w2 = self._make_windows("oil-published-17")
        p_link, p_reserved, p_status = register_connected_run(self.dsn, p_w0)
        self.assertEqual(p_status, "admitted")

        (
            p_event_id,
            p_work_id,
            p_journal_snap,
            p_frozen_run,
            p_exposure_report,
            p_assessment,
        ) = self._prepare_window_zero_artifacts(p_w0)

        p_journal = ConnectedStageReceipt.build(
            p_w0,
            stage="journal_published",
            generation=0,
            event_id=p_event_id,
            event_revision=1,
            work_id=p_work_id,
            journal_snapshot_id=p_journal_snap,
        )
        p_frozen = ConnectedStageReceipt.build(
            p_w0,
            stage="plan_frozen",
            generation=0,
            event_id=p_event_id,
            event_revision=1,
            work_id=p_work_id,
            journal_snapshot_id=p_journal_snap,
            snapshot_hash=p_frozen_run.snapshot_hash,
        )
        self.assertEqual(append_stage_receipt(self.dsn, p_journal), (p_journal, "inserted"))
        self.assertEqual(append_stage_receipt(self.dsn, p_frozen), (p_frozen, "inserted"))
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, p_w1)

        saved_adv, adv_status = append_advisory_assessment(self.dsn, p_assessment)
        self.assertEqual(adv_status, "inserted")
        p_published = ConnectedStageReceipt.build(
            p_w0,
            stage="published",
            generation=0,
            event_id=p_event_id,
            event_revision=1,
            work_id=p_work_id,
            journal_snapshot_id=p_journal_snap,
            snapshot_hash=p_frozen_run.snapshot_hash,
            assessment_id=saved_adv.assessment_id,
        )
        self.assertEqual(append_stage_receipt(self.dsn, p_published), (p_published, "inserted"))
        self.assertEqual(append_stage_receipt(self.dsn, p_published), (p_published, "duplicate"))

        alt_adv, _ = append_advisory_assessment(
            self.dsn,
            build_advisory_assessment(
                p_frozen_run,
                exposure_report=p_exposure_report,
                config_version="shadow-advisory.v2",
            ),
        )
        with self.assertRaises(IdempotencyConflictError):
            append_stage_receipt(
                self.dsn,
                ConnectedStageReceipt.build(
                    p_w0,
                    stage="published",
                    generation=0,
                    event_id=p_event_id,
                    event_revision=1,
                    work_id=p_work_id,
                    journal_snapshot_id=p_journal_snap,
                    snapshot_hash=p_frozen_run.snapshot_hash,
                    assessment_id=alt_adv.assessment_id,
                ),
            )

        w1_link, w1_reserved, w1_status = register_connected_run(self.dsn, p_w1)
        self.assertEqual(w1_status, "admitted")
        self.assertEqual(w1_link, p_link)
        self.assertEqual(w1_reserved, ConnectedStageReceipt.build(p_w1, stage="reserved", generation=0))
        self.assertEqual(register_connected_run(self.dsn, p_w1), (p_link, w1_reserved, "retry"))
        with self.assertRaises(IdempotencyConflictError):
            register_connected_run(self.dsn, p_w2)

        expected_ordered = (p_reserved, p_journal, p_frozen, p_published, w1_reserved)
        self.assertEqual(
            read_connected_receipts(self.dsn, experiment_id="demo", book_id="paper", run_id="oil-published-17"),
            (p_link, expected_ordered),
        )
        self.assertEqual(
            read_connected_receipts_in(self.conn, experiment_id="demo", book_id="paper", run_id="oil-published-17"),
            (p_link, expected_ordered),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_run_links WHERE run_id = 'oil-published-17'"
            ).fetchone(),
            (1,),
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))


class _ConnectedRoleDatabase(JournalDatabase):
    def setUp(self):
        super().setUp()
        with psycopg.connect("host=/run/r2p-test connect_timeout=3 dbname=postgres", autocommit=True) as owner:
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                owner.execute(
                    sql.SQL(
                        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) "
                        "THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$"
                    ).format(sql.Literal(role), sql.Identifier(role))
                )
        db_name, db_owner = self.conn.execute("SELECT current_database(), current_user").fetchone()
        access_sql = (
            (FIXTURES.parents[1] / "scripts" / "supervised-access.sql")
            .read_text()
            .replace("\\set ON_ERROR_STOP on\n", "")
            .replace(
                "current_setting('cluster_name') <> 'r2p-supervised-test'",
                "current_setting('cluster_name') <> 'r2p-migration-test'",
            )
            .replace("current_database() <> 'postgres'", f"current_database() <> '{db_name}'")
            .replace("current_user <> 'postgres'", f"current_user <> '{db_owner}'")
            .replace("ON DATABASE postgres", f"ON DATABASE {db_name}")
            .replace("IN DATABASE postgres", f"IN DATABASE {db_name}")
        )
        self.conn.execute(access_sql)
        self.checkpoint_dsn = f"{self.dsn} options='-c role=r2p_checkpoint'"
        self.ingest_dsn = f"{self.dsn} options='-c role=r2p_ingest'"
        self.reader_dsn = f"{self.dsn} options='-c role=r2p_reader'"

    def _make_request(
        self,
        run_id: str,
        *,
        window: int = 0,
        scenario_id: str = OIL_SCENARIO_ID,
        experiment_id: str = "demo",
        book_id: str = "paper",
    ) -> EventResearchRequest:
        return EventResearchRequest(
            version="r2p.v1",
            request=ResearchRunRequest(
                version="r2p.v1",
                run_id=run_id,
                experiment_id=experiment_id,
                book_id=book_id,
                market="BOTH",
                session="2026-12-17",
                horizon="next_session",
                batch_id="candidate-market-17",
                policy_version="fictional-long-only-v1",
            ),
            event_scenario_id=scenario_id,
            window=window,
        )

    def _run_window(
        self,
        req: EventResearchRequest,
        *,
        expected_generation: int | None = None,
        before_stage_commit=None,
        on_analyze=None,
    ) -> ConnectedJournalStageResult:
        return run_connected_journal_window(
            req,
            checkpoint_dsn=self.checkpoint_dsn,
            ingest_dsn=self.ingest_dsn,
            reader_dsn=self.reader_dsn,
            expected_generation=expected_generation,
            before_stage_commit=before_stage_commit,
            on_analyze=on_analyze,
        )

    def _run_supervision(
        self,
        req: EventResearchRequest,
        **kwargs: object,
    ) -> ConnectedSupervisionResult:
        return run_connected_supervision(
            req,
            checkpoint_dsn=self.checkpoint_dsn,
            ingest_dsn=self.ingest_dsn,
            reader_dsn=self.reader_dsn,
            **kwargs,
        )

    def _run_window_zero(
        self,
        req: EventResearchRequest,
        **kwargs: object,
    ) -> ConnectedWindowOutcome:
        return run_connected_window_zero(
            req,
            checkpoint_dsn=self.checkpoint_dsn,
            ingest_dsn=self.ingest_dsn,
            reader_dsn=self.reader_dsn,
            **kwargs,
        )


class ConnectedQueueIntegrationTests(_ConnectedRoleDatabase):
    def test_separate_scope_duplicate_admission_and_legacy_replay_regression(self):
        for role_name, role_dsn in (
            ("r2p_checkpoint", self.checkpoint_dsn),
            ("r2p_ingest", self.ingest_dsn),
            ("r2p_reader", self.reader_dsn),
        ):
            with transaction(role_dsn, read_only=(role_name == "r2p_reader")) as peer:
                self.assertEqual(peer.execute("SELECT current_user").fetchone(), (role_name,))

        req = self._make_request("oil-conn-21", window=0)
        self.assertEqual(req.cutoff, at("09:00"))
        analyze_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def count_analyze(*args: object, **kwargs: object) -> None:
            analyze_calls.append((args, kwargs))

        first = self._run_window(req, on_analyze=count_analyze)
        self.assertIsInstance(first, ConnectedJournalStageResult)
        self.assertEqual(first.status, "published")
        self.assertEqual(first.link, ConnectedRunLink.from_request(req))
        self.assertEqual(first.receipt.stage, "journal_published")
        self.assertEqual(first.receipt.window, 0)
        self.assertEqual(first.receipt.event_id, OIL_RELEASES[0].event_id(req.replay_scope))
        self.assertEqual(first.receipt.event_revision, 1)
        self.assertIsInstance(first.comparison, OilComparison)
        self.assertEqual(first.comparison.change_pct, Decimal("7.5"))
        self.assertEqual(first.comparison.reference, OIL_REFERENCE)
        self.assertEqual(first.comparison.observation, OIL_RELEASES[0])
        self.assertIsInstance(first.queue_report, ConnectedQueueReport)
        self.assertEqual(first.queue_report.direction, "up")
        self.assertEqual(first.queue_report.revision, 1)
        self.assertEqual(len(analyze_calls), 1)

        morning_window = read_window(self.conn, req.replay_scope, at("09:00"))
        later_window = read_window(self.conn, req.replay_scope, at("09:01"))
        self.assertEqual(morning_window.history, (OIL_REFERENCE, OIL_RELEASES[0]))
        self.assertNotIn(OIL_RELEASES[1], morning_window.history)
        self.assertEqual(first.receipt.journal_snapshot_id, morning_window.snapshot_id)
        self.assertIn(OIL_RELEASES[1], later_window.history)
        self.assertEqual(
            self.conn.execute(
                "SELECT event_id, revision FROM research_v1.market_events "
                "WHERE replay_id = %s AND event_id = %s",
                (req.replay_scope.replay_id, OIL_RELEASES[1].event_id(req.replay_scope)),
            ).fetchall(),
            [(OIL_RELEASES[1].event_id(req.replay_scope), 2)],
        )

        second = self._run_window(req, on_analyze=count_analyze)
        self.assertEqual(second.status, "reused")
        self.assertEqual(second.link, first.link)
        self.assertEqual(second.receipt, first.receipt)
        self.assertEqual(second.comparison, first.comparison)
        self.assertEqual(second.queue_report, first.queue_report)
        self.assertEqual(len(analyze_calls), 1)

        reused_direct = asyncio.run(
            process_connected_journal_window(
                req,
                checkpoint_dsn=self.checkpoint_dsn,
                ingest_dsn=self.ingest_dsn,
                reader_dsn=self.reader_dsn,
                on_analyze=count_analyze,
            )
        )
        self.assertEqual(reused_direct.status, "reused")
        self.assertEqual(reused_direct.receipt, first.receipt)
        self.assertEqual(len(analyze_calls), 1)

        self.assertEqual(
            self.conn.execute(
                "SELECT work_id, state, attempts, rule_version "
                "FROM research_v1.event_work WHERE scope_id = %s",
                (req.replay_scope.scope_id,),
            ).fetchall(),
            [(first.receipt.work_id, "published", 1, CONNECTED_WORK_RULE_VERSION)],
        )
        saved_link, saved_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id="oil-conn-21",
        )
        self.assertEqual(saved_link, first.link)
        self.assertEqual([item.stage for item in saved_receipts], ["reserved", "journal_published"])
        self.assertEqual(saved_receipts[-1], first.receipt)

        legacy_key = ReplayKey(experiment_id="demo", book_id="paper", replay_id="morning")
        self.assertNotEqual(legacy_key.scope, req.replay_scope)
        self.assertNotEqual(legacy_key.scope.scope_id, req.replay_scope.scope_id)
        for s in (0, 1, 2):
            legacy_result = step_replay(
                self.ingest_dsn,
                ReplayStep(
                    experiment_id="demo",
                    book_id="paper",
                    replay_id="morning",
                    action="step",
                    generation=0,
                    step=s,
                ),
            )
        self.assertEqual(replay_status(self.reader_dsn, legacy_key), legacy_result)
        self.assertIsNone(legacy_result["next_step"])
        self.assertEqual(len(legacy_result["history"]), 3)
        self.assertEqual([row["kind"] for row in legacy_result["history"]], ["plan", "advisory", "advisory"])

        legacy_morning_window = read_window(self.conn, legacy_key.scope, at("09:00"))
        day = market_day("2026-12-17")
        expected_morning_decision = finalize_market(
            screen_market(
                replace(day, facts=day.facts + legacy_morning_window.evidence.publications),
                batch_digest=legacy_morning_window.snapshot_id,
            )
        )
        self.assertEqual(
            [row["decision_id"] for row in legacy_result["history"]],
            [expected_morning_decision.decision_id] * 3,
        )
        self.assertEqual(
            legacy_result["history"][0]["updates"][0]["report"],
            "OIL: 100 index points, revision 1.",
        )
        self.assertIn("82.40 INR/USD", legacy_result["history"][1]["updates"][1]["report"])
        self.assertIn("103 index points", legacy_result["history"][2]["updates"][0]["report"])
        self.assertIn("82.60 INR/USD", legacy_result["history"][2]["updates"][1]["report"])
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.replay_steps").fetchone(),
            (3,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.replay_steps WHERE scope_id = %s",
                (req.replay_scope.scope_id,),
            ).fetchone(),
            (0,),
        )
        self.assertEqual(
            read_window(self.conn, req.replay_scope, at("09:00")).snapshot_id,
            morning_window.snapshot_id,
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))

    def test_recovery_after_queue_publication_commits_receipt_without_repeating_work(self):
        req = self._make_request("oil-recover-21", window=0)
        analyze_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def count_analyze(*args: object, **kwargs: object) -> None:
            analyze_calls.append((args, kwargs))

        def crash_before_stage_commit(*args: object, **kwargs: object) -> None:
            raise RuntimeError("simulated crash after queue publish")

        with self.assertRaisesRegex(RuntimeError, "simulated crash after queue publish"):
            self._run_window(
                req,
                before_stage_commit=crash_before_stage_commit,
                on_analyze=count_analyze,
            )

        self.assertEqual(len(analyze_calls), 1)
        work_rows = self.conn.execute(
            "SELECT work_id, state, attempts, report FROM research_v1.event_work WHERE scope_id = %s",
            (req.replay_scope.scope_id,),
        ).fetchall()
        self.assertEqual(len(work_rows), 1)
        work_id, work_state, work_attempts, work_report = work_rows[0]
        self.assertEqual((work_state, work_attempts), ("published", 1))
        self.assertIsNotNone(work_report)

        _, before_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id="oil-recover-21",
        )
        self.assertEqual([item.stage for item in before_receipts], ["reserved"])

        recovered = self._run_window(req, on_analyze=count_analyze)
        self.assertEqual(recovered.status, "published")
        self.assertEqual(len(analyze_calls), 1)
        self.assertEqual(recovered.receipt.stage, "journal_published")
        self.assertEqual(recovered.receipt.work_id, work_id)
        expected_snapshot_id = read_window(self.conn, req.replay_scope, req.cutoff).snapshot_id
        self.assertEqual(recovered.receipt.journal_snapshot_id, expected_snapshot_id)
        self.assertEqual(recovered.comparison.change_pct, Decimal("7.5"))
        self.assertEqual(recovered.queue_report.direction, "up")
        self.assertEqual(recovered.queue_report.revision, 1)

        self.assertEqual(
            self.conn.execute(
                "SELECT work_id, state, attempts, report FROM research_v1.event_work WHERE scope_id = %s",
                (req.replay_scope.scope_id,),
            ).fetchall(),
            [(work_id, "published", 1, work_report)],
        )
        _, after_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id="oil-recover-21",
        )
        self.assertEqual([item.stage for item in after_receipts], ["reserved", "journal_published"])
        self.assertEqual(after_receipts[-1], recovered.receipt)

    def test_explicit_queue_overload_is_retryable_without_blocking_or_partial_work(self):
        self.assertEqual(CAPACITY - 1, 20)
        other_scope = ReplayScope(
            experiment_id="other-exp",
            book_id="other-book",
            replay_id="overload-pressure",
            calendar_version="dec-v1",
        )
        other_queue = EventQueue(self.ingest_dsn, other_scope)
        for idx in range(CAPACITY - 1):
            queued = other_queue.submit(
                OIL_REFERENCE,
                WorkSpec(cutoff=at("09:00"), kind="impact", rule_version=f"pressure-v{idx}"),
            )
            self.assertEqual(queued.state, "ready")
        self.assertEqual(other_queue.backlog(), 20)

        req = self._make_request("oil-overload-21", window=0)
        analyze_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def count_analyze(*args: object, **kwargs: object) -> None:
            analyze_calls.append((args, kwargs))

        with self.assertRaises(QueueFull) as busy_ctx:
            self._run_window(req, on_analyze=count_analyze)
        self.assertIsInstance(busy_ctx.exception, ResearchBusy)
        self.assertEqual(busy_ctx.exception.backlog, 20)
        self.assertEqual(len(analyze_calls), 0)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.event_work WHERE scope_id = %s",
                (req.replay_scope.scope_id,),
            ).fetchone(),
            (0,),
        )
        _, overload_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id="oil-overload-21",
        )
        self.assertEqual([item.stage for item in overload_receipts], ["reserved"])

        drained = other_queue.finish(other_queue.claim(), "drained")
        self.assertEqual(drained.state, "published")
        self.assertEqual(other_queue.backlog(), 19)

        succeeded = self._run_window(req, on_analyze=count_analyze)
        self.assertEqual(succeeded.status, "published")
        self.assertEqual(succeeded.receipt.stage, "journal_published")
        self.assertEqual(succeeded.comparison.change_pct, Decimal("7.5"))
        self.assertEqual(succeeded.queue_report.direction, "up")
        self.assertEqual(succeeded.queue_report.revision, 1)
        self.assertEqual(len(analyze_calls), 1)
        _, final_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id="oil-overload-21",
        )
        self.assertEqual([item.stage for item in final_receipts], ["reserved", "journal_published"])

    def test_disputed_journal_evidence_blocks_cleanly_and_repeats_idempotently(self):
        req = self._make_request("oil-disputed-21", window=0)
        disputed = with_data(OIL_RELEASES[0], value=Decimal("109"))
        with transaction(self.ingest_dsn) as ingest_conn:
            self.assertEqual(append_event(ingest_conn, req.replay_scope, OIL_RELEASES[0]).status, "inserted")
            self.assertEqual(append_event(ingest_conn, req.replay_scope, disputed).status, "conflict")

        analyze_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []

        def count_analyze(*args: object, **kwargs: object) -> None:
            analyze_calls.append((args, kwargs))

        first = self._run_window(req, on_analyze=count_analyze)
        self.assertEqual(first.status, "blocked")
        self.assertEqual(first.link, ConnectedRunLink.from_request(req))
        self.assertEqual(first.receipt.stage, "blocked")
        self.assertIsNotNone(first.receipt.blocked_reason)
        self.assertIsNone(first.comparison)
        self.assertIsNone(first.queue_report)
        self.assertEqual(len(analyze_calls), 0)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.event_work WHERE scope_id = %s",
                (req.replay_scope.scope_id,),
            ).fetchone(),
            (0,),
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))

        books_before_repeat = self.conn.execute(
            "SELECT experiment_id, book_id, policy_version, book_mode FROM research_v1.books"
        ).fetchall()
        second = self._run_window(req, on_analyze=count_analyze)
        self.assertEqual(second.status, "blocked")
        self.assertEqual(second.receipt, first.receipt)
        self.assertEqual(second.receipt.stage, "blocked")
        self.assertIsNone(second.comparison)
        self.assertIsNone(second.queue_report)
        self.assertEqual(len(analyze_calls), 0)

        _, blocked_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id="oil-disputed-21",
        )
        self.assertEqual([item.stage for item in blocked_receipts], ["reserved", "blocked"])
        self.assertEqual(blocked_receipts[-1], first.receipt)
        self.assertEqual(
            self.conn.execute(
                "SELECT experiment_id, book_id, policy_version, book_mode FROM research_v1.books"
            ).fetchall(),
            books_before_repeat,
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.positions").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))


class ConnectedSelectiveSupervisionTests(_ConnectedRoleDatabase):
    def _twenty_five_company_port(self) -> tuple[MarketSnapshotPort, tuple[HeldPosition, ...]]:
        base_port = FictionalMarket("2026-12-17")
        batch = base_port.read("2026-12-17")
        obs_time = batch.day.listings[0].observed_at
        filing_time = at("08:30")
        template_moves = tuple(m for m in batch.day.history if m.series == "B")

        extra_listings: list[Listing] = []
        extra_periods: list[ListingPeriod] = []
        extra_facts: list[Fact] = []
        extra_moves = []

        # Base batch already has 3 eligible securities (A, B, C); add S04..S25 for 25 eligible total.
        for idx in range(4, 26):
            code = f"S{idx:02d}"
            sec = Security(code, f"Carrier {code}", "Passenger airlines", 18)
            listing = Listing(sec, "NSE", 110, obs_time)
            extra_listings.append(listing)
            extra_periods.append(ListingPeriod(listing, f"SYM{code}", "EQ", batch.universe.sessions[0]))
            extra_facts.append(
                Fact(
                    sec.issuer,
                    f"F-{code}",
                    1,
                    "filing",
                    f"Operational disclosure for {sec.issuer}.",
                    "NSE",
                    filing_time,
                    filing_time,
                    filing_time,
                )
            )
            extra_moves.extend(replace(m, series=code) for m in template_moves)

        held_sec = Security("H_SUSP", "Suspended Carrier", "Passenger airlines", 20)
        held_listing = Listing(held_sec, "NSE", 90, obs_time, suspended=True)
        held_period = ListingPeriod(held_listing, "HSUSP", "EQ", batch.universe.sessions[0])
        held_filing = Fact(
            held_sec.issuer,
            "F-HSUSP",
            1,
            "filing",
            "Trading suspended pending exchange review.",
            "NSE",
            filing_time,
            filing_time,
            filing_time,
        )
        held_moves = tuple(replace(m, series="H_SUSP") for m in template_moves)

        day = replace(
            batch.day,
            listings=(*batch.day.listings, *extra_listings, held_listing),
            facts=(*batch.day.facts, *extra_facts, held_filing),
            history=(*batch.day.history, *extra_moves, *held_moves),
        )
        universe = replace(
            batch.universe,
            listings=(*batch.universe.listings, *extra_periods, held_period),
        )
        port = Mock(spec=MarketSnapshotPort, source=base_port.source)
        port.read.return_value = replace(batch, day=day, universe=universe)
        holdings = (HeldPosition(code="H_SUSP", venue="NSE", shares=15),)
        return port, holdings

    def test_selective_plan_attached_before_dispatch_with_mandatory_and_supplemental_citations(self):
        cutoff = at("09:00")
        base_rels = RelationshipPack.model_validate_json(
            (FIXTURES / "exposure-relationships-v1.json").read_bytes()
        )
        pre_cutoff = cutoff - timedelta(days=5)
        supplier_a = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-supplier-ga",
            origin_id="supplier-g-to-a",
            revision=1,
            published_at=pre_cutoff,
            received_at=pre_cutoff,
            available_from=pre_cutoff,
            source_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            target_node=NodeRef(kind="company", node_id="A", label="Aster Air"),
            channel="supply_chain",
            direction="negative",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.65"),
            uncertainty="medium",
            evidence_ref="DOC-SUPPLIER-GA",
            rationale="Fuel supply contract indexed to crude oil.",
        )
        exact_cutoff_supplier_b = RelationshipRevision(
            source_id="fixture-filing",
            event_id="rel-supplier-gb-exact",
            origin_id="supplier-g-to-b-exact",
            revision=1,
            published_at=cutoff,
            received_at=cutoff,
            available_from=cutoff,
            source_node=NodeRef(kind="company", node_id="G", label="Gale Energy"),
            target_node=NodeRef(kind="company", node_id="B", label="Baywing"),
            channel="supply_chain",
            direction="negative",
            effective_from=date(2026, 4, 1),
            strength=Decimal("0.55"),
            uncertainty="medium",
            evidence_ref="DOC-SUPPLIER-GB-EXACT",
            rationale="Exact-cutoff contract excluded at 09:00 IST.",
        )
        airline_rels = RelationshipPack(
            relationships=(*base_rels.relationships, supplier_a, exact_cutoff_supplier_b)
        )

        class RecordingReader(MockReader):
            def __init__(self, reader_dsn: str, req: EventResearchRequest) -> None:
                self.reader_dsn = reader_dsn
                self.req = req
                self.recorded: list[tuple[str, str, tuple[Excerpt, ...], str | None]] = []
                self.saw_plan_before_dispatch: bool | None = None

            async def read(self, question: Question, *, objection: str | None):
                if self.saw_plan_before_dispatch is None:
                    loaded = ResearchLog(self.reader_dsn, self.req.request).load()
                    _, stage_rcpts = read_connected_receipts(
                        self.reader_dsn,
                        experiment_id=self.req.request.experiment_id,
                        book_id=self.req.request.book_id,
                        run_id=self.req.request.run_id,
                    )
                    self.saw_plan_before_dispatch = (
                        loaded is not None
                        and loaded.context.selective_plan is not None
                        and loaded.attempts == ()
                        and any(r.stage == "plan_frozen" for r in stage_rcpts)
                    )
                self.recorded.append((question.subject, question.role, question.excerpts, objection))
                return await super().read(question, objection=objection)

        req = self._make_request("oil-selective-22", window=0)
        reader = RecordingReader(self.reader_dsn, req)
        res = self._run_supervision(req, reader=reader, relationships=airline_rels)

        self.assertIsInstance(res, ConnectedSupervisionResult)
        self.assertTrue(res.can_publish_advisory)
        self.assertIsNone(res.blocked_receipt)
        self.assertEqual(res.journal.status, "published")
        self.assertEqual(res.journal.receipt.stage, "journal_published")
        self.assertEqual(res.journal.comparison.change_pct, Decimal("7.5"))
        self.assertIsNotNone(res.plan_receipt)
        self.assertEqual(res.plan_receipt.stage, "plan_frozen")
        self.assertEqual(res.plan_receipt.snapshot_hash, res.snapshot.screen.snapshot_hash)
        self.assertEqual(res.exposure_report.snapshot_hash, res.snapshot.screen.snapshot_hash)
        self.assertTrue(reader.saw_plan_before_dispatch)

        plan = res.step.context.selective_plan
        self.assertIsNotNone(plan)
        shortlisted_codes = {item.subject for item in plan.selected}
        self.assertEqual(shortlisted_codes, {"A", "B", "C"})

        # Every saved ResearchStep checkpoint in PostgreSQL had selective_plan attached before/during dispatch.
        saved_contexts = self.conn.execute(
            "SELECT checkpoint->'context' ? 'selective_plan' FROM research_v1.run_checkpoints "
            "WHERE run_id = %s AND checkpoint ? 'context' ORDER BY sequence_no ASC",
            (req.request.run_id,),
        ).fetchall()
        self.assertTrue(saved_contexts)
        self.assertTrue(all(flag for (flag,) in saved_contexts))

        # All 5 mandatory branches ran for every shortlisted candidate.
        for item in plan.selected:
            self.assertEqual(item.mandatory_roles, BRANCHES)
        for code in shortlisted_codes:
            recorded_roles = {role for subj, role, _, _ in reader.recorded if subj == code}
            attempt_roles = {a.role for a in res.step.attempts if a.subject == code}
            self.assertLessEqual(set(BRANCHES), recorded_roles)
            self.assertLessEqual(set(BRANCHES), attempt_roles)

        # Supplemental roles (including exposure_analysis and supply_chain) ran with frozen SUP-... citations < 09:00 IST.
        supp_recorded = [
            (subj, role, excerpts)
            for subj, role, excerpts, _ in reader.recorded
            if role in SUPPLEMENTAL_BRANCHES
        ]
        supp_roles = {role for _, role, _ in supp_recorded}
        self.assertIn("exposure_analysis", supp_roles)
        self.assertIn("supply_chain", supp_roles)
        self.assertIn("governance_review", supp_roles)
        self.assertIn(("A", "supply_chain"), {(subj, role) for subj, role, _ in supp_recorded})
        self.assertNotIn(("B", "supply_chain"), {(subj, role) for subj, role, _ in supp_recorded})

        for subj, role, excerpts in supp_recorded:
            sup_excerpts = [e for e in excerpts if e.evidence.ref.startswith("SUP-")]
            self.assertTrue(sup_excerpts, f"Expected SUP-... excerpt for {subj}/{role}")
            for ex in sup_excerpts:
                self.assertLess(ex.evidence.published_at, cutoff)
                self.assertLess(ex.evidence.received_at, cutoff)
                self.assertLess(ex.evidence.available_from, cutoff)

        for _, _, excerpts, _ in reader.recorded:
            for ex in excerpts:
                self.assertLess(ex.evidence.published_at, cutoff)
                self.assertLess(ex.evidence.received_at, cutoff)
                self.assertLess(ex.evidence.available_from, cutoff)

        with transaction(self.reader_dsn, read_only=True) as ro_conn:
            persisted_packet_ids = {
                row[0]
                for row in ro_conn.execute(
                    "SELECT packet_id FROM research_v1.research_packets "
                    "WHERE experiment_id = 'demo' AND book_id = 'paper' AND run_id = %s",
                    (req.request.run_id,),
                ).fetchall()
            }
        self.assertEqual(persisted_packet_ids, set(res.step.packet_ids))
        self.assertEqual(len(persisted_packet_ids), len(res.step.attempts))

        _, receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id=req.request.run_id,
        )
        self.assertEqual([r.stage for r in receipts], ["reserved", "journal_published", "plan_frozen"])

        # Default server-owned fixtures (relationships=None) also attach selective_plan and dispatch exposure_analysis.
        default_req = self._make_request("oil-selective-default-22", window=0)
        default_reader = RecordingReader(self.reader_dsn, default_req)
        default_res = self._run_supervision(default_req, reader=default_reader)
        self.assertTrue(default_res.can_publish_advisory)
        self.assertEqual(default_res.plan_receipt.stage, "plan_frozen")
        self.assertIsNotNone(default_res.step.context.selective_plan)
        self.assertIn("exposure_analysis", {role for _, role, _, _ in default_reader.recorded})

        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))

    def test_twenty_name_shortlist_cap_defers_overflow_and_separates_held_risk_review(self):
        port, holdings = self._twenty_five_company_port()
        req = self._make_request("oil-cap20-22", window=0)
        dispatched_subjects: set[str] = set()

        class SubjectTrackingReader(MockReader):
            async def read(self, question: Question, *, objection: str | None):
                dispatched_subjects.add(question.subject)
                return await super().read(question, objection=objection)

        res = self._run_supervision(
            req,
            reader=SubjectTrackingReader(),
            port=port,
            holdings=holdings,
        )

        self.assertTrue(res.can_publish_advisory)
        self.assertIsNone(res.blocked_receipt)
        self.assertEqual(res.plan_receipt.stage, "plan_frozen")
        self.assertEqual(len(res.snapshot.screen.ranked), 25)

        plan = res.step.context.selective_plan
        self.assertIsNotNone(plan)
        self.assertEqual(len(plan.selected), 20)
        self.assertEqual(len(plan.deferred), 5)

        selected_codes = {item.subject for item in plan.selected}
        deferred_codes = {item.subject for item in plan.deferred}
        self.assertEqual(len(selected_codes), 20)
        self.assertEqual(deferred_codes, {"S21", "S22", "S23", "S24", "S25"})
        self.assertTrue(selected_codes.isdisjoint(deferred_codes))
        self.assertNotIn("H_SUSP", selected_codes)
        self.assertNotIn("H_SUSP", deferred_codes)
        self.assertEqual(dispatched_subjects, selected_codes)

        held_review = plan.held_risk_review
        self.assertEqual(len(held_review), 1)
        held_entry = held_review[0]
        held_code = getattr(held_entry, "code", None) or getattr(held_entry, "subject", None)
        self.assertEqual(held_code, "H_SUSP")
        if hasattr(held_entry, "fill_promised"):
            self.assertFalse(held_entry.fill_promised)
        if hasattr(held_entry, "tradable_exit_venues"):
            self.assertEqual(held_entry.tradable_exit_venues, ())
        if hasattr(held_entry, "total_shares"):
            self.assertEqual(held_entry.total_shares, 15)
        if hasattr(held_entry, "exit_restrictions"):
            self.assertEqual(held_entry.exit_restrictions.get("NSE"), "suspended")

    def test_two_investigations_in_flight_limit_and_invalid_concurrency_rejected(self):
        requests = tuple(self._make_request(f"conc-{idx}", window=0) for idx in range(1, 5))
        self.assertEqual(RESEARCH_WORKERS, 2)

        class ConcurrencyReader(MockReader):
            def __init__(self) -> None:
                self.current_in_flight_runs = 0
                self.max_in_flight_runs = 0
                self._counts_by_task: dict[object, int] = {}
                self._two_in_flight = asyncio.Event()

            async def read(self, question: Question, *, objection: str | None):
                tracked_branch = question.role == "company_ownership"
                seen = 0
                if tracked_branch:
                    task = asyncio.current_task()
                    seen = self._counts_by_task.get(task, 0) + 1
                    self._counts_by_task[task] = seen
                    if seen == 1:
                        self.current_in_flight_runs += 1
                        self.max_in_flight_runs = max(self.max_in_flight_runs, self.current_in_flight_runs)
                        if self.current_in_flight_runs >= 2:
                            self._two_in_flight.set()
                try:
                    if tracked_branch and seen == 1:
                        try:
                            await asyncio.wait_for(self._two_in_flight.wait(), timeout=0.25)
                        except TimeoutError:
                            pass
                    await asyncio.sleep(0.02)
                    return await super().read(question, objection=objection)
                finally:
                    if tracked_branch and seen == 3:
                        self.current_in_flight_runs -= 1

        reader = ConcurrencyReader()
        results = asyncio.run(
            supervise_connected_concurrent(
                requests,
                checkpoint_dsn=self.checkpoint_dsn,
                ingest_dsn=self.ingest_dsn,
                reader_dsn=self.reader_dsn,
                reader=reader,
            )
        )

        self.assertEqual(len(results), 4)
        self.assertEqual(reader.current_in_flight_runs, 0)
        self.assertEqual(reader.max_in_flight_runs, 2)
        for req_item, res_item in zip(requests, results, strict=True):
            self.assertIsInstance(res_item, ConnectedSupervisionResult)
            self.assertEqual(res_item.step.run.request.run_id, req_item.request.run_id)
            self.assertTrue(res_item.can_publish_advisory)
            self.assertEqual(res_item.plan_receipt.stage, "plan_frozen")
            self.assertEqual(res_item.step.stage, "challenged")
            self.assertIsNone(res_item.blocked_receipt)

        for invalid_limit in (3, 0):
            with self.subTest(max_concurrent=invalid_limit), self.assertRaises(ValidationError):
                asyncio.run(
                    supervise_connected_concurrent(
                        requests,
                        checkpoint_dsn=self.checkpoint_dsn,
                        ingest_dsn=self.ingest_dsn,
                        reader_dsn=self.reader_dsn,
                        reader=MockReader(),
                        max_concurrent=invalid_limit,
                    )
                )

    def test_single_critic_recheck_recovers_while_unresolved_objection_blocks_publication(self):
        # Case A: Recoverable single gap on ("B", "company_ownership") succeeds after 1 critic recheck.
        class RecoverableGapReader(MockReader):
            def __init__(self) -> None:
                self.calls: list[tuple[str, str, str | None]] = []

            async def read(self, question: Question, *, objection: str | None):
                self.calls.append((question.subject, question.role, objection))
                reading = await super().read(question, objection=objection)
                if (question.subject, question.role) == ("B", "company_ownership") and objection is None:
                    return reading.model_copy(update={"claims": ()})
                return reading

        req_ok = self._make_request("oil-recheck-ok-22", window=0)
        ok_reader = RecoverableGapReader()
        res_ok = self._run_supervision(req_ok, reader=ok_reader)

        self.assertEqual(res_ok.step.rechecks, 1)
        self.assertEqual(res_ok.step.stage, "challenged")
        self.assertTrue(res_ok.can_publish_advisory)
        self.assertIsNone(res_ok.blocked_receipt)
        self.assertIsNotNone(res_ok.plan_receipt)
        self.assertEqual(res_ok.plan_receipt.stage, "plan_frozen")
        self.assertIsNotNone(res_ok.step.verdict().decision)
        self.assertEqual(
            [c for c in ok_reader.calls if c[2] is not None],
            [("B", "company_ownership", "missing citation")],
        )
        self.assertEqual(
            [a.attempt for a in res_ok.step.attempts if (a.subject, a.role) == ("B", "company_ownership")],
            [1, 2],
        )

        # Case B: Unresolved required objection on BOTH initial attempt and recheck blocks publication.
        class UnresolvedGapReader(MockReader):
            def __init__(self) -> None:
                self.calls: list[tuple[str, str, str | None]] = []

            async def read(self, question: Question, *, objection: str | None):
                self.calls.append((question.subject, question.role, objection))
                reading = await super().read(question, objection=objection)
                if (question.subject, question.role) == ("B", "company_ownership"):
                    return reading.model_copy(update={"claims": ()})
                return reading

        req_blk = self._make_request("oil-recheck-block-22", window=0)
        blk_reader = UnresolvedGapReader()
        res_blk = asyncio.run(
            supervise_connected_research(
                req_blk,
                checkpoint_dsn=self.checkpoint_dsn,
                ingest_dsn=self.ingest_dsn,
                reader_dsn=self.reader_dsn,
                reader=blk_reader,
            )
        )

        self.assertEqual(res_blk.step.rechecks, 1)
        self.assertEqual(res_blk.step.stage, "blocked")
        self.assertFalse(res_blk.can_publish_advisory)
        self.assertIsNotNone(res_blk.blocked_receipt)
        self.assertEqual(res_blk.blocked_receipt.stage, "blocked")
        self.assertIsNotNone(res_blk.blocked_receipt.blocked_reason)
        self.assertIn("missing citation", res_blk.blocked_receipt.blocked_reason)
        self.assertIsNone(res_blk.step.verdict().decision)
        self.assertEqual(
            [c for c in blk_reader.calls if c[2] is not None],
            [("B", "company_ownership", "missing citation")],
        )

        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(),
            (0,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_stage_receipts WHERE stage = 'published'"
            ).fetchone(),
            (0,),
        )
        _, blk_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id=req_blk.request.run_id,
        )
        self.assertEqual(
            [r.stage for r in blk_receipts],
            ["reserved", "journal_published", "plan_frozen", "blocked"],
        )
        self.assertEqual(blk_receipts[-1], res_blk.blocked_receipt)

        calls_before_retry = len(blk_reader.calls)
        retry_blk = self._run_supervision(req_blk, reader=blk_reader)
        self.assertFalse(retry_blk.can_publish_advisory)
        self.assertEqual(retry_blk.blocked_receipt, res_blk.blocked_receipt)
        self.assertEqual(len(blk_reader.calls), calls_before_retry)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(),
            (0,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_stage_receipts WHERE stage = 'published'"
            ).fetchone(),
            (0,),
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))


class _CountingReader(MockReader):
    def __init__(self) -> None:
        super().__init__()
        self.read_count = 0

    async def read(self, question: Question, *, objection: str | None):
        self.read_count += 1
        return await super().read(question, objection=objection)


class ConnectedAtomicPublicationTests(_ConnectedRoleDatabase):
    def test_unpriced_disclosures_publish_once_without_economic_state(self):
        req = self._make_request("unpriced")
        base = FictionalMarket(req.request.session)
        batch = base.read(req.request.session)
        port = Mock(spec=MarketSnapshotPort, source=replace(
            base.source, coverage=base.source.coverage.model_copy(update={"market": "missing"}),
        ))
        port.read.return_value = replace(batch, day=replace(batch.day, history=()))

        def assert_no_book():
            for table in ("books", "book_classes", "decisions", "reviews", "portfolio_steps",
                          "positions", "pending_exports"):
                count = self.conn.execute(sql.SQL("SELECT count(*) FROM research_v1.{}").format(
                    sql.Identifier(table))).fetchone()
                self.assertEqual(count, (0,), table)

        assert_no_book()
        result = self._run_window_zero(req, port=port)
        self.assertEqual(result.status, "published")
        self.assertFalse(result.step.estimates)
        self.assertIsNone(result.step.verdict().decision)
        self.assertTrue(any("prices unavailable" in f.unknowns for f in result.step.attempts))
        claims = [c for f in result.step.attempts for c in f.claims]
        self.assertTrue(any(c.predicate == "filing" and c.citation for c in claims))
        self.assertTrue(any(c.predicate == "macro" and c.citation for c in claims))
        retry = self._run_window_zero(req, port=port)
        self.assertEqual(retry.status, "reused")
        self.assertEqual(retry.step, result.step)
        standalone = req.request.model_copy(update={"run_id": "facts", "book_id": "notes"})
        port.source = base.source
        review = asyncio.run(research_run(
            standalone, reader_dsn=self.reader_dsn, checkpoint_dsn=self.checkpoint_dsn,
            port=port, purpose="research_only", reader=MockReader(),
        ))
        self.assertIsNone(review.decision)
        self.assertEqual(review.audit["status"], "COMPLETE")
        self.assertEqual(self.conn.execute(
            "SELECT run_purpose FROM research_v1.runs ORDER BY run_id"
        ).fetchall(), [("research_only",), ("research_only",)])
        with self.assertRaises(IdempotencyConflictError):
            advance_book(self.checkpoint_dsn, AdvanceRequest(request=standalone, step=0, generation=0))
        with self.assertRaises(IdempotencyConflictError):
            ResearchLog(self.checkpoint_dsn, standalone).reserve(port=port)
        with self.assertRaises(IdempotencyConflictError):
            ResearchLog(self.checkpoint_dsn, standalone.model_copy(update={"run_id": "reuse"})).reserve(port=port)
        assert_no_book()

    def test_injected_error_between_advisory_and_receipt_rolls_back_both_and_retry_resumes(self):
        req = self._make_request("oil-atomic-crash-23", window=0)
        counting_reader = _CountingReader()
        boom_calls = 0

        def boom(*args: object, **kwargs: object) -> None:
            nonlocal boom_calls
            boom_calls += 1
            raise RuntimeError("injected crash between advisory and receipt")

        with self.assertRaisesRegex(RuntimeError, "injected crash between advisory and receipt"):
            self._run_window_zero(req, reader=counting_reader, after_advisory_insert=boom)

        self.assertEqual(boom_calls, 1)
        self.assertGreater(counting_reader.read_count, 0)

        saved_step = ResearchLog(self.reader_dsn, req.request).load()
        self.assertIsNotNone(saved_step)
        self.assertEqual(saved_step.stage, "challenged")
        self.assertTrue(saved_step.estimates)
        self.assertIsNotNone(saved_step.verdict().decision)

        checkpoint_stages = [
            row[0]
            for row in self.conn.execute(
                "SELECT stage FROM research_v1.run_checkpoints "
                "WHERE experiment_id = 'demo' AND book_id = 'paper' AND run_id = %s "
                "ORDER BY sequence_no ASC",
                (req.request.run_id,),
            ).fetchall()
        ]
        self.assertIn("challenged", checkpoint_stages)
        self.assertEqual(checkpoint_stages[-1], "challenged")

        persisted_packet_ids = {
            row[0]
            for row in self.conn.execute(
                "SELECT packet_id FROM research_v1.research_packets "
                "WHERE experiment_id = 'demo' AND book_id = 'paper' AND run_id = %s",
                (req.request.run_id,),
            ).fetchall()
        }
        self.assertEqual(persisted_packet_ids, set(saved_step.packet_ids))
        self.assertGreater(len(persisted_packet_ids), 0)

        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(),
            (0,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_stage_receipts WHERE stage = 'published'"
            ).fetchone(),
            (0,),
        )
        _, pre_retry_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id=req.request.run_id,
        )
        self.assertEqual(
            [r.stage for r in pre_retry_receipts],
            ["reserved", "journal_published", "plan_frozen"],
        )

        calls_before_retry = counting_reader.read_count
        out = self._run_window_zero(req, reader=counting_reader)

        self.assertIsInstance(out, ConnectedWindowOutcome)
        self.assertEqual(out.link, ConnectedRunLink.from_request(req))
        self.assertEqual(out.window, 0)
        self.assertEqual(out.status, "published")
        self.assertEqual(out.receipt.stage, "published")
        self.assertEqual(out.receipt.generation, 0)
        self.assertIsNotNone(out.assessment)
        self.assertEqual(out.receipt.assessment_id, out.assessment.assessment_id)
        self.assertEqual(out.receipt.snapshot_hash, out.assessment.snapshot_hash)
        self.assertEqual(out.assessment.canonical_decision_id, saved_step.run.screen_id)
        self.assertIsNotNone(out.comparison)
        self.assertEqual(out.comparison.change_pct, Decimal("7.5"))
        self.assertEqual(out.step, saved_step)
        self.assertEqual(counting_reader.read_count, calls_before_retry)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(),
            (1,),
        )
        self.assertEqual(
            read_advisory_assessments(
                self.reader_dsn,
                experiment_id="demo",
                book_id="paper",
                run_id=req.request.run_id,
            ),
            (out.assessment,),
        )
        _, post_retry_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id=req.request.run_id,
        )
        self.assertEqual(
            [r.stage for r in post_retry_receipts],
            ["reserved", "journal_published", "plan_frozen", "published"],
        )
        self.assertEqual(post_retry_receipts[-1], out.receipt)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))

    def test_retry_after_commit_reuses_saved_result_and_rejects_conflicting_inputs(self):
        req = self._make_request("oil-atomic-reuse-23", window=0)
        counting_reader = _CountingReader()
        out = self._run_window_zero(req, reader=counting_reader)
        self.assertEqual(out.status, "published")
        self.assertEqual(out.receipt.stage, "published")
        self.assertIsNotNone(out.assessment)

        calls_before_retry = counting_reader.read_count
        self.assertGreater(calls_before_retry, 0)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(),
            (1,),
        )
        saved_link, committed_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id=req.request.run_id,
        )

        out2 = self._run_window_zero(req, reader=counting_reader)
        self.assertEqual(out2.status, "reused")
        self.assertEqual(out2.assessment, out.assessment)
        self.assertEqual(out2.receipt, out.receipt)
        self.assertEqual(out2.link, out.link)
        self.assertEqual(out2.window, 0)
        self.assertEqual(out2.comparison, out.comparison)
        self.assertEqual(out2.step, out.step)
        self.assertEqual(counting_reader.read_count, calls_before_retry)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(),
            (1,),
        )

        out_async = asyncio.run(
            publish_connected_window_zero(
                req,
                checkpoint_dsn=self.checkpoint_dsn,
                ingest_dsn=self.ingest_dsn,
                reader_dsn=self.reader_dsn,
                reader=counting_reader,
            )
        )
        self.assertEqual(out_async.status, "reused")
        self.assertEqual(out_async.assessment, out.assessment)
        self.assertEqual(out_async.receipt, out.receipt)
        self.assertEqual(counting_reader.read_count, calls_before_retry)

        with transaction(self.checkpoint_dsn) as conn:
            self.assertEqual(
                append_advisory_assessment_in(conn, out.assessment),
                (out.assessment, "duplicate"),
            )

        for label, conflict_req in (
            ("scenario", self._make_request(req.request.run_id, window=0, scenario_id=OIL_DECLINE_SCENARIO_ID)),
            ("book", self._make_request(req.request.run_id, window=0, book_id="other-book")),
            ("experiment", self._make_request(req.request.run_id, window=0, experiment_id="other-exp")),
        ):
            with self.subTest(conflict=label), self.assertRaises(IdempotencyConflictError):
                self._run_window_zero(conflict_req, reader=counting_reader)

        self.assertEqual(counting_reader.read_count, calls_before_retry)
        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(),
            (1,),
        )
        self.assertEqual(
            read_advisory_assessments(
                self.reader_dsn,
                experiment_id="demo",
                book_id="paper",
                run_id=req.request.run_id,
            ),
            (out.assessment,),
        )
        self.assertEqual(
            read_connected_receipts(
                self.reader_dsn,
                experiment_id="demo",
                book_id="paper",
                run_id=req.request.run_id,
            ),
            (saved_link, committed_receipts),
        )

    def test_control_generation_and_deadline_checked_before_publication(self):
        # Case A: Control generation check (pause rejects, resume publishes under new generation).
        req_pause = self._make_request("oil-atomic-pause-23", window=0)
        pause_reader = _CountingReader()
        sup_pause = self._run_supervision(req_pause, reader=pause_reader)
        self.assertTrue(sup_pause.can_publish_advisory)
        self.assertIsNotNone(sup_pause.step)
        self.assertEqual(sup_pause.step.stage, "challenged")
        pause_calls = pause_reader.read_count
        self.assertGreater(pause_calls, 0)

        paused = change_control(
            self.checkpoint_dsn,
            ControlRequest(request=req_pause.request, generation=0, action="pause"),
        )
        self.assertEqual((paused.generation, paused.state), (1, "paused"))

        with self.assertRaises(IdempotencyConflictError):
            self._run_window_zero(req_pause, reader=pause_reader, expected_generation=0)
        with self.assertRaises(IdempotencyConflictError):
            self._run_window_zero(req_pause, reader=pause_reader)

        self.assertEqual(pause_reader.read_count, pause_calls)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = %s",
                (req_pause.request.run_id,),
            ).fetchone(),
            (0,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_stage_receipts "
                "WHERE run_id = %s AND stage = 'published'",
                (req_pause.request.run_id,),
            ).fetchone(),
            (0,),
        )

        resumed = change_control(
            self.checkpoint_dsn,
            ControlRequest(request=req_pause.request, generation=1, action="resume"),
        )
        self.assertEqual((resumed.generation, resumed.state), (2, "running"))

        with self.assertRaises(IdempotencyConflictError):
            self._run_window_zero(req_pause, reader=pause_reader, expected_generation=0)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = %s",
                (req_pause.request.run_id,),
            ).fetchone(),
            (0,),
        )

        out_pause = self._run_window_zero(req_pause, reader=pause_reader, expected_generation=2)
        self.assertEqual(out_pause.status, "published")
        self.assertEqual(out_pause.receipt.stage, "published")
        self.assertEqual(out_pause.receipt.generation, 2)
        self.assertIsNotNone(out_pause.assessment)
        self.assertEqual(out_pause.receipt.assessment_id, out_pause.assessment.assessment_id)
        self.assertEqual(pause_reader.read_count, pause_calls)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = %s",
                (req_pause.request.run_id,),
            ).fetchone(),
            (1,),
        )

        # Case B: Expired deadline check before publication records blocked receipt without advisory.
        req_exp = self._make_request("oil-atomic-expired-23", window=0)
        exp_reader = _CountingReader()
        sup_exp = self._run_supervision(req_exp, reader=exp_reader)
        self.assertTrue(sup_exp.can_publish_advisory)
        saved_step = sup_exp.step
        self.assertIsNotNone(saved_step)
        self.assertEqual(saved_step.stage, "challenged")
        exp_calls = exp_reader.read_count
        self.assertGreater(exp_calls, 0)

        out_exp = self._run_window_zero(
            req_exp,
            reader=exp_reader,
            clock=lambda: saved_step.deadline,
        )
        self.assertEqual(out_exp.status, "blocked")
        self.assertEqual(out_exp.receipt.stage, "blocked")
        self.assertIsNotNone(out_exp.receipt.blocked_reason)
        self.assertIsNone(out_exp.assessment)
        self.assertEqual(exp_reader.read_count, exp_calls)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = %s",
                (req_exp.request.run_id,),
            ).fetchone(),
            (0,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.connected_stage_receipts "
                "WHERE run_id = %s AND stage = 'published'",
                (req_exp.request.run_id,),
            ).fetchone(),
            (0,),
        )
        _, exp_receipts = read_connected_receipts(
            self.reader_dsn,
            experiment_id="demo",
            book_id="paper",
            run_id=req_exp.request.run_id,
        )
        self.assertEqual(
            [r.stage for r in exp_receipts],
            ["reserved", "journal_published", "plan_frozen", "blocked"],
        )
        self.assertEqual(exp_receipts[-1], out_exp.receipt)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))


class ConnectedMultiWindowTimelineTests(_ConnectedRoleDatabase):
    def test_disclosure_lineage_and_dispute(self):
        scenario = "disclosure-research.v1"
        requests = [self._make_request("filing", window=i, scenario_id=scenario) for i in range(3)]
        first = requests[0].scenario_spec.releases[0]
        with transaction(self.ingest_dsn) as conn:
            for status in ("inserted", "duplicate"):
                self.assertEqual(append_event(conn, requests[0].replay_scope, first).status, status)
        morning, update, correction = [self._execute_window(req) for req in requests]
        self.assertEqual([o.receipt.event_revision for o in (morning, update, correction)], [1, 2, 3])
        self.assertTrue(all(o.status == "published" for o in (morning, update, correction)))
        self.assertEqual(morning.assessment.outlooks[0].subject, "B")
        self.assertEqual([o.assessment.outlooks[0].apparent_direction for o in (morning, update, correction)],
                         ["tailwind", "tailwind", "headwind"])
        self.assertEqual(len({o.assessment.snapshot_hash for o in (morning, update, correction)}), 1)
        self.assertEqual(len({o.assessment.evidence_digest for o in (morning, update, correction)}), 3)
        self.assertNotIn("+5%", morning.assessment.outlooks[0].summary)
        self.assertIn("+8%", morning.assessment.outlooks[0].summary)
        self.assertIn("+5%", update.assessment.outlooks[0].summary)
        self.assertIn("-3%", correction.assessment.outlooks[0].summary)
        self.assertTrue(any(c.statement == first.payload.data.text and c.citation in
                            morning.assessment.outlooks[0].evidence_refs
                            for a in morning.step.attempts if a.role == "company_ownership" for c in a.claims))
        self.assertEqual(correction.assessment.supersedes_assessment_id, update.assessment.assessment_id)
        self.assertTrue(correction.assessment.outlooks[0].direction_reversed)
        self.assertIn("contradicts", correction.assessment.disagreements[0])
        self.assertIn(correction.receipt.event_id, correction.assessment.outlooks[0].evidence_refs)
        repeated = self._execute_window(requests[0])
        self.assertEqual((repeated.status, repeated.assessment, repeated.step),
                         ("reused", morning.assessment, morning.step))
        disputed = self._make_request("disputed-filing", scenario_id=scenario)
        with transaction(self.ingest_dsn) as conn:
            append_event(conn, disputed.replay_scope, with_data(first, text="Other guidance"))
        self.assertEqual(self._execute_window(disputed).status, "blocked")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.advisory_assessments").fetchone(), (3,))

    def test_filing_without_prices_is_cited_without_a_forecast(self):
        req = self._make_request("unpriced-filing", scenario_id="disclosure-research.v1")
        base = FictionalMarket(req.request.session)
        batch = base.read(req.request.session)
        port = Mock(spec=MarketSnapshotPort, source=base.source)
        port.read.return_value = replace(batch, day=replace(batch.day, history=()))
        result = self._execute_window(req, port=port)
        self.assertEqual(result.status, "published")
        self.assertTrue(result.step.findings_only)
        self.assertFalse(result.step.estimates)
        self.assertEqual(result.assessment.outlooks[0].issuer, "Baywing")
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.books").fetchone(), (0,))

    def test_dispute_between_analysis_and_commit_prevents_publication(self):
        for window in range(3):
            run_id = f"dispute-before-commit-{window}"
            for prior in range(window):
                self._execute_window(self._make_request(run_id, window=prior))
            req = self._make_request(run_id, window=window)

            def dispute():
                variant = with_data(OIL_RELEASES[window], value=Decimal("110"))
                with transaction(self.ingest_dsn) as conn:
                    self.assertEqual(append_event(conn, req.replay_scope, variant).status, "conflict")

            with self.subTest(window=window), self.assertRaisesRegex(IdempotencyConflictError, "Journal window"):
                self._execute_window(req, before_advisory_commit=dispute)
            for table, condition in (("advisory_assessments", ""), ("connected_stage_receipts", "AND stage='published'")):
                count = self.conn.execute(
                    f"SELECT count(*) FROM research_v1.{table} WHERE run_id=%s {condition}", (run_id,)
                ).fetchone()
                self.assertEqual(count, (window,))

    def _execute_window(
        self,
        req: EventResearchRequest,
        **kwargs: object,
    ) -> ConnectedWindowOutcome:
        return run_connected_window(
            req,
            checkpoint_dsn=self.checkpoint_dsn,
            ingest_dsn=self.ingest_dsn,
            reader_dsn=self.reader_dsn,
            **kwargs,
        )

    def _snapshot_canonical_state(self, trade_req: ResearchRunRequest) -> dict[str, object]:
        loaded_trade = ResearchLog(self.reader_dsn, trade_req).load()
        self.assertIsNotNone(loaded_trade)
        verdict = loaded_trade.verdict()
        self.assertIsNotNone(verdict.decision)
        return {
            "frozen_runs": self.conn.execute(
                "SELECT experiment_id, book_id, run_id, screen_id, snapshot_hash, input_hash, "
                "convert_to(frozen::text, 'UTF8') "
                "FROM research_v1.frozen_runs WHERE run_id = %s "
                "ORDER BY experiment_id, book_id, run_id",
                (trade_req.run_id,),
            ).fetchall(),
            "research_packets": self.conn.execute(
                "SELECT experiment_id, book_id, run_id, packet_id, convert_to(packet::text, 'UTF8') "
                "FROM research_v1.research_packets WHERE run_id = %s "
                "ORDER BY experiment_id, book_id, run_id, packet_id",
                (trade_req.run_id,),
            ).fetchall(),
            "run_checkpoints": self.conn.execute(
                "SELECT experiment_id, book_id, run_id, sequence_no, generation, stage, "
                "convert_to(checkpoint::text, 'UTF8') "
                "FROM research_v1.run_checkpoints WHERE run_id = %s "
                "ORDER BY sequence_no ASC",
                (trade_req.run_id,),
            ).fetchall(),
            "decisions": self.conn.execute(
                "SELECT experiment_id, book_id, run_id, decision_id, convert_to(receipt::text, 'UTF8') "
                "FROM research_v1.decisions "
                "ORDER BY experiment_id, book_id, run_id, decision_id"
            ).fetchall(),
            "portfolio_steps": self.conn.execute(
                "SELECT experiment_id, book_id, run_id, step, as_of, decision_id, cash, unsettled, "
                "convert_to(snapshot::text, 'UTF8') "
                "FROM research_v1.portfolio_steps "
                "ORDER BY experiment_id, book_id, step"
            ).fetchall(),
            "positions": self.conn.execute(
                "SELECT experiment_id, book_id, step, security_id, venue, shares, basis_inr "
                "FROM research_v1.positions "
                "ORDER BY experiment_id, book_id, step, security_id, venue"
            ).fetchall(),
            "reviews": self.conn.execute(
                "SELECT experiment_id, book_id, decision_id, review_id, convert_to(result::text, 'UTF8') "
                "FROM research_v1.reviews "
                "ORDER BY experiment_id, book_id, decision_id, review_id"
            ).fetchall(),
            "pending_exports": self.conn.execute(
                "SELECT experiment_id, book_id, export_id, step, decision_id, review_id, "
                "convert_to(payload::text, 'UTF8') "
                "FROM research_v1.pending_exports "
                "ORDER BY experiment_id, book_id, export_id"
            ).fetchall(),
            "loaded_research_bytes": loaded_trade.model_dump_json().encode("utf-8"),
            "ranked_codes": tuple(r.candidate.security.code for r in verdict.decision.ranked),
            "selected": verdict.decision.selected,
            "decision_id": verdict.decision.decision_id,
        }

    def test_three_window_timeline_distinct_evidence_predecessor_chain_idempotency_and_reversal(self):
        run_id = "oil-timeline-24"
        w0, w1, w2 = tuple(
            self._make_request(run_id, window=idx, scenario_id=OIL_SCENARIO_ID)
            for idx in range(3)
        )
        self.assertEqual((w0.cutoff, w1.cutoff, w2.cutoff), (at("09:00"), at("09:01"), at("11:31")))

        reader = _CountingReader()
        out0 = self._execute_window(w0, reader=reader)
        self.assertIsInstance(out0, ConnectedWindowOutcome)
        self.assertEqual(out0.window, 0)
        self.assertEqual(out0.status, "published")
        self.assertEqual(out0.receipt.stage, "published")
        self.assertEqual(out0.receipt.window, 0)
        self.assertEqual(out0.receipt.cutoff, at("09:00"))
        self.assertEqual(out0.receipt.event_revision, 1)
        self.assertIsNotNone(out0.comparison)
        self.assertEqual(out0.comparison.change_pct, Decimal("7.5"))
        self.assertIsNotNone(out0.assessment)
        self.assertEqual(out0.assessment.cutoff, at("09:00"))
        self.assertEqual(out0.assessment.policy_status, "shadow_advisory_only")
        self.assertEqual(out0.assessment.sector_effect_direction, "headwind")
        self.assertIsNone(out0.assessment.supersedes_assessment_id)
        self.assertIsNone(out0.assessment.prior_sector_direction)
        self.assertFalse(out0.assessment.outlook_reversed)
        self.assertEqual(out0.receipt.assessment_id, out0.assessment.assessment_id)
        self.assertIsNotNone(out0.step)
        self.assertGreater(reader.read_count, 0)

        morning_reads = reader.read_count
        morning_packets = self.conn.execute(
            "SELECT count(*) FROM research_v1.research_packets WHERE run_id = %s",
            (run_id,),
        ).fetchone()[0]
        morning_checkpoints = self.conn.execute(
            "SELECT count(*) FROM research_v1.run_checkpoints WHERE run_id = %s",
            (run_id,),
        ).fetchone()[0]
        self.assertGreater(morning_packets, 0)
        self.assertGreater(morning_checkpoints, 0)

        # Skipping window 1 directly to window 2 is rejected without mutating state.
        with self.assertRaises(IdempotencyConflictError):
            self._execute_window(w2, reader=reader)
        self.assertEqual(reader.read_count, morning_reads)

        out1 = self._execute_window(w1, reader=reader)
        self.assertIsInstance(out1, ConnectedWindowOutcome)
        self.assertEqual(out1.window, 1)
        self.assertEqual(out1.status, "published")
        self.assertEqual(out1.receipt.stage, "published")
        self.assertEqual(out1.receipt.window, 1)
        self.assertEqual(out1.receipt.cutoff, at("09:01"))
        self.assertEqual(out1.receipt.event_revision, 2)
        self.assertIsNotNone(out1.comparison)
        self.assertEqual(out1.comparison.change_pct, Decimal("0"))
        self.assertIsNone(out1.comparison.shock)
        self.assertIsNotNone(out1.assessment)
        self.assertEqual(out1.assessment.cutoff, at("09:01"))
        self.assertEqual(out1.assessment.policy_status, "shadow_advisory_only")
        self.assertEqual(out1.assessment.sector_effect_direction, "neutral")
        self.assertEqual(out1.assessment.prior_sector_direction, "headwind")
        self.assertFalse(out1.assessment.outlook_reversed)
        self.assertEqual(out1.assessment.supersedes_assessment_id, out0.assessment.assessment_id)
        self.assertEqual(out1.receipt.assessment_id, out1.assessment.assessment_id)
        self.assertEqual(reader.read_count, morning_reads)

        out2 = self._execute_window(w2, reader=reader)
        self.assertIsInstance(out2, ConnectedWindowOutcome)
        self.assertEqual(out2.window, 2)
        self.assertEqual(out2.status, "published")
        self.assertEqual(out2.receipt.stage, "published")
        self.assertEqual(out2.receipt.window, 2)
        self.assertEqual(out2.receipt.cutoff, at("11:31"))
        self.assertEqual(out2.receipt.event_revision, 3)
        self.assertIsNotNone(out2.comparison)
        self.assertEqual(out2.comparison.change_pct, Decimal("-5"))
        self.assertIsNotNone(out2.assessment)
        self.assertEqual(out2.assessment.cutoff, at("11:31"))
        self.assertEqual(out2.assessment.policy_status, "shadow_advisory_only")
        self.assertEqual(out2.assessment.sector_effect_direction, "tailwind")
        self.assertTrue(out2.assessment.outlook_reversed)
        self.assertEqual(out2.assessment.supersedes_assessment_id, out1.assessment.assessment_id)
        self.assertEqual(out2.receipt.assessment_id, out2.assessment.assessment_id)
        self.assertTrue(any("reversed from headwind" in d for d in out2.assessment.disagreements))
        self.assertTrue(any(o.direction_reversed for o in out2.assessment.outlooks))
        self.assertEqual(reader.read_count, morning_reads)

        # Three distinct journal evidence windows, all referencing the exact same frozen morning snapshot & decision.
        self.assertEqual(
            len({
                out0.receipt.journal_snapshot_id,
                out1.receipt.journal_snapshot_id,
                out2.receipt.journal_snapshot_id,
            }),
            3,
        )
        for req_i, out_i in ((w0, out0), (w1, out1), (w2, out2)):
            self.assertEqual(
                out_i.receipt.journal_snapshot_id,
                read_window(self.conn, req_i.replay_scope, req_i.cutoff).snapshot_id,
            )
        self.assertEqual(
            len({
                out0.assessment.evidence_digest,
                out1.assessment.evidence_digest,
                out2.assessment.evidence_digest,
            }),
            3,
        )
        self.assertEqual(
            {out0.receipt.snapshot_hash, out1.receipt.snapshot_hash, out2.receipt.snapshot_hash},
            {out0.step.run.snapshot_hash},
        )
        self.assertEqual(
            {out0.assessment.snapshot_hash, out1.assessment.snapshot_hash, out2.assessment.snapshot_hash},
            {out0.step.run.snapshot_hash},
        )
        self.assertEqual(
            {
                out0.assessment.canonical_decision_id,
                out1.assessment.canonical_decision_id,
                out2.assessment.canonical_decision_id,
            },
            {out0.step.run.screen_id},
        )

        # Cutoff-filtered reads preserve strict decision-time visibility across windows.
        self.assertEqual(
            read_advisory_assessments(
                self.reader_dsn,
                experiment_id="demo",
                book_id="paper",
                run_id=run_id,
                until=at("09:00"),
            ),
            (out0.assessment,),
        )
        self.assertEqual(
            read_advisory_assessments(
                self.reader_dsn,
                experiment_id="demo",
                book_id="paper",
                run_id=run_id,
                until=at("09:01"),
            ),
            (out0.assessment, out1.assessment),
        )
        self.assertEqual(
            read_advisory_assessments(
                self.reader_dsn,
                experiment_id="demo",
                book_id="paper",
                run_id=run_id,
            ),
            (out0.assessment, out1.assessment, out2.assessment),
        )

        # Repeating window 2 is idempotent and performs zero specialist re-runs or duplicate inserts.
        repeat2 = self._execute_window(w2, reader=reader)
        self.assertEqual(repeat2.status, "reused")
        self.assertEqual(repeat2.assessment, out2.assessment)
        self.assertEqual(repeat2.receipt, out2.receipt)
        self.assertEqual(repeat2.window, 2)
        self.assertEqual(repeat2.comparison, out2.comparison)
        self.assertEqual(reader.read_count, morning_reads)

        repeat2_async = asyncio.run(
            execute_connected_window(
                w2,
                checkpoint_dsn=self.checkpoint_dsn,
                ingest_dsn=self.ingest_dsn,
                reader_dsn=self.reader_dsn,
                reader=reader,
            )
        )
        self.assertEqual(repeat2_async.status, "reused")
        self.assertEqual(repeat2_async.assessment, out2.assessment)
        self.assertEqual(repeat2_async.receipt, out2.receipt)
        self.assertEqual(reader.read_count, morning_reads)

        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = %s",
                (run_id,),
            ).fetchone(),
            (3,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.research_packets WHERE run_id = %s",
                (run_id,),
            ).fetchone(),
            (morning_packets,),
        )
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.run_checkpoints WHERE run_id = %s",
                (run_id,),
            ).fetchone(),
            (morning_checkpoints,),
        )
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.decisions").fetchone(), (0,))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.positions").fetchone(), (0,))

    def test_opposite_decline_scenario_reverses_in_opposite_direction(self):
        run_id = "oil-decline-timeline-24"
        d_w0, d_w1, d_w2 = tuple(
            self._make_request(run_id, window=idx, scenario_id=OIL_DECLINE_SCENARIO_ID)
            for idx in range(3)
        )
        reader = _CountingReader()

        d0 = self._execute_window(d_w0, reader=reader)
        self.assertEqual(d0.status, "published")
        self.assertEqual(d0.window, 0)
        self.assertEqual(d0.receipt.event_revision, 1)
        self.assertIsNotNone(d0.comparison)
        self.assertEqual(d0.comparison.change_pct, Decimal("-7.5"))
        self.assertIsNotNone(d0.assessment)
        self.assertEqual(d0.assessment.sector_effect_direction, "tailwind")
        self.assertIsNone(d0.assessment.supersedes_assessment_id)
        self.assertFalse(d0.assessment.outlook_reversed)
        morning_reads = reader.read_count
        self.assertGreater(morning_reads, 0)

        d1 = self._execute_window(d_w1, reader=reader)
        self.assertEqual(d1.status, "published")
        self.assertEqual(d1.window, 1)
        self.assertEqual(d1.receipt.event_revision, 2)
        self.assertIsNotNone(d1.comparison)
        self.assertEqual(d1.comparison.change_pct, Decimal("0"))
        self.assertIsNone(d1.comparison.shock)
        self.assertIsNotNone(d1.assessment)
        self.assertEqual(d1.assessment.sector_effect_direction, "neutral")
        self.assertEqual(d1.assessment.prior_sector_direction, "tailwind")
        self.assertFalse(d1.assessment.outlook_reversed)
        self.assertEqual(d1.assessment.supersedes_assessment_id, d0.assessment.assessment_id)
        self.assertEqual(reader.read_count, morning_reads)

        d2 = self._execute_window(d_w2, reader=reader)
        self.assertEqual(d2.status, "published")
        self.assertEqual(d2.window, 2)
        self.assertEqual(d2.receipt.event_revision, 3)
        self.assertIsNotNone(d2.comparison)
        self.assertEqual(d2.comparison.change_pct, Decimal("5"))
        self.assertIsNotNone(d2.assessment)
        self.assertEqual(d2.assessment.sector_effect_direction, "headwind")
        self.assertTrue(d2.assessment.outlook_reversed)
        self.assertEqual(d2.assessment.supersedes_assessment_id, d1.assessment.assessment_id)
        self.assertTrue(any("reversed from tailwind" in msg for msg in d2.assessment.disagreements))
        self.assertEqual(reader.read_count, morning_reads)

        self.assertEqual(
            len({
                d0.receipt.journal_snapshot_id,
                d1.receipt.journal_snapshot_id,
                d2.receipt.journal_snapshot_id,
            }),
            3,
        )
        self.assertEqual(
            {d0.receipt.snapshot_hash, d1.receipt.snapshot_hash, d2.receipt.snapshot_hash},
            {d0.step.run.snapshot_hash},
        )
        self.assertEqual(
            {
                d0.assessment.canonical_decision_id,
                d1.assessment.canonical_decision_id,
                d2.assessment.canonical_decision_id,
            },
            {d0.step.run.screen_id},
        )

        repeat_d2 = self._execute_window(d_w2, reader=reader)
        self.assertEqual(repeat_d2.status, "reused")
        self.assertEqual(repeat_d2.assessment, d2.assessment)
        self.assertEqual(repeat_d2.receipt, d2.receipt)
        self.assertEqual(reader.read_count, morning_reads)
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = %s",
                (run_id,),
            ).fetchone(),
            (3,),
        )

    def test_connected_timeline_preserves_original_research_ranking_holdings_cash_fills_and_charges(self):
        trade_req = ResearchRunRequest(
            version="r2p.v1",
            run_id="ordinary-book-17",
            experiment_id="demo",
            book_id="paper",
            market="BOTH",
            session="2026-12-17",
            horizon="next_session",
            batch_id="candidate-market-17",
            policy_version="fictional-long-only-v1",
        )
        verdict = asyncio.run(
            research_run(
                trade_req,
                port=FictionalMarket(trade_req.session), reader=MockReader(),
                reader_dsn=self.reader_dsn,
                checkpoint_dsn=self.checkpoint_dsn,
            )
        )
        self.assertIsNotNone(verdict.decision)

        plan_step = advance_book(
            self.checkpoint_dsn,
            AdvanceRequest(request=trade_req, step=0, generation=0),
            reader_dsn=self.reader_dsn,
        )
        open_step = advance_book(
            self.checkpoint_dsn,
            AdvanceRequest(request=trade_req, step=1, generation=0),
            reader_dsn=self.reader_dsn,
        )
        self.assertEqual(plan_step["decision_id"], verdict.decision.decision_id)
        self.assertEqual((open_step["cash"], open_step["unsettled"], open_step["shares"]), ("93991.00", "0", 12))
        self.assertEqual(open_step["code"], "B")
        self.assertEqual(len(open_step["fills"]), 1)
        self.assertEqual(open_step["fills"][0]["code"], "B")
        self.assertEqual(open_step["fills"][0]["step"]["quantity"], 12)
        self.assertEqual(Decimal(str(open_step["fills"][0]["step"]["price"])), Decimal("500"))
        self.assertEqual(Decimal(str(open_step["fills"][0]["step"]["charges"])), Decimal("9"))

        canonical_before = self._snapshot_canonical_state(trade_req)
        self.assertEqual(len(canonical_before["frozen_runs"]), 1)
        self.assertGreater(len(canonical_before["research_packets"]), 0)
        self.assertEqual(len(canonical_before["decisions"]), 1)
        self.assertEqual(len(canonical_before["portfolio_steps"]), 2)
        self.assertEqual(len(canonical_before["positions"]), 1)

        conn_run_id = "conn-beside-book-17"
        c_w0, c_w1, c_w2 = tuple(
            self._make_request(
                conn_run_id,
                window=idx,
                scenario_id=OIL_SCENARIO_ID,
                experiment_id="demo",
                book_id="paper",
            )
            for idx in range(3)
        )
        conn_reader = _CountingReader()
        c0 = self._execute_window(c_w0, reader=conn_reader)
        morning_reads = conn_reader.read_count
        self.assertGreater(morning_reads, 0)
        c1 = self._execute_window(c_w1, reader=conn_reader)
        c2 = self._execute_window(c_w2, reader=conn_reader)

        self.assertEqual((c0.status, c1.status, c2.status), ("published", "published", "published"))
        self.assertEqual(
            (c0.comparison.change_pct, c1.comparison.change_pct, c2.comparison.change_pct),
            (Decimal("7.5"), Decimal("0"), Decimal("-5")),
        )
        self.assertEqual(
            (
                c0.assessment.sector_effect_direction,
                c1.assessment.sector_effect_direction,
                c2.assessment.sector_effect_direction,
            ),
            ("headwind", "neutral", "tailwind"),
        )
        self.assertTrue(c2.assessment.outlook_reversed)
        self.assertEqual(c1.assessment.supersedes_assessment_id, c0.assessment.assessment_id)
        self.assertEqual(c2.assessment.supersedes_assessment_id, c1.assessment.assessment_id)
        self.assertEqual(conn_reader.read_count, morning_reads)
        self.assertEqual(
            {
                c0.assessment.canonical_decision_id,
                c1.assessment.canonical_decision_id,
                c2.assessment.canonical_decision_id,
            },
            {plan_step["decision_id"]},
        )

        canonical_after = self._snapshot_canonical_state(trade_req)
        self.assertEqual(canonical_after, canonical_before)

        plan_step_after = advance_book(
            self.checkpoint_dsn,
            AdvanceRequest(request=trade_req, step=0, generation=0),
            reader_dsn=self.reader_dsn,
        )
        open_step_after = advance_book(
            self.checkpoint_dsn,
            AdvanceRequest(request=trade_req, step=1, generation=0),
            reader_dsn=self.reader_dsn,
        )
        self.assertEqual(plan_step_after, plan_step)
        self.assertEqual(open_step_after, open_step)
        self.assertEqual(
            (open_step_after["cash"], open_step_after["unsettled"], open_step_after["shares"]),
            ("93991.00", "0", 12),
        )
        self.assertEqual(Decimal(str(open_step_after["fills"][0]["step"]["charges"])), Decimal("9"))


class SourceInventoryTests(_ConnectedRoleDatabase):
    def test_receipt_cadence_requires_storage_and_excludes_future_failures(self):
        from agentic_trading_lab.readiness import source_inventory

        def observe(event, reference, failure=None):
            stamp = event.delivery.received_at
            with transaction(self.ingest_dsn) as conn:
                conn.execute("""
                    INSERT INTO research_v1.readiness_observations
                    VALUES ('fixture-statistics','v1','fictional','paper','local',%s,%s,true,
                            'not_required','permitted',%s,900,1200,'complete',%s)
                """, (stamp, reference, stamp, failure))

        def status(clock):
            return source_inventory(self.reader_dsn, at=at(clock))["sources"][0]

        for event in (OIL_REFERENCE, *OIL_RELEASES[:2]):
            observe(event, event.event_id(SCOPE))
        self.assertFalse(status("08:45")["latest_storage_matched"])
        self.assertEqual(status("08:45")["continuity"], "insufficient_evidence")
        for event in (OIL_REFERENCE, *OIL_RELEASES[:2]):
            append_event(self.conn, SCOPE, event)
        self.assertEqual(status("08:30")["continuity"], "insufficient_evidence")
        self.assertEqual(status("08:45")["continuity"], "on_cadence")
        self.assertEqual(status("09:20")["freshness"], "stale")
        self.assertEqual(status("09:20")["continuity"], "gap")
        append_event(self.conn, SCOPE, OIL_RELEASES[2])
        observe(OIL_RELEASES[2], OIL_RELEASES[2].event_id(SCOPE), "timeout")
        self.assertEqual(status("11:31")["gap_intervals"], 1)
        self.assertEqual(status("11:31")["continuity"], "blocked")
        self.assertEqual(status("09:00")["continuity"], "on_cadence")
        append_event(self.conn, SCOPE, with_data(OIL_RELEASES[1], value=Decimal("97")))
        self.assertFalse(status("09:00")["latest_storage_matched"])

    def test_eight_group_registry_distinguishes_candidates_from_enabled_fixtures_with_zero_io(self):
        from unittest.mock import patch
        from fastapi.testclient import TestClient
        from pydantic import ValidationError as SchemaError
        from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app
        from agentic_trading_lab.readiness import (
            SOURCE_GROUPS,
            SOURCE_REGISTRY,
            SourceGroupEntry,
            SourceRegistryEntry,
            registry_entry,
        )

        expected_groups = (
            ("prices", "market"),
            ("listing_lifecycle", "market"),
            ("financials", "company"),
            ("announcements_news", "company"),
            ("ownership", "company"),
            ("flows", "participants"),
            ("domestic_macro", "macro"),
            ("global_macro", "macro"),
        )
        self.assertEqual([(g.group, g.family) for g in SOURCE_GROUPS], list(expected_groups))
        self.assertTrue(all(isinstance(g, SourceGroupEntry) for g in SOURCE_GROUPS))
        self.assertTrue(all(isinstance(e, SourceRegistryEntry) for e in SOURCE_REGISTRY))
        self.assertEqual(len({e.source_id for e in SOURCE_REGISTRY}), len(SOURCE_REGISTRY))

        angel = registry_entry("angel-one")
        self.assertIsNotNone(angel)
        assert angel is not None
        self.assertEqual((angel.adapter_state, angel.data_class, angel.access_method),
                         ("candidate", "historical", "authenticated_rest_post"))
        self.assertEqual(angel.permitted_uses, ())
        self.assertIn("live_orders", angel.rights.prohibited_uses)
        self.assertTrue(angel.unknowns)
        with self.assertRaises((SchemaError, TypeError)):
            angel.source_id = "mutated"  # type: ignore[misc]
        with self.assertRaises(SchemaError):
            SourceRegistryEntry.model_validate({
                **angel.model_dump(mode="json"),
                "permitted_uses": ["paper"],
                "rights": {**angel.rights.model_dump(mode="json"), "permitted_uses": ["paper"]},
            })
        with self.assertRaises(SchemaError):
            SourceRegistryEntry.model_validate({
                **angel.model_dump(mode="json"),
                "unknowns": [],
            })

        fixture_stats = registry_entry("fixture-statistics")
        self.assertIsNotNone(fixture_stats)
        assert fixture_stats is not None
        self.assertEqual((fixture_stats.adapter_state, fixture_stats.data_class, fixture_stats.access_method),
                         ("enabled_fixture", "fictional", "local_fixture_json"))
        self.assertIn("paper", fixture_stats.permitted_uses)

        app = create_market_app(
            token="operator-secret",
            viewer_token="viewer-secret",
            supervised_dsn=self.checkpoint_dsn,
            reader_dsn=self.reader_dsn,
            replay_dsn=None,
        )
        table_counts_sql = """
            SELECT (SELECT count(*) FROM research_v1.readiness_observations),
                   (SELECT count(*) FROM research_v1.market_events),
                   (SELECT count(*) FROM research_v1.event_work),
                   (SELECT count(*) FROM research_v1.runs),
                   (SELECT count(*) FROM research_v1.books)
        """
        before_counts = self.conn.execute(table_counts_sql).fetchone()
        with TestClient(app) as client, \
                patch("socket.socket.connect", side_effect=AssertionError("Unexpected provider socket")), \
                patch("httpx.Client.send", side_effect=AssertionError("Unexpected HTTP call")), \
                patch("httpx.AsyncClient.send", side_effect=AssertionError("Unexpected async HTTP call")):
            resp = client.get("/market/v2/sources", headers={"Authorization": "Bearer viewer-secret"})
            self.assertEqual(resp.status_code, 200, resp.text)
            payload = resp.json()
        after_counts = self.conn.execute(table_counts_sql).fetchone()
        self.assertEqual(before_counts, after_counts)
        self.assertEqual(payload["provider_access"], "unverified")
        self.assertEqual([(g["group"], g["family"]) for g in payload["groups"]], list(expected_groups))
        for grp in payload["groups"]:
            self.assertTrue(grp["candidates"], f"expected candidate sources in {grp['group']}")
            self.assertIsInstance(grp["enabled_fixtures"], list)
            self.assertTrue(grp["entries"])
            by_id = {entry["source_id"]: entry for entry in grp["entries"]}
            self.assertEqual(
                [e["source_id"] for e in grp["entries"] if e["adapter_state"] == "candidate"],
                grp["candidates"],
            )
            self.assertEqual(
                [e["source_id"] for e in grp["entries"] if e["adapter_state"] == "enabled_fixture"],
                grp["enabled_fixtures"],
            )
            for entry in by_id.values():
                self.assertIn(grp["group"], entry["groups"])
                self.assertTrue(entry["access_method"])
                self.assertTrue(entry["cadence"])
                self.assertTrue(entry["retention"])
                self.assertIsInstance(entry["dependencies"], list)
                self.assertTrue(entry["unknowns"])
                self.assertEqual(entry["permitted_uses"], entry["rights"]["permitted_uses"])
                if entry["adapter_state"] == "candidate":
                    self.assertEqual(entry["data_class"], "historical")
                    self.assertEqual(entry["permitted_uses"], [])
                    self.assertTrue(entry["rights"]["requires_authorization"])
                else:
                    self.assertEqual(entry["adapter_state"], "enabled_fixture")
                    self.assertEqual(entry["data_class"], "fictional")
                    self.assertEqual(entry["access_method"], "local_fixture_json")


class ConnectedOperatorApiTests(_ConnectedRoleDatabase):
    def _api_client(self, *, enabled: bool = True, reader: MockReader | None = None):
        from fastapi.testclient import TestClient
        from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app

        return TestClient(
            create_market_app(
                token="operator-secret",
                viewer_token="viewer-secret",
                supervised_dsn=self.checkpoint_dsn,
                reader_dsn=self.reader_dsn,
                replay_dsn=self.ingest_dsn if enabled else None,
                reader=reader,
            )
        )

    def test_source_inventory_is_read_only_without_replay(self):
        path = "/market/v2/sources"
        headers = {"Authorization": "Bearer viewer-secret"}
        with self._api_client(enabled=False) as client:
            self.assertEqual(client.get(path).status_code, 401)
            self.assertEqual(client.post(path, headers=headers).status_code, 405)
            self.assertEqual(client.get(path + "?probe=true", headers=headers).status_code, 422)
            result = client.get(path, headers=headers)
            self.assertEqual(result.status_code, 200, result.text)
            self.assertEqual(result.headers["cache-control"], "no-store")
            data = result.json()
            self.assertEqual(len({g["group"] for g in data["groups"]}), 8)
            self.assertEqual(data["sources"], [])
            self.assertEqual(data["provider_access"], "unverified")
            self.assertEqual(self.conn.execute("SELECT count(*) FROM research_v1.event_work").fetchone(), (0,))

    def test_opt_in_routes_viewer_denial_and_async_executor_reaches_publication(self):
        import threading
        import time

        op_headers = {"Authorization": "Bearer operator-secret"}
        vw_headers = {"Authorization": "Bearer viewer-secret"}
        w0 = self._make_request("api-conn-31", window=0)
        w1 = self._make_request("api-conn-31", window=1)
        payload0 = w0.model_dump(mode="json")
        query = {"experiment_id": "demo", "book_id": "paper", "run_id": "api-conn-31"}

        # 1. Disabled when replay_dsn is None.
        with self._api_client(enabled=False) as disabled:
            self.assertEqual(disabled.post("/market/v2/event-research", headers=op_headers, json=payload0).status_code, 404)
            self.assertEqual(disabled.get("/market/v2/event-research", headers=op_headers, params=query).status_code, 404)

        # 2. Delayed specialist reader proves 202 returns durable identity BEFORE specialists finish,
        #    and that single request reaches publication without further commands once released.
        entered_specialist = threading.Event()
        release_specialist = threading.Event()

        class DelayedSpecialistReader(MockReader):
            async def read(self, question: Question, *, objection: str | None):
                entered_specialist.set()
                while not release_specialist.is_set():
                    await asyncio.sleep(0.01)
                return await super().read(question, objection=objection)

        with self._api_client(enabled=True, reader=DelayedSpecialistReader()) as client:
            # Unauthenticated -> 401, viewer -> 403
            self.assertEqual(client.post("/market/v2/event-research", json=payload0).status_code, 401)
            self.assertEqual(client.get("/market/v2/event-research", params=query).status_code, 401)
            self.assertEqual(client.post("/market/v2/event-research", headers=vw_headers, json=payload0).status_code, 403)
            self.assertEqual(client.get("/market/v2/event-research", headers=vw_headers, params=query).status_code, 403)

            started = client.post("/market/v2/event-research", headers=op_headers, json=payload0)
            self.assertEqual(started.status_code, 202, started.text)
            start_body = started.json()
            self.assertEqual(start_body["run_id"], "api-conn-31")
            self.assertEqual(start_body["link_digest"], w0.link_digest())
            self.assertEqual(start_body["window_digest"], w0.window_digest())
            self.assertFalse(start_body["ready"])
            self.assertFalse(start_body["idempotent_replay"])

            self.assertTrue(entered_specialist.wait(timeout=5.0))
            try:
                in_progress = client.get("/market/v2/event-research", headers=op_headers, params=query)
                self.assertEqual(in_progress.status_code, 200, in_progress.text)
                self.assertFalse(in_progress.json()["ready"])
                self.assertIsNone(in_progress.json()["error"])
            finally:
                release_specialist.set()
            deadline = time.monotonic() + 10.0
            final_status = None
            while time.monotonic() < deadline:
                polled = client.get("/market/v2/event-research", headers=op_headers, params=query)
                self.assertEqual(polled.status_code, 200, polled.text)
                body = polled.json()
                if body["ready"]:
                    final_status = body
                    break
                time.sleep(0.05)

            self.assertIsNotNone(final_status)
            self.assertEqual(final_status["stage"], "published")
            self.assertEqual(final_status["next_window"], 1)
            self.assertEqual(len(final_status["windows"]), 1)
            self.assertIsNotNone(final_status["windows"][0]["assessment_id"])
            self.assertEqual(final_status["windows"][0]["sector_effect_direction"], "headwind")

            # Viewer /status also reflects ready=True and non-executable book.next_step=None.
            v_status = client.get("/market/v2/status", headers=vw_headers, params={"run_id": "api-conn-31"})
            self.assertEqual(v_status.status_code, 200, v_status.text)
            self.assertTrue(v_status.json()["ready"])
            self.assertIsNone(v_status.json()["book"]["next_step"])
            self.assertEqual(
                v_status.json()["event_research"]["assessment_ids"],
                [final_status["windows"][0]["assessment_id"]],
            )

            # Identical retry returns terminal published receipt with idempotent_replay=True.
            retried = client.post("/market/v2/event-research", headers=op_headers, json=payload0)
            self.assertEqual(retried.status_code, 202, retried.text)
            self.assertTrue(retried.json()["ready"])
            self.assertTrue(retried.json()["idempotent_replay"])
            self.assertEqual(retried.json()["assessment_id"], final_status["windows"][0]["assessment_id"])

            # Connected run CANNOT be advanced as a paper book and CANNOT be hijacked by /market/v2/start!
            adv_resp = client.post(
                "/market/v2/advance",
                headers=op_headers,
                json={"request": w0.request.model_dump(mode="json"), "step": 0, "generation": 0},
            )
            self.assertEqual(adv_resp.status_code, 409, adv_resp.text)
            hijack_resp = client.post(
                "/market/v2/start",
                headers=op_headers,
                json=w0.request.model_dump(mode="json"),
            )
            self.assertEqual(hijack_resp.status_code, 409, hijack_resp.text)

            # Advance window 1 via API and confirm ordinary /market/v2/start and /market/v2/replay remain unchanged!
            w1_resp = client.post("/market/v2/event-research", headers=op_headers, json=w1.model_dump(mode="json"))
            self.assertEqual(w1_resp.status_code, 202, w1_resp.text)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                st1 = client.get("/market/v2/event-research", headers=op_headers, params=query).json()
                if st1["latest_window"] == 1 and st1["ready"]:
                    break
                time.sleep(0.05)
            self.assertEqual((st1["latest_window"], st1["stage"], st1["next_window"]), (1, "published", 2))

            ord_req = w0.request.model_copy(update={"run_id": "ordinary-start-31", "book_id": "ord-book"})
            ord_start = client.post("/market/v2/start", headers=op_headers, json=ord_req.model_dump(mode="json"))
            self.assertEqual(ord_start.status_code, 202, ord_start.text)
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                ord_st = client.get("/market/v2/status", headers=vw_headers, params={"run_id": "ordinary-start-31"}).json()
                if ord_st["ready"]:
                    break
                time.sleep(0.05)
            self.assertTrue(ord_st["ready"])
            self.assertNotIn("event_research", ord_st)
            self.assertEqual(
                client.post(
                    "/market/v2/advance",
                    headers=op_headers,
                    json={"request": ord_req.model_dump(mode="json"), "step": 0, "generation": 0},
                ).status_code,
                200,
            )

            rep_resp = client.post(
                "/market/v2/replay",
                headers=op_headers,
                json={"experiment_id": "demo", "book_id": "paper", "replay_id": "manual-31", "action": "step", "step": 0, "generation": 0},
            )
            self.assertEqual(rep_resp.status_code, 200, rep_resp.text)
            self.assertEqual(rep_resp.json()["history"][0]["kind"], "plan")


class ConnectedControlRecoveryTests(_ConnectedRoleDatabase):
    def _create_app(self, *, reader: MockReader | None = None):
        from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app

        return create_market_app(
            token="operator-secret",
            viewer_token="viewer-secret",
            supervised_dsn=self.checkpoint_dsn,
            reader_dsn=self.reader_dsn,
            replay_dsn=self.ingest_dsn,
            reader=reader,
        )

    def test_interruption_after_specialist_completion_fences_stale_publish_and_resumes_only_publication(self):
        from fastapi.testclient import TestClient
        import threading
        import time

        op_headers = {"Authorization": "Bearer operator-secret"}
        w0 = self._make_request("ctrl-post-spec-32", window=0)
        query = {"experiment_id": "demo", "book_id": "paper", "run_id": "ctrl-post-spec-32"}
        reached_pre_publish = threading.Event()
        release_stale_worker = threading.Event()
        initial_reader = _CountingReader()

        app1 = self._create_app(reader=initial_reader)

        def hold_before_advisory() -> None:
            reached_pre_publish.set()
            release_stale_worker.wait(timeout=5.0)

        app1.state.manual_runs.before_advisory_commit = hold_before_advisory

        with TestClient(app1) as client1:
            try:
                resp = client1.post("/market/v2/event-research", headers=op_headers, json=w0.model_dump(mode="json"))
                self.assertEqual(resp.status_code, 202, resp.text)
                self.assertTrue(reached_pre_publish.wait(timeout=10.0))
                reads_at_specialist_done = initial_reader.read_count
                self.assertGreater(reads_at_specialist_done, 0)

                # Specialist verdict is committed, advisory is not yet committed.
                saved_step = ResearchLog(self.reader_dsn, w0.request).load()
                self.assertIsNotNone(saved_step)
                self.assertEqual(saved_step.stage, "challenged")
                self.assertTrue(saved_step.estimates)
                original_deadline = saved_step.deadline
                self.assertEqual(
                    self.conn.execute(
                        "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = 'ctrl-post-spec-32'"
                    ).fetchone(),
                    (0,),
                )

                # Operator pauses (gen 0 -> 1); connected replay_controls also advances to paused!
                paused = client1.post(
                    "/market/v2/pause",
                    headers=op_headers,
                    json={"request": w0.request.model_dump(mode="json"), "generation": 0},
                )
                self.assertEqual(paused.status_code, 200, paused.text)
                self.assertEqual((paused.json()["generation"], paused.json()["state"]), (1, "paused"))
                self.assertEqual(
                    self.conn.execute(
                        "SELECT generation, state FROM research_v1.replay_controls WHERE scope_id = %s ORDER BY generation DESC LIMIT 1",
                        (w0.replay_scope.scope_id,),
                    ).fetchone(),
                    (1, "paused"),
                )
            finally:
                release_stale_worker.set()

        # Stale generation-0 worker exited without committing an advisory or published receipt!
        self.assertEqual(
            self.conn.execute(
                "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = 'ctrl-post-spec-32'"
            ).fetchone(),
            (0,),
        )

        # Simulate process restart with a reader that forbids ANY specialist call:
        # 1) Startup performs zero automatic work; 2) Explicit resume publishes advisory with zero specialist calls!
        class ForbidSpecialistReader(MockReader):
            async def read(self, question: Question, *, objection: str | None):
                raise AssertionError("Completed specialist work must not re-run on resume!")

        app2 = self._create_app(reader=ForbidSpecialistReader())
        with TestClient(app2) as client2:
            idle_status = client2.get("/market/v2/event-research", headers=op_headers, params=query).json()
            self.assertFalse(idle_status["ready"])
            self.assertEqual((idle_status["control"], idle_status["generation"]), ("paused", 1))
            self.assertEqual(
                self.conn.execute(
                    "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = 'ctrl-post-spec-32'"
                ).fetchone(),
                (0,),
            )

            resumed = client2.post(
                "/market/v2/resume",
                headers=op_headers,
                json={"request": w0.request.model_dump(mode="json"), "generation": 1},
            )
            self.assertEqual(resumed.status_code, 200, resumed.text)
            self.assertEqual((resumed.json()["generation"], resumed.json()["state"]), (2, "running"))

            deadline = time.monotonic() + 10.0
            final_status = None
            while time.monotonic() < deadline:
                st = client2.get("/market/v2/event-research", headers=op_headers, params=query).json()
                if st["ready"]:
                    final_status = st
                    break
                time.sleep(0.05)

            self.assertIsNotNone(final_status)
            self.assertEqual((final_status["stage"], final_status["generation"]), ("published", 2))
            self.assertIsNotNone(final_status["windows"][0]["assessment_id"])
            after_step = ResearchLog(self.reader_dsn, w0.request).load()
            self.assertEqual(after_step.deadline, original_deadline)
            self.assertEqual(
                self.conn.execute(
                    "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = 'ctrl-post-spec-32'"
                ).fetchone(),
                (1,),
            )

    def test_late_reply_during_recheck_preserves_deadline_and_recheck_budget_and_cancel_is_terminal(self):
        from fastapi.testclient import TestClient
        import threading
        import time

        op_headers = {"Authorization": "Bearer operator-secret"}
        w0 = self._make_request("ctrl-recheck-32", window=0)
        query = {"experiment_id": "demo", "book_id": "paper", "run_id": "ctrl-recheck-32"}
        in_recheck = threading.Event()
        release_recheck = threading.Event()

        class LateRecheckReader(MockReader):
            async def read(self, question: Question, *, objection: str | None):
                res = await super().read(question, objection=objection)
                if (question.subject, question.role, objection) == ("B", "company_ownership", None):
                    return res.model_copy(update={"claims": ()})
                if objection is not None:
                    in_recheck.set()
                    while not release_recheck.is_set():
                        await asyncio.sleep(0.01)
                return res

        with TestClient(self._create_app(reader=LateRecheckReader())) as client1:
            try:
                self.assertEqual(
                    client1.post("/market/v2/event-research", headers=op_headers, json=w0.model_dump(mode="json")).status_code,
                    202,
                )
                self.assertTrue(in_recheck.wait(timeout=10.0))
                # Pause while sole recheck is in flight!
                self.assertEqual(
                    client1.post(
                        "/market/v2/pause",
                        headers=op_headers,
                        json={"request": w0.request.model_dump(mode="json"), "generation": 0},
                    ).status_code,
                    200,
                )
            finally:
                release_recheck.set()

        # Verify recheck=1 and original deadline were preserved and late attempt-2 packet was rejected!
        mid_step = ResearchLog(self.reader_dsn, w0.request).load()
        self.assertIsNotNone(mid_step)
        self.assertEqual((mid_step.stage, mid_step.rechecks, mid_step.estimates), ("challenged", 1, ()))
        original_deadline = mid_step.deadline
        self.assertFalse(any(p.attempt == 2 for p in mid_step.attempts))

        # Restart app: no startup work; explicit resume via /market/v2/resume preserves rechecks=1 & deadline and blocks!
        with TestClient(self._create_app(reader=MockReader())) as client2:
            idle = client2.get("/market/v2/event-research", headers=op_headers, params=query).json()
            self.assertFalse(idle["ready"])
            self.assertEqual(
                client2.post(
                    "/market/v2/resume",
                    headers=op_headers,
                    json={"request": w0.request.model_dump(mode="json"), "generation": 1},
                ).status_code,
                200,
            )
            deadline = time.monotonic() + 10.0
            done_st = None
            while time.monotonic() < deadline:
                st = client2.get("/market/v2/event-research", headers=op_headers, params=query).json()
                if st["ready"]:
                    done_st = st
                    break
                time.sleep(0.05)
            self.assertIsNotNone(done_st)
            self.assertEqual(done_st["stage"], "blocked")
            blocked_step = ResearchLog(self.reader_dsn, w0.request).load()
            self.assertEqual((blocked_step.stage, blocked_step.rechecks, blocked_step.deadline), ("blocked", 1, original_deadline))
            self.assertEqual(
                self.conn.execute(
                    "SELECT count(*) FROM research_v1.advisory_assessments WHERE run_id = 'ctrl-recheck-32'"
                ).fetchone(),
                (0,),
            )

        # Terminal cancellation after window 0 preserves morning receipts/advisory and blocks any further work!
        c_w0 = self._make_request("ctrl-cancel-32", window=0)
        c_w1 = self._make_request("ctrl-cancel-32", window=1)
        c_query = {"experiment_id": "demo", "book_id": "paper", "run_id": "ctrl-cancel-32"}
        with TestClient(self._create_app(reader=MockReader())) as client3:
            self.assertEqual(
                client3.post("/market/v2/event-research", headers=op_headers, json=c_w0.model_dump(mode="json")).status_code,
                202,
            )
            deadline = time.monotonic() + 10.0
            while time.monotonic() < deadline:
                c_st = client3.get("/market/v2/event-research", headers=op_headers, params=c_query).json()
                if c_st["ready"]:
                    break
                time.sleep(0.05)
            self.assertEqual(c_st["stage"], "published")
            morning_assessment_id = c_st["windows"][0]["assessment_id"]

            cancelled = client3.post(
                "/market/v2/cancel",
                headers=op_headers,
                json={"request": c_w0.request.model_dump(mode="json"), "generation": 0},
            )
            self.assertEqual(cancelled.status_code, 200, cancelled.text)
            self.assertEqual((cancelled.json()["generation"], cancelled.json()["state"]), (1, "cancelled"))

            # Subsequent pause, resume, or window 1 start all return 409, while window 0 receipt/advisory stay intact!
            self.assertEqual(
                client3.post(
                    "/market/v2/resume",
                    headers=op_headers,
                    json={"request": c_w0.request.model_dump(mode="json"), "generation": 1},
                ).status_code,
                409,
            )
            self.assertEqual(
                client3.post("/market/v2/event-research", headers=op_headers, json=c_w1.model_dump(mode="json")).status_code,
                409,
            )
            after_cancel = client3.get("/market/v2/event-research", headers=op_headers, params=c_query).json()
            self.assertEqual(after_cancel["control"], "cancelled")
            self.assertIsNone(after_cancel["next_window"])
            self.assertEqual(after_cancel["windows"][0]["assessment_id"], morning_assessment_id)


class ConnectedInvestorRelayTimelineTests(_ConnectedRoleDatabase):
    def test_sanitized_investor_timeline_at_1131_without_portfolio_step_excludes_earlier_and_prevents_leaks(self):
        from fastapi.testclient import TestClient
        from unittest.mock import patch
        from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app
        from agentic_trading_lab.investor_relay import create_viewer_relay

        # Seed a raw DB passage (< 09:00 IST) so freeze_research pulls a DB-... excerpt;
        # verify its raw text NEVER leaks through investor_summary or create_viewer_relay!
        raw_secret_passage = "RAW_PRIVATE_VAULT_PASSAGE_DO_NOT_LEAK fuel currency exchange flow"
        pre_ts = at("08:15")
        doc_id = self.conn.execute(
            """
            INSERT INTO research_v1.evidence_documents (
                batch_id, scope, data_class, evidence_id, revision_id,
                evidence_type, issuer_id, trading_horizon, scope_level, granularity,
                source_path, title, document_sha256, publication_status, access_roles,
                published_at, received_at, available_from, requires_settlement
            ) VALUES (
                'candidate-market-17', 'shared_fixture', 'fictional', 'priv-doc-1', 'priv-rev-1',
                'note', 'B', 'next_session', 'issuer', 'analyst_note',
                '/run/private/secret.md', 'Internal note', repeat('d', 64), 'approved',
                ARRAY['researcher', 'analyst', 'critic'],
                %s, %s, %s, false
            ) RETURNING document_id
            """,
            (pre_ts, pre_ts, pre_ts),
        ).fetchone()[0]
        self.conn.execute(
            """
            INSERT INTO research_v1.evidence_passages (
                document_id, passage_id, heading, passage, synthetic_embedding, vector_version
            ) VALUES (%s, 'p-secret', 'Internal Note', %s, '[1,0,0]'::public.vector, 'd1-synthetic-v1')
            """,
            (doc_id, raw_secret_passage),
        )

        # Execute 3-window connected run (09:00, 09:01, 11:31 IST) with ZERO portfolio steps,
        # plus a sibling connected run in the same (experiment_id, book_id) under opposite scenario.
        for idx in range(3):
            out = self._run_connected_via_exec("inv-conn-33", window=idx, scenario_id=OIL_SCENARIO_ID)
            self.assertEqual(out.status, "published")
        sib_out = self._run_connected_via_exec("sibling-conn-33", window=0, scenario_id=OIL_DECLINE_SCENARIO_ID)
        self.assertEqual(sib_out.status, "published")

        self.assertEqual(
            self.conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(),
            (0,),
        )

        class ForbidRefreshReader(MockReader):
            async def read(self, question: Question, *, objection: str | None):
                raise AssertionError("Dashboard refresh must never invoke reader!")

        api_app = create_market_app(
            token="operator-secret",
            viewer_token="viewer-secret",
            supervised_dsn=self.checkpoint_dsn,
            reader_dsn=self.reader_dsn,
            replay_dsn=self.ingest_dsn,
            reader=ForbidRefreshReader(),
        )

        def table_counts() -> tuple:
            return tuple(
                self.conn.execute(f"SELECT count(*) FROM research_v1.{tbl}").fetchone()[0]
                for tbl in (
                    "runs", "frozen_runs", "run_checkpoints", "research_packets",
                    "connected_run_links", "connected_stage_receipts", "advisory_assessments",
                    "market_events", "event_work", "portfolio_steps", "decisions",
                )
            )

        counts_before = table_counts()

        with TestClient(api_app) as api_client:
            def forward(url, *, params, headers, **kwargs):
                self.assertIn(
                    url,
                    (
                        "http://node-red:1880/market/v2/investor/runs",
                        "http://node-red:1880/market/v2/investor/summary",
                    ),
                )
                self.assertEqual(headers, {"Authorization": "Bearer viewer-secret"})
                local_path = url.replace("http://node-red:1880", "")
                reply = api_client.get(local_path, params=params, headers=headers)
                reply.headers["x-market-flow"] = "offline"
                return reply

            with TestClient(create_viewer_relay(), base_url="http://127.0.0.1") as relay, \
                    patch("pathlib.Path.read_text", return_value="viewer-secret"), \
                    patch("agentic_trading_lab.investor_relay.httpx.get", side_effect=forward):
                # Relay denies non-GET mutations!
                self.assertEqual(relay.post("/api/investor/summary").status_code, 405)

                runs_resp = relay.get("/api/investor/runs", params={"experiment_id": "demo", "book_id": "paper"})
                self.assertEqual(runs_resp.status_code, 200, runs_resp.text)
                runs_by_id = {r["run_id"]: r for r in runs_resp.json()["runs"]}
                self.assertIn("inv-conn-33", runs_by_id)
                self.assertEqual(
                    runs_by_id["inv-conn-33"]["checkpoints"],
                    [
                        "2026-12-17T09:00:00+05:30",
                        "2026-12-17T09:01:00+05:30",
                        "2026-12-17T11:31:00+05:30",
                    ],
                )

                # 1) 11:31 IST view succeeds WITHOUT a portfolio step!
                r_1131 = relay.get(
                    "/api/investor/summary",
                    params={
                        "experiment_id": "demo",
                        "book_id": "paper",
                        "run_id": "inv-conn-33",
                        "as_of": "2026-12-17T11:31:00+05:30",
                    },
                )
                self.assertEqual(r_1131.status_code, 200, r_1131.text)
                s_1131 = r_1131.json()
                self.assertEqual(s_1131["history"], [])
                ev_1131 = s_1131["event_research"]
                self.assertIsNotNone(ev_1131)
                self.assertEqual(ev_1131["event_scenario_id"], OIL_SCENARIO_ID)
                self.assertEqual(ev_1131["reader_label"], "Offline mock reader (fictional)")
                self.assertEqual(ev_1131["policy_status"], "shadow_advisory_only")
                self.assertEqual((ev_1131["selected_window"], ev_1131["stage"], ev_1131["critic_outcome"]), (2, "published", "passed"))
                self.assertEqual([w["window"] for w in ev_1131["windows"]], [0, 1, 2])
                self.assertEqual([w["revision"] for w in ev_1131["windows"]], [1, 2, 3])
                self.assertEqual([w["supersedes_revision"] for w in ev_1131["windows"]], [None, 1, 2])
                self.assertEqual([w["sector_direction"] for w in ev_1131["windows"]], ["headwind", "neutral", "tailwind"])
                self.assertTrue(ev_1131["windows"][2]["outlook_reversed"])
                self.assertTrue(len(ev_1131["affected_companies"]) > 0)

                # 2) Earlier 09:00 and 09:01 views strictly exclude later windows/reversals!
                r_0900 = relay.get(
                    "/api/investor/summary",
                    params={
                        "experiment_id": "demo",
                        "book_id": "paper",
                        "run_id": "inv-conn-33",
                        "as_of": "2026-12-17T09:00:00+05:30",
                    },
                )
                self.assertEqual(r_0900.status_code, 200, r_0900.text)
                s_0900 = r_0900.json()
                ev_0900 = s_0900["event_research"]
                self.assertEqual([w["window"] for w in ev_0900["windows"]], [0])
                self.assertEqual(ev_0900["windows"][0]["sector_direction"], "headwind")
                self.assertFalse(ev_0900["windows"][0]["outlook_reversed"])
                self.assertNotIn("11:31", r_0900.text)

                r_0901 = relay.get(
                    "/api/investor/summary",
                    params={
                        "experiment_id": "demo",
                        "book_id": "paper",
                        "run_id": "inv-conn-33",
                        "as_of": "2026-12-17T09:01:00+05:30",
                    },
                )
                self.assertEqual(r_0901.status_code, 200, r_0901.text)
                self.assertEqual([w["window"] for w in r_0901.json()["event_research"]["windows"]], [0, 1])
                for company in r_0901.json()["ai_research"]["companies"]:
                    if company["code"] in ("A", "B", "C"):
                        self.assertEqual(company["direction"], "neutral")

                # 3) No cross-run or raw evidence / credential / path leakage!
                for resp in (r_0900, r_0901, r_1131):
                    for forbidden in (
                        "RAW_PRIVATE_VAULT_PASSAGE_DO_NOT_LEAK",
                        "Fuel hedges",
                        "Bookings recovered but ticket discounts",
                        "sibling-conn-33",
                        OIL_DECLINE_SCENARIO_ID,
                        "evidence_quote",
                        "request_hash",
                        "authorization_id",
                        "viewer-secret",
                        "operator-secret",
                        "/run/",
                    ):
                        self.assertNotIn(forbidden, resp.text)

                # 4) Repeated refresh performs zero work and zero writes!
                self.assertEqual(
                    relay.get(
                        "/api/investor/summary",
                        params={
                            "experiment_id": "demo",
                            "book_id": "paper",
                            "run_id": "inv-conn-33",
                            "as_of": "2026-12-17T11:31:00+05:30",
                        },
                    ).json(),
                    s_1131,
                )

        self.assertEqual(table_counts(), counts_before)

    def _run_connected_via_exec(self, run_id: str, *, window: int, scenario_id: str) -> ConnectedWindowOutcome:
        req = self._make_request(run_id, window=window, scenario_id=scenario_id)
        return run_connected_window(
            req,
            checkpoint_dsn=self.checkpoint_dsn,
            ingest_dsn=self.ingest_dsn,
            reader_dsn=self.reader_dsn,
        )




