# B1-managed Pinokio 8.2.0

This directory builds the headless backend corresponding to Pinokio 8.2.0. The
container is intentionally not a standalone LAN service. B1 owns its lifecycle
through the shared P40 scheduler, and the worker gateway exposes it only to the
B1 appliance.

The fixed-function supervisor is PID 1. It keeps `pinokiod` stopped until an
authenticated runtime hook supplies a short, bounded lease deadline. If B1
heartbeats cease, the supervisor terminates the complete Pinokio process group.

Pinokio application data lives in `/srv/b1-p40-worker/data/pinokio` on the
worker. The fixed supervisor retains only `KILL`, `SETUID`, and `SETGID`; the
application child runs as uid/gid 1000 under `no-new-privileges` and cannot
read the root-owned runtime credential or regain those capabilities. It has no Docker socket. Outbound HTTP(S) is
provided through the companion Squid proxy; private, loopback, link-local and
LAN destinations are rejected.

Web applications launched by Pinokio remain bound inside the Pinokio container.
The fixed internal app proxy on port 42001 accepts only a validated target port
from the authenticated worker Caddy route and forwards to container loopback.
B1 rewrites Pinokio's process URLs to
`https://p-<port>.pinokio.ai.b1.germering`, authenticates the administrator,
renews the same scheduler lease for HTTP and WebSocket traffic, and never
publishes the dynamic app port. B1 session cookies are stripped before traffic
reaches an app; app-owned cookies and authorization headers are preserved.

Pinned inputs:

- Pinokio release: `v8.2.0`
- Pinokio source tag: `0765ab1c24eee9bf7acf1618b94e1cfdc52886fc`
- `pinokiod@8.2.0` tarball SHA-256:
  `d865ad03f32220632ffe82464b0c9471709e51ac53798509c494541b6db08501`
- Node base image:
  `node@sha256:2cf067cfed83d5ea958367df9f966191a942351a2df77d6f0193e162b5febfc0`
- Squid image:
  `ubuntu/squid@sha256:8a3baed477e2c282ab8aa5edad442f69873246964f225c5c2ae8364b6610963c`
- B1 worker image:
  `b1-ai-hub/pinokio-worker:8.2.0-b1-p40-v0.1.2@sha256:824cf39e055c1d1604c896e5d35736d31603aecdb042289fef93113e2dcbab7f`
