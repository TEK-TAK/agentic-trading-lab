"""Explicit, unarmed startup for the single-process current research worker."""

from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re

from fastapi import FastAPI
import psycopg
from pydantic import Field, ValidationError as SchemaError, model_validator

from .current_research import CurrentResearch, create_current_research_app, intraday_path
from .db_config import connection_dsn
from .historical_market import HistoricalMarket, PARQUET_FILES, RateLimiter, UpstoxAnalyticsCollector
from .indian_ingestion import registered_policy
from .llm_reader import LiveLLMReader, runtime_route_ready
from .market import Fact, Move, market_digest
from .market_records import IST
from .market_snapshot import preflight
from .mission_control import MissionSpec
from .research_contracts import FamilyCoverage, Identifier, _Record
from .research_pool import Database, ResearchBusy, ResearchPools, transaction
from .session_acquisition import SessionFeed
from .simulator import ValidationError

_BASE = Path("/run/market")
_UPSTOX = Path("/run/secrets/upstox_analytics_token")
_READER = Path("/run/secrets/omniroute_reader")


class CurrentSettings(_Record):
    mission: MissionSpec
    feed_authorization_id: Identifier
    feed_batch_id: Identifier


class BankEvidence(_Record):
    facts: tuple[Fact, ...] = Field(min_length=1)
    benchmarks: tuple[Move, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def validate_dates(self) -> "BankEvidence":
        for fact in self.facts:
            times = (fact.published_at, fact.received_at, fact.available_at, fact.settled_at)
            if any(t is not None and t.utcoffset() is None for t in times):
                raise ValueError("Evidence requires timezone-aware dates.")
        if any(m.known_at.utcoffset() is None or not m.change_inr.is_finite() for m in self.benchmarks):
            raise ValueError("Invalid benchmark.")
        return self


def _require_grant(reader: Database, source: str, authorization: str, batch: str, revision: str) -> None:
    with transaction(reader, read_only=True) as conn:
        grant = conn.execute("""
            SELECT 1 FROM research_v1.active_research_grants
            WHERE source_id=%s AND authorization_id=%s AND batch_id=%s AND revision_sha256=%s
              AND data_class='historical' AND purpose='paper' AND destination='local'
              AND NOT ('research_only'=ANY(prohibited_uses))
        """, (source, authorization, batch, revision)).fetchone()
    if not grant:
        raise ValidationError("Missing or revoked current research grant.")


def _check_roles(pools: ResearchPools) -> None:
    identities = []
    for db, role in ((pools.writer, "r2p_checkpoint"), (pools.reader, "r2p_reader")):
        with transaction(db, read_only=True) as conn:
            identity = conn.execute("""
                SELECT current_database(), pg_postmaster_start_time(), current_user,
                       session_user, inet_server_addr() IS NULL,
                       has_table_privilege('research_v1.missions', 'SELECT'),
                       has_table_privilege('research_v1.mission_controls', 'SELECT'),
                       has_table_privilege('research_v1.mission_action_receipts', 'SELECT'),
                       has_table_privilege('research_v1.mission_controls', 'INSERT'),
                       has_table_privilege('research_v1.mission_action_receipts', 'INSERT'),
                       has_table_privilege('research_v1.missions', 'INSERT')
            """).fetchone()
            writer = role == "r2p_checkpoint"
            if identity[2:] != (role, role, True, True, True, True, writer, writer, writer):
                raise ValidationError("Invalid research role or missing mission permissions.")
            identities.append(identity[:2])
    if identities[0] != identities[1]:
        raise ValidationError("Research roles must use the same store.")


class CurrentSources:
    def __init__(self, config: CurrentSettings, reader: Database, bank_root: Path, token_path: Path):
        self.config = config
        self.reader = reader
        self.bank_root = bank_root
        self.token_path = token_path
        self.limiter = RateLimiter()

    def check_path(self, path: str) -> None:
        day = datetime.now(IST).date().isoformat()
        if path not in (f"/v2/market/timings/{day}", "/v2/market/holidays",
                        "/v2/market/status/NSE", "/v2/market/status/BSE") and not re.fullmatch(
            r"/v3/historical-candle/intraday/(NSE|BSE)_EQ%7CIN[A-Z0-9]{9}[0-9]/minutes/1", path
        ):
            raise ValidationError("Outside current research scope.")
        revision = market_digest(("current-get.v1", self.config.mission.objective_digest(), day, path))
        _require_grant(self.reader, "upstox-analytics", self.config.feed_authorization_id,
                       self.config.feed_batch_id, revision)

    def prices_allowed(self, key: str) -> bool:
        self.check_path(intraday_path(key))
        return True

    def request_json(self, method: str, path: str) -> dict:
        if method != "GET":
            raise ValidationError("Read-only session feed.")
        self.check_path(path)
        with transaction(self.reader, read_only=True) as conn:
            policy, _ = registered_policy(
                conn, authorization_id=self.config.feed_authorization_id, source_id="upstox-analytics",
                batch_id=self.config.feed_batch_id, at=datetime.now(UTC), universe="NSE/BSE cash equities",
                coverage=FamilyCoverage(market="partial", company="missing", participants="missing", macro="missing"),
            )
        collector = UpstoxAnalyticsCollector(
            policy, token_path=self.token_path, rate_limiter=self.limiter, check_grant=lambda: self.check_path(path),
        )
        return collector.request_json(method, path)

    def bank_for(self, session: date) -> HistoricalMarket:
        root = self.bank_root / session.isoformat()
        try:
            manifest = json.loads((root / "manifest.json").read_bytes())
            if (not isinstance(manifest, dict) or manifest.get("version") != "r2p.market.v1"
                    or manifest.get("calendar_version") != self.config.mission.calendar_version
                    or not isinstance(manifest.get("sessions"), list) or session.isoformat() not in manifest["sessions"]
                    or type(manifest.get("expected_listings")) is not int or manifest["expected_listings"] < 2
                    or not isinstance(manifest.get("files"), dict)
                    or any(not isinstance(manifest["files"].get(name), dict)
                           or not re.fullmatch("[a-f0-9]{64}", manifest["files"][name].get("sha256", ""))
                           for name in PARQUET_FILES)):
                raise ValidationError("Bank does not cover the requested date and calendar.")
            evidence = (root / "evidence.json").read_bytes()
            policy = HistoricalMarket(root).source
            revision = market_digest(("current-bank.v1", self.config.mission.objective_digest(),
                                      session.isoformat(), manifest, sha256(evidence).hexdigest()))
            _require_grant(self.reader, policy.source_id, policy.authorization_id or "", policy.batch_id, revision)
            HistoricalMarket(root).check_layout(manifest)
            records = BankEvidence.model_validate_json(evidence)
            if not any(f.kind == "filing" for f in records.facts) or not any(
                m.series == "sector" for m in records.benchmarks
            ):
                raise ValidationError("Bank lacks company filings or sector evidence.")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ValidationError("Missing, invalid or unauthorized dated bank.") from exc
        return HistoricalMarket(root, source_policy=policy, facts=records.facts, benchmarks=records.benchmarks)


def start_current_api(rotate: Callable[[Path], str]) -> FastAPI:
    if (os.getenv("MARKET_MEMORY") != "supervised" or os.getenv("MARKET_READER") != "live_llm"
            or os.getenv("MARKET_REPLAY", "off") != "off" or not runtime_route_ready("READER")):
        raise RuntimeError("Current research requires supervised storage, approved runtime reader and replay off.")
    try:
        config = CurrentSettings.model_validate_json(os.getenv("CURRENT_RESEARCH_JSON", ""))
    except SchemaError:
        raise RuntimeError("Missing or invalid current research configuration.") from None
    mission = config.mission
    if mission.data_class != "historical":
        raise RuntimeError("Current research cannot use fictional missions.")
    writer, reader = connection_dsn("RESEARCH_V2_CHECKPOINT"), connection_dsn("RESEARCH_V2_READER")
    if not writer or not reader or writer == reader:
        raise RuntimeError("Separate research writer and reader sockets required.")
    pools = ResearchPools(writer, reader)
    operator, viewer = _BASE / "operator", _BASE / "viewer"
    if operator.samefile(viewer):
        raise RuntimeError("Separate operator and viewer mounts required.")
    sources = CurrentSources(config, pools.reader, _BASE / "bank", _UPSTOX)
    feed = SessionFeed(mission.mission_id, mission.calendar_version, mission.data_class, sources.request_json)
    runtime = CurrentResearch(mission, feed, LiveLLMReader.from_env(), sources.bank_for, sources.prices_allowed)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        with pools.open():
            _check_roles(pools)
            yield

    def readiness() -> dict[str, bool]:
        now = datetime.now(IST)
        day = now.date()
        checks = {"storage": False, "session_grants": False, "bank": False,
                  "reader_configuration": runtime_route_ready("READER"),
                  "credential_mounts": False}
        try:
            checks["credential_mounts"] = all(p.is_file() and os.access(p, os.R_OK) and p.stat().st_size > 0
                                              for p in (_UPSTOX, _READER))
        except OSError:
            checks["credential_mounts"] = False
        try:
            _check_roles(pools)
            checks["storage"] = True
            try:
                for path in (f"/v2/market/timings/{day}", "/v2/market/status/NSE", "/v2/market/status/BSE",
                             "/v2/market/holidays"):
                    sources.check_path(path)
                checks["session_grants"] = True
            except ValidationError:
                checks["session_grants"] = False
            try:
                bank = sources.bank_for(day)
                checks["bank"] = (
                    bank.source.coverage.market == "complete"
                    and preflight(bank.source, purpose="paper", at=now, run_purpose="research_only",
                                  allow_historical=True, require_external_model=True).historical_ready
                )
            except ValidationError:
                checks["bank"] = False
        except (psycopg.Error, ResearchBusy, ValidationError):
            checks["storage"] = False
        return checks

    return create_current_research_app(
        runtime, dsn=pools.writer, reader_dsn=pools.reader,
        token=rotate(operator / "operator_token"), viewer_token=rotate(viewer / "viewer_token"),
        lifespan=lifespan, readiness=readiness,
    )
