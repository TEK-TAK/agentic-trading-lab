"""Task 9.1: Complete end-to-end fictional journey rehearsal in a fresh isolated project."""

import asyncio
from contextlib import closing
from datetime import date, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
import httpx
from mlflow.exceptions import MlflowException
from mlflow.tracking import MlflowClient
import psycopg
from psycopg import sql

from agentic_trading_lab.advisory_findings import append_advisory_assessment, build_advisory_assessment
from agentic_trading_lab.connected_market import create_fixture_market_app as create_market_app
from agentic_trading_lab.error_drift import (
    DriftRuleConfig,
    OutcomeObservation,
    analyze_recurring_errors,
    save_drift_report,
)
from agentic_trading_lab.evaluation import evaluate_trial
from agentic_trading_lab.exposure_graph import EventShock, HeldPosition, RelationshipPack, explain_event_exposure
from agentic_trading_lab.fictional_market import PORTFOLIOS, SESSIONS, market_day
from agentic_trading_lab.fundamental_features import FundamentalMacroPack
from agentic_trading_lab.investor_relay import create_viewer_relay
from agentic_trading_lab.market import market_digest, scan_market, screen_market
from agentic_trading_lab.market_snapshot import FictionalMarket, read_snapshot
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab import multi_position
from agentic_trading_lab.portfolio import CLOCK
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import ResearchLog, book_policy, research_run
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.rust_accel import RUST_ACCEL_AVAILABLE, assess_charges_python
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab import tracking_exports
from agentic_trading_lab.trial_store import DriftReview, record_drift_review, register_trial
from agentic_trading_lab.walk_forward import BookRef, TrialPlan

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "fixtures" / "research-to-paper"


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class IntegratedFictionalJourneyTests(unittest.TestCase):
    def setUp(self):
        # Block all external TCP/UDP socket connections throughout the rehearsal
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("External network traffic forbidden")))
        socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"journey_91_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(
                owner.execute(
                    "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
                ).fetchone(),
                ("r2p-migration-test", "", True),
            )
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                owner.execute(sql.SQL(
                    "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) "
                    "THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$"
                ).format(sql.Literal(role), sql.Identifier(role)))

        self.owner_dsn = f"{socket} dbname={self.db_name}"
        applied = migrate_research_database(self.owner_dsn)
        self.assertEqual(len(applied), 24)
        access_sql = (ROOT / "scripts" / "supervised-access.sql").read_text().replace(
            "\\set ON_ERROR_STOP on\n", ""
        ).replace(
            "current_setting('cluster_name') <> 'r2p-supervised-test'",
            "current_setting('cluster_name') <> 'r2p-migration-test'",
        ).replace(
            "current_database() <> 'postgres'", f"current_database() <> '{self.db_name}'"
        ).replace(
            "current_user <> 'postgres'", "current_user <> 'www-data'"
        ).replace(
            "ON DATABASE postgres", f"ON DATABASE {self.db_name}"
        ).replace(
            "IN DATABASE postgres", f"IN DATABASE {self.db_name}"
        )
        with psycopg.connect(self.owner_dsn, autocommit=True) as conn:
            conn.execute(access_sql)

    def role_dsn(self, role: str) -> str:
        return f"{self.owner_dsn} options='-c role={role}'"

    def test_complete_fictional_journey_replay_investigate_simulate_score_recover_and_six_views(self):
        # 1. Verify all 27 legacy D0/Stage-1 portable scanner receipts remain unchanged
        receipts_seen = 0
        for session in SESSIONS:
            day_obj = market_day(session)
            for mkt in ("BOTH", "NSE", "BSE"):
                for port_name, policy_obj in PORTFOLIOS.items():
                    decision = scan_market(day_obj, mkt, policy_obj)
                    self.assertEqual(len(decision.decision_id), 64)
                    receipts_seen += 1
        self.assertEqual(receipts_seen, 27)
        p1_fixture = json.loads((EXAMPLES / "predecision-v1.json").read_text())
        scan_17 = scan_market(market_day("2026-12-17"), "BOTH", PORTFOLIOS["standard"])
        self.assertEqual(scan_17.snapshot_hash, p1_fixture["expected"]["snapshot_hash"])
        self.assertEqual(scan_17.decision_id, p1_fixture["expected"]["decision_id"])

        # 2. Boot isolated supervised API (replay='oil-fx.v1') + read-only viewer relay with zero external I/O
        op_headers = {"Authorization": "Bearer op-token-91"}
        vw_headers = {"Authorization": "Bearer vw-token-91"}
        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1"}):
            api_app = create_market_app(
                token="op-token-91",
                viewer_token="vw-token-91",
                supervised_dsn=self.role_dsn("r2p_checkpoint"),
                reader_dsn=self.role_dsn("r2p_reader"),
                replay_dsn=self.role_dsn("r2p_ingest"),
            )

        relationships = RelationshipPack.model_validate_json((EXAMPLES / "exposure-relationships-v1.json").read_bytes())
        fundamentals = FundamentalMacroPack.model_validate_json((EXAMPLES / "fundamentals-macro-v1.json").read_bytes())

        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1", "MLFLOW_ALLOW_FILE_STORE": "true", "MLFLOW_ENABLE_TELEMETRY": "false"}), \
                TestClient(api_app) as api_client, TemporaryDirectory() as ml_dir:
            ml_client = MlflowClient(tracking_uri=f"file://{Path(ml_dir) / 'mlruns'}")

            # 3. Step the oil & FX shock via /market/v2/replay (09:00 -> 09:01 -> 11:31) and verify viewer 403 + zero duplicates
            replay_scope = {"experiment_id": "journey-exp", "book_id": "single", "replay_id": "morning-shock"}
            self.assertEqual(
                api_client.post("/market/v2/replay", headers=vw_headers, json={**replay_scope, "action": "step", "step": 0, "generation": 0}).status_code,
                403,
            )
            for s_idx in (0, 1, 2):
                res = api_client.post(
                    "/market/v2/replay",
                    headers=op_headers,
                    json={**replay_scope, "action": "step", "step": s_idx, "generation": 0},
                )
                self.assertEqual(res.status_code, 200, res.text)
            # Idempotent repeat of step 2 must NOT create duplicate market_events or replay_steps!
            dup_res = api_client.post(
                "/market/v2/replay",
                headers=op_headers,
                json={**replay_scope, "action": "step", "step": 2, "generation": 0},
            )
            self.assertEqual(dup_res.status_code, 200)
            hist = dup_res.json()["history"]
            self.assertEqual(len(hist), 3)
            self.assertEqual([h["kind"] for h in hist], ["plan", "advisory", "advisory"])
            self.assertEqual(hist[0]["decision_id"], hist[1]["decision_id"])
            self.assertEqual(hist[0]["decision_id"], hist[2]["decision_id"])
            self.assertEqual(len({h["snapshot_id"] for h in hist}), 3)
            with psycopg.connect(self.role_dsn("r2p_reader")) as r_conn:
                self.assertEqual(r_conn.execute("SELECT count(*) FROM research_v1.market_events").fetchone(), (5,))
                self.assertEqual(r_conn.execute("SELECT count(*) FROM research_v1.replay_steps").fetchone(), (3,))

            # 4. Register walk-forward TrialPlan before running incumbent & challenger single-position books
            plan = TrialPlan.model_validate_json((EXAMPLES / "evaluation-plan.json").read_bytes()).model_copy(update={
                "trial_id": "journey-wf-91",
                "incumbent": BookRef(experiment_id="journey-inc", book_id="single"),
                "challenger": BookRef(experiment_id="journey-exp", book_id="single"),
                "candidate": "lightgbm-sigmoid-v1",
                "shadow_feature_family": "exposure_graph_v1",
            })
            register_trial(self.role_dsn("r2p_trial"), plan)

            # 5. Investigate & simulate all sessions (17, 18, 21 + 22 exit-only) and verify legacy book history balances
            pending_exports_seen: list[tuple[str, str]] = []
            for b_ref in (plan.incumbent, plan.challenger):
                for idx, sess in enumerate(SESSIONS):
                    req = ResearchRunRequest(
                        version="r2p.v1",
                        experiment_id=b_ref.experiment_id,
                        book_id=b_ref.book_id,
                        run_id=f"{b_ref.experiment_id}-{sess[-2:]}",
                        market="BOTH",
                        session=sess,
                        horizon="next_session",
                        batch_id=f"candidate-market-{sess[-2:]}",
                        policy_version="fictional-long-only-v1",
                    )
                    asyncio.run(research_run(
                        req,
                        port=FictionalMarket(req.session), reader=MockReader(),
                        reader_dsn=self.role_dsn("r2p_reader"),
                        checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
                    ))
                    # Idempotent repeat of research_run produces zero duplicate packets
                    asyncio.run(research_run(
                        req,
                        reader_dsn=self.role_dsn("r2p_reader"),
                        checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
                    ))
                    if b_ref == plan.challenger and sess in ("2026-12-17", "2026-12-18"):
                        loaded = ResearchLog(self.role_dsn("r2p_reader"), req).load()
                        snap = read_snapshot(req, FictionalMarket(sess), at=req.cutoff, policy=book_policy(req.policy_version))
                        shock = EventShock(
                            factor_id="oil" if sess == "2026-12-17" else "usdinr",
                            direction="up",
                            magnitude_pct=7.5 if sess == "2026-12-17" else 1.2,
                            source_id="fixture-statistics",
                            event_id=f"j-shock-{sess[-2:]}",
                            revision=1,
                            published_at=req.cutoff - timedelta(minutes=15),
                            received_at=req.cutoff - timedelta(minutes=15),
                            available_from=req.cutoff - timedelta(minutes=15),
                        )
                        exp_rep = explain_event_exposure(
                            snap,
                            relationships=relationships,
                            shock=shock,
                            fundamentals_pack=fundamentals,
                            holdings=(HeldPosition(code="B", venue="NSE", shares=12),) if sess == "2026-12-18" else (),
                        )
                        adv = build_advisory_assessment(loaded.run, exposure_report=exp_rep)
                        _, st1 = append_advisory_assessment(self.role_dsn("r2p_checkpoint"), adv)
                        _, st2 = append_advisory_assessment(self.role_dsn("r2p_checkpoint"), adv)
                        self.assertEqual((st1, st2), ("inserted", "duplicate"))

                    step_end = len(CLOCK) if sess == SESSIONS[-1] else 2 * idx + 2
                    for st in range(2 * idx, step_end):
                        saved = advance_book(
                            self.role_dsn("r2p_checkpoint"),
                            AdvanceRequest(request=req, generation=0, step=st),
                            reader_dsn=self.role_dsn("r2p_reader"),
                        )
                        # Idempotent repeat of advance_book produces zero duplicate steps/fills
                        saved_repeat = advance_book(
                            self.role_dsn("r2p_checkpoint"),
                            AdvanceRequest(request=req, generation=0, step=st),
                            reader_dsn=self.role_dsn("r2p_reader"),
                        )
                        self.assertEqual(saved, saved_repeat)
                        if b_ref == plan.challenger and saved.get("pending_export_id"):
                            prev_sess = SESSIONS[idx - 1]
                            pending_exports_seen.append((f"{b_ref.experiment_id}-{prev_sess[-2:]}", saved["pending_export_id"]))
                        if b_ref == plan.challenger and st == 1:
                            self.assertEqual((saved["cash"], saved["shares"]), ("93991.00", 12))
                        if b_ref == plan.challenger and st == 3:
                            self.assertEqual((saved["cash"], saved["unsettled"], saved["shares"]), ("90087.00", "6051.00", 39))

            # 6. Verify exact fee strings WITH compiled Rust extension vs WITHOUT (pure Python fallback) across multi_position_v1!
            self.assertTrue(RUST_ACCEL_AVAILABLE, "Expected compiled atl_rust_core in worker image")
            fee_traces: dict[str, list[tuple[str, str, list[tuple[str, str]]]]] = {}
            for mode_name, use_py in (("rust", False), ("python_fallback", True)):
                trace: list[tuple[str, str, list[tuple[str, str]]]] = []
                ctx = (
                    patch.object(multi_position, "_assess_charges_accel", side_effect=assess_charges_python)
                    if use_py else patch.dict(os.environ, {})
                )
                with ctx:
                    for idx, sess in enumerate(SESSIONS):
                        mp_req = ResearchRunRequest(
                            version="r2p.v1",
                            experiment_id=f"mp-{mode_name}",
                            book_id="pair",
                            run_id=f"mp-{mode_name}-{sess[-2:]}",
                            market="BOTH",
                            session=sess,
                            horizon="next_session",
                            batch_id=f"candidate-market-{sess[-2:]}",
                            policy_version="multi_position_v1",
                        )
                        asyncio.run(research_run(
                            mp_req,
                            port=FictionalMarket(mp_req.session), reader=MockReader(),
                            reader_dsn=self.role_dsn("r2p_reader"),
                            checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
                        ))
                        step_end = len(CLOCK) if sess == SESSIONS[-1] else 2 * idx + 2
                        for st in range(2 * idx, step_end):
                            mp_saved = advance_book(
                                self.role_dsn("r2p_checkpoint"),
                                AdvanceRequest(request=mp_req, generation=0, step=st),
                                reader_dsn=self.role_dsn("r2p_reader"),
                            )
                            fill_fees = [(f["code"], f["charges"]) for f in mp_saved["fills"]]
                            trace.append((mp_saved["cash"], mp_saved["fees"], fill_fees))
                fee_traces[mode_name] = trace
            self.assertEqual(fee_traces["rust"], fee_traces["python_fallback"])
            self.assertTrue(any(len(fills) > 0 for _, _, fills in fee_traces["rust"]))

            # 7. Score walk-forward trial, emit drift draft, and record verified human review via r2p_review
            eval_res = evaluate_trial(self.role_dsn("r2p_trial"), plan.trial_id, relationships=relationships)
            self.assertEqual(eval_res["verdict"], "engineering only")
            with psycopg.connect(self.role_dsn("r2p_reader")) as r_conn:
                dec_id, rev_id = r_conn.execute("""
                    SELECT decision_id, review_id FROM research_v1.reviews
                    WHERE experiment_id = 'journey-exp' AND book_id = 'single'
                    ORDER BY decision_id ASC LIMIT 1
                """).fetchone()
            settled_18 = session_cutoff_ist("2026-12-18", "09:16")
            obs = [
                OutcomeObservation(
                    session=date.fromisoformat(d_s),
                    code=c_s,
                    issuer="Aster Air" if c_s == "A" else "Baywing",
                    sector="Passenger airlines",
                    regime="volatile",
                    decision_id=dec_id if d_s == "2026-12-17" else market_digest(("jd", d_s, c_s)),
                    review_id=rev_id if d_s == "2026-12-17" else market_digest(("jr", d_s, c_s)),
                    status="SCORED",
                    settled_at=settled_18 - timedelta(seconds=1),
                    rose=False,
                    action="CONSIDER" if i_d != 0 else "SKIP",
                    baseline_prob=0.45,
                    candidate_prob=0.84 if i_d != 0 else 0.25,
                )
                for i_d, d_s in enumerate(("2026-12-10", "2026-12-11", "2026-12-14", "2026-12-17"))
                for c_s in ("A", "B")
            ]
            d_rep = analyze_recurring_errors(
                experiment_id="journey-exp",
                book_id="single",
                as_of=settled_18,
                config=DriftRuleConfig(window_start=date(2026, 12, 1), window_end=date(2026, 12, 17)),
                observations=obs,
            )
            d_saved = save_drift_report(self.role_dsn("r2p_trial"), d_rep)
            lesson_review_id = record_drift_review(self.role_dsn("r2p_review"), DriftReview(
                report_id=d_rep.report_id,
                draft_id=d_saved["inserted_draft_ids"][0],
                action="approve_lesson",
                reason="Verified Baywing lease check",
                issuer="B",
                supporting_review=rev_id,
                target_batch="candidate-market-23",
                lesson="Verify FX lease hedges independently of fuel hedges.",
                questions=("What share of aircraft leases is USD-denominated?",),
                reviewed_at=session_cutoff_ist("2026-12-21", "09:05"),
            ))
            with psycopg.connect(self.role_dsn("r2p_reader")) as r_conn:
                lesson_reviewed_at, = r_conn.execute(
                    "SELECT saved_at FROM research_v1.drift_reviews WHERE review_id = %s",
                    (lesson_review_id,),
                ).fetchone()

            # 8. Interrupt tracking mid-batch, inspect pending status via viewer relay, then recover cleanly!
            orig_run_id, exp_id = pending_exports_seen[0]
            real_log_batch = ml_client.log_batch

            def fail_mid_batch(run_id, *, metrics=(), params=(), tags=(), synchronous=True):
                real_log_batch(run_id, metrics=list(metrics)[:1], params=list(params)[:1], synchronous=synchronous)
                raise MlflowException("Simulated MLflow connection drop")

            with patch.object(ml_client, "log_batch", side_effect=fail_mid_batch), \
                    self.assertRaises(MlflowException):
                tracking_exports.reconcile_export(self.role_dsn("r2p_checkpoint"), orig_run_id, exp_id, client=ml_client)

            # Bridge viewer_relay -> api_client (simulating Node-RED x-market-flow header with zero sockets!)
            def relay_get(url: str, *, params=None, headers=None, **kwargs):
                path = url.replace("http://node-red:1880", "")
                res = api_client.get(path, params=params, headers=headers)
                return httpx.Response(
                    res.status_code,
                    headers={**dict(res.headers), "x-market-flow": "rehearsal"},
                    content=res.content,
                )

            with patch("pathlib.Path.read_text", return_value="vw-token-91"), \
                    patch("agentic_trading_lab.investor_relay.httpx.get", side_effect=relay_get), \
                    closing(TestClient(create_viewer_relay(), base_url="http://127.0.0.1")) as viewer_client:
                runs_resp = viewer_client.get("/api/investor/runs", params={"experiment_id": "journey-exp", "book_id": "single"})
                self.assertEqual(runs_resp.status_code, 200, runs_resp.text)
                self.assertEqual(len(runs_resp.json()["runs"]), 3)

                selected_as_of = session_cutoff_ist("2026-12-22", "09:16")
                sel = {
                    "experiment_id": "journey-exp",
                    "book_id": "single",
                    "run_id": "journey-exp-21",
                    "as_of": selected_as_of.isoformat(),
                }
                before_response = viewer_client.get("/api/investor/summary", params=sel)
                self.assertEqual(before_response.status_code, 200, before_response.text)
                before_rec = before_response.json()
                self.assertEqual(before_rec["learning"]["book_tracking"][0]["status"], "pending")

                # Recover interrupted MLflow export -> status transitions to 'confirmed' with 1 MLflow run!
                rec_out = tracking_exports.reconcile_export(
                    self.role_dsn("r2p_checkpoint"), orig_run_id, exp_id, client=ml_client,
                )
                self.assertEqual(rec_out["status"], "confirmed")
                self.assertEqual(len(ml_client.search_runs(["0"], filter_string=f"tags.export_id = '{exp_id}'")), 1)

                after_rec = viewer_client.get("/api/investor/summary", params=sel).json()
                # Verify all 6 view data projections (Home, Markets, AI Research, Portfolio, Learning Centre, Advanced)
                self.assertEqual(after_rec["coverage"]["eligible"], 4)  # Home
                self.assertTrue(len(after_rec["markets"]["movers"]) == 6)  # Markets
                self.assertTrue(len(after_rec["ai_research"]["companies"]) == 6)  # AI Research
                self.assertEqual(after_rec["history"][-1]["pricing"], "missing")  # Portfolio (22 Dec unpriced gap)
                self.assertIsNone(after_rec["history"][-1]["equity"])
                self.assertEqual(after_rec["learning"]["paired_count"], 7)  # Learning Centre
                self.assertEqual(after_rec["learning"]["book_tracking"][0]["status"], "confirmed")
                self.assertEqual(
                    any(l["status"] == "approved" for l in after_rec["learning"]["lessons"]),
                    lesson_reviewed_at <= selected_as_of,
                )
                self.assertGreaterEqual(len(after_rec["findings"]), 15)  # Advanced

    def test_connected_f2_one_request_per_window_lineage_opposite_direction_restart_and_zero_economic_writes(self):
        import threading
        import time

        op_headers = {"Authorization": "Bearer op-f2-41"}
        vw_headers = {"Authorization": "Bearer vw-f2-41"}

        def make_payload(run_id: str, scenario_id: str, window: int) -> dict:
            return {
                "version": "r2p.v1",
                "request": {
                    "version": "r2p.v1",
                    "run_id": run_id,
                    "experiment_id": "f2-journey",
                    "book_id": "shadow-only",
                    "market": "BOTH",
                    "session": "2026-12-17",
                    "horizon": "next_session",
                    "batch_id": "candidate-market-17",
                    "policy_version": "fictional-long-only-v1",
                },
                "event_scenario_id": scenario_id,
                "window": window,
            }

        def wait_ready(client: TestClient, run_id: str) -> dict:
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline:
                resp = client.get(
                    "/market/v2/event-research",
                    headers=op_headers,
                    params={"experiment_id": "f2-journey", "book_id": "shadow-only", "run_id": run_id},
                )
                self.assertEqual(resp.status_code, 200, resp.text)
                body = resp.json()
                if body["ready"]:
                    return body
                time.sleep(0.05)
            self.fail(f"Timed out waiting for connected run {run_id} to reach ready state.")

        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1"}):
            app_main = create_market_app(
                token="op-f2-41",
                viewer_token="vw-f2-41",
                supervised_dsn=self.role_dsn("r2p_checkpoint"),
                reader_dsn=self.role_dsn("r2p_reader"),
                replay_dsn=self.role_dsn("r2p_ingest"),
            )

        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1"}), \
                TestClient(app_main) as api_client:
            # 1. One operator HTTP request per window for rising-then-reversing oil (oil-research.v1)
            for win_idx in (0, 1, 2):
                started = api_client.post(
                    "/market/v2/event-research",
                    headers=op_headers,
                    json=make_payload("f2-oil-rise", "oil-research.v1", win_idx),
                )
                self.assertEqual(started.status_code, 202, started.text)
                st = wait_ready(api_client, "f2-oil-rise")
                self.assertEqual((st["latest_window"], st["stage"]), (win_idx, "published"))

            # Idempotent retry of window 2 produces zero extra events or assessments
            dup_w2 = api_client.post(
                "/market/v2/event-research",
                headers=op_headers,
                json=make_payload("f2-oil-rise", "oil-research.v1", 2),
            )
            self.assertEqual(dup_w2.status_code, 202, dup_w2.text)
            self.assertTrue(dup_w2.json()["idempotent_replay"])

            # 2. One operator HTTP request per window for opposite-direction scenario (oil-decline-research.v1)
            for win_idx in (0, 1, 2):
                started_dec = api_client.post(
                    "/market/v2/event-research",
                    headers=op_headers,
                    json=make_payload("f2-oil-fall", "oil-decline-research.v1", win_idx),
                )
                self.assertEqual(started_dec.status_code, 202, started_dec.text)
                st_dec = wait_ready(api_client, "f2-oil-fall")
                self.assertEqual((st_dec["latest_window"], st_dec["stage"]), (win_idx, "published"))

            for idx in (0, 0, 1, 2):
                response = api_client.post(
                    "/market/v2/event-research", headers=op_headers,
                    json=make_payload("f2-filing", "disclosure-research.v1", idx),
                )
                self.assertEqual(response.status_code, 202, response.text)
                state = wait_ready(api_client, "f2-filing")
                self.assertEqual((state["stage"], state["latest_window"]), ("published", idx))

            # Non-executable boundary: advancing a connected run as a paper book is rejected (409)
            self.assertEqual(
                api_client.post(
                    "/market/v2/advance",
                    headers=op_headers,
                    json={"request": make_payload("f2-oil-rise", "oil-research.v1", 0)["request"], "step": 0, "generation": 0},
                ).status_code,
                409,
            )

            # 3. Verify complete event -> queue -> frozen run -> advisory -> viewer relay dashboard lineage
            def relay_get(url: str, *, params=None, headers=None, **kwargs):
                path = url.replace("http://node-red:1880", "")
                res = api_client.get(path, params=params, headers=headers)
                return httpx.Response(
                    res.status_code,
                    headers={**dict(res.headers), "x-market-flow": "f2-journey"},
                    content=res.content,
                )

            with patch("pathlib.Path.read_text", return_value="vw-f2-41"), \
                    patch("agentic_trading_lab.investor_relay.httpx.get", side_effect=relay_get), \
                    closing(TestClient(create_viewer_relay(), base_url="http://127.0.0.1")) as viewer:
                runs_out = viewer.get(
                    "/api/investor/runs",
                    params={"experiment_id": "f2-journey", "book_id": "shadow-only"},
                ).json()
                by_run = {r["run_id"]: r["checkpoints"] for r in runs_out["runs"]}
                expected_times = [
                    "2026-12-17T09:00:00+05:30",
                    "2026-12-17T09:01:00+05:30",
                    "2026-12-17T11:31:00+05:30",
                ]
                self.assertEqual(by_run["f2-oil-rise"], expected_times)
                self.assertEqual(by_run["f2-oil-fall"], expected_times)
                for idx in (0, 2):
                    view = viewer.get("/api/investor/summary", params={
                        "experiment_id": "f2-journey", "book_id": "shadow-only",
                        "run_id": "f2-filing", "as_of": expected_times[idx],
                    }).json()["event_research"]
                    self.assertEqual([w["revision"] for w in view["windows"]], list(range(1, idx + 2)))
                    self.assertIsNone(view["windows"][-1]["change_pct"])
                    self.assertEqual(view["windows"][-1]["source_id"], "fixture-exchange")
                    self.assertEqual([c["code"] for c in view["affected_companies"]], ["B"])
                    self.assertEqual(view["affected_companies"][0]["direction_reversed"], idx == 2)
                    self.assertEqual(any("contradicts" in d for d in view["disagreements"]), idx == 2)

                rise_0900 = viewer.get(
                    "/api/investor/summary",
                    params={"experiment_id": "f2-journey", "book_id": "shadow-only", "run_id": "f2-oil-rise", "as_of": expected_times[0]},
                ).json()
                rise_1131 = viewer.get(
                    "/api/investor/summary",
                    params={"experiment_id": "f2-journey", "book_id": "shadow-only", "run_id": "f2-oil-rise", "as_of": expected_times[2]},
                ).json()
                fall_1131 = viewer.get(
                    "/api/investor/summary",
                    params={"experiment_id": "f2-journey", "book_id": "shadow-only", "run_id": "f2-oil-fall", "as_of": expected_times[2]},
                ).json()

                self.assertEqual((rise_0900["history"], rise_1131["history"], fall_1131["history"]), ([], [], []))
                self.assertEqual([w["window"] for w in rise_0900["event_research"]["windows"]], [0])
                self.assertEqual(
                    [w["sector_direction"] for w in rise_1131["event_research"]["windows"]],
                    ["headwind", "neutral", "tailwind"],
                )
                self.assertEqual(
                    [w["sector_direction"] for w in fall_1131["event_research"]["windows"]],
                    ["tailwind", "neutral", "headwind"],
                )
                self.assertTrue(rise_1131["event_research"]["windows"][2]["outlook_reversed"])
                self.assertTrue(fall_1131["event_research"]["windows"][2]["outlook_reversed"])
                self.assertEqual(rise_1131["event_research"]["reader_label"], "Offline mock reader (fictional)")

        # 4. Restart & recovery check: interrupt before advisory commit, pause, recreate app (zero startup work), resume
        gate_hit = threading.Event()
        gate_release = threading.Event()
        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1"}):
            app_int = create_market_app(
                token="op-f2-41",
                viewer_token="vw-f2-41",
                supervised_dsn=self.role_dsn("r2p_checkpoint"),
                reader_dsn=self.role_dsn("r2p_reader"),
                replay_dsn=self.role_dsn("r2p_ingest"),
            )
        app_int.state.manual_runs.before_advisory_commit = lambda: (gate_hit.set(), gate_release.wait(timeout=5.0))
        restart_payload = make_payload("f2-restart-41", "oil-research.v1", 0)

        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1"}), \
                TestClient(app_int) as int_client:
            try:
                self.assertEqual(
                    int_client.post("/market/v2/event-research", headers=op_headers, json=restart_payload).status_code,
                    202,
                )
                self.assertTrue(gate_hit.wait(timeout=10.0))
                self.assertEqual(
                    int_client.post(
                        "/market/v2/pause",
                        headers=op_headers,
                        json={"request": restart_payload["request"], "generation": 0},
                    ).status_code,
                    200,
                )
            finally:
                gate_release.set()

        # Recreate fresh app: verify zero startup work, then resume to publication!
        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1"}):
            app_resumed = create_market_app(
                token="op-f2-41",
                viewer_token="vw-f2-41",
                supervised_dsn=self.role_dsn("r2p_checkpoint"),
                reader_dsn=self.role_dsn("r2p_reader"),
                replay_dsn=self.role_dsn("r2p_ingest"),
            )
        with patch.dict(os.environ, {"MARKET_MEMORY": "supervised", "MARKET_REPLAY": "oil-fx.v1"}), \
                TestClient(app_resumed) as res_client:
            idle_check = res_client.get(
                "/market/v2/event-research",
                headers=op_headers,
                params={"experiment_id": "f2-journey", "book_id": "shadow-only", "run_id": "f2-restart-41"},
            ).json()
            self.assertFalse(idle_check["ready"])
            self.assertEqual(idle_check["control"], "paused")

            self.assertEqual(
                res_client.post(
                    "/market/v2/resume",
                    headers=op_headers,
                    json={"request": restart_payload["request"], "generation": 1},
                ).status_code,
                200,
            )
            recovered = wait_ready(res_client, "f2-restart-41")
            self.assertEqual((recovered["stage"], recovered["generation"]), ("published", 2))

        # 5. Read-only database verification: saved lineage + zero economic writes!
        with psycopg.connect(self.role_dsn("r2p_reader")) as r_conn:
            self.assertEqual(
                r_conn.execute(
                    "SELECT count(*) FROM research_v1.advisory_assessments WHERE experiment_id = 'f2-journey'"
                ).fetchone(),
                (10,),  # Three windows each for two oil runs and a filing, plus one restart.
            )
            for econ_table in ("books", "book_classes", "decisions", "reviews", "portfolio_steps",
                               "positions", "pending_exports"):
                self.assertEqual(
                    r_conn.execute(
                        f"SELECT count(*) FROM research_v1.{econ_table} WHERE experiment_id = 'f2-journey'"
                    ).fetchone(),
                    (0,),
                    f"Unexpected economic write in {econ_table}",
                )


if __name__ == "__main__":
    unittest.main()
