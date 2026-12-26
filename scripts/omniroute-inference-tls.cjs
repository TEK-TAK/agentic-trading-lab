// Hardened runtime TLS sidecar for an isolated OmniRoute inference service.
// Allows only GET /healthz (unauthenticated) and bounded Bearer JSON POSTs to
// /v1/chat/completions and /v1/embeddings; denies UI, admin, and model-list paths.
const fs = require('node:fs')
const http = require('node:http')
const https = require('node:https')

const MAX_BODY_BYTES = 262_144
const ALLOWED_POST_PATHS = new Set(['/v1/chat/completions', '/v1/embeddings'])

function createInferenceRelay({
  cert,
  key,
  upstreamOrigin = process.env.OMNIROUTE_UPSTREAM || 'http://gateway:20128',
  timeoutMs = Number(process.env.OMNIROUTE_TIMEOUT_MS || 65_000),
}) {
  const upstream = new URL(upstreamOrigin)
  if (upstream.protocol !== 'http:' || upstream.username || upstream.password || upstream.pathname !== '/') {
    throw new Error('Invalid internal OmniRoute upstream origin.')
  }

  return https.createServer({ cert, key, minVersion: 'TLSv1.2' }, (request, response) => {
    if (request.method === 'GET' && request.url === '/healthz' && !request.headers.authorization) {
      const probe = http.get({
        hostname: upstream.hostname,
        port: upstream.port || 80,
        path: '/healthz',
        timeout: 3_000,
      }, res => {
        res.resume()
        response.writeHead(res.statusCode === 200 ? 200 : 502).end()
      })
      probe.on('timeout', () => probe.destroy())
      probe.on('error', () => response.writeHead(502).end())
      return
    }

    const auth = request.headers.authorization || ''
    const contentType = (request.headers['content-type'] || '').split(';')[0].trim().toLowerCase()
    if (
      request.method !== 'POST' ||
      !ALLOWED_POST_PATHS.has(request.url || '') ||
      !/^Bearer [!-~]+$/.test(auth) ||
      contentType !== 'application/json'
    ) {
      request.resume()
      response.writeHead(403).end()
      return
    }

    const declaredLength = request.headers['content-length']
    if (declaredLength !== undefined) {
      const parsed = Number(declaredLength)
      if (!Number.isInteger(parsed) || parsed <= 0 || parsed > MAX_BODY_BYTES) {
        request.resume()
        response.writeHead(413).end()
        return
      }
    }

    const chunks = []
    let total = 0
    let aborted = false
    request.on('data', chunk => {
      total += chunk.length
      if (total > MAX_BODY_BYTES) {
        aborted = true
        request.destroy()
        if (!response.headersSent) response.writeHead(413).end()
        return
      }
      chunks.push(chunk)
    })
    request.on('error', () => {
      aborted = true
      if (!response.headersSent) response.writeHead(400).end()
    })
    request.on('end', () => {
      if (aborted) return
      if (total === 0) {
        response.writeHead(400).end()
        return
      }
      const body = Buffer.concat(chunks, total)
      const forward = http.request({
        hostname: upstream.hostname,
        port: upstream.port || 80,
        method: 'POST',
        path: request.url,
        timeout: timeoutMs,
        headers: {
          authorization: auth,
          'content-type': 'application/json',
          'content-length': String(body.length),
          accept: 'application/json',
        },
      }, upstreamRes => {
        const status = upstreamRes.statusCode || 502
        if (status >= 300 && status < 400) {
          upstreamRes.resume()
          response.writeHead(502).end()
          return
        }
        const resChunks = []
        let resBytes = 0
        upstreamRes.on('data', part => {
          resBytes += part.length
          if (resBytes > MAX_BODY_BYTES * 2) {
            upstreamRes.destroy()
            if (!response.headersSent) response.writeHead(502).end()
            return
          }
          resChunks.push(part)
        })
        upstreamRes.on('end', () => {
          if (response.headersSent) return
          const payload = Buffer.concat(resChunks, resBytes)
          response.writeHead(status, {
            'content-type': 'application/json',
            'cache-control': 'no-store',
            'content-length': String(payload.length),
          })
          response.end(payload)
        })
        upstreamRes.on('error', () => {
          if (!response.headersSent) response.writeHead(502).end()
        })
      })
      forward.on('timeout', () => forward.destroy(new Error('upstream timeout')))
      forward.on('error', () => {
        if (!response.headersSent) response.writeHead(502).end()
      })
      forward.end(body)
    })
  })
}

if (require.main === module) {
  const certPath = process.env.OMNIROUTE_TLS_CERT || '/opt/check/gateway.crt'
  const keyPath = process.env.OMNIROUTE_TLS_KEY || '/opt/check/gateway.key'
  const port = Number(process.env.PORT || 20128)
  const host = process.env.HOST || '0.0.0.0'
  createInferenceRelay({
    cert: fs.readFileSync(certPath),
    key: fs.readFileSync(keyPath),
  }).listen(port, host)
}

module.exports = { createInferenceRelay }
