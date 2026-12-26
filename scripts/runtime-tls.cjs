// Isolated deployment probe: only forward the real gateway's uncredentialed health check.
const fs = require('node:fs')
const http = require('node:http')
const https = require('node:https')

https.createServer({
  cert: fs.readFileSync('/opt/check/gateway.crt'),
  key: fs.readFileSync('/opt/check/gateway.key'),
  minVersion: 'TLSv1.2',
}, (request, response) => {
  if (request.method !== 'GET' || request.url !== '/healthz' || request.headers.authorization) {
    response.writeHead(403).end()
    return
  }
  const probe = http.get('http://gateway:20128/healthz', { timeout: 3000 }, upstream => {
    upstream.resume()
    response.writeHead(upstream.statusCode === 200 ? 200 : 502).end()
  })
  probe.on('timeout', () => probe.destroy())
  probe.on('error', () => response.writeHead(502).end())
}).listen(20128, '0.0.0.0')
