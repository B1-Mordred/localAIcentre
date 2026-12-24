'use strict'

const http = require('http')

const RESERVED_PORTS = new Set([3128, 8090, 42000, 42001])

function parseAppPort(value) {
  const candidate = Array.isArray(value) ? value[0] : value
  if (typeof candidate !== 'string' || !/^[0-9]{4,5}$/.test(candidate)) return null
  const port = Number(candidate)
  if (!Number.isSafeInteger(port) || port < 1024 || port > 65535 || RESERVED_PORTS.has(port)) return null
  return port
}

function parsePublicHost(value) {
  const candidate = Array.isArray(value) ? value[0] : value
  if (typeof candidate !== 'string') return null
  const host = candidate.trim().toLowerCase()
  return /^[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?(?::[0-9]{1,5})?$/.test(host) ? host : null
}

function sanitizeRequest(req) {
  const port = parseAppPort(req.headers['x-b1-pinokio-app-port'])
  const publicHost = parsePublicHost(req.headers['x-b1-public-host'])
  const appAuthorization = req.headers['x-b1-pinokio-upstream-authorization']
  delete req.headers.authorization
  delete req.headers['x-b1-pinokio-app-port']
  delete req.headers['x-b1-public-host']
  delete req.headers['x-b1-pinokio-upstream-authorization']
  delete req.headers['x-b1-compatibility']
  delete req.headers['x-b1-csrf']
  delete req.headers['x-forwarded-for']
  delete req.headers['x-forwarded-host']
  delete req.headers['x-forwarded-proto']
  if (typeof appAuthorization === 'string' && appAuthorization.length <= 8192) {
    req.headers.authorization = appAuthorization
  }
  return { port, publicHost }
}

function rewriteLocation(proxyResponse, publicHost, port) {
  const location = proxyResponse.headers.location
  if (!location || !publicHost) return
  try {
    const parsed = new URL(location)
    const internalHosts = new Set(['127.0.0.1', 'localhost', '0.0.0.0', '::1'])
    if (internalHosts.has(parsed.hostname.toLowerCase()) && Number(parsed.port || port) === port) {
      proxyResponse.headers.location = `https://${publicHost}${parsed.pathname}${parsed.search}${parsed.hash}`
    }
  } catch (_error) {
    // Relative redirects are already correct for the public app hostname.
  }
}

function startPinokioAppProxy(options = {}) {
  const listenPort = options.listenPort || 42001
  const listenHost = options.listenHost || '0.0.0.0'
  const httpProxy = options.httpProxy || require('/opt/pinokiod/node_modules/http-proxy')
  const proxy = httpProxy.createProxyServer({
    changeOrigin: true,
    cookieDomainRewrite: '',
    xfwd: false,
    ws: true,
  })

  proxy.on('proxyReq', (proxyRequest) => {
    proxyRequest.removeHeader('x-b1-pinokio-app-port')
    proxyRequest.removeHeader('x-b1-public-host')
    proxyRequest.removeHeader('x-b1-pinokio-upstream-authorization')
    proxyRequest.removeHeader('x-b1-compatibility')
    proxyRequest.removeHeader('x-b1-csrf')
    proxyRequest.removeHeader('x-forwarded-for')
    proxyRequest.removeHeader('x-forwarded-host')
    proxyRequest.removeHeader('x-forwarded-proto')
  })
  proxy.on('proxyReqWs', (proxyRequest) => {
    proxyRequest.removeHeader('x-b1-pinokio-app-port')
    proxyRequest.removeHeader('x-b1-public-host')
    proxyRequest.removeHeader('x-b1-pinokio-upstream-authorization')
    proxyRequest.removeHeader('x-b1-compatibility')
    proxyRequest.removeHeader('x-b1-csrf')
    proxyRequest.removeHeader('x-forwarded-for')
    proxyRequest.removeHeader('x-forwarded-host')
    proxyRequest.removeHeader('x-forwarded-proto')
  })
  proxy.on('proxyRes', (proxyResponse, req) => rewriteLocation(proxyResponse, req.b1PublicHost, req.b1AppPort))
  proxy.on('error', (error, req, res) => {
    console.error(JSON.stringify({ event: 'pinokio_app_proxy_failed', error: error?.code || error?.name || 'Error' }))
    if (res && typeof res.writeHead === 'function' && !res.headersSent) {
      res.writeHead(502, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' })
    }
    if (res && typeof res.end === 'function' && !res.writableEnded) res.end('Pinokio app unavailable\n')
  })

  const server = http.createServer((req, res) => {
    const { port, publicHost } = sanitizeRequest(req)
    if (!port) {
      res.writeHead(400, { 'Content-Type': 'text/plain; charset=utf-8', 'Cache-Control': 'no-store' })
      res.end('Invalid Pinokio app port\n')
      return
    }
    req.b1AppPort = port
    req.b1PublicHost = publicHost
    proxy.web(req, res, { target: `http://127.0.0.1:${port}` })
  })

  server.on('upgrade', (req, socket, head) => {
    const { port, publicHost } = sanitizeRequest(req)
    if (!port) {
      socket.write('HTTP/1.1 400 Bad Request\r\nConnection: close\r\n\r\n')
      socket.destroy()
      return
    }
    req.b1AppPort = port
    req.b1PublicHost = publicHost
    proxy.ws(req, socket, head, { target: `http://127.0.0.1:${port}` })
  })

  server.listen(listenPort, listenHost, () => {
    console.log(JSON.stringify({ event: 'pinokio_app_proxy_listening', host: listenHost, port: listenPort }))
  })
  return server
}

module.exports = { RESERVED_PORTS, parseAppPort, parsePublicHost, rewriteLocation, sanitizeRequest, startPinokioAppProxy }
