"""Verify regime/sector error grouping, 7/30 inconclusive gating, deduplicated drafts, and frozen report immutability."""

from datetime import date, timedelta
from decimal import Decimal
import os
from pathlib import Path
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.error_drift import (
    CounterfactualCandidate,
    DriftRuleConfig,
    OutcomeObservation,
    analyze_recurring_errors,
    evaluate_settled_counterfactuals,
    list_drift_drafts,
    read_drift_report,
    save_drift_report,
)
from agentic_trading_lab.market import market_digest
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.simulator import IdempotencyConflictError, ValidationError
from agentic_trading_lab.walk_forward import TrialPlan, validate_unseen_draft_trial


def _obs(
    day_str: str,
    code: str,
    issuer: str,
    sector: str,
    regime: str,
    *,
    settled_day: str,
    settled_hm: str = "09:16",
    baseline_prob: float,
    candidate_prob: float,
    rose: bool | None = True,
    status: str = "SCORED",
    action: str = "CONSIDER",
) -> OutcomeObservation:
    d_id = market_digest(("dec", day_str, code))
    r_id = market_digest(("rev", day_str, code)) if status == "SCORED" else None
    settled_at = session_cutoff_ist(settled_day, settled_hm) if status == "SCORED" else None
    return OutcomeObservation(
        session=date.fromisoformat(day_str),
        code=code,
        issuer=issuer,
        sector=sector,
        regime=regime,  # type: ignore[arg-type]
        decision_id=d_id,
        review_id=r_id,
        status=status,  # type: ignore[arg-type]
        settled_at=settled_at,
        rose=rose,
        action=action,  # type: ignore[arg-type]
        baseline_prob=baseline_prob,
        candidate_prob=candidate_prob,
    )


class ErrorDriftUnitTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        self.config = DriftRuleConfig(
            window_start=date(2026, 12, 1),
            window_end=date(2026, 12, 21),
            minimum_overall_pairs=30,
            minimum_slice_count=8,
            max_miss_rate=Decimal("0.55"),
            max_brier_degradation=Decimal("0.03"),
            reserved_holdouts=(date(2026, 12, 24),),
        )

    def test_seven_of_thirty_observations_remain_inconclusive_and_retain_incumbent(self):
        # 7 matched forecasts across 3 sessions, every single one improving over baseline
        days = ["2026-12-17", "2026-12-17", "2026-12-17", "2026-12-18", "2026-12-18", "2026-12-21", "2026-12-21"]
        codes = ["A", "B", "C", "A", "B", "A", "B"]
        observations = [
            _obs(
                d, c, f"Issuer {c}", "Passenger airlines", "sideways",
                settled_day="2026-12-22",
                baseline_prob=0.52,
                candidate_prob=0.85,
                rose=True,
                action="SKIP" if idx % 2 else "CONSIDER",
            )
            for idx, (d, c) in enumerate(zip(days, codes, strict=True))
        ]
        as_of = session_cutoff_ist("2026-12-22", "09:17")
        report = analyze_recurring_errors(
            experiment_id="trial-drift",
            book_id="standard",
            as_of=as_of,
            config=self.config,
            observations=observations,
        )
        self.assertEqual(report.eligible_count, 7)
        self.assertGreater(report.overall_brier_gain or 0.0, 0.15)
        self.assertEqual(report.overall_judgement, "inconclusive")
        self.assertEqual(report.verdict, "engineering only")
        self.assertTrue(report.incumbent_retained)
        self.assertFalse(report.reader_attributed)
        self.assertEqual(report.drafts, ())

    def test_sparse_slice_produces_no_draft_while_qualifying_sector_regime_creates_one_draft(self):
        observations: list[OutcomeObservation] = []
        # 10 settled Passenger airlines in 'volatile' regime across 3 sessions: 7 directional misses (70% >= 55%)
        session_days = ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16"]
        idx = 0
        for d in session_days:
            for c, issuer in (("A", "Aster Air"), ("B", "Baywing")):
                is_miss = idx < 7
                observations.append(_obs(
                    d, c, issuer, "Passenger airlines", "volatile",
                    settled_day="2026-12-17",
                    baseline_prob=0.45,
                    candidate_prob=0.80 if is_miss else 0.25,
                    rose=False,
                    action="CONSIDER" if is_miss else "SKIP",
                ))
                idx += 1

        # 4 settled Air cargo in 'volatile' regime with 100% misses, but 4 < minimum_slice_count (8) -> insufficient_sample
        for d in session_days[:4]:
            observations.append(_obs(
                d, "E", "Elm Freight", "Air cargo", "volatile",
                settled_day="2026-12-17",
                baseline_prob=0.50,
                candidate_prob=0.85,
                rose=False,
            ))

        # 2 late unsettled observations (settled_at == as_of and > as_of) + 1 outside window
        as_of = session_cutoff_ist("2026-12-18", "09:00")
        observations.append(_obs(
            "2026-12-17", "A", "Aster Air", "Passenger airlines", "volatile",
            settled_day="2026-12-18", settled_hm="09:00",
            baseline_prob=0.50, candidate_prob=0.90, rose=False,
        ))
        observations.append(_obs(
            "2026-12-17", "B", "Baywing", "Passenger airlines", "volatile",
            settled_day="2026-12-18", settled_hm="09:16",
            baseline_prob=0.50, candidate_prob=0.90, rose=False,
        ))
        observations.append(_obs(
            "2026-11-25", "A", "Aster Air", "Passenger airlines", "volatile",
            settled_day="2026-11-26",
            baseline_prob=0.50, candidate_prob=0.90, rose=False,
        ))

        report = analyze_recurring_errors(
            experiment_id="trial-drift",
            book_id="standard",
            as_of=as_of,
            config=self.config,
            observations=observations,
        )
        self.assertEqual(report.eligible_count, 14)
        self.assertEqual(report.excluded_count, 3)
        self.assertEqual(report.overall_judgement, "drift_detected")

        cargo_slice = next(s for s in report.slices if s.sector == "Air cargo" and s.regime == "volatile")
        self.assertEqual(cargo_slice.status, "insufficient_sample")

        # Exactly ONE deduplicated draft for Passenger airlines · volatile (not duplicated by the 'all' rollup!)
        self.assertEqual(len(report.drafts), 1)
        draft = report.drafts[0]
        self.assertEqual((draft.sector, draft.regime), ("Passenger airlines", "volatile"))
        self.assertEqual(draft.sample_count, 10)
        self.assertEqual(draft.miss_count, 7)
        self.assertAlmostEqual(draft.miss_rate, 0.70)
        self.assertIsNotNone(draft.excess_brier_ci_95)
        self.assertEqual(len(draft.affected_cases), 7)
        self.assertFalse(draft.activates_change)
        self.assertFalse(draft.reuses_reserved_holdouts)
        self.assertEqual(draft.earliest_unseen_evaluation_start, date(2026, 12, 25))


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs disposable PostgreSQL.")
class ErrorDriftPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("socket.socket.connect", side_effect=AssertionError("No network")))
        socket = "host=/run/r2p-test connect_timeout=3"
        database = f"drift_test_{uuid4().hex}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            self.assertEqual(owner.execute(
                "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
            ).fetchone(), ("r2p-migration-test", "", True))
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        self.dsn = f"{socket} dbname={database}"
        migrate_research_database(self.dsn)
        self.config = DriftRuleConfig(
            window_start=date(2026, 12, 1),
            window_end=date(2026, 12, 21),
            minimum_overall_pairs=30,
            minimum_slice_count=8,
            max_miss_rate=Decimal("0.55"),
            max_brier_degradation=Decimal("0.03"),
        )

    def test_qualifying_window_creates_one_draft_and_later_evidence_cannot_change_frozen_report(self):
        base_obs: list[OutcomeObservation] = []
        for idx, d in enumerate(["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"]):
            for c, issuer in (("A", "Aster Air"), ("B", "Baywing")):
                base_obs.append(_obs(
                    d, c, issuer, "Passenger airlines", "volatile",
                    settled_day="2026-12-16",
                    baseline_prob=0.45,
                    candidate_prob=0.82 if idx < 3 else 0.30,
                    rose=False,
                ))
        # Late evidence settling at 2026-12-18 09:16
        late_obs = _obs(
            "2026-12-17", "C", "Cloud Finch", "Passenger airlines", "volatile",
            settled_day="2026-12-18", settled_hm="09:16",
            baseline_prob=0.40, candidate_prob=0.88, rose=False,
        )

        as_of_early = session_cutoff_ist("2026-12-18", "09:00")
        early_report = analyze_recurring_errors(
            experiment_id="exp-1", book_id="book-1",
            as_of=as_of_early, config=self.config,
            observations=[*base_obs, late_obs],
        )
        self.assertEqual((early_report.eligible_count, early_report.excluded_count), (8, 1))
        self.assertEqual(len(early_report.drafts), 1)

        receipt_1 = save_drift_report(self.dsn, early_report)
        self.assertEqual(receipt_1["report_status"], "inserted")
        self.assertEqual(len(receipt_1["inserted_draft_ids"]), 1)
        self.assertEqual(receipt_1["deduplicated_draft_ids"], ())

        # Idempotent retry of identical report
        receipt_dup = save_drift_report(self.dsn, early_report)
        self.assertEqual(receipt_dup["report_status"], "duplicate")
        self.assertEqual(receipt_dup["inserted_draft_ids"], ())
        self.assertEqual(len(receipt_dup["deduplicated_draft_ids"]), 1)

        # Attempting to rewrite the frozen early report with different observations at the same as_of fails
        tampered = analyze_recurring_errors(
            experiment_id="exp-1", book_id="book-1",
            as_of=as_of_early, config=self.config,
            observations=base_obs[:6],
        )
        with self.assertRaises(IdempotencyConflictError):
            save_drift_report(self.dsn, tampered)

        # Later evaluation at 09:30 IST (after late_obs settled) appends a new report, leaves early_report unchanged,
        # and deduplicates the draft for (exp-1, book-1, window, Passenger airlines, volatile, rule_version)!
        as_of_later = as_of_early + timedelta(minutes=30)
        later_report = analyze_recurring_errors(
            experiment_id="exp-1", book_id="book-1",
            as_of=as_of_later, config=self.config,
            observations=[*base_obs, late_obs],
        )
        self.assertEqual((later_report.eligible_count, later_report.excluded_count), (9, 0))
        receipt_later = save_drift_report(self.dsn, later_report)
        self.assertEqual(receipt_later["report_status"], "inserted")
        self.assertEqual(receipt_later["inserted_draft_ids"], ())
        self.assertEqual(receipt_later["deduplicated_draft_ids"], (early_report.drafts[0].draft_id,))

        # Frozen early report is byte-for-byte unchanged, and only 1 draft exists in PostgreSQL
        self.assertEqual(read_drift_report(self.dsn, early_report.report_id), early_report)
        all_drafts = list_drift_drafts(self.dsn, experiment_id="exp-1", book_id="book-1")
        self.assertEqual(len(all_drafts), 1)
        self.assertEqual(all_drafts[0].draft_id, early_report.drafts[0].draft_id)

        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.evidence_documents").fetchone(), (0,))
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.books").fetchone(), (0,))
            with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState), conn.transaction():
                conn.execute("UPDATE research_v1.drift_reports SET rule_version = 'mutated'")
            with self.assertRaises(psycopg.errors.ObjectNotInPrerequisiteState), conn.transaction():
                conn.execute("DELETE FROM research_v1.drift_drafts")

    def test_settled_counterfactuals_score_net_of_costs_once_link_leads_and_enforce_unseen_trial_start(self):
        candidates: list[CounterfactualCandidate] = []
        session_days = ["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"]
        idx = 0
        for d in session_days:
            for c, issuer in (("A", "Aster Air"), ("B", "Baywing")):
                # Rejected/deferred candidates that would have gained net of INR 22 round-trip costs -> missed winners!
                candidates.append(CounterfactualCandidate(
                    session=date.fromisoformat(d),
                    code=c,
                    issuer=issuer,
                    sector="Passenger airlines",
                    regime="volatile",
                    disposition="rejected" if idx % 2 == 0 else "deferred",
                    decision_id=market_digest(("cf-dec", d, c)),
                    review_id=market_digest(("cf-rev", d, c)),
                    settled_at=session_cutoff_ist("2026-12-16", "09:16"),
                    entry_open=Decimal("500.00"),
                    exit_open=Decimal("515.00"),  # 12 shares * 15 = +180 gross - 22 cost = +158 > 15 buffer
                    notional_inr=Decimal("6000.00"),
                    round_trip_cost_inr=Decimal("22.00"),
                    baseline_prob=0.52,
                    candidate_prob=0.28,  # Missed positive net winner -> directional miss!
                    linked_lead_id="lead-airline-01" if idx == 0 else None,
                ))
                idx += 1

        cfg = DriftRuleConfig(
            window_start=date(2026, 12, 1),
            window_end=date(2026, 12, 21),
            minimum_overall_pairs=30,
            minimum_slice_count=8,
            max_miss_rate=Decimal("0.55"),
            max_brier_degradation=Decimal("0.03"),
            reserved_holdouts=(date(2026, 12, 24),),
        )
        as_of = session_cutoff_ist("2026-12-18", "09:00")
        summary_1 = evaluate_settled_counterfactuals(
            self.dsn,
            experiment_id="exp-cf",
            book_id="book-cf",
            as_of=as_of,
            config=cfg,
            candidates=candidates,
        )
        self.assertEqual(summary_1.settled_scored_count, 8)
        self.assertEqual(summary_1.rejected_missed_winners, 4)
        self.assertEqual(summary_1.deferred_missed_winners, 4)
        self.assertIsNotNone(summary_1.counterfactual_net_ci_95)
        self.assertEqual(summary_1.linked_lead_ids, ("lead-airline-01",))
        self.assertEqual(summary_1.ledger_fills_created, 0)
        self.assertFalse(summary_1.activates_change)
        self.assertEqual(len(summary_1.inserted_draft_ids), 1)

        # Calling a second time on the same settled sessions is idempotent and creates zero fills or duplicate drafts
        summary_2 = evaluate_settled_counterfactuals(
            self.dsn,
            experiment_id="exp-cf",
            book_id="book-cf",
            as_of=as_of,
            config=cfg,
            candidates=candidates,
        )
        self.assertEqual(summary_2.inserted_draft_ids, ())
        self.assertEqual(summary_2.deduplicated_draft_ids, summary_1.inserted_draft_ids)

        with psycopg.connect(self.dsn) as conn:
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.portfolio_steps").fetchone(), (0,))
            self.assertEqual(conn.execute("SELECT count(*) FROM research_v1.positions").fetchone(), (0,))

        # Preregistering a trial for the draft MUST reject in-window or reserved-holdout test dates!
        draft = list_drift_drafts(self.dsn, experiment_id="exp-cf", book_id="book-cf")[0]
        base_plan = TrialPlan.model_validate_json(
            (Path(__file__).resolve().parents[1] / "fixtures/research-to-paper/evaluation-plan.json").read_bytes()
        )
        bad_plan = base_plan.model_copy(update={"test_sessions": (date(2026, 12, 20), date(2026, 12, 24))})
        with self.assertRaises(ValidationError):
            validate_unseen_draft_trial(
                bad_plan,
                earliest_unseen_start=draft.earliest_unseen_evaluation_start,
                reserved_holdouts=cfg.reserved_holdouts,
            )

        good_plan = base_plan.model_copy(update={"test_sessions": (date(2026, 12, 25), date(2026, 12, 28))})
        validated = validate_unseen_draft_trial(
            good_plan,
            earliest_unseen_start=draft.earliest_unseen_evaluation_start,
            reserved_holdouts=cfg.reserved_holdouts,
        )
        self.assertGreaterEqual(validated.test_sessions[0], draft.earliest_unseen_evaluation_start)


if __name__ == "__main__":
    unittest.main()
