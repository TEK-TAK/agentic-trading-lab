module.exports = {
    uiPort: 1880,
    httpAdminRoot: false,
    disableEditor: true,
    flowFile: "/opt/market/supervised-flow.json",
    readOnly: true,
    externalModules: { autoInstall: false },
    httpRequestTimeout: 60000,
    functionGlobalContext: {
        fs: require("node:fs")
    }
};
