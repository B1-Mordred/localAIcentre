# B1-managed Pinokio 8.2.0 on the shared P40 worker

This ExecPlan is a living document. Keep `Progress`, `Surprises & Discoveries`, `Decision Log`, and `Outcomes & Retrospective` current while implementation proceeds.

## Purpose / Big Picture

Install the headless backend shipped with Pinokio 8.2.0 as an isolated, administrator-only B1 AI Hub capability. A browser user should reach it through an authenticated B1 hostname, start a Pinokio session that owns the existing P40 scheduler lease, use Pinokio applications on the P40, and stop or abandon the session without leaving CUDA work behind. Pinokio must never publish its own host port, bypass the B1 scheduler, obtain the Docker socket, or run concurrently with Laguna, DeepSeek, Qwen, ComfyUI, or other P40 runtimes.

The observable result is an authenticated Pinokio launcher and UI through B1, plus a new `lan-pinokio-worker` runtime in the same `p40-gpu` scheduling domain. The runtime starts suspended and is loaded/unloaded using the established worker hooks.

## Progress

- [x] 2026-09-12: Recorded repository branch, dirty state, live/source equivalence for core files, worker hardware, GPU state, Compose services, networks, and gateway routes.
- [x] 2026-09-12: Inspected official Pinokio v8.2.0 metadata and the exact `pinokiod@8.2.0` package.
- [x] 2026-09-12: Chose the existing B1 scheduler/lifecycle-hook architecture instead of a standalone service.
- [x] 2026-09-12: Built and unit-tested the pinned worker image and fixed-function lifecycle supervisor.
- [x] 2026-09-12: Validated authenticated lifecycle, non-root child execution, runtime-secret isolation, 125 W P40 visibility, clean unload, lease-expiry suspension, and public-only egress.
- [x] 2026-09-12: Added the runtime to worker Compose/Caddy and the B1 runtime registry, policy, and HTTP/WebSocket proxy path.
- [x] 2026-09-12: Added the administrator launcher/session controls and persistent LAN DNS record `pinokio.ai.b1.germering -> <gateway-ip>`.
- [x] 2026-09-12: Deployed additively without stopping or changing the existing P40 model/media service definitions.
- [x] 2026-09-12: Verified scheduling exclusion, GPU access, rendered UI, WebSocket operation, heartbeat renewal, idle cleanup, explicit stop, restart recovery, egress isolation, and rollback inputs.
- [x] 2026-09-12: Added and live-validated authenticated wildcard HTTPS proxying for dynamic Pinokio app ports, including browser cookies, app credentials, URL discovery, WebSockets, and silent long-request lease renewal.
- [x] 2026-09-12: Documented the image digest, configuration, access procedure, limitations, validation evidence, and rollback.

## Surprises & Discoveries

- The official desktop release uses Electron, while its actual headless server is the separately published `pinokiod@8.2.0` package. Running the desktop `.deb` on a server would add a GUI session without improving B1 integration.
- Pinokiod listens on all interfaces and intentionally exposes shell/editor/install primitives. It is therefore an administrator-grade remote execution surface, not a generally safe end-user web app.
- The upstream package Dockerfile clones mutable branches and runs as root. It is unsuitable for a pinned B1 production deployment without a custom image.
- The installed P40 worker Compose file contains Laguna, DeepSeek, and media services absent from the smaller source-package Compose template. The installed file must be patched additively; replacing it from the source template would remove working services.
- Docker image storage is on the comparatively small root filesystem, while persistent Pinokio application data can safely live below `/srv/b1-p40-worker`.
- Squid's image does not contain `squidclient`, and `/dev/stdout` cannot be reopened after its privilege drop under the reduced capability set. A TCP health probe plus uid-13-owned bounded tmpfs logs is the working configuration.
- The P40 host already had the persistent NetworkManager route domain `~b1.germering`, but systemd-resolved had not applied it to the live link and was accepting a negative answer from another default DNS path. Reapplying that existing route domain made the new name resolve through the LAN Technitium server; B1 itself resolved it correctly immediately.
- Pinokiod handles `SIGTERM` by deliberately killing its own process after closing its shells. The supervisor therefore records exit code `-9`; this is not a stuck forced-recovery path. Both lease expiry and explicit stop left zero MiB allocated on the P40.
- Pinokiod reports launched app UIs as container-local URLs such as `http://127.0.0.1:7860`; proxying only its manager would leave those applications inaccessible to a LAN browser. Its process inventory is reliable enough to identify the actual port, so B1 can rewrite the advertised URL without modifying Pinokio's embedded template.
- An HTTP lease task started after `httpx` received upstream response headers was too late for applications with long silent startup work. Starting the task before awaiting headers kept the lease alive in a measured 25-second silent-response test.

## Decision Log

- Decision: deploy `pinokiod@8.2.0`, not the Electron desktop package. Rationale: it is the release's browser-accessible backend and can be controlled by B1 without a graphical session.
- Decision: introduce `lan-pinokio-worker` in the existing `p40-gpu` runtime group. Rationale: this preserves mutual exclusion with every current P40 runtime.
- Decision: keep a supervisor alive but start Pinokiod itself suspended. Rationale: lifecycle hooks remain reachable while executable work and CUDA access exist only under a lease.
- Decision: proxy browser HTTP and WebSocket traffic through the authenticated B1 control plane. Rationale: no worker UI port is exposed, browser traffic renews the owning lease, and B1 remains the policy boundary.
- Decision: require an administrator role. Rationale: Pinokio can execute arbitrary downloaded application code by design.
- Decision: place Pinokio on an internal Docker network and give it outbound web access only through a proxy that rejects loopback, link-local, and private destinations. Rationale: installed apps need downloads, but arbitrary scripts must not be able to scan or call the LAN.
- Decision: expose launched apps through one fixed internal loopback proxy and B1 wildcard HTTPS hosts rather than publishing a port range. Rationale: root-relative app assets and WebSockets keep working, while B1 authentication, scheduler ownership, and network isolation remain mandatory.

## Outcomes & Retrospective

Pinokio 8.2.0 is live at `https://pinokio.ai.b1.germering` behind the normal B1 gateway. An unauthenticated root request redirects to the B1 launcher, the session API returns `401`, and an administrator bearer or browser session can start the runtime. The first measured start completed in 2.217 seconds; a subsequent restart completed in 1.794 seconds. The Pinokio UI returned `200`, its root WebSocket completed an authenticated end-to-end handshake, and a real Chromium render showed the expected administrator login UI with no console errors.

The active process ran as uid/gid 1000 in a privileged=false, read-only-root container with only `KILL`, `SETUID`, and `SETGID` added to the supervisor, no Docker socket, and no host port bindings. Public GitHub HTTPS through Squid returned `200`; a private `<b1-ip>` target returned `403`. A competing scheduler acquisition returned `409` with the Pinokio owner, while a heartbeat moved the lease deadline forward. After heartbeats stopped, the 120-second lease suspended the child and returned the P40 to 0 MiB used. A second explicit stop completed in 0.218 seconds, and a different scheduler owner acquired the GPU immediately afterward.

A real loopback application on port 47861 was then discovered by Pinokio and rewritten to `https://p-47861.pinokio.ai.b1.germering`. HTTP paths and queries, WebSockets, browser-cookie authentication, application-owned cookies, and application-owned authorization all passed end to end. B1 session cookies and runtime credentials did not reach the application; unauthenticated access returned `401`, and the reserved supervisor port returned `404`. During a 25-second delay before response headers, the lease deadline advanced on the same stable scheduler epoch. The acceptance process and temporary session were removed, the worker returned to suspended state, and the scheduler lease was released.

The P40 remained at its enforced 125 W power limit and 29 C during final cleanup, with 22,906 MiB free. All six pre-existing Laguna, DeepSeek, LocalAI, and media Compose service definitions compared equal to their rollback snapshot after normalizing only project-relative build paths. `laguna-s-quality`, `deepseek-quality`, and `deepseek-main` remained present in the B1 model catalog, LocalAI remained ready, and every existing worker container remained healthy.

Validation comprised 23 worker supervisor/NVML tests, eleven focused Pinokio control-plane tests, the Node app-proxy assertions, 24 focused tests on the live B1 checkout, and the existing full unit suite. The full suite reached 1,700 tests; its only initial failures were regenerated OpenAPI/client artifacts, after which all 13 schema/client checks passed. The final source also passed the focused settings tests and both generated OpenAPI/client consistency checks locally and on B1. Rollback snapshots are `/srv/b1-p40-worker/backups/pinokio-preinstall-20260912T132126Z` on the worker and `/srv/b1-ai-hub/backups/pinokio-preinstall-20260912T132126Z` on B1.

## Context and Orientation

The B1 source tree is `/opt/b1-ai-hub-source`. The live B1 checkout is `$B1_CHECKOUT` on `ai.b1.germering`. The P40 worker is this host and its installed project is `/opt/b1-p40-worker`; persistent data belongs under `/srv/b1-p40-worker`.

`services/control-plane/app/executor.py` defines scheduler runtimes and the GPU job runner. `services/control-plane/app/main.py` maps runtime control URLs and contains the existing compatibility HTTP/WebSocket proxy. `services/control-plane/app/settings.py` defines environment-backed settings. `deploy/caddy/Caddyfile` declares B1-facing hostnames. The installed worker's `compose.yaml` and `Caddyfile` provide the sole LAN listener on port 9443 and internal routes to managers/backends.

Pinokio is not itself a model. It is a launcher for applications that may use CUDA. Consequently the whole Pinokio application session, not merely an inference request, must own the P40 lease.

## Plan of Work

First add a custom image containing the exact NPM package with a checked digest, an unprivileged runtime user, a read-only root filesystem, and a fixed-function supervisor. The supervisor accepts only authenticated load/warm/unload/cancel/recover operations, starts Pinokiod as its child on loopback, tracks a B1-provided lease deadline, and terminates the process tree when heartbeats stop.

Next register `lan-pinokio-worker` in the control plane and add settings for the worker URL, TLS CA, UI hostname, and session TTL. Add administrator-only start, status, heartbeat, stop, HTTP proxy, and WebSocket proxy behavior. An active browser connection renews the lease; a closed or failed browser cannot retain the GPU indefinitely.

Then add the worker service and internal routes. Pinokio receives the GPU but no published port, no Docker socket, and only a dedicated writable data volume. The root supervisor retains only the three capabilities required to drop uid/gid and stop the unprivileged child; Pinokiod itself cannot regain them under `no-new-privileges`. Its internal-only network reaches a constrained outbound HTTP proxy, not the host/LAN directly.

Finally deploy in a suspended state, add the LAN DNS/gateway hostname, run API and browser tests, demonstrate mutual exclusion and cleanup, restart the relevant containers, and prove rollback without modifying model artifacts or Laguna configuration.

## Concrete Steps

Work in `/opt/b1-ai-hub-source`. Run focused unit tests for new supervisor, settings, authentication, proxy, and scheduler behavior. Build the Pinokio image locally and record its digest. Patch the installed worker additively after saving a versioned backup, then run `docker compose config` before creating the new services.

Synchronize only reviewed changed files to `$B1_CHECKOUT`, rebuild the control-plane image through its existing Compose workflow, and recreate only the control-plane/gateway containers that require changes. Do not stop unrelated services. Add the B1 hostname through the existing LAN DNS mechanism and verify its LAN address.

## Validation and Acceptance

Unauthenticated requests must not reach Pinokiod. Non-administrator users must be rejected. An administrator start must acquire `p40-gpu`, unload any currently loaded runtime through its hook, load Pinokio, and expose the UI. While Pinokio owns the lease, another P40 runtime request must be rejected or queued by the normal scheduler. HTTP and WebSocket activity must renew the same owner; closing the browser and waiting beyond the deadline must stop the child and free GPU memory.

Inside the active child, `nvidia-smi` must see the Tesla P40 and its unchanged 125 W limit. On the host there must be no new published port, no Docker socket mount, and no privileged Pinokio container. The fixed supervisor retains only `KILL`, `SETUID`, and `SETGID`; the Pinokio child drops to uid/gid 1000 under `no-new-privileges` and cannot regain them. Attempts to reach RFC1918/loopback targets from installed code must fail, while approved public package downloads succeed. Persistent files must remain under `/srv/b1-p40-worker/data/pinokio` after restart.

After Pinokio stops, a representative existing B1 model must acquire the P40 and answer normally. Laguna files, images, aliases, runtime command, and configuration must remain byte-for-byte unchanged. Restart the new manager and the B1 control plane once; neither restart may leave Pinokio active without a current lease.

## Idempotence and Recovery

Image builds and configuration generation are repeatable from pinned inputs. The worker compose edit is additive and backed up before activation. Load and warm are idempotent for the same owner/deadline; unload, cancel, and recover tolerate an already-stopped child. If deployment fails, stop/remove only the Pinokio and egress-proxy containers, restore the saved worker Compose/Caddy files, restore the B1 environment/gateway files, recreate affected containers, and verify the previous model runtime.

## Artifacts and Notes

Official release: `https://github.com/pinokiocomputer/pinokio/releases/tag/v8.2.0`.

Pinned source tag commit: `0765ab1c24eee9bf7acf1618b94e1cfdc52886fc`.

Pinned backend: `pinokiod@8.2.0`; package SHA-256 `d865ad03f32220632ffe82464b0c9471709e51ac53798509c494541b6db08501`.

Pinned worker image: `b1-ai-hub/pinokio-worker:8.2.0-b1-p40-v0.1.2@sha256:824cf39e055c1d1604c896e5d35736d31603aecdb042289fef93113e2dcbab7f`.

The desktop Debian asset SHA-256 is `1f358dc0471b60e780db9fef29cb309a65b47e2a3c54a4fc93ed2a3638041ec8`; it is recorded for provenance but intentionally not installed.

## Interfaces and Dependencies

The worker supervisor provides the existing fixed lifecycle interface below `/b1/runtime/{load,warm,unload,cancel,recover}` plus a health endpoint. Payloads include the runtime credential and an absolute lease deadline. Pinokiod and the fixed app proxy remain reachable only on the worker's internal Pinokio network; the app proxy accepts validated non-reserved ports and targets only its own container loopback.

The B1 control plane provides administrator session endpoints under `/b1/pinokio/session/*`, a launcher, and a transparent authenticated compatibility proxy for the Pinokio hostname. It uses the existing scheduler database, `GpuJobRunner`, runtime credentials, browser sessions, CSRF policy, and worker TLS CA rather than creating a parallel authority.
