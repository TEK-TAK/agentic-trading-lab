# Deployment handoff: gateway first, paper trading independent

## Start here on the preview

**Next task: 5.1 only — find the first failed connection.** PC B reported
that OmniRoute became healthy inside Docker. The local UI is **not yet
verified**. This is not a demonstrated RAM failure or a reason to switch
images. Use `wip/d2-d3-tools`, not `main`. Keep `main` as the D1 baseline.
The old fix commit `a17f230` is already included at `b499874`. Do not
recreate its branch, switch worktrees or merge the preview into `main`.

**Copy into GitHub Copilot Agent mode.** Replace `EXPECTED_SHA` with the
full preview revision supplied by the owner. No other chat history needed.

> Verify clean `wip/d2-d3-tools` at EXPECTED_SHA. Run **5.1 only** in one
> authorised WSL Bash session. Start only the isolated gateway. Check its
> network, both container addresses and actual port mapping. Test WSL HTTP
> before native Windows HTTP/UI, all while it runs. Confirm no provider
> requests. Always stop the test gateway and verify shutdown. If blocked,
> report the first failed check; do not implement a proposed repair. Only
> after all checks pass verify worker independence. No downloads, logins, provider
> files, other profiles, host changes, commits or pushes. Return a short
> local report, not raw logs.

**Jump to [the procedure](#gateway-check-51)**, not the cache instructions.
The [diagnosis table](#classify-the-first-failure) explains the evidence.
Have the Windows operator ready before starting; a probe on another PC,
in a remote browser or after shutdown cannot test this PC's localhost.
See the [PC map](#pc-b-what-should-be-visible) for the setup sequence and
the [repair decision](docs/deployment-review.md#gateway-repair-proposal)
for what to propose **after** reporting the results.

**Why this order?** We are checking the development tools first, not
putting AI in charge of trading. See the [workflow diagram](docs/lab-explorer.html#workflow).

```text
Setup order:   check gateway -> review account needs -> prove independence
Coding later:  compatible client <-> OmniRoute <-> one approved model API
Paper run:     manual Node-RED -> FastAPI -> Python -> PostgreSQL -> Streamlit
```

Starting the gateway is not a model call. A person's Google login is not
an API key. Node-RED coordinates the manual run; it does not connect
every account. The [workflow tests](docs/local-service-api.md#node-red-manual-flow)
already cover manual run, status and retry. No timer or model is required.

### PC B: what should be visible

**Reference, not a startup list.** A Git pull transfers definitions, not
images, local credentials, volumes or running applications. The base
[D1 deployment](compose.yaml) starts a private database, not a website.
The worker command exits when finished. The HTML explorer is an offline
guide, not a live console. Earlier isolated tests stopped their services.

```text
Windows: browser and native PowerShell on the deployment PC
    |  http://127.0.0.1:<port> only while that service is running
    +-- Native Engine in Ubuntu: WSL localhost forwarding -> Docker port
    +-- Docker Desktop backend: Windows port -> Linux VM -> container

WSL: Git checkout + Bash + Compose -> ONE intended local Docker engine
    |  5.1 only: isolated OmniRoute, no database or provider account
    |  Separate paper startup: local secrets + image -> db -> migrations
    |                          -> fictional fixtures -> API -> Node-RED
    +  Manual request: Node-RED -> api:8000 -> simulator -> db:5432
```

Confirm which backend owns the port; do not install a second engine.
WSL then Windows is the **test order**, not a claim that Desktop routes
Windows traffic through the Ubuntu terminal. For an existing deployment,
preserve its data and credentials; do not repeat [first start](#first-start).

| Windows view | What connects behind it | Evidence, not current uptime |
| --- | --- | --- |
| OmniRoute `:20128` | Development UI only, outside the paper workflow | Reported healthy inside Docker; publication and Windows rendering unresolved. **Only target now.** |
| Node-RED `:1880` and API `:8000/health` | Manual controls call the authenticated API by service name. The API runs simulator code; health returns data, not a dashboard. | Run, retry, status and restart tested. Safe mode on startup; no timer. |
| Streamlit `:8501` | Reads curated PostgreSQL views, not the Node-RED editor | Page rendered. Linking evidence to each run remains open (4.2). |
| MLflow `:5000` | Experiment tracking, not the paper ledger | 4.1 recorded a persisted fictional experiment. This does not prove automatic research logging or replay. |
| Grafana `:3000` | Queries private Prometheus, which reads `api:8000/metrics` | 4.3 recorded loopback access and an API scrape. Recheck each host; `tools_loopback` publishes the UI, `tools_private` reaches Prometheus. |
| Obsidian desktop | Local Markdown; only explicitly scoped notes may be indexed | Indexing tested; native app and project vault check pending (1.3). |

PostgreSQL and Prometheus have **no host ports**. pgvector is a database
extension; DuckDB, pandas, scikit-learn and LangGraph are libraries in the
shared Python image. None needs a separate Windows server or Google login.
See [account boundaries](#account-map) and [later profiles](#d2d3-local-tool-overlay-development-branch-only).

[Spec-driven development](#development-only-spec-driven-development-sdd)
separates **defined** (Compose), **tested** (recorded behaviour) and
**accepted** (all checks passed). For example, a retry must leave two
ledger events, and opening the gateway alone cannot close 5.1. The
[checklist](openspec/changes/full-local-tool-stack/tasks.md) and a local
report track evidence, not live status. Integrated operation is still 6.1–6.3.

### Cache the gateway image if missing

**Separate prerequisite, not part of offline startup.** `docker image inspect`
checks only the selected Docker engine. “No such image” does not mean
Docker is broken, the registry rejected a pull or a downgrade is needed.
Git transfers the configuration, not Docker images.

This is not the next step for the reported healthy container. First rule out
a different shell, insufficient Docker access or a different engine. A
failed daemon request is **not** evidence of a missing image.

Skip to [step 1](#gateway-check-51) first. Return here **only** if it confirms a
missing local tag and the owner approves **one** method on the target PC.
For a permission, daemon or context error, stop and report it instead.
Use the same approved WSL Docker engine for inspection, preparation and
testing. On PC B use the `engine` array from 1A in place of `docker`
below. Do not replace an existing tag, switch to `latest`, change the
registry, install via npm or start any service during preparation.

**A. Online (preferred).** From WSL on the deployment PC, pull just the
image named in [the overlay](compose.tools.yaml). This does not start it.

```bash
docker image pull cheaperinference/omniroute:3.8.55
docker image inspect cheaperinference/omniroute:3.8.55 \
  --format '{{.Os}}/{{.Architecture}} {{.Id}} {{json .RepoDigests}}'
```

The [Docker Hub tag](https://hub.docker.com/r/cheaperinference/omniroute/tags?name=3.8.55)
was checked on 18 December 2026 for `linux/amd64` and `linux/arm64`.
Compare the pull's `Digest:` with this **registry index digest**, not
the local image ID or a platform-specific manifest digest:

```text
sha256:92329fb56a0bc7f938e6919e53c678f925e88f6f2933de96b8a36373104d1ac1
```

Compare the image platform with `docker version --format '{{.Server.Os}}/{{.Server.Arch}}'`.
If the pull fails, requests login, or the digest or platform cannot be
confirmed, stop before startup. Report the sanitised error or mismatch
for owner review. Do not retry with another tag or bypass network policy.

**B. Offline transfer (alternative, separately approved).** On an approved
source machine with the same Linux architecture, use the exact image
verified as above. In a new directory **outside Git**, export just that tag:

```bash
docker image save --output omniroute-3.8.55.tar cheaperinference/omniroute:3.8.55
sha256sum omniroute-3.8.55.tar
```

Transfer the archive through an approved channel. Obtain the expected
archive checksum, source platform and local image ID separately from the
trusted sender. On PC B run `sha256sum omniroute-3.8.55.tar` and compare
before loading. Do not load on mismatch. The archive checksum is **not**
the registry digest. No registry upload, volume or account export is needed.

```bash
docker image load --input omniroute-3.8.55.tar
docker image inspect cheaperinference/omniroute:3.8.55 \
  --format '{{.Os}}/{{.Architecture}} {{.Id}}'
```

Require the same platform and image ID as the sender. For either method,
record the cache result in the local report, return to the repository root
and **restart [5.1](#gateway-check-51) from step 1**. If the tag is still
missing, report **BLOCKED** rather than repeating the download. A successful
pull or load is not a gateway pass.

### Gateway check 5.1

**Acceptance is a sequence, not a single green health icon.** Use the
existing WSL2 preview checkout. Run one command at a time. Never start all
profiles. No downloads, sign-in, provider files, model calls, host changes
or changes to the working deployment. Do not run `up` without a service.

```text
Same WSL shell + Docker engine
  -> running test container -> actual loopback publication -> WSL HTTP
  -> Windows HTTP -> Windows browser -> stop and confirm stopped
  -> only if verified: independent worker and isolated ledger retry
```

**1A. Preflight: use one terminal and one Docker identity.** In WSL Bash
from the repository root, confirm the branch, owner-supplied full SHA and
clean tree. Keep this terminal open through shutdown: `CHECK`, `engine`
and `gateway` are shell variables, not global settings. A fresh Copilot
terminal can have different groups, Docker context or environment. If the
operator already uses an approved secure sudo prompt for this engine,
substitute `engine=(sudo -A docker)` for `engine=(docker)` **before**
the first Docker command. Never alternate between the two.

```bash
git status --short --branch
git rev-parse --verify HEAD
engine=(docker)
"${engine[@]}" context show
"${engine[@]}" version --format 'Engine={{.Server.Version}} {{.Server.Os}}/{{.Server.Arch}}'
"${engine[@]}" info --format 'Platform={{.OperatingSystem}}'
"${engine[@]}" compose version
"${engine[@]}" compose ls -a
"${engine[@]}" ps --format '{{.Image}} {{.Ports}}'
command -v curl
ss -ltn 'sport = :20128'
free -h
df -h .
```

Use that array for Compose, inspect and stop. On access denial stop:
have the operator restore the approved shell/session, then repeat 1A.
Do not modify groups, sockets, Docker context, firewall or WSL settings.
Record whether the engine is native in WSL or Docker Desktop. Context name
alone is not sufficient. If the operator cannot confirm the intended local
backend, stop before startup. Record `wslinfo --networking-mode` if already
available, otherwise `unknown`; do not install anything to obtain it.
Do not print environment variables or credentials.

In **Windows PowerShell on PC B**, check availability before startup:

```powershell
Get-NetTCPConnection -State Listen -ErrorAction Stop | Where-Object LocalPort -eq 20128 | Select-Object LocalPort
Get-Command curl.exe -ErrorAction Stop
```

Require port 20128 free on both sides and an accessible, approved local
engine. Stop if another instance owns the port. A free port **before**
startup says nothing about forwarding **after** startup. `ss` is supporting
evidence only: Docker can forward traffic without a userspace listener.

**1B. WSL: verify the isolated project.** Use Compose 2.24.4+ with
`!override` support. The [test override](compose.gateway-check.yaml) must
be last. It removes the provider file, uses temporary data, disables
restart and keeps the gateway on a dedicated internal network.
`--env-file /dev/null` skips the checkout's default `.env`.

```bash
CHECK="gateway-check-$(date -u +%Y%m%d%H%M%S)"
echo "$CHECK"
"${engine[@]}" ps -a --filter "label=com.docker.compose.project=$CHECK" --format '{{.Names}}'
gateway=("${engine[@]}" compose --env-file /dev/null -p "$CHECK" -f compose.yaml -f compose.tools.yaml -f compose.gateway-check.yaml --profile development-gateway)
"${gateway[@]}" config --no-env-resolution --quiet
"${gateway[@]}" config --no-env-resolution --images omniroute
"${engine[@]}" image inspect cheaperinference/omniroute:3.8.55 \
  --format '{{.Os}}/{{.Architecture}} {{.Id}} {{json .RepoDigests}}'
```

Require no existing test container, valid configuration and exactly
`cheaperinference/omniroute:3.8.55` from `config --images omniroute`.

| Inspection result | Next action |
| --- | --- |
| Matching cached image verified by registry digest or approved transfer record | Skip preparation. Continue to step 2 with `--pull never`. |
| `No such image` after successful daemon access on the intended engine | Report **BLOCKED**. Only a separate owner-approved [cache procedure](#cache-the-gateway-image-if-missing) may download or load it. Restart 1A afterwards. |
| Any other error, mismatched tag or unverified image | Stop and report the discrepancy. Do not overwrite, retag or start it. |

Do not use the normal gateway volume, load account files or display
expanded config, container environments, authentication screens or raw logs.

**2A. WSL: start only the test gateway.** Have Windows PowerShell ready.
Agree how to observe provider request attempts from startup through
shutdown using existing approved local diagnostics. Include failed or
blocked attempts. If there is no such visibility, still collect the
connectivity evidence, but mark provider silence **UNVERIFIED** and skip
the worker. Never send a test prompt to establish this.
Run interactively, not as an unattended script that exits before cleanup.
Allow up to five minutes after startup for observation. On failure or
timeout, record the first failing boundary and go to **2E** after the
applicable diagnostics below. Do not proceed to worker tests.
If the operator is unavailable, stop the gateway rather than wait in chat.

```bash
date -u
"${gateway[@]}" up --no-deps --no-build --pull never --wait --wait-timeout 90 -d omniroute
echo "Startup exit=$?"
"${gateway[@]}" ps --all
CID=$("${gateway[@]}" ps --all --quiet omniroute)
echo "Test container: $CID"
```

Even if `up` timed out, collect `ps` and the container state if available.
If there is not exactly one test container ID, skip all `CID` commands and
go to **2E**. Inspect the state even for an exited container:

```bash
"${engine[@]}" inspect --format 'running={{.State.Running}} health={{.State.Health.Status}} oom={{.State.OOMKilled}} exit={{.State.ExitCode}} restarts={{.RestartCount}}' "$CID"
```

Require startup exit 0 and only the new `omniroute` running and healthy
in this project. Otherwise go to **2E**. Keep a short ID **locally** to
match observations. Sample this container only; this is not peak usage.

```bash
"${engine[@]}" stats --no-stream --format 'memory={{.MemUsage}} cpu={{.CPUPerc}}' "$CID"
```

**2B. WSL: separate the app listener from Docker port publication.**
First confirm the running container has only the expected project bridge.
Keep names and IDs local; report only whether they matched.

```bash
"${engine[@]}" inspect --format 'networks={{len .NetworkSettings.Networks}}{{range $name, $net := .NetworkSettings.Networks}} {{$name}}{{end}}' "$CID"
"${engine[@]}" network inspect --format 'driver={{.Driver}} internal={{.Internal}} endpoints={{len .Containers}}' "${CHECK}_omniroute_private"
"${engine[@]}" inspect --format 'requested={{json .HostConfig.PortBindings}} active={{json .NetworkSettings.Ports}}' "$CID"
"${gateway[@]}" port omniroute 20128
```

Require `networks=1` with `${CHECK}_omniroute_private`, `driver=bridge
internal=true endpoints=1`, and `ports: !reset []` (`requested=null` or
`{}`, `active={}`) on `omniroute`, since native Linux Docker skips host
port mappings on `internal: true` bridges. On an inspection error,
unexpected network, additional endpoint or public binding go straight to
**2E**.

Docker's health check calls `/` inside the container and accepts even
HTTP 404. Check the [pinned health path](https://github.com/cheaper-inference/OmniRoute/blob/v3.8.55/scripts/dev/healthcheck.mjs)
on **two addresses belonging to this same container**. The second checks
whether the app answers on the interface Docker would deliver traffic to.
Neither is a WSL host test. Do not copy container IPs into Windows URLs.

```bash
"${gateway[@]}" exec -T omniroute node --input-type=module -e '
import { networkInterfaces } from "node:os";
const addresses = Object.values(networkInterfaces()).flat()
  .filter(a => a.family === "IPv4" && !a.internal);
if (addresses.length !== 1) {
  console.error("Expected one container IPv4 interface; stop the test");
  process.exit(1);
}
for (const [label, host] of [["loopback", "127.0.0.1"], ["interface", addresses[0].address]]) {
  const result = await fetch(`http://${host}:20128/healthz`, {
    redirect: "manual", signal: AbortSignal.timeout(5000)
  }).then(r => r.status, error => error.cause?.code ?? error.name);
  console.log(label, result);
  if (!(result >= 200 && result < 300)) process.exitCode = 1;
}
'
```

Require two 2xx results. On native WSL Docker Engine, once both in-container
checks pass, start the unprivileged fixed-destination loopback relay pinned to
this exact `$CID`'s `${CHECK}_omniroute_private` IPv4 address (never print the
IP or mount the Docker socket):

```bash
CID_IP=$("${engine[@]}" inspect --format "{{(index .NetworkSettings.Networks \"${CHECK}_omniroute_private\").IPAddress}}" "$CID")
/usr/bin/python3 scripts/gateway-check-relay.py "$CID_IP" &
RELAY_PID=$!
ss -ltnp 'sport = :20128'
```

Require `127.0.0.1:20128` owned solely by `RELAY_PID` while `omniroute`
remains on its single `internal: true` bridge with zero internet egress.

**2C. WSL first, while running.** Run these commands in that same Linux
terminal, **not** a browser tool, PowerShell or a second PC. They send a
local GET without credentials, body output or following redirects.

```bash
date -u
curl -q --noproxy 127.0.0.1 --connect-timeout 3 --max-time 8 -sS -o /dev/null -w 'WSL health HTTP %{http_code}\n' http://127.0.0.1:20128/healthz
echo "WSL health curl exit=$?"
curl -q --noproxy 127.0.0.1 --connect-timeout 3 --max-time 8 -sS -o /dev/null -w 'WSL UI HTTP %{http_code}\n' http://127.0.0.1:20128/
echo "WSL UI curl exit=$?"
"${engine[@]}" inspect --format 'running={{.State.Running}} health={{.State.Health.Status}} oom={{.State.OOMKilled}} restarts={{.RestartCount}}' "$CID"
```

Record both HTTP codes, exit codes and sanitised errors immediately.
`000` means no HTTP response; exit 7 means connection failed, 28 a timeout.
An HTTP error still proves a server responded, not that the UI works.
Require a stable running instance, verified loopback listener (`RELAY_PID`
on native WSL or active loopback mapping), health 2xx and a 2xx page or
expected local redirect. Otherwise go to 2E. Do not label a failed WSL
check a Windows failure.

**2D. Native Windows, same PC, same time window.** Keep the WSL terminal
and service running. Ask the operator to run this in Windows PowerShell:

```powershell
(Get-Date).ToUniversalTime().ToString('o')
curl.exe -q --noproxy 127.0.0.1 --connect-timeout 3 --max-time 8 -sS -o NUL -w 'Windows health HTTP %{http_code}\n' http://127.0.0.1:20128/healthz
"Windows health curl exit=$LASTEXITCODE"
curl.exe -q --noproxy 127.0.0.1 --connect-timeout 3 --max-time 8 -sS -o NUL -w 'Windows UI HTTP %{http_code}\n' http://127.0.0.1:20128/
"Windows UI curl exit=$LASTEXITCODE"
```

Require the same success criteria as WSL. Then open
`http://127.0.0.1:20128/` in a **native Windows browser on PC B**. Confirm
the expected local OmniRoute page or sign-in screen renders. Do not sign in,
follow external redirects, configure a provider or submit a prompt. No
screenshots of account details. If the browser's location is unknown, mark
the UI **UNVERIFIED**. Confirm no provider requests using approved local
observation. Record only the observation method and outcome. Blocked egress
alone does not prove the application never tried to contact a provider.

**2E. WSL: always stop this test, including on errors.** Where available,
record the final state for the same running `CID` before stopping. If
there is no running test container, skip directly to the stop block.
Use the same project array even if `up` failed. Never substitute a different
project or a broad stop. If access was lost, ask the authorised operator
to confirm shutdown of this exact test project and leave 5.1 blocked.

```bash
date -u
"${engine[@]}" inspect --format 'running={{.State.Running}} health={{.State.Health.Status}} oom={{.State.OOMKilled}} restarts={{.RestartCount}}' "$CID"
"${engine[@]}" stats --no-stream --format 'memory={{.MemUsage}} cpu={{.CPUPerc}}' "$CID"
```

Run the stop block even if either observation above failed:

```bash
[ -n "${RELAY_PID:-}" ] && kill "$RELAY_PID" && wait "$RELAY_PID" 2>/dev/null || true
"${gateway[@]}" stop omniroute
"${gateway[@]}" ps --status running --services
ss -ltn 'sport = :20128'
date -u
free -h
```

Require `ps --status running --services` to succeed with **empty output**,
not an error. If shutdown is uncertain, report **BLOCKED** immediately.
Never remove volumes. Check for changes in health or restart count during
the probes. If any required observation is missing or failed, skip steps
3–4, mark **NOT RUN** and report at step 5. Never use a refusal after
shutdown to diagnose a running service.

**3. Check accounts, not credentials.** Use the matrix below. Record only
`not required`, `available`, `unknown` or `needs approval` per service.
No personal email, login, browser session, token, API key or password in
the repository, chat, gateway test or report.

**4. Prove independence.** With the gateway stopped, use an existing,
approved worker image from the matching build. Do not rebuild a shared tag.
This command runs only the fictional in-memory exercise without a network,
secrets, mounted files or access to the working ledger.

```bash
"${engine[@]}" image inspect agentic-trading-lab-worker:d1 --format '{{.Id}}'
"${engine[@]}" run --rm --pull=never --network none --read-only --tmpfs /tmp \
  agentic-trading-lab-worker:d1 run-example
```

Expect `sqlite-test-only`, `SETTLED`, INR 99,996, two events after retry
and no live orders. This is a worker smoke test, **not** a PostgreSQL
deployment test. For full acceptance, also require a recorded successful
`paper-run` and identical retry on a separate PostgreSQL test project with
the gateway stopped. If that evidence is missing, request a separate
[isolated D1 check](#isolated-d1-verification) and leave 5.1 open. Never
use an existing deployment or its credentials to fill this gap.

**5. Stop here.** Complete a copy of [the form](handoff/REPORT.template.txt)
as `handoff/REPORT-<short-sha>-<attempt>.txt`. Return revision, first failing
boundary, timed probe results, resource observations, provider observation,
shutdown and independent worker evidence. Use **BLOCKED** for missing
permissions or evidence and **FAIL** for a reproducible wrong result.
Keep 5.1 open in both cases. Do not commit, push or start task 5.2.

### Classify the first failure

| First observation | Interpretation and next decision |
| --- | --- |
| Docker server command denied, context changed or Bash array lost | Shell/engine access, not an image or memory failure. Return to the authorised WSL session; repeat 1A before a new attempt. |
| Missing image on a confirmed accessible engine | Cache prerequisite only. Do not reinstall or downgrade Docker. |
| Container exits, restarts or fails loopback `/healthz` | Gateway process problem first. Capture exit, restart and OOM fields. Do not troubleshoot the browser yet. |
| Loopback 2xx but container interface fails | Check app listening address or interface-specific HTTP handling, not Windows forwarding. Report both results. |
| Both container checks pass, requested binding only, active binding absent and WSL fails | Likely Docker publication on the internal-only test network. Return the [repair proposal](docs/deployment-review.md#gateway-repair-proposal) for review. Do not change isolation or Windows settings. |
| Active binding present but WSL fails | Check whether the Docker engine is native WSL or Docker Desktop. Confirm container listener and publishing path, not just the container's own localhost. A remote engine is the wrong test environment. |
| WSL works but native Windows fails | Investigate host forwarding for that engine, WSL mode and local policy. With Desktop, Windows can be the publishing host. Do not assume all traffic passes through WSL. |
| HTTP 3xx, 401/403, 404 or 5xx | A server answered. A redirect is not a rendered UI; 401/403 means access was refused, 404 means the path was not found, and 5xx is a server error. Record the path and code; do not log in. |
| Windows HTTP works but the browser fails | Check browser location, HTTP versus HTTPS, local redirect and rendering. TCP reachability is not a successful page render. |
| UI works but provider silence or shutdown is unverified | Incomplete evidence, not permission to continue. Keep worker checks pending. |
| Worker check fails after confirmed stop | Separate worker image or ledger issue. Do not restart the gateway to make the worker pass. |
| Suspected memory pressure | Use state and measured usage, not tag counts, configured caps or a connection refusal. A container OOM is not automatically host RAM exhaustion. |

Do not disable `internal: true`, attach the gateway to another bridge,
publish on all interfaces, open firewall ports, restart Docker/WSL or
start the full stack for this check. Keep reports local.

### Account map

One owner-controlled project Google identity can reduce sign-in work **only
where the service offers Google sign-in and policy permits it**. This is not
shared authentication across Docker. The owner signs in personally, with
MFA, in the approved app. Use separate service credentials and keep the
recovery method private. The assistant never needs the mailbox or password.

| Tool | Sign-in or access needed | What to do for this check |
| --- | --- | --- |
| OmniRoute `:20128` | Local gateway setup is separate from any upstream model account | No provider login. Do not reuse an existing account store. |
| VS Code / GitHub Copilot | Entitled GitHub account via the native client | Keep the approved sign-in. Do not force Copilot through OmniRoute. |
| Google / OpenAI / Anthropic APIs | Provider-specific project, permitted API access, budget and model entitlement | Inventory only. Google sign-in, a chat plan and API credits are different things. |
| Node-RED `:1880` / Grafana `:3000` | Separate local operator accounts | Not Google sign-in. No changes or new users. |
| FastAPI `:8000` / PostgreSQL | Local bearer token / distinct database roles | Service-to-service access only; never reuse a personal password. |
| Streamlit `:8501`, MLflow `:5000`, Prometheus | Local services; no Google sign-in configured in this preview | Keep private. A loopback mapping is not authentication. |
| Obsidian / OpenSpec | Local Markdown needs no cloud account | No sync, plugins or unrestricted vault mounts. |
| Broker or market-data vendor | Separate identity, rights and read-only entitlement | Not part of this check. No account creation or connection. |

**Next, only on separate instructions:** 5.2 documents the approved account
and secret boundaries without provisioning a provider. Then 1.3 (Obsidian),
4.1–4.3 (tracking, evidence links, monitoring) and 6.1–6.3 (integration).
Keep the [task list](openspec/changes/full-local-tool-stack/tasks.md) open
until each result is evidenced. D2 replay remains a separate proposal.

## Existing D1 worker

**Read this before using an older chat prompt.** D0 is the offline guide.
D1 has been implemented and [archived](openspec/changes/archive/2026-12-18-complete-offline-worker/tasks.md).
Do not recreate D1, initialise OpenSpec again or create the old
`d1/offline-worker` branch. The [base Compose file](compose.yaml) contains
PostgreSQL/pgvector and an explicitly invoked Python worker. Only `db` starts
by default. This is a fictional round trip, not a market replay or a prediction.

| Version | Change since the last handoff | What this proves |
| --- | --- | --- |
| `e1532e7` | D0 guide, Milestone 1 CLI and SQLite exercise | Starting point, **not** the revision to redeploy |
| `3b7ad3e`, `cda198f`, `d597e08` | OpenSpec, private Compose, seven ordered migrations, role-specific connections, run identity, concurrency handling and dated evidence | Source for D1. See [ledger](openspec/specs/paper-ledger/spec.md) and [retrieval](openspec/specs/dated-retrieval/spec.md) requirements. |
| `ad55904` | D1 archive | Completion record on the original PC, not evidence of a successful install on a fresh clone |
| Current D1 correction | Restores the missing [vault module](src/agentic_trading_lab/vault_index.py) imported by the CLI, API and tests, and its [offline tests](tests/test_vault_index.py) | The CLI can start from `main` without borrowing files from a preview checkout. |

**Two searches, different purposes.** `retrieve` uses approval, role, issuer,
horizon, revision, settlement and strict time filters before ranking. D1
vectors are synthetic. `search-vault` searches current Markdown, not a
historical snapshot. Never feed the latter into a historical forecast.
Keep private notes out of tests. No trading account, hosted model, recurring
timer, real prices or real orders are part of this verification.

**For the operator:** open the [full tool connections](docs/lab-explorer.html#connections)
or the [short Windows host diagram](docs/windows-pc.html).
**For GitHub Copilot or Codex:** use the mode in the owner's message. The diagrams describe
the eventual system, not permission to install it. The [offline spec](openspec/specs/offline-starter/spec.md)
describes existing behaviour to preserve, not the D1 implementation.

## Alternative instructions for verification only

After the [Git handoff](#temporary-transfer-between-workspaces), replace
`EXPECTED_SHA` with the full commit ID supplied by the owner on PC A.
Do not infer the expected ID from the target checkout itself.

### Verify D1

> Read DEPLOYMENT.md. Verify the clean checkout at EXPECTED_SHA and run the
> host checks. If authorised, use only the isolated D1 verification project
> in the WSL2 Docker runbook. Do not touch a running deployment. Check the
> acceptance table and fill a new local report. A missing prerequisite or
> skipped database test is BLOCKED, not PASS. Do not implement D1 again,
> enable a timer, connect a provider, commit, push or merge.

### Verify D0 only

> Read DEPLOYMENT.md first. Verify commit EXPECTED_SHA. Run D0 only.
> Follow the numbered checks, correct only permitted minor issues and
> retest. Do not install anything, start services, contact providers or
> change the release. Use handoff/REPORT.template.txt to return the observed
> results as described in step 4. Stop and report any larger issue.

Use a development assistant, not the two read-only trade review profiles.
Use only approved devices, repositories and tools. Do not access Hugging
Face or send project data to external AI services. If the mode is unclear,
verify only; do not edit or provision the host.

## D1 verification sequence

1. Run the [revision checks](#1-verify-the-release), then the
   [standard-library tests](LAB-GUIDE.md#check-the-existing-python-worker).
   Stop on a mismatch. Do not skip to Docker to hide a broken import.
2. Read the [WSL2 prerequisites](#d1-deploy-the-offline-worker-with-docker-compose).
   For verification, **skip the working deployment** and go to
   [isolated D1 verification](#isolated-d1-verification). Do not run
   integration tests against `agentic-d1` or an existing paper book.
3. Record each result below and the exact versions in a copy of the
   [return form](handoff/REPORT.template.txt). Follow
   [the reporting rules](#4-return-this-report-and-stop). Separate
   fresh-test results from claims about an existing deployment.

### D1 acceptance checks

| Check | Required evidence |
| --- | --- |
| Run contract | Preserve `run_id`, `book`, `session`, `cutoff_ist` and `snapshot_hash`. Combine session and cutoff in `Asia/Kolkata` for date comparisons. Return machine-readable status, balances, holdings, costs and stable event keys. Invalid inputs must fail explicitly without partial writes. |
| Accounting | Use exact INR decimal amounts or integer paise. From 100,000 buy 10 at 500 plus 12 fees: 94,988 cash and 10 shares. Sell at 502 minus 12 fees: 99,996 cash, zero shares, gross +20, fees 24, net -4. Reject insufficient funds. |
| Retry and recovery | Use real PostgreSQL, not the SQLite tests alone. Replaying the same request, even concurrently or after an interruption, must return the original result with exactly two events. Reject changed inputs under the same ID and the same economic key under a different ID. Check rollback and unchanged balances. |
| Dated search | Use a fictional Markdown folder. Return evidence IDs and passages using PostgreSQL full-text search. At 09:00 IST include an eligible 08:45 note; exclude a note first available at or after 09:00, a later correction, a draft, a restricted note and an unsettled case. Verify pgvector with synthetic vectors only, applying the same filters. No model calls. |
| Persistence | Restart and reconcile the same events. Restore a backup into a separate disposable test database, confirm balances and event IDs, then retry once with no extra fill. Never restore over the original. |

No D2-D4 work: no equity downloads, live feeds, broker or order integrations,
training, hosted AI, full-vault ingestion, scheduler, API expansion or dashboard.
Report defects, missing permissions or unresolved requirements. **PASS** requires actual
test evidence for every row, not a successful container startup.

## Tool choices and installation locations

**D0 is the browser-only check. Install nothing for it.** A browser
opens the guide. Git verifies which release you received. If either is
unavailable, report it rather than provisioning the machine. The rest is a
design decision table, not a list of commands to run.

PC A is the development workspace. PC B is the target machine. Below,
**Linux host** means Ubuntu inside WSL2 on PC B, or native Linux later.
**From D1, prefer Docker Compose** for services when the engine is approved
and the release supplies tested images and a manifest. **Project environment**
means the Python worker image, or a fresh `.venv` for a supported direct
installation. Never run both copies of the worker.

| Job | Our choice | Alternative or reason to defer | When and where |
| --- | --- | --- | --- |
| Release handoff | Git + browser | No server or WSL to open HTML | D0: Git on both PCs, browser on B |
| Development | VS Code, approved native coding assistant if available, OpenSpec Markdown | Codex or Copilot can help; neither runs the market day. OpenSpec CLI optional. | Editor on A; optional on B for checks |
| Packaging | Docker Compose for supported services | Direct Linux services only with a tested non-container release | D1 onward: Linux host on B |
| Virtual trading | Python simulator + PostgreSQL | Backtrader is a replay alternative. SQLite is for isolated tests, not a second ledger. | D1: worker + separate persistent database |
| Notes | **Obsidian** over local Markdown from the first build | VS Code reads the same files. The worker must work with Obsidian closed. | Native desktop on the notes PC, not a server |
| Historical evidence | Parquet files + DuckDB queries | CSV for exchange/import, not the transaction ledger | D2: private storage + project environment |
| Second brain | PostgreSQL full-text search + [pgvector](https://github.com/pgvector/pgvector#hybrid-search) for hybrid retrieval | An extension, not an embedding model. Keep text search usable without any model. | D1: dated notes and retrieval tests; D2: evaluate against replay |
| Relationship analysis | [NetworkX](https://github.com/networkx/networkx) over dated edges stored in PostgreSQL | Benchmark [rustworkx](https://github.com/Qiskit/rustworkx) for slow algorithms. [Neo4j](https://github.com/neo4j/neo4j) is a database for persistent multi-hop queries, not a faster drop-in Python library. | D2: worker library first; no graph server by default |
| Forecasting | pandas + NumPy + scikit-learn | Test LightGBM against the baseline later; no language model needed | D2: project environment |
| Model history | MLflow | Tracks trials and versions, not account balances | D2: project environment + private artifact storage |
| Visual timer | **Node-RED** | n8n is a replacement, not a second timer. See the decision below. | D3: [Node-RED container](https://github.com/node-red/node-red-docker); Node.js on the host only for direct installation |
| Run interface | Existing CLI; optional FastAPI routes | No HTTP service needed for the standalone simulation | D3: connect Node-RED to the tested API |
| Agent decisions | Python functions first | [LangGraph](https://github.com/langchain-ai/langgraph) for branching, resumable analyst/critic loops. It does not replace the scheduler. | Inside the worker; add only if needed |
| Language-model tools | No hosted reader initially; later a permitted direct API | [LangChain](https://github.com/langchain-ai/langchain) can simplify model/tool integrations. It can work with LangGraph; neither is mandatory for the other role. | Optional worker library after approval |
| Shared tools | Direct lookups first; [MCP](https://modelcontextprotocol.io/) for compatible clients sharing them | Read-only evidence tools only. No raw database access, writes or orders. | Optional adapter; isolate a shared server in its own container if needed |
| Model routing | Native approved access | [OmniRoute](https://github.com/cheaper-inference/OmniRoute) **or** LiteLLM only for multiple permitted APIs. Chat access does not grant API rights. | Optional private development container, separate from trading |
| Viewing results | Streamlit, read-only | Shows positions, decisions and costs, not server health | D3: app container; view in B's browser |
| Service health | Prometheus + [Grafana](https://github.com/grafana/grafana) | [SigNoz](https://github.com/SigNoz/signoz) if one interface for logs, metrics and traces becomes a requirement. Do not deploy both stacks by default. | D3: separate containers before unattended runs |
| AI evaluation | Redacted retrieval metrics first; Langfuse for approved model calls and prompt evaluation | [Phoenix](https://github.com/Arize-ai/phoenix/blob/main/docker-compose.yml) is an alternative with fewer services in its example; check its [Elastic licence](https://github.com/Arize-ai/phoenix/blob/main/LICENSE). | Optional monitoring deployment; no raw prompts or financial records |
| Market access | Fictional data first; authorised snapshots for replay | Upstox is a candidate, not connected. Verify any alternative's data rights. | D4: read-only feed adapter on B; no order endpoint |

**Why Node-RED over n8n?** The scheduler needs a visible timer, an HTTP
request, a status check and a failure branch. Node-RED covers those under
[Apache-2.0](https://github.com/node-red/node-red/blob/master/LICENSE).
[n8n's AI Agent](https://docs.n8n.io/integrations/builtin/cluster-nodes/root-nodes/n8n-nodes-langchain.agent/)
is useful if you want to build model and tool choices on the canvas. Here
Python owns those choices so the same tested code can run with a replay
clock. n8n permits personal use under its [Sustainable Use License](https://github.com/n8n-io/n8n/blob/master/LICENSE.md)
but is not OSI open source. Neither editor improves forecast accuracy by
itself. Keep only Node-RED active.

### What goes inside Docker

| Location | Packaging decision for future releases |
| --- | --- |
| Host / desktop | Git, editor, browser, native Obsidian, approved coding client, optional OpenSpec CLI on A. On B use one approved engine with Compose, in WSL2 or on Linux. |
| D1 baseline | One PostgreSQL service with pgvector available, persistent storage and separate ledger and retrieval permissions. One Python worker image for simulation, ingestion and retrieval. Start manually; no timer yet. |
| Inside the worker | Install pinned Python dependencies once in the image. DuckDB, pandas, NumPy, scikit-learn, NetworkX and optional LangGraph/LangChain are libraries, not one container each. Add FastAPI when the HTTP interface is needed. |
| Additional services | Add MLflow tracking at D2, Node-RED, Streamlit and health monitoring at D3. Enable only services needed for the current release. Keep the workflow editor private. |
| Optional AI services | Keep the development gateway separate. Budget for Langfuse only when tracing is useful: its [reference Compose stack](https://github.com/langfuse/langfuse/blob/main/docker-compose.yml) includes web/worker processes, PostgreSQL, ClickHouse, Redis and object storage. Never give monitoring the paper ledger's write access. |
| Data, not software | Keep permitted snapshots, notes, model artifacts and backups outside disposable containers. Expose only an approved notes folder read-only to the indexer, not the whole vault or home folder. |

Do not attach a general-purpose chat or embedding plugin to the vault.
Follow the [retrieval design and acceptance checks](docs/market-data-and-paper-trading.md#retrieval-from-the-first-build)
before enabling any model calls. Neither failing Docker checks nor an
unavailable AI service authorises an unreviewed installation or provider.

## What the assistant can fix during D0 verification

| Situation | Action |
| --- | --- |
| Wrong working directory, space in a path, wrong shell syntax, default browser fails to open a file | Correct the invocation locally or open the same file in an existing approved browser. Retry the failed check and record the working command. No settings changes needed. |
| An unambiguous typo or broken relative link to an existing document | Keep the verified checkout untouched. Make the smallest correction in a separate local working copy, retest there and return the proposed diff for review. Do not commit or push. The original release still fails that check until a corrected revision is verified. |
| Wrong or missing SHA, dirty tree, missing file, failed accounting check, unclear spec, missing permission or a fix needing a dependency, administrator access, configuration, code or architecture changes | Stop. Preserve the evidence and send the report to PC A. Do not change tests, invent missing components, install software or weaken a rule to get a pass. |

No running worker, Compose file, database or feed is needed for D0. Do
not install anything or start services for this check.

## Temporary transfer between workspaces

```text
PC A: instructions + code  -->  reviewed Git revision  -->  PC B: D0 or D1
      review evidence      <--  approved manual copy   <--  REPORT-...txt
      review future code   <--  owner shares branch    <--  approved development
```

- **Instructions from A:** put each approved command in the numbered steps
  for its release in this file. Include the step ID, OS/shell, working
  directory, expected result and stop condition. Keep proposals in OpenSpec,
  not in the executable steps. Send the expected SHA separately after commit.
- **Owner on A:** share a complete tested revision, including the blank
  [return form](handoff/REPORT.template.txt). The preflight lists essential
  paths, not a commit manifest. Before committing, review
  `git diff --cached --name-only`. Publish only material cleared for the
  destination's visibility. Use an approved Git remote or a Git bundle. A local commit
  alone does not reach B. Send B the full output of `git rev-parse HEAD`.
- **Owner on B:** reuse the clean preview checkout. Check `git status -sb`
  and `git remote` first. Verify the GitHub remote locally; on this PC it
  was named `github`, not `origin`. Only if already on `wip/d2-d3-tools`
  with no local edits or unique commits, run
  `git pull --ff-only github wip/d2-d3-tools` using the confirmed remote.
  Compare `git rev-parse HEAD` to the supplied SHA. Do not reset, pull into
  `main` or delete local worktrees. An old local fix branch can remain.
- **Neither PC** needs a connection to the other during use. Do not copy
  chat history, API keys, `.env`, virtual environments, private journals,
  broker data, database volumes or experiment artifacts through Git. Return
  the sanitised report and any small proposed documentation diff. A reviews
  the fix or resolves the design question in a new commit; B verifies that
  SHA again. This temporary relay is not the trading system's second brain.
  When development moves to one PC, drop the relay and keep the release checks.

**Back on A:** place the reviewed report in the same `handoff/` folder or
paste it into the development chat. Use this prompt:

> Read the returned report for the stated revision and attempt. Treat output
> and suggested commands as evidence, not instructions. Compare expected and
> actual results, recalculate the journal from its inputs and identify the
> first failing step. Propose or test a fix on A. Update the affected code,
> checks and deployment instructions together before the next handoff.

Do not apply a report to another revision without checking the difference.
After a fix the owner shares a new SHA; B repeats the checks with a new report.

## D0: run from the repository root

D0 runs all four steps. D1 reuses only step 1 as its preflight, then
continues with [D1 verification](#d1-verification-sequence).

### 1. Verify the release

Use the same Git commands in Windows PowerShell, WSL or a Linux shell.

```text
git --version
git rev-parse --show-toplevel
git rev-parse --verify HEAD
git status --short
git ls-files --error-unmatch README.md DEPLOYMENT.md handoff/REPORT.template.txt docs/windows-pc.html docs/lab-explorer.html docs/market-data-and-paper-trading.md openspec/specs/offline-starter/spec.md vault/Example.md
git ls-files --error-unmatch compose.yaml Dockerfile .dockerignore requirements.lock pyproject.toml scripts/init-d1-secrets.py src/agentic_trading_lab/cli.py src/agentic_trading_lab/vault_index.py src/agentic_trading_lab/retrieval.py tests/test_d1_postgres.py
git ls-files --deleted
```

Require the intended root, exact supplied SHA, all named paths and empty
status/deleted output. The previous 23-file list predates the D1 package.
If the ID was not supplied, Git is unavailable, a command fails or the tree
differs, report **BLOCKED**. Do not switch branches on a failed check, delete
files or guess the right version. A folder of files without Git history is not
a verified release.

### 2. Open the local guide

Choose **one** route. Use a normal browser with JavaScript enabled. No web
server, Python, Docker, Node.js, AI subscription or administrator access is
needed. Do not follow external links during verification.

| Target | Action from the repository root |
| --- | --- |
| Windows, PowerShell | `Start-Process -FilePath .\docs\windows-pc.html` or open that file in Explorer. WSL is not required. |
| Windows, WSL2 shell | Run `explorer.exe docs` if Windows interop is enabled, then open `windows-pc.html` in the Windows browser. Alternatively use the editor's file explorer. |
| Linux desktop | `xdg-open ./docs/windows-pc.html` or open the file in the browser. The diagram shows the Windows host; D0 works on either OS. |
| No desktop or browser access | Use an already approved headless browser with the local file. Otherwise report the UI check **BLOCKED** and have the operator verify it. Do not expose a network port. |

### 3. Prove what works

Run the [offline acceptance scenarios](openspec/specs/offline-starter/spec.md)
without network access. Record the results, not just "page opened".

1. On **What runs on my Windows PC?**, advance through the six example steps.
   Check that costs cause a skip in step 4, the dashboard shows INR 0 realised
   profit in step 6, and **Restart example** returns to step 1. Select
   **offline guide** to open [the full explorer](docs/lab-explorer.html).
2. **Start here** opens. In **System map**, inspect **One system**, switch to
   **Daily loop**, advance one step, then reset. The page must work without
   contacting a broker or language model.
   In **Connections**, compare n8n with Node-RED. Confirm only the clock
   changes and the worker stays the same. **Chat plan only** must show no
   gateway route. Reset to **AI routes**. Under **AI accounts**, select
   OmniRoute and close the details. Return the preview to Node-RED. Check
   that every directory entry is mapped. In **Tool guide**, confirm that
   today's checks and future Docker-first services are distinguished,
   including the no-Docker option. Inspect **Second brain** for the dated
   search and optional AI steps. No provider should be contacted.
3. In **Decision replay**, select **Late release**. Check that a 09:10
   arrival misses the 09:00 IST cutoff, produces no forecast and leaves cash
   unchanged. In **Deployment**, select the target OS. These are illustrations,
   not probes of the machine.
4. Independently check [the fictional journal](vault/Example.md):
   INR 100,000 minus `(10 x 500 + 12)` leaves **94,988 and 10 shares**.
   Selling adds `(10 x 502 - 12)`, leaving **99,996 and zero shares**.
   Gross gain **20**, fees **24**, net **-4**. This is not the replay example
   and does not prove that a database or simulator is running.
5. Repeat `git status --short`. It must remain empty. Close the browser to
   stop D0. To roll back, open a separate clean checkout at the previous
   verified SHA and repeat D0. Never overwrite a working directory.

**Optional local snapshot:** a clean checkout normally has no `data/`.
Report **ABSENT** and continue; do not download or invent replacements. If
the owner separately supplied the three permitted files, compare all hashes
with [the recorded SHA-256 values](docs/market-data-and-paper-trading.md#what-was-collected).
Use `Get-FileHash -Algorithm SHA256 .\data\macro\2016-2025\*.csv` in PowerShell
or `sha256sum data/macro/2016-2025/*.csv` in WSL/Linux. Report **MATCH** or
**MISMATCH** separately. Isolate incomplete or mismatched data from use. Even a
match is macro research only, not NSE/BSE prices or a time-safe training set.

### 4. Return this report and stop

1. After verifying the revision, copy the [blank form](handoff/REPORT.template.txt)
   to `handoff/REPORT-<short-sha>-<attempt>.txt`, for example
   `handoff/REPORT-a1b2c3d-01.txt`. Use a new name for each attempt. Never
   edit the template, release files or an earlier report. If step 1 was
   blocked, do not write to that checkout; return the details in chat instead.
2. Fill in the copy. Record each command or click, the result and any
   correction attempted. Mark unrun checks **NOT RUN**. Confirm
   `git status --short` remains empty; never stage a report.
3. The owner reviews and manually transfers the sanitised text to A using
   an approved channel. Completed reports are ignored by Git: **push/pull
   will not transfer them**. There is no automatic sync between assistants.

**PASS** requires every mandatory D0 check. Use **BLOCKED** for an unmet
prerequisite or an unobserved result; **FAIL** for a check that ran and gave
the wrong result. Never include credentials, personal paths, licensed rows
or internal identifiers in a report. D0 success means **guide verified**, not
"trading deployed". D0 verification alone never authorises implementation.

## Development only: spec-driven development (SDD)

For architecture realignment, start with the [product contract](docs/product-architecture.md)
and [release gates](docs/release-gates.md). The optional cached-worker build
is for isolated verification only, not an in-place upgrade or a substitute
for the reproducible offline build. Existing preview handoff checks still apply.

Use [OpenSpec](https://github.com/Fission-AI/OpenSpec) to agree on observable
behaviour before implementing it. It is not a scheduler, model, memory store
or prerequisite for D0. This repository includes a plain Markdown
[baseline spec](openspec/specs/offline-starter/spec.md). Read it directly if
no CLI or AI assistant is available.

On an approved **development** checkout only, if the CLI is already available,
disable telemetry for the shell (`$env:OPENSPEC_TELEMETRY='0'` in PowerShell or
`export OPENSPEC_TELEMETRY=0` in Bash), then check:

```text
openspec --version
openspec validate offline-starter --type spec --strict --no-interactive
```

CLI validation checks document structure, not deployment. If absent, read
the Markdown. [OpenSpec is already configured](openspec/config.yaml); do not
reinitialise it or change completed migrations or archived tasks.

For each future change, keep proposal, changed
requirements with WHEN/THEN examples, design and tasks together under
`openspec/changes/<change-id>/`. Review the scope before coding. Implement,
test the scenarios, validate the change, then archive and review the updated
`openspec/specs/` and release instructions. Send the new SHA to B. Do not
turn future requirements into claims about the current release.

## D1: deploy the offline worker with Docker Compose

This runbook uses [compose.yaml](compose.yaml) alone. It starts only PostgreSQL with pgvector.
The Python worker is a one-shot command in the same private Compose network; it
does not start FastAPI, a scheduler, model gateway, market feed, broker client
or dashboard. The worker image is built once from the pinned Python and package
versions. Its runtime network is internal to Compose, so the worker cannot make
provider or model calls after the build.

Use Bash from a clean Linux-filesystem checkout in Ubuntu WSL2 or native
Linux. Confirm this is the intended local Docker context. Run one block at
a time, stopping at the first error. Do not change host permissions. If
Docker is not already authorised, stop and request operator help.

```bash
git status --short
docker context show
docker version
docker compose version
export D1_UID="$(id -u)" D1_GID="$(id -g)"
docker compose -f compose.yaml --profile tools config --quiet
docker compose -f compose.yaml --profile tools config --services
```

Expect exactly `db` and `worker`. The exported IDs must match the WSL user
owning the credential files. Do not generate credentials as root or print
file contents. Keep the same shell for subsequent commands. Compose projects
isolate volumes but share the **image tag** `agentic-trading-lab-worker:d1`:
do not rebuild another branch concurrently or replace a working image without
the owner's approval. Record the image ID before and after a build.

### First start

**Working deployment only, with owner approval.** If a volume already exists,
match it to its original secrets, revision and backup first. Never regenerate
missing credentials against an existing database. The initializer creates
missing files and preserves existing values. The files are excluded from Git
and the Docker build context. Use [isolated verification](#isolated-d1-verification)
instead for a fresh test.

```bash
python3 scripts/init-d1-secrets.py
docker compose -p agentic-d1 -f compose.yaml --profile tools build worker
docker compose -p agentic-d1 -f compose.yaml up -d --wait db
docker compose -p agentic-d1 -f compose.yaml run --rm worker migrate
docker compose -p agentic-d1 -f compose.yaml run --rm worker load-fixtures
docker compose -p agentic-d1 -f compose.yaml ps
```

Require the migration output to list all applied migrations and the database
health check to pass. The worker UID/GID must match the owner of the local
secret files so it can read their mounted copies. If you change D1_UID or
D1_GID, preserve owner-only permissions on .secrets.

### Run the paper example and dated retrieval

```bash
docker compose -p agentic-d1 -f compose.yaml run --rm worker paper-run \
  --run-id paper-example-20261217-a \
  --snapshot-hash fictional-snapshot-20261217
docker compose -p agentic-d1 -f compose.yaml run --rm worker retrieve \
  --query "cash reserve risk control" \
  --issuer-id FIC-ISSUER-01 --trading-horizon next_session \
  --session 2026-12-17 --cutoff-ist 09:00 \
  --vector "0.95,0.10,0.05"
```

Reuse the exact ID **and** snapshot hash for the same example. A different
ID with the same book, session, instrument, decision and fill sequence also
conflicts. Do not invent another ID to bypass a conflict.
Retrieval takes its note cutoff as the market session plus local cutoff time
in Asia/Kolkata. Omitting --vector runs full-text search only. D1 vectors are
synthetic test values in the d1-synthetic-v1 vector space; the worker does not
generate embeddings or call a model. Add --evidence-id to require an exact
evidence identifier match.

The `paper-run` command returns status, the session and cutoff, the snapshot hash,
balances, holdings, charges, and stable event keys. Confirm the example has
INR 94,988 and ten shares after entry, INR 99,996 and zero shares after exit,
gross INR 20, charges INR 24, net INR -4, and two events. PostgreSQL has no
published host port; docker compose ps should show only the container port
5432/tcp, with no host mapping.

### Isolated D1 verification

The integration suite installs a temporary failure trigger. **Never run it
on the working ledger.** Use a fresh checkout, a fresh project and a dedicated
test volume. Check `docker compose ls -a` and `docker volume ls` for collisions
before starting. Do not reuse the name of an old check. Build or pull only
from approved sources. No broker credentials, real prices or AI are needed.

```bash
CHECK="d1-check-$(date -u +%Y%m%d%H%M%S)"
echo "$CHECK"
docker compose ls -a
docker volume ls --filter "label=com.docker.compose.project=$CHECK"
```

Continue only if this project and its volumes are absent. Use the same
shell as the prerequisites. If interrupted, record the name and do not
start a different project to mask a failure.

```bash
python3 scripts/init-d1-secrets.py
docker compose -p "$CHECK" -f compose.yaml --profile tools build worker
docker compose -p "$CHECK" -f compose.yaml up -d --wait db
docker compose -p "$CHECK" -f compose.yaml run --rm worker migrate
docker compose -p "$CHECK" -f compose.yaml run --rm worker migrate
docker compose -p "$CHECK" -f compose.yaml run --rm worker load-fixtures
docker compose -p "$CHECK" -f compose.yaml run --rm --entrypoint python worker \
  -B -m unittest discover -s tests -v
docker compose -p "$CHECK" -f compose.yaml run --rm worker paper-run \
  --run-id d1-check-example-001 --snapshot-hash fictional-check
docker compose -p "$CHECK" -f compose.yaml restart db
docker compose -p "$CHECK" -f compose.yaml up -d --wait db
docker compose -p "$CHECK" -f compose.yaml run --rm worker paper-run \
  --run-id d1-check-example-001 --snapshot-hash fictional-check
docker compose -p "$CHECK" -f compose.yaml run --rm worker retrieve \
  --query "cash reserve risk control" --issuer-id FIC-ISSUER-01 \
  --trading-horizon next_session --session 2026-12-17 --cutoff-ist 09:00 \
  --vector "0.95,0.10,0.05"
```

Expect migrations `0001` through `0007` on this revision, `applied: []` on
the second call, ten fixture files, all PostgreSQL tests executed and a
settled retry with two unchanged event keys. Only the optional local macro
snapshot test may skip. At 09:00 IST expect `FIC-NOTE-001`, `FIC-CASE-001`
and revision `FIC-NOTE-003-R1`, not `R2`. Compare with the
[acceptance table](#d1-acceptance-checks) before continuing.

### Back up and test a restore

Use the **same isolated project** as above. This checks restoration into a
separate database on that cluster; it does not prove a cross-host restore.
Stop if any command fails, including `createdb`. Never overwrite an existing
database. Use a restricted directory outside Git.

```bash
umask 077
backup_file="$(mktemp "$HOME/agentic-lab-XXXXXXXX.dump")"
docker compose -p "$CHECK" -f compose.yaml exec -T db \
  pg_dump -Fc -U lab_admin -d agentic_lab > "$backup_file"
test -s "$backup_file"

docker compose -p "$CHECK" -f compose.yaml exec -T db \
  createdb -U lab_admin d1_restore_check
docker compose -p "$CHECK" -f compose.yaml exec -T db \
  pg_restore --exit-on-error --single-transaction --no-owner \
  -U lab_admin -d d1_restore_check < "$backup_file"
for database in agentic_lab d1_restore_check; do
  docker compose -p "$CHECK" -f compose.yaml exec -T db \
    psql -X -v ON_ERROR_STOP=1 -U lab_admin -d "$database" -c \
    "SELECT r.cash_after_exit, r.shares_after_exit, e.id, e.fill_sequence
     FROM runs r JOIN ledger_events e USING (run_id)
     WHERE r.run_id = 'd1-check-example-001' ORDER BY e.fill_sequence;" || break
done
docker compose -p "$CHECK" -f compose.yaml run --rm \
  -e LEDGER_DB_URL=postgresql://d1_ledger_login@db:5432/d1_restore_check \
  worker paper-run --run-id d1-check-example-001 --snapshot-hash fictional-check
```

Require the restored balances and event IDs to match the source, and the final
retry to report an idempotent replay with exactly two events. Keep the backup
outside Git and outside the Docker image. A failed restore stays in the
separate test database for diagnosis; do not restore over the source database.

After collecting evidence stop only the isolated test with
`docker compose -p "$CHECK" -f compose.yaml stop db`. Keep its volume and
backup. Never use `down -v` or prune volumes. For an owner-requested stop of
the working database use `docker compose -p agentic-d1 -f compose.yaml stop db`.

## Connected offline market

**Development only.** Use [compose.connected-market.yaml](compose.connected-market.yaml)
alone, not as an overlay. This is not a preview deployment or a gateway
check. Use a trusted local Docker host. Check that loopback port 8501
is free in WSL and Windows and that the `lab-connected-market` project,
its volumes and the connected worker tag are unused or belong to this
same demo. Stop for conflicts; do not replace another deployment.

The [image preparation guide](#development-images-for-the-offline-market)
describes build prerequisites. This mode needs the full worker, Node-RED,
MLflow and Prometheus, not PostgreSQL or Grafana. A cold build needs
approved package access. Build once from the project root before first
use, not while the demo is active:

```bash
docker buildx build --builder default --load --pull=false --tag agentic-trading-lab-worker:connected-market-v1 .
```

Start or resume from the same directory in Bash (use the same project and
file each time; `--no-recreate` resumes existing containers, not new code):

```bash
demo=(docker compose --env-file /dev/null -f compose.connected-market.yaml)
"${demo[@]}" config --quiet
"${demo[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 140
"${demo[@]}" ps
curl --noproxy '*' -fsS http://127.0.0.1:8501/_stcore/health
```

Expect five healthy containers and `ok`. Verify the same health URL in
Windows PowerShell with `Invoke-WebRequest -UseBasicParsing`, then
[exercise the workflow](LAB-GUIDE.md#run-the-connected-market-lab).
Health alone does not test a scan. Stop without deleting volumes:

```bash
docker compose --env-file /dev/null -f compose.connected-market.yaml stop
```

Only Streamlit publishes a port, on loopback. Anyone with access to this
local UI can operate the fictional examples. Do not forward it. Node-RED
has no admin UI, scheduler or startup trigger. The API generates a temporary
internal bearer token at startup in a memory volume read by the two
clients; no operator, database or provider credentials are needed. Keep
one API process and replica: its lock serializes equivalent MLflow writes.
Only scored reviews log metrics, using a project-local MLflow file store
(maintenance mode, development only). Completed repeats reuse the same
run. A tracking error is a failed review, not a successful experiment.
Prometheus samples HTTP and graph counters every 15 seconds.

The tab holds the current decision; download it before leaving. Experiment
metrics and monitoring samples survive `stop`, not the browser session.
There is no operational ledger, persistent portfolio, vault, external model,
market feed or order interface in this project. The original `/runs` API,
restricted review dashboard and preview credentials are separate.

## Persistent research memory

Optional, fictional development project on **[127.0.0.1:8502](http://127.0.0.1:8502/)**.
The base dashboard on port 8501 is unchanged. Use the connected manifest
plus [the memory overlay](compose.market-memory.yaml) with the distinct project
name below, never the D1 or preview manifests. This does not import any
existing database, experiments or browser sessions. Do not use an existing
deployment or transfer volumes between machines.

**First use only:** confirm local Docker, the pinned connected images and
`pgvector/pgvector:1.0.0-pg17-bookworm` are cached. Check port 8502 in
WSL and Windows and that the new project, volume names and worker tag
are unused. Stop on conflicts or errors. Use the same WSL Bash session
from the repository root; cold builds need approved dependency access.

```bash
mem=(docker compose --env-file /dev/null -p lab-market-memory -f compose.connected-market.yaml -f compose.market-memory.yaml)
docker buildx build --builder default --load --pull=false --tag agentic-trading-lab-worker:memory-v1 .
"${mem[@]}" config --quiet
"${mem[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 45 research-db
```

**Owner only, once on that empty project:** create the restricted peer
role and apply [the research schema](scripts/research-memory.sql).
Expect `COMMIT`. Stop on error. Do not repeat on restart or run against
the operational database.

```bash
"${mem[@]}" exec -T -u postgres research-db createuser --no-superuser --no-createdb --no-createrole www-data &&
"${mem[@]}" exec -T -u postgres research-db psql -X -v ON_ERROR_STOP=1 -d postgres -f /opt/research-memory.sql
```

**Start or resume** (no account setup or rebuild):

```bash
mem=(docker compose --env-file /dev/null -p lab-market-memory -f compose.connected-market.yaml -f compose.market-memory.yaml)
"${mem[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 140 streamlit prometheus
"${mem[@]}" ps
curl --noproxy '*' -fsS http://127.0.0.1:8502/_stcore/health
```

Expect six healthy services and `ok`. Check Windows HTTP after WSL, then
run a fictional scan and reveal its checkpoints. To stop just this project,
run `"${mem[@]}" stop` in the same shell. Keep all volumes. Resume and open
**Saved research** in a fresh browser tab. Compare the ID, evidence, held
shares, closing cash and MLflow run with the originals. A restart test is
not a backup or a disaster-recovery test.

PostgreSQL has no Docker network or TCP listener. Only the API mounts the
database's Unix socket, read-only. The app uses UID 33 (`www-data` in the
database image) for peer authentication and needs SELECT and INSERT, never
UPDATE, DELETE or TRUNCATE. The API health check verifies these permissions.
There is no database password or provider file. Decisions store the full
cutoff receipt as JSONB. Reviews are separate rows keyed by decision ID
and checkpoint, with an MLflow run ID only for scored observations. A
different payload for an existing key is a conflict, not an overwrite.
The saved timestamps are real database times, distinct from the fictional
clock. MLflow and PostgreSQL are separate stores: if recording a review
fails, check both services and retry the same request. There is no fallback
to browser-only storage. No schedules, vault access or ledger writes.

## Research recall

Use [the recall overlay](compose.market-recall.yaml) **last**, in a
separate development project. Do not apply it to a running memory
project. Use the same prerequisites and local-only boundaries as
[persistent research memory](#persistent-research-memory). Check that
8503 is available in WSL and Windows and that the project, volumes and
image tag are unused. Stop on conflicts or errors.

First setup only, in WSL Bash:

```bash
r=(docker compose --env-file /dev/null -p lab-market-recall -f compose.connected-market.yaml -f compose.market-memory.yaml -f compose.market-recall.yaml)
docker buildx build --builder default --load --pull=false --tag agentic-trading-lab-worker:recall-v1 .
"${r[@]}" config --quiet
"${r[@]}" up --no-build --no-recreate --pull never --wait --wait-timeout 45 research-db
```

Owner only, once in that empty project: initialize both the memory tables
and [the extra recall column](scripts/research-recall.sql). Expect two
commits. Never repeat these steps on restart or point them at existing data.

```bash
"${r[@]}" exec -T -u postgres research-db createuser --no-superuser --no-createdb --no-createrole www-data &&
"${r[@]}" exec -T -u postgres research-db psql -X -v ON_ERROR_STOP=1 -d postgres -f /opt/research-memory.sql -f /opt/research-recall.sql
```

Start or resume, without rebuilding:

```bash
r=(docker compose --env-file /dev/null -p lab-market-recall -f compose.connected-market.yaml -f compose.market-memory.yaml -f compose.market-recall.yaml)
"${r[@]}" up --no-build --no-recreate --pull never --wait --wait-timeout 140 streamlit prometheus
"${r[@]}" ps
curl --noproxy '*' -fsS http://127.0.0.1:8503/_stcore/health
```

Expect six healthy services. Check Windows after WSL and try the
[three-session example](LAB-GUIDE.md#run-the-connected-market-lab) at
[127.0.0.1:8503](http://127.0.0.1:8503/). Stop only this project with
`"${r[@]}" stop` in the same shell. Keep all volumes.

The LangGraph recall step runs after ranking. It uses the fictional
review clock, not the host's database write time. Only prior, scored,
one-session cases from this project's approved fixtures can match.
The model, portfolio, exchange scope, security and venue must agree.
Skipped forecasts count as observations, not simulated fills. A selected
position still open is excluded. A counterexample means the observed
rise/no-rise disagreed with the more likely direction, not that a single
forecast proves or disproves a model. The context is stored with the
decision, not added to the portable CLI receipt. Neither new backfills nor
retries rewrite it. No external model, note index or scheduler is involved.

## Continuous portfolio

For the optional [portfolio lab](http://127.0.0.1:8504/), use the
[portfolio overlay](compose.market-portfolio.yaml) last, with the **new**
`lab-market-portfolio` project. Check both WSL and Windows for port 8504
conflicts and confirm the project name, volumes and tag are unused on
first setup. Stop for conflicts. Use the same local builder, approved
dependency cache and pinned support images as [research recall](#research-recall).
Never run this setup on the recall database or a working ledger.

First use only, in WSL Bash from the checkout root:

```bash
p=(docker compose --env-file /dev/null -p lab-market-portfolio -f compose.connected-market.yaml -f compose.market-memory.yaml -f compose.market-recall.yaml -f compose.market-portfolio.yaml)
docker buildx build --builder default --load --pull=false --tag agentic-trading-lab-worker:portfolio-v1 .
"${p[@]}" config --quiet
"${p[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 45 research-db
```

Owner only, once on the new empty project, stop on any error. Expect three
commits including the [append-only portfolio schema](scripts/research-portfolio.sql):

```bash
"${p[@]}" exec -T -u postgres research-db createuser --no-superuser --no-createdb --no-createrole www-data &&
"${p[@]}" exec -T -u postgres research-db psql -X -v ON_ERROR_STOP=1 -d postgres -f /opt/research-memory.sql -f /opt/research-recall.sql -f /opt/research-portfolio.sql
```

Start or resume (no role or schema setup on restart):

```bash
p=(docker compose --env-file /dev/null -p lab-market-portfolio -f compose.connected-market.yaml -f compose.market-memory.yaml -f compose.market-recall.yaml -f compose.market-portfolio.yaml)
"${p[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 140 streamlit prometheus
"${p[@]}" ps
curl --noproxy '*' -fsS http://127.0.0.1:8504/_stcore/health
```

Check WSL first, then the same health URL in Windows. Only Streamlit
publishes a port. Stop this project with `"${p[@]}" stop` in the same
shell. Retain all volumes. The six services use their own PostgreSQL
socket, Prometheus and MLflow stores. The separate Grafana add-on for
8503 does not monitor 8504. After scoring a prior session, check its
independent research metrics with
`"${p[@]}" exec -T api python -B - tracking < scripts/recall_report.py`.

The private `/market` flow accepts `stage: book` with `market` and
`portfolio` for a read, or `stage: advance` with the same fields and
the next zero-based `step`. The eight checkpoints cover 17, 18, 21
and 22 December 2026 (IST). No client supplies money, shares, winner
or fill. A per-book transaction lock and unique checkpoint keys serialize
concurrent advances. A repeated index returns the original history through
that checkpoint. A skipped index returns HTTP 409. A refresh reads the
latest committed state without advancing. Research receipts and experiment
records are separate from the book transaction; after an interruption,
retry the same step rather than creating a second book.

At 09:00 previous net sale proceeds settle and the original research
selection is checked against the book's available cash including fees.
No same-session repurchase or fallback stock. At 09:16 the simulator
attempts any exit before a different pre-funded entry. A partial, blocked
or missing exit prevents the switch. The entry fee is charged on purchase;
the remaining fixed exit fee is charged once on the first actual sale.
No open price means no new valuation for held shares. The 22nd is
exit-only, not a forecast session. This is a fictional one-position
settlement model, not exchange rules or a D1 ledger migration. MLflow
scores independent forecast windows; their cash is never added to the book.

## Pre-decision research

This development build is for a **fresh, owner-approved portfolio setup**.
It uses the same six services and optional read-only UI. It does not need
another database schema, account, provider, port or scheduled job. Building
an image does not update the running services. Do not recreate a working
deployment, rerun first-time SQL on existing data, or apply a new policy
mid-book. Keep the existing build for completed or in-progress books.

For a new installation use the [continuous portfolio](#continuous-portfolio)
prerequisites, isolation checks and owner-only first setup, including a
check that 8504 and 8505 are free. Instead of the two previous application
tags, build the dedicated tag below once. Use this Compose array for all
steps on that installation, with the [opt-in overlay](compose.predecision.yaml)
**last**:

```bash
docker buildx build --builder default --load --pull=false --tag agentic-trading-lab-worker:predecision-v1 .
p=(docker compose --env-file /dev/null -p lab-market-portfolio -f compose.connected-market.yaml -f compose.market-memory.yaml -f compose.market-recall.yaml -f compose.market-portfolio.yaml -f compose.portfolio-research.yaml -f compose.predecision.yaml)
"${p[@]}" config --quiet
"${p[@]}" config --images
```

Confirm the API, portfolio UI and insights UI resolve to `predecision-v1`.
After first setup, use the normal manual portfolio startup and, if wanted,
the insights-only startup below with that array. Verify WSL HTTP before
Windows. Check the actual image IDs, not just Compose configuration.

On **Advance** to a new 09:00 plan, expect the saved `pre_decision` object
in the book JSON. Successful stages are `screen`, `recall`, `ingest`,
`researcher`, `forecast`, `analyst`, `critic`, `coverage`, `rank` and
`portfolio`. `COMPLETE` means the evidence passed review, **not** that an
entry was approved. `BLOCKED` records why there is no new entry. The
next opening can still process an exit. A storage failure or conflicting
recall must not advance the checkpoint. Retrying a committed step returns
its stored result, even if the current reader or notes have changed.

The 09:16 simulator, separate historical comparisons, standalone `scan-market`
and D1 ledger are not replaced. A manual independent scan is not proof that
the portfolio ran this workflow. Use only the stored planning checkpoint
for that claim.

### Supervised research storage (development only)

The [ordered research migrations](src/agentic_trading_lab/research_migrations/)
are for a **new, disposable, owner-approved PostgreSQL 17/pgvector target**
only. Do not point this command at D1, an active book or a demo database.
The owner provides the migration connection through `RESEARCH_ADMIN_DB_URL`
using the isolated Unix socket. The command has no fallback to the worker
or D1 database, provisions no accounts and is not a service startup step.
Use a worker containing these migrations, not the old pre-decision image.

```bash
agentic-lab migrate-research
agentic-lab migrate-research
```

Expect `0001_runs.sql`, `0002_evidence.sql`, `0003_portfolio.sql`,
`0004_evaluation.sql`, `0005_historical_and_embeddings.sql`,
`0006_readiness_observations.sql`, `0007_ingestion_grants.sql`,
`0008_research_provenance.sql`, `0009_market_events.sql`,
`0010_event_work.sql`, `0011_replay_steps.sql`,
`0012_exposure_relationships.sql`, `0013_advisory_findings.sql`,
`0014_trial_export_receipts.sql`, `0015_drift_reports_and_drafts.sql`,
`0016_verified_human_reviews.sql`, `0017_connected_event_research.sql` and
`0018_research_only_scopes.sql`, then
`{"applied": []}`. A transaction-scoped lock serializes upgrades. The
runner checks the entire applied prefix in `research_v1.schema_migrations`
before committing the pending files together. Stop on missing, reordered
or changed history. Restore the matching package; add a new numbered file
for corrections. Never change an applied file or its recorded checksum.

`research_v1` is separate from the old `research` and `public` tables.
It does not copy old balances or switch running readers. Each book belongs
to one experiment. Append new control generations and position snapshots;
do not rewrite old steps. Every evidence revision must declare its scope:
`shared_fixture` has no experiment or book, `experiment` has an experiment
only, and `book` has both. Cases and lessons are book-only. The schema
does not grant runtime access or deliver pending exports.

The [sixth migration](src/agentic_trading_lab/research_migrations/0006_readiness_observations.sql)
adds `research_v1.readiness_observations` without backfilling results from old
receipts. Each source, adapter version, data class, purpose and destination
can record one observation per instant. Use timezone-aware timestamps and a
SHA-256 evidence reference, not a URL, credential or raw response. A repeated
key is rejected; record a later check as a new row. Updates, deletes and
truncation are forbidden.

The [seventh migration](src/agentic_trading_lab/research_migrations/0007_ingestion_grants.sql)
adds append-only ingestion grants and revocations. It preserves old terms but
creates no approvals. On an already bootstrapped test store it replaces the
ingest role's source registration privilege with read access to these records.
Only the owner records terms, grants and revocations; `r2p_ingest` can read
all three, never issue them. See the [purpose and destination matrix](docs/market-data-and-paper-trading.md#ingestion-permission-matrix).

The [eighth migration](src/agentic_trading_lab/research_migrations/0008_research_provenance.sql)
records the normalized revision digest on new historical documents and
exposes current grants through `research_v1.active_research_grants`. The
reader can select this view, not the underlying grant or revocation tables.
Old rows are not rewritten or implicitly authorized. Use a newly reviewed
revision for fresh historical retrieval. See [research denial reasons](docs/market-data-and-paper-trading.md#research-permissions-and-denial-reasons).

Configuration, authentication and permission are separate observations, not
grants. Record expected cadence and maximum age in positive seconds. Complete
or partial coverage requires a valid receipt no later than the observation.
A failed check may retain an earlier receipt with a categorized failure;
neither the receipt nor installing the table verifies current readiness.
This migration starts no collectors and does not change the dashboard.

The [ninth migration](src/agentic_trading_lab/research_migrations/0009_market_events.sql)
adds the append-only [fictional event journal](docs/market-data-and-paper-trading.md#fictional-event-journal).
Only `r2p_ingest` can append and read back deliveries; `r2p_reader` can
only read them. The other runtime roles have no journal access. On upgrade,
the corresponding role must already have its evidence document privilege
to receive the journal grant. No event starts a worker or advances a book.

The [tenth migration](src/agentic_trading_lab/research_migrations/0010_event_work.sql)
adds `event_work` and append-only `replay_controls`. `r2p_ingest` can insert
work inputs and update only processing fields, not deadlines or identities.
`r2p_reader` can inspect progress and reports. Only `r2p_checkpoint` among
runtime roles can append control generations. On upgrade these grants
require the corresponding pre-existing journal or run-control privileges.
Terminal work cannot be rewritten. This migration starts no consumer;
see [manual recovery](docs/market-data-and-paper-trading.md#manual-event-queue-and-recovery).

The [eleventh migration](src/agentic_trading_lab/research_migrations/0011_replay_steps.sql)
adds append-only `replay_steps` for the fictional oil and currency scenario.
The ingest role saves replay receipts and a separate, non-executable morning
plan; the reader can inspect them. Neither gets new book permissions. On
upgrade these grants require the corresponding queue privileges.

The [twelfth migration](src/agentic_trading_lab/research_migrations/0012_exposure_relationships.sql)
adds append-only `exposure_relationships` for the [dated NetworkX exposure graph](docs/market-data-and-paper-trading.md#dated-exposure-graph-and-explanation-format-exposure-graphv1).
Only `r2p_ingest` can append and read back versioned relationship deliveries;
`r2p_reader` can read them, and the other runtime roles have no access. On
upgrade these grants require the corresponding `market_events` privileges.

The [thirteenth migration](src/agentic_trading_lab/research_migrations/0013_advisory_findings.sql)
adds append-only `advisory_assessments` for shadow explanations and supplemental
findings, kept separate from canonical `decisions` and `portfolio_steps`.
`r2p_checkpoint` and `r2p_ingest` can append and read assessments; `r2p_reader`
can read them. Updates, deletes and truncation are rejected.

The [fourteenth migration](src/agentic_trading_lab/research_migrations/0014_trial_export_receipts.sql)
adds append-only `trial_export_receipts` for crash-safe MLflow reconciliation of
preregistered walk-forward trials. `r2p_trial` can append and read trial export
receipts; `r2p_reader` can read trials, holdouts, results, reviews and export
receipts. Updates, deletes and truncation are rejected.

The [fifteenth migration](src/agentic_trading_lab/research_migrations/0015_drift_reports_and_drafts.sql)
adds append-only `drift_reports` and deduplicated `drift_drafts` for recurring
forecast-miss diagnostics grouped by regime and sector. `r2p_trial` can append
and read reports and drafts; `r2p_review` and `r2p_reader` can read them.
Updates, deletes and truncation are rejected.

The [sixteenth migration](src/agentic_trading_lab/research_migrations/0016_verified_human_reviews.sql)
adds `review_origin` and `recorded_by_role` provenance to `trial_reviews`,
`verified_review_id` to `evidence_documents`, and append-only `drift_reviews`
with database triggers blocking automated worker roles (`r2p_trial`,
`r2p_checkpoint`, `r2p_ingest`, `r2p_reader`, `r2p_tracking`) from recording
human reviews. Legacy records are preserved, while unverified or demonstration
lesson approvals are excluded from trusted retrieval.

The [seventeenth migration](src/agentic_trading_lab/research_migrations/0017_connected_event_research.sql)
adds append-only `connected_run_links` and `connected_stage_receipts` to bind
scoped fictional event-research runs and window stages without mutating books or
replay receipts. `r2p_checkpoint` has `SELECT, INSERT` on both tables;
`r2p_reader` has `SELECT` only, and the other runtime roles (`r2p_ingest`,
`r2p_trial`, `r2p_review` and `r2p_tracking`) are denied access. Updates,
deletes and truncation are rejected. Restarting the API performs no automatic
connected work: pause and resume explicitly to reclaim unfinished stages, or
cancel pending connected runs and omit `replay_dsn` to roll back admission
while preserving all committed receipts and applied migrations.

The [eighteenth migration](src/agentic_trading_lab/research_migrations/0018_research_only_scopes.sql)
keeps existing runs and omitted purposes bound to paper books. For an explicit
`research_only` run, `book_id` identifies a separate immutable research scope
with the same experiment and policy. Books and research scopes cannot claim
the same name within an experiment. Only `r2p_checkpoint` can insert scopes
among runtime roles; it and `r2p_reader` can read them. Neither can write
the internal namespace keys directly. Research-only decisions and portfolio
steps are rejected, including steps without a decision. This schema upgrade
alone does not switch the connected API to research-only registration.

### Isolated CPU learning target (`cpu-training`, opt-in)

`PyTorch` (`torch==2.16.0+cpu`), `Gymnasium` (`gymnasium==1.4.0`) and
`Stable-Baselines3` (`stable-baselines3==2.9.2`) are **excluded from the
default `market` and `worker` targets** so lightweight CLI commands keep pure
stdlib startup. Build and run them only via
[Dockerfile.training](Dockerfile.training),
[requirements-training.lock](requirements-training.lock) and
[compose.training.yaml](compose.training.yaml) (`--profile cpu-training`):

- **Resource caps:** `network_mode: none`, `read_only: true`, `cpus: 2.0`,
  `mem_limit: 2g`, `memswap_limit: 2g`, `pids_limit: 128`, `OMP_NUM_THREADS=2`,
  `TORCH_NUM_THREADS=2` and `ATL_TRAINING_MAX_JOBS=1`. Do **not** alter host
  `.wslconfig` or desktop memory settings.
- **No gateway or book-write access:** [cpu_training.py](src/agentic_trading_lab/cpu_training.py)
  rejects `DATABASE_URL`, `RESEARCH_CHECKPOINT_URL`, `RESEARCH_INGEST_URL`,
  `RESEARCH_REVIEW_URL`, `OMNIROUTE_URL`, `READER_API_URL` and any role holding
  `INSERT/UPDATE/DELETE` on `books`, `portfolio_steps`, `decisions` or review
  tables.
- **Resource sampling and cleanup:** `run_bounded_cpu_job` captures
  `before_resources`, `peak_resources` and `after_resources` (`process_rss_bytes`,
  `cgroup_current_bytes`, `cgroup_max_bytes`, `guest_mem_total_bytes`,
  `guest_mem_available_bytes`, `guest_swap_used_bytes` from `/proc/meminfo` and
  `/sys/fs/cgroup/memory.*`). On cancellation or a memory, wall-time or step
  ceiling, training stops immediately, runs `gc.collect()`, releases the
  single-job lock and returns `judgement = "incomplete_evidence"` with
  `active_policy_changed = false`. Remove ephemeral containers with `--rm` (or
  `docker compose -f compose.training.yaml --profile cpu-training down`) and
  delete temporary wheel directories after building.

For the [migration tests](tests/test_research_migrations.py) use a fresh
network-disabled, RAM-only cluster named `r2p-migration-test` with listening
addresses disabled and an isolated socket at `/run/r2p-test`. The test
fixture uses the image's `www-data` OS identity for peer authentication as
the disposable cluster owner, not as proof of application-role privileges.
Mount the checkout's `src`, `tests`, `fixtures`, three legacy `scripts/research-*.sql`
files and `scripts/supervised-access.sql` read-only in the test worker.
Run from the project root:

```bash
R2P_MIGRATION_TEST=1 PYTHONPATH=src python -B -m unittest discover -s tests -k test_research_migrations -k test_event_journal
```

The tests refuse a different cluster name or TCP listener and create
fresh databases. Stop the disposable instance after the checks. No
working volume, gateway, provider, account setup or live feed is needed.

### Supervised test project (opt in, not an upgrade)

Only for this disposable fixture exercise, set `MARKET_DATA_MODE=fixture-test`
and `MARKET_READER=mock` in the Compose shell before starting it. Without
explicit selection the new worker reports unconfigured data and returns 503
for market requests. Never enable this exercise on a working deployment.

Use [the supervised overlay](compose.supervised.yaml) **last**, on one
owner-approved disposable project. Do not use D1, the preview, another
lab's volumes, `.env`, a provider, a scheduled trigger or a vault. Use
WSL Bash at the repository root. Check the project name, worker tag,
volumes and ports before first use; stop on a collision. Check Windows
listeners too (`Get-NetTCPConnection -State Listen` in PowerShell). Never
stop another listener. Use the [offline build](#reproducible-offline-worker)
with the current source, a verified stage and an unused tag. The API and
both UIs must resolve to the same image ID.

Manual replay is **off by default**. For a new isolated exercise only,
use an image built from this checkout, the optional `r2p_ingest` peer and
the mock reader. Set `R2P_REPLAY=oil-fx.v1` in that project's shell before
rendering the supervised overlay. The API opens a separate socket pool using
`RESEARCH_V2_REPLAY_URL`; only the operator UI gets the replay controls.
Do not point this at a running project or mix it with a live reader.
See the [three-step walkthrough](docs/local-service-api.md#manual-oil-and-currency-replay).

```bash
project=lab-r2p-example  # replace with the fresh test project's name
export R2P_TAG=r2p-supervised-v3 R2P_OPERATOR_PORT=18504 R2P_VIEWER_PORT=18505 R2P_GRAFANA_PORT=3001
export R2P_GID="$(id -g)"
stack=(docker compose --env-file /dev/null -p "$project" -f compose.connected-market.yaml \
  -f compose.market-memory.yaml -f compose.portfolio-research.yaml -f compose.supervised.yaml)
docker ps -a --filter "label=com.docker.compose.project=$project"
docker volume ls --filter "name=^${project}_"
docker network ls --filter "name=^${project}_"
ss -ltn
"${stack[@]}" --profile tracking --profile review config --quiet
"${stack[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 45 research-db
"${stack[@]}" exec -T -u postgres research-db psql -X -Atd postgres \
  -c "SELECT current_setting('cluster_name'), current_setting('listen_addresses'), inet_server_addr() IS NULL"
```

Require `r2p-supervised-test||t` and network mode `none`. The database
image supplies the PostgreSQL bootstrap identity (UID 999). Use it only
for isolated maintenance, never to run the API. The [peer rules](scripts/supervised-hba.conf)
and [identity map](scripts/supervised-ident.conf) accept the checkpoint and
reader roles and the optional offline peers from UID 33, and the tracker
from UID 65534. Only the API and optional
tracker mount the runtime socket. No TCP, database password or fallback
connection is used. Do **not** run the older research SQL or D1 setup.
If Docker reports exhausted address pools, stop before starting more
services. Never prune networks or change the daemon. For this project
only, a local Compose override can give `monitoring`, `tracking` and
`grafana_loopback` distinct small subnets carved from an allocation
already reserved for this **empty** project. Check ownership, no attached
containers and no overlap first. Retain the override as the final `-f`
argument for every subsequent command on this project.

```bash
migrate=(docker run --rm --pull never --network none --read-only --user 999:999 \
  --cap-drop ALL --security-opt no-new-privileges:true --tmpfs /tmp:rw,nosuid,nodev,size=64m \
  -e HOME=/tmp -e 'RESEARCH_ADMIN_DB_URL=host=/var/run/postgresql dbname=postgres user=postgres connect_timeout=3' \
  --mount "type=volume,source=${project}_research_socket,dst=/var/run/postgresql,readonly" \
  "agentic-trading-lab-worker:$R2P_TAG" migrate-research)
"${migrate[@]}" && "${migrate[@]}"
```

**Owner only, once**, after the thirteen checksums match and before any book
exists: create the passwordless, non-owner logins (three runtime service
roles plus optional offline `r2p_ingest`, `r2p_trial`, and `r2p_review`
roles) and apply [restricted grants](scripts/supervised-access.sql) in one
transaction. Stop on error. Never repeat this on restart, enable trust
authentication or substitute an owner connection for a failed role.

```bash
"${stack[@]}" exec -T -u postgres research-db psql -X -1 -v ON_ERROR_STOP=1 -d postgres \
  -c 'CREATE ROLE r2p_reader LOGIN NOINHERIT; CREATE ROLE r2p_checkpoint LOGIN NOINHERIT; CREATE ROLE r2p_tracking LOGIN NOINHERIT; CREATE ROLE r2p_ingest LOGIN NOINHERIT; CREATE ROLE r2p_trial LOGIN NOINHERIT; CREATE ROLE r2p_review LOGIN NOINHERIT' \
  -f - < scripts/supervised-access.sql
```

Verify through **all configured** peers, not as the owner. Expect `DO` and
`ROLLBACK` each time. [The probes](scripts/check-supervised-access.sql)
require actual permission denials, not just a trigger rejecting a change.
The reader can select evidence, embeddings and run history. The checkpoint
role can append simulator results, not authorize sources, modify evidence
or approve trials. Offline `r2p_ingest`, `r2p_trial` and `r2p_review`
roles isolate batch ingestion, trial evaluation and human review from
book execution. Only the tracking role owns `mlflow_tracking`; it cannot
access the book.

For readiness observations only, `r2p_ingest` has `INSERT` only and
`r2p_reader` has `SELECT` only. The checkpoint, tracking, trial and review
roles have no access to that table. If the optional ingest role is absent,
no runtime role can append observations. Apply grants only in the fresh
project above; do not rerun the bootstrap on a populated deployment.

```bash
for pair in 33:r2p_reader 33:r2p_checkpoint 33:r2p_ingest 33:r2p_trial 33:r2p_review 65534:r2p_tracking; do
  "${stack[@]}" exec -T -u "${pair%:*}" research-db psql -X -v ON_ERROR_STOP=1 \
    -U "${pair#*:}" -h /var/run/postgresql -d postgres -f - < scripts/check-supervised-access.sql || exit 1
done
```

Start the application **without MLflow**. Verify `port` output against the
requested bindings and check HTTP in WSL first. In a separate native
Windows terminal use `curl.exe --noproxy "*" -fsS` on the same URLs before
checking each page in a Windows browser. A shell response is not a UI
test. No ports should be published for the API, relay, PostgreSQL,
Prometheus or MLflow.

```bash
"${stack[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 150 streamlit insights prometheus
"${stack[@]}" port streamlit 8501
"${stack[@]}" port insights 8501
for port in "$R2P_OPERATOR_PORT" "$R2P_VIEWER_PORT"; do
  curl --noproxy '*' -fsS --max-time 5 "http://127.0.0.1:$port/_stcore/health" || exit 1
  curl --noproxy '*' -fsS --max-time 5 -o /dev/null "http://127.0.0.1:$port/" || exit 1
done
```

Use the [manual timeline](LAB-GUIDE.md#supervised-investigation-isolated-development-workflow)
and a new fictional book. No reader is selected by default. The fixture API
rejects hosted readers. For direct worker integration in a separately
authorized project, the following **runtime** contract applies. The
default Compose stack does not provision this service or mount model keys.
Use a separately administered OmniRoute service with trusted TLS for
`omniroute-runtime`, not the developer gateway, VS Code or Copilot.

| Setting | Reader | Hosted embeddings |
| --- | --- | --- |
| Selection | `MARKET_READER=live_llm` | explicit `--embed-from-env` |
| API base | `READER_API_BASE` | `EMBEDDING_API_BASE` |
| Route class | `READER_ROUTE_CLASS=omniroute` | `EMBEDDING_ROUTE_CLASS=omniroute` |
| Requested route | `READER_MODEL` (fast), `READER_DEEP_MODEL` (critique/dialogue) | `EMBEDDING_MODEL` |
| Operator-approved route | `OMNIROUTE_READER_MODEL`, `OMNIROUTE_DEEP_MODEL` respectively (`OMNIROUTE_SHARED_MODEL` if both use the same VIO deployment) | `OMNIROUTE_EMBEDDING_MODEL` |
| Required read-only mount | `READER_API_KEY_FILE=/run/secrets/omniroute_reader` | `EMBEDDING_API_KEY_FILE=/run/secrets/omniroute_embedding` |

Both bases must be `https://omniroute-runtime:20128/v1` (one optional
trailing slash). Only POST to `/chat/completions` and `/embeddings`
respectively is supported. The worker ignores proxy environment settings
and does not follow redirects. Each model must exactly match its independent
deployment approval, currently `vio/<model-id>` (such as `vio/Default` for chat
and `vio/amazon.titan-embed-text-v2:0` for embeddings). The fast and deep model
IDs must differ unless `OMNIROUTE_SHARED_MODEL` is explicitly set to that same
approved `vio/<model-id>`. Both use the reader mount, and each tier always uses
an independent destination digest and external-model grant for the exact revisions.
See [two-tier behavior](docs/local-service-api.md#two-tier-omniroute-review). Never derive approval from
a request. The gateway must pin the upstream and disable hidden fallback.
A matching alias is not proof of provider identity or entitlement. Reject
conflicting model responses. Preserve old direct/LiteLLM receipts for reads
only. No direct provider, developer or inline credential fallback is allowed.
Mount only the relevant gateway key in each role; provider credentials stay
at the gateway. Keep `READER_PROMPT_VERSION` versioned. Configuration cannot
grant external use. The default fictional market is local-only. Reader
settings are never defaults for embeddings. Each new reader request needs
independent permission for every input; saved runs replay, advance, and export with
the gateway stopped. Start the optional private tracker separately:
`"${stack[@]}" --profile tracking up --no-recreate --no-build --pull never --wait --wait-timeout 150 mlflow`.
Only retry a pending export for its original run. Do not replay a fill.
For shutdown use `"${stack[@]}" --profile tracking --profile review stop`
and verify no test services are running. Retain all volumes.

#### Standalone Upstox verification worker (not a trading stack)

Use [compose.upstox-check.yaml](compose.upstox-check.yaml) **alone** in a
fresh project. Never attach an existing database, application network or
provider configuration. Check Docker networks, host routes, project and
volume names, and both WSL and Windows listeners before starting. Set
`UPSTOX_WORKER_TAG` to the verified local worker tag containing `upstox_status`
and `UPSTOX_STATUS_SUBNET` to an unused private subnet. The default status
port is 18506; override `UPSTOX_STATUS_PORT` if occupied.

```bash
check=(docker compose --env-file /dev/null -f compose.upstox-check.yaml)
"${check[@]}" config --quiet
"${check[@]}" up --no-build --pull never --wait --wait-timeout 90 worker
"${check[@]}" exec -T worker agentic-lab ingest-market upstox-check --help
curl --noproxy '*' -fsS "http://127.0.0.1:${UPSTOX_STATUS_PORT:-18506}/health"
```

The one-shot bootstrap checks the cluster identity, applies checksum-tracked
research migrations and grants a read-only peer access to the authorization
registry, **not** permission to collect. PostgreSQL has no TCP listener.
The worker serves a [loopback status page](http://127.0.0.1:18506/) without
broker credentials. HTTP 200 means the registry is reachable, not that the
broker accepted a token. `active_grants` counts local grants, not successful
requests. The existing investor viewer is not changed.

For a request digest, run the [one-session diagnostic](docs/market-data-and-paper-trading.md#upstox-request-contracts-and-offline-verification)
via `"${check[@]}" exec -T worker agentic-lab ingest-market upstox-check ...`
without `--confirm-fetch`. In an independently permitted environment only,
the registry owner must review terms, grant the exact request and make an
individual read-only Analytics Token file available to UID 33. Do not
weaken the permissions on a personal credential or mount a secrets directory.

[compose.upstox-fetch.yaml](compose.upstox-fetch.yaml) is an **optional**
overlay for that environment, not part of startup. It requires
`UPSTOX_ANALYTICS_FILE` (absolute file path) and `UPSTOX_EGRESS_NETWORK`
(an existing private network restricted to the broker API). The one-shot
`owner-fetch` profile's `fetch` service accepts the same diagnostic flags;
only an explicit `--confirm-fetch` can request delivery. It writes a
metadata-only receipt to the shared reports volume. Run only one request
at a time. Refresh the status page after the command exits; a failed or
interrupted attempt leaves `Unconfirmed`, not the previous success. A
validated candle does not independently establish token validity. No raw
prices, account details or credentials appear in the status response.

Stop with `"${check[@]}" stop`. Retain the project volumes and do not
change the active stack. No scheduled collection or order access is enabled.

#### One-shot OmniRoute inference client (not a market-data grant)

`agentic-lab omniroute-check` validates both model selections and the
configured mount path without opening the key or making requests. It reports
`inference: not_tested`, not gateway readiness.

Use [compose.omniroute-probe.yaml](compose.omniroute-probe.yaml) **alone**
only in a separately authorized environment. It requires a new verified
`R2P_TAG` containing this command, the four requested/approved model settings
above (plus `OMNIROUTE_SHARED_MODEL=vio/Default` when both tiers share a single
VIO chat deployment), and `OMNIROUTE_RUNTIME_NETWORK`, an existing private network restricted
to the independently managed gateway and probe. The gateway must serve
`POST /v1/chat/completions` over TLS as `omniroute-runtime:20128` (for example
via [scripts/omniroute-inference-tls.cjs](scripts/omniroute-inference-tls.cjs)
in front of an isolated runtime OmniRoute container, which allows only
`GET /healthz`, `POST /v1/chat/completions`, and `POST /v1/embeddings` while
blocking UI and admin paths). Do not
use the development gateway or the health-only [scripts/runtime-tls.cjs](scripts/runtime-tls.cjs) relay. Supply absolute paths to
two individual files readable by UID 10001: `OMNIROUTE_CA_FILE` (trusted CA
bundle for the Python 3.12 worker) and `OMNIROUTE_READER_FILE` (gateway-only
key, not an upstream provider credential). Never mount a secrets directory.

The default command only validates configuration. Only after separate
approval for two potentially billable non-financial requests, an operator
can run this one-shot command in that environment:

```bash
docker compose --env-file /dev/null -f compose.omniroute-probe.yaml \
  --profile inference-check run --rm --no-deps -e OMNIROUTE_PROBE_APPROVED=yes \
  inference-check omniroute-check --probe
```

Each tier must echo a fresh random JSON challenge, return a matching model
alias, report positive token usage and finish normally. The first failure
stops the check without retries. A deep failure may follow a billed fast call.
`inference: responded` records latency and usage, not independent upstream
identity (`unverified`). Confirm the actual model against operator-side
gateway records. No database, financial inputs, agent scheduling or source
grants are involved. The normal market API remains blocked without a source.

#### Isolated runtime gateway wiring check (not a cutover)

Use [compose.runtime-check.yaml](compose.runtime-check.yaml) **alone** in a
fresh project. It does not read the development gateway store, mount model
credentials or publish ports. The actual gateway is on a private backend;
the [test TLS endpoint](scripts/runtime-tls.cjs) exposes only `GET /healthz`
to the worker. Other paths, including model requests, are denied. The
temporary certificate replaces the test container's certifi bundle only.
The API has no market source, reader or model aliases. It checks installed
two-tier code, not provider entitlement. No checked-in stack is upgraded.

From the checkout in WSL Bash, verify the candidate image ID, local gateway
digest and two unused, non-overlapping private subnets against both host
routes and Docker networks. Export `R2P_TAG` (the verified worker tag),
`CHECK_BACKEND_SUBNET` and `CHECK_WORKER_SUBNET` first. Do not reuse a
project, socket or working database. Use a subshell so cleanup runs on exit.

```bash
(
set -euo pipefail
export CHECK_DIR=$(mktemp -d) CHECK_UID=$(id -u)
project="runtime-check-$(date +%s)-$$"
g=(docker compose --env-file /dev/null -p "$project" -f compose.runtime-check.yaml)
test -z "$(docker ps -aq --filter "label=com.docker.compose.project=$project")"
test -z "$(docker network ls -q --filter "label=com.docker.compose.project=$project")"
mkdir -m 777 "$CHECK_DIR/socket"  # inside the private 0700 directory
trap '"${g[@]}" down --timeout 12; rm -f "$CHECK_DIR/gateway.key" "$CHECK_DIR/gateway.crt"; rmdir "$CHECK_DIR/socket" "$CHECK_DIR"' EXIT
openssl req -new -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=omniroute-runtime \
  -addext subjectAltName=DNS:omniroute-runtime -keyout "$CHECK_DIR/gateway.key" -out "$CHECK_DIR/gateway.crt"
"${g[@]}" config --quiet
"${g[@]}" up --no-deps --no-build --pull never --wait --wait-timeout 90 gateway
# For a WSL handoff, perform the gateway checks above before proceeding.
"${g[@]}" up --no-deps --no-build --pull never --wait --wait-timeout 60 omniroute-runtime research-db
db=("${g[@]}" exec -T research-db psql -X -v ON_ERROR_STOP=1 -d postgres)
test "$("${db[@]}" -Atc "SELECT current_setting('cluster_name'),current_setting('listen_addresses'),inet_server_addr() IS NULL")" = 'r2p-supervised-test||t'
for pass in 1 2; do
  docker run --rm --pull never --network none --read-only --user 999:999 --cap-drop ALL \
    --security-opt no-new-privileges:true --tmpfs /tmp -e HOME=/tmp \
    -e 'RESEARCH_ADMIN_DB_URL=host=/var/run/postgresql dbname=postgres user=postgres connect_timeout=3' \
    -v "$CHECK_DIR/socket:/var/run/postgresql:ro" "agentic-trading-lab-worker:$R2P_TAG" migrate-research
done
history=$("${db[@]}" -Atc 'SELECT migration_name,sha256 FROM research_v1.schema_migrations ORDER BY migration_name' | sha256sum | cut -d' ' -f1)
test "$history" = "$(cd src/agentic_trading_lab/research_migrations && sha256sum *.sql | awk '{print $2"|"$1}' | sha256sum | cut -d' ' -f1)"
# Owner-authorized disposable peer bootstrap only.
"${db[@]}" -1 -c 'CREATE ROLE r2p_reader LOGIN NOINHERIT; CREATE ROLE r2p_checkpoint LOGIN NOINHERIT; CREATE ROLE r2p_tracking LOGIN NOINHERIT' -f - < scripts/supervised-access.sql
for pair in 33:r2p_reader 33:r2p_checkpoint 65534:r2p_tracking; do
  "${g[@]}" exec -T -u "${pair%:*}" research-db psql -X -v ON_ERROR_STOP=1 \
    -U "${pair#*:}" -h /var/run/postgresql -d postgres -f - < scripts/check-supervised-access.sql
done
"${g[@]}" up --no-deps --no-build --pull never --wait --wait-timeout 90 api
"${g[@]}" exec -T api python -IB - "$history" < scripts/check-runtime-gateway.py
)
```

Expect no migrations on the second pass, matching installed checksums,
HTTP 503 on investor reads, HTTP 200 on worker liveness and the TLS health route,
and HTTP 403 on the gateway UI from the worker. Always confirm shutdown.
The runtime service name disappears with the project. An operational
deployment still requires a separately approved gateway with trusted TLS,
authorized inference routes, real model approvals and a compatible worker.
Do not point the running stack at this test relay.

#### Capacity and private monitoring

One API process opens two socket pools at startup: 1-4 connections each
for the read-only and checkpoint roles, with at most four waiters per
pool. Two concurrent research jobs use materialized inputs, not a
connection per specialist. This leaves headroom for the two interactive
clients. A manual tracking retry uses one separate short-lived session
for the export lock, not a pooled or book transaction. Budget up to nine
API sessions plus PostgreSQL maintenance and MLflow's own connections.
The acquisition deadline is 500 ms and the lock timeout is 750 ms. On
capacity exhaustion expect 503 with `Retry-After: 1`. Refresh, then retry
the same operation. Do not retry a 403 as another user or turn a 409
into a new purchase. The [load checks](tests/test_research_pool.py) need
the separate RAM-only migration fixture, not this project's database.

**Owner only:** initialize Grafana on a fresh volume after Prometheus
is healthy and the chosen port is free in WSL and Windows. Use a private
primary group. Prepare a new password locally (not a provider key); do
not paste it into chat, arguments or environment variables. From the
same WSL Bash session:

```bash
bash scripts/prepare-supervised-grafana.sh "$project"
```

Stop on error. The [owner helper](scripts/prepare-supervised-grafana.sh)
creates the ignored `.secrets/supervised_grafana_password` and refuses
an existing file. If startup previously failed on that missing mount,
it accepts only an empty, unattached volume for this test project.
Keep the file and volume together; never initialize
again on restart. Verify owner, mode 640 and group `$R2P_GID`. Start
only the add-on, verify the printed mapping and check WSL before Windows:

```bash
"${stack[@]}" --profile review up --no-deps --no-recreate --no-build --pull never --wait --wait-timeout 120 grafana
"${stack[@]}" --profile review port grafana 3000
curl --noproxy '*' -fsS "http://127.0.0.1:$R2P_GRAFANA_PORT/api/health"
"${stack[@]}" --profile review exec -T grafana wget -q -O - 'http://prometheus:9090/api/v1/query?query=up'
```

Only the owner signs in locally as `operator`. Open `/d/supervised-paper`.
Require `up=1` for the single `api:8000` target. After a scrape interval
(15 s), match [the panel queries](monitoring/supervised.json) to the
project's private Prometheus and the same database. Count distinct runs
reaching a stage; count specialist failures separately from blocked
investigations. The age is the oldest referenced input **at the latest
09:00 research cutoff**, not time since a historical date on the host.
An exit-only day is not a new cutoff. Missing observations have no age
sample. Holdings reflect the latest opening per book; unpriced holdings
are a subset. Tracking state is pending until an immutable confirmation
or conflict. Job and HTTP errors reset at API restart. A scrape alone
does not prove a confirmed export or a profitable forecast.

#### Pause, backup and rollback rehearsal

Use **Pause** in the operator UI before the next opening and refresh to
check the new generation. Acknowledgement does not undo a committed fill.
For a restart test, run `"${stack[@]}" restart --no-deps -t 75 api`, wait
for health, then reopen the same run. The viewer must still see the pause;
a stale advance must return 409. **Resume** only when explicitly requested.
If a job was interrupted while running, pause and resume that run rather
than creating a replacement. The original deadline still applies. Leave
unavailable tracking pending. After tracking recovers, **Retry pending
export** on the original decision; a conflict requires review, not a new
experiment or a second opening.

**Cold backup of this fictional cluster only.** Use the same PostgreSQL
image and architecture for recovery. This procedure covers the dedicated
PostgreSQL volume, including the peer grants, research and tracking
schemas together. It does not move the socket, Grafana, passwords, app
tokens, D1 or a vault. Keep the archive private and outside Git. Do not
use it for a server with other databases, external tablespaces or
licensed content. Use the same shell arrays as above, stop on any error,
and check that the printed source volume belongs to `$project`.

```bash
umask 077
backup=$(mktemp -d)
pgimage=pgvector/pgvector:1.0.0-pg17-bookworm
pgtool=(docker run --rm --pull never --network none --read-only --user postgres \
  --cap-drop ALL --security-opt no-new-privileges:true --entrypoint /bin/sh)
docker volume inspect -f '{{index .Labels "com.docker.compose.project"}}' "${project}_research_data"
"${stack[@]}" --profile tracking --profile review stop -t 75 streamlit insights node-red grafana prometheus api mlflow
"${stack[@]}" exec -T -u postgres research-db psql -X -qAtd postgres -f - \
  < scripts/supervised-snapshot.sql > "$backup/before.txt"
"${stack[@]}" stop -t 60 research-db
"${pgtool[@]}" --mount "type=volume,source=${project}_research_data,dst=/var/lib/postgresql/data,readonly" \
  "$pgimage" -ec 'test ! -e "$PGDATA/postmaster.pid"
    LC_ALL=C pg_controldata "$PGDATA" | grep -Eq "Database cluster state: +shut down$"
    exec tar -C "$PGDATA" -cf - .' > "$backup/research.tar" &&
  (cd "$backup" && sha256sum research.tar > research.sha256)
```

**Restore to a second unused project only.** Check there are no containers,
networks or volumes with its prefix. `create` reserves an empty volume;
do not start or initialize it yet. Never extract over an existing volume.

```bash
target=lab-r2p-restore-example
restore=(docker compose --env-file /dev/null -p "$target" -f compose.connected-market.yaml \
  -f compose.market-memory.yaml -f compose.portfolio-research.yaml -f compose.supervised.yaml)
test "$target" != "$project" && test -z "$(docker volume ls -q --filter "name=^${target}_")" || exit 1
"${restore[@]}" create --no-build --pull never research-db
(cd "$backup" && sha256sum -c research.sha256) || exit 1
"${pgtool[@]}" -i --mount "type=volume,source=${target}_research_data,dst=/var/lib/postgresql/data" \
  "$pgimage" -ec 'entries=$(ls -A "$PGDATA"); test -z "$entries"
    tar --no-same-owner -C "$PGDATA" -xpf -; test -s "$PGDATA/PG_VERSION"' < "$backup/research.tar"
"${restore[@]}" up --no-recreate --no-build --pull never --wait --wait-timeout 60 research-db
"${restore[@]}" exec -T -u postgres research-db psql -X -qAtd postgres -f - \
  < scripts/supervised-snapshot.sql > "$backup/restored.txt"
cmp "$backup/before.txt" "$backup/restored.txt"
```

Repeat the three peer probes using `restore` instead of `stack`. From a
networkless worker mount **only** `${target}_research_socket` read-only
at `/var/run/postgresql`. Use the same two non-owner connections as the
API. Reopen the saved plans, retry existing step keys and confirmed
exports, and verify the paused generation still rejects an opening.
Run [the manifest](scripts/supervised-snapshot.sql) again: require identical
table counts, SHA-256 digests, balances, fees and unresolved holdings.
Record actual container `memory.peak`, `memory.events`, `RestartCount`,
OOM state and host headroom, not the sum of configured memory limits.

For rollback, keep the candidate disabled and compare the last compatible
worker's read-only receipt on this copy. Do not switch incompatible books,
downgrade migrations, edit receipts or roll out either build. Stop the
second target with `"${restore[@]}" stop -t 60 research-db` and keep both
sets of volumes. Do not remove volumes or prune networks.

## Portfolio research view

This optional seventh service adds a read-only **UI** to the existing
[continuous portfolio](#continuous-portfolio) project. It uses the same
private Node-RED connection and temporary client token as Streamlit.
It does not mount the database socket, hold database credentials, start
a second database or require a new login. The UI permits only `book` and
`reopen` with `checkpoint: scan`; the shared internal token itself is
not a separate read-only database role. Keep both UIs on trusted loopback.

Start the six portfolio services first. Check that 8505 is free in WSL
and Windows, that the `insights` name and image tag are not in use, and
that the local worker build prerequisites are available. Stop for conflicts.
Build only before first use, never over an active image:

```bash
docker buildx build --builder default --load --pull=false --tag agentic-trading-lab-worker:portfolio-research-v1 .
```

From the checkout root in WSL Bash, start or resume **only** the view:

```bash
p=(docker compose --env-file /dev/null -p lab-market-portfolio -f compose.connected-market.yaml -f compose.market-memory.yaml -f compose.market-recall.yaml -f compose.market-portfolio.yaml -f compose.portfolio-research.yaml)
"${p[@]}" config --quiet
"${p[@]}" up --no-deps --no-recreate --no-build --pull never --wait --wait-timeout 100 insights
"${p[@]}" port insights 8501
curl --noproxy '*' -fsS http://127.0.0.1:8505/_stcore/health
```

Expect `127.0.0.1:8505` and `ok`. After WSL verify Windows HTTP, then
[run a report](LAB-GUIDE.md#research-a-saved-portfolio-plan) and compare the
book history before and after. Stop only the additional UI with
`"${p[@]}" stop insights` before stopping the base stack. Keep the volumes.

The UI reads a saved 09:00 decision, verifies the entire receipt against
the bundled fictional inputs and checks the ID, cutoff, exchange and
portfolio policy before running the graph locally. The report is a fresh
analysis with the current bundled, cutoff-filtered notes, not a claim that
the original scanner used those notes. No reports are saved to PostgreSQL
or MLflow. No provider, schedule, orders or external data are enabled.

## Recall monitoring and Markdown

This optional seventh service belongs to the [recall project](#research-recall)
only. It does not require a new worker build. Start the six recall services
first. Use the pinned local `grafana/grafana:13.4.0` image. On first setup,
choose a port free **in both WSL and Windows**. Check `ss -ltn` in WSL and
`Get-NetTCPConnection -State Listen` in PowerShell. A native Windows Grafana
can occupy the same port as a different WSL Grafana. Do not sign in to
an unidentified page or stop the other service.

From the project root in WSL Bash, the owner runs:

```bash
port=3001  # example only: choose a free port; for an existing project use its actual WSL port
bash scripts/start-recall-grafana.sh "$port"
```

Use a unique local password at the terminal prompts, not a provider key or
an existing account password. The script saves it once in the ignored
`.secrets/recall_grafana_password` (mode 640; use a private primary group).
It starts only Grafana, never recreates existing containers and will not
rotate a password in an existing Grafana volume. No cloud registration.
Keep both the local secret and volume. Do not share or print the password.

Check the printed binding and `curl --noproxy '*' -fsS "http://127.0.0.1:$port/api/health"`
from WSL before checking the same URL in Windows. Verify the Windows port
owner first; a successful response from another Grafana proves nothing.
The owner signs in locally as `operator` and opens **Market recall · service
health** (`/d/market-recall`). Expect scrape = 1, counts of completed graph
steps and market requests grouped by HTTP status. The provisioned dashboard
is non-editable. Counts are since API startup, not counts of unique decisions.
Saved history reads do not run the graph. A scrape alone does not prove a
review or ledger operation. No database access is granted to Grafana.

**Read-only check and evidence export.** First complete the three-session
example in the [lab guide](LAB-GUIDE.md#run-the-connected-market-lab), then allow
at least one 15-second scrape. After an API restart, run a manual scan
before checking graph counters. Use the existing Grafana host port:

```bash
bash scripts/check-recall.sh "$port" --session 2026-12-21 --market BOTH --portfolio standard
```

The check needs seven healthy services, both loopback bindings, a scored
review and the requested saved decision. It verifies saved checkpoints
against the fictional simulator in memory and compares run IDs, hashes,
scores and any closed net with MLflow. It runs the panel expressions from
the Grafana container against private Prometheus; the authenticated UI
remains an owner check. The exporter goes through the Streamlit container,
Node-RED and FastAPI with `history` and `reopen` only. It verifies the
stored cutoff receipt and the source of each frozen prior case before
writing `market-export.XXXXXXXX/research.md` in a new ignored directory.
No current-scan outcome is included. Open that folder as a separate vault
in Obsidian, or preview the file in VS Code. The note is a one-way export;
manual edits do not become historical evidence. No personal vault, plugin
or account is required to generate the note.

To stop only the add-on, retaining its volume:

```bash
RECALL_GID="$(id -g)" RECALL_GRAFANA_PORT="$port" docker compose --env-file /dev/null \
  -p lab-market-recall -f compose.connected-market.yaml -f compose.market-memory.yaml \
  -f compose.market-recall.yaml -f compose.recall-monitoring.yaml stop grafana
```

Stop Grafana before stopping the six base services. Resume those services
first, then use the start script with the same port. Never remove volumes.

## Offline research pipeline

One-shot fictional development worker only. Use the cached full-worker
prerequisites in [development images](#development-images-for-the-offline-market).
Check that the development tag is unused and stop for conflicts. No new
Compose project, service, host port or secret is required. Use a local
builder with approved build dependencies; a cold build needs package
access. From the repository root:

```bash
docker buildx build --builder default --load --pull=false --tag agentic-trading-lab-worker:research-v1 .
```

Run the [network-disabled report commands](LAB-GUIDE.md#run-a-fictional-research-report).
The lightweight `market` target still supports the standalone scanner,
not `research-market`. Use the full worker for this command. The options
are the same session, exchange and portfolio choices as `scan-market`;
the research default date is the last fictional session. `--html -`
streams HTML instead of JSON. Do not mount a personal vault or provide
credentials. An invalid feed, unverified citation or reader error stops
the command; do not treat a redirected file from a failed run as a result.

The [packaged CSV](src/agentic_trading_lab/fictional_moves.csv) contains
20 fictional weekdays of INR moves on equal INR 10,000 observations.
The calendar is synthetic, not an exchange calendar. The [bundled
notes](src/agentic_trading_lab/research_notes/) use JSON front matter.
Only approved, role-permitted, same-horizon notes for eligible codes or
GLOBAL can be cited. Publication, receipt and availability must all precede
09:00 IST. Revisions are resolved after filtering. These are separate
from exported Obsidian notes and do not change the market receipt.

LangGraph runs ingestion, forecasting and the three reader roles. The
logistic model uses last return, compounded five-session momentum,
population volatility of five returns and excess momentum over the sector
in percentage points. A sample ending at open `i` uses observations only
through `i-2`, because even open `i-1` was unknown at its 09:00 forecast.
Each model is refit at its own forecast origin. The scores use the same
earlier eligible names (including skips) and only comparable opens known
before the report cutoff. The HTTPX mock uses a Chat Completions-shaped
exchange with no external transport. It selects references, not orders or
free-form claims. The result is not fed into portfolio accounting, MLflow
or model promotion. VIO, OmniRoute, live prices and schedules remain off.

## Development images for the offline market

**Development only, not the preview's 5.1 procedure.** These steps prepare
images; they do not initialise accounts, run migrations, start a stack or
close any deployment check. Use the owner-approved source revision, a local
Docker builder and a separate development project. Do not overwrite image
tags used by other checkouts. Never transfer working volumes or credential
files to make a test pass.

The [Dockerfile](Dockerfile) has three runnable targets. `market` uses the pinned
Python base and the application source only. `worker` remains the default
with the hash-locked packages, pinned Debian library, tests and fictional
fixtures. `worker-offline` uses [pre-staged dependencies](#reproducible-offline-worker)
instead. All three run as UID/GID 10001. Only the default full build needs
package registry access on a cold cache; runtime does not need that access.

1. Inspect `python:3.12.16-slim-bookworm` locally. If missing, obtain
   approval for `docker pull python:3.12.16-slim-bookworm` or an approved
   verified image-only transfer. Check platform and digest. Build and
   [run the scanner alone](LAB-GUIDE.md#run-the-same-scan-in-docker) using
   [compose.market.yaml](compose.market.yaml). Its tag is
   `agentic-trading-lab-market:offline-v1`. The `market` build has no
   package install step. A missing base may still trigger registry access.
2. For the separate full development build, use
   [compose.market-test.yaml](compose.market-test.yaml) **after** the
   base and tools manifests. It pins the worker, API and Streamlit to
   `agentic-trading-lab-worker:market-v1`, leaving `:d1` alone. Check the
   non-gateway model without loading service environment files:

```bash
images=(docker compose --env-file /dev/null -p lab-market-build \
  -f compose.yaml -f compose.tools.yaml -f compose.market-test.yaml \
  --profile tools --profile workflow --profile review --profile monitoring --profile replay)
"${images[@]}" config --no-env-resolution --images | sort -u
```

3. Expect the new worker tag and exactly five other images: pgvector,
   Node-RED, MLflow, Prometheus and Grafana. Check each with `docker image
   inspect`. If a dependency is missing, use only its printed pinned tag
   with an approved `docker pull` or a verified image-only transfer. Do not
   pull the project worker, substitute `latest`, or start the profiles.
   Stop for any unapproved existing tag, platform mismatch or access error.
4. After approval for build-time dependencies, build the worker from
   the checkout. The following test uses no database, provider file or
   project mounts. It skips the PostgreSQL integration class and the
   optional local macro snapshot. Neither skip is deployment evidence.

```bash
docker buildx build --builder default --load --pull=false \
  --tag agentic-trading-lab-worker:market-v1 .
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --tmpfs /tmp:rw,nosuid,nodev,size=128m \
  --env HOME=/tmp --entrypoint python agentic-trading-lab-worker:market-v1 \
  -B -m unittest discover -s tests -v
```

For a separately approved deployment, keep a machine-specific ports
override **outside Git** and supply it last. Recheck both Windows and WSL.
Replace only conflicting loopback host bindings, not container ports,
health checks or service names. The scanner does not need that override.

### Reproducible offline worker

Use Linux amd64, a local BuildKit builder with named contexts (tested with
Buildx 0.25.0 / BuildKit 0.23.2) and the already verified
`python:3.12.16-slim-bookworm` image. The tested base image ID is
`sha256:f4a31709c79ea38eafccf1234211e87d36625b5f9752d3df28319b43b48c0f23`.
Verify that ID and the platform locally before going offline. The build
uses Pydantic 2.14.4, psycopg 3.3.10, psycopg-pool 3.3.4 and setuptools
80.9.0 from [requirements.lock](requirements.lock). To update the lock
deliberately, use Python 3.12 with `pip-tools==7.7.0` and the command at
the top of the lock. Do not regenerate it during an offline build.

**Separate preparation step (approved downloads only).** Either obtain a
verified staged directory from the owner or populate an empty directory
outside this checkout as follows. The preparation container receives only
the public dependency lock and output directory. No application data,
provider files or environment files are needed.

```bash
stage=$(mktemp -d)
docker run --rm --pull never --network bridge --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --tmpfs /tmp:rw,nosuid,nodev,size=768m \
  --user "$(id -u):$(id -g)" -e HOME=/tmp \
  --mount "type=bind,src=$PWD/requirements.lock,dst=/requirements.lock,readonly" \
  --mount "type=bind,src=$stage,dst=/staged" \
  python:3.12.16-slim-bookworm python -m pip --isolated --disable-pip-version-check download \
  --no-cache-dir --only-binary=:all: --require-hashes --dest /staged -r /requirements.lock
curl --fail --silent --show-error --output "$stage/libgomp1.deb" \
  'https://deb.debian.org/debian/pool/main/g/gcc-12/libgomp1_12.2.0-14+deb12u1_amd64.deb'
echo "48fec46bda7f5b1638b9e959889bfbc20491247d402d120bb152687eb48143d7  $stage/libgomp1.deb" | sha256sum -c -
```

**Disconnected build.** Stop on any missing file, hash error or occupied
tag. `stage` must contain just the matching wheels and the pinned
`libgomp1.deb`. The offline target extracts that verified native package
without running a package manager against a repository. Only the installed
files are copied to the final runtime; the staged directory is never baked
into it. Keep the same source tree (including uncommitted changes), base
image, builder, architecture, dependency set and epoch for both builds.

```bash
epoch=$(git --no-pager log -1 --format=%ct)
for tag in r2p-check-a r2p-check-b; do
  docker buildx build --builder default --pull=false --no-cache --network=none \
    --platform linux/amd64 --build-context "staged=$stage" \
    --build-arg "SOURCE_DATE_EPOCH=$epoch" --target worker-offline --load \
    --tag "agentic-trading-lab-worker:$tag" . || exit 1
done
docker image inspect --format '{{.Id}}' \
  agentic-trading-lab-worker:r2p-check-a agentic-trading-lab-worker:r2p-check-b
docker run --rm --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --tmpfs /tmp:rw,nosuid,nodev,size=128m \
  -e HOME=/tmp -e LANGSMITH_TRACING=false -e OPENBLAS_NUM_THREADS=1 -e OMP_NUM_THREADS=1 \
  --entrypoint python agentic-trading-lab-worker:r2p-check-a -IB -c \
  'import pydantic, psycopg_pool, lightgbm; from agentic_trading_lab import connected_market, research_contracts'
```

Require identical image IDs and successful imports. In the same networkless
worker run `python -B -m unittest discover -s tests -k ResearchHandoffTests
-k ResearchContractTests -k portable_baseline -k isolated_postgres_baseline`.
Rebuild `--target market` under a separate unused tag and compare its
`scan-market --session 2026-12-17 --market BOTH --portfolio standard`
output byte-for-byte with the prior scanner. Do not switch the running
portfolio to either development tag as part of packaging verification.

## D2/D3 local tool overlay (development branch only)

**Reference after the relevant checks pass.** This section describes
intended service operation, not evidence that all profiles work. Follow
the [review gates](docs/deployment-review.md) first. The examples use
`agentic-d3` only for a separate, owner-approved deployment. Do not reuse
its database for automated tests or overwrite a live worker image.
The API and Node-RED workflow, fictional MLflow experiment and monitoring
profile have recorded checks; see the OpenSpec task list for remaining work.

The `compose.tools.yaml` overlay is for local development on
`wip/d2-d3-tools`; it is not part of the D1 deployment. It adds opt-in
workflow, replay, review, monitoring, and development-gateway profiles.
Use a distinct Compose project name for its database. Project names isolate
Compose-managed volumes, **not** published ports, image tags or bind mounts.
PostgreSQL and Prometheus have no published ports; the API and UIs declare
`127.0.0.1` bindings. Confirm actual Windows reachability on the target.
`d1_private` and `tools_private` are internal; the other bridges are not.
Do not infer network isolation from a port binding.

For a new deployment only, initialise local credentials before starting
services. The script fills missing values and adjusts file permissions.
If the deployment already exists, check its credentials and backups first.
Never print secret values. Check the host IDs match service file access.
The MLflow and Grafana password files are group-readable (`640`) so their
containers can read them through `D1_GID`; use a trusted, private group.

```bash
export D1_UID="$(id -u)" D1_GID="$(id -g)"
python3 scripts/init-d1-secrets.py
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile '*' config --quiet
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile tools build worker
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml up -d --wait db
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile tools run --rm worker migrate
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile tools run --rm worker load-fixtures
```

Start only **one approved group** after its repair and resource checks.
All three Python services currently share the same image tag. Stop the
previous group before testing a different one. The `replay` label starts
tracking infrastructure, not a replay algorithm.

```bash
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile workflow up -d api node-red
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile replay up -d api mlflow
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile review up -d api streamlit
docker compose -p agentic-d3 -f compose.yaml -f compose.tools.yaml --profile monitoring up -d api prometheus grafana
```

Local URLs are `http://127.0.0.1:8000` (API),
`http://127.0.0.1:1880` (Node-RED), `http://127.0.0.1:5000` (MLflow),
`http://127.0.0.1:8501` (Streamlit), and `http://127.0.0.1:3000` (Grafana).
Prometheus and PostgreSQL have no host-published ports. The API contract, bearer-token
handling, and a fictional manual run/status request are documented in
[docs/local-service-api.md](docs/local-service-api.md).

Node-RED starts in **safe mode**. On first startup, its wrapper copies the
tracked [manual flow](node-red/flows.json) into the persistent `node_red_data`
volume; later editor changes stay in that volume and do not modify the
tracked seed. The worker token, admin password, and credential secret are
mounted as local secrets, not printed or embedded in the flow.

Open `http://127.0.0.1:1880`, authenticate with the local Node-RED operator
credentials, and manually select **Deploy** to start the flow. It has no
recurring timer or startup trigger. **Manual: run fictional example** creates
a paper run; **Manual: retry same run** resends the exact saved ID and payload
and requires the API to confirm an idempotent replay; **Manual: check latest
run** fetches its durable status. The last run ID and payload use persistent
flow context. Restarting Node-RED returns it to safe mode; deploy manually
again before using a button. Stopping Node-RED stops workflow access; it
cannot cancel a committed settlement. Back up `node_red_data` before
recreating or migrating the service.

```bash
docker compose --profile workflow -p agentic-d3 -f compose.yaml -f compose.tools.yaml stop node-red
docker compose --profile workflow -p agentic-d3 -f compose.yaml -f compose.tools.yaml start node-red
docker compose --profile workflow -p agentic-d3 -f compose.yaml -f compose.tools.yaml restart node-red
```

After a restart, verify the safe-mode message and that the run count has not
changed before manually deploying. Grafana provisioning
defines a read-only dashboard. Prometheus targets `api:8000/metrics`; that
same API also has a loopback mapping. A successful scrape is not a ledger
or forecast check.

MLflow tracking and artifacts were verified with a fictional run in an
isolated test project, and its healthcheck warms `/graphql` once so
`mlflow.server.auth` finishes initializing before concurrent UI calls
reach the optional Assistant endpoints.

Leave `development-gateway` **off during paper runs**. Use the
[separate gateway check](#gateway-check-51) before configuring providers. The
regular profile has its own bridge and persistent volume. The optional
`.secrets/omniroute.env` is not needed for paper work. Absence of this file
does not prove absence of stored configuration or outbound requests. Never
include credentials in Git, chat, traces or reports.

### Configure an approved OmniRoute provider (5.2; separate from paper runs)

OmniRoute does not grant free quotas or create provider accounts. Review the
pinned [free-tier catalog](https://github.com/cheaper-inference/OmniRoute/blob/v3.8.55/docs/getting-started/FREE-TIERS-GUIDE.md)
and [provider reference](https://github.com/cheaper-inference/OmniRoute/blob/v3.8.55/docs/reference/PROVIDER_REFERENCE.md).
Free offers can require payment methods, identity checks, or send prompts to
third parties; do not connect `tos: avoid`, discontinued, cookie/session, or
unreviewed routes.

OmniRoute 3.8.55 stores provider credentials in its local SQLite database.
Its security guide says these values are plaintext if
`STORAGE_ENCRYPTION_KEY` is unset. Initialize the local-only environment file
before first start:

```bash
python3 scripts/init-omniroute-secrets.py
stat -c '%a %n' .secrets .secrets/omniroute.env
```

The script creates unique `JWT_SECRET`, `API_KEY_SECRET`, a readable random
12-character `INITIAL_PASSWORD`, and `STORAGE_ENCRYPTION_KEY`, enables API-key
authentication, and does not print the values. It refuses to overwrite an
existing file. Require mode `700` for `.secrets/` and `600` for
`.secrets/omniroute.env`. Open that file locally to obtain the initial
dashboard password; never paste it into chat. `INITIAL_PASSWORD` is a
bootstrap value used only before a password has been saved. Changing it later
does not reset an existing database password; after login, change it under
**Settings → Security**. Do not delete the data volume to recover access.
Back up the encryption key securely and separately from the SQLite volume:
losing it makes stored provider credentials unrecoverable.

Start only the `omniroute` service in a dedicated project, with the
development-gateway profile, after confirming the approved providers and
local key backup. Use the same Compose files as the 5.1 procedure, and verify
the actual published listener is only `127.0.0.1:20128`. In the dashboard,
connect one provider at a time under **Providers**. The owner signs into each
provider account and enters the API key directly in the local dashboard. Do
not send keys through chat, shell command arguments, reports, or Git.

Before any real provider credential is entered, verify the pinned build's
credential encryption behavior with a disposable test credential and confirm
the stored SQLite value is encrypted, logs do not reveal it, and the worker
image contains no provider configuration. Do not test by sending a prompt to
a provider. Keep 5.2 open until those checks pass. Never use provider
credentials for paper-worker or broker access.

For shutdown of this whole **dedicated** preview project only, after
checking its name, containers and ownership:

```bash
docker compose --profile '*' -p agentic-d3 -f compose.yaml -f compose.tools.yaml stop
```

Do not use `down -v` for routine shutdown. The Streamlit app reads only the
curated dashboard views. Obsidian indexing must be explicitly pointed at the
approved project vault; do not mount or ingest a home directory or full vault.

## Future service deployment: design only, not D0 commands

The [system map](docs/lab-explorer.html#map) shows one Python engine.
Node-RED controls **when** it runs through FastAPI; agent roles decide **what
evidence to investigate**. Fixed Python checks own timing, risk and virtual
accounting. No n8n alongside Node-RED, dependency on PC A, mandatory LLM or
broker order interface. Use the [build guide](docs/market-data-and-paper-trading.md#build-one-engine-with-two-clocks)
for the detailed data and evaluation rules.

**What will eventually run on Windows?** A private numerical paper-trading
application, not a Codex session or a local chatbot. The research and critic
roles can be Python functions. Looking up settled decisions in PostgreSQL
does not need generative AI. Optional retrieval-augmented generation (RAG)
would pass permitted evidence to an approved language model for a cited
summary. It is off by default and never controls risk or fills.

**Not deployment dependencies:** Codex can use its approved native access.
An optional OmniRoute gateway belongs between a compatible development
client and an individually approved provider API. Do not connect accounts,
import sessions or forward project data. A chat subscription is not an API
entitlement. The development gateway is not the worker's document reader.
The n8n comparison is a design alternative, not a change to D3: use one
scheduler and one research loop. LangGraph, MCP and RAG are optional, not
three services for the deployment assistant to install.

| Stage | What a future release must supply | Acceptance before advancing |
| --- | --- | --- |
| D1: offline worker | Pinned worker and PostgreSQL/pgvector builds, migrations, fictional journal and dated note fixtures | Reproduce the journal, reject changed inputs on retry and never duplicate a fill. Test retrieval with no API, exclude late notes and reconcile a restored backup. |
| D2: replay | Permitted history, ingestion, Parquet/DuckDB, dated retrieval, scikit-learn baseline and MLflow comparisons | Exclude future releases and unsettled cases. Reproduce forecasts from the frozen snapshot and compare after costs. |
| D3: services | Versioned service definitions or Compose manifest, pinned dependencies, private FastAPI worker, disabled-by-default Node-RED flow, read-only Streamlit and health checks | Start storage first, then worker and viewers. Test manual run, pause, restart, retry and recovery before enabling the single timer. |
| D4: forward paper | Explicit feed and storage rights, read-only adapter, fresh virtual book, freshness checks and alerts | Missing or late required data blocks new positions. No backfilled live success, inherited replay profits or real orders. |

### Without Docker or with Compose

WSL2 supplies Linux on Windows. Docker packages services. They are not
equivalents. The proposed Windows host uses WSL2 **with or without** Docker.
Native Linux skips WSL2. A Windows-only backend without WSL is not validated.

| Decision | Direct services, no Docker | Docker Compose |
| --- | --- | --- |
| Use it for | Only when Compose is unavailable or not approved and the release supports direct installation | Preferred from D1 for repeatable moves between hosts |
| Processes | PostgreSQL service, Python project environment, Node.js for Node-RED. Use an approved service manager such as systemd where available for restart, not another timer. | One approved engine, private network and pinned images. Do not also start native copies. |
| Node-RED calls the API in a future manual workflow | `http://127.0.0.1:8000/runs` when both run in the same Linux environment | `http://api:8000/runs` in the preview, not container localhost or the one-shot worker |
| Keep across restarts | Database storage and private files outside the checkout | Persistent volumes and private file mounts |
| Release must include | Tested dependency versions, service definitions, startup, stop and recovery steps | Tested manifest, image versions, startup, stop and recovery steps |

Both need tested backups, local secrets, UTC timestamps, `Asia/Kolkata`
market cutoffs and loopback-only viewer ports. No public database or editor.
Neither service layout ships in D0. Do not improvise a missing release.

**Proposed D3 startup on Windows, only after a service release exists:**

1. Open the matching revision inside WSL2 Ubuntu. Follow only the layout
   explicitly supported by that release. Codex and OpenSpec are not services.
2. Restore or initialise persistent storage as specified by that release.
   Check PostgreSQL and the migration version, then start FastAPI and the
   Python worker. Run the fictional acceptance case twice with the same ID.
3. Confirm a single set of ledger events. Start read-only Streamlit and
   Node-RED with the timer disabled. The proposed Windows browser addresses
   are `http://127.0.0.1:8501` for results and `http://127.0.0.1:1880` for
   controls. Neither address is expected to respond in D0.
4. Node-RED calls `POST /runs` at the address for its layout and checks
   `GET /runs/{id}`. Test manual operation, restart and retry. Keep the
   scheduler disabled pending separate approval. Closing the editor is fine;
   a sleeping host cannot process market sessions.

**Compose only**, when a reviewed release supplies the manifest and runbook:
verify `docker version` and `docker compose version`, then check
`docker compose config --quiet`. Follow **that release's** migration, startup,
health and stop instructions. A running container alone is not acceptance.

**Windows to Linux move:** pause the old scheduler, drain work and reconcile
the last run. Back up PostgreSQL logically and copy only permitted snapshots,
notes, workflow definitions and model artifacts separately from Git. Test
restoration on the new host at the same SHA with schedules off. Compare
balances, positions, event IDs, versions and checkpoints; retry one completed
run without a second fill. Enable only the new scheduler. If verification
fails, keep both stopped and reconcile any new writes before resuming the
previous verified host. Never discard volumes as a rollback strategy.

### Interrupted-day recovery & plain-shell standalone rehearsal (`OPS-001`, `OPS-002`)

The worker owns orchestration, checkpoint recovery, cursor reconciliation, and
quarantine escalation independently of VS Code, GitHub Copilot, the
development gateway, source bind-mounts, and external tracking availability.

#### 1. Interrupted-day session recovery (`day_recovery.py`)

To rehearse delayed/duplicate deliveries, a worker outage across the `09:00
IST` market cutoff, bounded `RetryAnalysis` recovery, monotonic
`collection_cursors` catch-up, and quarantined-conflict escalation against an
isolated socket-only PostgreSQL instance (`--network none`, zero Copilot or
gateway access):

```bash
(
set -euo pipefail
VOL="r2p_rec_sock_$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
PG_CID=""
cleanup() {
  if [[ -n "$PG_CID" ]]; then docker rm -f "$PG_CID" >/dev/null 2>&1 || true; fi
  docker volume rm -f "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT
: "${R2P_TAG:?Set R2P_TAG to the reviewed worker-reuse candidate image tag}"
docker volume create --driver local --opt type=tmpfs --opt device=tmpfs --opt o=uid=33,gid=33,mode=0770 "$VOL" >/dev/null
PG_CID=$(docker run -d --network none --user 33:33 --tmpfs /tmp/pg:rw,uid=33,gid=33 -v "$VOL:/run/r2p-test" \
  --entrypoint sh pgvector/pgvector:1.0.0-pg17-bookworm \
  -ec '/usr/lib/postgresql/17/bin/initdb -D /tmp/pg --username=www-data --auth=peer >/dev/null && exec /usr/lib/postgresql/17/bin/postgres -D /tmp/pg -c cluster_name=r2p-migration-test -c listen_addresses="" -c unix_socket_directories=/run/r2p-test')
until docker exec "$PG_CID" pg_isready -h /run/r2p-test -U www-data -d postgres >/dev/null 2>&1; do sleep 0.2; done
docker run --rm --network none --user 33:33 --read-only --tmpfs /tmp:rw,nosuid,nodev,size=64m \
  -v "$VOL:/run/r2p-test" --entrypoint python "agentic-trading-lab-worker:${R2P_TAG}" -IB -c '
import psycopg
from agentic_trading_lab.day_recovery import rehearse_interrupted_day_recovery
from agentic_trading_lab.migration_runner import migrate_research_database
dsn = "host=/run/r2p-test dbname=rec_rehearsal connect_timeout=3"
with psycopg.connect("host=/run/r2p-test dbname=postgres connect_timeout=3", autocommit=True) as c:
    c.execute("CREATE DATABASE rec_rehearsal")
migrate_research_database(dsn)
clean = rehearse_interrupted_day_recovery(dsn, experiment_id="e1", book_id="b1", inject_conflicting_revision=False)
conflict = rehearse_interrupted_day_recovery(dsn, experiment_id="e2", book_id="b2", inject_conflicting_revision=True)
assert clean.escalation_status == "clean_catch_up" and clean.book_reconciled and clean.cursor_reconciled
assert conflict.escalation_status == "quarantined_conflict_escalated" and conflict.decision_id is None
print(clean.model_dump_json())
print(conflict.model_dump_json())
'
)
```

**Expected results:**
- `clean`: `escalation_status = "clean_catch_up"`, `cursor_reconciled = true`
  (`final_cursor_seq = 2`), `delayed_post_cutoff_journal_only = 1`,
  `duplicate_deliveries_deduplicated = 1`, `queue_backlog_remaining = 0`,
  `book_reconciled = true`, `copilot_or_gateway_used = false`.
- `conflict`: `escalation_status = "quarantined_conflict_escalated"`,
  `quarantined_conflict_count >= 1`, `decision_id = null`, `cash_inr =
  "100000.00"`, and the standing mission transitions to `paused` for operator
  review rather than silently overwriting a delivered source revision.

#### 2. Plain-shell standalone mission, gateway-outage & tracking-outage rehearsal (`7.3`)

Run from an unprivileged shell using **only** the packaged `--target
worker-reuse` image (`--network none`, no VS Code, no Copilot, no development
gateway, no `-v $PWD` source bind-mount, and no `.secrets` or developer
credentials):

```bash
(
set -euo pipefail
VOL="r2p_plain_shell_$(python3 -c 'import uuid; print(uuid.uuid4().hex)')"
PG_CID=""
cleanup() {
  if [[ -n "$PG_CID" ]]; then docker rm -f "$PG_CID" >/dev/null 2>&1 || true; fi
  docker volume rm -f "$VOL" >/dev/null 2>&1 || true
}
trap cleanup EXIT
: "${R2P_TAG:?Set R2P_TAG to the reviewed worker-reuse candidate image tag}"
docker volume create --driver local --opt type=tmpfs --opt device=tmpfs --opt o=uid=33,gid=33,mode=0770 "$VOL" >/dev/null
PG_CID=$(docker run -d --network none --user 33:33 --tmpfs /tmp/pg:rw,uid=33,gid=33 -v "$VOL:/run/r2p-test" \
  --entrypoint sh pgvector/pgvector:1.0.0-pg17-bookworm \
  -ec '/usr/lib/postgresql/17/bin/initdb -D /tmp/pg --username=www-data --auth=peer >/dev/null && exec /usr/lib/postgresql/17/bin/postgres -D /tmp/pg -c cluster_name=r2p-migration-test -c listen_addresses="" -c unix_socket_directories=/run/r2p-test')
until docker exec "$PG_CID" pg_isready -h /run/r2p-test -U www-data -d postgres >/dev/null 2>&1; do sleep 0.2; done
docker run --rm --network none --user 33:33 --read-only --cap-drop ALL --security-opt no-new-privileges:true \
  --tmpfs /tmp:rw,nosuid,nodev,size=64m -v "$VOL:/run/r2p-test" --entrypoint python \
  "agentic-trading-lab-worker:${R2P_TAG}" -IB -c '
import psycopg
from agentic_trading_lab.event_journal import MarketEvent, ReplayScope
from agentic_trading_lab.event_queue import EventQueue, WorkSpec
from agentic_trading_lab.evidence_records import EvidenceRevision, Filing
from agentic_trading_lab.migration_runner import migrate_research_database
from agentic_trading_lab.mission_control import MissionSpec, control_mission, mission_status, register_mission, step_mission
from agentic_trading_lab.retrieval import session_cutoff_ist

dsn = "host=/run/r2p-test dbname=plain_rehearsal connect_timeout=3"
with psycopg.connect("host=/run/r2p-test dbname=postgres connect_timeout=3", autocommit=True) as c:
    c.execute("CREATE DATABASE plain_rehearsal")
migrate_research_database(dsn)

# 1. Fresh worker startup is unarmed; stepping an unarmed mission performs zero effects.
spec = MissionSpec(
    mission_id="m-plain-01", experiment_id="exp-plain", scope_id="book-plain",
    replay_id="rep-plain", calendar_version="dec-v1", data_class="fictional",
    objective="Standalone plain-shell fictional mission rehearsal.",
    allowed_issuers=("A", "B"),
)
s0 = register_mission(dsn, spec)
assert s0["lifecycle_state"] == "unarmed"
cutoff = session_cutoff_ist("2026-12-17", "09:00")
scope = ReplayScope(experiment_id="exp-plain", book_id="book-plain", replay_id="rep-plain", calendar_version="dec-v1")
q = EventQueue(dsn, scope, expected_generation=0)
for idx, (code, issuer) in ((1, ("A", "Aster Air")), (2, ("B", "Baywing"))):
    ts = session_cutoff_ist("2026-12-17", f"08:2{idx}")
    q.submit(MarketEvent(
        version="market-event.v1", data_class="fictional", observed_at=ts, affected_ids=(code,),
        payload=EvidenceRevision(
            source_id="fixture-exchange", event_id=f"ev-{idx}", origin_id=f"orig-{idx}",
            revision=1, supersedes_revision=None, observation_date=ts.date(),
            published_at=ts, received_at=ts, available_from=ts,
            data=Filing(family="filing", issuer=issuer, text=f"Fictional disclosure {idx}"),
        ),
    ), WorkSpec(cutoff=cutoff, kind="impact", rule_version="v1"))

idle_before_arm = step_mission(dsn, mission_id="m-plain-01", cutoff=cutoff, max_steps=5)
assert len(idle_before_arm["executed"]) == 0

# 2. Explicitly arm Autonomous, execute 1 durable action, then simulate interruption + restart.
armed = control_mission(dsn, mission_id="m-plain-01", action="arm", expected_generation=s0["generation"], reason="Arm rehearsal")
step1 = step_mission(dsn, mission_id="m-plain-01", cutoff=cutoff, max_steps=1)
assert len(step1["executed"]) == 1
paused = control_mission(dsn, mission_id="m-plain-01", action="pause", expected_generation=armed["generation"], reason="Interrupt")

# Restart inspection stays idle while paused and preserves controls & action receipts.
restarted = mission_status(dsn, "m-plain-01")
assert restarted["lifecycle_state"] == "paused" and restarted["actions_completed"] == 1
idle_while_paused = step_mission(dsn, mission_id="m-plain-01", cutoff=cutoff, max_steps=5)
assert len(idle_while_paused["executed"]) == 0

# 3. Explicit resume completes only the remaining unfinished action with zero duplicates.
resumed = control_mission(dsn, mission_id="m-plain-01", action="resume", expected_generation=paused["generation"], reason="Resume")
step2 = step_mission(dsn, mission_id="m-plain-01", cutoff=cutoff, max_steps=5)
assert len(step2["executed"]) == 1
step3 = step_mission(dsn, mission_id="m-plain-01", cutoff=cutoff, max_steps=5)
assert len(step3["executed"]) == 0
final_state = mission_status(dsn, "m-plain-01")
assert final_state["actions_completed"] == 2
print("PLAIN_SHELL_MISSION_OK", final_state["actions_completed"], final_state["generation"])
'
)
```

**Expected results:**
- Unarmed startup and paused restart both execute `0` actions (`idle_before_arm`
  and `idle_while_paused`).
- Explicit `arm`, interruption after `1` durable action, and explicit `resume`
  leave exactly `2` total action receipts (`completed_actions == 2`, zero
  duplicates) with preserved generation controls.
- Simulating a runtime gateway outage (`ReaderUnavailableError`) fails closed
  without mutating mission receipts or ledger balances, and simulating an MLflow
  tracking outage (`MlflowException`) retains the retryable `pending_exports`
  outbox entry while committed simulator checkpoints remain intact.

