# M0 delivery and release gates

Use the [mission](product-architecture.md) and [register](requirements.md)
before opening a change. One canonical supervised worker should serve the API
and both operator/review interfaces. The separate React viewer consumes
read-only projections. Do not treat all Compose overlays as concurrent
production services.

## Definition of done

1. **Scope:** name a requirement, current gap, owner, dependencies, allowed
   data class, consumer and explicit non-goals. Write the successful journey,
   failure case and measurable thresholds before coding. For example:
   `- [ ] 1.1 [DAT-002] Persist a revision; inject a crash and verify one receipt on retry.`
2. **Implementation:** test the real boundary. Include permissions, malformed
   input, absent evidence, exact-cutoff records, duplicates and interruption
   where applicable. Test doubles are appropriate for transports, not the
   orchestration being claimed. Preserve original acceptance selectors.
3. **Integration:** follow a request through the intended interface, restricted
   roles, storage, consumer and read-only result. Test a conflicting input
   and prove no unauthorized effects. Check **books and book classes** as
   well as ledger events, positions, decisions, fees and exports for research
   isolation. The existing F2 test does not yet establish RES-002.
4. **Package:** test the installed worker without checkout mounts or
   `PYTHONPATH`. Compare build inputs with the installed code and migrations.
   Test ports, role paths and dashboard assets separately in an isolated
   deployment. A passing import or `healthy` flag is insufficient.
5. **Acceptance:** identify commit, image ID, environment, input class,
   commands, expected/observed results, failures, skips, cleanup and next
   decision in a local copy of the [report template](../handoff/REPORT.template.txt).
   Attach only sanitized evidence references to decisions. Required failures
   or skips leave that gate open. Do not erase earlier failures, silently
   narrow the test set, or equate task count with product readiness.

Record independent results for **source**, **packaged**, **deployed** and
**operational**. A feature can pass one and fail the next. An operational
claim needs the actual authorized source, observed cadence, retained
revisions, reconciled outcomes and recovery evidence over a declared period.

### Local checks

From the repository root:

```sh
python3 -B scripts/check-architecture.py
OPENSPEC_TELEMETRY=0 openspec validate --all --strict --no-interactive
```

For each **new** change, also run `python3 -B scripts/check-architecture.py
--change CHANGE_NAME` before implementation and again before review. The
first command checks the M0-M8 register, local anchors and original F/R/A/G/N
IDs. The change option rejects checkboxes without a known requirement.
It does not certify the scope or quality of an assertion. Existing plans
remain historical evidence; do not rewrite them just to satisfy this convention.
These are local checks, not an enforced remote branch policy.

## Route boundaries

| Consumer | Expected contract | Acceptance boundary |
| --- | --- | --- |
| Operator | Ordinary start, controls, advance, tracking retry and optional manual replay | [Node-RED allowlist](../node-red/supervised-flow.json) to [FastAPI](../src/agentic_trading_lab/supervised_api.py); verify each method and 401/403/409 cases. |
| Operator, private API only | Opt-in GET/POST event research and POST collection preview | No current Node-RED route. Preview reads registered fictional samples only. Keep connected IDs non-executable. |
| Viewer or operator, private API | GET sources and GET status | Sources is not currently relayed. Recorded observations are not provider probes. |
| Browser viewer | GET investor runs and summary | [Fixed relay](../src/agentic_trading_lab/investor_relay.py) through Node-RED; no operator token in browser, no dispatch, no raw evidence. |

Add a route to a relay only if the intended consumer needs it. Update the
method allowlist, scope validation, tests and [API guide](local-service-api.md)
together. Never proxy an arbitrary destination or make the viewer writable.

## Candidate image procedure

The reference release build remains the [verified staged build](../DEPLOYMENT.md#reproducible-offline-worker).
For a **local development candidate only**, `worker-reuse` can reuse the
Python environment and native OpenMP library from a trusted local Linux
amd64 worker. It requires the same Python patch and byte-identical lock,
reinstalls the project offline, checks package dependencies and copies the
current application tree. It does not reuse a running container, volume,
installed application version or credentials. A matching lock is not proof
of the donor's provenance; verify the donor ID first. Never use an unknown
image. A cache-based build is not the two-build reproducibility test.

Example for the reviewed local donor, from a clean checkout with the base
Python image already cached. Use a new tag; stop on a mismatch.

```bash
set -eu
test -z "$(git status --porcelain)"
revision=$(git rev-parse HEAD)
donor=agentic-trading-lab-worker:r2p-supervised-v4
test "$(docker image inspect --format '{{.Id}}' "$donor")" = \
  sha256:16755bb046d02d5f20e9f8e1c3dce4cbba70e900f1b4fb1fd85c5b47e205aa05
candidate="agentic-trading-lab-worker:m0-$(git rev-parse --short=12 HEAD)"
test -z "$(docker image ls -q "$candidate")"
docker buildx build --builder default --network=none --pull=false --load \
  --target worker-reuse --build-arg "REUSE_WORKER=$donor" \
  --label "org.opencontainers.image.revision=$revision" -t "$candidate" .
docker image inspect --format '{{.Id}} {{index .Config.Labels "org.opencontainers.image.revision"}}' "$candidate"
docker run --rm -i --pull never --network none --read-only --cap-drop ALL \
  --security-opt no-new-privileges:true --tmpfs /tmp:rw,size=128m \
  -e HOME=/tmp -e MLFLOW_ENABLE_TELEMETRY=false -e OPENBLAS_NUM_THREADS=1 \
  --entrypoint python "$candidate" -IB - < scripts/check-packaged-worker.py
docker run --rm --pull never --network none --read-only --tmpfs /tmp \
  -e HOME=/tmp -e MLFLOW_ENABLE_TELEMETRY=false --entrypoint python "$candidate" \
  -B -m unittest tests.test_market_snapshot tests.test_research_contracts \
  tests.test_research_handoffs tests.test_investor_relay -q
```

The package check compares the worker's embedded build inputs, not arbitrary
host files. Confirm the label matches the intended revision. Exercise
the [migration regressions](../tests/test_research_migrations.py),
`SourceInventoryTests`, `ConnectedOperatorApiTests` and the connected F2
journey from [the integration suite](../tests/test_ami_integrated_journey.py)
using only a fresh socket-only `r2p-migration-test` cluster, private socket
mount and `R2P_MIGRATION_TEST=1`. No source, fixture or working database mounts.
Test Node-RED with [the fixed-flow test](../tests/investor-flow.test.cjs)
and dashboard types, tests and a separate build per the [preview guide](../README.md#investor-dashboard-local-fixture-preview).

## Deployment inventory and rollback

| Project or component | Treatment |
| --- | --- |
| `lab-connected-market`, `lab-market-memory`, `lab-market-recall`, `lab-market-portfolio` | Legacy regression stacks. Retain stopped data and containers, not always-on dependencies. |
| `agentic-d3` OmniRoute | Optional developer gateway. Not a runtime prerequisite. |
| `lab-r2p-vio-live` | Preserve current deployment. Its name is not evidence of data access or parity. Do not replace it during acceptance. |
| `docnav-mcp` and unrelated services | Outside lab ownership. No lifecycle changes. |
| Training and diagnostics | Separate capped, offline jobs. Not dependencies of the paper worker. |

Before any future cutover, inventory image IDs, volumes, ports, schema
checksums, UI asset hashes and pending work. Prove a cold restore into an
isolated project and reconcile original event IDs and balances. Test the
candidate against that isolated environment with no provider or timer.
Require approval before replacing a deployment. Roll back by stopping
admission, preserving receipts and selecting the last verified image with
its compatible store. Never roll back by editing migration history, pruning
Docker resources or deleting a volume. Restart retained containers only
after checking ownership, port availability and current authorization;
start storage before consumers. A stopped gateway stays off unless separately
requested.
