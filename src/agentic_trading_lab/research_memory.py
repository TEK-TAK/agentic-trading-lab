"""Append-only fictional research receipts. Not a portfolio or a paper ledger."""

from collections.abc import Sequence
from dataclasses import asdict, replace
from datetime import datetime
from decimal import Decimal
import json

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import TypeAdapter

from .fictional_market import verify_receipt
from .market import (
    Decision, MarketDay, MarketScreen, Review, finalize_market, market_digest, market_json, screen_market,
)
from .readiness import readiness_blocks
from .research_contracts import FrozenRun
from .research_pool import Database, transaction
from .retrieval import SYNTHETIC_VECTOR_VERSION, _research_passages, session_cutoff_ist
from .simulator import IdempotencyConflictError


def settled_cases(current: MarketScreen | Decision, receipt: dict, review: dict) -> list[dict]:
    """Compare one-open forecasts only. Skipped names are observations, not trades."""
    known_at = datetime.fromisoformat(review["as_of"])
    if known_at >= current.cutoff or review["decision_id"] != receipt["decision_id"]:
        return []
    if receipt["model"] != current.model or receipt["market"] != current.market:
        return []
    prior = verify_receipt({"decision": receipt})
    return _settled_cases(current, prior, review)


def _settled_cases(current: MarketScreen | Decision, prior: Decision, review: dict) -> list[dict]:
    known_at = datetime.fromisoformat(review["as_of"])
    if (prior.policy != current.policy or prior.cutoff >= known_at
            or known_at >= current.cutoff or review["decision_id"] != prior.decision_id
            or known_at != session_cutoff_ist(prior.next_session.isoformat(), "09:16")):
        return []
    eligible = {(r.candidate.security, r.candidate.chosen_venue) for r in current.ranked}
    outcomes = {item["code"]: item for item in review["outcomes"]}
    cases = []
    for ranking in prior.ranked:
        candidate = ranking.candidate
        stock = candidate.security
        if (stock, candidate.chosen_venue) not in eligible:
            continue
        item = outcomes.get(stock.code)
        if not item or item["status"] != "SCORED" or not isinstance(item["rose"], bool):
            continue
        if stock.code == prior.selected and review["closed_window"] is None:
            continue
        probability = ranking.forecast.probability
        direction = "Even odds"
        if probability != Decimal("0.5"):
            direction = "Consistent" if (probability > Decimal("0.5")) == item["rose"] else "Counterexample"
        cases.append({
            "code": stock.code, "issuer": stock.issuer, "venue": candidate.chosen_venue,
            "source_id": prior.decision_id, "cutoff": prior.cutoff.isoformat(), "known_at": known_at.isoformat(),
            "probability": str(probability), "action": ranking.action, "rose": item["rose"],
            "entry_open": item["entry_open"], "following_open": item["following_open"],
            "comparison": direction,
            "citations": [f"{f.document} v{f.revision}" for f in candidate.evidence],
        })
    return cases


_DECISION = TypeAdapter(Decision)


def _verified_decision(run: FrozenRun, receipt: dict) -> Decision:
    """Replay only saved inputs, including V2; never substitute today's fixture."""
    prior = _DECISION.validate_json(market_json(receipt), strict=True)
    candidates = [row.candidate for row in (*prior.ranked, *prior.excluded)]
    facts = [*prior.context, *(fact for c in candidates for fact in c.evidence)]
    # The scanner folds duplicate exchange publications into the canonical fact.
    copies = [
        replace(fact, source=source, published_at=when, other_publications=())
        for fact in facts for source, when in fact.other_publications
    ]
    day = MarketDay(
        session=run.request.cutoff.date(), previous_session=prior.previous_session, next_session=prior.next_session,
        listings=tuple(v for c in candidates for v in c.venues),
        facts=tuple(replace(f, other_publications=()) for f in facts) + tuple(copies),
        history=tuple(m for c in candidates for m in c.history)
        + tuple(m for series in prior.benchmarks.values() for m in series),
    )
    screen = screen_market(day, prior.market, prior.policy, batch_digest=run.manifest.batch_digest,
                           entry_blocks=readiness_blocks(run.manifest.readiness, day.listings))
    if (FrozenRun.from_screen(run.request, run.manifest, screen, run.graph_version) != run
            or market_json(asdict(finalize_market(screen))) != market_json(receipt)):
        raise IdempotencyConflictError("Stored decision differs from its frozen screen.")
    return prior


def _case_rows(conn: psycopg.Connection, run: FrozenRun) -> list[tuple]:
    request = run.request
    # Sessions have distinct batch IDs. Bind each receipt to its own frozen batch,
    # within the same book, source, forecast horizon and decision context.
    return conn.execute(
        """WITH scoped AS MATERIALIZED (
               SELECT d.decision_id, d.receipt, r.result, r.review_id,
                      f.frozen, f.input_hash, f.snapshot_hash, a.request, a.request_hash
               FROM research_v1.decisions d
               JOIN research_v1.reviews r USING (experiment_id, book_id, decision_id)
               JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
               JOIN research_v1.runs a USING (experiment_id, book_id, run_id)
               WHERE d.experiment_id = %s AND d.book_id = %s
                 AND a.request->>'session' < %s AND a.request->>'market' = %s
                 AND a.request->>'horizon' = %s AND a.policy_version = %s
                 AND f.frozen->>'graph_version' = %s AND f.frozen->>'model_version' = %s
                 AND f.frozen#>>'{manifest,source_id}' = %s
                 AND f.frozen#>>'{manifest,data_class}' = %s
           )
           SELECT receipt, result, review_id, frozen, input_hash, snapshot_hash, request, request_hash
           FROM scoped
           WHERE (result->>'as_of')::timestamptz < %s AND (result->>'scored')::int > 0
           ORDER BY (result->>'as_of')::timestamptz DESC, decision_id, review_id""",
        (request.experiment_id, request.book_id, request.session, request.market, request.horizon,
         request.policy_version, run.graph_version, run.model_version, run.manifest.source_id,
         run.manifest.data_class, request.cutoff),
    ).fetchall()


def _research_cases(rows: list[tuple], screen: MarketScreen) -> list[dict]:
    cases = []
    seen = set()
    for receipt, result, review_id, frozen, digest, snapshot_hash, saved_request, request_hash in rows:
        prior = FrozenRun.model_validate_json(market_json(frozen))
        if (prior.digest() != digest or prior.snapshot_hash != snapshot_hash
                or prior.request.digest() != request_hash or prior.request.model_dump(mode="json") != saved_request
                or market_digest(result) != review_id):
            raise IdempotencyConflictError("Stored run or review differs from its frozen identity.")
        decision = _verified_decision(prior, receipt)
        checkpoint = (decision.decision_id, datetime.fromisoformat(result["as_of"]))
        if checkpoint in seen:
            raise IdempotencyConflictError("Conflicting prior reviews at the same checkpoint.")
        seen.add(checkpoint)
        for case in _settled_cases(screen, decision, result):
            case["prior_manifest"] = prior.manifest
            cases.append(case)
    return cases


def read_research_memory(
    reader_dsn: Database, run: FrozenRun, screen: MarketScreen, *,
    query: str, vector: Sequence[float] | None = None, limit: int = 10,
    vector_version: str = SYNTHETIC_VECTOR_VERSION, allow_historical: bool = False,
    vector_model_id: str = SYNTHETIC_VECTOR_VERSION,
) -> tuple[list[dict], list[dict]]:
    """Read dated passages and comparable settled cases in one research-only snapshot."""
    if isinstance(reader_dsn, str) and not reader_dsn.strip():
        raise ValueError("An explicit research reader connection is required.")
    data_class = run.manifest.data_class
    if (FrozenRun.from_screen(run.request, run.manifest, screen, run.graph_version) != run
            or data_class not in ("fictional", "historical")
            or (data_class == "historical" and (not allow_historical or not run.manifest.authorization_id))
            or "paper" not in run.manifest.permitted_uses
            or (run.manifest.expires_at is not None and run.manifest.expires_at <= run.manifest.retrieved_at)):
        raise IdempotencyConflictError("Research screen does not match the authorized frozen run.")
    issuers = sorted({row.candidate.security.code for row in screen.ranked})
    with transaction(reader_dsn, read_only=True) as conn:
        conflict = conn.execute(
            """SELECT 1
               FROM research_v1.runs a
               LEFT JOIN research_v1.frozen_runs f USING (experiment_id, book_id, run_id)
               WHERE a.run_id = %s
                 AND (a.request_hash <> %s OR a.request <> %s
                      OR (f.run_id IS NOT NULL AND (f.input_hash <> %s OR f.frozen <> %s)))""",
            (run.request.run_id, run.request.digest(), Jsonb(run.request.model_dump(mode="json")),
             run.digest(), Jsonb(run.model_dump(mode="json"))),
        ).fetchone()
        if conflict:
            raise IdempotencyConflictError("Stored request or frozen run conflicts with this lookup.")
        passages = _research_passages(
            conn, run.request, issuers, query, vector, limit,
            data_class=data_class, vector_version=vector_version, vector_model_id=vector_model_id,
        )
        rows = _case_rows(conn, run)
    return passages, _research_cases(rows, screen)


def _prior_cases(conn: psycopg.Connection, decision: MarketScreen | Decision, portfolio: str) -> list[dict]:
    rows = conn.execute(
        """SELECT d.receipt, r.result
           FROM research.decisions d JOIN research.reviews r USING (decision_id)
           WHERE r.stage = 'next' AND (r.result->>'scored')::int > 0
             AND (r.result->>'as_of')::timestamptz < %s
             AND d.portfolio = %s AND d.receipt->>'market' = %s AND d.receipt->>'model' = %s
           ORDER BY (r.result->>'as_of')::timestamptz DESC, d.decision_id""",
        (decision.cutoff, portfolio, decision.market, decision.model),
    ).fetchall()
    return [case for receipt, review in rows for case in settled_cases(decision, receipt, review)]


class ResearchMemory:
    def __init__(self, dsn: str, *, recall: bool = False):
        self.dsn = dsn
        self.recall = recall

    def check(self, *, portfolio: bool = False) -> None:
        tables = ["research.decisions", "research.reviews"]
        if portfolio:
            tables.append("research.portfolio_steps")
        with psycopg.connect(self.dsn) as conn:
            for table in tables:
                permissions = conn.execute(
                    """SELECT has_table_privilege(%s, 'SELECT'), has_table_privilege(%s, 'INSERT'),
                              has_table_privilege(%s, 'UPDATE, DELETE, TRUNCATE')""",
                    (table, table, table),
                ).fetchone()
                if permissions != (True, True, False):
                    raise RuntimeError("Research memory requires a restricted, append-only database role.")
            if self.recall:
                conn.execute("SELECT recall FROM research.decisions LIMIT 0")

    def cases_before_selection(self, screen: MarketScreen, portfolio: str) -> list[dict]:
        """Read settled cases without creating a decision or backfilling an existing scan."""
        if not self.recall:
            raise RuntimeError("Pre-decision research requires recall storage.")
        with psycopg.connect(self.dsn) as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            existing = conn.execute(
                "SELECT portfolio, recall FROM research.decisions WHERE decision_id = %s",
                (screen.decision_id,),
            ).fetchone()
            eligible = _prior_cases(conn, screen, portfolio)
            if existing is None:
                return eligible
            name, frozen = existing
            if name != portfolio or any(case not in eligible for case in frozen):
                raise IdempotencyConflictError("Saved research no longer matches eligible prior cases.")
            return frozen

    def confirm_decision(self, decision: Decision, portfolio: str, *, insert: bool) -> list[dict] | None:
        receipt = json.loads(market_json(asdict(decision)))
        with psycopg.connect(self.dsn) as conn:
            lookup = """SELECT portfolio, receipt, to_jsonb(d)->'recall'
                        FROM research.decisions d WHERE decision_id = %s"""
            existing = conn.execute(lookup, (decision.decision_id,)).fetchone()
            if existing is None and insert:
                # Freeze even an empty lookup. A later backfill must not change a retry.
                if self.recall:
                    cases = _prior_cases(conn, decision, portfolio)
                    conn.execute(
                        """INSERT INTO research.decisions (decision_id, portfolio, receipt, recall)
                           VALUES (%s, %s, %s, %s) ON CONFLICT (decision_id) DO NOTHING""",
                        (decision.decision_id, portfolio, Jsonb(receipt), Jsonb(cases)),
                    )
                else:
                    conn.execute(
                        """INSERT INTO research.decisions (decision_id, portfolio, receipt)
                           VALUES (%s, %s, %s) ON CONFLICT (decision_id) DO NOTHING""",
                        (decision.decision_id, portfolio, Jsonb(receipt)),
                    )
                existing = conn.execute(lookup, (decision.decision_id,)).fetchone()
            if existing is None or existing[:2] != (portfolio, receipt):
                raise IdempotencyConflictError("Missing or different saved decision; cannot confirm this receipt.")
            return existing[2]

    def save_review(self, stage: str, review: Review, run_id: str | None) -> None:
        result = json.loads(market_json(asdict(review)))
        with psycopg.connect(self.dsn) as conn:
            conn.execute(
                """INSERT INTO research.reviews (decision_id, stage, result, mlflow_run_id)
                   VALUES (%s, %s, %s, %s) ON CONFLICT (decision_id, stage) DO NOTHING""",
                (review.decision_id, stage, Jsonb(result), run_id),
            )
            existing = conn.execute(
                """SELECT result, mlflow_run_id FROM research.reviews
                   WHERE decision_id = %s AND stage = %s""",
                (review.decision_id, stage),
            ).fetchone()
            if existing != (result, run_id):
                raise IdempotencyConflictError("Different review already saved at this checkpoint.")

    def history(self) -> list[dict]:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            return conn.execute(
                """SELECT d.decision_id, d.portfolio, d.saved_at,
                          d.receipt->>'cutoff' AS cutoff, d.receipt->>'market' AS market,
                          d.receipt->>'selected' AS selected,
                          ARRAY(SELECT stage FROM research.reviews r
                                WHERE r.decision_id = d.decision_id ORDER BY result->>'as_of') AS checkpoints
                   FROM research.decisions d ORDER BY d.saved_at DESC, d.decision_id"""
            ).fetchall()

    def reopen(self, decision_id: str, checkpoint: str) -> dict | None:
        with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
            row = conn.execute(
                """SELECT d.receipt AS decision, d.saved_at, d.portfolio, to_jsonb(d)->'recall' AS recall,
                          r.result AS review, r.mlflow_run_id, r.saved_at AS reviewed_at
                   FROM research.decisions d
                   LEFT JOIN research.reviews r ON d.decision_id = r.decision_id AND r.stage = %s
                   WHERE d.decision_id = %s""",
                (checkpoint, decision_id),
            ).fetchone()
        if row is None or (checkpoint != "scan" and row["review"] is None):
            return None
        return {key: value for key, value in row.items() if value is not None}
