'use strict'

const assert = require('assert')
const { parseAppPort, parsePublicHost, rewriteLocation, sanitizeRequest } = require('./b1-pinokio-app-proxy')

assert.strictEqual(parseAppPort('7860'), 7860)
assert.strictEqual(parseAppPort('50000'), 50000)
assert.strictEqual(parseAppPort('8090'), null)
assert.strictEqual(parseAppPort('42000'), null)
assert.strictEqual(parseAppPort('22'), null)
assert.strictEqual(parseAppPort('7860x'), null)
assert.strictEqual(parsePublicHost('p-7860.pinokio.example.test'), 'p-7860.pinokio.example.test')
assert.strictEqual(parsePublicHost('bad host'), null)

const response = { headers: { location: 'http://127.0.0.1:7860/path?q=1' } }
rewriteLocation(response, 'p-7860.pinokio.example.test', 7860)
assert.strictEqual(response.headers.location, 'https://p-7860.pinokio.example.test/path?q=1')

const unrelated = { headers: { location: 'https://example.com/path' } }
rewriteLocation(unrelated, 'p-7860.pinokio.example.test', 7860)
assert.strictEqual(unrelated.headers.location, 'https://example.com/path')

const request = {
  headers: {
    authorization: 'Bearer b1-runtime-secret',
    'x-b1-pinokio-app-port': '7860',
    'x-b1-pinokio-upstream-authorization': 'Bearer app-secret',
    'x-b1-public-host': 'p-7860.pinokio.example.test',
    'x-forwarded-for': '192.0.2.5',
  },
}
assert.deepStrictEqual(sanitizeRequest(request), { port: 7860, publicHost: 'p-7860.pinokio.example.test' })
assert.strictEqual(request.headers.authorization, 'Bearer app-secret')
assert.strictEqual(request.headers['x-b1-pinokio-app-port'], undefined)
assert.strictEqual(request.headers['x-b1-pinokio-upstream-authorization'], undefined)
assert.strictEqual(request.headers['x-forwarded-for'], undefined)
