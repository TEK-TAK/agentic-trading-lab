# Agentic Trading Lab

**Project Brain** helps you explore how an Indian stock market research agent
chooses a stock, explains a decision and tracks the result using virtual rupees.
**It does not place real broker orders.**

The default example runs offline with fictional data. An optional, separately
installed application can read market quotes and simulate trades.

| What would you like to do? | Start here |
| --- | --- |
| Explore without installing anything | Open [the visual tour](docs/lab-explorer.html) in a browser from your checkout, or [read a sample trade](vault/Example.md). |
| Try a trade with Python | [Run the offline example](#quick-start-supported-default-path-offline) |
| See how stocks are selected | [Try the fictional market scan](LAB-GUIDE.md#try-the-offline-market-scan) |
| Check an existing installation | [Open the dashboard and check the feed](#check-an-existing-installation) |
| Set up or maintain the application | [Operator and developer guide](LAB-GUIDE.md) |

## Quick start: supported default path (offline)

From the repository root, use **Python 3.12 or newer with SQLite**.
No Docker, broker account, API key or internet connection is needed.

**Linux / WSL**

```bash
PYTHONPATH=src python3.12 -B -m agentic_trading_lab run-example
```

**Windows PowerShell**

```powershell
$env:PYTHONPATH = "src"
py -3.12 -B -m agentic_trading_lab run-example
```

Use your installed Python version if newer. If you see `No module named
'_sqlite3'`, choose a Python installation that includes SQLite.

### What should I see?

The example buys 10 fictional shares at ₹500 and sells them at ₹502.
The price gain is ₹20, but the two orders cost ₹24 in fees. **The result
is a ₹4 loss**, leaving ₹99,996 of the original ₹1,00,000.

Look for `SETTLED` and `ledger_event_count_after_retry: 2` in the output.
The example runs twice to check that a retry does not duplicate the buy or
sell. This tests accounting, not investment performance.

## Check an existing installation

These links work on the machine running the optional paper application.
Opening them does not start the services or arm a mission.

1. Open [API health](http://127.0.0.1:18800/health). A response means the
   application is reachable, not that it has current prices.
2. Check [market readiness](http://127.0.0.1:18800/ready). Look for
   `status: ready` and `market_feed_ready: true`. If you see `degraded` or
   HTTP 503, check the last successful feed time before relying on prices.
3. Open the [trading dashboard](http://127.0.0.1:18510). Check the mission
   state, last decision, open positions and available cash. **T+1** is money
   from sales awaiting settlement, not a loss or cash available to spend.

For schedules, open [Node-RED](http://127.0.0.1:18880). For installation or
recovery, read the [owner instructions](LAB-GUIDE.md#optional-live-market-virtual-money-stack-not-the-default-setup)
first. The startup script recreates services; it is not a status check.

## How does the agent choose a stock?

1. **Scan.** Look for price and volume changes. Include existing holdings
   and narrow the list to at most 20 instruments for deeper analysis.
2. **Research.** Combine price history with available company information,
   news and previous lessons. Estimate whether the opportunity covers costs.
3. **Decide.** An AI review can reject an idea. Separate risk checks can
   block an order even when the analysis looks favourable.
4. **Simulate and review.** Record virtual fills and fees. After settlement,
   use the result to adjust future trade sizes. Track skipped ideas separately.

**What’s still missing:** a complete pre-market briefing, detailed research
for every company, independent analyst reports and evidence that the strategy
improves over time. See the [roadmap and acceptance checks](LAB-GUIDE.md#roadmap-to-the-intended-self-improving-investment-agent).

## Project Brain architecture

The dashboard sends requests through Node-RED. The Python API runs the
research, risk checks and simulator. Upstox supplies data, not execution.

<details>
<summary>Show the detailed architecture diagram</summary>

```mermaid
flowchart TD
    USER["Owner"] --> UI
    subgraph APP["Application services"]
        UI["Trading dashboard"] --> NR["Node-RED relay and scheduler"]
        NR -->|Commands and scheduled checks| API["Project Brain API"]
    end
    subgraph INT["Intelligence inside the Python API"]
        SCAN["Market scanner"] --> TECH["Price, volume and volatility"]
        SCAN --> FUND["Focused fundamentals, news and flows"]
        TECH --> ML["LightGBM or rule-based estimate"]
        ML --> RANK["Rank opportunities after costs"]
        RL["LinUCB position sizing"] -->|Allocation| RANK
        RANK --> CRITIC["Bull, Bear and Critic review"]
        CRITIC -->|Proposed entry| RISK["Portfolio and risk checks"]
        SCAN -->|Stop or target exit| RISK
        RISK -->|Allowed orders| OMS["Virtual order simulator"]
        OMS -->|Closed and settled outcomes| RL
    end
    API --> SCAN
    UP["Upstox read-only data"] -->|Quotes and candles| SCAN
    UP -->|Company and market evidence| FUND
    FUND --> DB[("PostgreSQL + pgvector")]
    DB -->|Dated evidence and lessons| CRITIC
    CRITIC <-->|AI review| OMNI["OmniRoute"]
    OMNI <--> VIO["VIO AI"]
    OMS -->|Paper fills and entry context| DB
    DB -->|Replay on restart| RL
```

</details>

## Further reading

- [Architecture and daily workflow](docs/product-architecture.md) — follow a decision from market scan to settlement.
- [Operator and developer guide](LAB-GUIDE.md) — find lab exercises, test commands and setup instructions.
- [Deployment and recovery](DEPLOYMENT.md) — verify or restore an installation.
- [Market data and paper trading](docs/market-data-and-paper-trading.md) — understand sources, costs and model evaluation.
- [Requirements](docs/requirements.md) and [release gates](docs/release-gates.md) — check what counts as complete.
