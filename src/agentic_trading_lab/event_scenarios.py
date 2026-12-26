"""Server-owned fictional observations for connected event research."""

from dataclasses import dataclass
from decimal import Decimal

from .event_journal import MarketEvent
from .evidence_records import Economic, EvidenceRevision, Filing
from .retrieval import session_cutoff_ist


OIL_SCENARIO_ID = "oil-research.v1"
OIL_DECLINE_SCENARIO_ID = "oil-decline-research.v1"
DISCLOSURE_SCENARIO_ID = "disclosure-research.v1"
_SESSION = "2026-12-17"
CONNECTED_CUTOFFS: tuple[str, ...] = ("09:00", "09:01", "11:31")


@dataclass(frozen=True)
class EventScenarioSpec:
    scenario_id: str
    session: str
    calendar_version: str
    cutoffs: tuple[str, ...]
    reference: MarketEvent | None
    releases: tuple[MarketEvent, ...]


def _oil(
    stream: str, observed: str, available: str, value: str, revision: int = 1,
    *, scenario_id: str = OIL_SCENARIO_ID,
) -> MarketEvent:
    observation = session_cutoff_ist(_SESSION, observed)
    stamp = session_cutoff_ist(_SESSION, available)
    identity = f"{scenario_id}:{stream}"
    return MarketEvent(
        version="market-event.v1", data_class="fictional", observed_at=observation,
        affected_ids=("fuel", "transport"),
        payload=EvidenceRevision(
            source_id="fixture-statistics", event_id=identity, origin_id=f"{identity}:origin",
            revision=revision, supersedes_revision=revision - 1 if revision > 1 else None,
            observation_date=observation.date(), published_at=stamp, received_at=stamp, available_from=stamp,
            data=Economic(family="economic", issuer="GLOBAL", series_id="oil",
                          value=Decimal(value), unit="index points"),
        ),
    )


OIL_REFERENCE: MarketEvent = _oil("reference", "08:25", "08:30", "100")
OIL_RELEASES: tuple[MarketEvent, ...] = (
    _oil("release", "08:40", "08:45", "107.5"),
    _oil("release", "08:40", "09:00", "100", revision=2),
    _oil("release", "08:40", "11:30", "95", revision=3),
)

OIL_DECLINE_REFERENCE: MarketEvent = _oil(
    "reference", "08:25", "08:30", "100", scenario_id=OIL_DECLINE_SCENARIO_ID,
)
OIL_DECLINE_RELEASES: tuple[MarketEvent, ...] = (
    _oil("release", "08:40", "08:45", "92.5", scenario_id=OIL_DECLINE_SCENARIO_ID),
    _oil("release", "08:40", "09:00", "100", revision=2, scenario_id=OIL_DECLINE_SCENARIO_ID),
    _oil("release", "08:40", "11:30", "105", revision=3, scenario_id=OIL_DECLINE_SCENARIO_ID),
)

def _filing(revision: int, available: str, growth: str) -> MarketEvent:
    stamp = session_cutoff_ist(_SESSION, available)
    return MarketEvent(
        version="market-event.v1", data_class="fictional", affected_ids=("B",),
        observed_at=session_cutoff_ist(_SESSION, "08:40"),
        payload=EvidenceRevision(
            source_id="fixture-exchange", event_id="baywing-guidance", origin_id="baywing-guidance",
            revision=revision, supersedes_revision=revision - 1 if revision > 1 else None,
            observation_date=stamp.date(), published_at=stamp, received_at=stamp, available_from=stamp,
            data=Filing(family="filing", issuer="Baywing", text=f"Passenger growth guidance: {growth}%."),
        ),
    )


EVENT_SCENARIOS: dict[str, EventScenarioSpec] = {
    DISCLOSURE_SCENARIO_ID: EventScenarioSpec(
        scenario_id=DISCLOSURE_SCENARIO_ID, session=_SESSION, calendar_version="dec-v1",
        cutoffs=CONNECTED_CUTOFFS, reference=None,
        releases=(_filing(1, "08:45", "+8"), _filing(2, "09:00", "+5"), _filing(3, "11:30", "-3")),
    ),
    OIL_SCENARIO_ID: EventScenarioSpec(
        scenario_id=OIL_SCENARIO_ID,
        session=_SESSION,
        calendar_version="dec-v1",
        cutoffs=CONNECTED_CUTOFFS,
        reference=OIL_REFERENCE,
        releases=OIL_RELEASES,
    ),
    OIL_DECLINE_SCENARIO_ID: EventScenarioSpec(
        scenario_id=OIL_DECLINE_SCENARIO_ID,
        session=_SESSION,
        calendar_version="dec-v1",
        cutoffs=CONNECTED_CUTOFFS,
        reference=OIL_DECLINE_REFERENCE,
        releases=OIL_DECLINE_RELEASES,
    ),
}
