// Run only inside the network-disabled Node-RED image with api mapped to loopback.
const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { lookup } = require("node:dns/promises");
const http = require("node:http");
const { once } = require("node:events");
const { mkdtempSync, writeFileSync } = require("node:fs");
const { test } = require("node:test");
const { setTimeout: wait } = require("node:timers/promises");

test("fixed investor reads and operator replay requests preserve scope and identity", { timeout: 25000 }, async t => {
    assert.equal((await lookup("api")).address, "127.0.0.1");
    const seen = [];
    const commands = [];
    const stub = http.createServer(async (req, res) => {
        seen.push([req.method, req.url, req.headers.authorization]);
        if (req.method === "POST") {
            let body = "";
            for await (const chunk of req) body += chunk;
            commands.push(JSON.parse(body));
        }
        res.writeHead(req.headers.authorization ? 200 : 401, { "content-type": "application/json" });
        res.end("{}");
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
});
