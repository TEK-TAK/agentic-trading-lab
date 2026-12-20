# Local paper worker API

The API is a local control surface for the paper-only PostgreSQL worker. It does
not call a model provider, market-data service, or broker. The HTTP process
requires PostgreSQL and refuses to fall back to SQLite.

## Authentication and listener

Initialize missing local secrets with:

```bash
python3 scripts/init-d1-secrets.py
```

The worker reads the raw bearer token from
`.secrets/worker_api_token` through `WORKER_API_TOKEN_FILE`. The file is
ignored by Git. Do not paste the token into chat or commit it. The documented
Compose profile binds the API to `127.0.0.1:8000`; containers use its private
service name on the internal network. `GET /health` is unauthenticated for
health checks. Run and status routes require:

```
Authorization: Bearer <local token>
```

## Routes

- `GET /health` returns worker health and confirms `paper_only: true` and
  `live_orders_enabled: false`.
- `POST /runs` validates and settles a deterministic paper request in
  PostgreSQL. It accepts `run_id`, optional `snapshot_hash`, and a `trade`
  object containing `book`, `session`, `instrument`, `starting_cash`,
  `quantity`, `buy_fill`, `sell_fill`, `entry_charges`,
  `exit_charges`, `cutoff_ist`, `mode`, and `experiment_version`.
- `GET /runs/{run_id}` returns the durable result and ledger events.
- `GET /vault/search?query=...` searches the current locally indexed project vault
  through the read-only retrieval role and returns source path, revision hash,
  and passage content. It requires the same bearer token. This route does not
  apply historical availability or settlement filters. Do not feed it into replay.
- `GET /metrics` exports Prometheus metrics on the same listener, reachable
  on the private service network and the published API loopback address.
  The health endpoint reports process status; it is not a ledger read test.

A new request returns HTTP 201. Repeating the same `run_id` with identical
inputs returns HTTP 200 and `idempotent_replay: true`; it does not add ledger
events. Reusing the ID with different inputs returns HTTP 409. Missing or
incorrect bearer authentication returns HTTP 401; invalid inputs return
HTTP 422; an unknown status ID returns HTTP 404.

## Manual request and status check

For **P2 only**, after starting an isolated `workflow` profile's `api`
service (not Node-RED), run this example from the matching checkout root.
Use a fresh project: the first POST returns 201 and its identical retry
returns 200. Running this same example later returns 200 on its first POST.
The separate fictional book avoids colliding with the CLI example. Never
change the ID to bypass a conflict. The example reads the token locally
without printing it.

```python
import json
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

base = "http://127.0.0.1:8000"
token = Path(".secrets/worker_api_token").read_text(encoding="utf-8").strip()
run_id = "paper-example-local-001"
payload = {
    "run_id": run_id,
    "snapshot_hash": "sha256:fictional-local-example",
    "trade": {
        "book": "paper-api-check-001",
        "session": "2026-12-17",
        "instrument": "EXAMPLE_EQ",
        "starting_cash": "100000",
        "quantity": 10,
        "buy_fill": "500",
        "sell_fill": "502",
        "entry_charges": "12",
        "exit_charges": "12",
        "cutoff_ist": "09:00",
        "mode": "exercise",
        "experiment_version": "milestone-1-fixture",
    },
}

def request(path, *, method="GET", body=None, authenticated=True):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {}
    if authenticated:
        headers["Authorization"] = f"Bearer {token}"
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = Request(base + path, data=data, headers=headers, method=method)
    try:
        with urlopen(req) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)

first_code, created = request("/runs", method="POST", body=payload)
retry_code, retried = request("/runs", method="POST", body=payload)
changed_payload = {
    **payload,
    "trade": {**payload["trade"], "buy_fill": "501"},
}
conflict_code, _ = request("/runs", method="POST", body=changed_payload)
unauthenticated_code, _ = request(
    "/runs", method="POST", body=payload, authenticated=False
)
get_code, status = request(f"/runs/{run_id}")
assert first_code == 201 and retry_code == get_code == 200
assert conflict_code == 409 and unauthenticated_code == 401
assert created["idempotent_replay"] is False
assert created["status"] == "SETTLED"
assert retried["idempotent_replay"] is True
assert status["run_id"] == run_id
assert created["events"] == retried["events"] == status["events"]
assert len(status["events"]) == 2 and status["cash_after_exit"] == "99996.00"
print(
    {
        "first": first_code,
        "retry": retry_code,
        "status": get_code,
        "changed_inputs": conflict_code,
        "unauthenticated": unauthenticated_code,
        "events": len(status["events"]),
    }
)
```

The example uses fictional values and is safe to repeat with the same run ID.
Changing inputs for the same ID conflicts, as does reusing the same economic
event under a different ID. A new decision needs a genuinely distinct book,
session, instrument or decision key. The test suite covers the API contract
against both the test-only SQLite store and PostgreSQL; the deployed API itself
uses PostgreSQL only.

## Node-RED manual flow

The workflow profile starts Node-RED in safe mode. On first start it seeds
`node_red_data` from the tracked `node-red/flows.json` read-only mount. The
editor modifies only the volume copy. Authenticate at `http://127.0.0.1:1880`
and manually deploy the flow; startup and restart do not run it. The manual
run creates a fictional request, retry resends its saved run ID and exact
payload and requires HTTP 200 with `idempotent_replay: true`, and status
fetches the durable run by its saved ID. Node-RED stores the last ID and
payload in persistent localfilesystem context. A restart returns the service
to safe mode, where manual deployment is required again.

To pause or resume workflow access, stop or start only Node-RED in the same
Compose project. Do not remove its named volume during routine shutdown; back
it up before recreation or migration. A stopped service cannot cancel a
settlement already accepted by the API.

To confirm durability across an API restart, restart only the `api` service in
the same isolated Compose project, then repeat an authenticated
`GET /runs/paper-example-local-001`. It must return HTTP 200 with the same two
events and final balance. Keep the database volume; do not test against the
working D1 project.

## Investor dashboard reads (supervised V2 only)

The dashboard has two fixed GETs. It cannot start or resume research,
advance a book, approve learning, refresh a provider or retry an export.
Each request uses the reader connection and one read-only, repeatable-read
transaction. Only frozen **fictional** investigations appear. An accepted
request that has not frozen a screen yet will not appear in the list.
Viewer citations describe the evidence type and reference rather than quoting
filings or private passages. A flat correction clears earlier directional
company outlooks. If the journal no longer matches a saved window, the API
reports a reconciliation conflict instead of displaying revised evidence
beside an older assessment.

| Browser, same origin | Private Node-RED and FastAPI path | Required query |
| --- | --- | --- |
| `/api/investor/runs` | `/market/v2/investor/runs` | `experiment_id`, `book_id` |
| `/api/investor/summary` | `/market/v2/investor/summary` | `experiment_id`, `book_id`, `run_id`, `as_of` |

The [viewer relay](../src/agentic_trading_lab/investor_relay.py) is a
separate ASGI factory (`agentic_trading_lab.investor_relay:create_viewer_relay`).
Use it only on a private loopback dashboard origin, with the same read-only
viewer mount as `insights` and access to the private Node-RED service.
It reads `/run/market/viewer/viewer_token` server-side on each request to
support rotation. Never mount the operator credential, publish the private
API or Node-RED, put a token in frontend configuration, or proxy arbitrary
paths. This is an opt-in interface, not a running dashboard or a Compose
startup change. The local viewer has read access across the lab's fictional
books; scope selection is not per-user tenancy.

For a separately provisioned viewer, mount **only the compiled Vite output**
read-only at `/opt/market/dashboard` and use the ASGI factory
`agentic_trading_lab.investor_relay:create_dashboard`. It serves the client
and both GETs on one origin. Open `/?experiment_id=baseline&book_id=standard#home`
to opt into saved book reads. Both identifiers are required. Without either
query key the app shows the bundled fictional examples, with no API calls.
The standalone Vite fixture preview has no relay. **Refresh** reloads the
chosen checkpoint only; a changed selection cancels outstanding reads and
rejects mismatched or late results. No timer or write is involved.

Example from the dashboard origin, with **no browser authorization header**:

```js
const book = {experiment_id: "baseline", book_id: "standard"};
const list = await fetch("/api/investor/runs?" + new URLSearchParams(book));
if (!list.ok) throw new Error(`Run list: ${list.status}`);
const {runs} = await list.json();
if (runs.length) {
  const {run_id, checkpoints} = runs[0];
  const selection = {...book, run_id, as_of: checkpoints.at(-1)};
  const response = await fetch("/api/investor/summary?" + new URLSearchParams(selection));
  if (!response.ok) throw new Error(`Summary: ${response.status}`);
  const summary = await response.json();
  // Render only if the current selection still matches all four fields.
}
```

For a fictional run saved through the first opening, the selector returns:

```json
{
  "experiment_id": "baseline", "book_id": "standard", "data_class": "fictional",
  "runs": [{
    "run_id": "baseline-standard-17", "cutoff": "2026-12-17T09:00:00+05:30",
    "checkpoints": ["2026-12-17T09:00:00+05:30", "2026-12-17T09:16:00+05:30"]
  }]
}
```

Use the exact listed instant. Encode `+` as `%2B` when constructing a
query manually. `as_of` is the simulated market time; `recorded_at` is the
saved research checkpoint's wall time, not a refresh time. Both are returned
in IST. The summary echoes the selection and includes:

- `market`, `currency`, `data_class`, `cutoff`, `research` (`pending`,
  `complete` or `blocked`), sample `coverage` and evidence `families`.
- `findings`: only subject, specialist role, attempt, status and citation
  count. No raw text, credentials, file paths, prompts or model responses.
- `history`: only the selected run's committed book points through `as_of`.
  At 09:00 this excludes the 09:16 opening. A research-only run can have
  empty history. Money is returned as decimal strings in virtual INR;
  `unsettled` is part of cash, not additional money. Missing marks, equity
  and unavailable drawdown remain `null`. Example opening **excerpt**:
  `{"step":1,"cash":"93991.00","fees":"9.00","equity":"99991.00"}`.
- Book totals reconcile the complete same-book prefix through the selected
  time. `settled_cash = cash - unsettled`; `net_pnl = realized_pnl +
  unrealized_pnl - fees` at actual simulated execution prices, so slippage
  is not subtracted again. Multi-position saved basis includes entry fees,
  single-position basis does not. `drawdown` is current INR below peak,
  not a percentage or maximum drawdown. A single holding's mark is recovered
  from its saved exposure and share count. `pricing` is `flat`, `pending`
  (plan with holdings), `marked` or `missing`. Never carry yesterday's mark
  into a plan. Unpriced equity, net and unrealized results and drawdown
  are null; cash, fees, realized results and share counts remain available.
- `benchmark` is only the frozen market move for `previous_session` known
  before the decision, with its notional and timestamp. No matching move
  means `null`, not a flat index or a substitution from an older day.
- `readiness` lists scenario checks at the saved cutoff, not the current
  state of a provider. `model_calls` counts recorded audit entries;
  `tokens` and total `latency_ms` are null when no audit was recorded.
- `tracking`: current saved receipt status for exports queued at the selected
  steps, e.g. `[{"step":3,"status":"pending"}]`. A step can reveal the
  prior session's review. This is not a return or an upstream status probe.
- `markets`: descriptive `regime` (`unknown` when the market benchmark is
  missing), `breadth` (`universe_size`, `eligible`, `advancing`, `declining`,
  `unchanged`, `unpriced`, `advancing_pct`), `movers` with explicit text
  directions (`up`, `down`, `flat`, `unpriced`), `price_series` through
  `as_of` (leaving unpriced openings `null`, never `0` or carried forward),
  `sectors` (`return_5_pct` and `excess_vs_market_pp`) and chronological IST
  `events` (`available_from <= as_of`, including saved shadow advisories).
- `ai_research`: open `affected_holdings` at `as_of`, `critic_disagreements`
  (blocked verdicts, counterexamples, risk objections and shadow outlook
  reversals) and per-company breakdowns separating `observed_movement`,
  `possible_causes` (hypotheses), `contrary_evidence`, `missing_inputs`,
  `what_would_change` and frozen `sources` (`available_from <= cutoff`).
- `learning`: read-only `verdict` (`"engineering only"`), `judgement`
  (`"inconclusive"` whenever `paired_count < minimum_pairs` or uncertainty is
  unavailable), `paired_count`, `minimum_pairs`, `skipped_scored_count`,
  `unresolved_count`, `mean_brier`, `gain_ci_95` (`null` until at least 2
  independent sessions settle), `calibration_bands` (`"measured"` vs
  `"insufficient"`), `misses`, `unresolved`, `lessons` (`"approved"` via
  `r2p_review` vs `"draft"`, `"quarantined_demo"` or
  `"quarantined_unverified"`) and `book_tracking` through `as_of`. The viewer
  relay rejects all POST/PUT/PATCH/DELETE methods and exposes no `/review`,
  `/drift-review`, `/replay`, `/advance` or `/policy` routes.

Unknown books return an empty list. A mismatched run/book/experiment or
unsaved time returns 404. Invalid, extra or repeated parameters return 422.
The private API requires a valid bearer (401); viewer commands are forbidden
(403). The browser relay rejects caller-supplied authorization and cross-origin
requests, allows no command routes, follows no redirects, and rejects
unconfirmed or mismatched upstream responses (502). Missing viewer credentials
return 503. Responses are not cached. No polling is required.

## Manual oil and currency replay

This is an [opt-in supervised exercise](../DEPLOYMENT.md#supervised-test-project-opt-in-not-an-upgrade),
not part of the static investor preview. It uses fictional values on 17 December
2026, the existing scanner and the [manual work queue](market-data-and-paper-trading.md#manual-event-queue-and-recovery).
It does not start research, execute the plan or create or advance a book.

In **Streamlit → Operator**, select **Show fictional oil and currency replay**.
Choose an experiment, book label and fresh replay ID. No saved run is required.
Use the same three labels to inspect the saved steps after a restart.

| Manual action | Available evidence (IST) | Saved result |
| --- | --- | --- |
| Freeze 09:00 plan | Oil index 100 at 08:45. The 09:00 arrivals are recorded but not yet eligible. | Frozen 09:00 scanner decision, using only oil revision 1 from the replay. |
| Inspect 09:01 update | At 09:00 oil moved to 105 (revision 2) and currency was 82.40 INR/USD (revision 1). | Advisory update. No change to the decision. |
| Inspect 11:31 correction | At 11:30 oil was corrected to 103 (revision 3, replaces 2), currency to 82.60 INR/USD (revision 2, replaces 1). | A separate snapshot and report linked to the same original decision ID. |

Compare the snapshots and original decision IDs. The scanner uses its existing
ranking rules; the new evidence is context, not a new trading signal. The
09:16 opening is a separate book operation, never a replay step.

The private Node-RED relay forwards **operator-only** GET and POST requests
to `/market/v2/replay`. A missing credential returns 401 and a viewer gets
403. Without the opt-in the API route is absent. GET uses exactly
`?experiment_id=demo&book_id=paper&replay_id=morning` (substitute the chosen
labels). The response contains `scope`, `control`, `generation`, `next_step`
and saved `history`. GET and refresh do not claim any work.

For POST, use the current generation and the next step from GET, for example:

```json
{"experiment_id":"demo","book_id":"paper","replay_id":"morning","generation":0,"action":"step","step":0}
```

Steps are numbered 0, 1, 2. Repeating a saved step with the current generation
returns history without rerunning it. For `pause`, `resume` or `cancel` omit
`step`. Each valid control increments the generation. Pause prevents stale
work from publishing; resume only permits another explicit step. Cancel is
terminal and retains all prior receipts. A stale command or skipped step
returns 409. Refresh before retrying; never replace an earlier receipt.

If interrupted, restart with the same isolated store. Nothing drains on
startup. If a step is unfinished, explicitly repeat it. On 503, check status
first and wait for any outstanding lease to expire. Completed queue results
are reused. If the attempt or deadline budget is exhausted, inspect the
failure and use a new replay ID for a new exercise.

## Connected fictional event research contract (opt-in V2)

When the isolated supervised API is started with `replay_dsn`, operators can
submit `POST /market/v2/event-research` (`202 Accepted`) and poll durable
progress via `GET /market/v2/event-research?experiment_id=demo&book_id=paper&run_id=oil-event-17`
(or `GET /market/v2/status?run_id=oil-event-17`). Without the replay opt-in
both routes return `404`; unauthenticated callers receive `401` and viewer
tokens receive `403`. Unlike the manual replay above, connected event research
binds one scoped fictional `ResearchRunRequest` to a server-owned journal
scenario, dispatches background specialist supervision on the bounded executor
without blocking the HTTP request, and publishes a shadow advisory without
creating or advancing a paper book (`POST /market/v2/advance` and ordinary
`POST /market/v2/start` reject connected run IDs with `409`).

```json
{
  "version": "r2p.v1",
  "request": {
    "version": "r2p.v1",
    "run_id": "oil-event-17",
    "experiment_id": "demo",
    "book_id": "paper",
    "market": "BOTH",
    "session": "2026-12-17",
    "horizon": "next_session",
    "batch_id": "candidate-market-17",
    "policy_version": "fictional-long-only-v1"
  },
  "event_scenario_id": "oil-research.v1",
  "window": 0
}
```

Registered fictional scenarios (`EVENT_SCENARIOS` on session `2026-12-17`,
both comparing against an `08:30` IST reference of `100` index points):

| `event_scenario_id` | Window `0` (`09:00` IST) | Window `1` (`09:01` IST) | Window `2` (`11:31` IST) |
| --- | --- | --- | --- |
| `oil-research.v1` | `107.5` at `08:45` (`+7.5%`, up) | `100` at `09:00` (`0%`, flat) | `95` at `11:30` (`-5%`, down) |
| `oil-decline-research.v1` | `92.5` at `08:45` (`-7.5%`, down) | `100` at `09:00` (`0%`, flat) | `105` at `11:30` (`+5%`, up) |

Ordering, digests and validation rules:

- **Strict sequential windows (`0` -> `1` -> `2`):** cutoffs map to `09:00`,
  `09:01` and `11:31` IST on `2026-12-17` (`available_from < cutoff`, so exact
  `09:00` arrivals wait for window `1`). Window `0` must be admitted first;
  advancing while the prior window is incomplete, starting at window `1` or
  `2`, or skipping `0 -> 2` raises `IdempotencyConflictError`.
- **Stable digests and isolated replay scope:** `link_digest()` stays
  identical across windows `0`, `1` and `2` of the same investigation and
  anchors a dedicated `replay_scope` isolated from manual `/market/v2/replay`
  keys. `window_digest()` (`digest()`) is distinct per window and stable
  across JSON round-trips; resending an identical window request returns
  `"retry"` rather than admitting duplicate work.
- **Conflict rejection (`IdempotencyConflictError`):** reusing `run_id` with a
  different `book_id`, `experiment_id`, `market`, `policy_version` or
  `event_scenario_id` (`oil-research.v1` vs `oil-decline-research.v1` on a
  retry or later window) is rejected.
- **Input and conclusion rejection (`ValidationError`):** unknown scenarios,
  mismatched sessions, out-of-range windows, historical or non-fixture batches
  (`batch_id`, `data_class`, `authorization_id`), and any caller-supplied
  conclusions, trading outcomes or secrets (`shock`, `change_pct`, `advisory`,
  `assessment`, `findings`, `selected`, `action`, `approved`, `fills`, `cash`,
  `prices`, `api_key`) are rejected at validation time (`422`).

Operator HTTP walkthrough (isolated test store):

```sh
# 1. Start window 0 (returns 202 immediately with durable run/window digests)
curl -sS -X POST http://127.0.0.1:8000/market/v2/event-research \
  -H "Authorization: Bearer $OPERATOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"version":"r2p.v1","request":{"version":"r2p.v1","run_id":"oil-event-17","experiment_id":"demo","book_id":"paper","market":"BOTH","session":"2026-12-17","horizon":"next_session","batch_id":"candidate-market-17","policy_version":"fictional-long-only-v1"},"event_scenario_id":"oil-research.v1","window":0}'

# 2. Poll durable connected status until ready=true and stage="published"
curl -sS "http://127.0.0.1:8000/market/v2/event-research?experiment_id=demo&book_id=paper&run_id=oil-event-17" \
  -H "Authorization: Bearer $OPERATOR_TOKEN"
```

Pause, safe restart, resume and rollback rules:

- **Unified generation fence (`pause` / `resume` / `cancel`):** `POST /market/v2/pause`,
  `POST /market/v2/resume` and `POST /market/v2/cancel` advance both
  `run_controls` and the connected `replay_controls` generation in one
  transaction (`POST /market/v2/control` updates the control state without
  dispatching a background worker), fencing queue publication,
  specialist/recheck replies and advisory publication together.
- **No automatic startup work & safe recovery:** restarting the API process
  leaves unfinished connected runs idle (`error` reported on `GET /market/v2/event-research`).
  To recover safely, send `POST /market/v2/pause` with the current generation,
  then `POST /market/v2/resume` with `generation + 1`. Resume recovers only the
  unfinished stage (for example, publishing the advisory without re-running
  completed specialists) while preserving the original `deadline` and any
  already consumed critic retry (`rechecks = 1`).
- **Terminal cancellation & rollback:** `POST /market/v2/cancel` is terminal,
  blocks any further resume, window submission or stale worker commit, and
  retains all earlier committed receipts and advisories. To roll back connected
  admission, cancel pending connected runs and start the service without
  `replay_dsn`; never delete applied migrations or append-only rows.

## Acquisition preview (M2.2)

On the supervised FastAPI service, use operator authentication with
`POST /market/v2/collections/preview` and this JSON body:

```json
{"adapter":"evidence-v1","cutoff":"2026-12-17T09:00:00+05:30"}
```

`generic-v1` and `upstox-shaped-v1` normalize fictional market records;
`evidence-v1` groups eligible reports, not syndicated copies. Only records
available strictly before the timezone-aware cutoff count. Repeat with
the same inputs to compare digests. A changed cutoff changes the digest
even when counts stay constant. `empty` means no eligible records;
`validated` is not proof of completeness, storage or online access.
Missing files return 503; invalid or quarantined data returns 422.
The preview accepts no URLs, file paths or credentials in the body. It
does not create collection jobs, write receipts or activate providers.

## Source inventory and collection continuity (M2.1)

Send `GET /market/v2/sources` to the isolated supervised FastAPI service
with viewer or operator authentication. No query parameters, write method,
provider calls, credentials in responses, scheduling or browser relay changes.
`groups` lists eight candidate groups across four families, not enabled feeds.
`provider_access` remains `unverified`. `sources: []` means no local fictional
paper observations, not a successful check. This is not a live connection test.

For each source and adapter, inspect the last 100 observations at most:

1. Check configuration, authentication, permission and failure category separately.
   A failed latest check blocks continuity even if an older receipt is fresh.
2. Compare `last_valid_receipt_at` with `last_matched_receipt_at`. For this
   diagnostic a producer must set `source_ref` to the scoped journal event ID.
   The same source and receipt time must match one undisputed stored event
   available by the check. Other reference formats cannot prove storage.
3. `on_cadence` requires two distinct matched receipt times, complete successful
   checks throughout the sample and no interval longer than the declared cadence.
   `gap_intervals` counts late or backwards intervals, not missing record counts.
   A late latest delivery or partial coverage also yields `gap`; freshness
   expires at the maximum age. Otherwise evidence can be `insufficient_evidence`.

This measures fixed-interval receipt spacing, not exchange holidays or event-driven
release completeness. For the later authorized pilot, verify access to the actual
data endpoint, reconcile records against the publisher's release calendar and
independent totals, then interrupt and restore collection. Check for missing or
duplicate revisions and confirm the saved cursor advances only after durable storage.
Keep missing prices separate from research-only availability; do not infer paper
execution permission from these diagnostics.

## Supervised research readiness (V2 only)

In the [separate supervised lab](../DEPLOYMENT.md#supervised-test-project-opt-in-not-an-upgrade),
both Operator and Viewer can open **Show System & Socket Readiness (Control Tower)**.
The manual [Node-RED relay](../node-red/supervised-flow.json) forwards the authenticated
`GET /market/v2/status?readiness=true` to the private API. Refresh reads a
read-only database snapshot and configuration labels. It does not inspect a
token file, test a provider, start a collection, run research or write a record.

The response retains `recorded_at`, `rust_engine`, `reader_socket`,
`embedding_socket`, `market_socket` and `storage`. `recorded_at` is the UTC
time this summary was generated, shown in IST in the UI. It is **not** the
time a service was last observed. The two market fields are now objects
instead of strings. For example, a configured token path produces this
`market_socket.upstox_analytics` value even if the file does not exist:

```json
{
  "configured": true,
  "status": "unverified",
  "observed_at": null,
  "reason": "No verified market delivery."
}
```

The same four fields appear on `reader_socket`, `embedding_socket` and
`market_socket.public_macro_and_disclosures`:

| Setting | `configured` means | Status without observations |
| --- | --- | --- |
| Upstox | A nonblank token path is specified | `unverified` if set, otherwise `unconfigured` |
| Public macro and filings | `null`: configuration unknown | `unverified` even when collector code is installed |
| AI reader | Live reader mode is selected | `unverified` if selected, otherwise `unconfigured` (mock mode is still usable) |
| Embeddings | A model name is specified | `unverified` if set, otherwise `unconfigured` |

For these external settings `observed_at` stays `null` without a matching
service check. Local fictional observations never verify a real endpoint.
`reason` explains the absence of evidence, not the user's account or KYC state.
Stored reader packets, latency, token counts, model registrations, authorization
records, embeddings and export totals are historical aggregates across runs.
They do not establish authentication, permission, successful delivery or freshness.

Missing authentication returns 401. Combining readiness with `run_id` or
`export=true` returns 422. Without query parameters `GET /market/v2/status`
still returns just `{"runs": [...]}`. A saved run's `ready` flag describes a
completed research verdict (including a blocked verdict), not provider health.

### Scenario checks: current versus frozen

In **New investigation**, select **Additional evidence checks**. `None` is the
original workflow: the request omits `scenario` and existing saved decisions
keep their identities. The optional `scenario: "fuel-cost-v1"` on a V2 start
request selects a server-defined fictional exercise, not caller-supplied
permissions or results. An unknown scenario is rejected. Use the offline
reader; the exercise blocks rather than dispatching an external reader.

In this example Baywing (B) requires fuel evidence. Currency is optional.
A missing, partial, stale, denied or failed required check rules out new
entries in B on both venues. An optional gap is visible without vetoing B.
Other companies still undergo their normal checks, and existing holdings
remain available for exit review. These are additional conditions, not a
replacement for the base market, company, macro or risk checks.

- **Control Tower**: `scenarios["fuel-cost-v1"]` contains the latest checks
  observed at or before the summary's `recorded_at`. The clock is read once
  on the server. Refresh does not collect evidence.
- **Saved investigation**: `research.readiness` freezes the requirements,
  affected securities and outcomes at the session's 09:00 IST cutoff. Only
  observations strictly earlier than that instant qualify. A later check or
  backfill does not rewrite the run. Start a new investigation for a new
  assessment. The original snapshot retains the supporting evidence hashes.
- **Timestamps**: `evaluated_at` is the comparison clock, `observed_at` is
  the check time and `last_valid_receipt_at` is the last usable delivery.
  API timestamps are UTC; the display uses IST. `age_seconds` measures time
  since delivery, not since the check. A 120-second limit on an 08:58:00
  receipt expires **at** 09:00:00 even if the check ran at 08:59:45.
  `expected_cadence_seconds` describes the expected interval, not a timer.
- **Interpretation**: a check matches only its source, adapter version,
  data class, purpose and destination. For this exercise those are `fuel`
  or `currency`, `v1`, `fictional`, `paper`, `local`. The newest observation
  wins. A newer failure may show the previous receipt as history but never
  inherits its success. `freshness` is `fresh`, `stale` or `unknown`.
  `status` prioritizes `denied`, `failed`, `unconfigured`, `stale`, then
  `unverified`; `reason` lists all applicable problems. Only configured,
  authenticated (or authentication not required), permitted, complete,
  fresh evidence without failure is `verified`. `blocks_entry` applies only
  to required gaps for the listed securities. A verified check is not an
  authorization grant, prediction or trading instruction.

The scenario reads the [readiness history](../DEPLOYMENT.md#supervised-research-storage-development-only)
added in migration 0006. A fresh table is empty; expect unverified checks
until an observation is recorded. A database error is not an empty result.
