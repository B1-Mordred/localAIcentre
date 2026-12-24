# Portable P40 Worker

This directory installs a second-PC NVIDIA P40 as a portable B1 AI Hub LocalAI worker. It is intended for large GGUF LLM work where the current 6 GB laptop GPU is too constrained.

The worker runs the same pinned B1 LocalAI wrapper used by the appliance, keeps one active backend, exposes authenticated lifecycle and GPU-metrics hooks, and publishes only a LAN-restricted HTTPS gateway. It does not replace the main B1 appliance. The hub schedules explicitly compatible LLM aliases through the dedicated `lan-localai-worker` adapter.

## Hardware Fit

Use the P40 primarily for GGUF LLM inference:

- GPT-OSS 20B MXFP4 / Q-style GGUF
- Laguna XS 2.1 GGUF
- Gemma 4 12B GGUF
- 7B to 14B quality models with longer context

The P40 has 24 GB VRAM but no tensor cores. It is a good capacity upgrade for LLMs, but it is not the best first choice for modern diffusion/video stacks that depend on newer CUDA kernels or tensor-core acceleration. Keep ComfyUI video/image work on the main appliance until the exact workflow is validated on the P40 host.

## Host Prerequisites

Install these on the worker PC before running the portable installer:

- Linux host with the P40 installed, powered, and cooled
- NVIDIA driver visible through `nvidia-smi`
- Docker Engine
- Docker Compose v2
- NVIDIA Container Toolkit configured for Docker
- LAN DNS entry such as `p40-worker.b1.germering`

The installer validates prerequisites but does not install or reconfigure the NVIDIA driver or Docker.

## NVML recovery after systemd reloads

On hosts where Docker uses the systemd cgroup driver with cgroup v2, an
otherwise harmless `systemctl daemon-reload` can leave already-running NVIDIA
containers unable to access NVML even though host `nvidia-smi` remains healthy.
The installer enables `b1-p40-nvml-guard.timer` to check this condition every
ten seconds.

The guard is deliberately narrow: it resolves containers only from the
`b1-p40-worker` Compose project and an internal service allowlist, checks the
authenticated runtime metrics and media supervisor state, and defers recovery
while a request, queue, ComfyUI process, or lip-sync GPU process is active. When
idle, it recreates only affected services with `--no-deps`. It does not restart
Docker, touch the gateway, mount the Docker socket into a workload container,
or change B1's scheduler lease.

## B1-managed Pinokio

The bundle also contains the headless backend corresponding to Pinokio 8.2.0.
It is not exposed directly. Its process starts suspended and is resumed only by
the authenticated `lan-pinokio-worker` lifecycle hook after B1 grants the
shared `p40-gpu` lease. Browser access is proxied by the B1 control plane and is
restricted to administrators because Pinokio applications execute downloaded
code.

Pinokio data is persisted below `$B1_P40_WORKER_ROOT/data/pinokio`. The
application process runs unprivileged, receives no Docker socket, and reaches
the public web only through a proxy that denies private, loopback, link-local,
and LAN destinations. This deliberately excludes applications that require
direct inbound ports, peer-to-peer transport, or arbitrary LAN access.

Inspect or invoke it with:

```bash
systemctl status b1-p40-nvml-guard.timer
journalctl -u b1-p40-nvml-guard.service
sudo /opt/b1-p40-worker/bin/b1-p40-nvml-guard --dry-run
```

A host-wide Docker cgroup-driver migration remains a separate maintenance
operation because restarting the shared Docker daemon can interrupt unrelated
services.

## Build A Portable Bundle On The B1 Host

From the repository root:

```bash
deploy/scripts/package-p40-worker.sh /srv/b1-ai-hub/backups/b1-p40-worker.tar.gz
```

To include the current B1 runtime hook token in the bundle, run:

```bash
B1_P40_INCLUDE_RUNTIME_TOKEN=true \
  deploy/scripts/package-p40-worker.sh /srv/b1-ai-hub/backups/b1-p40-worker.tar.gz
```

The token-bearing archive is sensitive. Transfer it only over SSH or another trusted channel and remove stale copies after installation.

## Install On The Worker PC

```bash
sudo mkdir -p /opt/b1-p40-worker
sudo tar -xzf /tmp/b1-p40-worker.tar.gz -C /opt/b1-p40-worker --strip-components=1
cd /opt/b1-p40-worker
sudo ./install.sh
```

The installer creates:

```text
/srv/b1-p40-worker/
├── models/
├── cache/
├── data/
├── logs/
└── secrets/
```

The authoritative model library still belongs to the B1 hub. Put only validated runtime views or synchronized model cache content under `/srv/b1-p40-worker/models`.

## Copy Installed LocalAI Models To The Worker

From the B1 hub host, after at least one LocalAI model is installed:

```bash
deploy/scripts/sync-p40-localai-view.sh mordred@p40-worker.b1.germering
```

If the remote user needs sudo to write `/srv/b1-p40-worker/models`, use:

```bash
B1_P40_RSYNC_SUDO=true \
  deploy/scripts/sync-p40-localai-view.sh mordred@p40-worker.b1.germering
```

The sync is deliberately non-destructive. It follows the hub runtime-view symlinks and copies actual model files plus `manifest.b1.json` metadata so the worker can generate LocalAI configs locally.

## Direct Smoke Test

On the worker:

```bash
curl --fail http://127.0.0.1:${B1_P40_LOCALAI_DEBUG_PORT:-18080}/readyz
```

From the B1 host, after DNS points at the worker:

```bash
curl --fail --cacert /path/to/p40-worker-caddy-root.crt https://p40-worker.b1.germering:9443/healthz
curl --fail --cacert /path/to/p40-worker-caddy-root.crt https://p40-worker.b1.germering:9443/v1/models
```

The `--insecure` flag is needed until the worker Caddy internal-CA root is trusted by the client. The root certificate is created after first start:

```text
  /srv/b1-p40-worker/data/caddy/caddy/pki/authorities/local/root.crt
```

## Optional FaceFusion worker

The archive includes the FaceFusion supervisor, Dockerfile, patches, tests and
asset inventory scripts. No weights are packaged. Follow
`deploy/facefusion/README.md` before opting in with `COMPOSE_PROFILES=facefusion`
in the worker environment. The installer checks for the asset attestation and
prepares only the data directories when enabled. The gateway is the only service
shared with its internal network. Authenticate through the B1 administrator UI.
The portable worker template is not a replacement for a running multi-service
P40 configuration; merge only the intended service and gateway changes.

## Runtime Token

The B1 LocalAI wrapper protects lifecycle routes such as `/b1/runtime/unload` with the `runtime_control_token`. For managed use, the worker and the hub must share the same token.

If the portable archive was made without `B1_P40_INCLUDE_RUNTIME_TOKEN=true`, pass the hub token during install:

```bash
sudo B1_RUNTIME_CONTROL_TOKEN="$(sudo cat /srv/b1-ai-hub/secrets/runtime_control_token)" ./install.sh
```

If no token is provided, `install.sh` generates a new one and prints a warning. Direct LocalAI smoke tests still work, but the hub cannot use B1 lifecycle hooks until it is configured with the same token for this worker.

## Managed B1 Integration

The existing generic external-runtime adapter deliberately rejects private LAN addresses to prevent SSRF and accidental data exfiltration. Do not weaken that guard rail for this P40 worker.

Configure the dedicated adapter on the B1 host:

```dotenv
B1_LAN_LOCALAI_WORKER_URL=https://p40-worker.b1.germering:9443
B1_LAN_LOCALAI_WORKER_HOSTNAME=p40-worker.b1.germering
B1_LAN_LOCALAI_WORKER_ALLOWED_CIDRS=192.168.2.109/32
B1_LAN_LOCALAI_WORKER_TLS_CA_FILE=/srv/b1-ai-hub/data/control-plane/p40-worker-caddy-root.crt
```

The adapter revalidates DNS against the approved hostname and CIDRs on every URL construction, verifies the worker's private CA, uses the shared runtime token for lifecycle and metrics, participates in the P40 GPU lease, and is eligible only for manifests that explicitly list `lan-localai-worker`.
