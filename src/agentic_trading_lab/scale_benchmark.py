"""Task 9.2: 10,000-event / 5,000-security isolated PostgreSQL replay benchmark under declared caps."""

import asyncio
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from math import ceil
from time import perf_counter
from typing import Any, Literal
from unittest.mock import Mock

import httpx
import psycopg

from .connected_market import ExperimentLog, create_fixture_market_app
from .cpu_training import sample_resources
from .event_journal import MarketEvent, ReplayScope
from .event_queue import CAPACITY, EventQueue, Progress, QueueFull, Work, WorkSpec
from .evidence_records import EvidenceRevision, Filing
from .market import Fact, Listing, Move, Security, market_digest
from .market_snapshot import (
    FictionalMarket,
    ListingPeriod,
    MarketBatch,
    MarketSnapshotPort,
    Universe,
    read_snapshot,
)
from .research_contracts import Digest, ResearchRunRequest, _Record
from .research_pool import RESEARCH_WORKERS, Database, ResearchPools, transaction
from .research_worklist import WorklistConfig, build_research_worklist
from .retrieval import session_cutoff_ist
from .specialists import MockReader


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, ceil((pct / 100.0) * len(sorted_vals)) - 1))
    return round(float(sorted_vals[idx]), 3)


class ScaleReplayReport(_Record):
    version: Literal["scale-replay-benchmark.v1"] = "scale-replay-benchmark.v1"
    data_class: Literal["fictional"] = "fictional"
    verdict: Literal["engineering only"] = "engineering only"
    report_id: Digest
    single_replay_scope_id: Digest
    single_scope_verified: bool
    total_securities: int
    distinct_securities_touched: int
    accepted_events: int
    published_work_items: int
    duplicate_submissions_tested: int
    duplicate_effects_recorded: int
    lost_accepted_events: int
    failed_work_items: int
    queue_capacity_cap: int
    max_concurrent_workers_cap: int
    shortlist_cap: int
    shortlist_selected_count: int
    deferred_security_count: int
    backpressure_impact_cap_verified: bool
    backpressure_risk_slot_verified: bool
    http_backpressure_503_verified: bool
    total_wall_seconds: float
    events_per_second: float
    queue_delay_p50_ms: float
    queue_delay_p95_ms: float
    queue_delay_p99_ms: float
    queue_delay_max_ms: float
    status_poll_count: int
    status_latency_p50_ms: float
    status_latency_p95_ms: float
    status_latency_p99_ms: float
    status_latency_max_ms: float
    status_p95_under_1s_target_met: bool
    before_resources: dict[str, Any]
    peak_resources: dict[str, Any]
    after_resources: dict[str, Any]
    windows_responsiveness_status: str


def _make_fictional_disclosure_event(event_idx: int, sec_code: str, base_ts: datetime) -> MarketEvent:
    stamp = base_ts + timedelta(milliseconds=(event_idx % 900) + 1)
    return MarketEvent(
        version="market-event.v1",
        data_class="fictional",
        observed_at=stamp,
        affected_ids=(sec_code,),
        payload=EvidenceRevision(
            source_id="fixture-exchange",
            event_id=f"ev-{event_idx:05d}",
            origin_id=f"orig-{sec_code}-{event_idx:05d}",
            revision=1,
            supersedes_revision=None,
            observation_date=stamp.date(),
            published_at=stamp,
            received_at=stamp,
            available_from=stamp,
            data=Filing(
                family="filing",
                issuer=sec_code,
                text=f"Fictional filing {event_idx} for {sec_code}.",
            ),
        ),
    )


def benchmark_5000_security_worklist(num_securities: int = 5_000) -> tuple[int, int]:
    """Verify the 20-name shortlist cap and deterministic ranking across 5,000 fictional securities."""
    cur = date(2026, 12, 16)
    days20_rev = [cur]
    while len(days20_rev) < 20:
        cur -= timedelta(days=1)
        if cur.weekday() < 5:
            days20_rev.append(cur)
    days20 = list(reversed(days20_rev))
    day_known = {d: session_cutoff_ist(d.isoformat(), "09:16") for d in days20}

    decision_day = date(2026, 12, 17)
    next_day = date(2026, 12, 18)
    obs_time = session_cutoff_ist(days20[-1].isoformat(), "15:30")
    cutoff = session_cutoff_ist("2026-12-17", "09:00")

    listings: list[Listing] = []
    periods: list[ListingPeriod] = []
    facts: list[Fact] = []
    moves: list[Move] = []

    for i in range(1, num_securities + 1):
        code = f"SEC{i:04d}"
        issuer = f"FictionalIssuer{i:04d}"
        sec = Security(code, issuer, "Passenger airlines" if i % 2 == 0 else "Air cargo", 20)
        lst = Listing(sec, "NSE", 100 + (i % 40), obs_time)
        listings.append(lst)
        periods.append(ListingPeriod(lst, f"NSE{code}", "EQ", days20[0]))
        f_ts = cutoff - timedelta(hours=1) if i % 200 == 0 else obs_time - timedelta(days=3)
        facts.append(Fact(issuer, f"FIL-{code}", 1, "filing", "Quarterly disclosure.", "NSE", f_ts, f_ts, f_ts))
        delta = Decimal(str(20 + (i % 15)))
        for d in days20:
            moves.append(Move(code, d, day_known[d], delta))

    for d in days20:
        moves.append(Move("sector", d, day_known[d], Decimal("20")))
        moves.append(Move("market", d, day_known[d], Decimal("25")))

    base_port = FictionalMarket("2026-12-17")
    base_day = base_port.read("2026-12-17").day
    day = replace(
        base_day,
        session=decision_day,
        previous_session=days20[-1],
        next_session=next_day,
        listings=tuple(listings),
        facts=tuple(facts),
        history=tuple(moves),
    )
    universe = Universe(
        "dec-v1",
        (days20[-1], decision_day, next_day),
        tuple(periods),
        notices=(),
        expected_listings=num_securities,
    )
    batch = MarketBatch(day, universe, warmup_sessions=tuple(days20[:-1]))
    class _ScalePort(FictionalMarket):
        def read(self, session: str) -> MarketBatch:
            return batch

    req = ResearchRunRequest(
        version="r2p.v1",
        experiment_id="scale-5k",
        book_id="scale-book",
        run_id="scale-run-17",
        market="NSE",
        session="2026-12-17",
        horizon="next_session",
        batch_id="candidate-market-17",
        policy_version="fictional-long-only-v1",
    )
    snap = read_snapshot(req, _ScalePort("2026-12-17"), at=cutoff)
    wl = build_research_worklist(snap, config=WorklistConfig(shortlist_cap=20, audit_sample_size=3))
    return len(wl.shortlist), len(wl.deferred)


async def _fast_offline_analyze(work: Work) -> str:
    return f"ok:{work.event.affected_ids[0]}"


async def _drain_all(queue: EventQueue, work_ids: tuple[str, ...]) -> None:
    while await queue.consume(_fast_offline_analyze, work_ids=work_ids):
        pass


def run_10k_scale_replay_benchmark(
    dsn: str,
    *,
    total_events: int = 10_000,
    total_securities: int = 5_000,
    duplicate_sample: int = 500,
    windows_responsiveness_status: str = "UNOBSERVED (headless WSL2 container benchmark; no Windows GUI probe attached)",
) -> ScaleReplayReport:
    """Replay 10,000 fictional events across 5,000 securities through PostgreSQL under the 21-slot / 2-worker caps."""
    before_res = sample_resources()
    peak_res = before_res

    def _update_peak() -> None:
        nonlocal peak_res
        cur = sample_resources()
        if cur.process_rss_bytes > peak_res.process_rss_bytes:
            peak_res = cur

    # 1. Screen & shortlist 5,000 securities under the 20-name cap
    shortlist_cnt, deferred_cnt = benchmark_5000_security_worklist(total_securities)
    _update_peak()

    base_ts = session_cutoff_ist("2026-12-17", "08:00")
    cutoff = session_cutoff_ist("2026-12-17", "09:00")
    impact_spec = WorkSpec(cutoff=cutoff, kind="impact", rule_version="scale-v1")
    risk_spec = WorkSpec(cutoff=cutoff, kind="risk", rule_version="scale-v1")

    op_token = "scale-operator-secret-token"
    vw_token = "scale-viewer-secret-token"
    app = create_fixture_market_app(
        token=op_token,
        viewer_token=vw_token,
        experiments=ExperimentLog(None),
        supervised_dsn=dsn,
        reader_dsn=dsn,
        replay_dsn=dsn,
        reader=MockReader(),
    )

    single_scope = ReplayScope(
        experiment_id="scale-10k",
        book_id="paper-scale",
        replay_id="single-growing-scope-v1",
        calendar_version="dec-v1",
    )
    bp_scope = ReplayScope(
        experiment_id="scale-bench",
        book_id="cap-probe",
        replay_id="batch-cap-probe",
        calendar_version="dec-v1",
    )

    status_latencies_ms: list[float] = []
    distinct_secs: set[str] = set()
    dup_tested = 0
    impact_cap_ok = False
    risk_slot_ok = False
    http_503_ok = False
    total_wall_s = 0.0
    accepted_cnt = 0
    pub_cnt = 0
    fail_cnt = 0
    unfinished_cnt = 0
    scope_cnt = 0
    delays: list[float] = []

    async def _exercise() -> None:
        nonlocal dup_tested, impact_cap_ok, risk_slot_ok, http_503_ok
        nonlocal total_wall_s, accepted_cnt, pub_cnt, fail_cnt, unfinished_cnt, scope_cnt, delays

        async with app.router.lifespan_context(app):
            pools: ResearchPools = app.state.research_pools
            assert pools.replay is not None
            replay_db: Database = pools.replay
            reader_db: Database = pools.reader

            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as http_client:
                # 2. Verify strict 21-slot backpressure (20 impact + 1 risk) AND HTTP 503 Retry-After response!
                bp_queue = EventQueue(replay_db, bp_scope, expected_generation=0)
                probe_work_ids: list[str] = []
                with transaction(replay_db) as conn:
                    for i in range(CAPACITY - 1):  # 20 impact events fill all non-risk slots
                        ev = _make_fictional_disclosure_event(90_000 + i, f"SEC{(i % total_securities) + 1:04d}", base_ts)
                        prog = bp_queue.submit_in(conn, ev, impact_spec)
                        assert isinstance(prog, Progress)
                        probe_work_ids.append(prog.work_id)

                try:
                    ev_over = _make_fictional_disclosure_event(90_099, "SEC0001", base_ts)
                    bp_queue.submit(ev_over, impact_spec)
                except QueueFull:
                    impact_cap_ok = True

                # HTTP POST /market/v2/replay while all 20 impact slots are full MUST return explicit 503 backpressure!
                overload_resp = await http_client.post(
                    "/market/v2/replay",
                    headers={"Authorization": f"Bearer {op_token}"},
                    json={
                        "experiment_id": "scale-bench",
                        "book_id": "cap-probe-http",
                        "replay_id": "oil-overload-http",
                        "action": "step",
                        "generation": 0,
                        "step": 0,
                    },
                )
                http_503_ok = (
                    overload_resp.status_code == 503
                    and overload_resp.headers.get("Retry-After") is not None
                )

                # Held-risk event CAN claim slot 21, and 22nd event raises QueueFull!
                ev_risk = _make_fictional_disclosure_event(90_100, "SEC0002", base_ts)
                risk_prog = bp_queue.submit(ev_risk, risk_spec)
                assert isinstance(risk_prog, Progress)
                probe_work_ids.append(risk_prog.work_id)

                try:
                    ev_22 = _make_fictional_disclosure_event(90_101, "SEC0003", base_ts)
                    bp_queue.submit(ev_22, risk_spec)
                except QueueFull:
                    risk_slot_ok = True

                await _drain_all(bp_queue, tuple(probe_work_ids))

                # 3. Ingest and drain ALL 10,000 events across 5,000 securities inside ONE growing ReplayScope
                #    while concurrently polling live GET /market/v2/status?readiness=true over HTTP!
                batch_size = CAPACITY - 1
                num_batches = total_events // batch_size
                assert num_batches * batch_size == total_events
                queue = EventQueue(replay_db, single_scope, expected_generation=0)

                stop_poller = asyncio.Event()

                async def _http_status_poller() -> None:
                    while not stop_poller.is_set():
                        s0 = perf_counter()
                        resp = await http_client.get(
                            "/market/v2/status?readiness=true",
                            headers={"Authorization": f"Bearer {vw_token}"},
                        )
                        elapsed_ms = (perf_counter() - s0) * 1000.0
                        assert resp.status_code == 200
                        status_latencies_ms.append(elapsed_ms)
                        await asyncio.sleep(0.015)

                t_start = perf_counter()
                poller_task = asyncio.create_task(_http_status_poller())
                try:
                    for b_idx in range(num_batches):
                        batch_events: list[MarketEvent] = []
                        batch_work_ids: list[str] = []

                        def _enqueue_batch(idx_b: int = b_idx) -> tuple[list[MarketEvent], list[str]]:
                            evs: list[MarketEvent] = []
                            wids: list[str] = []
                            with transaction(replay_db) as conn:
                                for j in range(batch_size):
                                    ev_num = idx_b * batch_size + j
                                    sec_code = f"SEC{(ev_num % total_securities) + 1:04d}"
                                    distinct_secs.add(sec_code)
                                    ev = _make_fictional_disclosure_event(ev_num, sec_code, base_ts)
                                    evs.append(ev)
                                    prog = queue.submit_in(conn, ev, impact_spec)
                                    assert isinstance(prog, Progress)
                                    wids.append(prog.work_id)
                            return evs, wids

                        batch_events, batch_work_ids = await asyncio.to_thread(_enqueue_batch)

                        # Deterministic inline HTTP status sample while 20 items are actively queued in single_scope
                        if b_idx % 20 == 0:
                            s0 = perf_counter()
                            resp = await http_client.get(
                                "/market/v2/status?readiness=true",
                                headers={"Authorization": f"Bearer {vw_token}"},
                            )
                            assert resp.status_code == 200
                            status_latencies_ms.append((perf_counter() - s0) * 1000.0)

                        await _drain_all(queue, tuple(batch_work_ids))

                        if dup_tested < duplicate_sample:
                            dup_ev = batch_events[0]
                            dup_res = await asyncio.to_thread(queue.submit, dup_ev, impact_spec)
                            assert isinstance(dup_res, Progress) and dup_res.state == "published"
                            dup_tested += 1

                        if b_idx % 50 == 0:
                            _update_peak()
                finally:
                    stop_poller.set()
                    await poller_task

                total_wall_s = perf_counter() - t_start
                _update_peak()

                with transaction(reader_db, read_only=True) as conn:
                    accepted_cnt, scope_cnt = conn.execute("""
                        SELECT count(*), count(DISTINCT (experiment_id, book_id, replay_id, calendar_version))
                        FROM research_v1.market_events
                        WHERE experiment_id = 'scale-10k'
                    """).fetchone()
                    pub_cnt, fail_cnt, unfinished_cnt = conn.execute("""
                        SELECT count(*) FILTER (WHERE state = 'published' AND scope_id = %s),
                               count(*) FILTER (WHERE state = 'failed' AND scope_id = %s),
                               count(*) FILTER (WHERE state IN ('ready', 'leased') AND scope_id = %s)
                        FROM research_v1.event_work
                    """, (single_scope.scope_id, single_scope.scope_id, single_scope.scope_id)).fetchone()
                    delays = [
                        float(ms)
                        for (ms,) in conn.execute("""
                            SELECT EXTRACT(EPOCH FROM (published_at - queued_at)) * 1000.0
                            FROM research_v1.event_work
                            WHERE state = 'published' AND scope_id = %s
                            ORDER BY 1 ASC
                        """, (single_scope.scope_id,)).fetchall()
                    ]

    asyncio.run(_exercise())

    status_sorted = sorted(status_latencies_ms)
    after_res = sample_resources()
    lost = max(0, int(accepted_cnt) - int(pub_cnt)) + int(unfinished_cnt)
    dup_effects = max(0, int(accepted_cnt) - total_events) + max(0, int(pub_cnt) - total_events)
    p95_status = _percentile(status_sorted, 95.0)
    single_scope_ok = (int(scope_cnt) == 1 and int(accepted_cnt) == total_events and int(pub_cnt) == total_events)

    payload_digest = market_digest((
        "scale-replay-benchmark.v1",
        single_scope.scope_id,
        total_events,
        total_securities,
        accepted_cnt,
        pub_cnt,
        dup_tested,
        dup_effects,
        lost,
        p95_status,
        http_503_ok,
    ))
    return ScaleReplayReport(
        report_id=payload_digest,
        single_replay_scope_id=single_scope.scope_id,
        single_scope_verified=single_scope_ok,
        total_securities=total_securities,
        distinct_securities_touched=len(distinct_secs),
        accepted_events=int(accepted_cnt),
        published_work_items=int(pub_cnt),
        duplicate_submissions_tested=dup_tested,
        duplicate_effects_recorded=dup_effects,
        lost_accepted_events=lost,
        failed_work_items=int(fail_cnt),
        queue_capacity_cap=CAPACITY,
        max_concurrent_workers_cap=RESEARCH_WORKERS,
        shortlist_cap=20,
        shortlist_selected_count=shortlist_cnt,
        deferred_security_count=deferred_cnt,
        backpressure_impact_cap_verified=impact_cap_ok,
        backpressure_risk_slot_verified=risk_slot_ok,
        http_backpressure_503_verified=http_503_ok,
        total_wall_seconds=round(total_wall_s, 3),
        events_per_second=round(total_events / max(total_wall_s, 1e-6), 2),
        queue_delay_p50_ms=_percentile(delays, 50.0),
        queue_delay_p95_ms=_percentile(delays, 95.0),
        queue_delay_p99_ms=_percentile(delays, 99.0),
        queue_delay_max_ms=_percentile(delays, 100.0),
        status_poll_count=len(status_sorted),
        status_latency_p50_ms=_percentile(status_sorted, 50.0),
        status_latency_p95_ms=p95_status,
        status_latency_p99_ms=_percentile(status_sorted, 99.0),
        status_latency_max_ms=_percentile(status_sorted, 100.0),
        status_p95_under_1s_target_met=(p95_status < 1000.0),
        before_resources=before_res.model_dump(mode="json"),
        peak_resources=peak_res.model_dump(mode="json"),
        after_resources=after_res.model_dump(mode="json"),
        windows_responsiveness_status=windows_responsiveness_status,
    )
