"""End-to-end Phase 2 offline transport rehearsal across PostgreSQL, DuckDB/Parquet, and MLflow."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
from mlflow.tracking import MlflowClient
import psycopg
from psycopg import sql
from upstox_fixtures import candle_evidence, instrument_file, opening_capture

from agentic_trading_lab.evaluation import evaluate_trial
from agentic_trading_lab.market import Fact, Move, market_digest
from agentic_trading_lab.market_snapshot import read_snapshot
from agentic_trading_lab.retrieval import session_cutoff_ist
from agentic_trading_lab.historical_market import (
    HistoricalMarket,
    UpstoxAnalyticsCollector,
    _policy_from_manifest,
    merge_batch_releases,
)
from agentic_trading_lab.indian_ingestion import (
    EmbeddingBatchSpec,
    ExchangeDisclosureCollector,
    MacroReleaseCollector,
    ParticipantFlowCollector,
    ResearchEvidenceWriter,
    require_ingestion_grants,
)
from agentic_trading_lab.llm_reader import DeterministicHashEmbeddingAdapter, LiveLLMReader, TokenBudget
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.research_contracts import ResearchRunRequest
from agentic_trading_lab.research_context import BRANCHES, freeze_research
from agentic_trading_lab.research_runs import book_policy, research_run
from agentic_trading_lab.run_status import run_status, verified_export
from agentic_trading_lab.supervised_book import AdvanceRequest, advance_book
from agentic_trading_lab.supervised_metrics import research_metrics
from agentic_trading_lab.tracking_exports import reconcile_export
from agentic_trading_lab.trial_store import TrialReview, record_review, register_trial, trial_receipt
from agentic_trading_lab.walk_forward import BookRef, TrialPlan


def _trading_calendar() -> list[str]:
    days = []
    cur = date(2026, 11, 2)
    while cur <= date(2026, 12, 23):
        if cur.weekday() < 5:
            days.append(cur.isoformat())
        cur += timedelta(days=1)
    return days


@unittest.skipUnless(os.environ.get("R2P_MIGRATION_TEST") == "1", "Needs isolated r2p-migration-test socket.")
class Phase2IntegratedAcceptanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = f"r2p_p2_e2e_{uuid4().hex[:10]}"
        self.admin_postgres = "host=/run/r2p-test connect_timeout=3 dbname=postgres"
        with psycopg.connect(self.admin_postgres, autocommit=True) as owner:
            owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(self.db)))
            for role in ("r2p_reader", "r2p_checkpoint", "r2p_tracking", "r2p_ingest", "r2p_trial", "r2p_review"):
                owner.execute(
                    sql.SQL(
                        "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = {}) "
                        "THEN CREATE ROLE {} LOGIN NOINHERIT; END IF; END $$"
                    ).format(sql.Literal(role), sql.Identifier(role))
                )
        self.owner_dsn = f"host=/run/r2p-test connect_timeout=3 dbname={self.db}"
        migrate_research_database(self.owner_dsn)

        access_sql = (
            Path("scripts/supervised-access.sql")
            .read_text(encoding="utf-8")
            .replace("\\set ON_ERROR_STOP on\n", "")
            .replace("current_setting('cluster_name') <> 'r2p-supervised-test'",
                     "current_setting('cluster_name') <> 'r2p-migration-test'")
            .replace("current_database() <> 'postgres'", f"current_database() <> '{self.db}'")
            .replace("current_user <> 'postgres'", "current_user <> 'www-data'")
            .replace("ON DATABASE postgres", f"ON DATABASE {self.db}")
            .replace("IN DATABASE postgres", f"IN DATABASE {self.db}")
        )
        with psycopg.connect(self.owner_dsn, autocommit=True) as owner:
            owner.execute(access_sql)

    def tearDown(self) -> None:
        with psycopg.connect(self.admin_postgres, autocommit=True) as owner:
            owner.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                (self.db,),
            )
            owner.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(self.db)))

    def role_dsn(self, role: str) -> str:
        return f"postgresql:///{self.db}?host=/run/r2p-test&options=-c%20role%3D{role}"

    def test_end_to_end_historical_ingestion_llm_recheck_multi_position_mlflow_and_evaluation(self) -> None:
        sessions = _trading_calendar()
        test_sessions = ("2026-12-17", "2026-12-18", "2026-12-21")
        book_sessions = ("2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22")

        policy_dict = {
            "source_id": "upstox-nse-bse-rehearsal-v1",
            "batch_id": "rehearsal-dec-2026",
            "data_class": "historical",
            "authorization_id": "auth-rehearsal-01",
            "coverage": {"market": "complete", "company": "complete", "participants": "complete", "macro": "complete"},
            "permitted_uses": ["paper", "external_model", "replay"],
            "prohibited_uses": [],
            "expires_at": "2028-12-31T00:00:00+00:00",
            "universe": "fixed-sample-nse-bse-2-issuers",
        }
        policy = _policy_from_manifest(policy_dict)

        with tempfile.TemporaryDirectory() as tmp, \
                patch.dict(os.environ, OMNIROUTE_READER_MODEL="vio/approved-local-qwen-v1",
                           READER_DEEP_MODEL="vio/critic", OMNIROUTE_DEEP_MODEL="vio/critic",
                           READER_API_KEY_FILE="/run/secrets/omniroute_reader", READER_API_KEY=""), \
                patch("agentic_trading_lab.llm_reader.read_secret", return_value="rehearsal-local-gateway-key"):
            batch_dir = Path(tmp) / "data" / "market" / "rehearsal-dec-2026"
            mlflow_dir = Path(tmp) / "mlruns"

            # 1. Deterministic Upstox Analytics collection into DuckDB/Parquet
            evidence = {}
            masters = {}
            candles = {}
            for venue, code, isin, series, cost, liquidity, initial in (
                ("NSE", "INFY", "INE009A01021", "EQ", 15, 600000, 520),
                ("BSE", "TCS", "INE467B01029", "A", 16, 550000, 610),
            ):
                key = f"{venue}_EQ|{isin}"
                masters[f"/market-quote/instruments/exchange/{venue}.json.gz"] = instrument_file([{
                    "code": code, "isin": isin, "name": code, "industry": "IT",
                    "segment": f"{venue}_EQ", "instrument_key": key, "trading_symbol": code,
                    "series": series, "cost_inr": cost, "liquidity": liquidity, "valid_from": "2020-01-01",
                    "published_at": "2026-10-15T00:00:00Z",
                }], evidence)
                history = []
                for idx, day_s in enumerate(sessions):
                    if day_s <= "2026-12-22":
                        base = initial + idx * (3 if idx % 2 == 0 else -1)
                        history.append([f"{day_s}T00:00:00+05:30", base, base + 8, base - 5, base + 4, 250000, 0])
                candle_evidence(evidence, key, "1d", history)
                candles[f"/v3/historical-candle/{key}/days/1/2026-12-22/2026-11-02"] = history
            captures = {
                day: opening_capture(evidence, day, [
                    ("NSE_EQ:INFY", "NSE_EQ|INE009A01021", 590 + offset, 180000),
                    ("BSE_EQ:TCS", "BSE_EQ|INE467B01029", 680 + offset, 160000),
                ], seconds=30) for day, offset in zip(book_sessions, (0, 12, 25, 34), strict=True)
            }

            def upstox_handler(req: httpx.Request) -> httpx.Response:
                p = req.url.path
                self.assertEqual(req.method, "GET")
                if p in masters:
                    return httpx.Response(200, json=masters[p])
                if p in candles:
                    return httpx.Response(200, json={"status": "success", "data": {"candles": candles[p]}})
                if p in ("/v2/fundamentals/INE009A01021/corporate-actions",
                         "/v2/fundamentals/INE467B01029/corporate-actions"):
                    return httpx.Response(200, json={"status": "success", "data": []})
                return httpx.Response(404)

            bars = {
                "source_policy": policy_dict, "terms_sha256": "a" * 64,
                "start_date": "2026-11-02", "end_date": "2026-12-22",
                "sessions": sessions, "expected_listings": 2, "opening_sessions": book_sessions,
                "opening_captures": captures, "evidence": evidence,
            }
            with psycopg.connect(self.owner_dsn) as owner:
                owner.execute("""
                    INSERT INTO research_v1.source_authorizations
                        (authorization_id, source_id, data_class, permitted_uses, expires_at, terms_sha256, recorded_at)
                    VALUES (%s,%s,'historical',%s,%s,repeat('a',64),'2026-01-01 00:00:00+00')
                """, (policy.authorization_id, policy.source_id, list(policy.permitted_uses), policy.expires_at))
                owner.execute("""
                    INSERT INTO research_v1.ingestion_grants
                        (authorization_id, batch_id, revision_sha256, purpose, destination, granted_at)
                    VALUES (%s,%s,%s,'paper','local','2026-01-01 00:00:00+00')
                """, (policy.authorization_id, policy.batch_id, market_digest({"bars": bars})))

            def check_bars():
                with psycopg.connect(self.role_dsn("r2p_ingest")) as conn:
                    require_ingestion_grants(conn, policy, bars["terms_sha256"],
                                             at=datetime(2026, 12, 16, 12, tzinfo=UTC),
                                             revisions={market_digest({"bars": bars})})

            upstox = UpstoxAnalyticsCollector(
                policy, check_grant=check_bars, token="ro-analytics-token",
                evidence=evidence,
                transport=httpx.MockTransport(upstox_handler), at=datetime(2026, 12, 16, 12, 0, tzinfo=UTC),
            )
            upstox.collect_batch(
                batch_dir, start_date=bars["start_date"], end_date=bars["end_date"], sessions=sessions,
                expected_listings=2, opening_sessions=book_sessions, opening_captures=captures,
            )

            # 2. Four-family evidence + 8-D embeddings written strictly as restricted role r2p_ingest
            exch = ExchangeDisclosureCollector(policy, at=datetime(2026, 12, 16, 14, 0, tzinfo=UTC))
            corp_docs = exch.collect_corporate_announcements([
                {
                    "venue": "NSE", "issuer_id": "INFY", "evidence_id": "ann-infy-q2",
                    "title": "INFY Q2 Filing",
                    "body": "Constant currency revenue grew 4.2 percent with operating margin at 21.1 percent.",
                    "published_at": "2026-12-15T18:00:00+05:30", "received_at": "2026-12-15T18:05:00+05:30",
                },
                {
                    "venue": "BSE", "issuer_id": "TCS", "evidence_id": "ann-tcs-q2",
                    "title": "TCS Q2 Filing",
                    "body": "BFSI order book expanded to USD 8.6 billion with steady operating cash conversion.",
                    "published_at": "2026-12-15T18:10:00+05:30", "received_at": "2026-12-15T18:15:00+05:30",
                },
            ])
            own_docs = exch.collect_shareholding_disclosures([
                {
                    "venue": "NSE", "issuer_id": "INFY", "evidence_id": "shp-infy-q2",
                    "period": "2026-09-30", "quantity": 0,
                    "promoter_pct": "14.61", "pledged_pct_of_promoter": "0.0", "public_pct": "85.39",
                    "published_at": "2026-12-15T19:00:00+05:30", "received_at": "2026-12-15T19:05:00+05:30",
                },
                {
                    "venue": "BSE", "issuer_id": "TCS", "evidence_id": "shp-tcs-q2",
                    "period": "2026-09-30", "quantity": 0,
                    "promoter_pct": "71.77", "pledged_pct_of_promoter": "0.0", "public_pct": "28.23",
                    "published_at": "2026-12-15T19:10:00+05:30", "received_at": "2026-12-15T19:15:00+05:30",
                },
            ])
            flow_docs = ParticipantFlowCollector(policy, at=datetime(2026, 12, 16, 14, 0, tzinfo=UTC)).collect_flows([
                {
                    "observation_date": "2026-12-16", "participant": "FII_DII", "segment": "cash",
                    "gross_buy_crore": "14200.00", "gross_sell_crore": "13100.00", "net_crore": "1100.00",
                    "published_at": "2026-12-16T18:30:00+05:30", "received_at": "2026-12-16T18:35:00+05:30",
                },
            ])
            macro_res = MacroReleaseCollector(policy, at=datetime(2026, 12, 16, 14, 0, tzinfo=UTC)).collect_releases(
                [
                    {
                        "provider": "FBIL", "series_id": "USDINR_REF", "observation_date": "2026-12-16",
                        "value": "84.40", "unit": "INR_per_USD", "revision": 1,
                        "published_at": "2026-12-16T13:30:00+05:30", "received_at": "2026-12-16T13:35:00+05:30",
                    },
                    {
                        "provider": "US_EIA", "series_id": "BRENT_SPOT", "observation_date": "2026-12-15",
                        "value": "73.20", "unit": "USD_per_bbl", "revision": 1,
                        "published_at": "2026-12-16T02:00:00+00:00", "received_at": "2026-12-16T02:05:00+00:00",
                    },
                ],
            )

            embedder = DeterministicHashEmbeddingAdapter(dimensions=8, vector_version="hash-8d-v1")
            documents = [*corp_docs, *own_docs, *flow_docs, *macro_res.documents]
            with psycopg.connect(self.owner_dsn) as owner:
                for doc in documents:
                    owner.execute("""
                        INSERT INTO research_v1.ingestion_grants
                            (authorization_id, batch_id, revision_sha256, purpose, destination, granted_at)
                        VALUES (%s,%s,%s,'paper','local','2026-01-01 00:00:00+00')
                    """, (policy.authorization_id, policy.batch_id, doc.revision_digest()))
            ingest_receipt = ResearchEvidenceWriter(self.role_dsn("r2p_ingest")).write(
                source_policy=policy,
                terms_sha256="a" * 64,
                documents=documents,
                embedding_spec=EmbeddingBatchSpec(
                    vector_version="hash-8d-v1",
                    dimensions=8,
                    provider_mode="local_approved",
                    model_id="deterministic-hash-8d",
                    embed_fn=lambda texts: embedder.embed(texts, permitted_uses=policy.permitted_uses),
                ),
                at=datetime(2026, 12, 16, 15, 0, tzinfo=UTC),
            )
            self.assertEqual(ingest_receipt.inserted_documents, 7)
            self.assertGreater(ingest_receipt.inserted_embeddings, 0)
            merge_batch_releases(batch_dir, macro_res.releases)

            # 3. Preregister historical TrialPlan strictly via r2p_trial BEFORE opening either book
            base_plan = TrialPlan.model_validate_json(
                Path("fixtures/research-to-paper/evaluation-plan.json").read_bytes()
            )
            plan = base_plan.model_copy(update={
                "trial_id": "phase2-rehearsal-trial-01",
                "data_class": "historical",
                "authorization_id": "auth-rehearsal-01",
                "universe": ("INFY", "TCS"),
                "training_start": date(2026, 11, 10),
                "calibration_sessions": 3,
                "test_sessions": tuple(date.fromisoformat(s) for s in test_sessions),
                "candidate": "lightgbm-sigmoid-v1",
                "incumbent": BookRef(experiment_id="p2-exp-inc", book_id="book-main"),
                "challenger": BookRef(experiment_id="p2-exp-chal", book_id="book-main"),
                "reader_mode": "live_llm",
                "incumbent_prompt": "specialist-v1",
                "challenger_prompt": "specialist-v2",
                "holding_code": "INFY",
                "holding_venue": "NSE",
            })
            register_trial(self.role_dsn("r2p_trial"), plan)

            # 4. Run 5-branch LiveLLMReader across both books (with deliberate first-pass Critic recheck!)
            recheck_triggered = {"count": 0, "resolved": 0}

            def make_llm_reader(prompt_version: str) -> LiveLLMReader:
                async def llm_handler(req: httpx.Request) -> httpx.Response:
                    body = json.loads(req.content.decode("utf-8"))
                    user_msg = body["messages"][1]["content"]
                    payload = json.loads(user_msg)
                    if body["model"] == "vio/critic":
                        return httpx.Response(200, json={
                            "model": "vio/critic", "usage": {"prompt_tokens": 100, "completion_tokens": 40},
                            "choices": [{"message": {"content": json.dumps({
                                "snapshot_hash": payload["snapshot_hash"], "verdict": "pass",
                                "citations": sorted({claim[0] for claim in payload["claims"]}),
                            })}}],
                        })
                    role = payload["role"]
                    subject = payload["subject"]
                    objection = payload["objection_to_resolve"]
                    excerpts = payload["excerpts"]

                    if objection is not None:
                        recheck_triggered["resolved"] += 1

                    # Deliberately emit a fabricated quote on the first pass of INFY company_ownership
                    # in specialist-v2 to prove the Critic triggers a single bounded recheck and attempt 2 succeeds!
                    if (
                        prompt_version == "specialist-v2"
                        and subject == "INFY"
                        and role == "company_ownership"
                        and objection is None
                        and recheck_triggered["count"] == 0
                        and excerpts
                    ):
                        recheck_triggered["count"] += 1
                        first_ex = excerpts[0]
                        content = {
                            "claims": [{
                                "subject": first_ex["subject"],
                                "predicate": first_ex["category"],
                                "statement": first_ex["text"],
                                "direction": "reported",
                                "uncertainty": "reported",
                                "citation": first_ex["ref"],
                                "value": first_ex["value"],
                                "unit": first_ex["unit"],
                                "evidence_quote": "THIS QUOTE DOES NOT EXIST IN ANY FILING",
                            }],
                            "addressed": [],
                            "hypotheses": [f"{prompt_version}:{role}:{subject}:attempt1"],
                        }
                    else:
                        claims = []
                        addressed = []
                        for item in excerpts:
                            val = item["value"]
                            direction = "reported"
                            uncertainty = "reported"
                            if val is not None:
                                dec_v = float(val)
                                direction = "up" if dec_v > 0 else "down" if dec_v < 0 else "flat"
                                if item["category"] in ("liquidity", "volatility"):
                                    direction = "level"
                                uncertainty = "calculated"
                            if item["granularity"] == "exchange_aggregate":
                                uncertainty = "provisional"
                            if item["category"] in ("challenge", "counterexample"):
                                addressed.append(item["ref"])
                            text = item["text"]
                            quote = " ".join(text.split())[:140]
                            claims.append({
                                "subject": item["subject"],
                                "predicate": item["category"],
                                "statement": text,
                                "direction": direction,
                                "uncertainty": uncertainty,
                                "citation": item["ref"],
                                "value": val,
                                "unit": item["unit"],
                                "evidence_quote": quote,
                            })
                        content = {
                            "claims": claims,
                            "addressed": addressed,
                            "hypotheses": [f"{prompt_version}:{role}:{subject}"],
                        }
                    return httpx.Response(200, json={
                        "id": "chatcmpl-rehearsal",
                        "model": "approved-local-qwen-v1",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(content)}}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
                    })

                return LiveLLMReader(
                    api_base="https://omniroute-runtime:20128/v1",
                    model_id="vio/approved-local-qwen-v1",
                    route_class="omniroute",
                    prompt_version=prompt_version,
                    timeout_seconds=5,
                    budget=TokenBudget(max_requests=200, max_total_tokens=500_000),
                    transport=httpx.MockTransport(llm_handler),
                )

            filing_at = datetime(2026, 12, 15, 12, 30, tzinfo=UTC)
            facts = (
                Fact(
                    issuer="INFY", document="F-INFY-Q2", revision=1, kind="filing",
                    text="INFY Q2 constant currency revenue grew 4.2 percent with operating margin 21.1 percent.",
                    source="NSE", published_at=filing_at, received_at=filing_at, available_at=filing_at,
                ),
                Fact(
                    issuer="TCS", document="F-TCS-Q2", revision=1, kind="filing",
                    text="TCS Q2 BFSI order book expanded to USD 8.6 billion with steady cash conversion.",
                    source="BSE", published_at=filing_at, received_at=filing_at, available_at=filing_at,
                ),
                Fact(
                    issuer="GLOBAL", document="G-MACRO-DEC", revision=1, kind="macro",
                    text="Global IT spending outlook steady alongside FBIL USDINR 84.40 reference rate.",
                    source="Macro", published_at=filing_at, received_at=filing_at, available_at=filing_at,
                ),
            )
            benchmarks = tuple(
                Move(
                    series=series_name,
                    end_session=date.fromisoformat(day_s),
                    known_at=session_cutoff_ist(day_s, "09:16"),
                    change_inr=Decimal(str(18 if idx % 2 == 0 else -11)),
                )
                for idx, day_s in enumerate(sessions)
                if day_s <= "2026-12-22"
                for series_name in ("sector", "market")
            )
            market_port = HistoricalMarket(
                batch_dir, source_policy=policy, facts=facts, benchmarks=benchmarks,
            )
            all_quotes = market_port.all_opening_quotes()
            query_vec = tuple(embedder.embed(["IT revenue margin USDINR FII flow"], permitted_uses=policy.permitted_uses)[0])
            os.environ["MLFLOW_ALLOW_FILE_STORE"] = "true"
            mlflow_client = MlflowClient(tracking_uri=f"file://{mlflow_dir}")

            for book_ref, prompt_ver in (
                (plan.incumbent, "specialist-v1"),
                (plan.challenger, "specialist-v2"),
            ):
                llm = make_llm_reader(prompt_ver)
                last_run_id = None
                for step_idx in range(len(book_sessions) * 2):
                    sess_idx = min(step_idx // 2, len(test_sessions) - 1)
                    sess = test_sessions[sess_idx]
                    run_id = f"{book_ref.experiment_id}-{sess}"
                    req = ResearchRunRequest(
                        version="r2p.v1",
                        run_id=run_id,
                        experiment_id=book_ref.experiment_id,
                        book_id=book_ref.book_id,
                        market="BOTH",
                        session=sess,
                        horizon="next_session",
                        batch_id=policy.batch_id,
                        policy_version="multi_position_v1",
                    )
                    if step_idx % 2 == 0 and step_idx // 2 < len(test_sessions):
                        snapshot = read_snapshot(req, market_port, at=req.cutoff, policy=book_policy(req.policy_version),
                                                 allow_historical=True)
                        context = freeze_research(
                            req, snapshot, self.role_dsn("r2p_reader"), query="IT revenue margin USDINR FII flow",
                            vector=query_vec, vector_version="hash-8d-v1", vector_model_id="deterministic-hash-8d",
                            allow_historical=True,
                        )
                        inputs = {pair for role in BRANCHES for q in context.questions(role) for pair in q.reader_inputs()}
                        with psycopg.connect(self.owner_dsn) as owner:
                            for source, revision in inputs:
                                owner.execute("""
                                    INSERT INTO research_v1.ingestion_grants
                                        (authorization_id, batch_id, revision_sha256, purpose, destination)
                                    SELECT %s,%s,%s,'external_model',unnest(%s::text[]) ON CONFLICT DO NOTHING
                                """, (source.authorization_id, source.batch_id, revision,
                                      [llm.destination, llm.deep_destination]))
                        verdict = asyncio.run(
                            research_run(
                                req,
                                reader_dsn=self.role_dsn("r2p_reader"),
                                checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
                                reader=llm,
                                port=market_port,
                                allow_historical=True,
                                require_external_model=True,
                                query="IT revenue margin USDINR FII flow",
                                vector=query_vec,
                                vector_version="hash-8d-v1",
                                vector_model_id="deterministic-hash-8d",
                            )
                        )
                        self.assertIsNotNone(verdict.decision)
                        last_run_id = run_id

                    # 5. Gateway-offline simulation, status read, verified Markdown export, and MLflow outbox!
                    saved_step = advance_book(
                        self.role_dsn("r2p_checkpoint"),
                        AdvanceRequest(request=req, step=step_idx, generation=0),
                        reader_dsn=self.role_dsn("r2p_reader"),
                        sessions_override=book_sessions,
                        observations_override=all_quotes,
                    )
                    if saved_step.get("pending_export_id"):
                        prior_sess = test_sessions[(step_idx // 2) - 1]
                        prior_run_id = f"{book_ref.experiment_id}-{prior_sess}"
                        exp_res = reconcile_export(
                            self.role_dsn("r2p_checkpoint"),
                            prior_run_id,
                            saved_step["pending_export_id"],
                            client=mlflow_client,
                        )
                        self.assertEqual(exp_res["status"], "confirmed")

                # Verify status, verified Markdown export, replay, and Prometheus metrics with gateway offline!
                dead_llm = LiveLLMReader(
                    api_base="https://omniroute-runtime:20128/v1",
                    model_id="vio/approved-local-qwen-v1",
                    route_class="omniroute",
                    prompt_version=prompt_ver,
                    transport=httpx.MockTransport(
                        lambda r: (_ for _ in ()).throw(AssertionError("Gateway contacted during completed replay!"))
                    ),
                )
                replay_verdict = asyncio.run(
                    research_run(
                        ResearchRunRequest(
                            version="r2p.v1",
                            run_id=last_run_id,
                            experiment_id=book_ref.experiment_id,
                            book_id=book_ref.book_id,
                            market="BOTH",
                            session=test_sessions[-1],
                            horizon="next_session",
                            batch_id=policy.batch_id,
                            policy_version="multi_position_v1",
                        ),
                        reader_dsn=self.role_dsn("r2p_reader"),
                        checkpoint_dsn=self.role_dsn("r2p_checkpoint"),
                        reader=dead_llm,
                        port=market_port,
                        allow_historical=True,
                        require_external_model=True,
                        vector=query_vec,
                        vector_version="hash-8d-v1",
                        vector_model_id="deterministic-hash-8d",
                    )
                )
                self.assertIsNotNone(replay_verdict.decision)
                status_payload = run_status(self.role_dsn("r2p_reader"), last_run_id)
                self.assertEqual(status_payload["data_class"], "historical")
                self.assertEqual(status_payload["reader"], "live_llm")
                md_export = verified_export(
                    self.role_dsn("r2p_reader"),
                    self.role_dsn("r2p_reader"),
                    last_run_id,
                    market_port=market_port,
                    vector_version="hash-8d-v1",
                )
                self.assertIn("historical", md_export["markdown"])

            self.assertEqual(recheck_triggered["count"], 1)
            self.assertEqual(recheck_triggered["resolved"], 1)
            metrics_body = research_metrics(self.role_dsn("r2p_reader"), 0).decode("utf-8")
            self.assertIn('reader_mode="live_llm"', metrics_body)

            # 6. Evaluate historical trial with LightGBM + prompt attribution via r2p_trial
            eval_result = evaluate_trial(
                self.role_dsn("r2p_trial"),
                plan.trial_id,
                observations_override=all_quotes,
            )
            self.assertEqual(eval_result["verdict"], "historical paper")
            self.assertEqual(eval_result["data_class"], "historical")
            self.assertEqual(eval_result["reader"], "live_llm")
            self.assertIn("specialist-v1", eval_result["attribution"])
            self.assertIn("specialist-v2", eval_result["attribution"])
            self.assertEqual(eval_result["folds"][0]["fit"]["model_version"], "lightgbm-sigmoid-v1")
            # Under-sampled 3-session rehearsal (< 30 minimum_pairs) must stay inconclusive, never auto-promoted
            self.assertEqual(eval_result["judgement"], "inconclusive")

            # 7. Record human-only rejection review strictly via r2p_review
            rej_id = record_review(
                self.role_dsn("r2p_review"),
                TrialReview(
                    version="r2p.v1",
                    trial_id=plan.trial_id,
                    result_hash=market_digest(eval_result),
                    action="reject",
                    reason="3-session rehearsal below 30-pair sample minimum; engineering rehearsal passed.",
                ),
            )
            receipt = trial_receipt(self.role_dsn("r2p_trial"), plan.trial_id)
            self.assertEqual(receipt["reviews"][rej_id]["candidate_prompt_version"], "specialist-v2")
