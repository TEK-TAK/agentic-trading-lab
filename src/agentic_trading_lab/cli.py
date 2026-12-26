"""CLI entrypoint for the preserved Milestone 1 tools and D1 worker."""

from __future__ import annotations

import argparse
import csv
from dataclasses import asdict
from datetime import UTC, date, datetime
from html import escape
import json
import os
from pathlib import Path
import sys

from .db_config import connection_dsn, read_secret
from .fictional_market import PORTFOLIOS, SESSIONS, market_day, opening_observations, render_workbench, verify_receipt
from .macro import inspect_macro_csv
from .market import market_digest, market_json, review_decision, scan_market
from .migration_runner import applied_migrations, migrate_database, migrate_research_database
from .models import RunRequest
from .retrieval import load_markdown_fixtures, search_evidence, session_cutoff_ist
from .vault_index import index_vault_notes, search_vault_notes
from .service import PaperLedgerService
from .simulator import load_example_fixture
from .storage import PostgresLedgerStore, SQLiteTestLedgerStore


def _build_store(dsn: str | None, sqlite_path: str | None):
    if dsn:
        store = PostgresLedgerStore(dsn)
    else:
        store = SQLiteTestLedgerStore(sqlite_path or ":memory:")
    store.initialize()
    return store


def _vector_arg(value: str | None) -> list[float] | None:
    if value is None:
        return None
    try:
        return [float(item.strip()) for item in value.split(",")]
    except ValueError as exc:
        raise ValueError("Vector must be a comma-separated list of numbers.") from exc


def _write_html(path: Path, html: str) -> None:
    if path == Path("-"):
        sys.stdout.write(html)
    else:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(html)
        print(json.dumps({"html": str(path), "fictional": True}))


def upstox_check_digest(
    *,
    authorization_id: str,
    batch_id: str,
    venue: str,
    isin: str,
    session: date,
    verify_auth: bool = False,
    full_suite: bool = False,
    symbol: str | None = None,
) -> str:
    if not (verify_auth or full_suite or symbol):
        return market_digest(("upstox-check.v1", authorization_id, batch_id, venue, isin, session))
    return market_digest((
        "upstox-check.v2",
        authorization_id,
        batch_id,
        venue,
        isin,
        session,
        bool(verify_auth or full_suite),
        bool(full_suite),
        symbol or "",
    ))


def _upstox_report(path: Path | None, result: dict) -> None:
    if path is None:
        return
    labels = {
        "delivery": "Historical candle delivery", "authentication": "Token authentication",
        "market_status": "Exchange status", "reason": "Reason", "venue": "Exchange",
        "isin": "Instrument", "session": "Session (IST)", "candle_at": "Candle timestamp",
        "received_at": "Received at", "request_digest": "Request SHA-256", "evidence_key": "Evidence key",
    }
    rows = "".join(f"<tr><th>{label}</th><td>{escape(str(result[key]))}</td></tr>"
                   for key, label in labels.items() if key in result)
    if result.get("endpoints_verified"):
        rows += (
            "<tr><th>Verified Upstox endpoints</th><td>"
            f"{escape(', '.join(str(x) for x in result['endpoints_verified']))}</td></tr>"
        )
    if isinstance(result.get("suite_counts"), dict):
        counts_summary = ", ".join(f"{k}={v}" for k, v in result["suite_counts"].items())
        rows += f"<tr><th>Suite record counts</th><td>{escape(counts_summary)}</td></tr>"
    auth_banner = (
        "<strong style='color:#0c6b3d'>Token authentication verified via Upstox OAuth2.</strong>"
        if result.get("authentication") == "verified_oauth2"
        else "<strong>Authentication not independently verified.</strong>"
    )
    with path.open("x", encoding="utf-8") as report:
        report.write(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>Upstox delivery check</title><style>
body{{font:16px/1.5 system-ui;background:#eff5f6;color:#16334a;margin:5% auto;max-width:52rem;padding:1rem}}
table{{background:white;border-collapse:collapse;width:100%;table-layout:fixed}}
th,td{{text-align:left;padding:1rem;border-bottom:1px solid #dde7eb;overflow-wrap:anywhere}}
th{{width:32%}}strong{{color:#875000}}</style>
<main><h1>Upstox delivery check</h1><p>Read-only diagnostic · {datetime.now(UTC).isoformat()}</p>
<table>{rows}</table><p>{auth_banner}
No price stored, AI analysis requested or order placed. This is not a live portfolio.</p></main></html>""")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentic-lab",
        description="Agentic Trading Lab paper worker (paper only, no live orders).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan-market", help="Compare fictional NSE/BSE shares at 09:00 IST, offline.")
    research = sub.add_parser("research-market", help="Run offline indicators, forecast comparison and simulated readers.")
    sub.add_parser("supervised-research", help="Reopen a completed V2 research checkpoint from a JSON request.")
    probe = sub.add_parser("omniroute-check", allow_abbrev=False,
                           help="Check OmniRoute configuration; no requests by default.")
    probe.add_argument("--probe", action="store_true", help="Send two non-financial challenges with explicit approval.")
    trial = sub.add_parser("paper-trial", help="Evaluate isolated fictional books. Never activate a candidate.")
    actions = trial.add_subparsers(dest="action", required=True)
    actions.add_parser("register", help="Read a preregistration plan from stdin before opening either book.")
    actions.add_parser("evaluate", help="Freeze the comparison or reopen the existing result.").add_argument("trial_id")
    actions.add_parser("inspect", help="Read the registration, result and reviews without fitting.").add_argument("trial_id")
    actions.add_parser("review", help="Owner only: read an explicit versioned review from stdin.")
    actions.add_parser("drift-review", help="Owner only: review a saved drift report and draft from stdin.")
    for command in (scan, research):
        command.add_argument("--session", choices=SESSIONS, default=SESSIONS[0] if command is scan else SESSIONS[-1])
        command.add_argument("--market", type=str.upper, choices=("BOTH", "NSE", "BSE"), default="BOTH")
        command.add_argument("--portfolio", choices=PORTFOLIOS, default="standard")
        command.add_argument("--html", type=Path, help="Write standalone HTML to a new file or - for stdout.")

    review = sub.add_parser("review-market", help="Verify a saved fictional decision and reveal only known outcomes.")
    review.add_argument("receipt", type=Path, help="Saved decision JSON file or - for stdin.")
    review.add_argument("--as-of", type=datetime.fromisoformat, required=True, help="ISO time including timezone.")

    run_ex = sub.add_parser("run-example", help="Run the preserved example twice to verify idempotency.")
    run_ex.add_argument("--run-id", default="example-run-001")
    run_ex.add_argument("--example", type=Path, default=Path("vault/Example.md"))
    run_ex.add_argument("--database-url", default=None)
    run_ex.add_argument("--sqlite-test-path", default=":memory:")

    paper = sub.add_parser("paper-run", help="Run the fictional example with the required PostgreSQL ledger.")
    paper.add_argument("--run-id", default="d1-example-run-001")
    paper.add_argument("--example", type=Path, default=Path("vault/Example.md"))
    paper.add_argument("--database-url", default=None)
    paper.add_argument("--snapshot-hash", default=None)

    migrate_cmd = sub.add_parser("migrate", help="Apply ordered PostgreSQL schema migrations.")
    migrate_cmd.add_argument("--database-url", default=None)
    sub.add_parser("migrate-research", help="Apply only the isolated research_v1 schema via RESEARCH_ADMIN_DB_URL.")

    vault_cmd = sub.add_parser("index-vault", help="Index Markdown from an explicit read-only vault path.")
    vault_cmd.add_argument("--vault-path", type=Path, required=True)
    vault_cmd.add_argument("--vault-id", default="project")
    vault_search = sub.add_parser("search-vault", help="Search indexed project-vault notes.")
    vault_search.add_argument("--query", required=True)
    vault_search.add_argument("--vault-id", default="project")
    vault_search.add_argument("--limit", type=int, default=10)

    fixture_cmd = sub.add_parser("load-fixtures", help="Load only the fictional evidence fixtures.")
    fixture_cmd.add_argument("--fixtures-dir", type=Path, default=Path("fixtures/evidence"))
    fixture_cmd.add_argument("--database-url", default=None)

    retrieve = sub.add_parser("retrieve", help="Search approved evidence as of a timezone-aware cutoff.")
    retrieve.add_argument("--query", required=True)
    retrieve.add_argument("--as-of", default=None, help="ISO timestamp including timezone.")
    retrieve.add_argument("--session", default=None, help="Market session date YYYY-MM-DD.")
    retrieve.add_argument("--cutoff-ist", default=None, help="Local market cutoff time combined with --session in Asia/Kolkata.")
    retrieve.add_argument("--role", default="paper_analyst")
    retrieve.add_argument("--issuer-id", required=True, help="Exact issuer ID or GLOBAL for issuer-wide evidence.")
    retrieve.add_argument("--trading-horizon", required=True, help="Evidence horizon, e.g. next_session.")
    retrieve.add_argument("--evidence-id", default=None, help="Optional exact evidence ID filter.")
    retrieve.add_argument("--vector", default=None, help="Optional synthetic D1 vector: three comma-separated numbers.")
    retrieve.add_argument("--limit", type=int, default=10)
    retrieve.add_argument("--database-url", default=None)

    check_macro = sub.add_parser("check-macro", help="Validate data/macro/2016-2025/macro.csv.")
    check_macro.add_argument("--path", type=Path, default=Path("data/macro/2016-2025/macro.csv"))

    ingest = sub.add_parser("ingest-market", help="Deterministic Indian market, filing, flow and macro ingestion.")
    ingest_actions = ingest.add_subparsers(dest="ingest_action", required=True)
    ingest_bars = ingest_actions.add_parser("bars", help="Collect read-only Upstox bars into data/market/<batch_id>/.")
    ingest_bars.add_argument("--batch-dir", type=Path, required=True, help="Target batch directory for Parquet files.")
    check_upstox = ingest_actions.add_parser("upstox-check", allow_abbrev=False,
                                            help="Check one historical daily candle without storing prices.")
    check_upstox.add_argument("--venue", choices=("NSE", "BSE"), required=True)
    check_upstox.add_argument("--isin", required=True)
    check_upstox.add_argument("--session", type=date.fromisoformat, required=True)
    check_upstox.add_argument("--batch-id", required=True)
    check_upstox.add_argument("--authorization-id", required=True)
    check_upstox.add_argument("--report-html", type=Path, help="Save a new local, metadata-only HTML report.")
    check_upstox.add_argument("--verify-auth", action="store_true",
                              help="Verify Bearer token via OAuth2-protected /v2/market/status and /v2/instruments/search.")
    check_upstox.add_argument("--full-suite", action="store_true",
                              help="Verify OAuth2 + V3 candles + V3 LTP quotes + fundamentals + shareholding + news + FII/DII.")
    check_upstox.add_argument("--symbol", default=None,
                              help="Optional equity trading symbol (e.g. RELIANCE) to cross-check ISIN in instrument search.")
    check_upstox.add_argument("--confirm-fetch", action="store_true",
                              help="Without this flag only print the request digest for review.")
    for command in (ingest_bars, check_upstox):
        command.add_argument("--token-path", type=Path, help="Read-only token mount (default UPSTOX_TOKEN_FILE).")
    ingest_ev = ingest_actions.add_parser(
        "evidence", help="Write authorized disclosures, flows and macro releases from stdin JSON via RESEARCH_INGEST_URL."
    )
    ingest_ev.add_argument("--batch-dir", type=Path, default=None, help="Optional Parquet batch dir for notices/releases.")
    ingest_ev.add_argument("--embed-from-env", action="store_true", help="Compute passage_embeddings via EMBEDDING_MODEL.")
    ingest_macro = ingest_actions.add_parser(
        "macro-csv", help="Inspect exploratory H.10/H.15 schedules; a snapshot cannot establish release vintages."
    )
    ingest_macro.add_argument("--path", type=Path, default=Path("data/macro/2016-2025/macro.csv"))
    ingest_macro.add_argument("--start-date", required=True, help="Start date YYYY-MM-DD.")
    ingest_macro.add_argument("--end-date", required=True, help="End date YYYY-MM-DD.")
    ingest_macro.add_argument("--batch-id", default="public-fed-macro-v1")
    ingest_macro.add_argument("--authorization-id", required=True)
    ingest_macro.add_argument("--batch-dir", type=Path, default=None)
    ingest_macro.add_argument("--embed-from-env", action="store_true")
    for action in (ingest_ev, ingest_macro):
        action.add_argument("--macro-cutoff", type=datetime.fromisoformat,
                            help="Aware ISO timestamp for the macro quality report, not an ingestion filter.")
    ingest_ver = ingest_actions.add_parser("verify", help="Verify a local Parquet market batch at < 09:00 IST.")
    ingest_ver.add_argument("--batch-dir", type=Path, required=True)
    ingest_ver.add_argument("--session", required=True, help="Session date YYYY-MM-DD.")

    serve = sub.add_parser("serve", help="Start the optional FastAPI worker (not exposed by D1 Compose).")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)

    args = parser.parse_args(argv)

    if args.command == "omniroute-check":
        import asyncio

        try:
            from .llm_reader import LiveLLMReader, ReaderPermissionError, ReaderUnavailableError
        except ImportError:
            parser.error("Use the full research worker for OmniRoute checks.")
        try:
            reader = LiveLLMReader.from_env()
            if not args.probe:
                print(json.dumps({"configuration": "valid", "inference": "not_tested"}))
                return 0
            audits = asyncio.run(reader.probe_tiers())
        except ReaderUnavailableError as exc:
            parser.error(f"OmniRoute probe failed ({exc.category}): {exc}")
        except (ReaderPermissionError, RuntimeError) as exc:
            parser.error(str(exc))
        except ValueError:
            parser.error("Invalid OmniRoute reader configuration.")
        print(json.dumps({"inference": "responded", "tiers": [a.model_dump(mode="json") for a in audits]}))
        return 0

    if args.command == "ingest-market":
        try:
            import psycopg
            from .historical_market import (
                HistoricalMarket, UpstoxAnalyticsCollector, _policy_from_manifest, merge_batch_notices,
                merge_batch_releases,
            )
            from .indian_ingestion import (
                EmbeddingBatchSpec,
                ExchangeDisclosureCollector,
                MacroReleaseCollector,
                ParticipantFlowCollector,
                ResearchEvidenceWriter,
                registered_policy,
                require_ingestion_grants,
            )
            from .llm_reader import HttpEmbeddingAdapter, ReaderPermissionError, ReaderUnavailableError
            from .market_snapshot import FamilyCoverage, SourcePolicy, read_snapshot
            from .public_feeds import load_fed_macro_csv
            from .research_pool import require_research_socket, transaction
            from .simulator import IdempotencyConflictError, ValidationError
        except ImportError as exc:
            parser.error(f"Use the full research worker with the pinned dependencies: {exc}")

        try:
            if args.ingest_action == "upstox-check":
                if args.report_html and args.report_html.exists():
                    parser.error("Choose a new report path; existing reports are not overwritten.")
                digest = upstox_check_digest(
                    authorization_id=args.authorization_id,
                    batch_id=args.batch_id,
                    venue=args.venue,
                    isin=args.isin,
                    session=args.session,
                    verify_auth=args.verify_auth,
                    full_suite=args.full_suite,
                    symbol=args.symbol,
                )
                preview = {"request_digest": digest, "delivery": "not_tested"}
                if not args.confirm_fetch:
                    _upstox_report(args.report_html, preview)
                    print(market_json(preview))
                    return 0
            dsn = connection_dsn("RESEARCH_INGEST", required=False)
            if not dsn:
                parser.error("Set RESEARCH_INGEST_URL for the isolated authorization registry.")
            require_research_socket(dsn)
            def upstox_token_path() -> Path:
                if args.token_path is not None:
                    return args.token_path
                configured = os.getenv("UPSTOX_TOKEN_FILE", "").strip()
                if not configured:
                    raise ValidationError("Set UPSTOX_TOKEN_FILE or --token-path to a read-only Analytics Token mount.")
                return Path(configured)

            if args.ingest_action == "upstox-check":
                coverage = (
                    FamilyCoverage(market="partial", company="partial", participants="partial", macro="missing")
                    if args.full_suite
                    else FamilyCoverage(market="partial", company="missing", participants="missing", macro="missing")
                )
                with transaction(dsn, read_only=True) as conn:
                    policy, terms = registered_policy(
                        conn, authorization_id=args.authorization_id, source_id="upstox-analytics",
                        batch_id=args.batch_id, at=datetime.now(UTC), universe="single daily delivery check",
                        coverage=coverage,
                    )

                def check_delivery_grant() -> None:
                    with transaction(dsn, read_only=True) as conn:
                        require_ingestion_grants(conn, policy, terms, at=datetime.now(UTC), revisions={digest})

                collector = UpstoxAnalyticsCollector(policy, check_grant=check_delivery_grant,
                                                     token_path=upstox_token_path())
                result = collector.check_daily_delivery(
                    args.venue,
                    args.isin,
                    args.session,
                    verify_oauth=args.verify_auth or args.full_suite,
                    include_suite=args.full_suite,
                    symbol=args.symbol,
                )
                result["request_digest"] = digest
                _upstox_report(args.report_html, result)
                print(market_json(result))
                return 0
            if args.ingest_action == "verify":
                from .research_contracts import ResearchRunRequest
                port = HistoricalMarket(args.batch_dir)
                src = port.source
                with transaction(dsn, read_only=True) as conn:
                    _, terms = registered_policy(
                        conn, authorization_id=src.authorization_id or "", source_id=src.source_id,
                        batch_id=src.batch_id, coverage=src.coverage, universe=src.universe, at=datetime.now(UTC),
                    )
                    manifest = json.loads((args.batch_dir / "manifest.json").read_text(encoding="utf-8"))
                    require_ingestion_grants(conn, src, terms, at=datetime.now(UTC),
                                             revisions={market_digest({"verify": manifest})})
                req = ResearchRunRequest(
                    version="r2p.v1",
                    run_id=f"verify-{args.session}",
                    experiment_id="verify",
                    book_id="verify",
                    market="BOTH",
                    session=args.session,
                    horizon="next_session",
                    batch_id=src.batch_id,
                    policy_version="fictional-long-only-v1",
                )
                snap = read_snapshot(
                    req, port, at=datetime.now(UTC), allow_historical=True
                )
                print(market_json({
                    "manifest": snap.manifest.model_dump(mode="json"),
                    "session": args.session,
                    "listings": len(snap.membership.listings),
                    "ranked": len(snap.screen.ranked),
                    "excluded": len(snap.screen.excluded),
                }))
                return 0

            def _build_embed_spec(enabled: bool, policy: SourcePolicy) -> EmbeddingBatchSpec | None:
                if not enabled:
                    return None
                adapter = HttpEmbeddingAdapter.from_env()
                if adapter is None:
                    raise ValidationError("Set EMBEDDING_MODEL and EMBEDDING_API_BASE for --embed-from-env.")
                return EmbeddingBatchSpec(
                    vector_version=adapter.vector_version,
                    dimensions=adapter.dimensions,
                    provider_mode=adapter.provider_mode,
                    model_id=f"http-{adapter.destination}",
                    destination=adapter.destination,
                    embed_fn=lambda texts: adapter.embed(texts, permitted_uses=policy.permitted_uses),
                )

            if args.ingest_action == "macro-csv":
                with transaction(dsn, read_only=True) as conn:
                    policy, terms = registered_policy(
                        conn, authorization_id=args.authorization_id, source_id="fed-board-h10-h15",
                        batch_id=args.batch_id, at=datetime.now(UTC), universe="us-fed-board-public-domain",
                        coverage=FamilyCoverage(market="missing", company="missing", participants="missing",
                                                macro="complete"),
                    )
                    csv_request = market_digest({
                        "macro-csv": [str(args.path.resolve()), args.start_date, args.end_date],
                    })
                    require_ingestion_grants(conn, policy, terms, at=datetime.now(UTC), revisions={csv_request})
                spec = {}
            else:
                spec = json.load(sys.stdin)
                policy = _policy_from_manifest(spec["source_policy"])
                terms = spec["terms_sha256"]

            if args.ingest_action == "bars":
                request_digest = market_digest({"bars": spec})

                def check_bars() -> None:
                    with transaction(dsn, read_only=True) as conn:
                        require_ingestion_grants(conn, policy, terms, at=datetime.now(UTC),
                                                 revisions={request_digest})

                check_bars()
                if spec.get("broker", "upstox") != "upstox" or policy.source_id != "upstox-analytics":
                    raise ValidationError("Full batch ingestion currently supports only Upstox; no broker fallback.")
                if not isinstance(spec.get("evidence"), dict) or not spec["evidence"]:
                    raise ValidationError("Historical collection requires independently dated observation evidence.")
                if (args.batch_dir / "manifest.json").exists() and HistoricalMarket(args.batch_dir).source != policy:
                    raise ValidationError("Target batch does not match the authorized source policy.")
                collector = UpstoxAnalyticsCollector(
                    policy,
                    check_grant=check_bars,
                    evidence=spec.get("evidence"),
                    token_path=upstox_token_path(),
                    base_url=spec.get("base_url", "https://api.upstox.com"),
                    scopes=tuple(spec.get("scopes", ("read_only_analytics",))),
                )
                manifest_out = collector.collect_batch(
                    args.batch_dir,
                    resume=False,
                    start_date=spec["start_date"],
                    end_date=spec["end_date"],
                    sessions=spec["sessions"],
                    intervals=tuple(spec.get("intervals", ("1d",))),
                    segments=tuple(spec.get("segments", ("NSE_EQ", "BSE_EQ"))),
                    calendar_version=spec.get("calendar_version", "nse-bse-v1"),
                    expected_listings=spec.get("expected_listings"),
                    include_corporate_actions=bool(spec.get("include_corporate_actions", True)),
                    opening_sessions=tuple(spec.get("opening_sessions", ())),
                    opening_captures=spec.get("opening_captures"),
                )
                print(market_json(manifest_out))
                return 0

            embed_spec = _build_embed_spec(args.embed_from_env, policy)
            with transaction(dsn, read_only=True) as conn:
                require_ingestion_grants(conn, policy, terms, at=datetime.now(UTC),
                                         destination=embed_spec.destination if embed_spec else None)
            if args.ingest_action == "macro-csv":
                spec["macro_releases"] = load_fed_macro_csv(
                    args.path, start_date=args.start_date, end_date=args.end_date
                )
            docs = []
            notices = ()
            releases = ()
            macro_quality = None
            if any(spec.get(k) for k in (
                "corporate_announcements", "xbrl_financials", "shareholding_disclosures",
                "deal_disclosures", "surveillance_circulars",
            )):
                exch = ExchangeDisclosureCollector(
                    policy,
                    scope=spec.get("scope", "shared_fixture"),
                    experiment_id=spec.get("experiment_id"),
                    book_id=spec.get("book_id"),
                    trading_horizon=spec.get("trading_horizon", "next_session"),
                )
                if spec.get("corporate_announcements"):
                    docs.extend(exch.collect_corporate_announcements(spec["corporate_announcements"]))
                if spec.get("xbrl_financials"):
                    docs.extend(exch.collect_xbrl_financials(spec["xbrl_financials"]))
                if spec.get("shareholding_disclosures"):
                    docs.extend(exch.collect_shareholding_disclosures(spec["shareholding_disclosures"]))
                if spec.get("deal_disclosures"):
                    docs.extend(exch.collect_deal_disclosures(spec["deal_disclosures"]))
                if spec.get("surveillance_circulars"):
                    surv = exch.collect_surveillance_circulars(spec["surveillance_circulars"])
                    notices = surv.notices
                    docs.extend(surv.documents)
            if spec.get("participant_flows"):
                part = ParticipantFlowCollector(
                    policy,
                    scope=spec.get("scope", "shared_fixture"),
                    experiment_id=spec.get("experiment_id"),
                    book_id=spec.get("book_id"),
                    trading_horizon=spec.get("trading_horizon", "next_session"),
                )
                docs.extend(part.collect_flows(spec["participant_flows"]))
            if "macro_releases" in spec:
                mac = MacroReleaseCollector(
                    policy,
                    scope=spec.get("scope", "shared_fixture"),
                    experiment_id=spec.get("experiment_id"),
                    book_id=spec.get("book_id"),
                    trading_horizon=spec.get("trading_horizon", "next_session"),
                )
                mac_res = mac.collect_releases(spec["macro_releases"])
                macro_quality = mac_res.quality_report(args.macro_cutoff)
                releases = mac_res.releases
                docs.extend(mac_res.documents)
            if args.batch_dir and (notices or releases) and HistoricalMarket(args.batch_dir).source != policy:
                raise ValidationError("Target batch does not match the authorized source policy.")
            receipt = ResearchEvidenceWriter(dsn).write(
                source_policy=policy,
                terms_sha256=terms,
                documents=docs,
                embedding_spec=embed_spec if docs else None,
            )
            if args.batch_dir and notices:
                merge_batch_notices(args.batch_dir, notices)
            if args.batch_dir and releases:
                merge_batch_releases(args.batch_dir, releases)
            result = asdict(receipt)
            if macro_quality is not None:
                result["macro_quality"] = macro_quality
            print(market_json(result))
            return 0
        except (KeyError, ValueError, ReaderPermissionError, ReaderUnavailableError, IdempotencyConflictError) as exc:
            parser.error(str(exc))
        except ConnectionError as exc:
            parser.error(f"Market transport unavailable ({exc}). No successful delivery confirmed.")
        except OSError:
            if args.ingest_action != "upstox-check":
                raise
            parser.error("Unable to create the local Upstox report. Check the output path and permissions.")
        except psycopg.Error:
            parser.error("Ingestion storage unavailable. Check RESEARCH_INGEST_URL and privileges.")

    if args.command == "paper-trial":
        try:
            import psycopg
            from pydantic import ValidationError as SchemaError

            from .evaluation import evaluate_trial
            from .research_pool import require_research_socket
            from .simulator import IdempotencyConflictError, ReconciliationError
            from .trial_store import (
                DriftReview,
                TrialReview,
                record_drift_review,
                record_review,
                register_trial,
                trial_receipt,
            )
            from .walk_forward import TrialPlan
        except ImportError as exc:
            parser.error(f"Use the full research worker with the pinned dependencies: {exc}")
        prefix = "RESEARCH_REVIEW" if args.action in ("review", "drift-review") else "RESEARCH_TRIAL"
        dsn = connection_dsn(prefix, required=False)
        if not dsn:
            parser.error(f"Set {prefix}_URL for the isolated paper trial.")
        try:
            require_research_socket(dsn)
            if args.action == "register":
                plan = TrialPlan.model_validate_json(sys.stdin.read())
                result = {"trial_id": plan.trial_id, "plan_hash": register_trial(dsn, plan)}
            elif args.action == "review":
                review = TrialReview.model_validate_json(sys.stdin.read())
                result = {"trial_id": review.trial_id, "review_id": record_review(dsn, review)}
            elif args.action == "drift-review":
                d_review = DriftReview.model_validate_json(sys.stdin.read())
                result = {
                    "draft_id": d_review.draft_id,
                    "report_id": d_review.report_id,
                    "review_id": record_drift_review(dsn, d_review),
                }
            elif args.action == "evaluate":
                result = evaluate_trial(dsn, args.trial_id)
            else:
                result = trial_receipt(dsn, args.trial_id)
        except SchemaError:
            parser.error("Invalid plan, review or stored trial record.")
        except (ValueError, PermissionError, IdempotencyConflictError, ReconciliationError) as exc:
            parser.error(str(exc))
        except psycopg.Error:
            parser.error("Paper trial storage unavailable. Check the isolated socket and privileges.")
        print(market_json(result))
        return 0

    if args.command == "supervised-research":
        import asyncio

        try:
            import psycopg
            from pydantic import ValidationError as SchemaError

            from .research_contracts import ResearchRunRequest
            from .research_runs import research_run
            from .simulator import IdempotencyConflictError
        except ImportError as exc:
            parser.error(f"Use the full research worker with the pinned dependencies: {exc}")

        reader = connection_dsn("RESEARCH_V2_READER", required=False)
        writer = connection_dsn("RESEARCH_V2_CHECKPOINT", required=False)
        if not reader or not writer:
            parser.error("Set RESEARCH_V2_READER_URL and RESEARCH_V2_CHECKPOINT_URL for the isolated worker.")
        try:
            request = ResearchRunRequest.model_validate_json(sys.stdin.read())
            plan = asyncio.run(research_run(request, reader_dsn=reader, checkpoint_dsn=writer))
        except SchemaError:
            parser.error("Invalid research contract; check the request or saved checkpoint.")
        except (ValueError, IdempotencyConflictError) as exc:
            parser.error(str(exc))
        except psycopg.Error:
            parser.error("Research storage unavailable. Verify the isolated schema and connection permissions.")
        print(market_json(asdict(plan)))
        return 0

    if args.command in ("scan-market", "review-market", "research-market"):
        try:
            if args.command == "research-market":
                try:
                    from .offline_research import research_market
                    from .research_report import render_report
                except ImportError as exc:
                    parser.error(f"Use the full research worker with the pinned dependencies: {exc}")
                report = research_market(args.session, args.market, args.portfolio)
                if args.html:
                    _write_html(args.html, render_report(report))
                else:
                    print(market_json(report))
            elif args.command == "review-market":
                if args.receipt == Path("-"):
                    saved = json.load(sys.stdin)
                else:
                    saved = json.loads(args.receipt.read_text(encoding="utf-8"))
                decision = verify_receipt(saved)
                result = review_decision(decision, opening_observations(), args.as_of)
                print(market_json({"decision": asdict(decision), "review": asdict(result)}))
            elif args.html:
                _write_html(args.html, render_workbench(args.session, args.market, args.portfolio))
            else:
                decision = scan_market(market_day(args.session), args.market, PORTFOLIOS[args.portfolio])
                print(market_json({"decision": asdict(decision)}))
        except (ValueError, OSError, csv.Error) as exc:
            parser.error(str(exc))
        return 0

    if args.command == "run-example":
        store = _build_store(args.database_url, args.sqlite_test_path)
        service = PaperLedgerService(store)
        trade = load_example_fixture(args.example)
        req = RunRequest(run_id=args.run_id, trade=trade)
        first = service.execute_run(req)
        second = service.execute_run(req)
        output = {
            "backend": service.backend_name,
            "first_run": first.to_dict(),
            "retry_idempotent_replay": second.idempotent_replay,
            "ledger_event_count_after_retry": service.count_events(args.run_id),
            "checkpoints": service.list_checkpoints(args.run_id),
        }
        print(json.dumps(output, indent=2))
        if hasattr(store, "close"):
            store.close()
        return 0

    if args.command == "migrate-research":
        dsn = connection_dsn("RESEARCH_ADMIN_DB", required=False)
        if not dsn:
            parser.error("Set RESEARCH_ADMIN_DB_URL for the isolated research database.")
        print(json.dumps({"applied": migrate_research_database(dsn)}, indent=2))
        return 0

    if args.command == "migrate":
        admin_dsn = args.database_url or connection_dsn("ADMIN_DB")
        ledger_password = read_secret("LEDGER_DB_PASSWORD")
        retrieval_password = read_secret("RETRIEVAL_DB_PASSWORD")
        vault_index_password = read_secret("VAULT_INDEX_DB_PASSWORD", required=False)
        dashboard_password = read_secret("DASHBOARD_DB_PASSWORD", required=False)
        mlflow_password = read_secret("MLFLOW_DB_PASSWORD", required=False)
        applied = migrate_database(
            admin_dsn,
            ledger_password=ledger_password,
            retrieval_password=retrieval_password,
            vault_index_password=vault_index_password,
            dashboard_password=dashboard_password,
            mlflow_password=mlflow_password,
        )
        print(json.dumps({"applied": applied, "current": applied_migrations(admin_dsn)}, indent=2))
        return 0

    if args.command == "paper-run":
        dsn = args.database_url or connection_dsn("LEDGER_DB")
        store = _build_store(dsn, None)
        service = PaperLedgerService(store)
        trade = load_example_fixture(args.example)
        request = RunRequest(
            run_id=args.run_id,
            trade=trade,
            snapshot_hash=args.snapshot_hash,
        )
        result = service.execute_run(request)
        print(json.dumps({
            "backend": service.backend_name,
            "run": result.to_dict(),
            "ledger_event_count": service.count_events(args.run_id),
            "checkpoints": service.list_checkpoints(args.run_id),
        }, indent=2))
        return 0

    if args.command == "index-vault":
        dsn = connection_dsn("VAULT_INDEX_DB")
        result = index_vault_notes(dsn, args.vault_path, args.vault_id)
        print(json.dumps({
            "vault_id": args.vault_id,
            "vault_path": str(args.vault_path.resolve()),
            **result.__dict__,
        }, indent=2))
        return 0

    if args.command == "search-vault":
        dsn = connection_dsn("RETRIEVAL_DB")
        results = search_vault_notes(dsn, args.query, vault_id=args.vault_id, limit=args.limit)
        print(json.dumps({"vault_id": args.vault_id, "results": results}, indent=2))
        return 0

    if args.command == "load-fixtures":
        admin_dsn = args.database_url or connection_dsn("ADMIN_DB")
        loaded = load_markdown_fixtures(admin_dsn, args.fixtures_dir)
        print(json.dumps({"loaded_or_verified": loaded, "fixture_dir": str(args.fixtures_dir)}, indent=2))
        return 0

    if args.command == "retrieve":
        dsn = args.database_url or connection_dsn("RETRIEVAL_DB")
        try:
            if args.as_of:
                if args.session or args.cutoff_ist:
                    parser.error("Use either --as-of or --session with --cutoff-ist.")
                as_of = datetime.fromisoformat(args.as_of)
            elif args.session and args.cutoff_ist:
                as_of = session_cutoff_ist(args.session, args.cutoff_ist)
            else:
                parser.error("Provide --as-of or both --session and --cutoff-ist.")
            vector = _vector_arg(args.vector)
            results = search_evidence(
                dsn, args.query, as_of, issuer_id=args.issuer_id,
                trading_horizon=args.trading_horizon, role=args.role,
                evidence_id=args.evidence_id, vector=vector, limit=args.limit
            )
        except ValueError as exc:
            parser.error(str(exc))
        print(json.dumps({"query": args.query, "as_of": as_of.isoformat(), "results": results}, indent=2))
        return 0

    if args.command == "check-macro":
        summary = inspect_macro_csv(args.path)
        print(json.dumps(asdict(summary), indent=2))
        return 0

    if args.command == "serve":
        import uvicorn  # type: ignore[import-not-found]
        from .api import create_app

        app = create_app()
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    return 1


if __name__ == "__main__":
    sys.exit(main())
