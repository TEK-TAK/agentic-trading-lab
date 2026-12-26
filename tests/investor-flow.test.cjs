// Run only inside the network-disabled Node-RED image with api mapped to loopback.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { lookup } = require("node:dns/promises");
const http = require("node:http");
const { once } = require("node:events");
const { mkdtempSync, writeFileSync } = require("node:fs");
const { test } = require("node:test");
const { setTimeout: wait } = require("node:timers/promises");

test("supervised workflows preserve scope, mission responses and operator identity", { timeout: 25000 }, async t => {
    assert.equal((await lookup("api")).address, "127.0.0.1");
    const seen = [];
    const commands = [];
    const mission = { lifecycle_state: "armed", next_action: "standby", generation: 2 };
    const stub = http.createServer(async (req, res) => {
        seen.push([req.method, req.url, req.headers.authorization]);
        if (req.method === "POST") {
            let body = "";
            for await (const chunk of req) body += chunk;
            commands.push(JSON.parse(body));
        }
        if (req.url === "/market/v2/missions?mission_id=broken") {
            res.end("not JSON");
            return;
        }
        if (req.url === "/market/v2/missions" && req.method === "POST" && commands.at(-1).expected_generation === 0) {
            res.writeHead(409, { "content-type": "application/json" });
            res.end(JSON.stringify({ detail: "Generation changed" }));
            return;
        }
        res.writeHead(req.headers.authorization ? 200 : 401, { "content-type": "application/json" });
        res.end(req.url.split("?")[0] === "/market/v2/missions" ? JSON.stringify(mission) : "{}");
    });
    stub.listen(8000, "127.0.0.1");
    await once(stub, "listening");
    t.after(() => stub.close());
    const userDir = mkdtempSync("/tmp/flow-test-");
    writeFileSync(`${userDir}/package.json`, JSON.stringify({ private: true }));
    const child = spawn(process.execPath, [
        "node_modules/node-red/red.js", "--no-telemetry", "--userDir", userDir,
        "--settings", "/opt/market/settings.js"
    ], { stdio: "inherit" });
    t.after(() => child.kill("SIGTERM"));
    const origin = "http://127.0.0.1:1880/market/v2/";
    for (let i = 0; i < 80; i++) {
        try {
            if ((await fetch(origin + "status")).status === 401) break;
        } catch (error) {
            if (error.cause?.code !== "ECONNREFUSED") throw error;
        }
        await wait(200);
    }
    assert.equal(seen.at(-1)?.[1], "/market/v2/status");
    seen.length = 0;
    const headers = { authorization: "Bearer fixture" };
    const book = "experiment_id=a&book_id=b";
    const selection = book + "&run_id=c&as_of=2026-12-17T09%3A00%3A00%2B05%3A30";
    for (const path of ["investor/runs?" + book, "investor/summary?" + selection]) {
        const response = await fetch(origin + path, { headers });
        assert.equal(response.status, 200);
        assert.ok(response.headers.get("x-market-flow"));
        assert.equal(response.headers.get("cache-control"), "no-store");
        assert.deepEqual(seen.at(-1), ["GET", "/market/v2/" + path, "Bearer fixture"]);
    }
    const runs = origin + "investor/runs?" + book;
    assert.equal((await fetch(runs + "&url=other", { headers })).status, 422);
    assert.equal((await fetch(runs + "&book_id=c", { headers })).status, 422);
    assert.equal((await fetch(runs, { headers, method: "POST" })).status, 404);
    assert.equal(seen.length, 2);
    const replay = origin + "replay";
    const scope = book + "&replay_id=morning";
    assert.equal((await fetch(replay + "?" + scope, { headers })).status, 200);
    assert.deepEqual(seen.at(-1), ["GET", "/market/v2/replay?" + scope, "Bearer fixture"]);
    assert.equal((await fetch(replay + "?" + scope + "&replay_id=other", { headers })).status, 422);
    const pause = { action: "pause", generation: 0, replay_id: "morning", experiment_id: "a", book_id: "b" };
    const command = await fetch(replay, {
        method: "POST", headers: { ...headers, "content-type": "application/json" },
        body: JSON.stringify(pause)
    });
    assert.equal(command.status, 200);
    assert.deepEqual(commands, [pause]);
    assert.deepEqual(seen.at(-1), ["POST", "/market/v2/replay", "Bearer fixture"]);
    assert.equal(seen.length, 4);

    // Sources inventory (no query params permitted)
    assert.equal((await fetch(origin + "sources", { headers })).status, 200);
    assert.deepEqual(seen.at(-1), ["GET", "/market/v2/sources", "Bearer fixture"]);
    assert.equal((await fetch(origin + "sources?extra=1", { headers })).status, 422);

    // Connected event-research GET + POST and collections/preview + control POST allowlist
    const evScope = book + "&run_id=ev1";
    assert.equal((await fetch(origin + "event-research?" + evScope, { headers })).status, 200);
    assert.deepEqual(seen.at(-1), ["GET", "/market/v2/event-research?" + evScope, "Bearer fixture"]);
    assert.equal((await fetch(origin + "event-research?" + book, { headers })).status, 422);

    for (const [subpath, payload] of [
        ["event-research", { version: "r2p.v1", window: 0 }],
        ["control", { action: "pause", generation: 0 }],
        ["missions", {
            action: "tick", mission_id: "morning", expected_generation: 1,
            calendar_version: "nse-bse-v1", market_status: "holiday",
            observed_at: "2026-12-17T09:00:00+05:30",
        }],
        ["missions", { action: "refresh_session", mission_id: "morning", expected_generation: 2 }],
        ["collections/preview", { adapter: "evidence-v1", cutoff: "2026-12-17T09:00:00+05:30" }],
    ]) {
        const res = await fetch(origin + subpath, {
            method: "POST",
            headers: { ...headers, "content-type": "application/json" },
            body: JSON.stringify(payload),
        });
        assert.equal(res.status, 200);
        if (subpath === "missions") assert.deepEqual(await res.json(), mission);
        assert.deepEqual(commands.at(-1), payload);
        assert.deepEqual(seen.at(-1), ["POST", "/market/v2/" + subpath, "Bearer fixture"]);
    }

    // Disallowed mutation routes remain blocked at the Node-RED boundary
    for (const blocked of ["review", "drift-review", "policy"]) {
        assert.equal((await fetch(origin + blocked, {
            method: "POST",
            headers: { ...headers, "content-type": "application/json" },
            body: "{}",
        })).status, 404);
    }
    assert.equal(seen.length, 11);

    const override = await fetch(origin + "missions", {
        method: "POST", headers: { ...headers, "content-type": "application/json" },
        body: JSON.stringify({ action: "refresh_session", mission_id: "morning", expected_generation: 2,
            market_status: "open" }),
    });
    assert.equal(override.status, 422);
    assert.equal(seen.length, 11);

    const status = await fetch(origin + "missions?mission_id=morning", { headers });
    assert.deepEqual(await status.json(), mission);
    assert.equal(status.headers.get("cache-control"), "no-store");
    assert.ok(status.headers.get("x-market-flow"));
    const conflict = await fetch(origin + "missions", {
        method: "POST",
        headers: { ...headers, "content-type": "application/json" },
        body: JSON.stringify({ action: "pause", mission_id: "morning", expected_generation: 0 }),
    });
    assert.equal(conflict.status, 409);
    assert.deepEqual(await conflict.json(), { detail: "Generation changed" });
    const broken = await fetch(origin + "missions?mission_id=broken", { headers });
    assert.equal(broken.status, 502);
    assert.deepEqual(await broken.json(), { detail: "Invalid mission response" });
    assert.equal(seen.length, 14);

    for (const path of ["start", "pause", "resume", "cancel", "advance", "tracking-retry", "missions/assisted", "leads"]) {
        const count = seen.length;
        const response = await fetch(origin + path, {
            method: "POST", headers: { ...headers, "content-type": "application/json" }, body: "{}",
        });
        assert.equal(response.status, 200, path);
        assert.deepEqual(seen.slice(count), [["POST", "/market/v2/" + path, "Bearer fixture"]]);
    }
});
