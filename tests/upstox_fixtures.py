"""Fictional wire payloads and separately dated observations for offline collector tests."""

from datetime import datetime, timedelta

from agentic_trading_lab.historical_market import market_evidence_key
from agentic_trading_lab.retrieval import session_cutoff_ist


def instrument_file(rows, evidence):
    instruments = []
    for row in rows:
        segment = row["segment"]
        wire = {
            "segment": segment, "exchange": segment[:3], "instrument_type": row["series"],
            "trading_symbol": row["trading_symbol"], "name": row["name"],
            "isin": row["isin"], "instrument_key": row["instrument_key"],
        }
        evidence[market_evidence_key("listing", wire["instrument_key"], wire)] = {
            "code": row["code"], "industry": row["industry"], "valid_from": row["valid_from"],
            "liquidity": row["liquidity"], "cost_inr": row["cost_inr"],
            "published_at": row["published_at"], "received_at": row["published_at"],
        }
        instruments.append(wire)
    return instruments


def candle_evidence(evidence, key, interval, candles):
    for candle in candles:
        start = datetime.fromisoformat(candle[0])
        publication = (start.replace(hour=15, minute=30) if interval == "1d"
                       else start + timedelta(minutes=int(interval[:-1])))
        evidence[market_evidence_key(f"candle:{interval}", key, candle)] = {
            "revision": 1, "opening_basis": "official_open" if interval == "1d" else "interval_open",
            "published_at": publication.isoformat(), "received_at": (publication + timedelta(seconds=1)).isoformat(),
        }


def opening_capture(evidence, session, quotes, *, seconds=60):
    start = session_cutoff_ist(session, "09:15")
    published = start + timedelta(seconds=seconds)
    data = {}
    for label, key, price, capacity in quotes:
        row = {
            "instrument_token": key, "last_price": 101,
            "prev_ohlc": {"open": 99, "ts": int((start - timedelta(days=1)).timestamp() * 1000)},
            "live_ohlc": {"open": price, "ts": int(start.timestamp() * 1000)},
        }
        data[label] = row
        evidence[market_evidence_key("opening", key, row)] = {
            "published_at": published.isoformat(), "received_at": published.isoformat(),
            "capacity": capacity, "comparable": True, "opening_basis": "official_open",
        }
    return {"status": "success", "data": data}
