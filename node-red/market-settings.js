const fs = require("fs");
const crypto = require("crypto");

module.exports = {
    uiPort: 1880,
    httpAdminRoot: false,
    disableEditor: true,
    flowFile: "/opt/market/market-flow.json",
    flowFilePretty: true,
    readOnly: true,
    externalModules: { autoInstall: false },
    httpRequestTimeout: 15000,
    httpNodeMiddleware(req, res, next) {
        const token = fs.readFileSync("/run/market/token", "utf8");
        const expected = Buffer.from(`Bearer ${token}`);
        const supplied = Buffer.from(req.headers.authorization || "");
        if (!token || supplied.length !== expected.length || !crypto.timingSafeEqual(supplied, expected)) {
            return res.sendStatus(401);
        }
        next();
    }
};
