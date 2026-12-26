"""Small probe entry point for live virtual runtime health and market quote access."""
from __future__ import annotations
import json
import os
from pathlib import Path
from datetime import UTC, datetime
from agentic_trading_lab.virtual_market_runtime import DEFAULT_NSE_WATCHLIST, _default_upstox_quote_fetcher

mode = os.environ.get("PROBE_MODE", "quotes")
if mode == "secrets":
    print(json.dumps({
        "upstox_token": Path("/run/secrets/upstox_analytics_token").is_file(),
        "reader_token": Path("/run/secrets/omniroute_reader").is_file(),
        "relay_socket": Path(os.environ.get("UPSTOX_RELAY_SOCKET", "/run/upstox-relay/relay.sock")).exists(),
        "relay_ca": Path(os.environ.get("UPSTOX_CA_BUNDLE", "")).is_file(),
    }))
elif mode == "quotes":
    status, quotes = _default_upstox_quote_fetcher(Path("/run/secrets/upstox_analytics_token"))(
        DEFAULT_NSE_WATCHLIST, datetime.now(UTC)
    )
    print(json.dumps({"market_status": status, "quote_count": len(quotes),
                      "sample": [{"symbol": x.issuer, "ltp": str(x.quote.ltp)} for x in quotes[:3]]}))
else:
    raise SystemExit("Unknown PROBE_MODE")
