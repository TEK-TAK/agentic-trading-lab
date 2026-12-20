"""Public exchange disclosures and exploratory macro schedules."""

from __future__ import annotations

from collections.abc import Callable, Sequence
import csv
from dataclasses import dataclass
from datetime import UTC, date, datetime, time as clock_time, timedelta
from pathlib import Path
import time
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx

from .simulator import ValidationError

US_EASTERN = ZoneInfo("America/New_York")
IST = ZoneInfo("Asia/Kolkata")

_ALLOWED_PUBLIC_HOSTS = frozenset({
    "www.nseindia.com",
    "nseindia.com",
    "nsearchives.nseindia.com",
    "api.bseindia.com",
    "www.bseindia.com",
    "www.rbi.org.in",
    "dbie.rbi.org.in",
    "www.fbil.org.in",
    "www.federalreserve.gov",
    "api.eia.gov",
})


def _next_weekday(d: date) -> date:
    nxt = d + timedelta(days=1)
    while nxt.weekday() >= 5:
        nxt += timedelta(days=1)
    return nxt


def fed_h10_published_at(obs_date: date) -> datetime:
    """Estimate H.10's Monday schedule, not actual publication or holiday adjustments."""
    days_until_monday = (7 - obs_date.weekday()) % 7
    if days_until_monday == 0:
        days_until_monday = 7
    release_day = obs_date + timedelta(days=days_until_monday)
    return datetime.combine(release_day, clock_time(16, 15), tzinfo=US_EASTERN).astimezone(UTC)


def fed_h15_published_at(obs_date: date) -> datetime:
    """Estimate H.15's next-weekday schedule without evidence of publication."""
    release_day = _next_weekday(obs_date)
    return datetime.combine(release_day, clock_time(16, 15), tzinfo=US_EASTERN).astimezone(UTC)


def load_fed_macro_csv(
    csv_path: Path | str,
    *,
    start_date: date | str | None = None,
    end_date: date | str | None = None,
    received_lag: timedelta = timedelta(minutes=5),
) -> list[dict[str, Any]]:
    """A later snapshot supplies values, not original vintages or historical receipt times."""
    if received_lag < timedelta(0):
        raise ValidationError("Estimated receipt lag cannot be negative.")
    path = Path(csv_path)
    if not path.is_file():
        raise ValidationError(f"Missing Federal Reserve macro CSV: {path}")
    start_d = date.fromisoformat(start_date) if isinstance(start_date, str) else start_date
    end_d = date.fromisoformat(end_date) if isinstance(end_date, str) else end_date
    if start_d and end_d and end_d < start_d:
        raise ValidationError("end_date cannot precede start_date.")

    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        expected = {"observation_date", "inr_per_usd", "us_treasury_10y_pct"}
        if not reader.fieldnames or not expected.issubset(set(reader.fieldnames)):
            raise ValidationError("macro.csv must contain observation_date, inr_per_usd, us_treasury_10y_pct.")
        for row in reader:
            obs = date.fromisoformat(row["observation_date"].strip())
            if start_d and obs < start_d:
                continue
            if end_d and obs > end_d:
                continue
            fx_raw = (row.get("inr_per_usd") or "").strip()
            y10_raw = (row.get("us_treasury_10y_pct") or "").strip()

            h10_pub = fed_h10_published_at(obs)
            records.append({
                "provider": "FED_BOARD",
                "series_id": "RXI_N.B.IN",
                "observation_date": obs.isoformat(),
                "value": fx_raw if fx_raw else None,
                "unit": "INR_per_USD",
                "scope_level": "global",
                "estimated_published_at": h10_pub.isoformat(),
                "estimated_received_at": (h10_pub + received_lag).isoformat(),
            })

            h15_pub = fed_h15_published_at(obs)
            records.append({
                "provider": "FED_BOARD",
                "series_id": "RIFLGFCY10_N.B",
                "observation_date": obs.isoformat(),
                "value": y10_raw if y10_raw else None,
                "unit": "percent_per_annum",
                "scope_level": "global",
                "estimated_published_at": h15_pub.isoformat(),
                "estimated_received_at": (h15_pub + received_lag).isoformat(),
            })
    return records


@dataclass
class PublicIndianFeedClient:
    """Allowlisted, polite (<= 2 req/s) read-only HTTPS fetcher for public exchange & macro feeds."""

    min_interval_seconds: float = 0.5
    timeout_seconds: float = 15.0
    transport: httpx.BaseTransport | None = None
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _last_call: float = 0.0

    def _check_url(self, url: str) -> str:
        parsed = urlsplit(url.strip())
        host = (parsed.hostname or "").lower()
        if parsed.scheme.lower() != "https" or host not in _ALLOWED_PUBLIC_HOSTS:
            raise ValidationError(f"Disallowed public feed URL or host: {host or url!r}")
        return url.strip()

    def _throttle(self) -> None:
        now = self.clock()
        elapsed = now - self._last_call
        if self._last_call > 0 and elapsed < self.min_interval_seconds:
            self.sleep(self.min_interval_seconds - elapsed)
        self._last_call = self.clock()

    def fetch_nse_corporate_announcements(
        self,
        *,
        from_date: date | str,
        to_date: date | str,
        symbol_to_issuer: dict[str, str] | None = None,
        received_at: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch public NSE corporate announcements JSON and normalize for ExchangeDisclosureCollector."""
        d_from = date.fromisoformat(from_date) if isinstance(from_date, str) else from_date
        d_to = date.fromisoformat(to_date) if isinstance(to_date, str) else to_date
        warmup_url = self._check_url("https://www.nseindia.com/")
        api_url = self._check_url("https://www.nseindia.com/api/corporate-announcements")
        headers = {
            "User-Agent": "AgenticTradingLabResearch/1.0 (personal-offline-research)",
            "Accept": "application/json, text/plain, */*",
        }
        rec_ts = (received_at or datetime.now(UTC)).astimezone(UTC)
        with httpx.Client(timeout=self.timeout_seconds, transport=self.transport, headers=headers, trust_env=False) as client:
            self._throttle()
            client.get(warmup_url)
            self._throttle()
            resp = client.get(
                api_url,
                params={
                    "index": "equities",
                    "from_date": d_from.strftime("%d-%m-%Y"),
                    "to_date": d_to.strftime("%d-%m-%Y"),
                },
            )
            resp.raise_for_status()
            items = resp.json()
        if not isinstance(items, list):
            raise ValidationError("Unexpected NSE corporate announcements payload.")
        normalized: list[dict[str, Any]] = []
        mapping = symbol_to_issuer or {}
        for idx, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            sym = str(item.get("symbol") or "").strip().upper()
            if symbol_to_issuer is not None and sym not in mapping:
                continue
            issuer = mapping.get(sym, sym)
            if not issuer:
                continue
            seq_id = str(item.get("seq_id") or f"nse-ann-{d_from.isoformat()}-{idx}")
            desc = str(item.get("desc") or "Corporate Announcement").strip()
            att_text = str(item.get("attchmntText") or desc).strip()
            dt_str = str(item.get("an_dt") or "").strip()
            try:
                pub_ist = datetime.strptime(dt_str, "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
            except ValueError:
                continue
            normalized.append({
                "venue": "NSE",
                "issuer_id": issuer,
                "evidence_id": f"nse-ann-{seq_id}",
                "title": f"{sym}: {desc}",
                "body": att_text,
                "category": desc,
                "published_at": pub_ist.isoformat(),
                "received_at": rec_ts.isoformat(),
            })
        return normalized
