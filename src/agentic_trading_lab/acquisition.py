"""Read-only acquisition previews from registered fictional inputs."""

from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import field_validator

from .evidence_records import EvidenceWindow, FictionalEvidence
from .market import market_digest
from .market_records import FixtureMarket, FixtureWindow, Provider
from .research_contracts import Instant, _Record
from .simulator import ValidationError

_ROOT = Path(__file__).resolve().parents[2] / "fixtures" / "research-to-paper"
_MARKETS: dict[Provider, str] = {
    "generic-v1": "generic-v1.json",
    "upstox-shaped-v1": "upstox-shaped-v1.json",
}


class PreviewRequest(_Record):
    adapter: Provider | Literal["evidence-v1"]
    cutoff: Instant

    @field_validator("cutoff", mode="before")
    @classmethod
    def parse_cutoff(cls, value: object) -> object:
        return datetime.fromisoformat(value) if isinstance(value, str) else value


def acquire_fixture(request: PreviewRequest) -> FixtureWindow | EvidenceWindow:
    """Keep the typed window and its provenance for downstream consumers."""
    if request.adapter == "evidence-v1":
        pack = FictionalEvidence.model_validate_json((_ROOT / "evidence-v1.json").read_bytes())
        window = pack.at(request.cutoff)
        if window.quarantined:
            raise ValidationError("Disputed evidence in acquisition preview.")
        return window
    market = FixtureMarket(_ROOT / _MARKETS[request.adapter], request.adapter)
    result = market.window(request.cutoff)
    if result.quarantined:
        raise ValidationError("Invalid market records in acquisition preview.")
    return result


def preview_acquisition(request: PreviewRequest) -> dict:
    window = acquire_fixture(request)
    if isinstance(window, FixtureWindow):
        counts = Counter(record.economics.kind for record in window.records)
        identity = (window.calendar_version, window.sessions,
                    [record.model_dump(mode="json") for record in window.records])
    else:
        counts = Counter(window.coverage)
        identity = [[row.model_dump(mode="json") for row in group] for group in window.reports]
    return {
        "adapter": request.adapter, "cutoff": request.cutoff, "data_class": "fictional",
        "provider_access": "unverified", "stored": False, "counts": dict(counts),
        "status": "validated" if counts.total() else "empty",
        "digest": market_digest(("acquisition-preview.v1", request.model_dump(mode="json"), identity)),
    }
