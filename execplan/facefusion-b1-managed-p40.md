# Make FaceFusion a B1-managed P40 application

This ExecPlan is a living document. The sections `Progress`,
`Surprises & Discoveries`, `Decision Log`, and `Outcomes & Retrospective`
must be kept current while work proceeds.


## Purpose / Big Picture

An authenticated LAN operator will be able to open FaceFusion from
`https://command.b1.germering`, start a FaceFusion session, process media on the
Tesla P40, and release the GPU again. FaceFusion will use an immutable build of
the official `facefusion/facefusion-docker` source and B1-managed model/cache
storage. It will not publish its own LAN port, run beside another P40 owner, or
bypass B1's `p40-gpu` scheduler.


## Progress

- [x] (2026-09-12 15:49Z) Confirmed the official repository, current HEAD, CUDA Compose entry point, LAN DNS, free storage, P40 state, and existing Pinokio/media runtime patterns.
- [x] (2026-09-12 15:49Z) Confirmed that `command.b1.germering` resolves to the LAN address `<portal-ip>`.
- [x] (2026-09-12 16:28Z) Pinned `facefusion-docker` commit `502497c…`, FaceFusion 3.8.3 commit `435521d…`, and official CUDA image manifest `sha256:32e79b…`; inspected the fixed CLI, Gradio launch, asset resolution, and OpenRAIL-S license.
- [x] (2026-09-12 16:37Z) Added a digest-pinned FaceFusion image layer and fixed-function supervisor; its child is UID/GID 1000, loopback-only, secret-stripped, and bound to a lease deadline.
- [x] (2026-09-12 16:43Z) Added `lan-facefusion-worker` to the worker Compose source, a distinct internal network, authenticated worker Caddy paths, bounded logs, read-only root/model mounts, and no published port.
- [x] (2026-09-12 16:58Z) Added source-level B1 settings, runtime registration, session lease, strict same-origin CSRF alternative, authenticated launcher, HTTP/WebSocket proxy, and focused tests.
- [x] (2026-09-12 16:36Z) Added the LAN DNS record and Command Centre tile/redirect for `facefusion.ai.b1.germering`, still protected by the existing portal and B1 authentication layers.
- [x] (2026-09-12 16:48Z) Downloaded the standard workflow assets through staging, excluded the optional celebrity Deep Swapper set, attested 76 files/8,335,149,080 bytes, published the versioned tree read-only, and registered the manifest plus `facefusion` alias in B1.
- [x] (2026-09-12 17:28Z) Deployed the digest-pinned runtime and completed unit, schema, Compose, security, scheduler-conflict, restart, idle-expiry, authenticated browser, CUDA, output-link, and explicit-unload acceptance checks.
- [x] (2026-09-12 17:35Z) Recorded the exact commits, image digest, asset inventory, measured resource use, rollback snapshots, operational behavior, and final URL in this plan and the deployment documentation.
- [x] (2026-09-12 17:58Z) Preserved the live failure evidence: 15 read-only cache errors, one queued job stuck at `started`, a renewed lease with 0 MiB VRAM, and uploaded filenames present in proxy logs.
- [x] (2026-09-12 18:10Z) Patched the pinned runtime so only the qualified CUDA provider is selectable, `/facefusion/.caches` is bounded and writable, interrupted or exceptional jobs become failed, and FaceFusion file URLs are redacted from new B1 and worker gateway logs.
- [x] (2026-09-12 18:12Z) Built, tested, digest-pinned, and surgically deployed runtime image `v0.1.2` plus the B1 logging repair without recreating or changing another P40 runtime.
- [x] (2026-09-12 18:30Z) Re-ran authenticated browser preview, image and video CUDA workflows, cancellation, restart-without-lease, explicit release, path-redaction, port, privilege, read-only, and 125 W acceptance checks.
- [x] (2026-09-12 18:55Z) Removed the pinned runtime's file/content analysis and three-model NSFW filter, deployed digest-pinned image `v0.1.3`, and verified a preview plus complete CUDA video flow with no analysis pass or NSFW model load.


## Surprises & Discoveries

- Observation: Upstream's documented CUDA Compose publishes port 7870 directly.
  Evidence: The official README says to run `docker-compose.cuda.yml` and browse `http://localhost:7870`; this cannot be deployed unchanged under B1.
- Observation: The P40 host root filesystem has only about 12 GiB free, while `/srv` has about 785 GiB free.
  Evidence: `df -h / /srv/b1-p40-worker` on 2026-09-12; all source, build cache, model assets, input, and output must therefore remain under `/srv` or be bounded carefully.
- Observation: The P40 currently reports 0 MiB allocated and a 125 W power limit, but the active Pinokio browser session still owns the scheduler lease.
  Evidence: `nvidia-smi` and the B1 scheduler row on 2026-09-12.
- Observation: FaceFusion's ONNX assets are not interchangeable with Laguna or DeepSeek GGUF files.
  Evidence: FaceFusion is a media inference pipeline; "use B1 models" must mean B1-governed artifact storage, attestation, and lifecycle rather than passing LLM weights to FaceFusion.
- Observation: FaceFusion 3.8.3 launches Gradio without a configurable root path in its UI module.
  Evidence: The pinned `facefusion/uis/core.py` calls `ui.launch` directly. A dedicated authenticated B1 hostname avoids brittle HTML/path rewriting while the worker remains private.
- Observation: Pinokio's native update request can omit `Origin` even though Chromium supplies `Sec-Fetch-Site: same-origin` and an exact HTTPS `Referer`.
  Evidence: The live update action was rejected by B1's CSRF middleware. The narrowly scoped compatibility fallback now requires the Caddy-only compatibility stamp, a valid B1 browser session, the exact configured host, same-origin fetch metadata, and the exact HTTPS referer origin; explicit mismatched origins still fail.
- Observation: `force-download --download-scope lite` is not a minimal standard-UI asset set in FaceFusion 3.8.3; it also began retrieving roughly 16 GiB of celebrity-specific Deep Swapper DFM files.
  Evidence: The transfer was stopped before publication. About 1.9 GiB of partial DFM data was moved to `/srv/b1-p40-worker/quarantine/facefusion-deep-swapper-20260912T164500Z/iperov`; it is not mounted or catalogued. The published standard view contains 76 attested files totalling 8,335,149,080 bytes.
- Observation: Replacing a bind-mounted Caddyfile atomically does not update the inode already mounted in a running container.
  Evidence: The first B1 load received a false 125 W validation failure because `/facefusion/b1/runtime/metrics` fell through to LocalAI. Recreating only the worker gateway loaded the new route and returned the FaceFusion supervisor's 125 W metrics.
- Observation: Container loopback is not shared between FaceFusion and the gateway.
  Evidence: Binding Gradio to `127.0.0.1` produced a gateway 502. Binding it to `0.0.0.0:7860` on the dedicated internal Docker network fixed the route without publishing any host port.
- Observation: Gradio derives output URLs from forwarded host metadata.
  Evidence: Preserving the B1 public host in the worker gateway changed generated file URLs from the private worker hostname to `https://facefusion.ai.b1.germering/gradio_api/file=...`; the links were then reachable through the authenticated proxy.
- Observation: FaceFusion's provider checkbox converts an empty selection into every locally available provider. The image contains TensorRT, CUDA, and CPU providers, while only CUDA was qualified.
  Evidence: `uis/components/execution.py` used `execution_providers or get_available_execution_providers()`. The live failure entered the TensorRT-only cache branch even though the fixed startup command selected CUDA.
- Observation: FaceFusion 3.8.3 resolves its provider cache as the relative path `.caches/<onnxruntime-version>` under `/facefusion`.
  Evidence: Fifteen preview or face-selection calls failed with `OSError: [Errno 30] Read-only file system: '.caches'`; the current queued job remained `started` and never allocated VRAM.
- Observation: Gradio places the original upload basename in its file-serving URL, and both Caddy runtime errors and Uvicorn access logs record that path.
  Evidence: The same private basename appeared in the B1 gateway, worker gateway, and control-plane logs. Authentication headers and cookies were already redacted, but URL paths were not.
- Observation: Caddy's nested `request>uri` filter and Uvicorn's logging filter must both be present because successful access requests and reverse-proxy errors are emitted by different layers.
  Evidence: A post-deployment marker probe produced only `/gradio_api/file%3DREDACTED` in the B1 Control Plane logs and zero occurrences of the marker in new B1 or worker logs.
- Observation: FaceFusion 3.8.3's apparent file-analysis stage and its NSFW filter are the same `content_analyser` subsystem rather than independent controls.
  Evidence: Image, video, preview, and streaming paths all call that module; it publishes and votes across `nsfw_1`, `nsfw_2`, and `nsfw_3`, while no separate file-analyser module exists in the pinned tree.


## Decision Log

- Decision: Do not launch upstream `docker-compose.cuda.yml` directly.
  Rationale: It publishes a port and gives CUDA access without the B1 scheduler.
  Date/Author: 2026-09-12 / Codex
- Decision: Implement FaceFusion as a distinct managed runtime rather than modifying Laguna, DeepSeek, ComfyUI, or Pinokio.
  Rationale: FaceFusion has a long-lived interactive UI and its own model assets; a distinct lifecycle boundary makes GPU ownership, idle expiry, and rollback inspectable.
  Date/Author: 2026-09-12 / Codex
- Decision: Keep the LAN Command Centre as the discovery/entry surface and terminate application access through an authenticated B1 proxy.
  Rationale: This satisfies the requested user path while preserving B1 as the authority for P40 ownership. The final path or dedicated authenticated hostname will be selected after deterministic proxy compatibility testing of the Gradio UI.
  Date/Author: 2026-09-12 / Codex
- Decision: Preserve the 125 W P40 power limit and every existing runtime definition.
  Rationale: FaceFusion is additive and must not destabilize qualified LLM/media profiles.
  Date/Author: 2026-09-12 / Codex
- Decision: Use `facefusion.ai.b1.germering` for the native UI and expose it from Command Centre as a launcher tile.
  Rationale: Gradio uses root-relative API and asset URLs. The dedicated hostname keeps those URLs intact while the B1 control plane authenticates every browser request and renews one scheduler lease.
  Date/Author: 2026-09-12 / Codex
- Decision: Publish the standard FaceFusion UI/model set and exclude the optional Deep Swapper celebrity DFM collection.
  Rationale: The standard set supports the requested workflow and has a bounded, fully attested 8.3 GB footprint; the much larger named-person DFM collection is neither required nor appropriate to fetch implicitly.
  Date/Author: 2026-09-12 / Codex
- Decision: Let Gradio listen on the isolated `facefusion` Docker network, while publishing no container port.
  Rationale: The gateway is a different container and cannot reach FaceFusion loopback. Network isolation, B1 authentication, and the absence of Docker port bindings preserve the intended boundary.
  Date/Author: 2026-09-12 / Codex
- Decision: Preserve `X-B1-Public-Host` as Gradio's forwarded host.
  Rationale: Preview and output links must return through B1 rather than disclose or target the private P40 worker hostname.
  Date/Author: 2026-09-12 / Codex
- Decision: Restrict the interactive provider component to CUDA and normalize an empty or crafted selection back to CUDA.
  Rationale: CUDA is the only provider qualified for the P40 runtime. Enabling TensorRT implicitly is unsafe and was the trigger for the cache failure.
  Date/Author: 2026-09-12 / Codex
- Decision: Add a 1 GiB UID-1000 tmpfs at `/facefusion/.caches` while retaining the read-only root filesystem.
  Rationale: The pinned application hardcodes this relative cache location. A bounded ephemeral mount satisfies it without weakening model or container immutability.
  Date/Author: 2026-09-12 / Codex
- Decision: Patch the pinned job runner to mark exceptional steps and jobs failed and reconcile interrupted `started` steps on startup.
  Rationale: A processing exception must be terminal and recoverable rather than leave a permanently `started` job.
  Date/Author: 2026-09-12 / Codex
- Decision: Replace `content_analyser` with a no-op compatibility module instead of patching every importing workflow and processor.
  Rationale: The pinned code imports the subsystem from previews, streams, processor pre-checks, downloads, and benchmarks. Preserving its API while returning no models, downloads, inference pool, or positive analysis result removes the requested behavior without destabilizing unrelated face-processing modules.
  Date/Author: 2026-09-12 / Codex
- Decision: Retain the now-unused NSFW model files in the immutable prior asset view.
  Rationale: Runtime code can neither advertise nor open them, and retaining the already-attested files preserves a non-destructive rollback. Deleting them would require republishing the versioned asset view without improving runtime isolation.
  Date/Author: 2026-09-12 / Codex


## Outcomes & Retrospective

FaceFusion 3.8.3 is installed as the additive `lan-facefusion-worker` runtime and
is available to authenticated administrators at
`https://facefusion.ai.b1.germering/`, including through the Command Centre tile.
The public `facefusion` model/workflow alias resolves to the immutable standard
asset manifest. The FaceFusion application starts only after B1 acquires the
shared `p40-gpu` lease, renews that lease while the browser session is active,
and unloads after expiry or an explicit stop.

The post-deployment runtime defect is repaired in `v0.1.2`. The browser exposes
only CUDA; a live preview no longer enters the TensorRT cache branch; the prior
queued `started` job was reconciled into `failed`; and new Gradio file URL logs
redact the basename-bearing tail. The root filesystem, model view,
authentication boundary, scheduler architecture, and lack of a published
inference/UI port are unchanged.

An authenticated CUDA image workflow using `hyperswap_1a_256` completed in
about eight seconds wall time (0.53 seconds reported processing time), produced
a valid 426x226 JPEG with SHA-256
`a5243cfa59717ba171ad7c8350bca16b4b33f914512122c75eaa862adf79e501`,
and reached 3,551 MiB observed VRAM. The observed maximum temperature was 33 C;
the P40 power limit remained 125 W. Scheduler contention returned a retryable
409, idle expiry and explicit unload stopped the child, a suspended-container
restart did not start FaceFusion, and final VRAM use returned to 0 MiB. Laguna,
DeepSeek, LocalAI, and their model files were not modified by this addition.

After the repair, an authenticated browser preview, a 426x226 JPEG export, and
a 10.8-second 426x226 H.264 export all completed over the public B1 route. The
JPEG SHA-256 is `ad2ad2b6cd22aceaa608de90246132fdee934a623924f0a11ef5d329c5a65514`;
the video SHA-256 is `b949313d8695c877185f453efb9f00b259727782981e5335cf8e471c603e468a`.
A separate video run was stopped at 9 percent and left no output. Observed VRAM
was 7,401 MiB for the standard video flow and 10,495 MiB during the 4x-scale
cancellation test; maximum observed temperature was 45 C. Explicit stop and a
subsequent container restart both left the child suspended and VRAM at 0 MiB.
The reported P40 limit stayed exactly 125 W throughout.

Runtime image `v0.1.3` disables the complete content-analysis subsystem. Its
compatibility module advertises no models or downloads, returns no inference
pool, and makes image, video, frame, preview, and stream analysis immediate
negative results. A live 10.8-second H.264 CUDA workflow completed in 18.18
seconds with no `analysing` progress stage, no NSFW/analyser log entry, no open
NSFW model file, and no runtime error. The output SHA-256 is
`9d7880118240169e9527cf381c2f39ceb35c3319c26eca09bbec5df213382632`.
Observed loaded VRAM fell from approximately 7,401 MiB in the comparable prior
flow to 6,049 MiB; preview VRAM fell from approximately 3,559 MiB to 2,489 MiB.
These are single operational observations rather than a performance benchmark.


## Context and Orientation

The P40 worker lives in `/opt/b1-p40-worker`, with durable storage below
`/srv/b1-p40-worker`. Its single public worker listener is Caddy on port 9443;
runtime backends live only on internal Docker networks. The B1 appliance source
is `/opt/b1-ai-hub-source`, while the live appliance checkout is
`$B1_CHECKOUT` on `ai.b1.germering`. B1's database-backed
`p40-gpu` lease permits one active GPU owner. `command.b1.germering` is the LAN
operator portal on `<portal-ip>` and is protected by its existing Authelia
forward-auth policy.

The existing `lan-pinokio-worker` is the closest interactive-runtime example:
its fixed supervisor remains healthy while the application process starts only
under a B1 lease, receives an absolute deadline, and terminates the complete
process group when the deadline expires. FaceFusion must follow that lifecycle
shape but use a purpose-built image and persistent media/model directories.


## Plan of Work

First inspect and pin upstream. Record the exact Git commit, Docker base image
references, FaceFusion version, Python/ONNX Runtime requirements, exposed UI
command, asset sources, license, and whether Pascal `sm61` works with the pinned
CUDA/ONNX Runtime combination. Reproduce the upstream image in a B1-owned build
context so later builds never depend on a moving branch.

Next add a fixed FaceFusion supervisor and service to the P40 Compose project.
The supervisor will expose only authenticated lifecycle verbs and health/metrics,
will start the unprivileged UI process suspended, will enforce the lease
deadline independently, and will terminate the child on unload or expiry. The
service receives the GPU but no host port, Docker socket, runtime credential in
the child, or arbitrary command endpoint. Input, output, cache, and model paths
will be distinct durable directories under `/srv/b1-p40-worker`.

Then extend the existing B1 control plane with a configured private-LAN runtime,
administrator session endpoints, HTTP/WebSocket proxying, CSRF-safe browser
mutations, scheduler acquisition/renewal/release, and status records. Add a
Command Centre launcher or route that retains Authelia and directs operators to
the authenticated B1 FaceFusion session. Use a dedicated hostname if the
upstream UI cannot operate correctly below a path prefix; do not hide a broken
subpath behind rewrites.

Finally obtain only the assets required by a minimal representative workflow,
verify hashes, publish immutable runtime views, run a real CUDA output job, and
exercise competing leases, cancellation, idle expiry, restart recovery, browser
rendering, and rollback. Restore the initial state of unrelated runtimes.


## Concrete Steps

Work in `/opt/b1-ai-hub-source` for B1 source and `/opt/b1-p40-worker` for the
installed worker. Store pinned source and durable artifacts under
`/srv/b1-p40-worker`.

    git ls-remote https://github.com/facefusion/facefusion-docker.git HEAD
    nvidia-smi --query-gpu=index,name,power.limit,memory.used,memory.free --format=csv
    docker compose -f /opt/b1-p40-worker/compose.yaml -p b1-p40-worker config --quiet

Before live activation, run focused unit tests in the pinned Control Plane test
image, build both new images, resolve their local digests, validate the complete
Compose/Caddy configuration, and save timestamped copies of every installed file
that will be changed. Recreate only the worker gateway/new FaceFusion services
and the B1 control plane/gateway components required for the new route.


## Validation and Acceptance

Acceptance requires all of the following observable results: the Command Centre
shows a FaceFusion entry; an authenticated operator can acquire the P40 and open
the rendered UI; an unauthenticated browser cannot reach it; a competing Laguna,
DeepSeek, Pinokio, or media request cannot run concurrently; FaceFusion performs
a representative CUDA operation and produces a readable artifact; activity
renews the same lease; explicit stop and idle expiry release the lease and return
GPU memory to the idle envelope; restart never starts FaceFusion without a live
lease; no FaceFusion port is published; the P40 remains at 125 W; and all
pre-existing runtimes remain healthy and unchanged.


## Idempotence and Recovery

Build and install steps must be safe to repeat. Downloads use `.partial` files,
verified hashes, immutable version directories, and atomic publication. Compose
changes are additive and validated before recreation. Before deployment, save
timestamped copies of the worker Compose/Caddy files, B1 source/configuration,
and Command Centre Caddy/portal files. Rollback stops/removes only FaceFusion,
restores those copies, recreates only affected gateways/control-plane, releases
the FaceFusion owner if present, and verifies that the previous P40 runtime can
acquire and answer without reinstalling any model.


## Artifacts and Notes

Record the final upstream commit, source hash, Docker base-image digests, built
image digest, model URLs/revisions/hashes/sizes, installed paths, effective
process command, network bindings, resource peaks, browser evidence, and the
rollback snapshot paths here as they become available. Never record runtime
credentials, browser cookies, full media inputs, or generated face content in
the repository.

The immutable inputs and runtime identifiers are:

    facefusion-docker commit: 502497c21b2d1d1e7b5dd8e1f71bdab03fb8d0be
    FaceFusion commit/version: 435521dca8f98dee15fe67abadea6fc4a579f095 / 3.8.3
    upstream CUDA image digest: sha256:32e79b5eb3533aa83153b4f498f1e9096608dd6860e0354c0f60682559305f2b
    B1 runtime image: b1-ai-hub/facefusion-worker:3.8.3-b1-p40-v0.1.3
    B1 runtime image digest: sha256:85d72953da9a510238a96a87cb405660c3a50d20fbc5ede7d06568ba6575dec3
    B1 control-plane image digest: sha256:22fa29aa1c5d36ef15becd9441643ae00d34d361936f17b03e97e07757f07c41
    asset view: /srv/b1-p40-worker/models/media/versions/facefusion-3.8.3/.assets
    asset manifest: .b1-asset-manifest.json (76 files, 8,335,149,080 bytes)
    mutable data: /srv/b1-p40-worker/data/facefusion
    initial browser evidence: /srv/DialectiCore/.playwright-cli/page-2026-09-12T17-13-55-252Z.png
    repaired runtime evidence: /srv/DialectiCore/output/playwright/facefusion-runtime-repair-acceptance.png

The fixed child command is:

    python /facefusion/facefusion.py run --execution-providers cuda --ui-layouts default --temp-path /data/temp --jobs-path /data/jobs --video-memory-strategy strict

The child runs as UID/GID 1000. Gradio port 7860 and supervisor port 8090 exist
only on the private Docker network and have no host port binding. The supervisor
is the only component with the runtime credential and accepts fixed lifecycle
operations rather than caller-supplied commands.

Rollback snapshots are
`/srv/b1-p40-worker/backups/facefusion-20260912T162324Z`,
`/srv/b1-p40-worker/backups/facefusion-runtime-repair-20260912T175807Z`,
`/srv/b1-p40-worker/backups/facefusion-disable-analysis-20260912T184246Z`,
`$B1_CHECKOUT/backups/facefusion-source-20260912T164000Z.tgz`,
`$B1_CHECKOUT/backups/facefusion-runtime-repair-20260912T181046Z`,
`$B1_CHECKOUT/backups/facefusion-disable-analysis-20260912T185700Z`,
`$B1_CHECKOUT/backups/aliases.pre-facefusion-20260912T172800Z.json`,
and `/opt/command-centre/backups/Caddyfile.pre-facefusion-20260912T164500Z`.
Rollback first unloads only `lan-facefusion-worker`, restores the snapshots,
recreates only the affected worker/B1 gateways and control plane, and verifies
that the prior P40 owner can reacquire the unchanged scheduler lease.


## Interfaces and Dependencies

The worker lifecycle interface will follow the existing authenticated endpoints
`/b1/runtime/load`, `/warm`, `/unload`, `/cancel`, and `/recover`, plus health and
bounded metrics. Payloads include the runtime name, job/session owner, and
absolute lease deadline; no payload may contain an executable command. The B1
side will reuse the existing scheduler database, runtime control credential,
LAN hostname/CIDR/CA validation, browser authentication, audit logging, and
streaming proxy primitives. FaceFusion's UI transport, WebSocket requirements,
and health endpoint will be recorded after inspecting the pinned source.


Plan update note (2026-09-12 15:49Z): Created the initial plan after upstream,
host, scheduler, LAN DNS, storage, and existing-runtime inventory. The final UI
URL remains an evidence-driven decision pending Gradio proxy testing.

Plan update note (2026-09-12 16:58Z): Selected the dedicated FaceFusion host
after source inspection, implemented the additive worker/control-plane path,
and passed the six standalone supervisor tests. The official CUDA image pull
is still in progress; no live service or GPU process has been started.

Plan update note (2026-09-12 17:35Z): Completed asset publication, live B1 and
Command Centre deployment, authenticated browser/CUDA acceptance, scheduler and
idle/restart tests, public output-link correction, final unload, and rollback
documentation. The runtime is production-available but deliberately suspended
when idle so it does not occupy the shared P40.

Plan update note (2026-09-12 18:30Z): Repaired the provider/cache failure and
stuck-job semantics in a deterministic patch over the same pinned FaceFusion
commit, added forward-only file-path log redaction, deployed digest-pinned image
`v0.1.2`, and passed new image, video, cancellation, auth, restart, unload, CUDA,
resource, and 125 W live checks. Historical logs were preserved rather than
destructively rotated; only new entries are guaranteed redacted.

Plan update note (2026-09-12 18:55Z): Replaced the pinned content analyser with
an explicit disabled compatibility module and removed its integrity sentinel,
because that sentinel exists specifically to prevent disabling the NSFW filter.
The resulting `v0.1.3` image passed five analyzer/provider/job tests and a live
browser preview and video export. Existing filter model artifacts remain only
as unused, read-only rollback data.
