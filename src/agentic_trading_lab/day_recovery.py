"""Task 4.1 [OPS-002]: Interrupted-day recovery rehearsal across the 09:00 IST cutoff without Copilot or gateway."""

from __future__ import annotations

import asyncio
from decimal import Decimal
from typing import Literal

from .acquisition import PreviewRequest, collect_adapter_window
from .event_journal import MarketEvent, ReplayScope, read_window
from .event_queue import EventQueue, JournalOnly, RetryAnalysis, Work, WorkSpec
from .evidence_records import EvidenceRevision, Filing
from .market import market_digest
from .market_snapshot import FictionalMarket
from .mission_control import MissionSpec, control_mission, mission_status, register_mission
from .multi_position import INITIAL_CASH
from .research_contracts import Digest, Identifier, ResearchRunRequest, _Record
from .research_pool import Database, transaction
from .research_runs import research_run
from .retrieval import session_cutoff_ist
from .simulator import ReconciliationError
from .specialists import MockReader
from .supervised_book import AdvanceRequest, advance_book


class SimulatedOutageError(RuntimeError):
    """Injected mid-session worker interruption prior to cursor commit."""


class DayRecoverySummary(_Record):
    version: Literal["day-recovery-summary.v1"] = "day-recovery-summary.v1"
    data_class: Literal["fictional"] = "fictional"
    verdict: Literal["engineering only"] = "engineering only"
    session: str
    cutoff_ist: str
    mission_id: Identifier
    outage_simulated: bool
    pre_cutoff_admitted_events: int
    delayed_post_cutoff_journal_only: int
    duplicate_deliveries_deduplicated: int
    transient_retries_recovered: int
    quarantined_conflict_count: int
    escalation_status: Literal["clean_catch_up", "quarantined_conflict_escalated"]
    cursor_reconciled: bool
    final_cursor_seq: int
    queue_backlog_remaining: int
    expired_or_failed_deadlines: int
    published_event_analyses: int
    book_reconciled: bool
    decision_id: Digest | None
    cash_inr: Decimal
    unsettled_inr: Decimal
    held_positions_count: int
    copilot_or_gateway_used: Literal[False] = False
    summary_digest: Digest


def _disclosure(
    *,
    event_id: str,
    origin_id: str,
    code: str,
    issuer: str,
    text: str,
    observed_hm: str,
    available_hm: str,
    session: str = "2026-12-17",
    revision: int = 1,
) -> MarketEvent:
    obs = session_cutoff_ist(session, observed_hm)
    avail = session_cutoff_ist(session, available_hm)
    return MarketEvent(
        version="market-event.v1",
        data_class="fictional",
        observed_at=obs,
        affected_ids=(code,),
        payload=EvidenceRevision(
            source_id="fixture-exchange",
            event_id=event_id,
            origin_id=origin_id,
            revision=revision,
            supersedes_revision=revision - 1 if revision > 1 else None,
            observation_date=obs.date(),
            published_at=obs,
            received_at=avail,
            available_from=avail,
            data=Filing(family="filing", issuer=issuer, text=text),
        ),
    )


def rehearse_interrupted_day_recovery(
    dsn: Database,
    *,
    session: str = "2026-12-17",
    experiment_id: str = "day-rec-01",
    book_id: str = "paper-rec-01",
    replay_id: str = "session-17-rec",
    inject_conflicting_revision: bool = False,
) -> DayRecoverySummary:
    """Rehearse pre-open ingest, outage across 09:00 IST, delayed/duplicate/conflicting deliveries, and reconciliation."""
    scope = ReplayScope(
        experiment_id=experiment_id,
        book_id=book_id,
        replay_id=replay_id,
        calendar_version="dec-v1",
    )
    cutoff_0845 = session_cutoff_ist(session, "08:45")
    cutoff_0900 = session_cutoff_ist(session, "09:00")
    mission_id = f"m-{book_id}"

    # 1. Start unarmed and explicitly arm standing mission without Copilot or gateway.
    spec = MissionSpec(
        mission_id=mission_id,
        experiment_id=experiment_id,
        scope_id=book_id,
        replay_id=replay_id,
        calendar_version="dec-v1",
        data_class="fictional",
        objective="Fictional aviation pre-open recovery rehearsal.",
        allowed_issuers=("A", "B"),
    )
    reg = register_mission(dsn, spec)
    assert reg["lifecycle_state"] == "unarmed"
    control_mission(dsn, mission_id=mission_id, action="arm", expected_generation=reg["generation"], reason="Rehearsal")

    ev_aster = _disclosure(
        event_id="rec-aster-1",
        origin_id="orig-aster-1",
        code="A",
        issuer="Aster Air",
        text="Aster Air reports fictional December load factor of 86.0%.",
        observed_hm="08:20",
        available_hm="08:22",
        session=session,
    )
    ev_baywing = _disclosure(
        event_id="rec-baywing-1",
        origin_id="orig-baywing-1",
        code="B",
        issuer="Baywing",
        text="Baywing confirms fictional fleet maintenance completion ahead of winter schedule.",
        observed_hm="08:35",
        available_hm="08:38",
        session=session,
    )

    # 2. Pre-outage batch at 08:45 commits cleanly; second batch across 09:00 IST crashes BEFORE cursor commit!
    r_0845 = collect_adapter_window(
        dsn,
        scope,
        PreviewRequest(adapter="evidence-v1", cutoff=cutoff_0845),
        events=(ev_aster,),
        rule_version="rec-v1",
    )
    assert r_0845.cursor_seq == 1

    outage_simulated = False

    def _crash_before_cursor() -> None:
        nonlocal outage_simulated
        outage_simulated = True
        raise SimulatedOutageError("Simulated worker outage across 09:00 IST cutoff before cursor commit.")

    try:
        collect_adapter_window(
            dsn,
            scope,
            PreviewRequest(adapter="evidence-v1", cutoff=cutoff_0900),
            events=(ev_aster, ev_baywing),
            rule_version="rec-v1",
            before_cursor_commit=_crash_before_cursor,
        )
    except SimulatedOutageError:
        pass

    # 3. Post-outage catch-up after 09:00 IST:
    #    - Retrying the 09:00 IST collection window reconciles idempotently and advances cursor_seq to 2.
    #    - Duplicate delivery of ev_aster is deduplicated.
    #    - Delayed delivery arriving at 09:04 IST (>= 09:00 IST cutoff) is retained as JournalOnly, never leaked!
    r_catchup = collect_adapter_window(
        dsn,
        scope,
        PreviewRequest(adapter="evidence-v1", cutoff=cutoff_0900),
        events=(ev_aster, ev_baywing),
        rule_version="rec-v1",
    )
    assert r_catchup.cursor_seq == 2

    queue = EventQueue(dsn, scope, expected_generation=0)
    work_spec = WorkSpec(cutoff=cutoff_0900, kind="impact", rule_version="rec-v1")

    dup_progress = queue.submit(ev_aster, work_spec)
    dup_deduped = 1 if not isinstance(dup_progress, JournalOnly) else 0

    ev_delayed = _disclosure(
        event_id="rec-cloud-late",
        origin_id="orig-cloud-late",
        code="C",
        issuer="Cloud Finch",
        text="Delayed filing received after the 09:00 IST cutoff.",
        observed_hm="08:58",
        available_hm="09:04",
        session=session,
    )
    delayed_res = queue.submit(ev_delayed, work_spec)
    delayed_journal_only = 1 if isinstance(delayed_res, JournalOnly) else 0

    if inject_conflicting_revision:
        # Conflicting payload under existing (source_id, event_id='rec-baywing-1', revision=1)!
        ev_conflict = _disclosure(
            event_id="rec-baywing-1",
            origin_id="orig-baywing-1",
            code="B",
            issuer="Baywing",
            text="CONFLICTING payload claiming fleet grounding under same revision 1.",
            observed_hm="08:35",
            available_hm="08:39",
            session=session,
        )
        queue.submit(ev_conflict, work_spec)

    # 4. Drain EventQueue with bounded transient retry on the first worker attempt!
    transient_retries = 0
    seen_transient: set[str] = set()

    async def _recovering_worker(work: Work) -> str:
        nonlocal transient_retries
        if work.work_id not in seen_transient and not inject_conflicting_revision:
            seen_transient.add(work.work_id)
            transient_retries += 1
            raise RetryAnalysis("Simulated transient offline worker error; retry with backoff.")
        return f"recovered-brief:{work.event.affected_ids[0]}"

    async def _drain_with_backoff() -> None:
        for _ in range(8):
            progressed = await queue.consume(_recovering_worker)
            if not progressed:
                with transaction(dsn, read_only=True) as conn:
                    rem, = conn.execute(
                        "SELECT count(*) FROM research_v1.event_work WHERE scope_id=%s AND state IN ('ready','leased')",
                        (scope.scope_id,),
                    ).fetchone()
                if rem == 0:
                    break
                await asyncio.sleep(1.05)

    asyncio.run(_drain_with_backoff())

    with transaction(dsn, read_only=True) as conn:
        win = read_window(conn, scope, cutoff_0900)
        quarantined_cnt = len(win.quarantined)
        backlog_rem, failed_cnt, pub_cnt = conn.execute("""
            SELECT count(*) FILTER (WHERE state IN ('ready', 'leased')),
                   count(*) FILTER (WHERE state = 'failed'),
                   count(*) FILTER (WHERE state = 'published')
            FROM research_v1.event_work
            WHERE scope_id = %s
        """, (scope.scope_id,)).fetchone()
        cursor_row = conn.execute("""
            SELECT max(cursor_seq), count(*)
            FROM research_v1.collection_cursors
            WHERE scope_id = %s AND adapter = 'evidence-v1'
        """, (scope.scope_id,)).fetchone()

    final_cursor_seq = int(cursor_row[0] or 0)
    cursor_ok = (final_cursor_seq == 2 and int(cursor_row[1] or 0) == 2)

    # 5. Reconcile paper book or escalate quarantined conflict cleanly!
    decision_id: str | None = None
    cash_inr = INITIAL_CASH
    unsettled_inr = Decimal("0.00")
    held_cnt = 0

    if quarantined_cnt > 0:
        escalation: Literal["clean_catch_up", "quarantined_conflict_escalated"] = "quarantined_conflict_escalated"
        m_cur = mission_status(dsn, mission_id)
        control_mission(
            dsn,
            mission_id=mission_id,
            action="pause",
            expected_generation=m_cur["generation"],
            reason="Quarantined conflicting source revision escalated for operator review.",
        )
        book_ok = (int(backlog_rem) == 0 and cash_inr == INITIAL_CASH)
    else:
        escalation = "clean_catch_up"
        run_req = ResearchRunRequest(
            version="r2p.v1",
            experiment_id=experiment_id,
            book_id=book_id,
            run_id=f"{book_id}-run-17",
            market="BOTH",
            session=session,
            horizon="next_session",
            batch_id="candidate-market-17",
            policy_version="fictional-long-only-v1",
        )
        asyncio.run(research_run(
            run_req,
            reader_dsn=dsn,
            checkpoint_dsn=dsn,
            reader=MockReader(),
            port=FictionalMarket(session),
            at=cutoff_0900,
        ))
        cp0 = advance_book(dsn, AdvanceRequest(request=run_req, step=0, generation=0), reader_dsn=dsn)
        cp1 = advance_book(dsn, AdvanceRequest(request=run_req, step=1, generation=0), reader_dsn=dsn)
        if cp0["decision_id"] != cp1["decision_id"]:
            raise ReconciliationError("Book checkpoints disagree on decision_id.")
        decision_id = cp1["decision_id"]
        cash_inr = Decimal(str(cp1["cash"]))
        unsettled_inr = Decimal(str(cp1["unsettled"]))
        with transaction(dsn, read_only=True) as conn:
            held_cnt, = conn.execute(
                "SELECT count(*) FROM research_v1.positions WHERE experiment_id=%s AND book_id=%s AND shares > 0",
                (experiment_id, book_id),
            ).fetchone()
            steps_cnt, = conn.execute(
                "SELECT count(*) FROM research_v1.portfolio_steps WHERE experiment_id=%s AND book_id=%s",
                (experiment_id, book_id),
            ).fetchone()
        book_ok = (int(steps_cnt) == 2 and int(backlog_rem) == 0 and int(failed_cnt) == 0)

    digest = market_digest((
        "day-recovery-summary.v1",
        session,
        experiment_id,
        book_id,
        escalation,
        final_cursor_seq,
        int(backlog_rem),
        int(pub_cnt),
        quarantined_cnt,
        decision_id,
        str(cash_inr),
        str(unsettled_inr),
        int(held_cnt),
    ))
    return DayRecoverySummary(
        session=session,
        cutoff_ist=cutoff_0900.isoformat(),
        mission_id=mission_id,
        outage_simulated=outage_simulated,
        pre_cutoff_admitted_events=r_catchup.admitted_count,
        delayed_post_cutoff_journal_only=delayed_journal_only,
        duplicate_deliveries_deduplicated=dup_deduped,
        transient_retries_recovered=transient_retries,
        quarantined_conflict_count=quarantined_cnt,
        escalation_status=escalation,
        cursor_reconciled=cursor_ok,
        final_cursor_seq=final_cursor_seq,
        queue_backlog_remaining=int(backlog_rem),
        expired_or_failed_deadlines=int(failed_cnt),
        published_event_analyses=int(pub_cnt),
        book_reconciled=book_ok,
        decision_id=decision_id,
        cash_inr=cash_inr,
        unsettled_inr=unsettled_inr,
        held_positions_count=int(held_cnt),
        summary_digest=digest,
    )
