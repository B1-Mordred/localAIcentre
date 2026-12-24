# Installation

## Host Prerequisites

- Docker Engine
- Docker Compose v2
- NVIDIA driver and NVIDIA Container Toolkit for GPU runtime work
- LAN DNS records for the configured virtual hosts
- host OS networking configured for DHCP, preferably with a DHCP reservation for the appliance address
- sufficient storage under `B1_DATA_ROOT`, default `/srv/b1-ai-hub`

Validate host basics:

```bash
docker --version
docker compose version
nvidia-smi
stat -c '%g' /var/run/docker.sock
```

`B1_APPLIANCE_HOSTNAME` defines the intended appliance system hostname/FQDN. B1 AI Hub owns that hostname policy; DHCP must not become the hostname authority. The helper below verifies or applies only the OS hostname, deriving the static hostname from the first label of `B1_APPLIANCE_HOSTNAME`, and never changes interfaces, static addresses, routes, gateways, or resolver configuration:

```bash
make verify-system-hostname
# Only when the current OS hostname is wrong:
sudo -E make apply-system-hostname
```

Do not configure a static B1 appliance IP in the repository or Compose project; acquire the appliance address, gateway, route, and resolver properties through the host DHCP client or a DHCP reservation, then point LAN DNS records for the B1 virtual hosts at that assigned address. If the same host also runs LAN DHCP/DNS, keep that infrastructure service address static on the active interface outside B1 AI Hub. For the current LAN, `192.168.2.2/24` must remain a static Technitium DHCP/DNS address, while the B1 AI Hub gateway address is proved through the DHCP reservation plan.

For production, prefer `make prepare-production-env` instead of manually copying `.env.production.example`; it creates or updates `.env`, validates/stamps `B1_APPLIANCE_HOSTNAME` as a hostname/FQDN, keeps the backward-compatible `B1_EXPECTED_TARGET_HOST` value synchronized, and sets `B1_DOCKER_GID` from the host Docker socket GID. To prepare a non-default appliance name, run `B1_APPLIANCE_HOSTNAME=ai.example.lan make prepare-production-env`. Do not use an IP address, URL, or host:port value there. If you prepare `.env` manually, set `B1_DOCKER_GID` to the final command's value when runtime-agent should read Docker service status and bounded logs while remaining non-root.
The migration inventory records host identity, target-host identity readiness, observed interfaces, non-loopback addresses, default routes, DHCP-route evidence, DNS records, NVIDIA driver/toolkit readiness, Docker's `nvidia` runtime availability, the socket owner, group, mode, configured `B1_DOCKER_GID`, and `runtime_agent_group_access_ready`; unresolved warnings there block final backup/migration/rollback evidence. Verify `migration_readiness.target_identity.accepted=true`, `migration_readiness.target_identity.expected_target_host` matches `B1_APPLIANCE_HOSTNAME`, and `hostname_authority=b1-appliance-config` before using the report for cutover. Also verify `migration_readiness.networking.hostname_authority=b1-appliance-config`, `migration_readiness.networking.hostname_source=system-hostname`, and `migration_readiness.networking.network_property_source=host-dhcp-client`, proving the B1-defined hostname is present on the OS. Networking proof may be direct DHCP-route evidence or a confirmed cutover `networking_readiness.has_dhcp_network_proof=true` from `network-dhcp-plan.json`. When static host infrastructure addresses are listed, the plan must show `static_infrastructure_policy_ready=true`, `assignment=static-on-interface`, and `must_remain_on_interface=true` for each address.

## First Boot

For local development and repository validation, start the lightweight topology:

```bash
cp .env.example .env
docker compose up -d
```

For the production appliance path on `ai.b1.germering`, start from the production template instead:

```bash
make prepare-production-env
docker compose up -d
```

The production template sets `COMPOSE_FILE=compose.yaml:compose.production-localai.yaml:compose.production-comfyui.yaml:compose.production-voicebox.yaml` and `COMPOSE_PROFILES=voicebox`, so Docker Compose selects the real-runtime overlays while the required operator start command remains exactly `docker compose up -d`. The control-plane service receives those values as `B1_COMPOSE_FILE` and `B1_COMPOSE_PROFILES`; `/admin/self-test`, the Control Center Runtimes tab, preflight, and acceptance reports block production handoff when a runtime listed in `B1_RUNTIME_PRODUCTION_REQUIRED` is missing its required Compose overlay or profile. Production readiness also requires runtime-agent to observe an active service container and non-placeholder image/label evidence for every required runtime, and the Runtimes tab shows a triage row for each blocker before expensive live tests are rerun. Compose passes `B1_COMPOSE_PROJECT=${B1_PROJECT_NAME:-b1-ai-hub}` to runtime-agent; Docker service status, bounded logs, and mutations fail closed unless every returned container has both the matching `com.docker.compose.project` and `com.docker.compose.service` labels. The preparation helper copies that template when `.env` is missing, updates `B1_DOCKER_GID` when `.env` already exists, normalizes `B1_RUNTIME_PRODUCTION_REQUIRED` list separators without changing the selected runtimes, writes the file privately, and refuses symlinked outputs. It also sets `B1_RUNTIME_DEPLOYMENT_MODE=production`, makes LocalAI, ComfyUI, and audio-cpu required for production readiness, disables CPU scaffold responses, and leaves external/cloud providers and Docker mutations disabled. The Voicebox overlay/profile may stay selected so the service can be validated, but add `voicebox` to `B1_RUNTIME_PRODUCTION_REQUIRED` only after the selected Voicebox engine/profile has passed target-host smoke, profile lifecycle, and GPU-lease tests.

The current `ai.b1.germering` host uses the RTX 3060 Laptop 6 GB / 32 GB profile: `B1_GPU_TOTAL_VRAM_GIB=6`, `B1_GPU_USABLE_VRAM_GIB=5`, `B1_GPU_RESERVE_VRAM_GIB=1`, `B1_LLM_DEFAULT_CONTEXT=4096`, and `B1_LLM_MAXIMUM_CONTEXT=8192`. ComfyUI production starts in low-VRAM mode with `B1_COMFYUI_RESERVE_VRAM_GIB=1.0`. See [resource-profile-rtx3060-laptop-6gb-32gb.md](./resource-profile-rtx3060-laptop-6gb-32gb.md) before selecting GPU model manifests or workflows. The 12 GB RTX 3060 profile remains an upgrade target, not the active hardware gate for this machine.

The base Compose services and B1-owned Dockerfiles use explicit version tags plus immutable manifest-list digests for third-party images. The current non-runtime base pins are `python:3.12.16-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2`, `caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0`, `postgres:17.12-bookworm@sha256:b05ed042e6779f57c6a9b67eb475035c254a7ac8b6dfb1280491aa5bd83da3b8`, `redis:7.4.12-bookworm@sha256:19f8c410eb398a34e767a57c9fd37cb9fb6e8c7b34439db8e8b856d861c10669`, `node:22.24.0-bookworm-slim@sha256:c88745c2d38bc82ba20d2bdfdb18423b1d2b8968dbcfc6dbae140044ed14b31e`, and `nginx:1.30.9-alpine@sha256:83cc137be6094da4a311e2882a048eb15d463ff06250f4c05dd611d27468bdce`. Runtime-specific upstream base pins are listed in the sections below. Dockerfiles avoid broad `apt-get upgrade`, `apk upgrade`, and unpinned `pip --upgrade pip` steps so rebuilds stay tied to the reviewed base image digests and locked dependency files. Acceptance reports also record each Compose build context and the pinned Dockerfile component it maps to; an unknown build context or a context without pinned base-image evidence blocks handoff.

The Compose `bootstrap` service creates external data directories and generated secrets under `/srv/b1-ai-hub` by default before the stateful services start. It does not delete or overwrite existing stack data. The generated secrets include the runtime-agent bearer token plus a private runtime-agent mTLS CA, server certificate, and control-plane client certificate used for the internal `https://runtime-agent:8443` API. Bootstrap also creates optional monitoring credentials: `$B1_DATA_ROOT/secrets/prometheus_scrape_token` for the metrics-only Prometheus scrape path and `$B1_DATA_ROOT/secrets/grafana_admin_password` for the disabled-by-default Grafana admin account.

Optional preflight:

```bash
make bootstrap
```

This invokes the same idempotent bootstrap script before Compose starts, which is useful for inspecting generated files or catching host permission issues early. It is not required for a fresh installation; `docker compose up -d` runs the same bootstrap path through the Compose project.

On startup, the `control-plane` container runs Alembic migrations with `python -m app.migrate upgrade head` before starting Uvicorn. This keeps the documented fresh-install command as `docker compose up -d` while creating a durable `alembic_version` record for future non-destructive schema upgrades. Set `B1_DB_MIGRATIONS_ENABLED=false` only for an externally managed deployment where migrations are applied separately; the application startup verifies required tables and columns and fails closed if the schema is not current.

Manual migration inspection uses the same Compose service and secrets:

```bash
make db-current
make db-migrate
```

Bootstrap also creates `$B1_DATA_ROOT/secrets/open_webui_api_key`. The B1 Open WebUI wrapper image reads that mounted file at container startup and exports it to Open WebUI's chat, RAG embedding, TTS, and STT OpenAI-compatible settings. Those settings all point at `B1_OPEN_WEBUI_API_BASE_URL`, which defaults to `http://control-plane:8000/v1` on the internal Compose network. The control plane reads the same mounted secret and stores only the matching hashed scoped `service` API client in PostgreSQL. Do not paste the administrator bootstrap key into Open WebUI.

Open WebUI starts in local-only mode: its global provider/config table is ignored so imported old settings remain recoverable but cannot override the B1 wrapper policy. Ollama, Open WebUI's own web search/local web fetch, community sharing, evaluation arena models, version checks, OpenTelemetry, and automatic RAG/Whisper model downloads are disabled. The default chat model is `chat-default`, RAG embeddings use `embedding-default`, TTS uses `tts-fast`, and STT uses `stt-default`; manage those public aliases in Control Center and override only the initial Open WebUI defaults with the `B1_OPEN_WEBUI_*` values in `.env` when necessary. Every chat-capable Open WebUI model receives the B1 scheduler/tool-harness defaults `web_search,web_fetch`. Keep `B1_OPEN_WEBUI_DEFAULT_B1_TOOLS=web_search,web_fetch` in `.env`; the control plane also uses those tools when the variable is absent or blank. Open WebUI's built-in image generator is disabled because B1's image and video workflows are asynchronous and are managed through Media Studio.

Open `https://control.ai.b1.germering/` after the services are healthy. On first boot, Control Center shows the initial-admin setup form. Enter the generated bootstrap key from `$B1_DATA_ROOT/secrets/admin_bootstrap_key`, choose an administrator username, and set a password of at least 12 characters using at least three character classes. The browser receives an HttpOnly session cookie and stores the returned CSRF token for Control Center and Media Studio requests. After the first administrator exists, normal sign-in uses username and password; scoped service/API clients are created from the External Access tab.

For direct local HTTP development only, set `B1_SESSION_COOKIE_SECURE=false` and keep `B1_DEV_AUTH_BYPASS=false` unless you explicitly want to bypass every role check.

After creating a scoped API client with `models:read`, `jobs:read`, and `jobs:write`, run the opt-in live smoke suite from the repository root:

```bash
B1_SMOKE_LIVE_TEST=1 \
B1_SMOKE_OPEN_WEBUI_BASE=https://ai.b1.germering \
B1_AI_HUB_API_KEY=... \
B1_SMOKE_EVIDENCE=/srv/b1-ai-hub/backups/acceptance/live-smoke.json \
make live-smoke-acceptance
```

The smoke suite checks gateway health, Open WebUI `/health` through the chat virtual host with HTTPS and Caddy media-capture/security-header proof, authenticated model listing, an async `tts-fast` media job, non-placeholder TTS artifact proof, resolved runtime/model evidence, SSE job events through a terminal state, artifact download, artifact metadata integrity, and optional `/admin/self-test` when `B1_SMOKE_ADMIN_API_KEY` is set. Scaffold or unmarked `audio-cpu` output fails the non-placeholder proof. When `B1_SMOKE_EVIDENCE` is set, the suite writes the machine-readable smoke proof ingested by Control Center handoff reports. With the default Caddy internal CA, set `B1_SMOKE_CA_FILE=/srv/b1-ai-hub/data/control-plane/caddy-root.crt` or trust that root certificate on the test machine. Use `B1_SMOKE_ALLOW_PLACEHOLDER=1` only for labelled development dry runs; the evidence remains incomplete and cannot satisfy handoff. See `tests/smoke/README.md` for temporary-host and TLS options.

After installing real GPU model manifests and publishing at least one target-host ComfyUI API prompt/workflow, run the cross-runtime RTX acceptance suite during a maintenance validation window:

Bootstrap creates `/srv/b1-ai-hub/workflows/acceptance/` and copies editable prompt/job templates there once. Review the copied files and replace placeholder checkpoint names, upload names, and workflow references before collecting final evidence.

Generate the target-host acceptance environment once the deployed stack has API clients, real model aliases, and reviewed workflow templates:

```bash
make acceptance-env
export B1_ACCEPTANCE_API_KEY=...
. /srv/b1-ai-hub/backups/acceptance/operator-live-acceptance.env
make acceptance-preflight
```

The generated file contains no secrets by default. It fills the default LAN URLs from the configured hosts, including `B1_SMOKE_OPEN_WEBUI_BASE=https://$B1_HOST_CHAT` for the chat-host smoke proof, `B1_APPLIANCE_HOSTNAME=$B1_HOST_CHAT` plus synchronized `B1_EXPECTED_TARGET_HOST` for system-hostname evidence, and DHCP-safe legacy ComfyUI listener defaults. For temporary IP validation, edit `B1_SMOKE_OPEN_WEBUI_BASE` and `B1_SMOKE_OPEN_WEBUI_HOST_HEADER` in the generated file before preflight. Do not edit `B1_APPLIANCE_HOSTNAME` or `B1_EXPECTED_TARGET_HOST` to an IP address, and do not set `B1_LEGACY_COMFY_PUBLISH` to a host-IP mapping for final evidence. Fill the blank restart reconciliation timestamp, Model Hub sync aliases, browser-session/password or split-scope key values, and reviewed backup/migration/rollback artifact paths before final `make operator-live-acceptance`. `make acceptance-preflight` does not call the deployed APIs; it validates the local handoff environment, output paths, TLS CA file, target hostname/DHCP policy, safety gates, edited workflow/prompt JSON, reviewed backup/migration/rollback artifact formats, inventory/cutover target identity and DHCP readiness, and production topology before live tests run. The topology gate requires `B1_RUNTIME_DEPLOYMENT_MODE=production`, required LocalAI/ComfyUI/audio-cpu/Voicebox runtimes, `compose.yaml` plus the production LocalAI, ComfyUI, and Voicebox overlays, `COMPOSE_PROFILES=voicebox`, `B1_CPU_AUDIO_ENABLE_PLACEHOLDER=false`, and real CPU engine selections instead of `scaffold`. It writes `$B1_BACKUP_ROOT/acceptance/operator-preflight.json`; `make operator-live-acceptance` runs that preflight first, then generates backup/migration/rollback evidence from the reviewed artifacts before starting the live API/GPU harnesses.

Before final handoff, record repository quality evidence from a clean checkout:

```bash
make repository-quality-evidence
```

The target runs `make quality-container` and `make secret-scan`, then writes `$B1_BACKUP_ROOT/acceptance/repository-quality.json` with the exact source commit, explicit successful-gate assertions, and a per-coverage test-result summary. `make operator-live-acceptance` runs this target first, so final evidence cannot be collected from a dirty tree, from a direct script shortcut, or without the broad local checks passing. Operator preflight and live test evidence also carries source commit/ref/dirty-state metadata from Git or `B1_SOURCE_*`/`GIT_*`; any stamped evidence from a different or dirty source tree blocks final handoff.

If the host's Docker bridge DNS policy allows LAN records but blocks recursive external lookups needed by the pinned Python quality container, keep the evidence command explicit and run:

```bash
make repository-quality-evidence B1_QUALITY_DOCKER_RUN_ARGS="--network host"
```

This changes only the quality-check container network mode for that command. It does not change the production Compose topology, host DNS, or appliance runtime containers.

After the live evidence group passes, preview and create the final handoff report through the same authenticated Control Center API used by the browser:

```bash
make acceptance-report-preview
make operator-handoff-report
```

The generated acceptance env sets `B1_ACCEPTANCE_REPORT_OUTPUT`, `B1_ACCEPTANCE_REPORT_LABEL`, and blank operator-evidence file variables. Put any CLI-supplied operator checklist JSON in a private file and set `B1_ACCEPTANCE_REPORT_OPERATOR_EVIDENCE_FILE`; otherwise use the Control Center checklist before pressing Preview/Create. `operator-handoff-report` reads `B1_ACCEPTANCE_API_KEY` or a private `B1_ACCEPTANCE_API_KEY_FILE`, writes a private response JSON under `$B1_BACKUP_ROOT/acceptance/`, and exits nonzero if the created report is still blocked.

```bash
export B1_GPU_ACCEPTANCE_API_BASE=https://api.ai.b1.germering
export B1_GPU_ACCEPTANCE_API_KEY=...
export B1_GPU_ACCEPTANCE_CA_FILE=/srv/b1-ai-hub/data/control-plane/caddy-root.crt
export B1_GPU_ACCEPTANCE_COMFY_PROMPT_FILE=/srv/b1-ai-hub/workflows/acceptance/text-to-image-api-prompt.json
export B1_GPU_ACCEPTANCE_RUN_RECOVERY_ACTION=1
export B1_GPU_ACCEPTANCE_EVIDENCE=/srv/b1-ai-hub/backups/acceptance/cross-runtime-gpu.json
make gpu-acceptance
```

The test uses the configured aliases `B1_GPU_ACCEPTANCE_CHAT_MODEL`, `B1_GPU_ACCEPTANCE_COMFY_MODEL`, and `B1_GPU_ACCEPTANCE_VOICEBOX_MODEL`, defaulting to `chat-default`, `image-default`, and `tts-quality`. It verifies production readiness, runtime-agent GPU metrics, LocalAI exclusive residency, LocalAI -> ComfyUI -> Voicebox switching, one reported GPU-resident pipeline at a time, sampled VRAM within the configured reserve, and a bounded predefined runtime recovery action. Leave `B1_GPU_ACCEPTANCE_REQUIRE_PRODUCTION=true` and `B1_GPU_ACCEPTANCE_RUN_RECOVERY_ACTION=1` for cutover evidence; disable either only for an explicitly labelled dry run. Final handoff requires runtime-agent recovery to return `status=ok`; with deployment mutations disabled, use `B1_GPU_ACCEPTANCE_ALLOW_RECOVERY_DRY_RUN=1` only for rehearsal evidence that should remain incomplete.

## Optional Monitoring Profile

The default 32 GB deployment does not require Prometheus or Grafana. Control Center uses the in-app metrics endpoints described in [administration.md](./administration.md), and that remains the recommended first-boot path.

When an operator wants scraper-backed history, add `compose.monitoring.yaml` and the `monitoring` profile:

```bash
COMPOSE_PROFILES=monitoring docker compose -f compose.yaml -f compose.monitoring.yaml up -d
```

For the production `.env` flow, add the monitoring file to `COMPOSE_FILE` and append `monitoring` to `COMPOSE_PROFILES`:

```text
COMPOSE_FILE=compose.yaml:compose.production-localai.yaml:compose.production-comfyui.yaml:compose.production-voicebox.yaml:compose.monitoring.yaml
COMPOSE_PROFILES=voicebox,monitoring
```

Prometheus scrapes `http://control-plane:8000/admin/metrics.prometheus?limit=500` on the internal application network with the generated `$B1_DATA_ROOT/secrets/prometheus_scrape_token`. That token is accepted only by the Prometheus text endpoint; the JSON admin metrics endpoint still requires normal administrator API/session access. Grafana reads `$B1_DATA_ROOT/secrets/grafana_admin_password` and is reachable through `https://monitoring.ai.b1.germering/` or the value of `B1_HOST_MONITORING`. Prometheus and Grafana publish no host ports, and the Grafana profile disables analytics reporting, update checks, plugin preinstall/download behaviour, plugin public-key retrieval, the news feed, and external avatars.

Model storage under `$B1_DATA_ROOT/models` has three distinct responsibilities:

- `blobs/` is the authoritative content-addressed library.
- `runtime-views/{localai,comfyui,voicebox,audio-cpu}/` contains hardlinked per-runtime read-only views created by the control plane.
- `quarantine/runtime-views/` stores removed runtime views for recovery while leaving blobs untouched.

## Production LocalAI Override

The development `.env.example` path intentionally uses the lightweight mock `localai` service so a fresh repository can boot before GPU models are installed. The production `.env.production.example` path includes this override automatically through `COMPOSE_FILE`. For isolated LocalAI validation, start the stack with only the production LocalAI override:

```bash
docker compose -f compose.yaml -f compose.production-localai.yaml up -d
```

The override:

- replaces the mock build with the B1 LocalAI wrapper image `b1-ai-hub/localai:v4.7.1-laguna-b1`, built from official LocalAI CUDA 12 image `localai/localai:v4.7.1-gpu-nvidia-cuda-12@sha256:b55bba84712cb1893cd59faf9ebb55fc4fd15a36df698c30a51a8ba62720b973` and current pinned llama.cpp backend `quay.io/go-skynet/local-ai-backends:sha-0a8a7fb-gpu-nvidia-cuda-12-llama-cpp@sha256:01f3d24a07507d6ec5caeab3052599c1ec5a3ae45552cf17d81a845b3123ed04`
- switches `LOCALAI_URL` from `http://localai:8000` to the B1 wrapper on `http://localai:8080`, which forwards normal LocalAI API traffic to the private upstream LocalAI listener on `127.0.0.1:18080`
- keeps LocalAI on the internal `runtime` network with no published backend port
- mounts `$B1_DATA_ROOT/models/runtime-views/localai` read-only at `/srv/b1-ai-hub/models`
- creates writable LocalAI state at `$B1_DATA_ROOT/data/localai/{configuration,backends,data}` and `$B1_DATA_ROOT/cache/localai`
- runs the B1 wrapper, proxy, and upstream LocalAI entrypoint as the bootstrap-managed non-root `B1_LOCALAI_UID:B1_LOCALAI_GID`
- reserves one GPU by default through `B1_LOCALAI_GPU_DRIVER=nvidia` and `B1_LOCALAI_GPU_COUNT=1`
- sets LocalAI's own backend guard rails with `LOCALAI_MAX_ACTIVE_BACKENDS=1`, `LOCALAI_WATCHDOG_IDLE=true`, `LOCALAI_WATCHDOG_IDLE_TIMEOUT=5m`, `LOCALAI_WATCHDOG_INTERVAL=1s`, and `LOCALAI_FORCE_EVICTION_WHEN_BUSY=false`
- disables LocalAI's web UI and CORS by default because B1 gateway/control-plane UIs are the managed surfaces
- implements `POST /b1/runtime/status`, `GET` or `POST /b1/runtime/build-info`, `POST /b1/runtime/load`, `POST /b1/runtime/warm`, `POST /b1/runtime/smoke`, and `POST /b1/runtime/unload` for scheduler-aware guardrail, readiness, smoke, and unload probes
- health-checks `http://127.0.0.1:8080/readyz`

Use `B1_LOCALAI_GPU_DRIVER=nvidia.com/gpu` only on hosts deliberately configured for CDI-style GPU device selection. The default `nvidia` driver matches the Docker NVIDIA runtime reported by `docker info` on the target class. The first LocalAI startup can take a long time while the image initializes or downloads runtime backends; the health check allows a one-hour start period for that reason.

By default the B1 lifecycle hooks are conservative: `status` reports guard rails and model count without model names, `build-info` reports pinned wrapper/upstream identity, model-list misses return `unconfirmed`, warm and smoke inference are disabled, and video smoke is disabled. For acceptance testing with installed model manifests, set `B1_LOCALAI_HOOK_STRICT_MODEL_LIST=true` and `B1_LOCALAI_HOOK_SMOKE_ENABLED=true`; set `B1_LOCALAI_HOOK_WARM_ENABLED=true` only when a tiny warm inference is acceptable before the real request. The unload hook calls LocalAI's native `/backend/shutdown` endpoint for the resolved model. The GPU scheduler now tries the runtime unload hook first and uses runtime-agent restart only when graceful unload is unavailable or unconfirmed.

Run LocalAI runtime acceptance before cross-runtime acceptance:

```bash
export B1_LOCALAI_ACCEPTANCE_API_BASE=https://api.ai.b1.germering
export B1_LOCALAI_ACCEPTANCE_API_KEY=...
export B1_LOCALAI_ACCEPTANCE_CA_FILE=/srv/b1-ai-hub/data/control-plane/caddy-root.crt
export B1_LOCALAI_ACCEPTANCE_CHAT_MODEL=chat-default
export B1_LOCALAI_ACCEPTANCE_EVIDENCE=/srv/b1-ai-hub/backups/acceptance/localai-runtime.json
make localai-acceptance
```

This proves streamed chat through the unified API, one reported LocalAI GPU-resident backend, and confirmed unload through the guarded admin runtime route.

Do not set `B1_RUNTIME_DEPLOYMENT_MODE=production` for cutover until LocalAI is healthy through the gateway, at least one installed model smoke test has passed with strict hooks enabled, unload/recovery has been exercised through runtime-agent and the LocalAI hook, and the remaining required runtimes are also real rather than placeholders.

## Production ComfyUI Override

The production `.env.production.example` path includes this override automatically through `COMPOSE_FILE`. For isolated native ComfyUI validation, start the stack with only the production ComfyUI override:

```bash
docker compose -f compose.yaml -f compose.production-comfyui.yaml up -d
```

To validate cross-runtime scheduling with LocalAI and ComfyUI together, combine the overrides:

```bash
docker compose -f compose.yaml \
  -f compose.production-localai.yaml \
  -f compose.production-comfyui.yaml \
  up -d
```

The ComfyUI override:

- builds a B1 image from upstream ComfyUI `v0.3.77` commit `59afc3984868289f808d02fa5cd180edfb2de240`
- verifies the downloaded source archive SHA-256 `0758fc23e0a62202b48582fd47a59b811edc3b0e04e1c50d253332c03db4b5a1`
- uses pinned base image `pytorch/pytorch:2.8.0-cuda12.9-cudnn9-runtime@sha256:e05438443ae3c407e8d04447091a959dbb6757b6290b128770c3c787d4bd442b`
- switches `COMFYUI_URL` from `http://comfyui:8000` to native `http://comfyui:8188`
- keeps ComfyUI on the internal `runtime` network with no published backend port
- mounts `$B1_DATA_ROOT/models/runtime-views/comfyui` read-only at `/srv/b1-ai-hub/models`
- maps ComfyUI input/user/output/temp/cache to B1-managed external paths
- starts with `--disable-api-nodes`, `--cache-none`, `--reserve-vram 1.0`, `--lowvram`, no browser auto-launch, no CORS flag, and `HF_HUB_DISABLE_TELEMETRY=1`
- installs B1 lifecycle hooks at `POST /b1/runtime/status`, `/build-info`, `/load`, `/warm`, `/smoke`, and `/unload` without proxying or wrapping native ComfyUI traffic
- health-checks `http://127.0.0.1:8188/system_stats`

The hook defaults are conservative. `status` reports scheduler-facing queue counts, memory availability, model-folder counts, lifecycle capabilities, and pinned build metadata without exposing filenames or prompts. `build-info` reports the B1 hook package plus the pinned upstream ComfyUI version, commit, and source archive SHA-256. `load` checks ComfyUI-visible model folders when possible and otherwise returns `unconfirmed` because model dependencies are ultimately validated by the native workflow. `warm` and `smoke` return `unconfirmed` unless `B1_COMFYUI_HOOK_WARM_ENABLED=true` or `B1_COMFYUI_HOOK_SMOKE_ENABLED=true`; when enabled, they run the model manifest's native API-format `runtime_smoke.comfyui.prompt` through ComfyUI's own validation, queue, history, and lazy model loading. If no prompt is configured, they fall back to a tiny B1 no-op output node to prove the execution loop is alive, not to claim any model-specific workflow has passed. `unload` sets ComfyUI's native `unload_models` and `free_memory` flags and, when the queue is idle, immediately calls the native model/cache cleanup functions. The production override also passes `B1_COMFYUI_HOOK_VERSION`, `B1_COMFYUI_UPSTREAM_VERSION`, `B1_COMFYUI_UPSTREAM_COMMIT`, and `B1_COMFYUI_SOURCE_ARCHIVE_SHA256` into the runtime so `/admin/self-test` can verify the deployed ComfyUI image reports the expected pinned B1 build metadata and runtime lifecycle status. Set `B1_COMFYUI_HOOK_STRICT_MODEL_LIST=true` only when manifests use ComfyUI-visible filenames or paths. Override `B1_COMFYUI_HOOK_MODEL_FOLDERS` only when approved custom nodes add additional model folder keys that should participate in lifecycle checks.

Native clients still use `https://comfy.ai.b1.germering/` through the control-plane compatibility proxy. Do not publish ComfyUI `8188` directly; use `compose.legacy-comfy.yaml` only for the optional restricted legacy listener that still terminates at the scheduler-aware proxy.

## Production Voicebox Override

Voicebox is optional in the base topology. The production `.env.production.example` path enables the `voicebox` profile and includes this override automatically through `COMPOSE_FILE`. For isolated managed Voicebox server/web/API validation, start the stack with the production Voicebox override and the `voicebox` profile:

```bash
docker compose -f compose.yaml -f compose.production-voicebox.yaml --profile voicebox up -d
```

To validate all current real GPU runtime overlays together:

```bash
docker compose -f compose.yaml \
  -f compose.production-localai.yaml \
  -f compose.production-comfyui.yaml \
  -f compose.production-voicebox.yaml \
  --profile voicebox \
  up -d
```

The Voicebox override:

- builds a B1 image from Jamie Pine Voicebox `v0.5.0` commit `2bcb98d1a8b6fe05e15fbc1559e3085669e4035d`
- verifies the downloaded source archive SHA-256 `d901d1e20f6a238830abff268ae5d8d60448b34b7ef0e65d9f0f88a10f1ee083`
- uses pinned base images `oven/bun:1.3.8@sha256:371d30538b69303ced927bb5915697ac7e2fa8cb409ee332c66009de64de5aa3` and `python:3.11-slim@sha256:db3ff2e1800a8581e2c48a27c3995339d47bdf046da21c7627accd3d51053a93`
- pins upstream Git dependencies used by the Docker build to `QwenLM/Qwen3-TTS@022e286b98fbec7e1e916cb940cdf532cd9f488e`, `ysharma3501/LinaCodec@c0ae7c7285e121475c27592cfbb600624b714290`, and `ysharma3501/LuxTTS@28ae6a61151684fffc9d1a7aa15eafa02286fe0b`
- constrains upstream's broad Python dependency ranges with `deploy/voicebox/constraints.txt`, generated from the validated B1 image resolution
- switches `VOICEBOX_URL` from `http://voicebox:8000` to native `http://voicebox:17493`
- keeps Voicebox on the internal `runtime` network with no published backend port
- mounts `$B1_DATA_ROOT/models/runtime-views/voicebox` read-only at `/srv/b1-ai-hub/models`
- maps `$B1_DATA_ROOT/data/voicebox` to `/srv/b1-ai-hub/voicebox` for the SQLite DB, voice profiles, captures, and generations
- maps `$B1_DATA_ROOT/cache/voicebox` to `/srv/b1-ai-hub/cache` for Hugging Face and application caches
- health-checks `http://127.0.0.1:17493/health`
- starts a B1 proxy on `:17493`, keeps upstream Voicebox on loopback `127.0.0.1:17494`, forwards native REST/web/WebSocket traffic, and implements `/b1/runtime/load`, `/warm`, `/smoke`, and `/unload`

The hook defaults are conservative. `load` checks Voicebox-visible model roots and otherwise returns `unconfirmed`; `warm` and `smoke` return `unconfirmed` unless `B1_VOICEBOX_HOOK_WARM_ENABLED=true` or `B1_VOICEBOX_HOOK_SMOKE_ENABLED=true`; `unload` restarts the loopback upstream process only while the proxy sees no active native requests. Set `B1_VOICEBOX_HOOK_STRICT_MODEL_LIST=true` only when manifests use Voicebox-visible filenames or directories.

External Voicebox UIs and REST/MCP clients must use `https://voice.ai.b1.germering/` through Caddy and the control-plane access policy. Do not publish `17493` directly. Add `voicebox` to `B1_RUNTIME_PRODUCTION_REQUIRED` only after the selected Voicebox engine/profile has passed a scheduler-managed smoke request, backup/export/delete tests for voice profiles, and unload/recovery validation on the target host.

## Caddy Internal CA

The default Caddyfile uses `B1_CADDY_TLS_ARGS=internal`, which expands to Caddy's `tls internal` mode for every B1 virtual host. Bootstrap/control-plane export a client-readable copy of the Caddy root certificate to `$B1_DATA_ROOT/data/control-plane/caddy-root.crt`; install that exported copy only on trusted LAN clients.

Control Center exposes the same file under System -> LAN TLS CA. It shows the configured path, regular-file status, byte count, modified time, SHA-256 fingerprint, route host map, and blockers before enabling the authenticated Download Root action. The backing API is `GET /admin/tls/caddy-ca` and `GET /admin/tls/caddy-ca/root.crt`; it reads only `B1_CADDY_INTERNAL_CA_FILE`, defaults to the Caddy internal root, and refuses symlinks or non-regular files.

For first-time LAN clients that cannot yet validate the internal CA, every normal B1 hostname also exposes the public certificate-only bootstrap URL `GET /.well-known/b1-ai-hub/caddy-root.crt`. For example, a remote Voicebox client can download `https://voice.ai.b1.germering/.well-known/b1-ai-hub/caddy-root.crt`. The endpoint has no credentials because a CA certificate is public material, but it is not authenticated until the client already trusts it. Fetch it with temporary TLS verification bypass only for this bootstrap step, compare the returned `X-B1-SHA256` value with the fingerprint obtained from an administrator through a separate trusted channel, then install the verified certificate and enable normal TLS verification. Do not use `--insecure` for API or inference requests.

The control-plane self-test uses the same root certificate path by default for its public gateway routing probes and reports a separate `tls:caddy-ca` readiness check. With `B1_SELF_TEST_TLS_URLS` empty, it checks chat/control/media at `/` and ComfyUI/Voicebox/Model Hub/API at `/healthz`. If `B1_CADDY_TLS_ARGS=internal`, a missing or unsafe internal root certificate is a development warning and a production failure. If you replace Caddy certificates or test through different internal URLs, set `B1_SELF_TEST_TLS_URLS` and `B1_SELF_TEST_TLS_CA_FILE` in `.env` before restarting the control plane.

Externally supplied certificates can be used without source changes:

```bash
install -d -m 0750 /srv/b1-ai-hub/secrets/caddy-certs
install -m 0640 fullchain.pem /srv/b1-ai-hub/secrets/caddy-certs/fullchain.pem
install -m 0640 privkey.pem /srv/b1-ai-hub/secrets/caddy-certs/privkey.pem
```

Then set this in `.env` and restart only the gateway:

```env
B1_CADDY_TLS_ARGS="/etc/caddy/external-certs/fullchain.pem /etc/caddy/external-certs/privkey.pem"
```

```bash
docker compose up -d gateway
```

The gateway mounts `$B1_DATA_ROOT/secrets/caddy-certs` read-only at `/etc/caddy/external-certs`. Leave `B1_CADDY_TLS_ARGS=internal` when using the LAN internal CA.
