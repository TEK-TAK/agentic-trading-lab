"""Loopback Streamlit client for the manual Node-RED market flow."""

import csv
from decimal import Decimal
import json
import os

import httpx
import streamlit as st

from agentic_trading_lab.db_config import read_secret
from agentic_trading_lab.fictional_market import PORTFOLIOS, SESSIONS
from agentic_trading_lab.market import market_json
from agentic_trading_lab.research_report import forecast_rows, render_report

MEMORY_MODE = os.getenv("MARKET_MEMORY")
RESEARCH_ONLY = MEMORY_MODE == "portfolio-research"
MEMORY_ENABLED = RESEARCH_ONLY or MEMORY_MODE in ("postgres", "recall", "portfolio")


def request_market(payload: dict[str, str | int]) -> dict:
    stage = payload.get("stage", "scan")
    if RESEARCH_ONLY and not (stage == "book" or (stage == "reopen" and payload.get("checkpoint") == "scan")):
        st.error("The research view can only read books and their original decisions.")
        st.stop()
    try:
        token = read_secret("MARKET_TOKEN")
        response = httpx.post(
            "http://node-red:1880/market", json=payload,
            headers={"Authorization": f"Bearer {token}"}, timeout=20, trust_env=False,
        )
        response.raise_for_status()
        result = response.json()
        result["flow_id"] = response.headers["x-market-flow"]
        if stage in ("book", "advance"):
            book = result["book"]
            if (book["market"] != payload["market"] or book["portfolio"] != payload["portfolio"]
                    or not isinstance(book["history"], list)):
                raise ValueError("Unexpected portfolio response")
            return result
        if stage == "history":
            if not isinstance(result.get("history"), list):
                raise ValueError("Invalid saved history")
            return result
        if MEMORY_ENABLED and stage != "reopen" and result.get("stored") is not True:
            raise ValueError("Storage not confirmed")
        if (RESEARCH_ONLY or MEMORY_MODE in ("recall", "portfolio")) and not isinstance(result.get("recall"), list):
            raise ValueError("Research context not confirmed")
        if stage == "reopen" and result["decision"]["decision_id"] != payload["decision_id"]:
            raise ValueError("Unexpected saved decision")
        checkpoint = payload.get("checkpoint", stage)
        if not result["decision"]["decision_id"] or (checkpoint != "scan") != ("review" in result):
            raise ValueError("Incomplete market response")
        if "review" in result and result["review"]["decision_id"] != result["decision"]["decision_id"]:
            raise ValueError("Review does not match decision")
        return result
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        message = {
            404: "Saved research not found. Refresh the history.",
            409: "Decision or checkpoint conflict. Reload the saved state before advancing.",
            503: "Storage or experiment tracking unavailable. Check the services and retry.",
        }.get(status, "Check the private workflow and retry.")
        st.error(f"Request failed (HTTP {status}). {message}")
    except (httpx.RequestError, OSError, RuntimeError, KeyError, ValueError, TypeError):
        st.error("No valid result from the local market workflow. Check the services and retry.")
    st.stop()


def money(value: str | Decimal) -> str:
    return f"₹{Decimal(value):,.2f}"


def show_recall(cases: list[dict]) -> None:
    st.subheader("What did earlier forecasts get right or wrong?")
    if not cases:
        st.info("No matching outcomes were known before this cutoff when the scan was saved. "
                "Try reviewing 17 Dec through Next open before scanning 21 Dec with the same settings.")
        return
    st.caption("Same stock, venue, market, portfolio and model. These are settled one-session observations, "
               "including skips. They explain the history without changing today's score or risk limits.")
    for case in cases:
        contrary = case["comparison"] == "Counterexample"
        with st.container(border=True):
            st.markdown(f"**{case['issuer']} · {case['venue']}**  "
                        f":{'orange' if contrary else 'blue'}[{case['comparison']}]")
            st.write(f"On {case['cutoff'][:10]} the estimated chance of a rise was "
                     f"{Decimal(case['probability']):.0%}. The next open "
                     f"{'rose' if case['rose'] else 'did not rise'} "
                     f"({money(case['entry_open'])} → {money(case['following_open'])}). "
                     f"Earlier decision: {case['action']}.")
            st.caption(f"Known at {case['known_at']} · Original evidence: {', '.join(case['citations'])}")
            st.caption(f"Source: Saved research → {case['source_id'][:12]} → Next open · {case['code']}")


def show_research(result: dict) -> None:
    decision = result["decision"]
    ranked = decision["ranked"]
    selected = next((r for r in ranked if r["action"] == "CONSIDER"), None)
    if selected:
        stock = selected["candidate"]
        st.success(
            f"**Consider {stock['security']['issuer']} ({decision['selected']}) on {stock['chosen_venue']}**"
            f" · Expected net +{money(selected['forecast']['expected_net_inr'])} on ₹10,000, after costs."
        )
    else:
        st.warning("**NO TRADE** · No candidate passed all limits. See the reasons below.")
    coverage = decision["coverage"]
    st.caption(
        f"{coverage['listings']} listings → {coverage['securities']} securities → "
        f"{coverage['issuers']} companies → {coverage['eligible']} eligible · "
        f"Only information available before 09:00 IST on {decision['cutoff'][:10]}."
    )
    st.table([{
        "Rank": row["rank"],
        "Company": row["candidate"]["security"]["issuer"],
        "Venue": row["candidate"]["chosen_venue"],
        "Prior rises": f"{row['forecast']['rises']} / {row['forecast']['samples']}",
        "Expected net": money(row["forecast"]["expected_net_inr"]),
        "Why": "; ".join(row["reasons"]) or "Best qualifying net",
    } for row in ranked])
    with st.expander("Evidence, alternatives and excluded companies"):
        st.caption("These notes provide context. Only settled price changes and costs determine the ranking.")
        for row in ranked + decision["excluded"]:
            candidate = row["candidate"]
            security = candidate["security"]
            st.markdown(f"**{security['issuer']} · {security['industry']}**")
            if "forecast" not in row:
                st.warning("; ".join(row["reasons"]))
            for fact in candidate["evidence"]:
                st.write(fact["text"])
                st.caption(
                    f"{fact['kind']} · {fact['source']} · {fact['document']} v{fact['revision']} · "
                    f"available {fact['available_at']}"
                )
        st.markdown("**Market context**")
        for fact in decision["context"]:
            st.write(f"{fact['text']} ({fact['document']}, {fact['available_at']})")
    st.download_button(
        "Save decision JSON", json.dumps({"decision": decision}, ensure_ascii=False),
        f"decision-{decision['decision_id'][:12]}.json", "application/json", on_click="ignore",
    )
    if "recall" in result:
        show_recall(result["recall"])


def show_review(result: dict) -> None:
    review = result["review"]
    st.caption(f"Fictional clock: {review['as_of']} · Every reveal starts from the original decision.")
    steps = review["paper_steps"]
    if steps:
        st.table([{
            "Action": s["action"], "Quantity": s["quantity"],
            "Price": money(s["price"]) if s["price"] else "—",
            "Fees": money(s["charges"]), "Shares held": s["shares"], "Cash": money(s["cash"]),
        } for s in steps])
    else:
        st.info("No simulated position. Skipped forecasts still count when both prices are known.")
    if review["closed_window"]:
        closed = review["closed_window"]
        st.write(f"**Paper net: {money(closed['net_inr'])}** · With double fees: "
                 f"{money(closed['double_cost_net_inr'])} · Drawdown at fills: {money(closed['observed_drawdown_inr'])}")
    if review["scored"]:
        st.success(f"Scored {review['scored']} forecasts · MLflow run `{result['mlflow_run_id']}`")
        st.write(f"Brier score (lower is better): **{Decimal(review['baseline_brier']):.4f}** "
                 f"for 20 observations vs **{Decimal(review['recent_brier']):.4f}** for 5.")
    else:
        st.info("Pending · Both comparable opening prices are needed. Missing prices are not losses.")
    with st.expander("Outcomes, including skipped companies"):
        st.table(review["outcomes"])


def show_history() -> None:
    st.subheader("Saved research")
    st.caption("Read-only · Open the original decision or a saved checkpoint. No new scan or experiment runs.")
    st.button("Refresh history")
    history = request_market({"stage": "history"})["history"]
    if not history:
        st.info("No decisions saved yet. Run a scan to start your research history.")
        return
    choices = {
        row["decision_id"]: (
            f"{row['cutoff'][:10]} · {row['market']} · {row['portfolio']} · "
            f"{row['selected'] or 'NO TRADE'} · {row['decision_id'][:12]}"
        ) for row in history
    }
    selected = st.selectbox("Saved decision", list(choices), format_func=choices.__getitem__)
    row = next(item for item in history if item["decision_id"] == selected)
    labels = {"scan": "Decision only", "first": "First open", "hold": "Next session", "next": "Next open"}
    checkpoint = st.radio("Saved checkpoint", ["scan", *row["checkpoints"]],
                          format_func=labels.__getitem__, horizontal=True, key=f"stage-{selected}")
    saved = request_market({"stage": "reopen", "decision_id": selected, "checkpoint": checkpoint})
    st.caption(f"Saved at {saved['saved_at']} · Decision {selected}")
    show_research(saved)
    if "review" in saved:
        st.caption(f"Review saved at {saved['reviewed_at']}")
        show_review(saved)


def show_findings(report: dict) -> None:
    st.markdown("**Cited findings · three simulated roles**")
    sources = {s["ref"]: s for s in report["sources"]}
    findings = report["findings"]
    tabs = st.tabs([f["role"].title() for f in findings])
    for tab, finding in zip(tabs, findings, strict=True):
        with tab:
            for ref in finding["citations"]:
                source = sources[ref]
                st.text(source["text"])
                st.caption(f"{ref} · {source['issuer']} · {source['known_at']}")


def show_plan_research(book: dict) -> None:
    plans = {row["as_of"]: row for row in reversed(book["history"])
             if row["step"] % 2 == 0 and (row["decision_id"] or row.get("pre_decision"))}
    if not plans:
        st.session_state.pop("plan_report", None)
        st.info("This book has no saved 09:00 plan yet. Research is available after a planning step.")
        return

    st.subheader("Research a saved plan")
    select, run = st.columns([2, 1], vertical_alignment="bottom")
    cutoff = select.selectbox(
        "Decision cutoff (IST)", list(plans),
        format_func=lambda key: f"{key[:10]} · 09:00 · {(plans[key]['decision_id'] or 'blocked')[:12]}",
        key=f"plan-{book['market']}-{book['portfolio']}",
    )
    plan = plans[cutoff]
    selected = plan["decision_id"]
    st.caption(f"Book plan: {plan['status']} · Cash at cutoff: {money(plan['cash'])}. "
               "This read-only comparison uses simulated readers and does not change the book.")
    report = st.session_state.get("plan_report")
    if report and report["decision"]["decision_id"] != selected:
        st.session_state.pop("plan_report")
        report = None
    audit = plan.get("pre_decision")
    if audit:
        st.caption("Original pre-decision research · three simulated roles · " + " → ".join(audit["stages"]))
        if audit["status"] == "BLOCKED":
            st.warning(f"Research incomplete: {audit['reason']} No new entry. Existing positions may still exit.")
            return
        with st.expander("Research used before selection", expanded=True):
            st.caption(f"{audit['prior_count']} earlier cases · {audit['version']} · "
                       "Disagreement is a warning, not a buy or sell instruction.")
            show_findings(audit)
        st.caption("A new offline comparison is retrospective only. It cannot change the original findings or plan.")
    else:
        st.caption("No original pre-decision research was saved. A new three-role report is retrospective only.")
    if run.button("Run offline research", type="primary" if RESEARCH_ONLY else "secondary", width="stretch"):
        st.session_state.pop("plan_report", None)
        saved = request_market({"stage": "reopen", "decision_id": selected, "checkpoint": "scan"})
        with st.spinner("Checking the receipt and comparing forecasts…"):
            from agentic_trading_lab.offline_research import research_saved_plan

            try:
                report = research_saved_plan(plan, saved, market=book["market"], portfolio=book["portfolio"])
            except (ValueError, OSError, csv.Error):
                st.error("Research failed. Check the saved receipt, bundled evidence and simulated reader. "
                         "No new report was produced.")
                return
        st.session_state.plan_report = report
    if not report:
        return

    st.markdown(f"**Retrospective only · Scanner comparison · {plan['as_of'][:10]} at 09:00 IST**")
    st.caption("The rule column is the scanner's shortlist, not a fill. The book plan above also checks "
               "existing holdings and settled cash. Logistic estimates are experimental.")
    st.table(forecast_rows(report), hide_index=True)
    comparison = report["comparison"]
    scores = comparison["brier"]
    if scores is None:
        st.info("No comparable earlier outcomes were available before this cutoff.")
    else:
        st.markdown("**Earlier forecasts · Brier score (lower is better)**")
        labels = [("20-day rise rate", "frequency_20"), ("5-day rise rate", "frequency_5"),
                  ("Logistic regression", "logistic")]
        for column, (label, key) in zip(st.columns(3), labels, strict=True):
            column.metric(label, f"{scores[key]:.4f}", border=True)
    st.caption(f"{comparison['scored']} scored · {comparison['unscored']} unscored · "
               "Fictional sample only. No model was promoted.")

    show_findings(report)

    save_html, save_json = st.columns(2)
    save_html.download_button("Download research HTML", render_report(report), f"research-{selected[:12]}.html",
                              "text/html", on_click="ignore")
    save_json.download_button("Download research JSON", market_json(report), f"research-{selected[:12]}.json",
                              "application/json", on_click="ignore")


def show_portfolio() -> None:
    st.subheader("Portfolio research · read-only" if RESEARCH_ONLY else "Continuous portfolio")
    st.caption("Legacy book · Fixed fictional sample · engineering only · Not the five-branch workflow.")
    st.caption("Each exchange and starting scenario has its own saved book. "
               "09:00 freezes the plan. At 09:16 any old position must sell in full before a different purchase. "
               "Sale proceeds become available next session.")
    exchange, account = st.columns(2)
    market = exchange.selectbox("Exchange", ["BOTH", "NSE", "BSE"], key="book-market")
    portfolio = account.selectbox("Starting scenario", list(PORTFOLIOS), key="book-portfolio")
    selection = {"market": market, "portfolio": portfolio}
    book = request_market({**selection, "stage": "book"})["book"]
    history = book["history"]
    if RESEARCH_ONLY:
        st.caption("This view shares the portfolio on port 8504. Use that dashboard to advance a session.")
    elif book["next_at"]:
        label = book["next_at"][:16].replace("T", " ")
        if st.button(f"Advance to {label} IST", type="primary", key=f"{market}-{portfolio}-{len(history)}"):
            request_market({**selection, "stage": "advance", "step": len(history)})
            st.rerun()
    else:
        st.info("End of the fictional calendar. Unresolved shares stay in this book.")
    if not history:
        st.session_state.pop("plan_report", None)
        st.info(f"Starting cash: {money(book['starting_cash'])}. No positions yet.")
        return
    last = history[-1]
    settled = Decimal(last["cash"]) - Decimal(last["unsettled"])
    cash, available, held, fees = st.columns(4)
    cash.metric("Total cash", money(last["cash"]))
    available.metric("Available cash", money(settled))
    held.metric("Shares held", f"{last['shares']} {last['code'] or ''}")
    fees.metric("Fees paid", money(last["fees"]))
    st.caption(f"Through {last['as_of'][:16].replace('T', ' ')} IST · Starting cash {money(book['starting_cash'])}")
    if last["shares"] and last["step"] % 2:
        st.warning(last["status"])
    else:
        st.info(last["status"])
    show_plan_research(book)
    st.subheader("Book history")
    st.table([{
        "Session (IST)": row["as_of"][:16].replace("T", " "),
        "Action": row["status"], "Cash": money(row["cash"]),
        "Unsettled": money(row["unsettled"]),
        "Holding": f"{row['shares']} {row['code']} · {row['venue']}" if row["shares"] else "Flat",
        "Equity": money(row["equity"]) if row["equity"] is not None else "Not marked",
    } for row in history])
    st.caption("Equity includes held shares only when a comparable opening price is available. "
               "Missing prices are not zero. A skipped or blocked order pays no fee.")
    with st.expander("Execution detail and linked research"):
        for row in history:
            if row["decision_id"] and row["step"] % 2 == 0:
                st.write(f"{row['as_of'][:10]} · Saved research `{row['decision_id'][:12]}`")
            for event in row["fills"]:
                fill = event["step"]
                price = money(fill["price"]) if fill["price"] else "no fill"
                st.write(f"{event['code']} · {fill['action']} · {fill['quantity']} at {price} · "
                         f"fees {money(fill['charges'])} · cash {money(fill['cash'])}")
            if row.get("prior_forecast_run_id"):
                st.caption(f"Prior forecast comparison · MLflow `{row['prior_forecast_run_id']}`")
        st.caption("Saved research and MLflow compare independent forecasts. Only this book carries balances.")
    st.download_button("Save portfolio JSON", json.dumps(book, indent=2), f"book-{market}-{portfolio}.json",
                       "application/json", on_click="ignore")


st.set_page_config(page_title="Market lab", layout="wide")
st.title("Market lab")
if os.getenv("MARKET_DATA_MODE") != "fixture-test":
    st.error("No authorized market source connected. Research and paper execution are unavailable.")
    st.stop()
if MEMORY_MODE in ("supervised", "supervised-viewer"):
    from agentic_trading_lab.supervised_ui import show_supervised

    show_supervised(viewer=MEMORY_MODE == "supervised-viewer")
    st.stop()
st.caption("FICTIONAL DATA ONLY · Manual research · Virtual rupees · No live data, broker or AI provider")
if RESEARCH_ONLY:
    show_portfolio()
    st.stop()
if MEMORY_ENABLED:
    modes = ["New scan", "Saved research"]
    if MEMORY_MODE == "portfolio":
        modes.insert(0, "Continuous portfolio")
    mode = st.radio("Workspace", modes, horizontal=True)
    if mode == "Continuous portfolio":
        show_portfolio()
        st.stop()
    if mode == "Saved research":
        show_history()
        st.stop()
    st.caption("PostgreSQL memory is on. Scans and reviews are saved automatically.")
    if MEMORY_MODE in ("recall", "portfolio"):
        st.caption("Research recall is on. The first scan freezes earlier outcomes available before 09:00 IST.")
st.subheader("1 · Compare companies")
day, exchange, account, run = st.columns(4, vertical_alignment="bottom")
session = day.selectbox("Session (IST)", SESSIONS)
market = exchange.selectbox("Exchange", ["BOTH", "NSE", "BSE"], format_func=lambda m: "NSE + BSE" if m == "BOTH" else m)
portfolio = account.selectbox("Portfolio", list(PORTFOLIOS), format_func=lambda p: p.replace("-", " ").title())
scenario = {"session": session, "market": market, "portfolio": portfolio}
if scenario != st.session_state.get("scenario"):
    st.session_state.pop("result", None)
    st.session_state.scenario = scenario
if run.button("Run scan", type="primary", width="stretch"):
    st.session_state.pop("result", None)
    st.session_state.result = request_market(scenario)
if "result" not in st.session_state:
    st.info("Choose a session and run a scan. The research service picks the shortlist before any later price is revealed.")
    st.caption("Streamlit → Node-RED → FastAPI → LangGraph · Scored reviews go to MLflow.")
    st.stop()

decision = st.session_state.result["decision"]
show_research(st.session_state.result)
st.subheader("2 · Reveal the outcome")
st.caption("These are fictional times, not scheduled jobs. Choose any checkpoint to replay it.")
for column, (stage, label) in zip(st.columns(3), [
    ("first", "First open · 09:16"), ("hold", "Next session · 09:00"), ("next", "Next open · 09:16"),
], strict=True):
    if column.button(label, width="stretch"):
        updated = request_market({**scenario, "stage": stage, "decision_id": decision["decision_id"]})
        if updated["decision"] != decision or updated["review"]["decision_id"] != decision["decision_id"]:
            st.error("Receipt mismatch. Discarding this review; run a new scan.")
            st.stop()
        st.session_state.result = updated
result = st.session_state.result
if "review" in result:
    show_review(result)
else:
    location = "in PostgreSQL" if MEMORY_ENABLED else "in this tab"
    st.info(f"Decision saved {location}. Later observations have not been requested.")
st.divider()
st.caption(f"Node-RED message {result['flow_id']} → FastAPI request {result['request_id']} → "
           f"LangGraph: {' → '.join(result['stages'])}")
st.caption(f"Decision {decision['decision_id']}")
