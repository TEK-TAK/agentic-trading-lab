"""Turn the authorized session universe into a dated, auditable research queue."""

from datetime import datetime
import re

from .market import MarketScreen, Policy, market_digest
from .market_records import IST
from .market_snapshot import MarketSnapshotPort, read_snapshot
from .mission_control import MissionSpec
from .research_context import CompanyResearchPlan, FrozenResearchContext, SelectiveResearchPlan, freeze_research
from .research_contracts import ResearchRunRequest
from .research_pool import Database
from .simulator import ValidationError


def research_queue(screen: MarketScreen, mission: MissionSpec) -> tuple[SelectiveResearchPlan, dict]:
    """Rank research candidates, never orders. Keep scanner vetoes binding."""
    selected = []
    shortlist = []
    vetoed = 0
    deferred = 0
    for row in sorted(screen.ranked, key=lambda r: (-r.forecast.expected_net_inr, r.candidate.security.code)):
        candidate = row.candidate
        stock = candidate.security
        if (row.reasons or (mission.allowed_issuers and stock.issuer not in mission.allowed_issuers)
                or not re.fullmatch(r"IN[A-Z0-9]{9}[0-9]", stock.code)
                or candidate.chosen_venue not in ("NSE", "BSE")):
            vetoed += 1
            continue
        if len(selected) == 20:
            deferred += 1
            continue
        reasons = (
            f"{row.forecast.rises}/{row.forecast.samples} settled moves were positive",
            f"Historical mean after estimated costs: INR {row.forecast.expected_net_inr} per INR {screen.policy.notional_inr}",
            f"Highest eligible liquidity: {candidate.chosen_venue}",
        )
        selected.append(CompanyResearchPlan(subject=stock.code, selection_reasons=reasons))
        shortlist.append({
            "rank": len(selected), "isin": stock.code, "issuer": stock.issuer, "industry": stock.industry,
            "venue": candidate.chosen_venue, "reasons": list(reasons),
        })
    return SelectiveResearchPlan(selected=tuple(selected)), {
        "coverage": screen.coverage, "vetoed_after_screen": vetoed,
        "deferred": deferred, "shortlist": shortlist,
    }


def prepare_stock_bank(
    mission: MissionSpec, bank: MarketSnapshotPort, reader_dsn: Database, now: datetime,
) -> tuple[FrozenResearchContext, dict]:
    source = bank.source
    if source.data_class != "historical" or not source.authorization_id or source.coverage.market != "complete":
        raise ValidationError("Current research needs a complete authorized market bank.")
    session = now.astimezone(IST).date().isoformat()
    policy = Policy(version="current-research-v1")
    request = ResearchRunRequest(
        version="r2p.v1", experiment_id=mission.experiment_id, book_id=mission.scope_id,
        run_id=market_digest(("morning.v1", mission.mission_id, session, source.batch_id)),
        market="BOTH", session=session, horizon="next_session", batch_id=source.batch_id,
        policy_version=policy.version,
    )
    if now < request.cutoff:
        raise ValidationError("The morning evidence cutoff has not passed.")
    snapshot = read_snapshot(request, bank, at=now, policy=policy, purpose="research_only",
                             allow_historical=True, require_external_model=True)
    membership = snapshot.membership
    if (snapshot.manifest.calendar_version != mission.calendar_version
            or snapshot.manifest.data_class != "historical"
            or snapshot.manifest.authorization_id != source.authorization_id
            or membership.expected_listings != len(membership.listings)
            or not all(snapshot.screen.coverage[v] for v in ("NSE", "BSE"))):
        raise ValidationError("Unreconciled trading calendar, authorization or listing coverage.")
    plan, summary = research_queue(snapshot.screen, mission)
    context = freeze_research(request, snapshot, reader_dsn, query=mission.objective,
                              vector=None, allow_historical=True)
    if not any(e.subject == "GLOBAL" and e.category == "macro" for e in context.excerpts):
        raise ValidationError("Missing macro evidence.")
    context = context.model_copy(update={"selective_plan": plan})
    summary.update(
        purpose="research_only", session=session, evidence_cutoff=request.cutoff.isoformat(),
        snapshot_hash=context.run.snapshot_hash, batch_id=request.batch_id,
        evidence_digest=market_digest((snapshot.manifest.content_hash, source.authorization_id,
                                       [e.reader_revision() for e in context.excerpts], summary)),
    )
    return context, summary
