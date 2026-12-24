# Qwen4 35B-A3B Strata Compact on B1

This optional, text-only runtime is for **B1**, under the alias `qwen4-35b-a3b-strata-compact`.
Use the normal B1 chat endpoint or select **[B1] Qwen4 35B-A3B · Strata Compact v3 · 32K** in Open WebUI.
The Control Center is at [control.ai.b1.germering](https://control.ai.b1.germering/).
The existing alias is the only local Compact profile. It has a 32,768-token window including
input, answer and 256 tokens of margin. Without an explicit output limit the Hub reserves
8,192 output tokens, leaving 24,320 for input. With `max_tokens=512` it accepts 32,000 input
tokens. History compaction, when enabled, can start above 23,592 tokens. The separate 64K
P40 Qwen4 alias and defaults are unchanged.

## Scheduling and boundaries

- `b1-gpu`: LocalAI, Strata, ComfyUI, Voicebox, Lipsync. `p40-gpu`: the managed LAN runtimes.
  Only one lease per device. The legacy database key `gpu` still means B1.
  The scheduler resolves the device from the chosen adapter, not the user, chat ID or owner string.
  Expiration, database/Redis owner mismatches and heartbeat failures must never authorize work.
- Check **Dashboard** or **Jobs** in Control Center for both leases. A retained expired row is not a lock.
  A P40 job alone does not require unloading a B1 model. Reservations constrain their own GPU only.
- No host port. Only the Hub and Strata join the internal Strata network. The Hub authenticates
  to `http://strata:8000` using a dedicated read-only token file. The native server runs
  on loopback only, offline, with one active sequence and no native backlog. No runtime credential
  or Hub admin key is needed in the browser or measurement script. Do not expose native admin APIs.
- The process loads on demand under the scheduler lease, not at container startup.
  A healthy bridge can therefore be unloaded. A cold request includes startup and checks; waiting
  for the B1 worker includes preparation and token counting, not just queue time.
  The engine is released after the configured idle timeout or a same-device model switch.
- On the 6 GiB RTX 3060 Laptop profile the startup VRAM reservation is 1,920 MiB. The engine
  allocates additional temporary buffers when reading long prompts. The target during inference is
  **at least 1,024 MiB free**, not 1,920 MiB. See `prepare.py` for prefill sizing and the layer-major
  margin. `compact_profile()` disables automatic KV streaming (STRATA_KV_AUTO_RESIDENT=0),
  omits --kv-grow and disables the MTP sidecar. Retain the verified sidecar files as part of the pack.
  A streamed 8,192-cell KV subset produced an overflow diagnostic at full window in testing.
  A stale profile or mismatched context must fail readiness before inference.
  Leave 6 GiB available to the OS. A 20 GiB cgroup includes file cache; container swap is disabled,
  but the host may still page out other processes. Monitor memory pressure as well as GPU temperature.

## Installation record

Use [the pinned manifest](compact.manifest.json) as the source of truth for the seven input
files. Source: [strata-engine/Qwen4-35B-A3B-Strata, revision 7075570a](https://huggingface.co/strata-engine/Qwen4-35B-A3B-Strata/tree/7075570aadec5c33168c9295521d032bc2b83c48).
Only the Compact v3, Q4 PLE, MTP and tokenizer files in the manifest are needed.
Keep the engine release and model revision separate:

- [Strata control 0.1.90](https://github.com/Niko1221/Strata/releases/download/v0.2.38/strata-control-0.1.90-linux-x86_64.tar.gz), SHA-256 `811e0df9a549e74b2dcc5f3e906e72f6a3fe67b11c00a294a4c4900fd157e664`.
- [Strata q4-lite 0.1.89, Linux x86_64 CUDA 12](https://github.com/Niko1221/Strata/releases/download/v0.2.37/strata-q4-lite-0.1.89-linux-x86_64-cuda-cuda12.tar.gz), SHA-256 `9c149d303920f76c4f6bb6a982fd46787a8953e51d5d6ed1d6692a8e5af4b1b4`.
  The bundled component verifier checks the signed manifest and all engine files.

In the B1 data root (default `/srv/b1-ai-hub`), use root-owned `data/strata/ctl` and
`data/strata/eng` for the extracted packages. The bridge runs as uid/gid 999.
Provision a separate random secret of at least 32 bytes in `data/strata/private/strata_token`
(root:999, 0440). The bridge needs read-only access to the release, token,
`models/runtime-views/strata` and `data/strata/prepared`.
Only the offline conversion should run with write access to the prepared folder.

1. Verify all manifest hashes and sizes. Import into the Hub's content-addressed `models/blobs`
   without replacing existing blobs. Call `app.model_lifecycle.create_runtime_views` from the
   matching Hub image with a **single filesystem mount** for `models`, to allow hard links.
   A separate mount per subdirectory can force full copies. Never fabricate a view marker.
2. Run `/opt/strata/control/python/bin/python3 -B /app/prepare.py` in the Strata image with
   the same read-only input paths as [the Compose overlay](../../compose.production-strata.yaml),
   a writable `/prepared`, temporary `/tmp` and no network or GPU. Keep paths identical at
   inference time; converted files reference the runtime view. The conversion validates all
   inputs, builds the dense GGUF, expert index, tokenizer and MTP pack, then publishes the profile.
3. Back up Hub and WebUI state and ensure both schedulers are idle. In `COMPOSE_FILE`,
   keep the regular production files, then
   [the GPU pair overlay](../../compose.production-gpu-pair.yaml) with the Hub and UI images.
   [The Strata overlay](../../compose.production-strata.yaml) goes last. The GPU pair works
   on its own when the model is not yet installed.
   Check `docker compose config --quiet`, and activate just `strata`,
   `control-plane` and `control-center`. Use the administrator's install endpoint with
   this manifest, explicit confirmation and no automatic smoke inference. Check the alias,
   runtime and context fields in `/v1/models` before exposing it as an Open WebUI base model.
   The host label is computed by WebUI; do not enter it into the saved model name.
4. Verify `/readyz`, `/admin/scheduler/reconciliation`, the device lease map, model inventory
   and the matching `/admin/runtimes` health. Use the normal authenticated Control Center.
   A failed rollout before registration is reversible by removing **only** the Strata overlay
   and recreating the Hub with the GPU-pair configuration. If registered, disable the alias
   and drain it first. Retain the checked source files and backups until recovery is verified.

## Reproduce the single-model check

Run from the project directory. Make sure that B1 is idle and that no Strata process is resident
for case 0. Check runtime state and GPU usage; if needed, unload **Strata only** from Control Center
after confirming no active client. Do not clear the system page cache. Do not run any other models
as a control. The sampler reads B1's GPU 0 and the Compose container's cgroup v2 on this host.

```bash
umask 077
set -o pipefail
set -o noclobber
mkdir results  # use a new name per run
python3 -Bu services/strata/sample.py > results/compact-samples.jsonl
```

In a second terminal, use the same working directory. Pick a fresh output directory for each run
to preserve earlier results. Stop the sampler after the command completes with Ctrl-C in the first terminal.

```bash
umask 077
set -o pipefail
set -o noclobber
docker compose exec -T open-webui python -Bu - < services/strata/measure.py > results/compact-run.jsonl
python3 -B services/strata/report.py results/compact-run.jsonl results/compact-samples.jsonl
```

All ten streams use the configured Open WebUI service key and the normal Hub route.
This measures server-side delivery to a client inside the WebUI container, not browser rendering,
LAN latency, UI title generation or conversation compaction. No external judge, web tools or
other model is requested. Prompt sizing uses the context endpoint outside the timed interval;
normal checks during inference are included. Each run uses four distinct short prompts (first +
three warm), three at ~3,900 tokens and three at ~7,744, with an output limit of 128 and
temperature zero. These short and mid-size inputs remain comparable to historical runs; they are
not the window boundary. The harness requires an active 32,768-token profile. For a full-window
check use the exact-measurement endpoint first (e.g. 32,384 input tokens with 128 output).
Prompts differ from the start to limit cache reuse. Long prompts are synthetic notes, not a quality
test or a real conversation. The JSON report records counters and prompt hashes, not the content.

- `ttft_s` is time to first nonblank text, including queueing, startup and prefill.
  `acquired_s` is when the Hub announced that B1 was acquired. `e2e_tps` includes those
  costs; `engine.predicted_per_second` comes directly from Strata's final SSE chunk.
- Approximate memory peaks come from 500 ms samples. GPU numbers are whole-device counters.
  File-backed cache and anonymous RAM are reported separately. The first sampler line identifies
  the CPU, GPU, driver, runtime image, installed revision, engine and profile. Configured MTP
  mode is off; suffix lookup can still produce nonzero draft counters. Check the actual runtime log.
  Read the warnings before reusing a run. A restart, mixed sample files, wrong model revision or
  missing memory counters requires a fresh measurement; do not concatenate or trim sample files.
- For a diagnostic subset only, add e.g. `--cases 0 4 7` after the Python `-`.
  The report deliberately rejects incomplete runs. Unit tests for aggregation run with
  `python3 -B services/strata/test_report.py`. Both `test_bridge.py` and `test_measure.py` use
  mock HTTP transports. Run in the Strata image with this directory mounted read-only
  (including `measure.py`), its baked-in `/app/context_budget.py` on PYTHONPATH and no network.
- On failed launch inspect the container's temporary `/tmp/strata-startup.log` and
  `/tmp/strata.log` locally. Treat server logs as private. Check the actual release and
  resource headroom before retrying. Do not send private tokens to the native server.
