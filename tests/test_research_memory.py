"""Task 6.2 [MEM-001]: Pre-ranking human_leads separation, dated supplier-graph cutoff, and post-eligibility weighting."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import os
import unittest
from uuid import uuid4

import psycopg
from psycopg import sql

from agentic_trading_lab.event_journal import ReplayScope
from agentic_trading_lab.exposure_graph import NodeRef, RelationshipRevision, append_relationship
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.mission_control import LeadQueryRequest, submit_lead_or_explanation
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.retrieval import (
    _research_passages,
    expand_dated_supplier_issuers,
    retrieve_separated_research,
    session_cutoff_ist,
)


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Requires disposable migration test cluster")
class ResearchMemoryRetrievalTests(unittest.TestCase):
    def setUp(self) -> None:
        socket = "host=/run/r2p-test connect_timeout=3"
        self.db_name = f"mem_ret_{uuid4().hex[:12]}"
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db_name)))
        self.addCleanup(self._drop_db, socket, self.db_name)
        self.dsn = f"{socket} dbname={self.db_name}"
        migrate_research_database(self.dsn)

    @staticmethod
    def _drop_db(socket: str, db_name: str) -> None:
        with psycopg.connect(f"{socket} dbname=postgres", autocommit=True) as owner:
            owner.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(db_name)))

    def _insert_doc(
        self,
        conn: psycopg.Connection,
        *,
        batch_id: str = "batch-mem-01",
        scope: str = "shared_fixture",
        experiment_id: str | None = None,
        book_id: str | None = None,
        evidence_id: str,
        revision_id: str,
        evidence_type: str = "note",
        issuer_id: str = "A",
        granularity: str = "corporate_announcement",
        source_path: str = "filings/doc.txt",
        available_at,
        requires_settlement: bool = False,
        settlement_status: str | None = None,
        settled_at=None,
        passage: str,
    ) -> None:
        doc_id, = conn.execute(
            """
            INSERT INTO research_v1.evidence_documents (
                batch_id, scope, experiment_id, book_id, data_class, evidence_id, revision_id,
                evidence_type, issuer_id, trading_horizon, scope_level, granularity, source_path,
                title, document_sha256, publication_status, access_roles, published_at, received_at,
                available_from, requires_settlement, settlement_status, settled_at
            ) VALUES (
                %s, %s, %s, %s, 'fictional', %s, %s,
                %s, %s, 'next_session', 'issuer', %s, %s,
                %s, repeat('1', 64), 'approved', ARRAY['paper_analyst'], %s, %s,
                %s, %s, %s, %s
            ) RETURNING document_id
            """,
            (
                batch_id, scope, experiment_id, book_id, evidence_id, revision_id,
                evidence_type, issuer_id, granularity, source_path,
                f"Title {revision_id}",
                available_at - timedelta(minutes=10),
                available_at - timedelta(minutes=5),
                available_at,
                requires_settlement,
                settlement_status,
                settled_at,
            ),
        ).fetchone()
        conn.execute(
            """
            INSERT INTO research_v1.evidence_passages (document_id, passage_id, heading, passage)
            VALUES (%s, 'p1', 'Disclosure', %s)
            """,
            (doc_id, passage),
        )

    def test_leads_late_supplier_links_unsettled_cases_and_sibling_books_never_displace_eligible_evidence(self) -> None:
        cutoff = session_cutoff_ist("2026-12-17", "09:00")
        req = ResearchRunRequest(
            version="r2p.v1",
            experiment_id="exp-mem",
            book_id="book-main",
            run_id="run-mem-17",
            market="BOTH",
            session="2026-12-17",
            horizon="next_session",
            batch_id="batch-mem-01",
            policy_version="fictional-long-only-v1",
        )

        # Submit an operator human lead loaded with repeated query keywords so it would outscore a terse filing if mixed
        submit_lead_or_explanation(
            self.dsn,
            LeadQueryRequest(
                mode="lead",
                prompt="turbine blade alloy shortage turbine blade alloy shortage turbine blade alloy",
                as_of=cutoff - timedelta(minutes=5),
                target_issuers=("A",),
            ),
        )

        rscope = ReplayScope(experiment_id="exp-mem", book_id="book-main", replay_id="rep-mem", calendar_version="dec-v1")
        with psycopg.connect(self.dsn) as conn:
            conn.execute(
                """
                INSERT INTO research_v1.books (experiment_id, book_id, policy_version, book_mode)
                VALUES ('exp-mem', 'book-main', 'fictional-long-only-v1', 'single_exit_first'),
                       ('exp-mem', 'book-sibling', 'fictional-long-only-v1', 'single_exit_first')
                """
            )
            # Cyclic 3-issuer pre-cutoff supplier graph: A -> B -> C -> A (available 08:30 IST)
            for idx, (src_id, tgt_id, avail_ts) in enumerate((
                ("A", "B", cutoff - timedelta(minutes=30)),
                ("B", "C", cutoff - timedelta(minutes=25)),
                ("C", "A", cutoff - timedelta(minutes=20)),
                # 4th supplier link C -> D arriving AFTER cutoff at 09:05 IST!
                ("C", "D", cutoff + timedelta(minutes=5)),
            ), start=1):
                append_relationship(
                    conn,
                    rscope,
                    RelationshipRevision(
                        source_id="fixture-exchange",
                        origin_id=f"sup-{idx}",
                        event_id=f"ev-sup-{idx}",
                        revision=1,
                        published_at=avail_ts - timedelta(minutes=5),
                        received_at=avail_ts - timedelta(minutes=1),
                        available_from=avail_ts,
                        source_node=NodeRef(kind="company", node_id=src_id, label=f"Issuer {src_id}"),
                        target_node=NodeRef(kind="company", node_id=tgt_id, label=f"Issuer {tgt_id}"),
                        channel="supply_chain",
                        direction="negative",
                        effective_from=date(2026, 12, 1),
                        strength=Decimal("0.5"),
                        uncertainty="medium",
                        evidence_ref=f"ref-sup-{idx}",
                        rationale=f"Supply link {src_id}->{tgt_id}",
                    ),
                )

            # Eligible pre-cutoff primary disclosures on A (older) and C (recent volatile regime)
            self._insert_doc(
                conn,
                evidence_id="ev-a-old",
                revision_id="rev-a-old",
                issuer_id="A",
                available_at=cutoff - timedelta(days=30),
                passage="Audited turbine blade alloy contract schedule for Issuer A.",
            )
            self._insert_doc(
                conn,
                evidence_id="ev-c-fresh",
                revision_id="rev-c-fresh",
                issuer_id="C",
                available_at=cutoff - timedelta(hours=2),
                passage="Volatile regime update: Supplier C turbine blade alloy delivery confirmed.",
            )
            # Late supplier D disclosure (would leak if 09:05 IST C->D link were traversed!)
            self._insert_doc(
                conn,
                evidence_id="ev-d-leak",
                revision_id="rev-d-leak",
                issuer_id="D",
                available_at=cutoff - timedelta(hours=3),
                passage="turbine blade alloy turbine blade alloy on D",
            )
            # Unsettled case in same book (requires_settlement=True, settlement_status='unsettled', settled_at=None)
            self._insert_doc(
                conn,
                scope="book",
                experiment_id="exp-mem",
                book_id="book-main",
                evidence_id="ev-unsettled",
                revision_id="rev-unsettled",
                evidence_type="settled_case",
                issuer_id="A",
                available_at=cutoff - timedelta(hours=4),
                requires_settlement=True,
                settlement_status="unsettled",
                settled_at=None,
                passage="turbine blade alloy turbine blade alloy unsettled case",
            )
            # Sibling-book record (book-sibling != book-main)
            self._insert_doc(
                conn,
                scope="book",
                experiment_id="exp-mem",
                book_id="book-sibling",
                evidence_id="ev-sibling",
                revision_id="rev-sibling",
                evidence_type="settled_case",
                issuer_id="A",
                available_at=cutoff - timedelta(hours=12),
                requires_settlement=True,
                settlement_status="settled",
                settled_at=cutoff - timedelta(days=1),
                passage="turbine blade alloy turbine blade alloy sibling book",
            )

        with psycopg.connect(self.dsn) as conn:
            # 1) Cyclic traversal A->B->C->A terminates cleanly and excludes 09:05 IST link to D
            traversed = expand_dated_supplier_issuers(conn, seed_issuers=["A"], cutoff=cutoff, max_hops=5)
            self.assertEqual(set(traversed), {"A", "B", "C"})
            self.assertEqual(len(traversed), 3)

            # 2) Even with limit=1, the unverified human lead NEVER displaces eligible primary filing
            top1 = _research_passages(conn, req, ["A"], "turbine blade alloy", None, 1)
            self.assertEqual(len(top1), 1)
            self.assertEqual(top1[0]["revision_id"], "rev-a-old")

            # 3) Graph-assisted retrieval with post-eligibility ageing + regime weighting ranks recent volatile C first,
            #    keeps A, and strictly excludes D, unsettled cases, sibling books, and unverified leads without duplicates!
            sep = retrieve_separated_research(
                conn,
                req,
                ["A"],
                "turbine blade alloy",
                limit=10,
                expand_supplier_graph=True,
                ageing_half_life_days=7.0,
                active_regime="volatile",
            )
            verified_revs = [row["revision_id"] for row in sep["verified_passages"]]
            self.assertEqual(verified_revs, ["rev-c-fresh", "rev-a-old"])
            self.assertEqual(len(sep["unverified_leads"]), 1)
            self.assertEqual(sep["unverified_leads"][0]["trust_level"], "unverified_lead")


if __name__ == "__main__":
    unittest.main()
