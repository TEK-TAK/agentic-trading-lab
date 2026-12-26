"""Acquire one dual-venue session observation for an already armed mission."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Literal

from .market_records import IST
from .mission_control import MissionTick, SessionRefresh, session_control_in, tick_mission
from .research_pool import Database, transaction
from .simulator import IdempotencyConflictError, ValidationError


def _timestamp(value: object, day: date) -> datetime:
    if type(value) is not int:
        raise ValidationError("Invalid exchange timestamp.")
    try:
        instant = datetime.fromtimestamp(value / 1000, IST)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValidationError("Invalid exchange timestamp.") from exc
    if instant.date() != day:
        raise ValidationError("Exchange timestamp outside the requested session.")
    return instant


@dataclass(frozen=True)
class SessionFeed:
    """Server-side binding to a scoped, grant-checking request_json transport."""

    mission_id: str
    calendar_version: str
    data_class: Literal["fictional", "historical"]
    request_json: Callable[[str, str], dict]

    def _data(self, path: str) -> object:
        response = self.request_json("GET", path)
        if not isinstance(response, dict) or response.get("status") != "success" or "data" not in response:
            raise ValidationError("Invalid exchange response.")
        return response["data"]

    def _holiday(self, day: date) -> bool:
        rows = self._data("/v2/market/holidays")
        if not isinstance(rows, list):
            raise ValidationError("Invalid holiday calendar.")
        matches = [row for row in rows if isinstance(row, dict) and row.get("date") == day.isoformat()
                   and row.get("holiday_type") == "TRADING_HOLIDAY"]
        if len(matches) != 1:
            return False
        closed = matches[0].get("closed_exchanges")
        opened = matches[0].get("open_exchanges")
        return (isinstance(closed, list) and "NSE" in closed and "BSE" in closed
                and isinstance(opened, list) and all(
                    isinstance(row, dict) and isinstance(row.get("exchange"), str)
                    and row["exchange"] not in ("NSE", "BSE") for row in opened
                ))

    def observe(self, command: SessionRefresh, started: datetime) -> MissionTick:
        day = started.astimezone(IST).date()

        def tick(status: Literal["open", "closed", "holiday", "halted"],
                 opening: datetime | None = None, closing: datetime | None = None) -> MissionTick:
            return MissionTick(action="tick", mission_id=command.mission_id,
                               expected_generation=command.expected_generation,
                               calendar_version=self.calendar_version, observed_at=started,
                               market_status=status, opens_at=opening, closes_at=closing)

        rows = self._data(f"/v2/market/timings/{day.isoformat()}")
        if not isinstance(rows, list) or not all(
            isinstance(row, dict) and isinstance(row.get("exchange"), str) for row in rows
        ):
            raise ValidationError("Invalid exchange calendar.")
        windows: dict[str, tuple[datetime, datetime]] = {}
        for row in rows:
            venue = row.get("exchange")
            if venue not in ("NSE", "BSE"):
                continue
            if venue in windows:
                raise ValidationError("Ambiguous exchange window.")
            opening = _timestamp(row.get("start_time"), day)
            closing = _timestamp(row.get("end_time"), day)
            if opening >= closing:
                raise ValidationError("Invalid session window.")
            windows[venue] = opening, closing
        if not windows and self._holiday(day):
            return tick("holiday")
        if len(windows) != 2 or windows["NSE"] != windows["BSE"]:
            raise ValidationError("Missing or conflicting NSE/BSE session windows.")

        opening, closing = windows["NSE"]
        states: set[str] = set()
        for venue in ("NSE", "BSE"):
            row = self._data(f"/v2/market/status/{venue}")
            if not isinstance(row, dict) or row.get("exchange") != venue:
                raise ValidationError("Exchange identity mismatch.")
            status = row.get("status")
            if status in ("HALT", "HALTED"):
                return tick("halted")
            # last_updated is the phase change time, not the response receipt time.
            changed = _timestamp(row.get("last_updated"), day)
            if changed > datetime.now(UTC):
                raise ValidationError("Future exchange status.")
            if status == "NORMAL_OPEN" and opening <= changed < closing:
                states.add("open")
            elif status in ("PRE_OPEN_START", "PRE_OPEN_END") and changed <= opening and started < opening:
                states.add("closed")
            elif status in ("NORMAL_CLOSE", "CLOSING_START", "CLOSING_END") and closing <= changed:
                states.add("closed")
            else:
                raise ValidationError("Unrecognized exchange phase.")
        if len(states) != 1:
            raise ValidationError("Exchanges disagree on the market phase.")
        return tick("open" if "open" in states else "closed", opening, closing)


def refresh_session(
    dsn: Database, command: SessionRefresh, *, feed: SessionFeed | None, armed_generation: int | None,
) -> dict:
    with transaction(dsn) as conn:
        spec, state = session_control_in(conn, command, armed_generation)
        if state["lifecycle_state"] != "armed":
            return {"configured": True, "transitioned": False, **state}
        if feed is None:
            raise ConnectionError("No session feed configured.")
        if (feed.mission_id, feed.calendar_version, feed.data_class) != (
            spec.mission_id, spec.calendar_version, spec.data_class
        ):
            raise IdempotencyConflictError("Session feed does not match mission scope.")

    # Never hold the mission lock across I/O. Recheck generation on commit.
    started = datetime.now(UTC)
    try:
        tick = feed.observe(command, started)
    except (ConnectionError, ValidationError) as exc:
        unavailable = MissionTick(action="tick", mission_id=spec.mission_id,
                                  expected_generation=command.expected_generation,
                                  calendar_version=spec.calendar_version, observed_at=started,
                                  market_status="unknown")
        tick_mission(dsn, unavailable, armed_generation=armed_generation)
        raise ConnectionError("Session evidence unavailable or inconsistent.") from exc
    result = tick_mission(dsn, tick, armed_generation=armed_generation)
    return {**result, "session_observation": tick.model_dump(mode="json")}
