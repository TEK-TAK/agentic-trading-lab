const assert = require('node:assert/strict')
const { execFileSync } = require('node:child_process')
const { once } = require('node:events')
const { mkdtempSync, readFileSync, rmSync } = require('node:fs')
const http = require('node:http')
const https = require('node:https')
const { join } = require('node:path')
const { test } = require('node:test')

const { createInferenceRelay } = require('../scripts/omniroute-inference-tls.cjs')

function tlsRequest(port, cert, method, path, { headers = {}, body } = {}) {
  return new Promise((resolve, reject) => {
    const req = https.request({
      hostname: '127.0.0.1',
      port,
      method,
      path,
      ca: cert,
      servername: 'omniroute-runtime',
      headers,
    }, res => {
      const parts = []
      res.on('data', chunk => parts.push(chunk))
      res.on('end', () => resolve({
        status: res.statusCode,
        body: Buffer.concat(parts).toString('utf8'),
      }))
    })
    req.on('error', reject)
    if (body !== undefined) req.write(body)
    req.end()
  })
}

test('runtime inference TLS relay allows healthz, chat, and embeddings while denying UI/admin paths', async t => {
  const dir = mkdtempSync('/tmp/omniroute-tls-')
  t.after(() => rmSync(dir, { recursive: true, force: true }))
  const keyPath = join(dir, 'gateway.key')
  const certPath = join(dir, 'gateway.crt')
  execFileSync('openssl', [
    'req', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
    '-subj', '/CN=omniroute-runtime',
    '-addext', 'subjectAltName=DNS:omniroute-runtime,IP:127.0.0.1',
    '-keyout', keyPath, '-out', certPath,
  ], { stdio: 'ignore' })
  const cert = readFileSync(certPath)
  const key = readFileSync(keyPath)

  const seen = []
  const upstream = http.createServer((req, res) => {
    const chunks = []
    req.on('data', c => chunks.push(c))
    req.on('end', () => {
      seen.push({
        method: req.method,
        url: req.url,
        auth: Boolean(req.headers.authorization),
        cookie: req.headers.cookie || null,
        body: Buffer.concat(chunks).toString('utf8'),
      })
      if (req.url === '/healthz') {
        res.writeHead(200).end('ok')
        return
      }
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ model: 'Default', ok: true }))
    })
  })
  upstream.listen(0, '127.0.0.1')
  await once(upstream, 'listening')
  t.after(() => upstream.close())

  const relay = createInferenceRelay({
    cert,
    key,
    upstreamOrigin: `http://127.0.0.1:${upstream.address().port}`,
    timeoutMs: 5_000,
  })
  relay.listen(0, '127.0.0.1')
  await once(relay, 'listening')
  t.after(() => relay.close())
  const port = relay.address().port

  assert.equal((await tlsRequest(port, cert, 'GET', '/healthz')).status, 200)
  assert.equal((await tlsRequest(port, cert, 'GET', '/healthz', {
    headers: { authorization: 'Bearer test-key' },
  })).status, 403)

  for (const forbidden of ['/', '/login', '/api/providers', '/v1/models']) {
    assert.equal((await tlsRequest(port, cert, 'GET', forbidden)).status, 403)
  }
  assert.equal((await tlsRequest(port, cert, 'POST', '/v1/chat/completions', {
    headers: { 'content-type': 'application/json' },
    body: '{"model":"vio/Default"}',
  })).status, 403)

  const chatPayload = JSON.stringify({ model: 'vio/Default', messages: [{ role: 'user', content: '{}' }] })
  const chat = await tlsRequest(port, cert, 'POST', '/v1/chat/completions', {
    headers: {
      authorization: 'Bearer test-key',
      'content-type': 'application/json; charset=utf-8',
      cookie: 'session=should-not-forward',
      'content-length': String(Buffer.byteLength(chatPayload)),
    },
    body: chatPayload,
  })
  assert.equal(chat.status, 200)
  assert.deepEqual(JSON.parse(chat.body), { model: 'Default', ok: true })

  const embedPayload = JSON.stringify({ model: 'vio/amazon.titan-embed-text-v2:0', input: ['check'] })
  const embed = await tlsRequest(port, cert, 'POST', '/v1/embeddings', {
    headers: {
      authorization: 'Bearer test-key',
      'content-type': 'application/json',
      'content-length': String(Buffer.byteLength(embedPayload)),
    },
    body: embedPayload,
  })
  assert.equal(embed.status, 200)

  assert.deepEqual(seen.map(s => [s.method, s.url, s.auth, s.cookie]), [
    ['GET', '/healthz', false, null],
    ['POST', '/v1/chat/completions', true, null],
    ['POST', '/v1/embeddings', true, null],
  ])
})
