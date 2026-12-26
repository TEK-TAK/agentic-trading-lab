"""Export public dashboard responses from a new disposable fictional migration-test database."""

import asyncio
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.advisory_findings import append_advisory_assessment, build_advisory_assessment
from agentic_trading_lab.error_drift import (
    DriftRuleConfig,
    OutcomeObservation,
    analyze_recurring_errors,
    save_drift_report,
)
from agentic_trading_lab.exposure_graph import EventShock, HeldPosition, RelationshipPack, explain_event_exposure
from agentic_trading_lab.fictional_market import SESSIONS
from agentic_trading_lab.fundamental_features import FundamentalMacroPack
from agentic_trading_lab.investor import Selection, investor_summary
from agentic_trading_lab.market import market_digest
from agentic_trading_lab.market_snapshot import FictionalMarket, read_snapshot
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.portfolio import CLOCK
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_runs import ResearchLog, book_policy, research_run
from agentic_trading_lab.specialists import MockReader
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.trial_store import DriftReview, record_drift_review

EXAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "research-to-paper"


class MissingBenchmark(FictionalMarket):
    def read(self, session):
        batch = super().read(session)
        history = tuple(move for move in batch.day.history if move.series != "market")
        return replace(batch, day=replace(batch.day, history=history))


def export():
    if os.environ.get("R2P_MIGRATION_TEST") != "1":
        raise RuntimeError("Use only a disposable migration cluster.")
    socket = "host=/run/r2p-test connect_timeout=3"
    name = f"dashboard_test_{uuid4().hex}"
    with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
        if owner.execute("""
            SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL
        """).fetchone() != ("r2p-migration-test", "", True):
            raise RuntimeError("Wrong test cluster.")
        owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    dsn = f"{socket} dbname={name}"
    migrate_research_database(dsn)
    relationships = RelationshipPack.model_validate_json((EXAMPLES / "exposure-relationships-v1.json").read_bytes())
    fundamentals = FundamentalMacroPack.model_validate_json((EXAMPLES / "fundamentals-macro-v1.json").read_bytes())
    receipts = []
    for prefix, experiment, book, policy in (
        ("candidate", "trial-five-branch-v2", "book-five-branch-v2", "fictional-long-only-v1"),
        ("pair", "trial-multiple", "pair", "multi_position_v1"),
        ("fuel", "trial-fuel", "delayed", "fictional-long-only-v1"),
    ):
        delayed = prefix == "fuel"
        prior_oil_adv = None
        for index, session in enumerate(SESSIONS[:1] if delayed else SESSIONS):
            request = ResearchRunRequest(
                version="r2p.v1", experiment_id=experiment, book_id=book, run_id=f"{prefix}-{session[-2:]}",
                market="BOTH", session=session, horizon="next_session", batch_id=f"candidate-market-{session[-2:]}",
                policy_version=policy, scenario="fuel-cost-v1" if delayed else None,
            )
            if delayed:
                with psycopg.connect(dsn) as conn:
                    conn.execute("""
                        INSERT INTO research_v1.readiness_observations (
                            source_id, adapter_version, data_class, purpose, destination, observed_at, source_ref,
                            configured, authentication, permission, last_valid_receipt_at, expected_cadence_seconds,
                            max_age_seconds, coverage
                        ) VALUES ('fuel','v1','fictional','paper','local',%s,repeat('c',64),
                                  true,'not_required','permitted',%s,60,120,'complete')
                    """, (request.cutoff - timedelta(seconds=10), request.cutoff - timedelta(seconds=120)))
            port = MissingBenchmark(session) if delayed else FictionalMarket(session)
            asyncio.run(research_run(request, reader_dsn=dsn, checkpoint_dsn=dsn, port=port, reader=MockReader()))
            loaded_step = ResearchLog(dsn, request).load()
            if loaded_step is not None:
                snap = read_snapshot(
                    request, port, at=request.cutoff,
                    policy=book_policy(request.policy_version),
                    readiness=loaded_step.run.manifest.readiness,
                )
                shock_ts = request.cutoff - timedelta(minutes=15)
                if session == "2026-12-17":
                    shock = EventShock(
                        factor_id="oil", direction="up", magnitude_pct=7.5,
                        source_id="fixture-statistics", event_id=f"oil-{prefix}-17", revision=1,
                        published_at=shock_ts, received_at=shock_ts, available_from=shock_ts,
                    )
                    exp_rep = explain_event_exposure(
                        snap, relationships=relationships, shock=shock, fundamentals_pack=fundamentals,
                    )
                    adv = build_advisory_assessment(loaded_step.run, exposure_report=exp_rep)
                    append_advisory_assessment(dsn, adv)
                    if prefix == "candidate":
                        rev_ts = request.cutoff + timedelta(minutes=9)
                        rev_cutoff = request.cutoff + timedelta(minutes=10)
                        rev_shock = EventShock(
                            factor_id="oil", direction="down", magnitude_pct=5.5,
                            source_id="fixture-statistics", event_id=f"oil-{prefix}-17", revision=2,
                            published_at=rev_ts, received_at=rev_ts, available_from=rev_ts,
                        )
                        rev_exp = explain_event_exposure(
                            snap, relationships=relationships, shock=rev_shock,
                            fundamentals_pack=fundamentals, at=rev_cutoff,
                        )
                        rev_adv = build_advisory_assessment(
                            loaded_step.run, exposure_report=rev_exp, prior_assessment=adv,
                        )
                        append_advisory_assessment(dsn, rev_adv)
                elif session == "2026-12-18":
                    fx_shock = EventShock(
                        factor_id="usdinr", direction="up", magnitude_pct=1.2,
                        source_id="fixture-statistics", event_id=f"fx-{prefix}-18", revision=1,
                        published_at=shock_ts, received_at=shock_ts, available_from=shock_ts,
                    )
                    held = (HeldPosition(code="B", venue="NSE", shares=12),)
                    exp_rep = explain_event_exposure(
                        snap, relationships=relationships, shock=fx_shock,
                        fundamentals_pack=fundamentals, holdings=held,
                    )
                    adv = build_advisory_assessment(loaded_step.run, exposure_report=exp_rep)
                    append_advisory_assessment(dsn, adv)
            end = len(CLOCK) if session == SESSIONS[-1] else 2 * index + 2
            for step in range(2 * index, end):
                saved = advance_book(dsn, AdvanceRequest(request=request, generation=0, step=step))
                if prefix == "candidate" and step == 3:
                    # Seed 17 Dec settled review into two drift drafts (one volatile, one cargo) + one demo review
                    with psycopg.connect(dsn) as conn:
                        dec_id, rev_id = conn.execute("""
                            SELECT decision_id, review_id FROM research_v1.reviews
                            WHERE experiment_id = %s AND book_id = %s ORDER BY decision_id ASC LIMIT 1
                        """, (experiment, book)).fetchone()
                    settled_18 = session_cutoff_ist("2026-12-18", "09:16")
                    cfg = DriftRuleConfig(
                        window_start=date(2026, 12, 1), window_end=date(2026, 12, 17),
                        minimum_overall_pairs=30, minimum_slice_count=8, max_miss_rate=Decimal("0.55"),
                    )
                    obs = []
                    for i_d, d_str in enumerate(("2026-12-10", "2026-12-11", "2026-12-14", "2026-12-17")):
                        for c_code, iss_name in (("A", "Aster Air"), ("B", "Baywing")):
                            obs.append(OutcomeObservation(
                                session=date.fromisoformat(d_str), code=c_code, issuer=iss_name,
                                sector="Passenger airlines", regime="volatile",
                                decision_id=dec_id if d_str == "2026-12-17" else market_digest(("fd", d_str, c_code)),
                                review_id=rev_id if d_str == "2026-12-17" else market_digest(("fr", d_str, c_code)),
                                status="SCORED", settled_at=settled_18 - timedelta(seconds=1),
                                rose=False, action="CONSIDER" if i_d != 0 else "SKIP",
                                baseline_prob=0.45, candidate_prob=0.82 if i_d != 0 else 0.25,
                            ))
                        for c_code, iss_name in (("E", "Elm Freight"), ("F", "Fern Cargo")):
                            obs.append(OutcomeObservation(
                                session=date.fromisoformat(d_str), code=c_code, issuer=iss_name,
                                sector="Air cargo", regime="sideways",
                                decision_id=market_digest(("cd", d_str, c_code)),
                                review_id=market_digest(("cr", d_str, c_code)),
                                status="SCORED", settled_at=settled_18 - timedelta(seconds=1),
                                rose=False, action="CONSIDER" if i_d != 0 else "SKIP",
                                baseline_prob=0.48, candidate_prob=0.78 if i_d != 0 else 0.30,
                            ))
                    d_rep = analyze_recurring_errors(
                        experiment_id=experiment, book_id=book,
                        as_of=settled_18, config=cfg, observations=obs,
                    )
                    d_saved = save_drift_report(dsn, d_rep)
                    airline_draft_id = next(
                        d.draft_id for d in d_rep.drafts if d.sector == "Passenger airlines"
                    )
                    # Record a demonstration review at 18 Dec 09:16 (quarantined, not trusted!)
                    record_drift_review(dsn, DriftReview(
                        report_id=d_rep.report_id, draft_id=airline_draft_id,
                        action="approve_lesson", review_origin="demonstration",
                        reason="Simulated walkthrough label", issuer="B",
                        supporting_review=rev_id, target_batch="candidate-market-23",
                        lesson="Check currency lease exposure alongside fuel hedges.",
                        questions=("What share of leases is USD-denominated?",),
                        reviewed_at=settled_18,
                    ))
                    candidate_drift_refs = (d_rep.report_id, airline_draft_id, rev_id)
                elif prefix == "candidate" and step == 5:
                    # At 21 Dec 09:05 IST (visible at 21 Dec 09:16 & 22 Dec), record verified human approval on airline draft,
                    # while the Air cargo draft remains in 'draft' status!
                    rep_id, a_draft_id, s_rev_id = candidate_drift_refs
                    record_drift_review(dsn, DriftReview(
                        report_id=rep_id, draft_id=a_draft_id,
                        action="approve_lesson", review_origin="human_review",
                        reason="Verified recurring fuel and currency miss on Baywing",
                        issuer="B", supporting_review=s_rev_id, target_batch="candidate-market-23",
                        lesson="Verify separate fuel and foreign-currency lease hedges before ranking Baywing.",
                        questions=("What share of lease obligations is unhedged in USD?",),
                        reviewed_at=session_cutoff_ist("2026-12-21", "09:05"),
                    ))
                summary = investor_summary(dsn, Selection(
                    experiment_id=experiment, book_id=book, run_id=request.run_id, as_of=saved["as_of"],
                ))
                if summary is None:
                    raise RuntimeError("Missing committed investor summary.")
                receipts.append(summary.model_dump(mode="json"))

    # Connected event-research fixture (3 windows on 2026-12-17 at 09:00, 09:01, 11:31 IST, zero portfolio steps!)
    from agentic_trading_lab.event_research import EventResearchRequest, run_connected_window
    from agentic_trading_lab.event_scenarios import OIL_SCENARIO_ID

    conn_run_req = ResearchRunRequest(
        version="r2p.v1",
        experiment_id="trial-five-branch-v2",
        book_id="event-research",
        run_id="oil-event-17",
        market="BOTH",
        session="2026-12-17",
        horizon="next_session",
        batch_id="candidate-market-17",
        policy_version="fictional-long-only-v1",
    )
    for win_idx in range(3):
        ev_req = EventResearchRequest(
            version="r2p.v1",
            request=conn_run_req,
            event_scenario_id=OIL_SCENARIO_ID,
            window=win_idx,
        )
        out = run_connected_window(ev_req, checkpoint_dsn=dsn, ingest_dsn=dsn, reader_dsn=dsn)
        if out.status != "published":
            raise RuntimeError(f"Expected published connected window {win_idx}, got {out.status}.")
    for clock_str in ("09:00", "09:01", "11:31"):
        ev_sum = investor_summary(dsn, Selection(
            experiment_id="trial-five-branch-v2",
            book_id="event-research",
            run_id="oil-event-17",
            as_of=session_cutoff_ist("2026-12-17", clock_str),
        ))
        if ev_sum is None or ev_sum.event_research is None or ev_sum.history:
            raise RuntimeError("Invalid connected event-research investor summary.")
        receipts.append(ev_sum.model_dump(mode="json"))

    print(json.dumps(receipts, indent=2))


if __name__ == "__main__":
    with patch("socket.socket.connect", side_effect=AssertionError("No external I/O")):
        export()
