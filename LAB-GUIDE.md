# Agentic Trading Lab — operator and developer guide

[Start with the offline example](README.md#quick-start-supported-default-path-offline) ·
[Architecture diagram](README.md#project-brain-architecture) ·
[Deployment runbook](DEPLOYMENT.md)

Choose one task below. These are separate environments, **not** a sequence
of installation steps. Run commands from the repository root.

| I want to… | Go to |
| --- | --- |
| Explore without installing anything | [Journal exercise](#try-it-without-installing-anything) · [Visual tour](#explore-the-proposed-system) |
| Run fictional examples | [Python checks](#check-the-existing-python-worker) · [Market scan](#try-the-offline-market-scan) · [Docker scan](#run-the-same-scan-in-docker) |
| Operate the optional paper application | [Owner setup](#optional-live-market-virtual-money-stack-not-the-default-setup) · [Read-only checks](README.md#check-an-existing-installation) |
| Research a decision | [Before a decision](#research-before-a-portfolio-decision) · [Saved plan](#research-a-saved-portfolio-plan) · [Fictional report](#run-a-fictional-research-report) |
| Work with the separate development labs | [Private core](#current-research-core-private-unarmed) · [Supervised workflow](#supervised-investigation-isolated-development-workflow) · [Viewer](#investor-dashboard-read-only-viewer) · [Connected lab](#run-the-connected-market-lab) |
| Verify an installation | [Another PC](#opening-this-project-on-another-pc) · [Offline worker](#start-the-d1-offline-worker) · [Paper evaluation](#offline-paper-evaluation) |
| Plan development | [Roadmap and release criteria](#roadmap-to-the-intended-self-improving-investment-agent) · [OpenSpec](#plan-implementation-work-with-openspec) |

## Optional live-market virtual-money stack (not the default setup)

**Already running?** Use the [read-only checks](README.md#check-an-existing-installation)
instead. The startup script **recreates the API, Node-RED and dashboard**.
It does not arm a new mission, but an existing mission can resume its saved state.

Before starting, the owner must review the [deployment runbook](DEPLOYMENT.md),
prepare the approved read-only Upstox and model credentials under `.secrets/`,
and verify the local image and relay prerequisites.

```bash
./scripts/start-virtual-trading.sh
docker compose -f compose.virtual-trading.yaml ps
curl -sS http://127.0.0.1:18800/health
curl -sS http://127.0.0.1:18800/ready | python3 -m json.tool
```

Open the dashboard at [http://127.0.0.1:18510](http://127.0.0.1:18510) and Node-RED at [http://127.0.0.1:18880](http://127.0.0.1:18880). `/health` means the API process responds; `/ready` must report `status: ready` and `market_feed_ready: true` before relying on live-market screening. A heartbeat alone does not prove a completed decision cycle. The current runtime rotates a nominal 180-instrument quote slice every ~2.5 seconds and schedules deeper analysis around every 42 seconds while armed; real timing depends on feed, database and AI latency. It currently constructs a shortlist of at most 20 candidates. Scan/catalogue size is not deep-research coverage.

View the paper ledger (do not print/share the operator token):

```bash
OP_TOKEN=$(docker compose -f compose.virtual-trading.yaml exec -T api cat /run/market/operator/token)
curl -sS http://127.0.0.1:18800/market/v2/virtual-portfolio \
  -H "Authorization: Bearer $OP_TOKEN" | python3 -m json.tool
```

Check `execution_mode`, `paper_only`, `live_orders_enabled`, cash, unsettled T+1 proceeds, held positions, order states, source health and error fields. Stop the stack with `docker compose -f compose.virtual-trading.yaml down` only when you intend to stop this named project; do not use `-v` or delete its database volumes. See the [safe stop/recovery instructions](DEPLOYMENT.md) first.

### Important: development source vs deployed program

The Python source directory is bind-mounted read-only into the live API. Some source edits therefore affect the next API process immediately, while the container image still contains its original package, tests and installed dependencies. Other containers (such as dashboard) use the image package. Before claiming a fix is deployed, run relevant tests, build a new versioned worker image, recreate the required services, and verify runtime behavior and readiness. Do not update the image tag in Compose to a nonexistent or unbuilt tag.

### Paper-only safety boundary

The currently supported autonomous runtime is virtual-money `forward_paper`; `live_orders_enabled` must remain `false`. This guide does not enable live execution. Staged broker OMS code is not authorization to connect it to real capital. Keep live-order profiles/tokens disabled unless there is a separate reviewed product decision, legal/compliance review, operational risk gate and explicit owner approval.

## Roadmap to the intended self-improving investment agent

**The roadmap below describes future work, not capabilities that run merely because the stack is armed.** The application can keep screening and paper-trading while the following stages are developed, but it must not claim broad research or demonstrated skill improvement until each stage passes its release gate.

### Stage 0 — Make the paper book trustworthy (first)

- Persist a reconstructable ledger with one source of truth for cash, reserved buying power, T+1 proceeds, open cost basis, marked equity, realized/unrealized P&L and issuer/sector/factor exposures.
- Reconcile that projection against every accepted, partial, blocked and filled OMS event after every cycle and after restart. The invariant is `equity = settled cash + unsettled receivables + marked open positions`; reserved cash is disclosed separately and never counted twice.
- Run the deterministic entry-risk gate on the **current portfolio for each candidate**, reserving available cash and issuer/sector/factor capacity across the entire shortlist, not candidate by candidate against the same starting balance.
- Make the 15:15 square-off apply only to positions labelled `intraday_15m`. Keep multi-day positions eligible for their own exits.
- Fail closed for new entries when quote freshness, risk state, transaction commit or source permission cannot be verified. Log an explicit error; do not silently drop material writes.

**Release gate:** isolated-database restart test plus multi-position buy/sell/partial-fill/settlement tests; balances and exposures reconcile exactly; no duplicate sell or reward; dashboard shows cash, unsettled cash, reserved cash, cost basis, mark value and net P&L separately.

### Stage 1 — Build reliable point-in-time market evidence

Create a source registry for every feed: owner, licence/purpose, permitted use, coverage, expected cadence, publication/receipt/availability timestamps, revision, data-quality checks and retention. Start with read-only Upstox quotes and permitted exchange/company disclosures. Add licensed news and macro sources only after their permissions and ingestion contracts are verified.

Use an auditable security master with ISIN/contract identity, venue, listing history, symbol changes, sector mapping, corporate actions, trading/settlement calendar and instrument-class rules. Store raw references and normalized snapshots separately. Detect missing batches, stale quotes, duplicates, corrections, symbol/ISIN mismatches and unsupported instruments. Never silently turn missing fundamentals into zero or use a later revision for an earlier decision.

**Release gate:** replay a saved session deterministically from its as-of evidence; test late/corrected data, market holidays, duplicate deliveries and outage recovery; prove blocked or stale sources cannot create new entries.

### Stage 2 — Add scheduled research and a user-readable briefing

Implement a durable weekday pre-open workflow with explicit, configurable cutoffs—not just a timer. It should:

1. Reconcile the previous paper book and yesterday’s forecasts/outcomes.
2. Gather overnight global and domestic market context, macro releases, exchange filings/results/corporate actions, company news and relevant sector/peer changes from approved sources.
3. Screen the authorized NSE/BSE cash-equity universe cheaply, then spend deeper data/model/AI budgets on a bounded shortlist and all existing holdings.
4. Produce a timestamped briefing: market regime, today’s calendar/events, stocks to investigate, evidence and contrary evidence, known gaps, held-position risks, and reasons to abstain.
5. Revalidate the briefing at the live decision time; any later evidence is labelled late and cannot rewrite the earlier decision.

Do **not** make the agent request deep fundamental analysis for ~4,900 companies every 42 seconds. Maintain broad, incremental company records on a slower cadence; refresh event-driven/high-interest names first; deep-analyse the small daily shortlist and all held names. Publish coverage labels (`complete`, `partial`, `stale`, `not covered`) so the system cannot imply universal knowledge.

**Release gate:** for a chosen date, the briefing can be rebuilt from stored source receipts; every fact has a source and availability time; a late event changes only a later assessment; missing coverage is visible.

### Stage 3 — Implement real independent analyst work products

Start with logical workers in the existing Python service—not a swarm of uncontrolled agents. Give every worker the same frozen, permission-checked evidence packet and a role-specific output schema:

- **Fundamental analyst:** revenue/earnings/cash flow/debt/valuation, period comparisons, quality flags and sector-appropriate measures.
- **Company/events analyst:** filings, results, corporate actions, governance and material event interpretation.
- **Technical/liquidity analyst:** price/volume/volatility/regime, spread, depth and tradability.
- **Macro/sector analyst:** relevant macro releases, sector performance, peers and factor exposures.
- **News analyst:** source credibility, publication/availability time, event relevance and conflicting reports.
- **Independent critic:** checks cited claims against the frozen evidence, challenges unsupported conclusions and can veto or request one bounded recheck.
- **Portfolio/risk engine:** deterministic code, not an LLM; checks the existing book and proposed exposure.

Persist each role’s prompt/model/version, evidence IDs, claims, objections, uncertainties, elapsed time and outcome. A single LLM pretending to be six experts is **not** independent analysis. Parallel calls are useful only if their inputs, outputs and independence are auditable; never give research workers broker credentials or direct order tools.

**Release gate:** intentionally conflicting filing/price/news evidence is detected; issuer-level claims are not inferred from aggregate FII/DII flows; analyst failure blocks a new buy but does not suppress an eligible risk exit; reviewers can reconstruct why the Critic approved or rejected.

### Stage 4 — Validate forecasts and strategies offline, then in forward paper

For every numerical forecast, save probability, horizon, benchmark, confidence/calibration, forecast timestamp and the exact evidence/model version. Use chronological walk-forward evaluation with point-in-time membership, corporate actions, realistic Indian costs, spread/slippage, liquidity and missing-price rules. Compare against cash, buy-and-hold or an appropriate benchmark; account for overlapping samples and many strategy trials. Report drawdown, turnover, net returns, calibration and uncertainty by market regime—not just a win rate or backtest headline.

Run candidate strategies/models/prompts in a **separate shadow book** against the incumbent using identical evidence and risk constraints. Score actual fills and skipped/blocked counterfactuals at their declared horizon; do not decide a 5-day thesis after one minute. Attribute each settled outcome once to its original decision and context.

**Release gate:** independent tests reproduce the metrics; out-of-sample performance is after all costs; a candidate must pass a preregistered sample-size, net-edge, calibration and drawdown gate. Until this succeeds, leave the incumbent unchanged. Learning may generate candidates automatically; it must not relax capital/risk ceilings or self-authorize real orders.

### Stage 5 — Operational readiness and optional later decisions

Add daily reconciliation, durable pause/stop, bounded retry/backpressure, stale-source alarms, per-stage latency/error dashboards, database backup/restore tests and a market-calendar-aware scheduler. Confirm worker restart recovery while positions and unsettled sale proceeds exist. Keep an operator-visible audit trail of every proposal, veto, fill, correction and learning update.

**This guide does not authorize real broker orders.** Any future real-capital proposal is a separate owner decision with legal/compliance review, broker-specific account/IP/API checks, kill-switch rehearsal, shadow-to-live graduation criteria and explicit written authorization. `live_orders_enabled` must remain `false` until that independent decision and implementation exist.

### What this means day to day

Today’s live-paper service can scan live quotes, shortlist candidates, evaluate and simulate trades, apply implemented fixed controls, and retain some outcomes. **The future stages above are not all running automatically today.** Development work must deliver them as tested components and then explicitly build, deploy and verify a new image. Green unit tests alone do not mean the running service has been updated or that the strategy is profitable.

## Current research core (private, unarmed)

[Compose](compose.current.yaml) connects a socket-only research database,
one packaged Project Brain worker and the Node-RED relay. It is separate
from the draft editor and the fixture stack. The relay uses the reviewed
flow in the checkout, not a browser draft. No host ports, provider files,
outbound network, model gateway, scheduler, dashboard or broker routes are
enabled by this configuration. Healthy containers do not mean the market
feed is ready. This core alone is expected to return **503 on `/ready`**.

Use [the owner controls](scripts/current-stack.sh) from the checkout:

```sh
scripts/current-stack.sh status
scripts/current-stack.sh config
```

`status` is the default and needs no environment file. It reports container
health, worker liveness and local prerequisite checks, exiting nonzero if
anything is absent, unhealthy or not ready. `config` validates Compose
without displaying environment values. It requires `R2P_TAG` (a reviewed
local worker tag), `CURRENT_RESEARCH_JSON`, `READER_MODEL`,
`READER_DEEP_MODEL`, `OMNIROUTE_READER_MODEL` and `OMNIROUTE_DEEP_MODEL`.
See the [startup contract](docs/local-service-api.md#local-startup-contract)
for mission fields, role separation and independent model approvals.

`scripts/current-stack.sh start` is for a separately prepared installation.
It requires the dedicated, owner-initialized PostgreSQL 17 volume
`lab-current-research-data` with label
`com.docker.compose.project=lab-current-research`, the research schema and
restricted peer roles already installed. Never relabel or reuse a working
database. There is no automatic database initialization or migration.
The command waits for service health without pulling, building or replacing
containers. `scripts/current-stack.sh stop` stops only the matching project
containers, retaining their volumes. Neither command arms a mission.

## Supervised investigation (isolated development workflow)

Use the [V2 operator overlay](compose.supervised.yaml) **only on a fresh
test project**. Its old exercises require explicit `MARKET_DATA_MODE=fixture-test`
and `MARKET_READER=mock` on the isolated project. Otherwise the worker
reports `data_ready: false` and refuses market requests. A successful
liveness check is not verification of a data source or AI connection.
Follow the [isolated setup and owner checks](DEPLOYMENT.md#supervised-test-project-opt-in-not-an-upgrade)
before starting the operator and viewer (default loopback ports 18504 and
18505). Tracking and Grafana are optional, not startup dependencies.
This does not upgrade the running 8504/8505 portfolio. The original
three-reader path below stays separate.

1. In the operator view choose an experiment, book, exchange, policy and
   session. Start a new book on 17 December. Node-RED forwards a manual
   request to the private API, which saves the run ID before dispatching
   five simulated specialist branches. No schedule runs.
2. Use **Refresh status** to inspect the saved stages. Pausing, resuming
   and cancelling are explicit operations. After an interrupted worker,
   pause then resume incomplete research; this never resets the deadline.
3. Read coverage, exclusions, citations, objections and unknowns. Advance
   the 09:00 plan separately from the 09:16 simulated opening. Start the
   next session on the same book. Its opening can score the prior forecast.
   An evaluation and a confirmed tracking export are different events.
4. The viewer can read saved results but cannot start, advance, control or
   retry tracking. **Prepare verified Markdown** checks the original source
   revisions and receipts before offering a references-only local download.
   Source changes stop the export. Reading never reruns the specialists.

The isolated Node-RED relay permits status, manual replay, the two investor
reads and selected operator actions. It does not expose every private
FastAPI route; see the [route matrix](docs/release-gates.md#route-boundaries).
The API rotates two separate temporary credentials on startup. Each UI
mounts its own credential read-only; the relay has neither file. A missing
or expired credential returns 401, a viewer mutation 403, a conflicting
request 409 and unavailable storage or tracking 503. See the
[research and portfolio rules](docs/market-data-and-paper-trading.md#running-the-five-branch-research-workflow).

### Offline paper evaluation

On an authorized, **separate fictional trial database**, register the
comparison before opening either of its books. With `RESEARCH_TRIAL_URL`
set to its private PostgreSQL socket, use the full worker:

```bash
agentic-lab paper-trial register < fixtures/research-to-paper/evaluation-plan.json
# Run the two registered books manually through their 21 December openings.
agentic-lab paper-trial evaluate fictional-calibration-01
agentic-lab paper-trial inspect fictional-calibration-01
```

The example yielded **7 matched outcomes out of 30 required**. Both
books used the same trading policy. An offline forecast score is not a
change in book returns. Read [the review rules](docs/market-data-and-paper-trading.md#reviewing-a-fictional-trial)
before interpreting results or recording feedback. No model is activated.

For an authorized historical paper trial (`data_class: "historical"`),
supply a matching `authorization_id` recorded in
`research_v1.source_authorizations` and register before either historical
book runs. Walk-forward plans may compare `scaled-logistic-sigmoid-v1` or
deterministic single-thread `lightgbm-sigmoid-v1`, and may declare
`reader_mode: "live_llm"` with `incumbent_prompt` and `challenger_prompt`
to attribute Champion–Challenger specialist prompt revisions on identical
frozen snapshots and portfolio policies (`verdict: "historical paper"`).

### Deterministic Indian market & filing ingestion (`ingest-market`)

These command shapes require the full worker and the isolated research
socket. The owner must first record [separate grants for each operation](docs/market-data-and-paper-trading.md#ingestion-permission-matrix).
Both stdin specifications require `source_policy` and `terms_sha256`.
`bars` also requires [independently dated observation evidence](docs/market-data-and-paper-trading.md#upstox-request-contracts-and-offline-verification)
and archived quotes for past openings. The command requires a provider
connection; only the mock transport has been tested.
Never run collectors inside an LLM tool call or with order/portfolio tokens.

```bash
export RESEARCH_INGEST_URL="postgresql://r2p_ingest@/postgres?host=/run/r2p-pg"

# Collect read-only Upstox Analytics candles/instruments into data/market/<batch_id>/
agentic-lab ingest-market bars --batch-dir data/market/pilot-2025-11 \
  --token-path /run/secrets/upstox_readonly_token < batch-spec.json

# Ingest corporate/XBRL/shareholding/Bulk-Block-SAST/ASM-GSM, FII/DII flows & RBI/Fed/EIA macro
agentic-lab ingest-market evidence --batch-dir data/market/pilot-2025-11 < evidence-spec.json

# Verify < 09:00 IST DuckDB/Parquet snapshot integrity offline
agentic-lab ingest-market verify --batch-dir data/market/pilot-2025-11 --session 2025-11-18
```

Feeds carrying `virtual_trading_prohibited` (such as restricted retail APIs),
expired authorizations, or order/portfolio scopes fail closed before reading
secrets or opening network sockets. See
[collector rules and layout](docs/market-data-and-paper-trading.md#deterministic-indian-market-and-filing-ingestion).

## Investor dashboard: read-only viewer

The [dashboard](dashboard/) is a separate React, TypeScript and Vite project.
It does not replace Streamlit or require Docker, a database, an account,
provider credentials or the development gateway. Use Node.js 22.13 or newer
and npm in the **same environment** (for example, both installed in WSL).
From the checkout root:

```bash
cd dashboard
npm ci --ignore-scripts --no-audit --no-fund
npm run typecheck
npm test
npm run build
npm run preview
```

Open [the local preview](http://127.0.0.1:4173/) while the command runs.
Stop it with Ctrl+C. For editing, `npm run dev` uses
[port 5173](http://127.0.0.1:5173/). Both commands bind only to loopback
and stop if their port is occupied. The first install needs the public npm
registry or a populated cache (`npm ci --offline --ignore-scripts --no-audit --no-fund`).
Production assets include ECharts, icons and fonts locally. If another
preview is running, do not bypass its lock or overwrite its build. To
preview a separate build from `dashboard/` on a free port instead:

```bash
npm run build -- --outDir dist-saved
python3 -m http.server 4174 --bind 127.0.0.1 --directory dist-saved
```

### Reading a saved book

The standalone page shows a selection form. Enter an experiment and book
only when a same-origin viewer is available. Normal reads require historical
records; the legacy service only serves explicitly selected test archives.
Missing service, missing prices and empty books do not load local data.
The [regression receipts](dashboard/tests/receipts.json) are test inputs
only, not part of the Vite application.

<details>
<summary>Legacy test receipt reference (not instructions for the current viewer)</summary>

1. **Home:** choose **Five analysts**, **18 Dec 2026**, **09:16 · Opening**.
   Four of six securities passed screening at 09:00. The later checkpoint
   shows the simulated sale of Baywing and purchase of Dawn Skies. The chart
   also has a labelled table. Eligibility is not a recommendation.
2. **Portfolio:** of ₹90,087 total cash, ₹6,051 is waiting to settle. The
   remaining ₹84,036 is settled. Do not add unsettled money to the total.
   The 39 shares at ₹255 bring the book to ₹1,00,032. A ₹60 gain on sales
   plus ₹0 change on open shares minus ₹28 fees leaves a ₹32 net gain.
   Fees and results are cumulative, but the fills table shows this run only.
3. **Multiple holdings:** the same date and time show two remaining positions.
   “Below peak” is the drop in rupees from the highest recorded value, which
   can occur between a sale and the next purchase. Choose **21 Dec** and
   **09:16 · Exit day** to see the following day's missing opening prices.
   “Not priced” means no reliable value is available, not a loss of everything.
4. **Advanced:** choose **Delayed fuel data**. At the 09:00 cutoff, the
   08:58 receipt was exactly 120 seconds old and therefore stale. Currency
   evidence was optional. The missing benchmark is not a zero return.
   These are saved observations, not a current service-health check.
5. **Blocked entry vs. eligible exit:** when a session's research run is
   `blocked` (for example, an unresolved specialist challenge or expired
   deadline on 18 Dec after buying 12 Baywing shares at ₹500 on 17 Dec for
   ₹93,991 settled cash after ₹9 charges), the 09:00 plan records
   `decision_id = null` and forbids any new purchase. The 09:16 opening still
   executes the eligible exit of the 12 Baywing shares at ₹505 (₹6,060 gross
   minus ₹9 charges = ₹6,051 unsettled proceeds, ₹1,00,042 total cash, ₹18
   cumulative fees and 0 shares held). Later shadow advisory explanations
   append separately without altering earlier hashes, cash, fills or fees.
6. **Markets and AI Research:** follow **Explore market impact** from a
   warning on **Home** to **Markets**, then **Inspect AI Research** while
   keeping the exact selected book, session and checkpoint. **Markets**
   displays sample breadth (`priced / universe`), descriptive regime, SVG
   opening price history (leaving unpriced openings such as 09:00 pre-open or
   22 Dec exit day blank and unconnected rather than `₹0`), an SVG sector
   heatmap, gainers/decliners with explicit text direction labels (`Up`,
   `Down`, `Flat`, `Not priced`), a dated IST event timeline (oil, currency,
   filings and shadow advisories) and keyboard-focusable table alternatives.
   **AI Research** separates affected holdings, critic disagreements (such as
   the 17 Dec oil reversal and 18 Dec rupee lease risk on Baywing), observed
   prior price moves, structural hypotheses, contrary evidence, missing inputs,
   conditions that would change the view and frozen citations.
7. **Learning Centre:** choose **Five analysts**, **18 Dec 2026**, **09:16 ·
   Opening** to see `3 / 30` settled pairs (`Engineering only · Inconclusive`),
   `Insufficient sessions` for paired bootstrap uncertainty, `4` unresolved
   18 Dec forecasts awaiting the next open, one `Draft · Proposal only`
   hypothesis and one `Quarantined · Demo label` entry (both marked
   `Excluded` from trusted context). Switch to **21 Dec 2026**, **09:16 · Exit
   day** to see `7 / 30` settled pairs (`5` scored skips), forecast Brier
   error `0.3132`, paired 95% gain interval `[-0.0783, -0.0519]`, measured
   `50% – 75%` calibration (`60.71%` predicted vs `42.86%` observed) alongside
   `Insufficient sample` empty bands, diagnostic misses (`Missed opportunity ·
   skipped rise`, `Considered decline`, `Directional miss`), `4` unresolved
   21 Dec forecasts, the human-verified Baywing lesson (`Approved · Human
   review`, `Trusted after cutoff`) beside the remaining unapproved cargo
   `Draft · Proposal only`, and book-wide MLflow outbox `pending` steps. The
   viewer has no approve, replay or strategy-change controls.
8. **Connected event research (no portfolio transaction):** choose **Connected
   event research**, **17 Dec 2026**, and open **AI Research**. At **09:00 ·
   Plan**, window `#0` (`Offline mock reader (fictional)`, `Shadow advisory
   only`) shows `fixture-statistics` revision `1` (`+7.50%` oil rise,
   `Headwind`), critic outcome `Passed (0/1 rechecks)`, affected companies and
   disclosed/missing currency-lease unknowns. Switch to **09:01 · Update**
   (`Rev 2 (replaces Rev 1)`, `Flat 0.00%`, `Neutral`) and then **11:31 ·
   Correction** (`Rev 3 (replaces Rev 2)`, `Down -5.00%`, `Tailwind ·
   Reversed`) while linked to the unchanged `09:00 IST` decision reference.
   Open **Portfolio** on any of these three windows to verify `No portfolio
   checkpoint` (`Research was saved without a book step. Balances are unknown,
   not zero`).

</details>

Reloading keeps the selected book, session, checkpoint and section. Only
selection identifiers are stored in the browser. For an explicitly connected
read-only deployment, see the [viewer API](docs/local-service-api.md#investor-dashboard-reads-supervised-v2-only).
An unavailable viewer never silently switches to sample numbers.

## Research before a portfolio decision

The [pre-decision build](DEPLOYMENT.md#pre-decision-research) is an opt-in
version of the portfolio worker, not a new dashboard or a live data feed.
It changes the **09:00 planning step** for new fictional sessions:

1. Check listings, timestamps, permitted filings and settled price history.
   No winner has been chosen.
2. Retrieve earlier cases from PostgreSQL. Give dated filings and Markdown
   to the researcher, numerical estimates to the analyst, and earlier
   counterexamples, disagreements and risk objections to the critic.
3. Require the simulated roles to cite the relevant evidence. Incomplete
   review blocks a new entry. It does not lock an existing holding in the book.
4. Only then rank by the existing cost-adjusted rule and apply the book's
   exposure, holding and cash limits. Disagreement is recorded, not a vote
   that can override a limit. Only the simulator handles fills at 09:16.

Open **Research used before selection** to see the actual frozen citations
and stage sequence. **Run offline research** is a separate, retrospective
comparison. An older book without that audit is never relabelled as having
been researched beforehand. The [decision rule and evidence](docs/market-data-and-paper-trading.md#pre-decision-rule)
explain why this is a safety check, not a tested return advantage.

## Research a saved portfolio plan

Open [Portfolio research](http://127.0.0.1:8505/) after starting the
[read-only view](DEPLOYMENT.md#portfolio-research-view). It reads the
same fictional books as [the portfolio dashboard](http://127.0.0.1:8504/).
Use **8504** to advance a book and **8505** to examine it without advancing.

1. Choose the exchange and starting scenario. If the book is empty, save
   a 09:00 plan on 8504 first, then refresh 8505.
2. Choose a **Decision cutoff (IST)** and click **Run offline research**.
   Current cash and holdings describe the latest book. The report uses
   the selected earlier plan, not the latest balance or a later fill.
3. Compare the indicators and scores, then inspect **Researcher**,
   **Analyst** and **Critic** for cited evidence. These are simulated
   roles. Use **Download research HTML** or **Download research JSON**
   to keep the report. Switching plans clears the previous report.

For **BOTH / standard / 21 December**, the scanner can shortlist Dawn
Skies while the book forbids buying it again. The research comparison
does not override that rule.

## Run a fictional research report

Use the [offline research worker](DEPLOYMENT.md#offline-research-pipeline)
to compare the scanner with a small logistic regression and inspect cited
evidence. This standalone command uses the same report engine as the
portfolio view but needs no account, API key, vault or database.
Once the image is built, run from WSL Bash:

```bash
run=(docker run --rm --pull never --network none --read-only --cap-drop ALL
  --security-opt no-new-privileges:true --tmpfs /tmp:rw,nosuid,nodev,size=128m
  -e HOME=/tmp -e LANGSMITH_TRACING=false -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1
  agentic-trading-lab-worker:research-v1 research-market)
output=$(mktemp -d ./market-export.XXXXXXXX)
"${run[@]}" --html - > "$output/research.html" &&
  "${run[@]}" > "$output/research.json" &&
  printf 'Open %s/research.html\n' "$output"
```

Default: 21 December 2026, both exchanges, standard portfolio. Try
`"${run[@]}" --session 2026-12-17 --portfolio low-cash` to see the earlier
note revision and a cash veto. A note available at 09:00 and a correction
at 09:04 cannot inform the 09:00 decision. No private notes are read.

The indicators and scikit-learn model are computed locally. Researcher,
analyst and critic are **simulated citation selectors**, not live AI.
The HTML explains the inputs, estimates and objections. The JSON includes
the unchanged decision, source references and hashes for the Markdown,
model estimates, and the matched earlier outcomes. Lower Brier scores
indicate smaller probability errors on that sample. Only three outcomes
are comparable in the default example; this is not proof of profitability.

## Run the connected market lab

**For one continuous fictional portfolio**, open the [portfolio lab](http://127.0.0.1:8504/)
after its [separate setup](DEPLOYMENT.md#continuous-portfolio). Select
**Continuous portfolio**, choose an exchange and starting scenario, then
click **Advance** once for each 09:00 plan and 09:16 opening. Each of the
nine combinations has its own saved book. Reopening a completed book
shows its history; choose an unused combination to start from scratch.
**Save portfolio JSON** downloads the timeline. The other tabs still
show independent research exercises, not this book's balances.

In **BOTH / standard**, the 17 December purchase leaves INR 93,991 and
12 Baywing shares. On the 18th the simulator sells them before buying
39 Dawn Skies shares. Total cash is INR 90,087; INR 6,051 of it is
unavailable until the next session. The blocked exit on the 21st leaves
the shares in the book. The last fictional day has no price, so the
position stays open and its value is unknown, not zero.

**To compare new scans with earlier outcomes**, use the [recall lab](http://127.0.0.1:8503/)
and [its separate setup](DEPLOYMENT.md#research-recall). The updated
[architecture guide](docs/lab-explorer.html#start) distinguishes the
working connections from the original plan. Use the same dashboard
throughout; the local projects have independent storage.

In the recall lab, scan **17 Dec / NSE + BSE / Standard** and reveal
**Next open** before scanning **18 Dec** and **21 Dec**. The first
outcomes arrive 16 minutes too late for the 18th. On the 21st, find
Baywing and two counterexamples below the ranking. Each cites a previous
decision, checkpoint and evidence revision. Look up its short ID under
**Saved research**. This context is saved on the first scan, even if
empty. It never changes the numerical forecast or authorizes an order.

**To inspect the whole recall path**, add the [local Grafana dashboard and
read-only verification](DEPLOYMENT.md#recall-monitoring-and-markdown). The
check compares saved fictional reviews with MLflow, runs the dashboard's
Prometheus queries from Grafana and exports an Obsidian-ready Markdown
note. It does not submit another scan, write to a database or mount a vault.

**To keep and reopen research**, use the [memory dashboard](http://127.0.0.1:8502/)
with the [isolated PostgreSQL setup](DEPLOYMENT.md#persistent-research-memory).
Choose **New scan** and follow the steps below. Switch to **Saved research**
to reopen a decision with its original evidence, even after restarting the
containers. **Decision only** hides all later prices. Only checkpoints you
actually requested are offered. Reopening is read-only and does not create
another experiment. Repeating identical inputs reuses the same record.
This preserves research, not an ongoing portfolio or an automatically
learning model.

For the running development app, open **[Market lab](http://127.0.0.1:8501/)**
on the same PC. If it is stopped, use the [local start and stop steps](DEPLOYMENT.md#connected-offline-market).
This is a separate application from the portable HTML example below.

1. Keep **2026-12-17 / NSE + BSE / Standard** and click **Run scan**.
   Check the alternatives and expand **Evidence** for dated notes and exclusions.
   **Save decision JSON** downloads a receipt compatible with `review-market`.
2. Click **First open**, **Next session**, then **Next open**. Look for
   12 shares bought, held, then sold, ending with INR 100,042. The first
   two views have no score. The last shows the MLflow run and both scores.
3. Switch to **Issuer Cap** or **Low Cash** and scan again for **NO TRADE**.
   Changing inputs clears the previous result. Each scenario starts afresh.

Each click requests real computation: Streamlit sends a request through a
manual Node-RED flow to a private FastAPI service. LangGraph prepares the
fictional inputs, runs the same scanner as the CLI, and only on review
checks the decision ID and reveals observations. The footer shows the
message, request, executed steps and decision ID. Prometheus samples the API.
No language model is involved: the two estimates use 20 and 5 past fictional
changes. Scores compare rules; they do not train or promote one.

## Try the offline market scan

On this development branch, choose a **fictional session and market**, not a
stock or an exit price. The new [decision exercise](openspec/changes/offline-market-decision/specs/market-decision/spec.md)
uses the existing Python CLI. It needs Python 3.12+ with `Asia/Kolkata`
timezone data; no Docker, credentials, optional packages or internet.
From the checkout root in WSL:

```bash
PYTHONPATH=src python3 -B -m agentic_trading_lab scan-market --html market-demo.html
```

Open `market-demo.html` in a browser. Choose a new filename to regenerate it;
the command will not overwrite an existing file. The portable page bundles
Python-computed scenarios, including their later review stages. It is not
a live feed, a blind backtest or a persistent portfolio.

1. **Shortlist:** 17 December, NSE + BSE, Standard. Eight venue listings
   give six companies and three eligible shares. B ranks above A despite
   fewer rises. Switch to **Baywing at cap** to see **NO TRADE**.
2. **Evidence:** compare 17 and 18 December. An item at 09:00 and a
   correction at 09:04 are unavailable at the first cutoff. The later
   session sees the revision. A dual-published filing counts once.
3. **Reveal outcome:** the first open can give a partial or missing fill.
   At 09:00 on the next session there is still no score. After both valid
   opens, compare the 20- and 5-observation forecasts on the same names,
   including skips. Try 18 December for a blocked exit and 21 December
   for a missing next price. No strategy is promoted.

To keep a decision independently of the viewer, use **Save decision JSON**
or redirect the CLI output. Review that unchanged file later:

```bash
PYTHONPATH=src python3 -B -m agentic_trading_lab scan-market --market BOTH --session 2026-12-17 --portfolio standard > decision.json
PYTHONPATH=src python3 -B -m agentic_trading_lab review-market decision.json --as-of 2026-12-18T09:00:00+05:30
PYTHONPATH=src python3 -B -m agentic_trading_lab review-market decision.json --as-of 2026-12-18T09:16:00+05:30
PYTHONPATH=src python3 -B -m unittest discover -s tests -p 'test_market_decision.py' -v
```

`scan-market` emits only the 09:00 decision. `review-market` checks the
entire receipt against the bundled inputs, rejecting changes, then replays
only the observations available by the supplied time. It never appends
to the accounting ledger. The receipts are reproducibility checks, not
digital signatures. Keep generated files local.

**How to read the example:** first filter venue status, prior liquidity
and freshness, then choose the highest eligible liquidity score per share
(ties by exchange code). Require a timely, approved filing and 20 settled
changes on an equal INR 10,000 notional. Rank by mean change less estimated
costs, breaking ties by share ID. Consider at most one name above INR 15
net, subject to cash and issuer limits. The numbers are constructed for
testing, not estimated from Indian market history. Context and prior-case
notes are displayed, not silently added to the numerical score.

The [fictional inputs](src/agentic_trading_lab/fictional_market.py),
[selector](src/agentic_trading_lab/market.py) and
[simulator](src/agentic_trading_lab/simulator.py) are separate. This does
not change `/runs`, the original accounting exercise, or the preview
deployment's outstanding checks.

### Run the same scan in Docker

Use [compose.market.yaml](compose.market.yaml) **alone**. It runs a
disposable, non-root container with a read-only filesystem, no network,
no ports, no database and no host mounts. Docker and Compose are required;
host Python and the full worker's dependencies are not. Use Bash at the
project root. Build once after source changes, then run offline:

```bash
market=(docker compose --env-file /dev/null -p lab-market-local -f compose.market.yaml)
# Requires the pinned Python base in the local cache; see the build guide if missing.
"${market[@]}" build market
run=("${market[@]}" run --rm --no-deps --pull never -T market)
output=$(mktemp -d ./market-export.XXXXXXXX)
"${run[@]}" scan-market --html - > "$output/market.html"
"${run[@]}" scan-market --session 2026-12-17 --market BOTH > "$output/decision.json"
"${run[@]}" review-market - --as-of 2026-12-18T09:16:00+05:30 < "$output/decision.json"
printf 'Open %s/market.html in your browser\n' "$output"
```

Run these in the same shell, stopping on errors. `-T` keeps the output
free of terminal formatting. `-` streams HTML out or reads a saved receipt
in; the host, not the container, handles files. The HTML is portable and
works after the container exits. Expect the standard example to consider B
on BSE, then show a partial buy, hold and exit with INR 100,042 in this
fictional window. This is separate from the D1 example ending at INR 99,996.

See [development image preparation](DEPLOYMENT.md#development-images-for-the-offline-market)
for the full worker, five supporting images and isolated tests.

## Opening this project on another PC

**On `wip/d2-d3-tools` start with [Gateway check 5.1](DEPLOYMENT.md#gateway-check-51).**
Use the [short Copilot prompt](DEPLOYMENT.md#start-here-on-the-preview).
Inside Docker the gateway reportedly became healthy. The open question is
whether the same running instance responds from WSL and native Windows.
Check its actual port mapping, WSL HTTP, then Windows HTTP and UI. Always
stop the isolated gateway. Only after those checks pass, verify worker
independence. See the [diagnosis and resource plan](docs/deployment-review.md#gateway-51-network-decision).
No account, provider, live data or full-stack startup is needed.

```text
Development (optional later): coding client <-> OmniRoute <-> approved API
Manual paper run:             Node-RED -> FastAPI -> Python -> PostgreSQL
Read-only review:             PostgreSQL -> Streamlit
```

Use the [workflow diagram](docs/lab-explorer.html#workflow) for the difference
between setup order and run order. Keep two remote branches: `main` for
the verified baseline and `wip/d2-d3-tools` for the next checks. The P1–P3
repairs are already in the preview. No additional checkout is needed for 5.1.

On `main`, D1 is the
implemented offline baseline: a one-shot Python worker and a private
PostgreSQL/pgvector service in [Compose](compose.yaml). The current
checkout is the authority for available files. Do not follow an old
prompt to implement D1 again. The local tools preview lives separately
on `wip/d2-d3-tools`; do not mix its overlay into the base deployment.

Read the [tool decisions](DEPLOYMENT.md#tool-choices-and-installation-locations)
or the [browser comparison table](docs/lab-explorer.html#tools).
For the full picture, open the [tool connection diagram](docs/lab-explorer.html#connections).
Compare Node-RED with n8n, trace a coding request through optional OmniRoute,
and select any tool to see its role. The [Windows one-pager](docs/windows-pc.html)
is a smaller host view, not the complete architecture.

**Other tasks, only when separately requested:**
Send the full commit ID and choose **one** prompt:

- [Verify D1](DEPLOYMENT.md#verify-d1) for an isolated ledger, restore and
  dated retrieval check on Ubuntu in WSL2 or native Linux.
- [Verify D0 only](DEPLOYMENT.md#verify-d0-only) to check this offline
  guide and exercise without installing or building anything.

**For the return trip:** the assistant fills a copy of the [report template](handoff/REPORT.template.txt)
on PC B. Review the sanitised report and transfer it manually to PC A for
analysis. Git carries reviewed instructions and code, **not** completed
reports. See [the handoff steps](DEPLOYMENT.md#temporary-transfer-between-workspaces).

The [deployment view](docs/lab-explorer.html#workspace) separates the
temporary two-PC handoff from the planned trading system. For spec-driven
development (SDD), the [OpenSpec acceptance scenarios](openspec/specs/offline-starter/spec.md)
describe what a fresh checkout must do. The CLI is optional, not a runtime
dependency.

## Check the existing Python worker

From the repository root, use Python 3.12+ with SQLite support. No package
installation, credentials, PostgreSQL server or network is needed for these
exercise checks. Use a fresh terminal for the temporary import path.

```sh
# Linux / WSL2
PYTHONPATH=src python3 -B -m unittest discover -s tests -p 'test_milestone1.py' -v
PYTHONPATH=src python3 -B -m agentic_trading_lab run-example
```

```powershell
# Native Windows with the Python launcher (select your installed 3.12+ version)
$env:PYTHONPATH = "src"
py -3.13 -B -m unittest discover -s tests -p 'test_milestone1.py' -v
py -3.13 -B -m agentic_trading_lab run-example
```

The [tests](tests/test_milestone1.py) check the journal, retry and duplicate
event rules and invalid inputs. The optional macro check skips when local
data is absent. The CLI runs the same exercise twice in memory. Expect
`sqlite-test-only`, `SETTLED`, INR 94,988 after entry, INR 99,996 after exit,
net INR -4, `retry_idempotent_replay: true` and exactly two ledger events.
This does **not** verify PostgreSQL, restart recovery or API behaviour.

Full test discovery needs the pinned dependencies (including FastAPI,
HTTPX and the Prometheus client) and an isolated PostgreSQL database.
The optional [API](docs/local-service-api.md) uses PostgreSQL and
requires a local bearer token for runs and vault search. It is not started
by the D1 stack. Never share credentials or commit local configuration.

## Start the D1 offline worker

Follow the [D1 runbook](DEPLOYMENT.md#d1-deploy-the-offline-worker-with-docker-compose).
Use a separate test project for integration tests, restart and restore.
The working example requires the same run ID **and** snapshot hash on
retry. Never point integration tests at the working database.

## Market data and paper trading

Read the [provider comparison and build guide](docs/market-data-and-paper-trading.md)
for Indian data fees, private-use restrictions, historical imports, model
training, forward testing and automated recovery. The [Sources view](docs/lab-explorer.html#sources)
summarises the choices. No account or purchase is needed to explore the design.

The original research PC has a one-time **2016–2025 Federal Reserve snapshot**
of INR per USD and US Treasury yields, not NSE/BSE stock prices. The
[source links, checksums and timing limitations](docs/market-data-and-paper-trading.md#what-was-collected)
describe how to verify it. Data and model directories are not included in Git.
The offline guide does not load these files.

## Explore the proposed system

Open the [interactive lab guide](docs/lab-explorer.html#start) in a browser
with JavaScript enabled. **Start here** shows the recommended tools and how
one forecasting workflow can use two clocks:

- **Replay history:** select 3, 4 or 10 years. Move the test quarter to see
  which observations are available for fitting and tuning, and which stay
  unseen. The line is fictional, not historical market performance.
- **Next session:** compare missing permissions, late data and a ready feed.
  The proposed forward test uses a new virtual ledger, not backtest profits.
  Fresh data requires explicit permission for the intended use.

The [system map](docs/lab-explorer.html#map) shows one proposed system:
Node-RED starts and monitors runs via FastAPI, agent roles investigate
evidence, and Python enforces risk and paper accounting. n8n is an
alternative, not an additional scheduler. Try **One system** to trace a
late price, slow reader or retry. Select **Daily loop** and **Play loop**
for a fictional day. The [tool guide](docs/lab-explorer.html#tools) starts
with our picks. Clear filters for alternatives.
It works offline, saves nothing and does not train a model or access a feed.
External reference links need internet.

OmniRoute is an optional development gateway, not a way to turn every chat
account into an API. No providers are connected. Native coding tools can
stay on their approved routes. The paper worker does not need a language
model. Start the research loop with Python functions. LangGraph can manage
branching and retries; LangChain can integrate an approved model with tools.
Neither is required for the numerical baseline or for viewing Markdown notes.

## Try it without installing anything

Open the repository folder in your editor on Windows, WSL2 or Linux.
The first step works without an assistant. Steps 2 and 3 are optional.

1. Open [the example](vault/Example.md) in VS Code. Calculate the result by hand.
2. With GitHub Copilot Chat access, select **paper-analyst** in the agent picker
   and send: `Analyse vault/Example.md. Show the cash balance before, during and after.`
3. In a new chat, select **paper-reviewer**, paste the first answer and send:
   `Check this against vault/Example.md and explain any differences.`
4. Record your takeaway in a new Markdown file inside `vault/`. Only the
   example is tracked there by default. Back up your own entries separately.

The two [agent profiles](.github/agents/) are instructions for Copilot, not
separate model installations. You pass the answer between them yourself.
Git ignores private entries, but that does not prevent a chat tool from reading
them. Use fictional data and never include credentials or account details.

## Choose how to view the journal

The vault is a folder, not a database or server. **Obsidian is the preferred
viewer from the first build**, not a prerequisite for the offline guide.
The planned [retrieval workflow](docs/market-data-and-paper-trading.md#retrieval-from-the-first-build)
indexes only approved notes, not everything the editor can open.

- **VS Code:** built-in Markdown preview is enough for the exercise.
- **Native Obsidian (preferred):** use an approved installation for your OS
  and open the repository's `vault` folder. For Ubuntu in WSL2, download the
  Linux **Debian amd64** package from [Obsidian](https://obsidian.md/download).
  Install the local `.deb` with Ubuntu's package manager in WSL, not on Windows.
  Launch `obsidian` as your normal Linux user. If the shell is pointing at an
  unavailable display, try `DISPLAY=:0 obsidian` for that launch only.
  Choose **Open folder as vault** and select the checkout's `vault` folder.
  [WSLg](https://learn.microsoft.com/windows/wsl/tutorials/gui-apps) displays
  the Linux window on Windows. Docker is not needed.
- **Docker in WSL2 (optional browser access):** the
  [LinuxServer Obsidian image](https://docs.linuxserver.io/images/docker-obsidian/)
  is third-party software, not an official Obsidian server. Persist `/config`
  outside the repository, bind only `./vault` as `/vault`, and match the
  container's PUID/PGID to the WSL user's IDs. Publish HTTPS only on
  `127.0.0.1:3001:3001` and open `https://localhost:3001`. Configure
  authentication before use; the image has none by default. Do not expose it
  publicly or mount the Docker socket. Open `/vault` inside the app.

## What would require more software?

| Goal | Requirements |
| --- | --- |
| Simulate trades in code | Python 3.12+ with SQLite for isolated tests; the D1 Compose worker and PostgreSQL for the durable paper ledger. |
| Analyse historical prices | Licensed history, Parquet and DuckDB for reproducible research snapshots. |
| Show a dashboard | Streamlit in the project's Python virtual environment. |
| Test numerical forecasts | pandas, NumPy and scikit-learn on earlier data only. Log comparisons in MLflow; test LightGBM as a challenger. |
| Automate and inspect runs | Node-RED calls a Python worker through FastAPI once the offline workflow works. |
| Interpret unstructured reports | Optional approved hosted API. Chat access alone does not authorize automation. |

None of these extras are required for the example. No broker API key, real
capital, or paid market feed is needed.

## Plan implementation work with OpenSpec

OpenSpec is already configured. Copilot can read the [project rules](openspec/config.yaml),
[ledger requirements](openspec/specs/paper-ledger/spec.md) and
[retrieval requirements](openspec/specs/dated-retrieval/spec.md) directly.
No CLI or specific model is required. Do not reopen the archived D1 change.

Start with one bounded milestone at a time. OpenSpec is a planning and review
workflow; the paper-trading runtime does not depend on it.
