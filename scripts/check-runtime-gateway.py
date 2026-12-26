"""Run inside the isolated runtime-check API via python -IB - (no provider or secret access)."""

from hashlib import sha256
import os
from pathlib import Path
import socket
import sys
import sysconfig

import httpx
import psycopg

from agentic_trading_lab import llm_reader


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


require(not os.getenv("MARKET_READER") and not os.getenv("MARKET_DATA_MODE")
        and os.environ["MARKET_REPLAY"] == "off", "Expected a connectivity-only deployment check.")
package = Path(llm_reader.__file__).resolve().parent
require(package.parent == Path(sysconfig.get_path("purelib")), "Worker is not installed.")
require(not llm_reader.runtime_route_ready("READER"), "Unexpected inference configuration.")
require(callable(llm_reader.LiveLLMReader.critique) and callable(llm_reader.LiveLLMReader.explain),
        "Missing two-tier worker code.")
base = os.environ["READER_API_BASE"]
require(base == llm_reader.RUNTIME_GATEWAY, "Unexpected runtime gateway.")
print("Two-tier code installed. No models configured or inference requested.")

with psycopg.connect(os.environ["RESEARCH_V2_READER_URL"]) as conn:
    conn.execute("SET TRANSACTION READ ONLY")
    identity = conn.execute("""
        SELECT current_setting('cluster_name'), current_setting('listen_addresses'),
               inet_server_addr() IS NULL, current_user
    """).fetchone()
    require(identity == ("r2p-supervised-test", "", True, "r2p_reader"), "Unexpected database target.")
    require(conn.execute("SELECT count(*) FROM research_v1.research_scopes").fetchone() == (0,),
            "Expected an empty, migrated test store.")

# The reader must not own or inspect the migration ledger. Compare the
# bootstrap operator's digest of psql -At output instead of widening grants.
files = sorted((package / "research_migrations").glob("*.sql"))
history = "".join(f"{p.name}|{sha256(p.read_bytes()).hexdigest()}\n" for p in files)
require(len(files) >= 18 and sys.argv[1:] == [sha256(history.encode()).hexdigest()],
        "Database and installed migration history differ.")
print(f"Verified {len(files)} installed migrations against the isolated database.")

host = httpx.URL(base).host
require(bool(socket.getaddrinfo(host, 20128, type=socket.SOCK_STREAM)), "Gateway DNS failed.")
with httpx.Client(trust_env=False, timeout=5, follow_redirects=False) as client:
    health = client.get("http://127.0.0.1:8000/health")
    require(health.status_code == 200 and health.json().get("live_orders_enabled") is False
            and health.json().get("data_ready") is False and health.json().get("llm_enabled") is False,
            "Worker health check failed.")
    require(client.get("http://127.0.0.1:8000/market/v2/investor/runs").status_code == 503,
            "Unconfigured worker must not serve sample records.")
    origin = base.removesuffix("/v1")
    require(client.get(origin + "/healthz").status_code == 200, "Gateway TLS health check failed.")
    require(client.get(origin + "/").status_code == 403, "Gateway UI should not be exposed to the worker.")
    print("Worker HTTP and verified runtime DNS/TLS health passed; admin UI denied.")
