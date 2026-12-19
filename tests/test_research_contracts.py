from dataclasses import asdict, replace
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
import json
import unittest

from pydantic import ValidationError

from agentic_trading_lab.fictional_market import PORTFOLIOS, market_day, opening_observations, review_times
from agentic_trading_lab.market import finalize_market, market_json, review_decision, screen_market
from agentic_trading_lab.research_contracts import (
    ControlState, EvidenceRef, FamilyCoverage, ForecastScore, FrozenRun, MarketManifest,
    ModelAudit, Observation, PendingExport, ResearchPacket, ResearchRunRequest, RunCheckpoint,
)
from agentic_trading_lab.specialists import Claim
from agentic_trading_lab.walk_forward import BookRef, TrialPlan


class ResearchContractTests(unittest.TestCase):
    def setUp(self):
        self.day = market_day("2026-12-17")
        self.screen = screen_market(self.day)
        self.request = ResearchRunRequest(
            version="r2p.v1", run_id="r17", experiment_id="baseline", book_id="standard",
            market="BOTH", session="2026-12-17", horizon="next_session",
            batch_id="fictional-17", policy_version="fictional-long-only-v1",
        )
        self.cutoff = self.request.cutoff
        self.manifest = MarketManifest(
            version="r2p.v1", batch_id="fictional-17", source_id="fixture", data_class="fictional",
            content_hash="a" * 64, calendar_version="dec-v1", retrieved_at=self.cutoff,
            permitted_uses=("paper",), expires_at=None, retention_scope="test", backup_scope="local",
            universe="six fictional issuers", coverage=FamilyCoverage(
                market="complete", company="partial", participants="missing", macro="partial",
            ),
        )
        self.run = FrozenRun.from_screen(self.request, self.manifest, self.screen, "three-role-v1")

    def test_start_accepts_scope_not_outcomes_or_permissions(self):
        payload = self.request.model_dump(mode="json")
        for field, value in {
            "selected": "B", "winner": "B", "rank": 1, "future_price": 505, "openings": {"B": 505},
            "fill": 500, "approved": True, "permitted_uses": ["live"], "balance": 100000, "cash": 1,
            "snapshot_hash": "0" * 64, "cutoff": "10:00", "batch_id": self.manifest.model_dump(mode="json"),
            "version": True, "session": "2026-02-30",
        }.items():
            with self.subTest(field=field), self.assertRaises(ValidationError):
                ResearchRunRequest.model_validate_json(json.dumps({**payload, field: value}))
        with self.assertRaises(ValidationError):
            ResearchRunRequest.model_validate({key: value for key, value in payload.items() if key != "version"})
        retry = ResearchRunRequest.model_validate(dict(reversed(payload.items())))
        self.assertEqual(self.request.digest(), retry.digest())
        other = ResearchRunRequest.model_validate({**payload, "book_id": "challenger"})
        self.assertNotEqual(self.request.digest(), other.digest())

    def test_manifest_and_screen_cannot_be_swapped(self):
        fields = self.manifest.model_dump()
        with self.assertRaises(ValidationError):
            MarketManifest.model_validate({**fields, "data_class": "historical"})
        other = MarketManifest.model_validate({**fields, "batch_id": "other"})
        with self.assertRaisesRegex(ValidationError, "requested batch"):
            FrozenRun.from_screen(self.request, other, self.screen, "three-role-v1")
        with self.assertRaisesRegex(ValueError, "requested scope"):
            FrozenRun.from_screen(self.request, self.manifest, screen_market(self.day, "BSE"), "three-role-v1")

    def test_packet_rejects_late_unsettled_ambiguous_or_missing_evidence(self):
        before = self.cutoff - timedelta(seconds=1)
        source = dict(
            ref="filing", revision_id="r1", source_hash="b" * 64, kind="passage",
            published_at=before, received_at=before, available_from=before,
        )
        packet = ResearchPacket(
            version="r2p.v1", run=self.run, role="company_ownership", subject="B", attempt=1,
            status="complete", evidence=(EvidenceRef.model_validate(source),),
            observations=(Observation(name="margin", value=Decimal("4.5"), unit="%", citation="filing"),),
        )
        restored = ResearchPacket.model_validate_json(packet.model_dump_json())
        self.assertEqual(restored.digest(), packet.digest())
        plan = RunCheckpoint(
            version="r2p.v1", run=self.run, stage="planned", generation=0, rechecks=0,
            recorded_at=self.cutoff, deadline=self.cutoff + timedelta(minutes=1),
            packet_ids=(restored.digest(),), decision_id=finalize_market(self.screen).decision_id,
        )
        self.assertEqual(RunCheckpoint.model_validate_json(plan.model_dump_json()), plan)
        fields = packet.model_dump()
        for change in (
            {"available_from": self.cutoff}, {"published_at": self.cutoff}, {"received_at": self.cutoff},
            {"settled_at": self.cutoff}, {"available_from": self.cutoff.replace(tzinfo=None)},
            {"kind": "settled_case"}, {"requires_settlement": True}, {"ref": "wrong-source"},
        ):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                ResearchPacket.model_validate({**fields, "evidence": ({**source, **change},)})
        with self.assertRaisesRegex(ValidationError, "Ambiguous"):
            ResearchPacket.model_validate({**fields, "evidence": (source, source)})

    def test_blocked_checkpoint_retains_reason_but_cannot_invent_a_plan(self):
        control = ControlState(
            version="r2p.v1", request=self.request, state="paused", generation=2, updated_at=self.cutoff,
        )
        fields = dict(
            version="r2p.v1", run=self.run, generation=control.generation, stage="blocked",
            recorded_at=self.cutoff, deadline=self.cutoff + timedelta(minutes=1), rechecks=1,
        )
        blocked = RunCheckpoint.model_validate({**fields, "blocked_reason": "reader unavailable"})
        self.assertEqual(RunCheckpoint.model_validate_json(blocked.model_dump_json()), blocked)
        with self.assertRaises(ValidationError):
            control.generation = 3
        for change in (
            {}, {"stage": "planned"}, {"stage": "requested"}, {"stage": "observed"},
            {"stage": "planned", "decision_id": self.run.screen_id, "packet_ids": ("c" * 64,),
             "blocked_reason": "late"},
        ):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                RunCheckpoint.model_validate({**fields, **change})
        for change in ({"rechecks": 2}, {"decision_id": self.run.screen_id}, {"generation": True}):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                RunCheckpoint.model_validate({**blocked.model_dump(), **change})

    def test_score_uses_the_original_screen_and_retries_have_stable_export_identity(self):
        decision = finalize_market(self.screen)
        times = review_times(self.day)
        quotes = opening_observations()
        hold = review_decision(decision, quotes, times["hold"])
        pending = ForecastScore.from_review(self.run, hold)
        self.assertIsNone(pending.baseline_brier)
        with self.assertRaisesRegex(ValidationError, "unscored"):
            PendingExport(version="r2p.v1", book_step=2, score=pending)

        review = review_decision(decision, quotes, times["next"])
        with self.assertRaisesRegex(ValidationError, "opening reveal"):
            ForecastScore.from_review(self.run, replace(review, as_of=times["hold"]))
        wrong = finalize_market(screen_market(self.day, policy=PORTFOLIOS["low-cash"]))
        self.assertEqual(wrong.snapshot_hash, decision.snapshot_hash)
        with self.assertRaisesRegex(ValidationError, "different screen"):
            ForecastScore.from_review(self.run, review_decision(wrong, quotes, times["next"]))

        score = ForecastScore.from_review(self.run, review)
        self.assertEqual(score.review_id, sha256(market_json(asdict(review)).encode()).hexdigest())
        export = PendingExport(version="r2p.v1", book_step=3, score=score)
        retry = PendingExport.model_validate_json(export.model_dump_json())
        self.assertEqual((retry.export_id, retry.digest()), (export.export_id, export.digest()))
        payload = export.model_dump()
        payload["score"]["run"]["request"]["experiment_id"] = "challenger"
        self.assertNotEqual(PendingExport.model_validate(payload).export_id, export.export_id)
        payload["score"]["baseline_brier"] = Decimal("1.01")
        with self.assertRaises(ValidationError):
            PendingExport.model_validate(payload)

    def test_historical_manifest_model_audit_and_trial_plan_enforce_authorization_and_external_model(self):
        fields = self.manifest.model_dump()
        with self.assertRaisesRegex(ValidationError, "authorization_id"):
            MarketManifest.model_validate({**fields, "authorization_id": "upstox-auth-1"})
        hist_manifest = MarketManifest.model_validate({
            **fields, "data_class": "historical", "authorization_id": "upstox-auth-1",
            "permitted_uses": ("paper", "replay"),
        })
        self.assertEqual(hist_manifest.authorization_id, "upstox-auth-1")
        hist_run = FrozenRun.from_screen(self.request, hist_manifest, self.screen, "five-branch-v2")
        before = self.cutoff - timedelta(seconds=1)
        evidence = (EvidenceRef(
            ref="filing", revision_id="r1", source_hash="b" * 64, kind="passage",
            published_at=before, received_at=before, available_from=before,
        ),)
        audit = ModelAudit(
            reader_mode="live_llm", route_class="omniroute", model_id="approved-v1",
            prompt_version="rubric-v1", temperature=Decimal("0"), latency_ms=120,
            input_tokens=450, output_tokens=95,
        )
        with self.assertRaisesRegex(ValidationError, "external_model"):
            ResearchPacket(
                version="r2p.v1", run=hist_run, role="company_ownership", subject="B",
                attempt=1, status="complete", evidence=evidence, model_audit=audit,
            )
        allowed_manifest = hist_manifest.model_copy(update={"permitted_uses": ("paper", "external_model")})
        allowed_run = FrozenRun.from_screen(self.request, allowed_manifest, self.screen, "five-branch-v2")
        packet = ResearchPacket(
            version="r2p.v1", run=allowed_run, role="company_ownership", subject="B",
            attempt=1, status="complete", evidence=evidence, model_audit=audit,
        )
        self.assertEqual(ResearchPacket.model_validate_json(packet.model_dump_json()), packet)

        claim = Claim(
            subject="B", predicate="filing", statement="Fuel demand hedged",
            direction="reported", uncertainty="reported", citation="filing",
        )
        self.assertNotIn("evidence_quote", claim.model_dump(mode="json"))
        quoted = claim.model_copy(update={"evidence_quote": "62% of next-quarter fuel demand"})
        self.assertEqual(quoted.model_dump(mode="json")["evidence_quote"], "62% of next-quarter fuel demand")

        plan_fields = dict(
            version="r2p.v1", trial_id="hist-01", hypothesis="Prompt v2 improves Brier",
            data_class="historical", universe=("RELIANCE", "TCS"), market="NSE",
            incumbent=BookRef(experiment_id="champ", book_id="main"),
            challenger=BookRef(experiment_id="chall", book_id="main"),
            baseline="fictional-frequency-20-v1", candidate="lightgbm-sigmoid-v1",
            features="five-session-indicators-v1", training_start=self.day.previous_session,
            calibration_sessions=3, test_sessions=(self.day.session,), minimum_pairs=30,
            minimum_band_count=5, bands=(Decimal("0"), Decimal("0.5"), Decimal("1")),
            uncertainty="paired-session-bootstrap", max_drawdown=Decimal("0.05"),
            min_brier_gain=Decimal("0.01"), cash_start=Decimal("100000"),
            holding_code="RELIANCE", holding_venue="NSE", cost_assumptions="Delivery schedule v1",
            stress_multipliers=(Decimal("1"), Decimal("1.5")),
        )
        with self.assertRaisesRegex(ValidationError, "authorization_id"):
            TrialPlan.model_validate(plan_fields)
        with self.assertRaisesRegex(ValidationError, "incumbent_prompt"):
            TrialPlan.model_validate({**plan_fields, "authorization_id": "upstox-auth-1", "incumbent_prompt": "v1"})
        valid_plan = TrialPlan.model_validate({
            **plan_fields, "authorization_id": "upstox-auth-1", "reader_mode": "live_llm",
            "incumbent_prompt": "v1", "challenger_prompt": "v2",
        })
        self.assertEqual(TrialPlan.model_validate_json(valid_plan.model_dump_json()), valid_plan)
