"""Read existing fictional recall records from the running containers, never submit a scan."""

import argparse
from dataclasses import asdict
from hashlib import sha256
import json
import math
import sys

import httpx

from agentic_trading_lab.db_config import connection_dsn, read_secret
from agentic_trading_lab.fictional_market import (
    PORTFOLIOS, SESSIONS, market_day, opening_observations, review_times, verify_receipt,
)
from agentic_trading_lab.market import Decision, Fact, Ranking, market_json, review_decision
from agentic_trading_lab.research_memory import ResearchMemory, settled_cases


def check(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def verified_review(saved: dict, stage: str) -> Decision:
    decision = verify_receipt({"decision": saved["decision"]})
    day = market_day(decision.cutoff.date().isoformat())
    review = review_decision(decision, opening_observations(), review_times(day)[stage])
    check(market_json(saved["review"]) == market_json(asdict(review)), "Stored review differs from fixture")
    return decision


def check_tracking() -> None:
    from mlflow.tracking import MlflowClient

    dsn = connection_dsn("RESEARCH_DB")
    if not dsn:
        raise RuntimeError("Research database not configured")
    memory = ResearchMemory(dsn, recall=True)
    memory.check()
    client = MlflowClient(tracking_uri="http://mlflow:5000")
    history = memory.history()
    reviews = 0
    runs = set()
    for row in history:
        for stage in row["checkpoints"]:
            saved = memory.reopen(row["decision_id"], stage)
            if not saved:
                raise ValueError("A saved checkpoint is missing")
            decision = verified_review(saved, stage)
            review = saved["review"]
            reviews += 1
            if not review["scored"]:
                check("mlflow_run_id" not in saved, "Unscored review linked to an experiment")
                continue
            run = client.get_run(saved["mlflow_run_id"])
            check(run.info.status == "FINISHED", "Incomplete MLflow run")
            check(run.data.tags["decision_id"] == decision.decision_id, "Wrong MLflow decision")
            check(run.data.params["snapshot"] == decision.snapshot_hash, "Wrong MLflow snapshot")
            digest = sha256(market_json(review).encode()).hexdigest()
            check(run.data.tags["review_id"] == digest, "Wrong MLflow review")
            for key in ("scored", "baseline_brier", "recent_brier", "observed_rise_rate"):
                check(math.isclose(run.data.metrics[key], float(review[key])), f"Metric mismatch: {key}")
            closed = review["closed_window"]
            if closed:
                check(math.isclose(run.data.metrics["paper_net_inr"], float(closed["net_inr"])),
                      "Paper net mismatch")
            else:
                check("paper_net_inr" not in run.data.metrics, "Open position reported as closed")
            check(run.info.run_id not in runs, "Experiment reused across distinct checkpoints")
            runs.add(run.info.run_id)
    check(bool(runs), "No scored reviews to verify. Review a fictional scan through Next open first.")
    print(f"PostgreSQL: {len(history)} decisions, {reviews} verified reviews; MLflow: {len(runs)} linked runs")


def fact_line(fact: Fact) -> str:
    return (f"- **{fact.document} v{fact.revision}** ({fact.kind}, {fact.source}, "
            f"available {fact.available_at.isoformat()}): {fact.text}")


def render_note(decision: Decision, portfolio: str, cases: list[dict]) -> str:
    lines = [
        "---", "tags: [trading-lab, fictional, research]", f'cutoff: "{decision.cutoff.isoformat()}"',
        f'decision_id: "{decision.decision_id}"', "---", "",
        f"# Fictional research | {decision.cutoff.date()} | {decision.market} | {portfolio}", "",
        "Educational simulation only. Read-only export, not a signal or a new source for the scanner.", "",
        f"**{decision.action}** {decision.selected or ''} | Model: `{decision.model}`",
        f"Snapshot: `{decision.snapshot_hash}`", "", "## Evidence before the cutoff", "",
        *[fact_line(fact) for fact in decision.context],
    ]
    for item in (*decision.ranked, *decision.excluded):
        candidate = item.candidate
        lines.extend(["", f"### {candidate.security.issuer} ({candidate.security.code})", ""])
        if isinstance(item, Ranking):
            lines.append(f"{item.action} | {candidate.chosen_venue} | "
                         f"Expected net INR {item.forecast.expected_net_inr} | "
                         f"Prior rises {item.forecast.rises}/{item.forecast.samples}")
        else:
            lines.append("Excluded")
        if item.reasons:
            lines.append("Reasons: " + "; ".join(item.reasons))
        lines.extend(fact_line(f) for f in candidate.evidence)
    lines.extend(["", "## Earlier observations frozen at scan time", ""])
    if not cases:
        lines.append("No prior cases saved at this cutoff.")
    for case in cases:
        lines.extend([
            f"- **{case['issuer']} ({case['venue']}) — {case['comparison']}**: "
            f"{case['entry_open']} → {case['following_open']} INR. Prior action: {case['action']}.",
            f"  Known {case['known_at']}. Source: `{case['source_id']}` / next / {case['code']}.",
            f"  Evidence: {', '.join(case['citations'])}.",
        ])
    return "\n".join(lines) + "\n"


def export_note(session: str, market: str, portfolio: str) -> None:
    with httpx.Client(base_url="http://node-red:1880", timeout=15, trust_env=False,
                      headers={"Authorization": f"Bearer {read_secret('MARKET_TOKEN')}"}) as client:
        def read(**payload: str) -> dict:
            response = client.post("/market", json=payload).raise_for_status()
            check(bool(response.headers.get("x-market-flow")), "Missing Node-RED flow marker")
            return response.json()

        rows = [row for row in read(stage="history")["history"]
                if (row["cutoff"][:10], row["market"], row["portfolio"]) == (session, market, portfolio)]
        check(len(rows) == 1, "Expected exactly one matching saved scan. Check the session and portfolio.")
        decision_id = rows[0]["decision_id"]
        saved = read(stage="reopen", decision_id=decision_id, checkpoint="scan")
        decision = verify_receipt({"decision": saved["decision"]})
        check(decision.decision_id == decision_id and decision.market == market
              and decision.cutoff.date().isoformat() == session and decision.policy == PORTFOLIOS[portfolio]
              and "review" not in saved, "Wrong decision or unexpected future observations")
        cases = saved["recall"]
        expected = []
        for source_id in dict.fromkeys(case["source_id"] for case in cases):
            source = read(stage="reopen", decision_id=source_id, checkpoint="next")
            prior = verified_review(source, "next")
            check(prior.decision_id == source_id, "Wrong prior decision")
            expected.extend(settled_cases(decision, source["decision"], source["review"]))
        check(market_json(cases) == market_json(expected), "Unverified prior cases; refusing export")
        sys.stdout.write(render_note(decision, portfolio, expected))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["tracking", "export"])
    parser.add_argument("--session", choices=SESSIONS, default=SESSIONS[-1])
    parser.add_argument("--market", choices=["BOTH", "NSE", "BSE"], default="BOTH")
    parser.add_argument("--portfolio", choices=PORTFOLIOS, default="standard")
    args = parser.parse_args()
    if args.operation == "tracking":
        check_tracking()
    else:
        export_note(args.session, args.market, args.portfolio)
