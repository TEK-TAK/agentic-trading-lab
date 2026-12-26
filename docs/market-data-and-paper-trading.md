# Indian equities: from market data to paper trading

**Decision guide · 16 December 2026 · One private user, cash equities, virtual INR.**
Start with daily decisions. A live feed means receiving prices as the market moves,
not sending orders. The [interactive guide](lab-explorer.html#sources) illustrates
the design; its charts and scores are fictional.

**Deploying a checkout?** Follow the [Windows and Linux handoff](../DEPLOYMENT.md)
for today's offline release. The [end-to-end diagram](lab-explorer.html#map)
and service contracts below describe later engineering work, not commands to
start a trading service. OpenSpec and coding assistants help develop the
software; neither is required during a market session.

## What to do first

1. **Spend ₹0 now.** Check the [fictional trade](../vault/Example.md) and the
   real [currency and rate snapshot](#what-was-collected) below. These let you
   test accounting, file import, missing values and dates. They cannot train an
   Indian share-price forecaster on their own.
2. **If you already use Angel One**, ask about private simulation and retention
   before opening another account. If you use **Groww**, resolve the use and
   history restrictions below *before* buying its API.
3. **If choosing a new account**, Upstox is the first choice for this specific
   lab. Its written policy covers retention, research and private virtual trading
   together. The API is free; the account is not necessarily cost-free. No
   Upstox account is connected here.
4. **If avoiding a brokerage account entirely**, obtain an exchange or specialist
   data licence covering the workflow. No free, no-login source was verified for
   both ten years of NSE/BSE stock bars and ongoing private paper fills. Public
   charts, free libraries and downloadable files do not confer those rights.

**Implemented:** the [D1 offline worker](../DEPLOYMENT.md#verify-d1) has
Compose packaging, a PostgreSQL/pgvector ledger and dated fictional retrieval.
Its [host exercise](../LAB-GUIDE.md#check-the-existing-python-worker) uses SQLite
only for testing. Current vault search is not a dated historical index.
**Still to prove:** recovery on the target host, reproducible market replay,
trained forecasts, unattended operation, forward simulation and model promotion.
An optional tools profile or an installed library is not evidence of any of these.

## Provider comparison

Published retail terms, not an account test or a quote. All six brokers require
a client account and API authorisation. The amounts are **data/API costs**, not
brokerage, demat maintenance (AMC), or simulated transaction costs. A request
window is how much you can ask for *at once*, not how far back a series goes.

| Provider | API price and account costs | History and live data | Verdict for this lab |
| --- | --- | --- | --- |
| **[Upstox](https://upstox.com/trading-api/)** | ₹0 API. [Charges](https://upstox.com/brokerage-charges/): opening listed free; processing fee possible. First-year AMC waived for new customers; regular non-BSDA AMC ₹300 + GST thereafter. Check basic-account eligibility. | [Daily](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/) from Jan 2000, up to a decade per request. Minute/hour from Jan 2022. [Stream](https://upstox.com/developer/api-documentation/v3/get-market-data-feed/) and [NSE_EQ/BSE_EQ identifiers](https://upstox.com/developer/api-documentation/instruments/). | **Preferred with account.** [Policy](https://upstox.com/developer/api-documentation/api-usage-policy/) explicitly permits personal historical/live analysis, long-term local storage, backtesting, ML and private paper trading. No redistribution, including free multi-user displays. |
| **[Angel One SmartAPI](https://www.angelone.in/knowledge-center/smartapi/detailed-introduction-to-smartapi)** | Official introduction describes free API and historical backtesting. [Charges](https://www.angelone.in/exchange-transaction-charges): first-year AMC free; regular non-BSDA ₹60 + GST per quarter after first trade that quarter. | NSE equity history and [WebSocket](https://www.angelone.in/knowledge-center/smartapi/making-sense-of-the-smartapi-documentation). Total depth, BSE equity coverage, request and stream caps not verified. | **Ask first.** Introduction mentions saving feeds for analysis. [Client terms](https://www.angelone.in/terms-and-conditions) refer to additional SmartAPI terms. Verify retention, ML, unattended access and private paper fills. |
| **[DhanHQ](https://docs.dhanhq.co/markdown/api/v2/feature-matrix.md)** | Trading APIs free, **Data ₹499/month**, Pro ₹999/month; verify tax at checkout. [Individual opening/AMC](https://dhan.co/pricing/) ₹0. | [Daily](https://docs.dhanhq.co/markdown/api/v2/historical-data/get-daily-historical.md) advertised since inception; [intraday](https://docs.dhanhq.co/markdown/api/v2/historical-data/get-intraday-historical.md) five years for active instruments, 90 days/request. [Live feed](https://docs.dhanhq.co/markdown/api/v2/live-market-feed.md) included on Data. | **Paid candidate, not cleared.** Standard Data covers these endpoints; no need for Pro. [Terms §§5, 7](https://dhan.co/download-centre-pdf/DhanHQ_terms_and_conditions.pdf) limit collection to integration with Dhan features. Obtain written confirmation for a standalone archive, ML and simulator before paying. |
| **[Groww](https://groww.in/trade-api)** | ₹499/month + taxes. [Opening and AMC](https://groww.in/pricing) ₹0. | Product card says **up to 3 months**; [replacement candle API](https://groww.in/trade-api/docs/curl/backtesting) says equities from **2020**, daily up to 180 days/request. [Snapshots](https://groww.in/trade-api/docs/curl/live-data) and [stream](https://groww.in/trade-api/docs/python-sdk/feed). | **Hold.** Neither description establishes 2016 coverage. [Terms](https://groww.in/terms-and-conditions) restrict algo connectivity to automating purchases/sales and include content/database restrictions. Confirm the exact data-only plan and uses in writing. |
| **[FYERS](https://fyers.in/products/api/)** | Standard ₹0, [Prime](https://fyers.in/prime) ₹499/month or ₹4,990/year + 18% GST. [Opening/AMC](https://fyers.in/pricing/) ₹0. | Standard daily from 2021, intraday from 2025, socket 100 symbols. Prime advertises 25+ years daily, 5+ intraday, 5,000 symbols. | **Exclude both.** [API terms](https://fyers.in/terms-and-conditions-api) expressly disallow paper and virtual trading with this data. Longer history does not change that. |
| **[Zerodha Kite](https://kite.trade/)** | Free Personal plan does not include this feed. Connect ₹500/month; account charges separate. | Connect includes historical candles and real-time WebSocket. Depth not assessed for this project. | **Exclude.** [Terms](https://kite.trade/terms/) prohibit using APIs and/or live data for virtual/mock trading apps. |
| **Exchange or independent vendor** | Ask [NSE](https://www.nseindia.com/static/market-data/eod-historical-data-subscription), [BSE](https://www.bseindia.com/) or [TrueData](https://www.truedata.in/pricing) for a written quote. No verified all-in tariff for this use. | Request historical cash-market files, identifiers, delistings, corporate actions and a separate live non-display entitlement (machine use). Verify the vendor's current exchange authorisation. | **Broker-independent, not licence-free.** A chart subscription is not a data API. Exchange pages did not establish permission for automated collection here. |

### What the collector can rely on

- **Upstox:** the free, [one-year Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/)
  is read-only and covers history, quotes and WebSocket without a static IP for
  those categories. Prefer it to trading credentials. [Historical limits](https://upstox.com/developer/api-documentation/rate-limiting/):
  50/s, 500/min, 2,000/30 min; obey all three. For 1–15 minute candles request
  at most one month, larger minute/hour intervals one quarter. Normal feed: two
  connections per user, up to 5,000 keys for last-price-only LTPC subscriptions,
  2,000 LTPC keys in mixed mode. Check full-quote limits separately. The
  [sandbox](https://upstox.com/developer/api-documentation/sandbox/) is for API
  testing, not historical prices or evidence of fill quality.
- **Dhan:** [data limits](https://docs.dhanhq.co/markdown/api/v2.md) 5/s and
  100,000/day; quotes 1/s, up to 1,000 instruments/request. Daily end date is
  exclusive. Intraday intervals: 1, 5, 15, 25, 60 minutes. Up to five sockets
  with 5,000 instruments each. Check account permissions and token renewal.
- **Groww:** avoid the [deprecated endpoint](https://groww.in/trade-api/docs/curl/historical-data).
  Replacement limits: 30 days for 1–5 minute bars, 90 for 10–30 minutes,
  180 for hour through month. [API guide](https://groww.in/trade-api/docs/curl)
  lists live snapshots at 10/s and 300/min and a manually generated access
  token expiring daily at 06:00. Feed client: 1,000 instruments at a time.
  Verify renewal requirements before planning unattended runs.

**Cost example:** ₹499 × 12 = ₹5,988 before taxes; at 18% that would be
₹588.82/month or ₹7,065.84/year. Do not assume every quote excludes GST.
Recheck the account tariff, API terms and data scope before activation. No paid
alternative above was verified as a drop-in substitute with equivalent rights.

**Send this to a provider before enabling an uncertain feed:**

> May one individual use your NSE and BSE cash equity history and live quotes
> to run a private, unattended virtual-INR simulator with no real orders? May I
> keep raw and normalised data and backups long term, train numerical models,
> run backtests and display results only to myself? What survives cancellation?
> Are private VPS storage or third-party processing permitted separately?
> Please specify instrument history including delisted names, adjustments,
> request limits, read-only authentication, renewal and all fees including tax.

Until confirmed, keep those uses off. Assume **no** third-party access, including
raw prices in chat, AI APIs, hosted dashboards or cloud backups. A connection
from a server is not itself permission to store data there. Use only approved
devices and services. [SEBI's May 2024 circular](https://www.sebi.gov.in/sebi_data/attachdocs/may-2024/1716559553659.pdf)
addresses real-time data sharing. The [May 2026 update](https://www.sebi.gov.in/sebi_data/attachdocs/may-2026/1778242522289.pdf)
sets a 30-day lag from 1 July 2026 for the educational provisions it amends;
the special NISM exception is not a private-lab licence. Do not extend personal
use to a public platform.

## What was collected

**Source:** Board of Governors of the Federal Reserve System (US), downloaded
directly on 16 December 2026 UTC, no account. [Board public-domain notice](https://www.federalreserve.gov/disclaimer.htm)
requests attribution; use the original series metadata. No FRED data was used
to build the files. Intermediaries can have [separate restrictions](https://fred.stlouisfed.org/legal/)
including on model training. India's [Economic Survey table 9.3](https://www.indiabudget.gov.in/economicsurvey/doc/stat/tab9.3.pdf)
has monthly indices, not individual stock candles; not archived given the
[Ministry's reproduction policy](https://www.indiabudget.gov.in/website-policies.php).

The local directory `data/macro/2016-2025/` is deliberately ignored by Git.
Keep a separate backup. The linked source exports reproduce the query, not
necessarily this exact vintage if the Board revises data.

| File | Contents used | Numeric observations | Missing (`ND`) |
| --- | --- | ---: | ---: |
| [H10.csv](https://www.federalreserve.gov/datadownload/Output.aspx?rel=H10&series=60f32914ab61dfab590e0e470153e3ae&lastobs=&from=01/01/2016&to=12/31/2025&filetype=csv&label=include&layout=seriescolumn&type=package) | Original 23-series export. `RXI_N.B.IN`, [INR per USD](https://www.federalreserve.gov/releases/h10/hist/dat00_in.htm) | 2,497 | 112 |
| [H15.csv](https://www.federalreserve.gov/datadownload/Output.aspx?rel=H15&series=bf17364827e38702b42a58cf8eaa3f78&lastobs=&from=01/01/2016&to=12/31/2025&filetype=csv&label=include&layout=seriescolumn&type=package) | Original 11-series export. `RIFLGFCY10_N.B`, US 10-year constant-maturity Treasury yield, percent per year | 2,499 | 110 |
| `macro.csv` | `observation_date,inr_per_usd,us_treasury_10y_pct` | 2,489 dates with both | 120 dates missing one or both |

Each export has five metadata rows, then field names. Join the two named
columns on the observation date, preserve **all** dates, map `ND` to blank,
never zero. Verified 2,609 distinct weekdays from 2016-01-01 to 2025-12-31,
no duplicate dates, 102 rows with neither value, 8 FX-only and 10 yield-only.
First numeric pair: 2016-01-04 (66.5600, 2.24); last: 2025-12-31 (89.8400, 4.18).
These are US observation dates, **not** a calendar of Indian trading sessions.

To verify this local snapshot from the repository root, check that all three
files report `OK`:

```sh
cd data/macro/2016-2025 && sha256sum -c <<'CHECKSUMS'
2e5888d64320d1f6dffb55afb7b096c07dad3239ad4b427b47faab070b49e8d4  H10.csv
b8211c4c47d3aca7bb991bd8537e9e3fbfbd216bf751e0411cf2d1fa3240609e  H15.csv
f314fb3c2e055fcf3bb6430fbbc967bc6aed95c48fea238bc8ab8d82c7bdcae8  macro.csv
CHECKSUMS
```

**Not ready for historical forecasting as-is.** This is a later snapshot, not
the release-by-release record. [H.10](https://www.federalreserve.gov/releases/h10/)
normally publishes the previous week's observations Monday at 16:15 US Eastern
(next business day for a federal holiday). Friday's FX value is therefore
unavailable at 09:00 IST the following Monday. [H.15](https://www.federalreserve.gov/releases/h15/)
normally posts on US business days at 16:15 Eastern. Recover actual release
times and original vintages before using a series in a historical test. Until
then use it for exploration and import tests only, not a claimed result.

### Macro vintages and the quality report

`ingest-market macro-csv` treats the three-column snapshot as exploratory.
The weekday schedule and assumed delivery lag produce `estimated_published_at`
and `estimated_received_at` only. A holiday can move the release. Neither
estimate, the observation date, nor `imported_at` (when the collector ran)
establishes what was known. Even with permission to read the CSV, these
rows produce no Parquet releases, research documents, embeddings or
training inputs. A missing value stays null; an observed zero is valid.

For an independently documented vintage, use `ingest-market evidence` with
`macro_releases` and the [required grants](#ingestion-permission-matrix).
Supply the provider, series ID, observation date, value, unit, positive
integer `revision`, actual `published_at` and first `received_at` with
timezone offsets. A correction must name its `supersedes_revision_id`.
Keep the original unchanged. The single-series CSV parser accepts these
timing and revision columns too; its optional batch receipt must be an
actual receipt for those rows. Do not substitute today's download time.
The collector checks the fields and grant scope, not the truth of a
provider's timestamps. Retain the underlying publication and receipt evidence.

Both commands include `macro_quality` for macro inputs. Add, for example,
`--macro-cutoff 2026-01-21T09:00:00+05:30` to report the latest eligible
revision per series and date in that input. This is a report, not a storage
filter: verified later versions are retained for subsequent sessions.
Without a cutoff, `eligible_at_cutoff` is null. The `excluded` list shows
the series, observation date, revision, estimated and actual times, and reasons:

- `unknown_vintage`, `missing_predecessor`, `missing_value`, `not_approved`,
  `estimated_publication`, `estimated_receipt`, `missing_publication` or
  `missing_receipt`: exploratory only, never decision or training evidence.
- `at_or_after_cutoff`: wait until the first cutoff strictly after the
  latest of publication plus declared delay, first receipt and any documented
  later `available_from`. The same timestamp gates search and market snapshots.
- `superseded`: a newer verified revision is already eligible at this cutoff.

Fictional example for a Friday 16 January observation: a Monday holiday
delays publication until Tuesday 20 January 2026 at 21:15 UTC. The original
arrives one minute later. A correction arrives exactly at 09:00 IST Wednesday.

| Cutoff (09:00 IST) | Eligible value | Excluded verified rows |
| --- | --- | --- |
| Tuesday 20 January | none | Both revisions arrived too late |
| Wednesday 21 January | 11.25 (revision 1) | Revision 2 arrived at the cutoff |
| Thursday 22 January | 12.50 (revision 2) | Revision 1 was superseded |

The later snapshot's value and a blank holiday row remain excluded on
all three dates. Importing the file again cannot verify them. Previously
stored batches are not rewritten; do not reuse schedule-derived batches
as verified history.

## Build one engine with two clocks

```text
Licensed history ──┐                      Node-RED → FastAPI → Python worker
Live observations ─┴→ adapter → validate → frozen files → Parquet + DuckDB
                                                ↓ as of 09:00 IST
PostgreSQL cases + dated notes → retrieve → features → model → forecast log
        ↑                                                      ↓
        └─ outcomes ← reconcile ← paper ledger ← simulate or skip ← risk
               ├→ Streamlit (read only)
               └→ MLflow experiments → shadow comparison → keep/switch/revert
```

### Run identity and model boundary

Keep `run_id`, `snapshot_hash`, cutoff and `evidence_ids` linked across future
stages. A retry is not a new economic event. Keep any future notification
outbox transactional with the originating record; a separate event bus is
unnecessary for one local worker. PostgreSQL owns balances, run state and
model pointers. Search indexes and Markdown drafts are derived, never the
authority for cash or promotion. Settlement must not wait for a note review.

If an approved reader is added, record the model, provider, route, schema
and evidence IDs. Pin the route for comparisons. Never route private
material to a hosted provider as a fallback. The development gateway
does not grant the worker access to models.

### 1. Acquire and validate before training

1. **Prove the adapter on a small slice.** Start with one month, one NSE
   listing and one BSE listing, then a known split, rename and delisting.
   Compare against independently permitted records. Require zero duplicate
   bars, no unexplained gaps, reconciled adjustments and documented open-price
   semantics. A provider's oldest date is not a guarantee of complete coverage.
2. **Backfill** daily data for 2023–25, 2022–25 or 2016–25, plus earlier
   feature warm-up. For each exchange, use the eligible membership *on each
   date*, with listings, exits, suspensions and ISIN/symbol changes. Keep
   venue, series, provider key and validity dates; a ticker or reusable token
   alone is not an identity. If historical membership is missing, call it a
   fixed-sample experiment, not an all-market result.
3. **Preserve evidence.** When permitted, save immutable source bytes, query
   without secrets, rights reference, retrieval time, checksum and schema
   version. Normalise to Parquet by venue/interval/year; query with DuckDB.
   Keep raw prices, split factors and dividend events separately. Never apply
   both adjusted returns and the same cash distribution.
4. **Check every batch.** Key bars by venue, instrument, interval, timestamp
   and revision. Check currency, non-negative volume, positive prices,
   `low <= min(open, close) <= max(open, close) <= high`, timezone and actual
   exchange sessions. Quarantine conflicts. Record observation, publication,
   effective and arrival times in UTC; display `Asia/Kolkata`. Never overwrite
   a past decision with a correction that arrived later.
5. **Update incrementally.** After close request new bars plus a short overlap
   for revisions. Advance the last-success marker only after validation and
   durable writes. Respect throttles and retry temporary failures with bounded
   backoff. On token expiry, stale data or missing required records, stop new
   entries and show the reason. Alert separately on unresolved open positions.
6. **Forward clock:** connect authorised read-only quotes or a stream, monitor
   heartbeats, deduplicate events and reconcile gaps after reconnect. Never
   replace a missed real-time decision with a backfilled success. Daily files
   can score a previously timestamped forecast later; they cannot demonstrate
   a timely executable quote. No order adapter is needed.

#### Milestone dependencies and acceptance evidence

This earlier seven-stage breakdown is historical. Use the
[product contract](product-architecture.md) and [M0-M8 register](requirements.md)
for current scope, especially the two interaction modes. Research-only is a
capability boundary, not a third interaction mode.

| Milestone | Depends on | Acceptance evidence |
| --- | --- | --- |
| M1 Fictional connected research | Dated fictional inputs | Repeat runs reproduce the same findings and source links. |
| M2 Inventory and authorized acquisition | M1 input requirements | Inventory records coverage, gaps and permissions; a fictional trial rejects unauthorized inputs. |
| M3 Research-only independence | M1–M2 | Research completes with the gateway and paper simulator stopped. |
| M4 Operations and recovery | M3 | An interruption drill restores progress without missing or duplicating records. |
| M5 AI governance (F3/F9) | M3–M4 | Review traces AI claims to sources and demonstrates rejection of unsupported claims. |
| M6 Authorized real-data pilot | M2–M5 and explicit owner and source authorization | A bounded research run reconciles acquired records against approved scope and logs gaps. |
| M7 Evaluation (F4–F6) | M6 and predefined metrics | A dated holdout comparison reports baseline results, errors and limitations. |

#### Provider-neutral market records (fictional only)

[FixtureMarket](../src/agentic_trading_lab/market_records.py) is an opt-in
`MarketSnapshotPort` for the [Upstox-shaped JSON](../fixtures/research-to-paper/upstox-shaped-v1.json)
and [generic JSON](../fixtures/research-to-paper/generic-v1.json) samples.
Both use the same fictional `dec-v1` session calendar. No network, account,
token, order or database is involved. The source policy permits local paper
use only. These files contain no company filings or macro evidence: a full
screen needs those fictional facts supplied separately. The small sample is
not sufficient to rank investments.

| Contract | Upstox-shaped fixture | Generic fixture | Meaning |
| --- | --- | --- | --- |
| Listing | `instrument_key` = `segment` + `\|` + `isin`; `trading_symbol` | `provider_key`, `venue`, `isin`, `symbol` | ISIN identifies one share class, not an issuer. Venue + ISIN identifies a listing. Keep `issuer_id`, series and symbol for `[valid_from, valid_until)`; null end means open-ended. |
| Candle | `[timestamp, open, high, low, close, volume, optional OI]`, `unit` + `interval` | `candle_at`, named OHLC fields, `volume`, `interval` | Decimal raw INR, whole shares. `days,1` maps to `1d`; minute intervals use `m`. Session dates are IST. Daily `official_open` and intraday `interval_open` are distinct; neither becomes a fill quote. |
| Corporate action | ISIN and fixture action metadata | Independent action key and the same ISIN | Integer new shares per old share, stable `action_id`, explicit `effective_at`. Apply a known effective split once per holding, not once per venue. |
| Opening | `ohlc.open` plus separate confirmation of `opening_basis` | `price` with the same required confirmation | Only `official_open` in INR is accepted. `capacity` is a fictional share limit and `comparable` is explicit. A last price is not an opening. |

The local evidence envelope supplies the event ID, positive revision,
publication, receipt and availability. `window(cutoff)` keeps the latest
revision known **strictly before** the aware cutoff. It retains the source,
provider key, calendar version and canonical payload hash separately from
the economic fields. Repeated deliveries of the same event revision keep
the first receipt; changed content under that identity is a conflict.
Missing timing, incompatible payloads, unmatched dated keys and unknown
opening definitions quarantine the window. Inspect `quarantined` before
requesting quotes or a screen. A missing venue history remains a gap.

In the sample, Baywing is dual-listed on 17 December 2026. Its NSE symbol
changes from WING to BAYWING on the 18th; the generic provider key changes
too. BSE is no longer active on the 21st. The 2-for-1 split changes raw
NSE opens of INR 500 and 250 to comparable opens of INR 250 and 250.

**Unresolved for real data:** the envelope, symbol history, issuer mapping,
cost, liquidity, split identifier, effective time, quote definition and
capacity are fixture evidence, not claims about an upstream response.
The request shapes below have been checked against documentation, not
against actual instrument files, live data, or reference prices.
Only integer forward splits are modeled here; dividends, reverse splits,
ISIN replacements and fractional entitlements are not inferred.

#### Market feature dictionary: `market-features.v1`

These are **descriptions of the fictional sample**, not forecasts, orders or
changes to the scanner. Call [market_features](../src/agentic_trading_lab/market_features.py)
on an admitted fictional paper snapshot. Python selects the sample and
aligns dates. DuckDB aggregates the five daily observations in memory with
external access disabled. No operational store, network or model is needed.

For example, from the checkout root in the offline research environment:

```python
import json
from pathlib import Path
from agentic_trading_lab.market_features import market_features
from agentic_trading_lab.market_snapshot import FictionalMarket, read_snapshot
from agentic_trading_lab.research_contracts import ResearchRunRequest

fixture = Path("fixtures/research-to-paper/five-branch-v2.json")
request = ResearchRunRequest.model_validate(json.loads(fixture.read_text())["request"])
snapshot = read_snapshot(request, FictionalMarket(request.session), at=request.cutoff)
features = market_features(snapshot)
print(features.breadth, features.feature_id)
```

**Window and identity.** `sessions` lists the five return end dates through
the previous trading session, not five calendar days. The short December
calendar uses the dated fictional move tape for earlier warm-up sessions.
Only observations known strictly before 09:00 IST on the decision day are
eligible. Retain `version`, `lookback_sessions`, `source_id`, `batch_id`,
`calendar_version`, `cutoff`, `universe` and `snapshot_hash` with the result.
`feature_id` hashes the complete versioned output, including gaps and
exclusions; it is separate from the frozen scanner receipt.

**Sample.** Count each stable security `code` once at the scanner's chosen
`venue`, not once per listing. Keep `industry` as a label. A missing eligible
venue or fewer than five aligned returns excludes the security, with a
reason in `exclusions`. For the chosen venue, use checked daily bars when
supplied; never pad a short series with older moves. Six consecutive opens
give five returns. With no bars, the bundled settled move tape provides
returns but neither a price level nor volume. A missing filing can prevent
an entry without removing a valid price observation from breadth.

Let `r` be the settled open-to-open change in INR on the scanner's INR
10,000 notional divided by 10,000 (before costs). For bars, use the existing
split-adjusted opens and paise-rounded moves. `G` is the product of `1 + r`
over the five sessions. Each benchmark uses those **same five dates**.

| Field | Units and calculation |
| --- | --- |
| `last_open_inr` | Latest completed session's split-adjusted official open in INR, not today's fill price. |
| `last_pct` | Latest return, `100 * r`, in percent. |
| `momentum_5_pct` | Compounded five-session change, `100 * (G - 1)`, in percent. |
| `volatility_5_pct` | Population standard deviation of the five daily percentage returns, not annualized. |
| `volume_shares` | Latest completed session's share count. Multiply earlier counts by each known, effective forward split factor to compare on the same share basis. |
| `relative_volume_5x` | Latest volume divided by the mean of the **preceding** five volumes, in multiples. A zero baseline is unknown; zero latest volume against a positive baseline is `0`. |
| `sector_excess_5_pp`, `market_excess_5_pp` | `100 * (G - benchmark growth)` in percentage points versus the fixture's sector and market series respectively. Not RSI or an inferred industry index. |
| `breadth` | `universe_size` counts distinct sample securities before exclusions. `advancing`, `declining` and `unchanged` count signs of `last_pct` among `eligible` rows. `advancing_pct = 100 * advancing / eligible`, unknown for an empty sample. |

Missing levels, volumes or unmatched benchmarks remain `null` with reasons
in `gaps`; a missing benchmark does not move the window or erase the stock's
own return. In the bundled 17 December example, four of six securities have
usable price changes: two advanced and two declined (50% advancing).
The [hand-worked bar tests](../tests/test_market_snapshot.py) also cover a
2-for-1 split: five prior volumes of 50 become 100 shares each, so a latest
volume of 150 is 1.5 times normal, not three times normal.

#### Fundamental, macro, ownership and event features: `fundamental-event-features.v1`

Call [fundamental_event_features](../src/agentic_trading_lab/fundamental_features.py)
on an admitted fictional paper snapshot together with an optional
`FundamentalMacroPack` (for example
[fundamentals-macro-v1.json](../fixtures/research-to-paper/fundamentals-macro-v1.json))
and an optional `FictionalEvidence` or `EvidenceWindow`. Like `market-features.v1`,
these outputs are shadow descriptions only; they never alter scanner rankings,
risk vetoes or ledger balances, and perform zero network or operational database I/O.

**Unit normalization (deterministic `Decimal` factors before DuckDB aggregation).**
Every accepted metric records both `raw_unit` and `normalized_unit` in
`FeatureProvenance`:

| Domain | Accepted input units | Canonical unit | Rule |
| --- | --- | --- | --- |
| Monetary fundamentals & participant flows | `INR`, `INR_THOUSAND`, `INR_LAKH`, `INR_MILLION`, `INR_CRORE` | `INR_CRORE` | Exact scaling (`10^7 INR = 10^4 thousand = 100 lakh = 10 million = 1 crore`). Non-INR currencies fail closed to quarantine rather than applying spot FX behind the scenes. |
| Hedges, debt/revenue shares, margins, stakes & interest rates | `pct`, `%`, `percent`, `percent_per_annum`, `bps`, `basis_points`, `ratio`, `decimal_fraction` | `pct` | `100 bps = 1 pct`; `0.45 ratio = 45 pct`. Exposure and ownership shares must lie in `[0, 100]`. Interest-rate changes are reported in `bps` (`change_1_bps`, `change_5_bps`). |
| Currency | `INR_per_USD`, `INR/USD`, `paise_per_USD`, `paise/USD` | `INR_per_USD` | Must be strictly positive; `100 paise = 1 INR`. `change_1_pct` requires 2 observations; `change_5_pct` requires 6 observations (5 lags). |
| Commodity | `INR_per_bbl`, `INR_thousand_per_bbl`, `USD_per_bbl`, `cents_per_bbl`, `INR_per_kl`, `INR_lakh_per_kl`, `index_points` | `INR_per_bbl`, `USD_per_bbl`, `INR_per_kl`, or `index_points` | Must be strictly positive. Mixing incompatible canonical units (such as `USD_per_bbl` and `INR_per_bbl`) inside one `series_id` quarantines the series rather than fabricating a return. |

**Announcement surprises (known observations only).**
For an issuer's latest cutoff-eligible `reported` period, if an eligible
`reference` disclosure exists for the same `(issuer, period_end)` with
`reference.available_from < reported.published_at` and `< cutoff`, the surprise
uses `surprise_basis = "pre_announcement_reference"`. Any reference arriving at
or after `reported.published_at` is quarantined (`post_announcement_reference_excluded`)
so post-announcement estimates cannot leak into historical surprises. When no
pre-announcement reference exists and at least two `reported` periods are
eligible before `cutoff`, the surprise compares against the immediately
preceding period (`surprise_basis = "prior_period"`). Both actual and baseline
figures are normalized to `INR_CRORE` or `pct` first; a zero revenue or profit
baseline leaves the percentage surprise `null` (`zero ... surprise baseline` in
`gaps`) while keeping the `INR_CRORE` difference.

**Provenance, cutoff revisions and missingness (`null` vs `0.0`).**
Only verified revisions with `published_at <= received_at <= available_from < cutoff`
and contiguous lineage `1..N` (`supersedes_revision = revision - 1`) qualify.
Exploratory macro rows with only estimated release/receipt times, null holiday
observations, orphan corrections and conflicting duplicate revisions are
recorded in `quarantined`. Disputed reported series or issuer streams fail
closed to `null` rather than silently falling back to an older period.
Market-wide participant flows (`FII_FPI`, `DII`) remain `GLOBAL` in
`participants` (preferring `final` over `provisional` once eligible) and are
never attributed to an issuer's `institutional_stake_pct`. Syndicated news
reprints fold to one story in `news_count_window`.

Undisclosed exposures and stakes remain `null` with explicit `missing ...`
entries in `gaps` — **never `0.0`**. An explicit `0` disclosure (for example,
`Aster Air` reporting `0%` fuel hedge and `0%` promoter pledge) produces `0.0`
with a `provenance` entry and no missingness gap. A disclosed fuel hedge (such
as `Baywing` at `45%`) leaves `fx_hedge_pct = null` (`missing fx_hedge`) when
currency protection is undisclosed.

#### Dated exposure graph and explanation format: `exposure-graph.v1`

[exposure_graph.py](../src/agentic_trading_lab/exposure_graph.py) projects
versioned directed relationships (from a local
[RelationshipPack](../fixtures/research-to-paper/exposure-relationships-v1.json)
or `research_v1.exposure_relationships`) into an in-memory `networkx.MultiDiGraph`
as of an aware `cutoff`, and explains how an `EventShock` propagates to
sectors, companies and `HeldPosition`s via `explain_event_exposure`.

**Two-clock relationship admission and bounded traversal.**
A `RelationshipRevision` enters the active graph only when:
1. **Knowledge time:** `published_at <= received_at <= available_from < cutoff`,
   from a registered fictional source with contiguous revision lineage `1..N`
   and no conflicting payload under `(source_id, event_id, revision)`.
   Supplier links learned at or after `cutoff` remain invisible at earlier
   cutoffs, preserving prior `report_id`s unchanged.
2. **Effective interval:** `effective_from <= session_day` and
   `(effective_until is None or session_day < effective_until)` in IST.

Simple-path traversal starts at `factor:<factor_id>` and explores at most
`max_hops` directed edges (default `2`). Any edge revisiting a node on the
current path (or any structural cycle in the active graph) is recorded in
`suppressed_cycles` rather than followed, guaranteeing termination. One-hop
(`direct`) and two-hop sector links (`sector_channel`) appear in
`direct_and_sector_pathways`; multi-company and `supply_chain` links appear
separately in `indirect_pathways` (`is_indirect = true`). Shared citations
across multiple pathways are deduplicated in `unique_evidence_refs` and bounded
by `max` in `max_pathway_strength` so repeated paths never multiply the same
evidence.

**Explanation format (`ExposureReport` and `CompanyExposure`).**
Every report records `calculation_version` (`exposure-graph.v1`),
`relationship_version`, `feature_versions`, `cutoff`, `snapshot_hash`,
`max_hops`, `shock`, `coverage`, `impacts`, `held_impacts`, `unlinked_codes`,
`suppressed_cycles`, `quarantined`, `unknown_evidence` and
`conflicting_evidence`. Each `CompanyExposure` separates:

- **`observed` (`ObservedMovement`):** Historical settled open-to-open returns
  (`last_pct`, `momentum_5_pct`, `sector_excess_5_pp`) from `market-features.v1`
  prior to `cutoff`, labelled `settled_prior_sessions` (never attributed as an
  effect of the shock).
- **`hypothesis` (`ExposureHypothesis`):** Labelled `hypothesis_not_prediction`,
  combining pathway sign products (`tailwind`, `headwind`, `ambiguous`, or
  `mixed_competing` with `contrary_pathways = true` when opposing paths coexist)
  and Task 5.2 disclosures:
  - **Fuel/commodity cost pathways (`input_cost`):** Qualified strictly by
    `fuel_hedge_pct` (`unhedged_zero` -> `100%` unhedged; `partially_hedged` ->
    `100 - fuel_hedge_pct` unhedged; `null` -> `hedge_status = "unknown"` with
    `missing fuel_hedge` in `unknowns`, never `0%`).
  - **Currency liability pathways (`fx_liability`):** Qualified strictly by
    `fx_hedge_pct` and `fx_debt_share_pct` (`no_fx_debt_disclosed_zero` when FX
    debt share is `0%`; `unknown` when `fx_hedge_pct` is `null`, even if a fuel
    hedge is disclosed).
  - **Commodity revenue pathways (`revenue`):** Reports `revenue_exposure_pct`
    from `commodity_revenue_share_pct` (opposing `tailwind` for an upstream
    producer when oil rises).

#### Experimental market regime, sector rotation and anomaly indicators: `market-conditions.v1`

[market_conditions](../src/agentic_trading_lab/market_regimes.py) computes
descriptive market-condition diagnostics over an admitted fictional paper
snapshot using restricted in-memory DuckDB and Python. Every output carries
`policy_status = "experimental_descriptive_only"` and freezes its exact
`ConditionConfig`. **All thresholds below are experimental research heuristics
for grouping diagnostics, shortlist prioritization and dashboard summaries —
never executable trading rules, entry vetoes or return claims.**

| Indicator group | Declared default windows (`experimental-conditions.v1`) | Experimental classification / thresholds | Missingness & benchmark alignment |
| --- | --- | --- | --- |
| Market regime (`MarketRegime`) | `trend_window_sessions = 5`, `volatility_window_sessions = 5`, `breadth_window_sessions = 5`, `min_breadth_securities = 2` | `volatile` if benchmark daily population std dev `>= 1.50%`; else `rising` if 5-session benchmark trend `>= +1.00%` and mean advancing breadth `>= 55.0%`; else `declining` if trend `<= -1.00%` and mean breadth `<= 45.0%`; else `sideways` (flat trend or breadth divergence). | Incomplete benchmark returns or fewer than `min_breadth_securities` aligned securities return `label = "unknown"`, never guessing bullish or bearish. |
| Sector rotation (`SectorRotationRow`) | `sector_window_sessions = 5` (`current`), `prior_sector_window_sessions = 5` (`prior`, sessions `[-10:-5]`), `rotation_deadband_pp = 0.25` | Compares equal-weighted sector return to the **date-matched** `market` benchmark (`excess_vs_market_pp`), and `rs_momentum_pp = current_excess - prior_excess`: `in_line` (`\|excess\| < 0.25 pp`), `leading` (`excess >= +0.25` and `momentum >= 0`), `weakening` (`excess >= +0.25` and `momentum < 0`), `improving` (`excess <= -0.25` and `momentum > 0`), `lagging` (`excess <= -0.25` and `momentum <= 0`). | Missing matched benchmark dates or a constituent basket change between `prior` and `current` windows yields `rotation_state = "unknown"` rather than comparing mismatched dates or baskets. |
| Security anomalies (`SecurityAnomalyRow`) | `anomaly_baseline_sessions = 10` (strictly preceding sessions `[-11:-1]`), `volume_baseline_sessions = 5` (preceding `[-6:-1]`) | Experimental flags on the latest completed session: `return_shock_up`/`down` (`\|return_zscore\| >= 2.5`), `benchmark_divergence_up`/`down` (`\|last_pct - market_pct\| >= 2.0%`), `volume_surge` (split-adjusted `relative_volume_multiple >= 2.0x`), `range_expansion` (intraday `(high - low) / open` multiple `>= 2.0x`). `severity_ratio` records the maximum threshold multiple (`>= 1.0` iff anomalous). | The latest session is excluded from its own baseline mean/std so a spike cannot dilute its z-score. Zero baseline std, zero prior volume or absent daily bars remain `null` with reasons in `gaps`. |

#### Fictional research coverage by family

The optional [evidence pack](../fixtures/research-to-paper/evidence-v1.json)
is local, fictional and paper-only. Load it with
`FictionalEvidence.model_validate_json`, then call `at(cutoff)` and pass the
result as `evidence` to `FixtureMarket`. Use a timezone-aware cutoff matching
the requested session's 09:00 IST decision. An earlier window remains frozen;
use a separate window to inspect later information. These fixtures do not
install a feed, schedule collection or establish historical coverage.

| Family | One eligible report at 09:00 IST, 17 December 2026 | Boundary |
| --- | --- | --- |
| Filing | Baywing passenger traffic announcement | The correction published at 08:59 but received at 09:05 enters only after 09:05. A headline cannot replace a mandatory filing. |
| News | One fuel-contract story, three publisher references | Link copies by original report ID. Also fold matching headlines after case and whitespace normalization for the same issuer and observation date. No claim of semantic matching. |
| Ownership | Fictional fund stake of 4.25% at quarter end | A holding is a dated disclosure, not evidence of a trade today. |
| Participant | Provisional market-wide FII/FPI net flow of INR 1,850 crore | The final INR 1,810 crore figure arriving exactly at 09:00 is excluded then. Both versions stay `GLOBAL`, never issuer purchases. |
| Economic | Fictional FX reference of 82.4 INR/USD | The 82.6 correction is first usable after 11:30. A null observation is not a zero or a carry-forward. |

`EvidenceWindow.coverage` counts distinct eligible reports, not deliveries.
`reports` retains the source IDs, event IDs, payload hashes, dates and
revision lineage of the selected publications. The scanner folds the
publications into one citation with alternate source references. Repeated
deliveries keep the first receipt. Conflicting revisions are quarantined
and flagged in the snapshot exceptions. The established four-family
manifest still reports partial sample coverage; news is not an additional
vote on a company's eligibility.

Only the [fixed fictional source/family pairs](../src/agentic_trading_lab/evidence_records.py)
can supply reports. An unknown pair produces a missing-coverage suggestion
only. Suggestions contain a family and a label, not a URL, credentials,
approval or an enable switch. They cannot change the source list, grant
rights, dispatch a request or count toward coverage.

#### Unified eight-group source registry (`readiness.py` — `DAT-001`)

`SOURCE_REGISTRY` and `SOURCE_GROUPS` in
[`readiness.py`](../src/agentic_trading_lab/readiness.py) map all eight
market, company, participant, and macro groups across four families to frozen
`SourceRegistryEntry` records:

| Group (`group`) | Family (`family`) | Candidate `source_id` entries (`adapter_state="candidate"`) | Enabled local fixtures (`adapter_state="enabled_fixture"`) |
| --- | --- | --- | --- |
| `prices` | `market` | `angel-one`, `upstox-analytics` | `upstox-shaped-v1`, `generic-v1` |
| `listing_lifecycle` | `market` | `upstox-analytics`, `nse-listing-directory`, `bse-scrip-master` | `upstox-shaped-v1`, `generic-v1` |
| `financials` | `company` | `nse-xbrl-financials`, `bse-xbrl-financials` | _(none in acquisition preview)_ |
| `announcements_news` | `company` | `bse-corporate-announcements`, `nse-corporate-announcements`, `licensed-news-wire` | `fixture-exchange`, `fixture-wire`, `fixture-daily`, `fixture-report` |
| `ownership` | `company` | `nse-shareholding-pattern`, `bse-shareholding-pattern` | `fixture-exchange` |
| `flows` | `participants` | `nsdl-fpi-flows`, `exchange-provisional-flows` | `fixture-flows` |
| `domestic_macro` | `macro` | `rbi-dbie`, `fbil-reference-rates`, `mospi-macro-releases` | `fixture-statistics` |
| `global_macro` | `macro` | `fed-board-h10-h15`, `us-eia-petroleum` | `fixture-statistics` |

Each `SourceRegistryEntry` is an immutable (`frozen=True`, `extra="forbid"`)
contract declaring:
- `source_id`, `label`, `family`, `groups`, `adapter_state` (`candidate` vs.
  `enabled_fixture`), `adapter_version`, and `data_class` (`historical` vs.
  `fictional`).
- `access_method` (`authenticated_rest_post`, `authenticated_rest_get`,
  `public_https_json_csv`, `public_https_xbrl`, `licensed_feed_unconfigured`,
  or `local_fixture_json`), `cadence`, and optional `expected_cadence_seconds`.
- `rights` (`permitted_uses`, `prohibited_uses` always including `live_orders`,
  `permitted_destinations`, `requires_authorization`, `summary`) and mirrored
  top-level `permitted_uses`. Candidate sources carry `permitted_uses=()` in
  the static registry until an owner grant is recorded in
  `research_v1.source_authorizations`, and never pre-authorize `external_model`
  destinations.
- `retention`, upstream `dependencies`, and non-empty `unknowns` explicitly
  documenting unverified coverage, licensing, or operational gaps.

Querying `source_inventory()` or `GET /market/v2/sources` returns all eight
typed group descriptors alongside matched local `readiness_observations`
continuity with **zero** outbound network probes and **zero** database writes.

#### Fictional event journal

The [journal](../src/agentic_trading_lab/event_journal.py) accepts manually
supplied examples only. It does not collect data, schedule work, execute
orders or write paper balances. Use `append_event(conn, scope, event)` and
`read_window(conn, scope, cutoff)` on an isolated research database.

- `ReplayScope` separates `experiment_id`, `book_id`, `replay_id` and
  `calendar_version`. The book ID is a label, not a request to create a book.
- A `market-event.v1` envelope carries `data_class: fictional`, `observed_at`,
  distinct sorted `affected_ids` and a typed `payload`: a registered evidence
  revision or a normalized market observation. Market observations retain
  their raw payload hash and must match the calendar and identify the ISIN.
  Participant flows affect `GLOBAL` only.
- The stable journal ID hashes the version, scope, publisher, source event ID
  and revision. A separate content hash covers the normalized envelope except
  receipt and availability. A retry keeps the first accepted receipt. A new
  hash under the same ID preserves both variants and quarantines that revision
  and its successors. Uncontested syndicated copies retain their publisher
  references but count as one report. Check `quarantined` and evidence
  exceptions alongside coverage.
- Corrections use the next revision of the same source event and subject;
  evidence names its predecessor in `supersedes_revision`. A gap or change
  of subject withholds the stream from current results rather than silently
  using an old value. The window retains all visible versions in `history`.

Use timezone-aware instants, stored in UTC and shown in IST. Require
`observed_at <= published_at <= received_at <= available_from < cutoff`.
Database `recorded_at` is wall time, not simulated availability. A split
announcement can appear in history before the split takes effect; apply it
only after its effective time. A price cannot be published before the open.

For example, at 09:00 IST the 08:45 oil report is visible but the 09:00
update is not. At 11:30 the update is visible; at 11:31 the 11:30 correction
is visible. The `snapshot_id` hashes the scope, cutoff and ordered visible
history. Later availability cannot change the morning snapshot. A fresh
query is not a saved decision: use a separate replay ID for backfilled
scenarios and retain the original inputs for any saved assessment.

#### Connected research: fictional issuer disclosure

`disclosure-research.v1` uses a fictional Baywing passenger growth filing
on 17 December 2026. The 09:00 IST assessment cites the 08:45 guidance
(+8%). The 09:00 update (+5%) first qualifies at 09:01. The 11:30
correction (-3%) contradicts the previous guidance at 11:31. Each window
links the selected journal revision and content hash to a separate advisory.
The morning specialist packet stays frozen. Later windows apply a fixed
sign rule to this registered format, not a new AI reading. The interpretation
concerns company guidance, not sector performance or a share-price forecast.
Disputed revisions block publication; retries reuse the saved assessment.

#### Connected research: fictional oil comparison

`oil-research.v1` is separate from the manual `oil-fx.v1` replay. On
17 December 2026 the registered oil index reference is 100 points, observed
at 08:25 IST and available at 08:30. Use the eligible journal revision for
the 08:40 observation. Calculate `(observation - reference) * 100 / reference`
with decimal values. A correction replaces the observation, not the reference.

| Cutoff (IST) | Latest eligible release | Change | Exposure input |
| --- | --- | --- | --- |
| 09:00 | 08:45, revision 1: 107.5 | +7.5% | Up, magnitude 7.5% |
| 09:01 | 09:00, revision 2: 100 | 0% | No change; no directional shock |
| 11:31 | 11:30, revision 3: 95 | -5% | Down, magnitude 5% |

An arrival exactly at the cutoff waits for a later window. Missing,
quarantined or mismatched evidence blocks the comparison; never substitute
an older revision or a different reference. The [comparison](../src/agentic_trading_lab/event_research.py)
retains the journal snapshot ID and both source events, including revision,
hash and timing. This calculation alone does not start research or a paper trade.

#### Manual event queue and recovery

Use the [queue](../src/agentic_trading_lab/event_queue.py) only on an isolated
fictional store. There is no startup job, timer or automatic replay. For a
manual step, use `EventQueue(ingest_database, scope)` and call
`submit(event, WorkSpec(cutoff=cutoff, kind="impact", rule_version="v1"))`.
Use `kind="risk"` for held-risk work. Submit through the queue rather than
writing the journal first: the delivery and eligible work commit together.

- `JournalOnly` retains an ineligible delivery for audit without dispatch.
  For example, resubmit an exact-cutoff observation at a later eligible step.
  `Progress` includes the work ID, state, attempts, last error and saved report.
  The work snapshot covers **one** eligible event, its first receipt, replay
  scope and UTC cutoff, not the whole journal window. The kind and rule
  version distinguish work on that snapshot.
- Up to 21 ready or leased items share the database, at most 20 of them
  impact items. `QueueFull` is retryable and includes the backlog; the
  rejected submission rolls back. Drain work and retry the same input.
  An existing job needs no free slot. Use a separate reader connection for
  `backlog()` (total active rows) and `status(work_id)` (scoped result).
  Neither read starts work or reclaims leases.
- `await queue.consume(analyze)` runs one page of up to two async callbacks,
  risk first within the scope. At most two valid leases can coexist across
  consumers. The callback receives materialized `Work` with no open database
  transaction. It must be side-effect-free and return a nonempty fictional
  report of at most 4,096 characters. It must not post orders or ledger events.
- Raise `RetryAnalysis` for a transient failure. The next manual claims may
  retry after one and then two seconds. A crash, timeout or cancellation
  leaves the lease to expire (at most 30 seconds). A subsequent claim
  reclaims abandoned work. Three attempts or the original two-minute wall
  deadline exhaust the job; a restart does not replenish either allowance.
  Inspect `failed` and `last_error` rather than deleting or resetting rows.
- Publication checks the lease, attempt, control generation, deadline and
  eligible snapshot. A changed input fails closed. Saving the report and
  marking it `published` are one database update. After a lost reply, look
  up the original work ID in the same scope; a published row is the receipt.
  Continue with another manual page only for unfinished work. A callback
  interrupted **before** commit may run again; its report can commit only once.

#### Broker-neutral historical candles (DAT-001 / DAT-002)

Use [HistoricalCandleCollector](../src/agentic_trading_lab/historical_market.py)
for an individual historical candle range. Select the broker explicitly for
each source. The transport is injected; the collector neither logs in nor
selects an alternate account on failure. Example Python call with an already
validated instrument mapping and a test transport:

```python
from agentic_trading_lab.historical_market import HistoricalCandleCollector

collector = HistoricalCandleCollector(
    policy, broker="angel-one", send=send, check_grant=check_grant, evidence=evidence,
)
bars = collector.fetch_candles(
    symbol_token, code=code, venue="NSE", isin=isin, interval="5m",
    start_date="2026-02-01", end_date="2026-02-28",
)
```

`send(method, path, body)` returns the decoded broker envelope, not a response
object. It must be bound to that provider's approved origin, authentication,
timeouts and rate limits. `check_grant()` must raise on missing or revoked
rights for the exact source and request. Both adapters use the same OHLCV
checks, IST session bounds, UTC timestamps and Parquet bar fields. An empty
response is not evidence of complete coverage.

| Broker | Instrument and request | Independent evidence key |
| --- | --- | --- |
| `upstox` | `NSE_EQ\|<ISIN>` or `BSE_EQ\|<ISIN>`; V3 GET with inclusive dates | Original V3 instrument key, unchanged |
| `angel-one` | Numeric `symboltoken` plus NSE or BSE; SmartAPI historical POST with local `fromdate` and `todate` | `<venue>:<ISIN>:<symboltoken>` |

For each raw candle use `market_evidence_key("candle:" + interval, key, row,
broker=broker)` with the corresponding key above. Never infer publication
or receipt from bar time, treat an interval open as an official daily open,
or reuse a different provider's grant. Angel One requires a separate
`angel-one` source policy. Verify token-to-ISIN mappings for the venue and
date independently; SmartAPI candle arrays do not establish identity.
The adapter uses a conservative local 30-day window and supports `1m`,
`3m`, `5m`, `10m`, `15m`, `30m`, `60m`/`1h` and `1d` request shapes.

**Verification boundary:** The [official Angel One SDK](https://github.com/angel-one/smartapi-python/blob/main/SmartApi/smartConnect.py)
defines `POST /rest/secure/angelbroking/historical/v1/getCandleData` on
`https://apiconnect.angelone.in`. Its [example](https://github.com/angel-one/smartapi-python#usage)
shows an app API key and an authenticated session; the API key alone is
not a session. Keep all credentials outside the repository, input JSON and
logs. No Angel login, live transport, streaming or orders are enabled here.
Only fictional responses have been exercised. Confirm entitlements, storage
and simulation rights, actual intervals, limits, timestamps and volume units
before a separate authorized integration. The existing `ingest-market bars`
command still builds a complete Upstox batch (including instrument metadata,
corporate actions and opening captures); it rejects `angel-one` policies or
non-Upstox `broker` values rather than silently substituting Upstox.

#### Explicit candle source selection, dated token/ISIN mapping, and switch overlap (`DAT-001` / `DAT-003` — Task 2.5)

For historical candle collection across Angel One SmartAPI (`angel-one` first)
and Upstox V3 (`upstox-analytics` alternative), use `CandleSourceSelection`,
`DatedInstrumentBinding`, `InstrumentMappingBook`, `collect_selected_candles()`,
and `reconcile_provider_switch()` in
[`historical_market.py`](../src/agentic_trading_lab/historical_market.py):

| Capability / Boundary | `angel-one` (`broker="angel-one"`) | `upstox-analytics` (`broker="upstox"`) |
| --- | --- | --- |
| Registered `source_id` | Must equal `angel-one` (`SOURCE_REGISTRY`) | Must equal `upstox-analytics` (`SOURCE_REGISTRY`) |
| Dated identity binding | `DatedInstrumentBinding` maps `(venue, numeric symboltoken, [valid_from, valid_until))` to `ISIN`, `volume_unit="shares"`, `price_basis="raw_unadjusted"`, and verified `corporate_actions_status` | `DatedInstrumentBinding` maps `(venue, '<VENUE>_EQ\|<ISIN>', [valid_from, valid_until))` to `ISIN`, `volume_unit="shares"`, `price_basis="raw_unadjusted"`, and verified `corporate_actions_status` |
| Supported operations | Historical cash-equity OHLCV candles (`1m`, `3m`, `5m`, `10m`, `15m`, `30m`, `60m`/`1h`, `1d`) with mid-window token rotation and verified split factors | Historical cash-equity OHLCV candles via `collect_selected_candles()` **plus** full Parquet batch assembly (`instruments`, `corporate_actions`, `openings`, `bars`) via `UpstoxAnalyticsCollector` / `ingest-market bars` |
| Unsupported operations (fail closed) | Full `ingest-market bars` batch assembly (no SmartAPI instrument/ISIN master, split endpoint, or official-open quote endpoint wired), WebSocket streaming, live login, automatic failover, and any order/GTT endpoint | WebSocket streaming, automatic failover to/from Angel One, unverified non-split corporate actions, and any order/portfolio mutation scope |

- **Ambiguity & missing-data rejection:** `InstrumentMappingBook` rejects
  overlapping ISIN bindings, overlapping `symboltoken` or trading-symbol
  collisions across ISINs, uncovered trading sessions, and missing corporate
  action lists (`corporate_actions_status="verified_splits"` with empty actions)
  before calling transport.
- **Separate cursors & explicit switch reconciliation:** Each run produces an
  immutable `CandleCollectionCursor` scoped to `(broker, source_id, batch_id,
  authorization_id, venue, isin, interval)` and records undelivered sessions in
  `missing_sessions` rather than synthesizing zero prices. On an explicit
  operator switch, `reconcile_provider_switch(primary, alternate)` requires a
  new `source_id`, `batch_id`, and `authorization_id` on the identical `(venue,
  isin, interval)` (never joining by symbol alone), verifies exact INR OHLCV and
  `corporate_action_factor` across overlapping sessions (`status="reconciled"`),
  and quarantines any price/volume/action conflict (`status="quarantined_conflict"`,
  `admitted=False`) or zero-overlap pair (`status="unverified_no_overlap"`,
  `admitted=False`).

#### Multi-source permission intersection & snapshot quality reporting (`DAT-003` — Task 2.3)

When combining disclosures, macro releases, participant flows, and market bars
across independent sources, `intersect_source_policies()` and
`assemble_multi_source_snapshot()` in
[`market_snapshot.py`](../src/agentic_trading_lab/market_snapshot.py) together
with `assemble_ingested_evidence()` in
[`indian_ingestion.py`](../src/agentic_trading_lab/indian_ingestion.py) enforce:

1. **Strict rights & destination intersection:**
   - Every constituent source retains its individual `ConstituentSourceGrant`
     (`source_id`, `batch_id`, `authorization_id`, `revision_digest`,
     `permitted_uses`, `prohibited_uses`, `permitted_destinations`,
     `last_receipt_at`, `max_age_seconds`).
   - Combined `permitted_uses` is the strict intersection of `(permitted_uses -
     prohibited_uses)` across all constituent sources; combined
     `prohibited_uses` is their union; combined `permitted_destinations` is the
     strict intersection of each grant **and** its source policy; and
     `expires_at` is the earliest constituent expiry. A legacy policy without
     a destination list does not expand a grant. An explicit empty list or
     one without `local` blocks assembly. External destinations are exact
     destination digests, not model names or wildcard permissions.
   - The screen hash includes the combined permission and revision digest.
     The frozen manifest retains the allowed destinations and individual
     source/batch/authorization/revision references. Before sending to either
     reader tier, the worker checks the requested destination and the current
     local and destination-specific database grants for every constituent,
     in addition to the combined screen and passage grants. A later revocation
     blocks new calls without rewriting the saved snapshot.
   - Including **even one local-only source** (`permitted_destinations=("local",)`
     or missing/prohibiting `external_model`) restricts the combined snapshot to
     local deterministic analysis only and blocks external dispatch to
     OmniRoute/VIO (`ValidationError` / `ReaderPermissionError`) while pinning
     every constituent `revision_digest`.
2. **Staleness, conflict, future & exact-cutoff (`09:00:00 IST`) gates:**
   - Constituent sources whose `last_receipt_at` age meets or exceeds
     `max_age_seconds`, conflicting duplicate revisions, future receipts
     (`> at`), or declared holidays overlapping trading sessions fail closed.
   - Records with `available_from == cutoff` (for example `09:00:00 IST` sharp)
     or `available_from > cutoff` are strictly excluded from the window, keeping
     the latest pre-cutoff revision active.
3. **Structured quality reporting (`SnapshotQualityReport` / `MultiSourceIngestionReport`):**
   - Distinguishes `holiday_non_sessions` (exchange holidays and non-session
     weekdays, never misclassified as missing-price failures),
     `delayed_deliveries` and `max_delivery_delay_seconds` (`available_from >
     published_at`), `superseded_corrections`, `exact_cutoff_excluded`,
     `future_excluded`, `prices_available`, and `trade_screening_blocked`
     (admitting pre-cutoff disclosures on unpriced `research_only` snapshots
     while blocking trade screening).

To support another provider, implement `CandleAdapter` with a distinct
version, source validation, range mapping and envelope parsing. Register it
in `_CANDLE_ADAPTERS` and test matching economics, distinct provenance,
denial and retry behavior in [test_indian_ingestion.py](../tests/test_indian_ingestion.py).

#### Upstox request contracts and offline verification

**One-session diagnostic (not a trade or an authentication certificate).**
In a worker built from this checkout, preview the exact request without a
database connection, token read or network call:

```sh
agentic-lab ingest-market upstox-check --venue NSE --isin "$ISIN" \
  --session "$SESSION" --batch-id "$BATCH" --authorization-id "$AUTH_ID"
```

Add `--report-html <new-local-path.html>` to save a standalone read-only
diagnostic alongside the JSON output. Preview reports say `not_tested`. A
successful delivery report contains metadata only, not prices or proof of
authentication. Errors go to stderr; use a fresh path for each attempt.
Keep the report outside Git. This does not update the investor dashboard.

Use `NSE` or `BSE`, a separately verified equity ISIN and a past IST session
(`YYYY-MM-DD`). The preview prints `delivery: not_tested` and a request digest.
Only in a separately authorized environment, the owner must independently
approve the `upstox-analytics` authorization and exact request digest for the
batch (`paper`, `local`) in an isolated research database. Set
`RESEARCH_INGEST_URL` to its Unix socket connection and `UPSTOX_TOKEN_FILE`
to the individual read-only Analytics Token mount. An explicit `--token-path`
takes precedence for both this command and `bars`. Never supply the token value
in command arguments or stdin.

Adding `--confirm-fetch` requests exactly one daily candle from the pinned
Upstox origin. The worker checks grants before token access and again before
reporting. Success reports `delivery: validated`, timestamps, venue, ISIN,
batch and a payload evidence key, **not prices or credentials**. An endpoint
may answer without validating a bearer token; this does not prove token
identity, trading eligibility or an official opening. HTTP denial, rate limit,
redirect, malformed or missing data, duplicate bars, incorrect session and
invalid OHLCV stop the command with exit 2. No fallback, AI call, storage or
dashboard publication occurs. Full Parquet ingestion still requires independent
timing, identity and opening evidence as described below.

Checked against public developer documentation on 20 December 2026.
**All four routes remain unverified against the provider.** The tests use
fictional payloads with `httpx.MockTransport`; no account, token, data file
or live market access is evidence of acceptance here.

| Published GET | What the collector checks | Still unverified |
| --- | --- | --- |
| [Instrument files](https://upstox.com/developer/api-documentation/instruments/) | `assets.upstox.com/market-quote/instruments/exchange/{NSE,BSE}.json.gz`, no bearer header. Decode gzip or HTTP-decoded JSON arrays; select supported cash segments and `EQ`, `A`, `B` series. Check exchange, segment, ISIN and instrument key agree. | Exchange coverage, other series, suspensions and historical listing periods. A current master is not a historical universe. |
| [Historical candles V3](https://upstox.com/developer/api-documentation/v3/get-historical-candle-data/) | `/v3/historical-candle/{encoded_key}/{unit}/{interval}/{to_date}/{from_date}`. Both dates included, in that order. Validate `data.candles` arrays, IST session, OHLC range and volume. | Actual account entitlements, timestamp alignment, adjustments, reference prices and gaps. |
| [Corporate actions](https://upstox.com/developer/api-documentation/get-corporate-actions/) | `/v2/fundamentals/{isin}/corporate-actions` once per ISIN. Reconcile split `expiry_date` with the local effective date. Share the same event ID across venues. | Ratio direction and time of effect are not established by an ex-date. Unknown actions, dividends, bonuses, rights, reverse or fractional splits stop this adapter rather than becoming guessed factors. |
| [OHLC quotes V3](https://upstox.com/developer/api-documentation/get-market-quote-ohlc-v3/) | `/v3/market-quote/ohlc?instrument_key=...&interval=1d`, at most 500 keys per request. Use `instrument_token`, not the display key. Check `live_ohlc.ts` (milliseconds) against the IST session. Only a separately confirmed `live_ohlc.open` qualifies. | Official open semantics, publication latency, comparability and executable capacity. Neither last price, previous OHLC, volume nor a historical candle proves a fill. |

The `bars` stdin specification includes `evidence`, an independently supplied
map covered by the owner's digest of the whole request. Keys are computed by
`market_evidence_key(kind, instrument, payload)` in
[historical_market.py](../src/agentic_trading_lab/historical_market.py).
The payload is one original JSON entry, not the response envelope. All entries
require aware `published_at` and `received_at` times. A later `available_from`
can delay use further. A missing or inconsistent match blocks publication.
The map binds supplied evidence; it does not independently certify its truth.

| Kind | Instrument / payload | Additional evidence |
| --- | --- | --- |
| `listing` | Instrument key / master row | `industry`, `valid_from`, optional `valid_until`, internal `code`, issuer, cost, liquidity and suspension status |
| `candle:1d`, `candle:15m`, etc. | Instrument key / candle array | Positive integer `revision`; daily `opening_basis=official_open` |
| `split` | ISIN / corporate-action event | `action_id`, `revision`, `effective_at`, `ratio_basis` (`new:old` or `old:new`) |
| `opening` | Instrument key / quote object | `opening_basis=official_open`, integer `capacity`, boolean `comparable` |

V3 OHLC has no historical `session` query. For a past `opening_sessions`
date supply `opening_captures[YYYY-MM-DD]` with the archived V3 response
and the corresponding evidence. No request substitutes today's quote.
See [fictional examples](../tests/upstox_fixtures.py).

Minute intervals `1m` through `300m` and hours `1h` through `5h` start
in January 2022; daily `1d` starts in January 2000. `60m` stays `minutes/60`,
not `hours/1`. Use the shorter of one calendar month and 30 days through
15 minutes, three months and 90 days for longer intraday intervals, or
ten years and 3,650 days for daily bars. Weekly/monthly bars are not
implemented. The [standard limits](https://upstox.com/developer/api-documentation/rate-limiting/)
are enforced together per limiter; share the limiter between collectors.
HTTP 429 stops the attempt. Wait for the applicable limit to reset.

When library resume is enabled, an interrupted request leaves only completed,
checksummed candle windows in staging. Restart with the same authorized
source, batch, API origin and windows. Cached data is checked again against
permissions and evidence; a checksum mismatch stops the batch. Only files
used in the successful attempt are removed. The CLI keeps staging disabled.
These tests do not verify live rate enforcement, a real historical pilot,
or storage recovery across a host failure.

#### Deterministic Indian market and filing ingestion

The Phase 2 collectors ([historical_market.py](../src/agentic_trading_lab/historical_market.py)
and [indian_ingestion.py](../src/agentic_trading_lab/indian_ingestion.py))
gather and stamp four source families before `09:00 IST` without LLM involvement:

1. **Local Parquet layout (`data/market/<batch_id>/`):** `UpstoxAnalyticsCollector`
   enforces Upstox sliding-window limits (`50/s`, `500/min`, `2,000/30 min`),
   splits candle windows (`<= 30` days for `1m`–`15m`, `<= 90` days for longer intraday bars,
   `<= 3,650` days for `1d`), rejects any order/portfolio scope or URL segment
   before opening a socket, and writes atomic Parquet files (`instruments.parquet`,
   `bars.parquet`, `splits.parquet`, `notices.parquet`, `releases.parquet`,
   `openings.parquet`) plus a SHA-256 `manifest.json` read by DuckDB-backed
   `HistoricalMarket` (`MarketSnapshotPort`).
2. **Licensing & prohibited-feed gate:** `SourcePolicy` requires
   `data_class="historical"` with a matching `authorization_id` in
   `research_v1.source_authorizations` and explicit `"paper"` permission. Any
   `prohibited_uses` containing `"virtual_trading_prohibited"` (e.g. retail
   feeds whose terms forbid virtual/paper trading) or expired `expires_at`
   halts before reading token files.
3. **Corporate, ownership, deal & surveillance disclosures:**
   `ExchangeDisclosureCollector` normalizes NSE/BSE corporate announcements,
   safe-parsed XBRL financials, shareholding & promoter-pledge disclosures
   (`granularity="ownership_disclosure"`), Bulk/Block/SAST deals
   (`granularity="bulk_block_deal"` / `"sast_disclosure"` with structured
   `PurchaseDisclosure` JSON), and ASM/GSM circulars
   (`granularity="surveillance_circular"`), stamping `available_from = max(published_at + delay, received_at)`
   so a `09:05 IST` filing is saved for subsequent sessions while remaining
   strictly excluded at `09:00 IST` on the same morning.
4. **Participant flows & macro releases:** `ParticipantFlowCollector` writes
   NSDL/exchange FII/FPI & DII provisional/final aggregates strictly under
   `issuer_id="GLOBAL"` and `granularity="exchange_aggregate"` (preventing
   single-stock attribution). `MacroReleaseCollector` separates `observation_date`
   from `published_at`/`available_from` across RBI DBIE, FBIL, direct Federal
   Reserve, and US EIA feeds, leaves holiday values `null` (never forward-filled),
   and rejects intermediary FRED series when model training rights are required.

#### Ingestion permission matrix

All `ingest-market` commands require `RESEARCH_INGEST_URL` on the isolated
Unix socket. The database owner records the actual source, data class, terms
digest, permitted and prohibited uses and expiry in `research_v1.source_authorizations`.
For `bars` and `evidence`, the stdin `source_policy` and `terms_sha256` must
match those terms. `macro-csv` requires `--authorization-id` for
`fed-board-h10-h15`; it does not infer rights from the feed name.

The owner separately inserts one `research_v1.ingestion_grants` record per
`authorization_id`, `batch_id`, `revision_sha256`, `purpose` and `destination`.
Use the project's `market_digest` on the inputs below, not a hash of arbitrary
JSON formatting. Review exact normalized inputs independently; include stable
receipt times so repeated imports identify the same revisions.

| Requested operation | Purpose / destination | Required revision |
| --- | --- | --- |
| Collect bars into local storage | `paper` / `local` | `market_digest({"bars": spec})` using the complete parsed stdin request, including any endpoint override |
| Verify local Parquet | `paper` / `local` | `market_digest({"verify": manifest})` using the complete saved manifest, including file checksums |
| Open a macro CSV | `paper` / `local` | `market_digest({"macro-csv": [resolved_absolute_path, start_date, end_date]})` using the worker path and ISO date strings |
| Store evidence, notices or releases, or compute in-process test vectors | `paper` / `local` | Each normalized `IngestedDocument.revision_digest()` including its scope, timestamps and actual passages; also required after CSV parsing |
| Send passages via HTTP (`--embed-from-env`) | `external_model` / `HttpEmbeddingAdapter.destination` **in addition to** local rights | The same digest for **each** document, bound to `market_digest((base_url, model_id, vector_version, dimensions))` |

HTTP embeddings require the [runtime OmniRoute configuration](../DEPLOYMENT.md#supervised-test-project-opt-in-not-an-upgrade),
including a matching `OMNIROUTE_EMBEDDING_MODEL`, dedicated read-only
`EMBEDDING_API_KEY_FILE` and `EMBEDDING_VECTOR_VERSION`. Inline credentials
are rejected; dimensions default to 1024. Changing endpoint, model,
version or dimensions changes the destination. Use a new vector version for
a changed space. No reader credentials, local-mode label or model flag can
substitute for approval. Local paper rights do not grant training, external
research, redistribution or orders.

Check time is current UTC, not the historical session cutoff. Source and
grant expiry are exclusive. To withdraw an approval, the owner appends its
`grant_id` to `research_v1.ingestion_revocations`; denial starts at `revoked_at`.
Use a new authorization ID for renewed terms. Missing, conflicting, prohibited,
expired or revoked rights block the whole requested batch. A separately
permitted local import can be requested without embedding. The CLI rechecks
bars before requests and publication, without staged resume. Evidence
collectors return in-memory results; the writer checks every revision before
embedding and again before committing. Optional Parquet merges follow a
successful database write and require a matching batch policy. These are
separate stores, not a distributed transaction. A revocation during a request
can prevent storage but cannot recall already transmitted text.

#### Research permissions and denial reasons

The market manifest limits possible uses. It cannot authorize a passage,
prior case, reviewed lesson or follow-up question. Each frozen excerpt keeps
its source, batch, origin, revision, content hash and rights. Prior cases use
their original manifest. A book review is not consent to send text elsewhere.
Local fictional notes and lessons remain local-only.

| Result | Reason and next step |
| --- | --- |
| Historical document absent from local results | It needs the exact normalized revision's current `paper` / `local` grant, as well as the existing role, scope and time checks. Legacy rows without the digest are ineligible. Revoking a correction does not restore an older version. |
| Wrong vector space | Specify the registered query `vector_model_id` and `vector_version` together. An unknown version, missing vector for a selected space, model mismatch (even with equal dimensions), or wrong length fails before ranking. There is no retry using synthetic vectors or text alone. Explicit local text-only search remains available. |
| Missing provenance or conflicting permissions | Each question intersects uses across its inputs, including lessons and open questions. One restricted input blocks the entire external investigation before any specialist sends data. Old checkpoints can replay locally but cannot authorize a new send. |
| Missing, expired or revoked reader grant | The owner must independently authorize the exact revisions for the selected route and model. An ingestion, embedding or different model grant is not enough. Changing text also invalidates the approval. |
| Reader required but unavailable | The worker does not replace an explicitly requested external reader with a local one. A separately permitted local investigation is a separate request. |

For offline rehearsals the owner fixture uses the existing grant registry:
`purpose=external_model`, `destination=market_digest(("research-reader-v1",
route_class, base_url, model_id))`. `Question.reader_inputs()` identifies
the subject's screen revision and each excerpt revision. The latter includes
the frozen source, actual content, citation and any vector model/version,
not search ranks. Historical grants must match the source authorization ID.
The reader checks every branch together, then rechecks the relevant inputs
before each send or focused retry. No database transaction spans an HTTP
call. Revocation cannot recall a message already sent. This procedure does
not enable a provider or change the offline-only scenario gate.

### 2. Define a forecast, not a trading instruction

At 09:00 IST on regular session **D**, predict the probability that the next
eligible session's official opening price will exceed today's opening price:
`y_D = 1[open(D+1) > open(D)]`. Both prices are unknown. Exclude or explicitly
adjust non-comparable corporate-action pairs under a rule fixed in advance.
Do not turn an absent open into a loss. A label becomes available only when
both valid prices have arrived. At **09:00 on D+1**, that morning's open is
still unknown, so yesterday's forecast cannot yet be a training example.

| Test in order | What it contributes |
| --- | --- |
| Historical frequency | Fraction of eligible prior labels that rose. The minimum probability benchmark. |
| Logistic regression (scikit-learn) | Learns a weighted combination of past 1/5/20-session returns, trailing volatility, volume relative to its prior average and sector-relative strength. Converts the score to a probability. |
| One new input family at a time | Dated earnings surprises and filings; RBI/Fed announcements, INR, oil, yields, global closes; licensed news or policy events. Compare on the same instruments and dates. A US close is eligible only after publication and receipt in Indian time. |
| Memory experiment | Retrieve similar **settled** cases in PostgreSQL, including errors and skips. Compare with and without prior mean forecast error and sample count. Markdown records evidence and objections; NetworkX can suggest dated sector links, not causal facts. |
| LightGBM challenger | Trees can learn interactions such as rising oil combined with a weaker rupee. Compare against the simpler model with the same evidence and costs. Keep the simpler model when improvement is uncertain. |

No local language model is needed. Optional approved retrieval-assisted text
analysis should return event type, timestamp, source ID and uncertainty, not
prices or orders. Do not let a modern model's knowledge of later events leak
into historical features. Keep such analysis forward-only if this cannot be ruled out.

#### Pre-decision rule

For the [fictional pre-decision build](../DEPLOYMENT.md#pre-decision-research)
the question is **“Do we have enough checked evidence to consider a new
position?”**, not “How many models voted to buy?” The simulated analyst
and critic read the same underlying observations. Their agreement is not
independent confirmation.

| Stage | What this lab requires |
| --- | --- |
| Eligibility | Screen all known listings. Keep exclusions, but choose no winner. Filter dated facts before resolving corrections. |
| Recall | Use only earlier comparable, settled observations, including skips and counterexamples. An empty first lookup is valid. A failed database lookup is not an empty lookup. |
| Research | Require an eligible filing per candidate, the approved global scenario note, numerical estimates for each candidate and complete role-specific citations. Expose conflicting directions to the critic. |
| Selection | Only after coverage passes, rank by mean fictional change less costs. Keep the existing cash, issuer, single-name and exposure rules. Recheck the actual book before planning a purchase. |
| Failure | Missing or invalid required research blocks **new entries**. Preserve the holding and allow normal exit processing. Storage errors abort the checkpoint. A 09:00 plan is never a fill. |
| Evaluation | Score past forecasts only when their outcomes are known. Compare alternative rules later on unseen sessions, including no-trades, costs, turnover and drawdown. Never promote on these fixtures. |

Coverage is a conservative engineering choice for this controlled
exercise. It checks provenance, not whether the economic claims are true.
The 20 observations, INR 10,000 notional and INR 15 buffer are inherited
test inputs, not estimates of what an investor should use. No improvement
in returns is implied.

**Regression baseline.** In the pinned worker, run
`python -B -m unittest discover -s tests -k portable_baseline -k isolated_postgres_baseline`.
The scanner check hashes one canonical JSON array of 27 decisions in
session, market (BOTH, NSE, BSE) and policy (standard, issuer-cap,
low-cash) order. The book check replays the three simulated roles in
memory against nine eight-step histories captured via the portfolio API
on a disposable PostgreSQL instance. It uses `fictional-run` for scored
reviews and omits only the raw numeric estimates from the comparison
to avoid solver precision differences. Cited forecasts, audit stages,
balances, fees, holdings and fills remain in scope. This is not a live
database, provider or MLflow connectivity test. Keep new fixture versions
separate rather than overwriting these references.

#### Supervised research handoffs (`r2p.v1`)

The [contract models](../src/agentic_trading_lab/research_contracts.py)
describe the new handoffs, not an enabled API or database migration.
The existing portfolio and the D1 supplied-price exercise keep their own
request formats. Only `ResearchRunRequest` is caller input for starting
an investigation. A fictional example:

```json
{
  "version": "r2p.v1",
  "run_id": "r17",
  "experiment_id": "baseline",
  "book_id": "standard",
  "market": "BOTH",
  "session": "2026-12-17",
  "horizon": "next_session",
  "batch_id": "fictional-17",
  "policy_version": "fictional-long-only-v1"
}
```

The server resolves references; an identifier grants no permissions.
Do not send a ticker, ranking, price, fill, approval, balance, cutoff
or manifest. Unknown fields and unrecognized wire versions are rejected.
Use `model_validate_json` for wire input and `model_dump_json` for
round trips. The models are immutable, including nested records.

| Case | Example sequence and expected result |
| --- | --- |
| Normal | Resolve `fictional-17` to a fictional `MarketManifest` with four coverage fields. `FrozenRun.from_screen` binds the 09:00 IST unranked screen, model and graph to the request. Record each `ResearchPacket.digest()` in the checkpoint. A planned checkpoint references the matching decision. The 18 December 09:16 review can produce a `ForecastScore` for three matched observations. |
| Late | A filing received at 08:59 but available at 09:00 IST is rejected from the 17 December packet, as is a case settling exactly then. Identify the missing item instead of changing the cutoff. At 09:00 on the 18th the next open is still unknown: zero scored, null metrics, no pending export. |
| Blocked | After one unsuccessful recheck, save `stage=blocked`, `rechecks=1`, `blocked_reason=reader unavailable` and no new decision ID. Review existing exits independently. A paused `ControlState` retains its generation; it does not rewrite the research verdict. |
| Retry | Reordering the request's JSON keys preserves its digest. A changed book or batch under `r17` has a different digest and must not resume that run. `PendingExport` for book step 3 keeps the same `export_id` on replay; compare the payload digest before confirming an existing result. Never replay a fill to retry tracking. |

The screen ID, not just the snapshot hash, distinguishes policies on
the same market data. Scores carry the existing review digest; export
identity also includes the experiment and book. These validation checks
do not themselves persist a checkpoint, enforce access grants or send an
export. Run `python -B -m unittest discover -s tests -k ResearchContractTests`
in the worker with the current source and tests.

The shared examples are [the original three-role replay](../fixtures/research-to-paper/predecision-v1.json)
and [the five-branch contract example](../fixtures/research-to-paper/five-branch-v2.json).
Run `python -B -m unittest discover -s tests -k ResearchHandoffTests` offline.
Each example keeps the start request separate from expected outputs. The
V2 example changes only one prior liquidity observation on a copy of the
market day. It supplies five sets of citations, not live specialist results.

| Workstream | Handoff to verify |
| --- | --- |
| A - research | Resolve citations from the eligible screen; keep the original three findings separate from the five V2 packets. |
| B - portfolio | Use the matching decision to simulate the opening; 12 shares and INR 93,991 cash are expected, not supplied. |
| C - controls | Bind the request and control generation to the planned checkpoint. Its digest covers the packet IDs. |
| D - evaluation | No matched outcomes at 09:00 on the 18th; three at 09:16. Both runs remain engineering only. |
| E - tracking | Round-trip the pending export and compare its run, experiment, book, snapshot and decision with the saved checkpoint. |

Neither a matching result nor a different score makes these two input
batches a controlled comparison of research skill. No tracking service,
private notes, provider files or model keys are required.

#### Running the five-branch research workflow

`supervised-research` is a manual, fictional worker command, not an
upgrade of an active portfolio. Use the current source with the full worker
and the [isolated research schema](../DEPLOYMENT.md#supervised-research-storage-development-only).
The owner must supply `RESEARCH_V2_READER_URL` and `RESEARCH_V2_CHECKPOINT_URL`
for that same disposable database. There is no fallback to D1, the existing
portfolio, a personal vault or a model service. The reader needs scoped
research access; the checkpoint writer needs to append the run and its
research records. Never use a working book or the migration owner's login
for a deployed service.

From the project root inside that worker, send **only** the request, not
the test's expected answers:

```bash
python -c 'import json; print(json.dumps(json.load(open("fixtures/research-to-paper/five-branch-v2.json"))["request"]))' \
  | python -m agentic_trading_lab supervised-research
```

The three-role `predecision-v1` path still uses the original
`researcher -> analyst -> critic` sequence and its existing receipts.
V2 follows this sequence:

1. Check the local source policy **before** opening payloads. Report the
   four coverage fields, scope, purpose and expiry. Historical processing
   is disabled even with a complete example licence. The small fictional
   universe is a fixed sample, not exchange-wide coverage.
2. Screen without selecting a winner at 09:00 IST. Resolve valid symbols
   and share classes before venue selection. The fictional ASM stage 4/GSM
   veto applies to entries, not exit eligibility. An unavailable opening
   cannot produce a fill. Quarantine bad bars and unresolved actions; keep
   raw prices separate from split-adjusted comparisons. A macro observation
   dated yesterday but released this afternoon is still unavailable.
3. Read eligible passages and earlier settled reviews in one read-only
   repeatable-read transaction. Restrict batch, permissions, scope,
   issuer, horizon, revision and times **before** limiting text and
   synthetic-vector matches. Empty recall is a result; a failed lookup
   is a storage error. The synthetic vectors are not semantic models.
4. Freeze that context, then dispatch company/ownership, sector/peers,
   macro/events, technical/liquidity and memory/cases in parallel. The
   17 December example yields five branches for three candidates, or 15
   first attempts. The in-process mock reports cited excerpts and computed
   figures, not independent model opinions. A fuel hedge is not evidence
   of FX protection. Aggregate flows cannot identify purchases of one stock.
5. Join in stable order. One recoverable missing citation or unanswered
   counterexample gets one targeted recheck for the **entire run**.
   Reserve it durably before dispatch. A restart never refreshes the
   original 60-second deadline or repeats a reserved call. Preserve the
   attempts and any remaining objection. Unsupported values, wrong units,
   missing required evidence, unresolved contradictions, timeouts and
   reader outages block new entries. Optional unknowns and forecast
   disagreement remain visible warnings, not votes or overrides.
6. Compute the numerical comparisons and rank only after validation.
   Repeating the same request reopens the saved result; a changed request
   under the same key conflicts. Inspect `audit.status`, not just process
   exit: `BLOCKED` is a recorded no-entry decision. Storage failures are
   errors, not successful skips. This research command writes no portfolio
   steps, fees or fills and does not send tracking events. Group 3 owns
   book integration, including independent exit handling.

For isolated checks run `python -B -m unittest discover -s tests -k
MarketSnapshotTests -k SpecialistTests -k RecheckTests`. In the disposable
cluster setup described in the storage guide, run
`R2P_MIGRATION_TEST=1 python -B -m unittest discover -s tests -p test_scoped_retrieval.py`
to include PostgreSQL ranking, cross-book exclusions and a restart after
the retry reservation.

#### Bounded research shortlist, held-risk review and deferred audit (`research-worklist.v1`)

When screening larger fictional samples or event shocks,
[build_research_worklist](../src/agentic_trading_lab/research_worklist.py)
allocates deep specialist investigation budgets deterministically without
changing canonical scanner rankings (`policy_status = "shadow_worklist_only"`):

1. **Universe denominator and dual-listing deduplication (`WorklistBudget`).**
   Records `expected_listings`, `active_listings`, `dual_listed_securities` and
   unique `universe_securities`. A dual-listed company (`NSE` and `BSE`) is
   evaluated once at the scanner's single `chosen_venue` (`available_venues`
   retains both), never consuming two shortlist slots. Every security in
   `universe_securities` is partitioned into `held_risk_review` (when held),
   `exclusions`, or eligible shortlist candidates (`shortlist` + `deferred`).
2. **Hard entry exclusions (`exclusions`).** Non-held securities failing hard
   admission gates — exchange suspension, `ASM_STAGE_4`/`GSM` entry vetoes,
   stale listings, missing mandatory filings, quarantined bar series, scenario
   readiness blocks or fewer than 20 settled observations — are excluded before
   scoring with exact per-security `reasons`.
3. **Separate held-position risk review (`held_risk_review`).** Existing
   holdings are reviewed **outside** the `shortlist_cap` (default `20` new
   names) regardless of new-entry eligibility. Suspended (`NSE: suspended`) and
   delisted (`not a current listing; review holding separately`) holdings are
   retained for risk monitoring with `tradable_exit_venues = ()`, while
   `ASM_STAGE_4` holdings remain exit-eligible (`tradable_exit_venues`
   populated). Every `HeldRiskItem` sets `fill_promised = false`: risk review
   never promises an exit fill without an executable opening quote and positive
   simulator capacity.
4. **Shortlist cap, priority score and tie-breaking (`shortlist` and `deferred`).**
   Eligible non-held names are scored in `Decimal` quantized to `10^-6` across
   `WorklistConfig` weights (`0.35` event relevance + `0.30` structural
   exposure + `0.20` novelty + `0.15` unusual movement) and sorted by
   `(-priority_score, code)`. At most `shortlist_cap` (`<= 20`) names enter
   `shortlist`; all remaining eligible names enter `deferred` with an explicit
   `deferral_reason` (noting either score distance below rank 20 or an exact
   tie broken by ascending security `code`). Insufficient benchmark history
   records `regime = "unknown"` without blocking worklist construction.
5. **Deterministic audit sample of deferred names (`deferred_audit_sample`).**
   Up to `audit_sample_size` (default `3`) deferred names are selected by
   sorting `SHA-256("deferred-audit.v1", snapshot_hash, shock_signature, rules_version, code)`
   ascending. Because the audit key depends only on canonical identifiers and
   frozen digests, shuffling any input array produces the identical shortlist,
   deferred list, audit sample and `worklist_id`, while flagging deferred names
   that had window filings, news, shock pathways or anomalies (`missed_event_flags`).

#### Selective specialist role routing and concurrency (`selective-routing.v1`)

In an opt-in event-directed investigation,
[attach_selective_plan](../src/agentic_trading_lab/research_worklist.py)
attaches a `SelectiveResearchPlan` to `FrozenResearchContext` and routes all
questions through the existing [supervisor](../src/agentic_trading_lab/supervised_research.py)
and `StateGraph` fanout — without adding permanent agent services or changing
canonical `finalize_market` rankings:

| Role | Kind | Assignment rule & frozen inputs |
| --- | --- | --- |
| `company_ownership`, `sector_peers`, `macro_events`, `technical_liquidity`, `memory_cases` | Mandatory (`BRANCHES`) | Assigned to **every** shortlisted non-reused company on the run. Preserves existing citation checks, numeric bounds and aggregate-flow guards. |
| `exposure_analysis` | Supplemental | Assigned when a shortlisted company has an active `direct` or `sector_channel` pathway in `ExposureReport` or disclosed fuel/FX/commodity exposure in `fundamental-event-features.v1`. Cites frozen pathway and disclosure excerpts and records missing hedge/debt evidence in `unknowns`. |
| `governance_review` | Supplemental | Assigned when promoter pledge `> 0%`, institutional stake shifted by `>= 1.0 pp`, an eligible `ASM_STAGE_1` circular is active, or a governance excerpt is present. Cites dated ownership/surveillance excerpts and records undisclosed pledge gaps. |
| `supply_chain` | Supplemental | Assigned when an `indirect_supply_chain` pathway or active `supply_chain` relationship reaches or originates from the company. Cites dated supplier-dependency excerpts. |

- **Unchanged company reuse:** When `prior_steps` contains a completed
  `challenged` run with the exact same `(snapshot_hash, policy_version)` and
  identical frozen questions/excerpts/unknowns across all mandatory and
  supplemental roles for a company, `reused_from_run_id` is recorded and zero
  redundant specialist calls are dispatched for that company.
- **Shared retry and unchanged deadlines:** Mandatory and supplemental branches
  share the single run-wide retry allowance (`rechecks <= 1`) and the run's
  original `deadline`. Pausing after reserving the sole retry rejects stale
  worker generations (`IdempotencyConflictError`), preserves `rechecks = 1`
  and the original `deadline` on resume, blocks unresolved new entries, and
  retains eligible exit review on existing holdings.
- **Bounded concurrency:** `supervise_concurrent` enforces at most
  `RESEARCH_WORKERS` (`2`) investigations in flight simultaneously.
- **Connected morning event supervision:** On window `0`,
  `supervise_connected_research` and `supervise_connected_concurrent` in
  [event_research.py](../src/agentic_trading_lab/event_research.py) derive
  `OilComparison` from the published journal window, attach
  `SelectiveResearchPlan` to `FrozenResearchContext` before saving the first
  specialist `ResearchStep` checkpoint, and record a `'plan_frozen'`
  `ConnectedStageReceipt` bound to `snapshot_hash`. Supervision enforces the
  20-name shortlist cap, separate held-risk review on prior book positions, at
  most `RESEARCH_WORKERS` (`2`) concurrent investigations, and the single
  critic recheck (`rechecks <= 1`) with the offline reader; if any required
  specialist or critic objection remains unresolved, a `'blocked'` stage
  receipt is appended and advisory publication is prevented.

#### Shadow advisory assessments vs. canonical policy (`advisory-assessment.v1`)

[advisory_findings.py](../src/agentic_trading_lab/advisory_findings.py) persists
shadow event explanations and supplemental specialist packets in
`research_v1.advisory_assessments` (`0013_advisory_findings.sql`), strictly
apart from `decisions`, `portfolio_steps` and `positions`:

- Every `AdvisoryAssessment` carries `policy_status = "shadow_advisory_only"`
  and binds `assessment_id` deterministically to `(experiment_id, book_id, run_id, cutoff, snapshot_hash, config_version, model_version, evidence_digest)`.
- When a later event or correction reverses an earlier sector or company
  outlook (for example, `Passenger airlines` shifting from `headwind` at
  `09:00 IST` to `tailwind` at `11:31 IST`), a new timestamped assessment is
  appended with `supersedes_assessment_id`, `outlook_reversed = true` and
  explicit `disagreements`. Repeating the same correction returns `"duplicate"`
  without inserting another row.
- **Connected 3-window advisory timeline (`09:00`, `09:01`, `11:31` IST):**
  `execute_connected_window` (and `run_connected_window`) in
  [event_research.py](../src/agentic_trading_lab/event_research.py) links one
  morning research run across up to three scenario windows without re-running
  specialists or recomputing a trade:

  | Window & cutoff (IST) | Eligible journal revision (`oil-research.v1`) | Evidence & run lineage | Advisory link & reversal flag |
  | --- | --- | --- | --- |
  | `0` · `09:00` | Revision `1` (`08:45`, `107.5`, `+7.5%`, `supersedes_revision = null`) | Freezes `09:00` `snapshot_hash` and `canonical_decision_id`; runs full selective specialist + critic supervision | `supersedes_assessment_id = null`, `sector_effect_direction = "headwind"`, `outlook_reversed = false` |
  | `1` · `09:01` | Revision `2` (`09:00`, `100`, `0%`, `supersedes_revision = 1`) | Advances `journal_snapshot_id` (`< 09:01`); keeps `snapshot_hash`, `canonical_decision_id` and morning `ResearchStep` packets locked to `09:00` | `supersedes_assessment_id = window_0.assessment_id`, `sector_effect_direction = "neutral"`, `outlook_reversed = false` |
  | `2` · `11:31` | Revision `3` (`11:30`, `95`, `-5%`, `supersedes_revision = 2`) | Advances `journal_snapshot_id` and relationship/evidence window (`< 11:31`); keeps `snapshot_hash` and `canonical_decision_id` locked to `09:00` | `supersedes_assessment_id = window_1.assessment_id`, `sector_effect_direction = "tailwind"`, `outlook_reversed = true` (compares across flat `09:01` update against `09:00` baseline) |

  Connected windows remain strictly non-executable (`policy_status = "shadow_advisory_only"`):
  they never create or advance a paper book, record a simulated fill, alter
  risk limits, or change virtual INR cash, positions or transaction charges.
  Identical window retries reuse the committed receipt (`status = "reused"`)
  with zero duplicate queue, specialist or advisory writes.
- Canonical `frozen_runs`, `decisions`, `portfolio_steps`, virtual INR cash,
  simulated fills, share quantities and transaction charges remain unchanged.
- **Blocked case and eligible exit:** A `blocked` research verdict sets
  `decision_id = null` at `09:00` (blocking new entries), while `09:16` still
  executes eligible exits on existing holdings (such as selling 12 Baywing
  shares at ₹505 for ₹6,051 net unsettled proceeds and ₹1,00,042 total cash).

#### Supervised fictional books

The separate V2 path uses only the isolated `research_v1` tables. Pass
`supervised_dsn` explicitly to the private API factory to opt in. The
authenticated `POST /market/v2/advance` body contains the original
`request`, the next integer `step` and the current control `generation`
(initially zero). It does **not** accept stock selections, balances,
approvals, fees or prices. Only the [isolated test overlay](../DEPLOYMENT.md#supervised-test-project-opt-in-not-an-upgrade)
opts into this path, never an existing portfolio.

Start from a completed or blocked research run. Advance steps 0/1 for the
17th, 2/3 for the 18th and 4/5 for the 21st, using a new run ID and the
corresponding batch for each session. The 22nd is exit-only: steps 6/7
use the final run without ranking again. An even step freezes the 09:00
plan; its odd step simulates the 09:16 opening. A blocked reader prevents
new exposure, not a due exit. A suspended or unpriced holding cannot
be counted as a sale. A missing mark leaves equity unknown, not zero.

Experiment and book together scope locks, receipts, economic event IDs,
positions and pending exports. The original `fictional-long-only-v1`,
`fictional-issuer-cap-v1` and `fictional-low-cash-v1` versions use
`single_exit_first`. The server chooses the limits and starting balance;
the book name never supplies capital. A switch requires full sale and
settled funding including charges before the opening. A partial exit
retains the remainder and consumes the original exit fee only once.

The research reference, run checkpoint, book snapshot, positions and
applicable review/export commit together. A failed commit leaves the last
plan and its reservations intact. Retry the **same** step and inputs; a
changed input or a skipped step returns 409. A completed retry returns the
stored result without new fills. A pending export ID is not a confirmed
MLflow run. The independent forecast-window result is never added to
book cash; only actual simulated fills change it. No tracking call is
made inside a V2 book transaction.

**Manual tracking recovery.** An unavailable tracker does not prevent
startup or settlement. Once the private PostgreSQL-backed MLflow service
is ready, select the **original forecast run**, not the session that
revealed its outcome. Choose **Retry pending export**. The API matches
the export, experiment, book, decision, snapshot, review, parameters
and metric histories. It completes missing fields on a matching partial
run or confirms a finished one without appending the metrics again.
If unavailable, leave the request pending and retry later. A conflicting
value, identity, duplicate history or ambiguous match records a conflict;
do not delete the receipt or manually start another experiment. A busy
export slot is a retryable 503, not a failed trade. The standalone scan
still reports an unconfirmed experiment as an error.

For [the outbox integration checks](../tests/test_supervised_book.py),
use only the disposable `r2p-migration-test` cluster and a **new private
test network** with the isolated tracker at `http://mlflow:5000`. Run
`R2P_MIGRATION_TEST=1 R2P_TRACKING_TEST=1 python -B -m unittest discover -s tests -p test_supervised_book.py -k test_outbox_`.
These tests deliberately create ambiguous and partial test runs. Never
run them on a working project or its experiment store.

**Manual controls.** The opt-in `POST /market/v2/control` accepts the
original `request`, the last observed `generation` and one `action`:
`pause`, `resume` or `cancel`. Each accepted transition appends a new
generation. An immediate identical retry returns the recorded transition.
Resume requires a pause; cancellation is terminal. A stale command or
reply is a conflict, not permission to continue. Pause and resume do not
reset the snapshot, deadline or recheck budget.

The worker checks authority before dispatch, before joining replies and
at the commit boundary. An in-flight reader can finish, but its obsolete
answer cannot be saved. Controls and fills serialize on the run lock:
if the fill committed first, cancellation cannot reverse it. If a plan
was cancelled before the open, a fresh run ID with otherwise identical
inputs can review the same opening for **exits only**. Its cancelled
reservation cannot buy a replacement. Inspecting a previously committed
step always returns that receipt rather than re-executing the operation.

**Multi-position exercise.** Select `policy_version: multi_position_v1`
only when starting a **fresh** experiment/book pair. No existing book is
converted or funded by another. The [multi-position simulator](../src/agentic_trading_lab/multi_position.py)
uses fictional INR 100,000 initial cash, INR 10,000 per intent and a
INR 1,000 cash buffer. It can admit otherwise qualifying lower-ranked
names, never those vetoed by evidence, costs, cash or issuer limits.
The prior leader can be held, a displaced qualifier reduced, or an
ineligible holding reviewed for sale. Outstanding sales stay due.

Reserve notional and estimated charges in rank order. Net sale proceeds
settle at the next fictional session cutoff. Check projected holdings
plus reservations against INR 15,000 per issuer and INR 25,000 per sector;
repeat the checks against actual survivors at the opening. Missing marks,
INR 2,000 daily loss or INR 3,000 drawdown freeze additions but leave
reductions eligible. Slippage depends on executed volume relative to
available capacity, up to 20 basis points. It is already in the execution
price and must not be subtracted a second time.

The two **fictional**, not statutory, equity-delivery fee tables switch
on 21 December 2026. The plan freezes the applicable date, venue, side
and rates. Charge STT, exchange, SEBI, buy-side stamp and brokerage on
actual executed turnover. Round STT half-up to rupees and the other
components to paise. The exercise's GST base is rounded exchange, SEBI,
brokerage and DP charges. Charge DP once per security across venues
per positive sell day. Missing or overlapping terms prevent the affected
trade and are shown as unresolved. These assumptions are engineering
fixtures, not a recommendation or a claim about current exchange rates.

Run `python -B -m unittest discover -s tests -p test_multi_position.py`
for the pure simulator. Use `-p test_supervised_book.py` with the
[disposable migration-test setup](../DEPLOYMENT.md#supervised-research-storage-development-only)
and `R2P_MIGRATION_TEST=1` for the private API, rollback and control races.

#### Reviewing a fictional trial

Use [the offline commands](../LAB-GUIDE.md#offline-paper-evaluation) and
[the preregistered fixture](../fixtures/research-to-paper/evaluation-plan.json).
The owner supplies an isolated trial connection with read access to its
research and book records and permission to append registrations,
holdouts and results. Neither the deployed API nor MLflow has those
write grants. Do not give them the offline trial or review connection.

1. Register before any test run. The example compares `incumbent/standard`
   and `challenger/standard`, BOTH, `fictional-long-only-v1`, starting
   at INR 100,000. Use separate run IDs. Complete the plan and opening
   on 17, 18 and 21 December in both books. Do not tune on the reserved
   dates, reuse them under another trial ID or substitute another policy.
2. Evaluate once. Date groups stay together. Labels overlapping the
   boundary are purged. Scaling and logistic fitting use earlier
   settled observations; later, still eligible dates fit the sigmoid.
   The comparison uses saved reviews at the book cutoff, including
   scored skips. Inspection and repeat evaluation reopen the frozen
   result without fitting. Keep the exclusions and sparse bands.
3. Review the evidence and run references, disagreements, duration,
   attempted readings, rechecks and failures. The six error categories
   separate missed retrievals, directional forecast misses, skipped rises
   or considered declines, exposure differences, incomplete fills and
   costs. These are diagnostics, not six additive sources of P&L.
   Fee and slippage stresses hold quantities fixed. Never subtract
   embedded slippage again or credit an independent forecast window.
4. Require comparable books, complete marks, matched samples, adequate
   calibration bands and the minimum gain including its paired
   session-bootstrap lower bound. Reject unsafe, contaminated or
   after-cost underperforming claims. Missing or sparse evidence stays
   inconclusive. The fixture's Brier errors were about 0.3132 and 0.2713,
   with five scored skips, seven pairs and four unresolved observations.
   The candidate did **not** choose either book's fills. Both returned
   -0.163% through the 21st; this is engineering evidence only.

**Explicit human actions only.** `agentic-lab paper-trial review` reads
one JSON command on stdin via a separate owner-controlled
`RESEARCH_REVIEW_URL` socket. This offline role needs to inspect the
trial, results, reviews and supporting cases and append trial reviews and
approved evidence, not write the portfolio. No web route accepts reviews.
Use `version: r2p.v1`, `trial_id`, the `result_hash` returned by `inspect`,
`reason` and `action`. Never send credentials, private notes or live data.

| Action | Required evidence and effect |
| --- | --- |
| `reject` | Preserve the reason against this exact result. The previous version remains unchanged. |
| `draft` | Include a `draft` with `issuer`, `supporting_review` (a matched challenger review ID), `target_batch`, `lesson` and one to five `questions`. Drafts are not searchable. |
| `approve_lesson` | Set `reference` to the draft's review ID. Only later eligible queries in the same challenger book and target batch may retrieve it, strictly after approval, settlement and evaluation. Questions and lessons are separate from trusted observations. |
| `approve_paper` | Only a result marked `review required` can record a paper approval. Record the exact candidate, fitted result and previous version for a separately authorized fresh paper book. |
| `rollback` | Set `reference` to the paper approval ID. Select the previous version for compatible paper work only; never change a previous decision or receipt. |

The last two actions record decisions, not activation. No automatic
promotion, reward update, risk change, reinforcement learning, provider
activation or real capital follows from any score or approval.

**Authorized historical paper trials (`data_class: "historical"`).** When an
owner-recorded `authorization_id` in `research_v1.source_authorizations`
permits `paper_trading` (and `external_model` when `reader_mode` is
`"live_llm"`), register the `TrialPlan` with `data_class: "historical"` and
that `authorization_id` via `RESEARCH_TRIAL_URL` before running either book.
Mixed fictional/historical books or runs are rejected with HTTP/CLI conflict.
Historical walk-forward plans support deterministic single-threaded
`lightgbm-sigmoid-v1` (`n_jobs=1`, `deterministic=True`, pre-cutoff sigmoid
calibration) alongside `scaled-logistic-sigmoid-v1`, and emit
`verdict: "historical paper"` (never live readiness). To evaluate a
specialist prompt revision, preregister `incumbent_prompt` (e.g.
`"specialist-v1"`) and `challenger_prompt` (e.g. `"specialist-v2"`) with
identical `policy_version` and frozen snapshots; `approve_paper` and
`rollback` via `RESEARCH_REVIEW_URL` record both `previous_prompt_version`
and `candidate_prompt_version` without retroactive edits or auto-activation.

**Single-family shadow walk-forward and separate forecast ladder.** To test a
Group 5 intelligence family without confounding attribution across multiple
changes, set `shadow_feature_family` on `TrialPlan` to **at most one** family
per registered comparison (`"market_breadth_v1"`,
`"fundamental_exposure_v1"`, `"exposure_graph_v1"` or
`"regime_anomaly_v1"`). Passing multiple families in one plan is rejected at
registration. Each shadow feature vector is extracted strictly before `cutoff`
(`known_at < cutoff`, `available_from < cutoff` and active relationship
intervals), preserving explicit missingness flags (for example,
`fuel_hedge_known = 0.0` vs an explicit `0%` hedge) and recording
`feature_names`, `feature_hash`, `random_seed` and `dependency_versions` in
each fold's `fit` receipt.

For `exposure_graph_v1`, the oil and USD/INR features sum signed direct
weights and products along eligible factor-to-sector-to-company membership
paths. For example, a negative 0.80 factor weight and positive 0.90
membership give -0.72. Ambiguous directions and missing strengths contribute
no directional score; zero does not establish absence of exposure. Use a
new trial for the corrected calculation rather than relabelling old results.

Use `compare_forecast_models` in
[skill_scores.py](../src/agentic_trading_lab/skill_scores.py) to compare
`fictional-frequency-20-v1`, `scaled-logistic-sigmoid-v1` and
`lightgbm-sigmoid-v1` **separately from simulated book returns**
(`book_fills_used = false`):

- **Forecast skill vs. book return:** `compare_forecast_models` and
  `score_forecasts` evaluate probability calibration, Brier error and paired
  session-block bootstrap intervals across **all** ranked candidates with
  settled `SCORED` outcomes — including `SKIP` candidates that no book bought —
  without reading or mutating `portfolio_steps`, fills, cash or fees.
  `compare_books` separately measures continuous net portfolio return, fees,
  slippage, concentration and INR drawdown under fixed-fill cost stresses.
  Never credit forecast Brier gains to book equity or attribute book fills to a
  shadow model that did not select trades.
- **Date grouping, purging, holdout lock and no-refit inspection:** Whole
  dates stay together; any late, missing or boundary-overlapping label purges
  its entire session into `purged_dates`. `register_trial` locks `holdouts`
  before execution so holdout tuning or reusing reserved dates under another
  `trial_id` or `shadow_feature_family` fails with conflict. `inspect_trial`
  reopens the immutable `trial_results` receipt in a `READ ONLY` transaction
  without refitting scalers or models.
- **Single MLflow receipt on retry:** `reconcile_trial_export` in
  [tracking_exports.py](../src/agentic_trading_lab/tracking_exports.py)
  publishes a saved trial result to MLflow under a session advisory lock and
  records one row in `research_v1.trial_export_receipts`
  (`0014_trial_export_receipts.sql`). Retrying after a partial `log_batch` or
  interrupted receipt write completes missing step-0 fields on the same MLflow
  run and leaves **one** confirmed receipt.

#### Recurring-error drift diagnostics and deduplicated draft hypotheses (`drift-diagnostics.v1`)

[error_drift.py](../src/agentic_trading_lab/error_drift.py) groups settled
forecast outcomes by `(sector, regime)` (and sector rollups) using
preregistered windows, minimum counts and thresholds, persisting frozen
`drift_reports` and deduplicated `drift_drafts`
(`0015_drift_reports_and_drafts.sql`) without altering active settings or
reusing reserved evaluation periods:

| Check / slice | Registered rule (`DriftRuleConfig`) | Fictional example | Saved outcome |
| --- | --- | --- | --- |
| Overall sample minimum | `minimum_overall_pairs = 30`, `min_brier_gain = 0.01` | `7` matched airline forecasts beat baseline (`0.18` vs `0.25` Brier) across 3 sessions | `overall_judgement = "inconclusive"`, `verdict = "engineering only"`, `incumbent_retained = true`, `reader_attributed = false` |
| Sparse regime slice | `minimum_slice_count = 8` | `4` settled `Air cargo · volatile` observations with `3` misses (`75%` miss rate) | `status = "insufficient_sample"`; **no** draft emitted |
| Qualifying recurring miss | `minimum_slice_count = 8`, `max_miss_rate = 0.55` or `max_brier_degradation = 0.03` | `10` settled `Passenger airlines · volatile` observations with `7` misses (`70% >= 55%` and `+0.085` excess Brier) | `status = "drift_alert"`; emits **one** `DraftHypothesis` (`policy_status = "draft_proposal_only"`, `activates_change = false`, `reuses_reserved_holdouts = false`) |
| Unsettled / late evidence | `settled_at < as_of` required | `2` additional outcomes settle **after** `as_of` | Recorded in `exclusions` (`unsettled_at_cutoff`); earlier frozen `DriftReport` stays byte-for-byte unchanged, and later evaluation of the same `(scope, window, sector, regime, rule_version)` deduplicates to the single existing `draft_id` |

#### Owner review procedure (`r2p_review`) and exclusion of unverified approvals

Automated trials (`r2p_trial`), ingestion (`r2p_ingest`), checkpoints
(`r2p_checkpoint`) and dashboard readers (`r2p_reader`) **cannot** insert rows
into `trial_reviews`, `drift_reviews` or trusted `'lesson'` documents; both
PostgreSQL grants and `guard_human_review_role()` reject automated callers with
`42501` / `PermissionError`.

1. **Inspect exact IDs first:** Read the saved `trial_id` + `result_hash` via
   `agentic-lab paper-trial inspect <trial_id>` (or read `report_id` +
   `draft_id` from `drift_review_receipt`), confirming sample counts,
   uncertainty intervals, exclusions and settled supporting `review_id`s.
2. **Submit through `RESEARCH_REVIEW_URL` (`r2p_review`):** Pipe one JSON
   `TrialReview` to `agentic-lab paper-trial review` or one `DriftReview` to
   `agentic-lab paper-trial drift-review`. Every review binds to the exact
   `(trial_id, result_hash)` or `(report_id, draft_id)` and supporting settled
   `review_id`. Duplicate submission of an identical review is idempotent and
   returns the existing `review_id`; conflicting second verdicts raise
   `IdempotencyConflictError`.
3. **Quarantine of legacy and demonstration approvals:** Legacy rows migrated
   before `0016_verified_human_reviews.sql` retain `review_origin = 'legacy_unverified'`
   and `verified_review_id IS NULL`. Simulated or demonstration reviews
   (`review_origin = "demonstration"` or free-text `"owner approved"` labels)
   retain their audit history in `trial_reviews` / `drift_reviews` /
   `evidence_documents`, but `_RESEARCH_FILTERS` in
   [retrieval.py](../src/agentic_trading_lab/retrieval.py) excludes every
   `'lesson'` lacking a `verified_review_id` backed by a `human_review` receipt
   until an authorized reviewer independently approves it.
4. **Settlement cutoff, book isolation and non-activating rollback:** Approved
   lessons set `available_from = max(approved_at, settled_at, evaluated_at)`
   and `scope = 'book'`. Queries at or before `available_from`, or from another
   `experiment_id`, `book_id` or `batch_id`, return zero lessons. `rollback`
   references the exact `approve_paper` `review_id` and records
   `activates_change = false` without editing earlier receipts or `books`.

#### Isolated diagnostics benchmark: Optuna, River and SHAP (`diagnostics-benchmark.v1`)

`Optuna`, `River` and `SHAP` are **excluded from the default `market` and
`worker` images** (`importlib.util.find_spec` returns `None`). Evaluate them
only inside the separately hash-locked
[Dockerfile.diagnostics](../Dockerfile.diagnostics) target
([requirements-diagnostics.lock](../requirements-diagnostics.lock):
`optuna==5.1.0`, `river==0.27.0`, `shap==0.54.1`), built offline with
`--network=none --build-context staged=<wheel-dir>` and executed via
[diagnostics_benchmark.py](../src/agentic_trading_lab/diagnostics_benchmark.py):

| Capability | Simple baseline | Isolated challenger | Measured cost & stability (fictional benchmark) | Leakage check | Governance decision |
| --- | --- | --- | --- | --- | --- |
| Bounded parameter search (inner pre-cutoff dev split, 9 trials) | Deterministic 9-point `FixedGrid` | `Optuna 5.1.0` (`TPESampler`, seeds `0..2`) | Grid `193.3 ms`, `0.0` seed std, holdout Brier `0.2046`; Optuna `114.4 ms`, dev std `0.0029` (`param_agreement = false`), holdout Brier `0.2118` | Passed (`true`): inverting all holdout labels and features leaves inner trials and chosen parameters bit-for-bit identical | **Defer** (`defer_prefer_simple_baseline`): use deterministic `FixedGrid` for small discrete spaces; keep Optuna isolated for larger multi-parameter offline studies |
| Settled error drift detection (`80`-case stream, shift at `40`) | Rolling 8-case threshold (`drift-diagnostics.v1`) | `River 0.27.0` (`ADWIN` & `PageHinkley`) | Simple `0.049 ms` (delay `6` cases, `0` pre-shift false alarms); `PageHinkley` `0.163 ms` (delay `13` cases); `ADWIN` `0.158 ms` (needs `>40` post-shift cases to alert) | Passed (`true`): appending `50` post-cutoff (`ts >= cutoff`) misses leaves alerts at `cutoff` unchanged | **Defer** (`defer_prefer_simple_baseline`): retain explicit `drift-diagnostics.v1` slice counts and thresholds for daily sessions; keep River isolated for high-volume replay streams |
| Pre-cutoff feature attribution (LightGBM 4-feature fold) | Standardized leave-one-feature-out removal | `SHAP 0.54.1` (`TreeExplainer`) | Ablation `10.21 ms` vs SHAP `10.56 ms`; Spearman rank correlation `1.0` (`momentum_5_pct`, `last_pct` top-2 match); additivity max error `0.0`; repeat diff `0.0` | Passed (`true`): perturbing holdout rows leaves pre-cutoff SHAP values bit-for-bit identical | **Retain in isolated diagnostics only** (`retain_in_isolated_diagnostics_only`): use `TreeExplainer` for offline local additivity audits while keeping default `worker` dependency-free |

#### Isolated CPU training harness (`cpu-training-job.v1`)

Offline sequence, bandit and sequential policy experiments run exclusively in
the separately locked [Dockerfile.training](../Dockerfile.training) /
[compose.training.yaml](../compose.training.yaml) target through
[cpu_training.py](../src/agentic_trading_lab/cpu_training.py):

- **1 job, 2 threads, 2 GiB cap:** `_ACTIVE_JOB_LOCK` allows at most one CPU
  training job concurrently (`limit_kind = "concurrent_jobs"` on contention),
  sets `torch.set_num_threads(2)` and enforces `memory_limit_bytes <= 2 GiB`,
  `max_wall_seconds` and `max_steps` on every step.
- **Sampling, failure handling and cleanup:** `sample_resources()` records RSS,
  cgroup v2 memory (`memory.current`, `memory.max`) and WSL `/proc/meminfo`
  available RAM and swap before, at peak and after `gc.collect()` cleanup.
  Cancellation or hitting any budget ceiling halts training immediately and
  emits `status = "cancelled" | "budget_exceeded"` and
  `judgement = "incomplete_evidence"` (`active_policy_changed = false`,
  `operational_book_writes = 0`, `wsl_settings_changed = false`).

#### PyTorch GRU sequence challenger experiment card (`gru-challenger-card.v1`)

[gru_challenger.py](../src/agentic_trading_lab/gru_challenger.py) evaluates a
small CPU-only `torch.nn.GRU` challenger (`pytorch-gru-sigmoid-v1`) against the
matched `lightgbm-sigmoid-v1` and `fictional-frequency-20-v1` baselines on the
same preregistered walk-forward folds inside
[Dockerfile.training](../Dockerfile.training):

| Experiment card field | Specification & measured fictional result |
| --- | --- |
| Architecture & inputs | 1-layer `nn.GRU(input_size=4, hidden_size=8)` + `nn.Linear(8, 1)` (`345` trainable parameters) over 5-session pre-cutoff windows `(return_pct, sector_return_pct, sector_excess_pp, abs_return_pct)`, standardized on `fit_dates` only and Platt-calibrated on `calibration_dates` |
| Split boundaries & leakage | Identical whole-date `fit_dates < calibration_dates < test_date` grouping and `purged_dates` overlap purging as `walk_forward.py`; perturbing all labels/windows with `target_end >= test_sessions[0]` leaves fold 0 identical (`leakage_check_passed = true`) |
| CPU determinism | Seed `7`, `2` CPU threads (`torch.use_deterministic_algorithms(True)`); preregistered tolerance `1e-7`, observed rerun max absolute probability difference `0.0` |
| Forecast comparison (`7 / 30` pairs) | Frequency Brier `0.313214`, LightGBM Brier `0.264241`, GRU Brier `0.252251` (`+0.011990` vs LightGBM on `7` pairs) |
| Compute & memory | `22.34 s` wall time (including determinism rerun and leakage check); peak RSS `489.47 MiB` within the `2,048 MiB` container ceiling |
| Governance decision | `inconclusive_retain_lightgbm_incumbent` (`7 < 30` pairs, `verdict = "engineering only"`, `promoted = false`, `active_policy_changed = false`, `operational_book_writes = 0`); transformers and GNNs remain deferred |

#### Disposable contextual bandit over fixed research choices (`contextual-bandit-card.v1`)

[contextual_bandit.py](../src/agentic_trading_lab/contextual_bandit.py)
evaluates a seeded disjoint Ridge `SeededLinUCB` contextual bandit strictly
over **four fixed, simulator-governed research arms** inside a disposable
in-memory simulation (`operational_book_writes = 0`):

1. **Allowed fixed choices (`ALLOWED_BANDIT_ARMS`):**
   - `hold_or_defensive_cash`: abstain from new entries (`entry_allowed = false`), preserving due exits only.
   - `strict_buffer_single`: require `expected_net_inr > 220` at `INR 6,000` notional.
   - `standard_research_single`: baseline `fictional-long-only-v1` selector (`expected_net_inr > 100`, `INR 6,000` notional).
   - `tight_notional_single`: conservative sizing (`expected_net_inr > 100`, `INR 3,000` notional).
   Unlisted arms (leverage, shorting, limit overrides or direct symbol selection)
   are rejected with `ValidationError`.
2. **Delayed observations and non-update on unresolved outcomes:** Because a
   `Day t` opening fill settles its 1-session mark at `Day t+1 09:16 IST` (16
   minutes **after** `Day t+1 09:00 IST`), `update_settled` enforces
   `ready_at < decision_cutoff` so `Day t` never leaks into `Day t+1`'s arm
   choice. When an outcome is missing or unpriced (`reward = None`, such as
   session 9 in the 12-session benchmark), `(A_a, b_a)` remain bit-for-bit
   unchanged (`unresolved_skipped` incremented; zero fabricated reward).
3. **Limitations and baseline comparison:** Across seeds `(0, 1, 2)`,
   `SeededLinUCB` achieved `0.003268` mean settled reward vs `0.002020` for
   `fixed_standard_research_single` (`INR 100,277.50` terminal marked equity)
   and `0.0` for `fixed_hold_or_defensive_cash`. Because the 12-session
   fictional path is short and engineering-only, `decision` remains
   `inconclusive_retain_fixed_selector` with `promoted = false`.

#### Virtual paper runtime: allocation feedback

Unlike the disposable benchmark, the [paper runtime](../src/agentic_trading_lab/virtual_market_runtime.py)
uses its own notional sizes. With PostgreSQL configured, the simulator stores
the entry arm and five decision features in `oms_orders.payload.linucb_v1`
in the same insert as the buy fill. Partial exits accumulate simulated net
proceeds. Full closure (including stop/target exits) queues one reward.
After the paper T+1 cash roll, `update_settled` credits the entry arm with
net INR divided by 100. The arena records the same outcome in basis points
relative to entry cost including fees. Nightly runs do not rescore past reports.

On restart the worker rebuilds open trades, pending rewards and learned
parameters from the scoped fill history, starting with a fresh model. The
replay cutoff uses the latest scheduled pre-open in IST, excluding weekends
and configured holidays. A rejected update remains pending for retry.
`linucb_pending_rewards` and `linucb_updates` include recovered outcomes.
Legacy buys without context and positions with overlapping entries remain
in the portfolio but are logged and excluded from learning. Without a
checkpoint database, feedback remains process-local.

#### Gymnasium paper-simulator environment (`gym-paper-env.v1`)

[gym_paper_env.py](../src/agentic_trading_lab/gym_paper_env.py) wraps the
`multi_position_v1` delivery accounting, slippage, T+1 settlement and risk
vetoes inside a standard `gymnasium.Env` (`make_paper_trading_env`), verified
against `gymnasium.utils.env_checker.check_env`:

- **Observation space (`Box(-10, 10, shape=(12,), float32)`):** Pre-cutoff
  `09:00 IST` features `[settled_cash_ratio, unsettled_cash_ratio,
  invested_exposure_ratio, has_missing_mark, drawdown_ratio, risk_blocked,
  cand0_expected_net_scaled, cand0_mom5_scaled, cand1_expected_net_scaled,
  cand1_mom5_scaled, breadth_advancing_share, remaining_steps_fraction]`.
- **Action space (`Discrete(5)`) and `action_masks()`:**
  `0: HOLD_OR_SETTLE` (always legal), `1: BUY_CAND0_HALF` (`INR 5,000`),
  `2: BUY_CAND0_FULL` (`INR 10,000`), `3: BUY_CAND1_HALF` (`INR 5,000`),
  `4: REDUCE_HALF_OR_EXIT` (`50%` reduction / due exit). Even if an unmasked
  policy proposes an invalid buy, the simulator independently vetoes breaches
  of `ISSUER_CAP` (`INR 15,000`), `SECTOR_CAP` (`INR 25,000`), `T+1` unsettled
  cash (`available = cash - unsettled - 1,000`), `DAILY_LOSS` (`INR 2,000`),
  `DRAWDOWN` (`INR 3,000`) or missing marks, recording `info["vetoes"]` and
  preserving reconciled balances (`_reconcile`).
- **Rewards, penalties and missing marks:** When all open positions are priced,
  `reward = (marked_equity - last_marked_equity) / INITIAL_CASH - dd_penalty - conc_penalty`,
  where execution slippage and statutory/delivery charges are **already
  embedded** in `marked_equity` and never subtracted twice; `dd_penalty` scales
  incremental new drawdown (`weight 0.20`) and `conc_penalty` penalizes single
  issuer exposure above `INR 12,000` (`weight 0.10`). When any held mark is
  `None`, `reward = 0.0` (`reward_status = "unresolved_unpriced"`) without
  inventing a price or updating `last_marked_equity`.
- **Termination:** `terminated = true` at the final session of the episode;
  `truncated = true` only when an explicit `max_episode_steps` cap stops early.

#### Bounded Stable-Baselines3 PPO challenger (`ppo-challenger-card.v1`)

[ppo_challenger.py](../src/agentic_trading_lab/ppo_challenger.py) runs a CPU-only
`stable_baselines3.PPO` (`MlpPolicy`, `net_arch=[16, 16]`, `device="cpu"`, seed
`11`) on earlier training episodes (`variants 0..2`), monitors validation
episodes (`variants 3..4`) via `BoundedEarlyStopCallback`, and evaluates once on
disjoint held-out episodes (`variants 5..8`) against `fixed_hold_cash`,
`fixed_rule_selector` and `contextual_bandit_linucb`:

- **Early stop, repeatability and veto logs:** `BoundedEarlyStopCallback`
  halted training cleanly at `128 / 256` timesteps (`early_stopped = true`).
  Repeated deterministic evaluation on the 4 held-out episodes matched
  bit-for-bit (`repeatable_eval_verified = true`), logging `8` independent
  simulator vetoes (`limit_veto:Issuer cap`) with zero balance discrepancies.
- **Held-out uncertainty and non-activating decision:** Held-out mean episode
  net-equity rewards were `0.0` (`fixed_hold_cash`), `+0.001045`
  (`fixed_rule_selector`), `+0.003893` (`contextual_bandit_linucb`) and
  `-0.001641` (`sb3_ppo_challenger`, peak RSS `348.40 MiB`). Paired 95%
  bootstrap intervals (`[-0.004234, -0.001302]` vs fixed rule;
  `[-0.007182, -0.003927]` vs bandit) were strictly negative after delivery
  charges, recording `decision = "reject"`, `activated = false`,
  `active_policy_changed = false` and `operational_book_writes = 0`.

#### Evidence and limits of the pre-decision rule

| Evidence reviewed | Application and limits |
| --- | --- |
| [Timmermann, *Forecast Combinations* (2006)](https://ideas.repec.org/h/eee/ecofch/1-04.html) discusses how gains from combining forecasts depend on the correlation of their errors. | Both estimates here use much of the same history. Record disagreement and expose the opposing estimate. Neither unanimity nor a particular voting threshold was established by this research. |
| [Novy-Marx and Velikov, *A Taxonomy of Anomalies and Their Trading Costs*](https://www.nber.org/papers/w20721) find that trading costs erode measured strategy returns, particularly with high turnover. | Retain the cost deduction and distinguish holding from re-entry. Measure turnover in future comparisons. Their US findings do not set Indian fees or an INR threshold. |
| [Cerqueira, Torgo and Mozetič (2020), §4.2.2](https://link.springer.com/article/10.1007/s10994-020-05910-7) find repeated out-of-sample evaluation useful for non-stationary series. | Keep the strict information cutoff. Compare rules on successive unseen periods, not shuffled observations. The current short fixture tests timing, not long-run performance. |
| [UK PRA SS1/23, *Model risk management principles for banks*](https://www.bankofengland.co.uk/prudential-regulation/publication/2023/may/model-risk-management-principles-for-banks-ss) identifies governance, independent validation and risk mitigation as separate responsibilities. | Keep the numerical limits and simulator independent of reader text. This is a governance analogy, not an Indian legal requirement. Three simulated roles are not independent human or model validation. |

**Before considering a voting rule:** fix its definition and costs in
advance. Replay a separate agreement-only rule on the same dates, eligible
names and starting balances. Track skipped opportunities and turnover as
well as after-cost return and drawdown. Measure probability error on all
comparable forecasts, not just executed trades. Reserve the final period
for one untouched evaluation. [Harvey, Liu and Zhu (2016)](https://www.nber.org/papers/w20592)
explain why testing many financial hypotheses can make a lucky result look
convincing. No such challenger or automatic promotion runs in this build.

#### Retrieval from the first build

Start with a small **fictional** corpus in D1 alongside the journal. Design
for retrieval-augmented generation (RAG) now; the offline test is still
useful without generation. [Obsidian](https://help.obsidian.md/data-storage)
edits Markdown files. It is neither a vector database nor an AI service.

1. **Capture.** Index only permitted notes and filings. Split by section,
   retaining the issuer ID, source, revision, publication and first-seen
   times, document hash, heading and evidence ID. Keep dated versions:
   today's rewrite of last year's note was not available last year.
2. **Filter before ranking.** Apply permissions, issuer, trading horizon,
   availability cutoff and revision rules to **both** search paths. Only
   index eligible lessons for retrieval, never drafts. Require
   `available_from < cutoff` for the version used, with availability no
   earlier than publication, receipt and eligibility. Past decisions must
   have settled before the cutoff. Exact prices and balances
   come from structured records, not from a generated answer.
3. **Compare two searches.** Use PostgreSQL full-text search for exact
   terms and identifiers with explicit identifier filters. For meaning,
   test [pgvector hybrid search](https://github.com/pgvector/pgvector#hybrid-search)
   in the same database. For example, “weaker rupee” might retrieve
   “higher dollar-denominated lease costs” even without matching words.
   Merge the two ranked lists with reciprocal rank fusion, which rewards
   high ranks without assuming the scores have the same scale. Test a
   reranker only if the best evidence still lands too low.
4. **Separate model permissions.** pgvector stores and compares vectors;
   it does not create them. No local language model is required. Without
   an approved embedding service, use text search and label it as such.
   Hand-written test vectors can check the plumbing, not semantic quality.
   If permitted, evaluate embeddings on real query languages, company
   aliases and financial terminology. Version the model, dimensions and
   chunking rules. Re-embed into a separate index when changing models;
   never compare vectors from different embedding spaces.
5. **Generate only if separately authorised.** Pass only eligible excerpts
   and IDs to the reader. Require verifiable citations, abstain on missing
   evidence, and keep the output out of accounting and risk policy.
   If no reader is authorised, return ranked passages without a summary.
6. **Evaluate before using in forecasts.** Use fixed questions with known
   relevant documents, including a late filing, ambiguous company name and
   no-answer case. Compare text-only, vector-only and hybrid retrieval on
   recall at five, citation correctness, 95th-percentile latency and cost.
   Require zero restricted or future passages. In D2 compare forecasts
   with and without retrieved context on the same unseen sessions. Better
   search is not evidence of better returns.

For multi-hop questions such as *oil → airline costs → hedged exposure*,
store dated, sourced edges in PostgreSQL and construct the eligible graph
with NetworkX. Compare graph-assisted retrieval to hybrid search on those
questions before adding a graph database. Graph-based retrieval does not
require a specific GraphRAG product.

### 3. Replay without future knowledge

For the ten-year illustration, **train 2017 Q4–2019 Q3, tune 2019 Q4, test
2020 Q1**. Advance one quarter and repeat. Use eight training quarters for
four or ten years, four for three years; reserve 2025 for one final check.
Use COVID and the 2022 invasion as *evaluation periods*, not future-aware
flags. The shorter windows cannot test their onset with adequate prior data.

```text
for each chronological fold before the reserved year:
    keep all instruments on the same date together
    construct each row from evidence available at that row's cutoff
    purge overlapping horizons and labels not known before each boundary
    fit imputation, scaling, feature selection and model on training only
    select settings on tuning dates; calibrate on separate earlier predictions
    freeze model, thresholds, fees and risk policy before test
    for each test session in order:
        append only previously available outcomes to this book's memory
        freeze snapshot; retrieve eligible cases; predict and timestamp
        check risk; record hypothetical order or reason for skipping
        reveal subsequent prices in time order; simulate eligible fills
        score all valid forecasts, including skips, once labels arrive
    log data hashes, model, settings, failed trials and results in MLflow
```

In replay use documented historical availability and a declared ingestion
delay; never pretend today's download arrived years ago. In forward operation
require both publication and actual receipt by cutoff. If historical
availability cannot be established, exclude the input. Once the procedure
is fixed, evaluate the sealed year once. If it influenced the design, obtain
new untouched dates. Replay intervening dates separately, then start a fresh
virtual book with zero positions; never carry over simulated profits.

### 4. Convert probabilities into accountable paper decisions

- **Expected net INR** = `quantity × (p × mean_gain − (1 − p) × mean_loss) − round_trip_cost`.
  Estimate positive gain and non-negative loss magnitudes per share from past
  eligible observations only. For example, `10 × (0.60 × ₹5 − 0.40 × ₹3) − ₹24`
  is **−₹6**. Skip despite a 60% rise probability. Require an extra margin for
  uncertainty and estimate costs using information available before entry.
- Cap each position, sector exposure, turnover and total drawdown under a
  versioned, non-editable policy. Start long-only, whole shares, no leverage,
  sufficient settled cash. Missing prices, limits or costs mean **skip**.
  Reserve for price gaps; recheck affordability at the actual simulated fill.
- Forecasting the open is **not** a guarantee of filling there. Simulate only
  after a decision using eligible quotes, liquidity, price bands, spread and
  slippage. Model partial or absent fills. With daily bars only, label a next-open
  approximation explicitly and stress it. Respect dated settlement and sell
  eligibility; if exit is blocked, keep the holding and risk visible.
- Book dated brokerage, exchange fees, STT, GST, stamp duty, SEBI and applicable
  depository fees once. Keep prediction labels separate from cash flows.
  Reconcile settled/unsettled cash, shares and marked equity after each event.
  The fictional fixture must yield ₹1,00,000 → ₹94,988 plus 10 shares → ₹99,996.

### 5. Automate, observe and recover

Node-RED is the **one** scheduler. It calls private FastAPI `POST /runs` with
run ID, session, cutoff, mode, book and experiment version. Poll `GET /runs/{id}`.
The Python worker checkpoints each stage. Persist pause/resume/cancel requests
and check them between stages. Reject changed inputs under the same ID.
Use a PostgreSQL transaction and a unique economic event key (book, session,
instrument, decision and fill sequence) so a retry cannot spend twice, even
after a crash. Only the simulator writes accounting entries. SQLite is an
isolated test option, not a second operational ledger.

Streamlit reads committed forecasts, reasons for skips, data age, costs,
unresolved positions, net performance and drawdown. Add Prometheus → Grafana
for stale feeds, failed jobs and latency when unattended. Prefer
[Docker Compose for supported services](../DEPLOYMENT.md#what-goes-inside-docker)
from D1, with persistent storage and tested backups. Move to a VPS only if data rights
and availability justify it.

**Example automatic acceptance policy, not a validated trading rule:** record
outcomes daily; queue at most one challenger per monthly review. Run separate
current and challenger books on identical dates. Pre-register one evaluation
window of at least 120 new sessions and 30 completed trades per active book;
those counts alone do not prove significance. Require all of the following:

- No future-data, duplicate-fill, risk or reconciliation failures.
- Lower mean Brier score `mean((p − y)²)` than the current model and frequency
  baseline, with a paired 95% interval for the improvement above zero. Resample
  blocks of consecutive sessions, keeping all stocks for each day together.
  Check calibration: predictions near 60% should rise about 60% of the time.
- Better net return than the current book after costs and a doubled-slippage
  stress, no worse peak-to-trough drawdown, and compliance with fixed turnover
  and exposure caps. Also report cash, buy-and-hold and crisis-period results.

If uncertain, keep the current version. Count rejected trials; limit repeated
testing and require new evidence for the next candidate. Switch only between
runs. On a policy breach, pause new entries, preserve existing positions and
reconcile; revert to the previous validated version only if inputs are sound.
Learning may change a model, **never** its own limits or the paper-only boundary.

### Two-way Obsidian Secondary Brain (`obsidian_bridge.py` — `MEM-001`, `RES-001`)

`obsidian_bridge.py` connects an explicit local vault directory across two
strictly separated folders without turning Markdown into a mutable database or
polluting pre-cutoff primary evidence:

1. **Read-only human notes (`vault/human-notes/*.md` -> `research_v1.human_leads`):**
   `ingest_human_vault_notes()` reads only explicitly selected `.md` filenames
   inside `vault/human-notes/`, rejects path traversal (`..`, `/`, `\`) and
   symlinks, leaves source files byte-identical, and records attributed entries
   in `research_v1.human_leads` (`origin='obsidian_vault'`,
   `trust_level='unverified_lead'`). Re-running on unchanged files reuses the
   saved SHA-256 digest without duplicating rows, and human notes never enter
   `research_v1.evidence_documents`.
2. **Derived agent exports (`vault/agent-knowledge/{events,companies,lessons}/*.md`):**
   `export_assessment_briefs()` verifies the canonical `AdvisoryAssessment`
   digest before rendering YAML provenance frontmatter (`derived_export: true`,
   `primary_evidence: false`, `assessment_id`, `cutoff_ist`, `policy_status`)
   and Obsidian `[[WikiLinks]]`. `export_approved_lesson()` exports only
   `r2p_review`-approved, non-revoked lessons (`review_revocations` checked) and
   rejects draft, demonstration, or rolled-back lessons. Exported files under
   `vault/agent-knowledge/` are never read by `ingest_human_vault_notes()`.

### Cross-sector joint factor-exposure caps (`multi_position.py` — `RISK-001`)

Alongside per-issuer (`INR 15,000`), per-sector (`INR 25,000`), settled-cash
buffer, liquidity impact, daily-loss, and drawdown gates, `multi_step()` in
[`multi_position.py`](../src/agentic_trading_lab/multi_position.py) enforces
independent cross-sector factor-exposure caps (`DEFAULT_FACTOR_CAPS`:
`oil`, `usdinr`, `rates` at `INR 18,000` weighted directional exposure, or
caller-supplied `factor_caps`) via `DatedExposureGraph.factor_sensitivity()`:

- **Cross-sector aggregation:** Same-direction sensitivity (`|sensitivity| *
  notional_inr`) is summed across all surviving holdings and reservations
  regardless of sector label (for example `"Passenger airlines"` and `"Air
  cargo"` sharing negative crude-oil or USD/INR lease exposure). Breaching a
  factor cap vetoes new `BUY` reservations and opening executions with
  `Joint factor cap (<factor>)`.
- **Independent mandatory exit continuity:** Held-position exit and reduction
  reviews (`EXIT` / `REDUCE`) always execute prior to and independently of
  entry reservations and factor-cap vetoes so risk-reducing exits are never
  blocked.

### Settled counterfactual learning & RL/bandit simulator parity (`error_drift.py`, `gym_paper_env.py`, `contextual_bandit.py` — `LRN-001`, `LRN-002`)

- **Idempotent settled counterfactual scoring (`evaluate_settled_counterfactuals`):**
  Scores `executed`, `rejected`, and `deferred` candidates net of simulated
  round-trip costs strictly once per settled `(session, code)` (`settled_at <
  as_of`) without creating portfolio or ledger fills (`ledger_fills_created =
  0`, `activates_change = False`). Recurring net-after-cost misses and linked
  `human_leads` persist deduplicated `DraftHypothesis` proposals with 95%
  session-bootstrap uncertainty intervals and unseen post-window evaluation
  starts enforced by `validate_unseen_draft_trial()`.
- **RL & contextual bandit parity (`validate_disjoint_rl_splits`, `validate_bandit_episode_parity`):**
  `build_fictional_rl_episode()` assigns pairwise disjoint session dates and
  distinct candidate price paths per variant (`validate_disjoint_rl_splits()`
  rejects overlapping dates or duplicate paths). `PaperTradingGymEnv` executes
  mandatory `due_exit_codes` strictly before partial reductions (`action == 4`)
  or buys, and masks/vetoes buy actions whenever any held position has `mark is
  None`. `build_fictional_bandit_episode()` and `simulate_disposable_policy()`
  enforce single-instant parity between `step[i].next_open_marks` and
  `step[i+1].open_quotes` at the identical `t+1` `09:16 IST` instant.



