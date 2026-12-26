"""Task 5.3 [RISK-001]: Cross-sector joint factor-exposure caps with independent mandatory exit review."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
import unittest

from agentic_trading_lab.exposure_graph import NodeRef, RelationshipPack, RelationshipRevision, build_exposure_graph
from agentic_trading_lab.fictional_market import market_day, opening_observations
from agentic_trading_lab.market import SINGLE_NAME_LIMIT, scan_market
from agentic_trading_lab.multi_position import Position, multi_step
from agentic_trading_lab.retrieval import session_cutoff_ist


class MultiPositionJointFactorRiskTests(unittest.TestCase):
    def test_cross_sector_joint_factor_cap_vetoes_correlated_buy_while_mandatory_exit_stays_active(self) -> None:
        cutoff = session_cutoff_ist("2026-12-17", "09:00")
        open_at = session_cutoff_ist("2026-12-17", "09:16")
        decision = scan_market(market_day("2026-12-17"))

        # Identify the qualifying leader from decision (e.g., B in Passenger airlines)
        assert decision.selected is not None
        leader_rank = next(r for r in decision.ranked if r.candidate.security.code == decision.selected)
        leader_code = leader_rank.candidate.security.code
        leader_sector = leader_rank.candidate.security.industry

        # Construct two existing holdings in DIFFERENTLY LABELLED sectors:
        # 1) Holding 'X_CARGO' in 'Air cargo' (held & still qualifying via displaced SKIP so it stays held partially,
        #    carrying heavy negative 'oil' sensitivity -0.90 on ~INR 14,000 surviving notional)
        # 2) Holding 'Z_DUE' in 'Logistics' that is no longer eligible -> MUST undergo mandatory EXIT independently!
        fake_displaced = replace(
            leader_rank,
            candidate=replace(
                leader_rank.candidate,
                security=replace(
                    leader_rank.candidate.security,
                    code="X_CARGO",
                    issuer="Express Cargo Ltd",
                    industry="Air cargo",
                ),
            ),
            rank=2,
            action="SKIP",
            reasons=(SINGLE_NAME_LIMIT,),
        )
        augmented_decision = replace(decision, ranked=(*decision.ranked, fake_displaced))
        self.assertNotEqual(leader_sector, "Air cargo")

        rel_ts = cutoff - timedelta(hours=2)
        pack = RelationshipPack(
            relationship_version="exposure-rel.v1",
            relationships=(
                RelationshipRevision(
                    source_id="fixture-exchange",
                    origin_id="oil-leader",
                    event_id="ev-oil-leader",
                    revision=1,
                    published_at=rel_ts - timedelta(minutes=5),
                    received_at=rel_ts - timedelta(minutes=1),
                    available_from=rel_ts,
                    source_node=NodeRef(kind="factor", node_id="oil", label="Crude Oil"),
                    target_node=NodeRef(kind="company", node_id=leader_code, label=leader_code),
                    channel="input_cost",
                    direction="negative",
                    effective_from=date(2026, 12, 1),
                    strength=Decimal("0.90"),
                    uncertainty="low",
                    evidence_ref="ref-1",
                    rationale="Direct fuel sensitivity on airline leader",
                ),
                RelationshipRevision(
                    source_id="fixture-exchange",
                    origin_id="oil-cargo",
                    event_id="ev-oil-cargo",
                    revision=1,
                    published_at=rel_ts - timedelta(minutes=5),
                    received_at=rel_ts - timedelta(minutes=1),
                    available_from=rel_ts,
                    source_node=NodeRef(kind="factor", node_id="oil", label="Crude Oil"),
                    target_node=NodeRef(kind="company", node_id="X_CARGO", label="Express Cargo"),
                    channel="input_cost",
                    direction="negative",
                    effective_from=date(2026, 12, 1),
                    strength=Decimal("0.90"),
                    uncertainty="low",
                    evidence_ref="ref-2",
                    rationale="Correlated fuel sensitivity in Air cargo sector",
                ),
            ),
        )
        graph = build_exposure_graph(pack, cutoff)

        # Previous checkpoint at step 1 (prior session 2026-12-16 -> next_session 2026-12-17)
        prev_checkpoint = {
            "book_mode": "multi_position_v1",
            "step": 1,
            "cutoff": "2026-12-16T09:00:00+05:30",
            "next_session": "2026-12-17",
            "cash": "70000.00",
            "unsettled": "0.00",
            "fees": "0.00",
            "equity": "98000.00",
            "peak_equity": "98000.00",
            "daily_loss": "0.00",
            "drawdown": "0.00",
            "positions": [
                {
                    "code": "X_CARGO",
                    "venue": "NSE",
                    "issuer": "Express Cargo Ltd",
                    "sector": "Air cargo",
                    "shares": 28,
                    "basis_inr": "28000.00",
                    "mark": "1000.00",
                    "due": 0,
                },
                {
                    "code": "Z_DUE",
                    "venue": "NSE",
                    "issuer": "Zeta Logistics",
                    "sector": "Surface logistics",
                    "shares": 10,
                    "basis_inr": "5000.00",
                    "mark": "500.00",
                    "due": 10,
                },
            ],
            "reviews": [],
            "reservations": [],
            "fills": [],
            "blocks": [],
        }

        # Surviving X_CARGO after 50% displaced reduction = 14 shares * 1000 = 14,000 INR -> |0.90| * 14,000 = 12,600 INR oil exposure.
        # Adding leader_code (6,000 INR notional * |0.90| = 5,400 INR) -> 12,600 + 5,400 = 18,000 INR > oil cap 15,000 INR!
        # Sector cap (25,000 INR) and Issuer cap (15,000 INR) would BOTH allow leader_code because sectors & issuers differ!
        without_graph = multi_step(
            step=2,
            at=cutoff,
            previous=prev_checkpoint,
            decision=augmented_decision,
            blocked_reason=None,
            quotes={},
        )
        self.assertEqual([r["code"] for r in without_graph["reservations"]], [leader_code])

        with_graph = multi_step(
            step=2,
            at=cutoff,
            previous=prev_checkpoint,
            decision=augmented_decision,
            blocked_reason=None,
            quotes={},
            exposure_graph=graph,
            factor_caps={"oil": Decimal("15000"), "usdinr": Decimal("15000")},
        )
        # Correlated buy across differently labelled sectors is VETOED by Joint factor cap (oil)!
        self.assertEqual(with_graph["reservations"], [])
        self.assertIn(f"{leader_code}: Joint factor cap (oil)", with_graph["status"])

        # Mandatory EXIT on Z_DUE and REDUCE on X_CARGO remain completely independent and active!
        reviews_by_code = {r["code"]: r for r in with_graph["reviews"]}
        self.assertEqual(reviews_by_code["Z_DUE"]["action"], "EXIT")
        self.assertEqual(reviews_by_code["Z_DUE"]["quantity"], 10)
        self.assertEqual(reviews_by_code["X_CARGO"]["action"], "REDUCE")
        self.assertEqual(reviews_by_code["X_CARGO"]["quantity"], 14)

        # Verify opening step executes the mandatory exit cleanly
        base_quotes = {
            (code, venue): quote
            for (d, code, venue), quote in opening_observations().items()
            if d == date(2026, 12, 17)
        }
        from agentic_trading_lab.simulator import Opening
        base_quotes[("Z_DUE", "NSE")] = Opening(price=Decimal("505.00"), known_at=open_at, capacity=100, comparable=True)
        base_quotes[("X_CARGO", "NSE")] = Opening(price=Decimal("1002.00"), known_at=open_at, capacity=100, comparable=True)
        opened = multi_step(
            step=3,
            at=open_at,
            previous={**with_graph, "step": 2},
            decision=None,
            blocked_reason=None,
            quotes=base_quotes,
            exposure_graph=graph,
            factor_caps={"oil": Decimal("15000"), "usdinr": Decimal("15000")},
        )
        fill_actions = {(f["code"], f["action"]) for f in opened["fills"]}
        self.assertIn(("Z_DUE", "EXIT"), fill_actions)
        self.assertFalse(any("BUY" in f["action"] for f in opened["fills"]))


if __name__ == "__main__":
    unittest.main()
