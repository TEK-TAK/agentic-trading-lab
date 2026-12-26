"""Manual operator and viewer projections of the private research-to-paper flow."""

from datetime import datetime
from decimal import Decimal, InvalidOperation
import os
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
import streamlit as st

from . import db_config
from .fictional_market import CALENDAR, SESSIONS
from .research_contracts import SCENARIOS, ResearchRunRequest


POLICIES = ("fictional-long-only-v1", "fictional-low-cash-v1", "fictional-issuer-cap-v1", "multi_position_v1")
# Display the two portfolio.CLOCK checkpoints per book day without importing the worker.
BOOK_DAYS = CALENDAR[1:]


def _relay(route: str = "status", **data) -> dict:
    url = f"http://node-red:1880/market/v2/{route}"
    token = db_config.read_secret("MARKET_TOKEN")
    headers = {"Authorization": f"Bearer {token}"}
    if route in ("status", "sources") or (route in ("replay", "missions", "leads") and "action" not in data and "mode" not in data):
        response = httpx.get(url, params=data, headers=headers, timeout=20, trust_env=False)
    else:
        response = httpx.post(url, json=data, headers=headers, timeout=20, trust_env=False)
    response.raise_for_status()
    if not response.headers.get("x-market-flow", "").strip() or (route == "start" and response.status_code != 202):
        raise ValueError("Unconfirmed relay response.")
    result = response.json()
    if not isinstance(result, dict):
        raise ValueError("Unexpected relay response.")
    return result


def _start(runs: list[dict]) -> None:
    with st.expander("New investigation", expanded=not runs), st.form("new-investigation"):
        exchange, day, policy = st.columns([1, 1, 2])
        market = exchange.selectbox("Exchange", ("BOTH", "NSE", "BSE"))
        session = day.selectbox("Session (IST)", SESSIONS)
        version = policy.selectbox("Book policy", POLICIES)
        scenario = st.selectbox("Additional evidence checks", ("None", *SCENARIOS),
                                help="Fictional scenarios use the offline reader. Check requirements in the Control Tower.")
        trial, book = st.columns(2)
        experiment_id = trial.text_input("Experiment ID", "trial", max_chars=128)
        book_id = book.text_input("Book ID", "standard", max_chars=128)
        st.caption("One run per session · 09:00 IST cutoff · Next-session horizon. Start a fresh book on "
                   "17 Dec. Keep its exchange and policy for later sessions. Use a fresh book for a different policy.")
        if not st.form_submit_button("Start run", type="primary"):
            return
        try:
            request = ResearchRunRequest(
                version="r2p.v1", run_id=f"run-{uuid4().hex}", experiment_id=experiment_id.strip(),
                book_id=book_id.strip(), market=market, session=session, policy_version=version,
                batch_id=f"candidate-market-{session[-2:]}", horizon="next_session",
                scenario=None if scenario == "None" else scenario,
            )
        except ValueError:
            st.error("Start each ID with a letter or number. Use only letters, numbers, dots, underscores, : or -.")
            return
        accepted = _relay("start", **request.model_dump())
        if accepted["run_id"] != request.run_id:
            raise ValueError("Mismatched start receipt.")
        runs.insert(0, {"run_id": request.run_id, "request": request.model_dump()})
        st.session_state["saved-run"] = request.run_id
        st.success(f"Run `{request.run_id}` accepted · {accepted['stage']}. Refresh status to follow it.")


def _inspect(runs: list[dict]) -> dict:
    choices = {row["run_id"]: row["request"] for row in runs}

    def label(key: str) -> str:
        request = choices[key]
        scenario = f" · {request['scenario']}" if request.get("scenario") else ""
        return (f"{request['session']} · {request['market']} · {request['experiment_id']} / "
                f"{request['book_id']}{scenario} · {key}")

    selected = st.selectbox("Saved run", list(choices), format_func=label, key="saved-run")
    run = _relay(run_id=selected)
    request = ResearchRunRequest.model_validate(run["request"])
    step = run["book"]["next_step"]
    data_class = run.get("data_class")
    reader_mode = run.get("reader")
    expected_eval = "historical paper" if data_class == "historical" else "engineering only"
    if (run["run_id"] != selected or request.run_id != selected or run["request"] != choices[selected]
            or (data_class == "fictional" and request.session not in SESSIONS)
            or request.policy_version not in POLICIES
            or data_class not in ("fictional", "historical")
            or reader_mode not in ("mock", "live_llm")
            or run.get("evaluation") != expected_eval
            or run["control"] not in ("running", "paused", "cancelled")
            or type(run["generation"]) is not int or run["generation"] < 0 or type(run["ready"]) is not bool
            or (step is not None and (type(step) is not int or not 0 <= step < 2 * len(BOOK_DAYS)))):
        raise ValueError("Unexpected run or control state.")
    st.markdown(f"**{run['stage'].title()}** · {run['control']} · Generation {run['generation']}")
    st.caption(
        f"Run `{selected}` · `{data_class}` · reader `{reader_mode}` · `{run['evaluation']}` · "
        f"`{request.policy_version}` · `{request.batch_id}` · Next-session horizon"
    )
    st.caption("Saved stages · " + " → ".join(run["stages"]))
    if run["error"]:
        st.error(f"Run error: {run['error']}")
    return run


def _controls(run: dict, viewer: bool) -> None:
    request, state, step = run["request"], run["control"], run["book"]["next_step"]
    if state == "cancelled":
        st.info("Cancelled. Committed fills and holdings are unchanged.")
        return
    if state == "paused":
        st.info("Paused. No book step can advance until an operator resumes this run.")
    if step is None:
        st.info("End of the fictional calendar. Any unresolved holdings remain in this book.")
        return

    day = BOOK_DAYS[step // 2]
    required = day if day in SESSIONS else SESSIONS[-1]
    time, purpose = ("09:16", "Observe opening") if step % 2 else ("09:00", "Freeze plan")
    when = f"{day} {time} IST"
    st.caption(f"Next book step · {when} · {purpose}" + (" · Exit only" if day != required else ""))
    if required != request["session"]:
        st.info(f"This step needs the {required} run for the same experiment and book.")
        if run["ready"] and state == "running":
            return
    elif not run["ready"] and state == "running":
        st.info("No completed research verdict yet. Refresh status to inspect progress.")
    if viewer:
        return

    # A refresh between display and click must not retarget a click to a newer generation or step.
    key = f"{run['run_id']}-{run['generation']}-{step}"
    command = {"request": request, "generation": run["generation"]}
    advance, toggle, cancel = st.columns([3, 1, 1])
    if required == request["session"] and state == "running" and run["ready"] and not run["error"]:
        if advance.button(f"Advance to {when}", type="primary", width="stretch", key=f"advance-{key}"):
            _relay("advance", **command, step=step)
            st.rerun()
    action = "resume" if state == "paused" else "pause"
    if toggle.button(action.title(), key=f"{action}-{key}", width="stretch"):
        _relay(action, **command)
        st.rerun()
    if cancel.button("Cancel", key=f"cancel-{key}", width="stretch"):
        _relay("cancel", **command)
        st.rerun()


def _ist(timestamp: str, *, seconds: bool = False) -> str:
    at = datetime.fromisoformat(timestamp)
    if at.tzinfo is None:
        raise ValueError("Missing observation time zone.")
    return at.astimezone(ZoneInfo("Asia/Kolkata")).strftime("%Y-%m-%d %H:%M:%S" if seconds else "%Y-%m-%d %H:%M")


def _readiness_table(checks: list[dict]) -> None:
    rows = []
    for check in checks:
        receipt = check["last_valid_receipt_at"]
        age = check["age_seconds"]
        effect = "Blocks new entries" if check["blocks_entry"] else (
            "Optional gap" if not check["required"] and check["status"] != "verified" else "No veto"
        )
        rows.append({
            "Input": check["source_id"], "Applies to": ", ".join(check["securities"]),
            "Requirement": "Required" if check["required"] else "Optional",
            "Status": check["status"].capitalize(), "Effect": effect, "Reason": check["reason"],
            "Observed (IST)": _ist(check["observed_at"], seconds=True) if check["observed_at"] else "None recorded",
            "Last valid receipt (IST)": _ist(receipt, seconds=True) if receipt else "None recorded",
            "Receipt freshness": check["freshness"].capitalize(),
            "Age / limit": f"{age}s / {check['max_age_seconds']}s" if age is not None else "Unknown",
            "Coverage": check["coverage"], "Permission": check["permission"],
            "Authentication": check["authentication"].replace("_", " "),
            "Configured": "Unknown" if check["configured"] is None else ("Yes" if check["configured"] else "No"),
            "Scope": f"{check['adapter_version']} · {check['data_class']} · {check['purpose']} · {check['destination']}",
        })
    st.table(rows, hide_index=True)


def _research(run: dict) -> None:
    st.subheader(f"1 · Discovery · {run['request']['session']} at 09:00 IST")
    research = run["research"]
    if research is None:
        st.info("No saved screen yet.")
        st.subheader("2 · Original pre-decision evidence")
        st.info("No original findings saved yet. Inspection never starts a reader.")
        return
    coverage = research["coverage"]
    st.markdown(f"**{coverage['listings']} listings** → {coverage['securities']} securities → "
                f"{coverage['issuers']} issuers → **{coverage['eligible']} eligible**")
    if "NSE" in coverage and "BSE" in coverage:
        st.caption(f"NSE: {coverage['NSE']} listings · BSE: {coverage['BSE']} listings. "
                   "A dual listing counts as one security.")
    st.caption("Fixed sample, not exchange-wide coverage · " +
               " · ".join(f"{name.title()}: {value}" for name, value in research["families"].items()))
    if research.get("readiness"):
        st.caption(f"Frozen checks · {run['request']['scenario']} · 09:00 IST. "
                   "Entry blocks do not prevent exit reviews.")
        _readiness_table(research["readiness"])
    eligible, excluded = st.columns(2)
    eligible.markdown("**Candidates · before ranking**")
    excluded.markdown("**Excluded from new entries**")
    if research["candidates"]:
        eligible.table([{"Code": row["code"], "Company": row["issuer"], "Venue": row["venue"]}
                        for row in research["candidates"]], hide_index=True)
    else:
        eligible.caption("No eligible candidates.")
    if research["exclusions"]:
        excluded.table([{"Code": row["code"], "Reason": "; ".join(row["reasons"])}
                        for row in research["exclusions"]], hide_index=True)
    else:
        excluded.caption("No exclusions.")

    st.subheader("2 · Original pre-decision evidence")
    st.caption("Saved attempts only, not a retrospective report. "
               "Unknowns are not zeros. Disagreement is a warning, not a trading instruction.")
    st.caption(f"Snapshot `{research['snapshot_hash']}`")
    if research["reason"]:
        st.warning(f"New entries blocked: {research['reason']} Existing holdings can still be reviewed for exit.")
    for warning in research["warnings"]:
        st.warning(warning)
    findings = research["findings"]
    if not findings:
        st.info("No specialist findings saved.")
    for subject in dict.fromkeys(row["subject"] for row in findings):
        rows = [row for row in findings if row["subject"] == subject]
        with st.expander(f"{subject} · Specialist attempts ({len(rows)})"):
            st.table([{
                "Branch": row["role"].replace("_", " / "), "Attempt": row["attempt"], "Status": row["status"],
                "Reader": (
                    f"{row['model_audit']['model_id']} ({row['model_audit']['prompt_version']})"
                    if row.get("model_audit") else "mock"
                ),
                "Citations": ", ".join(c["ref"] for c in row["citations"]) or "—",
                "Unknowns": "; ".join(row["unknowns"]) or "—", "Objections": "; ".join(row["objections"]) or "—",
            } for row in rows], hide_index=True)
            citations = {c["ref"]: c for row in rows for c in row["citations"]}
            if citations:
                st.table([{"Source": c["ref"], "Revision": c["revision_id"],
                           "Available from (IST)": _ist(c["available_from"])}
                          for c in citations.values()], hide_index=True)


def _money(value: str | Decimal | None) -> str:
    return "Unknown" if value is None else f"₹{Decimal(value):,.2f}"


def _book(run: dict) -> None:
    st.subheader("3 · Paper book · Plans and openings")
    st.caption("09:00 freezes a plan. At 09:16 only the simulator can fill it. "
               "Settled cash excludes unsettled proceeds. Missing marks leave equity unknown.")
    history = run["book"]["history"]
    if not history:
        st.info("No committed book steps yet. Research alone does not move cash.")
        return
    last = history[-1]
    st.caption(f"Latest checkpoint for this book · {_ist(last['as_of'])} IST")
    cash, settled, fees, equity = st.columns(4)
    cash.metric("Total cash", _money(last["cash"]))
    settled.metric("Settled cash", _money(Decimal(last["cash"]) - Decimal(last["unsettled"])))
    fees.metric("Fees paid", _money(last["fees"]))
    equity.metric("Equity", _money(last["equity"]))
    if last["positions"]:
        st.table([{"Holding": p["code"], "Venue": p["venue"], "Shares": p["shares"], "Basis": _money(p["basis_inr"])}
                  for p in last["positions"]], hide_index=True)
    else:
        st.caption("No open positions.")
    st.table([{
        "Session (IST)": _ist(row["as_of"]), "Run": "Selected" if row["run_id"] == run["run_id"] else "Other",
        "Plan or outcome": row["status"], "Cash": _money(row["cash"]), "Unsettled": _money(row["unsettled"]),
        "Held": ", ".join(f"{p['shares']} {p['code']} · {p['venue']}" for p in row["positions"]) or "Flat",
        "Fees": _money(row["fees"]), "Equity": _money(row["equity"]),
    } for row in history], hide_index=True)
    with st.expander("Simulated fills and checkpoint references"):
        fills = [{
            "Opening (IST)": _ist(row["as_of"]), "Code": fill["code"], "Venue": fill["venue"],
            "Action": fill["action"], "Quantity": fill["quantity"], "Price": _money(fill["price"]),
            "Charges": _money(fill["charges"]),
        } for row in history for fill in row["fills"]]
        if fills:
            st.table(fills, hide_index=True)
        else:
            st.caption("No executions recorded.")
        for row in history:
            st.caption(f"Step {row['step']} · Run `{row['run_id']}` · Decision `{row['decision_id'] or '—'}` "
                       f"· Export `{row['pending_export_id'] or '—'}`")


def _tracking(run: dict, viewer: bool) -> None:
    st.subheader("4 · Forecast outcomes and tracking")
    st.caption("Comparable next opens include skipped forecasts. Brier error is lower when forecasts are closer "
               "to outcomes. Scores never change book cash. Fictional results are engineering only.")
    if not run["tracking"]:
        st.info("No scored review to track. Missing or incomparable openings are not losses.")
    scored_at = {row["pending_export_id"]: _ist(row["as_of"]) for row in run["book"]["history"]
                 if row["pending_export_id"]}
    for item in run["tracking"]:
        export = item["export_id"]
        with st.container(border=True):
            scores = (f"Baseline Brier: {Decimal(item['baseline_brier']):.4f} · "
                      f"Recent Brier: {Decimal(item['recent_brier']):.4f}" if item["scored"] else "No matched scores")
            st.markdown(f"**Tracking: {item['status']}** · {item['scored']} scored · {scores}")
            if export in scored_at:
                st.caption(f"Scored at the {scored_at[export]} IST opening.")
            st.caption(f"Decision `{item['decision_id']}` · Review `{item['review_id']}` · Export `{export}`")
            if item["status"] == "confirmed" and item.get("tracking_run_id"):
                st.caption(f"Verified MLflow run `{item['tracking_run_id']}`")
            if item["status"] == "conflict":
                st.warning("Conflicting tracking record. Reconcile before retrying.")
            elif item["status"] == "pending":
                st.caption("Awaiting confirmation. Retrying this export does not repeat the book step.")
                if not viewer and st.button("Retry pending export", key=f"retry-{run['run_id']}-{export}"):
                    _relay("tracking-retry", run_id=run["run_id"], export_id=export)
                    st.rerun()
    if st.button("Prepare verified Markdown", key=f"verify-{run['run_id']}"):
        result = _relay(run_id=run["run_id"], export="true")
        st.download_button("Download Markdown", result["markdown"], result["filename"],
                           "text/markdown", on_click="ignore")


def _control_tower() -> None:
    if not st.checkbox("Show System & Socket Readiness (Control Tower)", key="show-control-tower"):
        return
    snap = _relay(readiness="true")
    rust = snap["rust_engine"]
    reader = snap["reader_socket"]
    embed = snap["embedding_socket"]
    market = snap["market_socket"]
    store = snap["storage"]

    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Reader setting", reader["model"])
    c2.metric("Rust Decimal/XBRL Engine", f"v{rust['version']}" if rust["available"] else "Python fallback")
    c3.metric("Stored embeddings", store["embeddings"])
    c4.metric("MLflow Exports", f"{store['exports_confirmed']} confirmed / {store['exports_pending']} pending")

    st.caption(f"Summary generated {_ist(snap['recorded_at'])} IST. Refresh reads saved records only. "
               "Settings and past activity do not confirm a current connection.")
    upstox = market["upstox_analytics"]
    sources = (
        ("AI reader", reader, f"{reader['route_class']} · {reader['model']} · {reader['prompt_version']}"),
        ("Embeddings", embed, f"{embed['model']} · {embed['vector_version']}"),
        ("Upstox", upstox, "Token path set" if upstox["configured"] else "No token path set"),
        ("Public macro and filings", market["public_macro_and_disclosures"], "Unknown"),
    )
    st.table([{
        "Source": name, "Configuration": setting, "Status": source["status"].capitalize(),
        "Last observation (IST)": _ist(source["observed_at"]) if source["observed_at"] else "None recorded",
        "Reason": source["reason"],
    } for name, source, setting in sources], hide_index=True)
    for scenario, checks in snap.get("scenarios", {}).items():
        st.caption(f"Current fictional checks · {scenario}. These do not verify external services "
                   "or change saved decisions.")
        _readiness_table(checks)
    st.caption(f"Past reader activity across all runs: {reader['live_packets']} packets · "
               f"avg {reader['avg_latency_ms']} ms · {reader['total_tokens']} tokens")
    versions = ", ".join(f"{m['vector_version']} ({m['dimensions']}D)" for m in embed["registered_models"])
    st.caption(f"PostgreSQL: {store['books']} books · {store['runs']} runs · {store['documents']} documents · "
               f"{store['passages']} passages · {market['authorizations_count']} authorization records. "
               f"Registered vector models: {versions or 'None'}")


def _replay() -> None:
    if not st.checkbox("Show fictional oil and currency replay"):
        return
    st.caption("17 Dec 2026 · IST · Separate from book execution. Resume does not run a step.")
    trial, book, scenario = st.columns(3)
    key = {
        "experiment_id": trial.text_input("Replay experiment", "demo", max_chars=128).strip(),
        "book_id": book.text_input("Replay book label", "paper", max_chars=128).strip(),
        "replay_id": scenario.text_input("Replay ID", "morning", max_chars=128).strip(),
    }
    saved = _relay("replay", **key)
    state, generation, step = saved["control"], saved["generation"], saved["next_step"]
    if (saved["scope"] != {**key, "calendar_version": "dec-v1"}
            or state not in ("running", "paused", "cancelled")
            or type(generation) is not int or generation < 0
            or (step is not None and (type(step) is not int or not 0 <= step <= 2))):
        raise ValueError("Unexpected replay status.")
    st.write(f"Replay: {state} · Generation {generation}")
    for row in saved["history"]:
        st.write(f"{_ist(row['cutoff'])} IST · {row['kind'].title()}")
        for update in row["updates"]:
            st.text(f"{_ist(update['available_from'])} IST · {update['report']}")
        if row["kind"] == "plan":
            st.write(f"Frozen plan: {row['action']} {row['selected'] or ''}")
        st.caption(f"Snapshot {row['snapshot_id']} · Original decision {row['decision_id']}")
    if step is None:
        st.info("Replay cancelled." if state == "cancelled" else "Replay complete. Use a new ID to start again.")
        return
    suffix = f"{key['experiment_id']}/{key['book_id']}/{key['replay_id']}/{generation}/{step}"
    advance, toggle, cancel = st.columns([3, 1, 1])
    command = {**key, "generation": generation}
    labels = ("Freeze 09:00 plan", "Inspect 09:01 update", "Inspect 11:31 correction")
    if state == "running" and advance.button(labels[step], key=f"step-replay-{suffix}"):
        _relay("replay", **command, action="step", step=step)
        st.rerun()
    action = "resume" if state == "paused" else "pause"
    if toggle.button(f"{action.title()} replay", key=f"{action}-replay-{suffix}"):
        _relay("replay", **command, action=action)
        st.rerun()
    if cancel.button("Cancel replay", key=f"cancel-replay-{suffix}"):
        _relay("replay", **command, action="cancel")
        st.rerun()


def _mission_and_leads_panel(*, viewer: bool) -> None:
    if not st.checkbox("Show Standing Mission & Operator Leads (M3)", key="show-mission-leads"):
        return
    mstate = _relay("missions")
    st.caption(
        f"Mission lifecycle: `{mstate['lifecycle_state']}` · "
        f"Mode: `{mstate.get('interaction_mode') or 'none'}` · "
        f"Configured: `{mstate['configured']}`"
    )
    leads_resp = _relay("leads")
    if leads_resp.get("leads"):
        st.table([{
            "Lead ID": item["lead_id"],
            "Origin": item["origin"],
            "Trust": item["trust_level"],
            "Verdict": item["verdict"],
            "Prompt": item["prompt"],
        } for item in leads_resp["leads"]], hide_index=True)
    if viewer:
        return
    with st.form("operator-lead-form"):
        mode_choice = st.selectbox("Query type", ("lead", "explain_only"))
        prompt_text = st.text_input("Question or unverified research lead", max_chars=500)
        as_of_text = st.text_input("Cutoff ISO timestamp", "2026-12-17T09:00:00+05:30")
        issuers_csv = st.text_input("Target issuers (comma-separated, optional)", "")
        exp_id = st.text_input("Experiment ID (for explain_only)", "trial")
        bk_id = st.text_input("Book ID (for explain_only)", "standard")
        rn_id = st.text_input("Run ID (for explain_only)", "")
        if st.form_submit_button("Submit"):
            targets = [s.strip() for s in issuers_csv.split(",") if s.strip()]
            payload: dict = {
                "mode": mode_choice,
                "origin": "operator_ui",
                "author": "operator",
                "prompt": prompt_text.strip(),
                "as_of": as_of_text.strip(),
                "target_issuers": targets,
            }
            if mode_choice == "explain_only":
                payload.update(experiment_id=exp_id.strip(), book_id=bk_id.strip(), run_id=rn_id.strip())
            out = _relay("leads", **payload)
            st.json(out)


def show_supervised(*, viewer: bool) -> None:
    title, refresh = st.columns([4, 1], vertical_alignment="bottom")
    title.subheader("Supervised research · " + ("Viewer · read-only" if viewer else "Operator"))
    refresh.button("Refresh status", width="stretch")
    st.caption("Fixed fictional sample · Five branches · Virtual rupees · engineering only · Manual updates, no timer")
    try:
        runs = _relay()["runs"]
        if not isinstance(runs, list):
            raise ValueError("Invalid run list.")
        _control_tower()
        _mission_and_leads_panel(viewer=viewer)
        if not viewer:
            if os.getenv("MARKET_REPLAY") == "oil-fx.v1":
                _replay()
            _start(runs)
        if not runs:
            st.info("No saved investigations. Refresh after the operator starts a run.")
            return
        run = _inspect(runs)
        _controls(run, viewer)
        _research(run)
        _book(run)
        _tracking(run, viewer)
    except httpx.HTTPStatusError as exc:
        status = exc.response.status_code
        message = {
            401: "The service credential is missing or expired.",
            403: "This view is not authorized for that request.",
            404: "The selected run is no longer available. Refresh status.",
            409: "The saved state or receipt does not match. Refresh and inspect it before retrying.",
            503: "The service is unavailable or busy. Refresh status before retrying.",
        }.get(status, "Check the private workflow and refresh status.")
        st.error(f"Request failed (HTTP {status}). {message}")
    except (httpx.RequestError, OSError, RuntimeError, KeyError, TypeError, ValueError, InvalidOperation):
        st.error("No valid response from the private workflow. Refresh status before retrying any action.")
