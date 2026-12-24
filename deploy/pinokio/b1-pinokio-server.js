'use strict'

const fs = require('fs')
const path = require('path')
const Server = require('/opt/pinokiod/server')
const { startPinokioAppProxy } = require('./b1-pinokio-app-proxy')

class DurableStore {
  constructor() {
    this.path = path.resolve(process.env.PINOKIO_CONFIG_ROOT || '/data/config', 'pinokio.json')
    fs.mkdirSync(path.dirname(this.path), { recursive: true })
    this.store = this.read()
    if (!this.store.home) this.store.home = process.env.PINOKIO_HOME || '/data/home'
    if (!this.store.version) this.store.version = '8.2.0'
  }

  read() {
    try {
      return JSON.parse(fs.readFileSync(this.path, 'utf8'))
    } catch (_error) {
      return {}
    }
  }

  get(key) {
    return this.read()[key] ?? null
  }

  set(key, value) {
    const current = this.read()
    current[key] = value
    this.store = current
    const temporary = `${this.path}.tmp`
    fs.writeFileSync(temporary, JSON.stringify(current, null, 2), { mode: 0o600 })
    fs.renameSync(temporary, this.path)
  }

  delete(key) {
    const current = this.read()
    delete current[key]
    this.store = current
    const temporary = `${this.path}.tmp`
    fs.writeFileSync(temporary, JSON.stringify(current, null, 2), { mode: 0o600 })
    fs.renameSync(temporary, this.path)
  }
}

const server = new Server({
  port: 42000,
  newsfeed: (gitRemote) => `https://pinokiocomputer.github.io/home/item?uri=${gitRemote}&display=feed`,
  profile: (gitRemote) => `https://pinokiocomputer.github.io/home/item?uri=${gitRemote}&display=profile`,
  site: 'https://pinokio.co',
  discover_dark: 'https://pinokio.co?embed=1&theme=dark',
  discover_light: 'https://pinokio.co?embed=1&theme=light',
  portal: 'https://pinokio.co',
  docs: 'https://pinokio.co/docs',
  install: 'https://pinokiocomputer.github.io/program.pinokio.computer/#/?id=install',
  agent: 'web',
  store: new DurableStore(),
})

const appProxy = startPinokioAppProxy()

server.start({ debug: true }).catch((error) => {
  console.error(JSON.stringify({ event: 'pinokiod_start_failed', error: error?.name || 'Error' }))
  appProxy.close()
  process.exit(1)
})
