"""Verify the installed worker with python -IB - and no source mounts."""

from hashlib import sha256
from pathlib import Path
import sysconfig
from unittest.mock import patch

from agentic_trading_lab import connected_market
from agentic_trading_lab.acquisition import PreviewRequest, preview_acquisition
from agentic_trading_lab.current_startup import start_current_api
from agentic_trading_lab.event_research import _default_evidence, _default_fundamentals, _default_relationships
from agentic_trading_lab.day_recovery import rehearse_interrupted_day_recovery
from agentic_trading_lab.market_records import research_fixture_dir
from agentic_trading_lab.scale_benchmark import run_10k_scale_replay_benchmark
from agentic_trading_lab.contextual_bandit import validate_bandit_episode_parity
from agentic_trading_lab.gym_paper_env import validate_disjoint_rl_splits
from agentic_trading_lab.broker_oms import PreTradeHardRiskEngine, UpstoxV3LiveBrokerOMSAdapter
from agentic_trading_lab.autonomous_workflows import AutonomousSkillArenaWorkflow, MarketClockScheduler


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


package = Path(connected_market.__file__).resolve().parent
require(package.parent == Path(sysconfig.get_path("purelib")), "Not testing the installed distribution")
for script in ("supervised-access", "check-supervised-access", "research-memory", "research-recall", "research-portfolio"):
    require(Path(f"/app/scripts/{script}.sql").is_file(), f"Missing migration test input: {script}")
source = Path("/app/src/agentic_trading_lab")
for pattern in ("*.py", "research_migrations/*.sql"):
    expected = {p.relative_to(source): sha256(p.read_bytes()).digest() for p in source.glob(pattern)}
    installed = {p.relative_to(package): sha256(p.read_bytes()).digest() for p in package.glob(pattern)}
    require(bool(expected) and expected == installed, f"Package and build inputs differ: {pattern}")
    print(f"Matched {len(expected)} installed {pattern} files")
require(
    (package / "research_migrations/0022_market_events_lookup_idx.sql").is_file(),
    "Missing the single-scope scale-replay lookup migration",
)
require(
    (package / "research_migrations/0023_virtual_trading_and_discovery.sql").is_file(),
    "Missing 0023 autonomous algo & OMS migration",
)
require(
    (package / "research_migrations/0024_shadow_and_skill_intelligence.sql").is_file(),
    "Missing 0024 shadow & skill intelligence migration",
)
require(callable(PreTradeHardRiskEngine) and callable(UpstoxV3LiveBrokerOMSAdapter), "Missing broker OMS")
require(callable(MarketClockScheduler) and callable(AutonomousSkillArenaWorkflow), "Missing autonomous workflows")
require(callable(rehearse_interrupted_day_recovery), "Missing installed interrupted-day recovery")
require(callable(run_10k_scale_replay_benchmark), "Missing installed single-scope HTTP benchmark")
require(callable(validate_bandit_episode_parity), "Missing installed contextual-bandit parity validation")
require(callable(validate_disjoint_rl_splits), "Missing installed RL split validation")
require(callable(start_current_api), "Missing current research startup")

with patch("socket.socket.connect", side_effect=AssertionError("Unexpected network request")), \
        patch("psycopg.connect", side_effect=AssertionError("Unexpected database connection")):
    dsn = "host=/run/r2p-test dbname=unused"
    for enabled in (False, True):
        app = connected_market.create_fixture_market_app(
            token="fixture-operator", viewer_token="fixture-viewer", supervised_dsn=dsn,
            reader_dsn=dsn, replay_dsn=dsn if enabled else None,
        )
        routes = {(method, route.path) for route in app.routes for method in route.methods}
        for action in ("sources", "investor/runs", "investor/summary", "status"):
            require(("GET", f"/market/v2/{action}") in routes, f"Missing GET {action}")
        require(("POST", "/market/v2/collections/preview") in routes, "Missing preview")
        for action in ("event-research", "replay"):
            for method in ("GET", "POST"):
                require(((method, f"/market/v2/{action}") in routes) == enabled, f"Incorrect {action} opt-in")
    for adapter in ("generic-v1", "upstox-shaped-v1", "evidence-v1"):
        req = PreviewRequest(adapter=adapter, cutoff="2026-12-17T09:00:00+05:30")
        result = preview_acquisition(req)
        require(result["status"] == "validated" and result["stored"] is False, f"Bad preview: {adapter}")
    for load in (_default_evidence, _default_relationships, _default_fundamentals):
        load()
    for sample in research_fixture_dir().glob("*.json"):
        original = Path("/app/fixtures/research-to-paper") / sample.name
        require(sample.read_bytes() == original.read_bytes(), f"Stale sample: {sample.name}")
print("Engineering-only source/package parity verified; no deployment, provider, permission, or live-operations claim.")
