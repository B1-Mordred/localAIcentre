# Bienenelfe 1.1 on B1 (Open WebUI)

Open WebUI default for new chats: `bienenelfe-1-1-75b-32k`.
The saved base-model name is **Bienenelfe 1.1 75B · IQ2_XS · 32K**.
Open WebUI adds `[B1]` at display time. This is a text model, not a vision model.
There is no change to the API's `chat-default` alias, pinned items, existing chats,
title helper (`chat-fast`), Qwen4 Compact, or the remote worker.

## Runtime contract

- [Manifest](bienenelfe.manifest.json): Aleph Alpha, 75B, IQ2_XS GSQ-RCO
  2.25 bpw. The published revision, GGUF name, 21,336,904,128-byte size and
  SHA-256 are pinned there. The engine is the tested B1 llama.cpp build
  `d7461c9a3` with CUDA, CPU expert offload and 896 MiB of expert cache.
- One slot, 32,768 tokens shared between input and output, F16 KV,
  no context shifting. The Hub measures the actual template with the model's
  tokenizer. Absent an output cap, it reserves 8,192 tokens plus a 256-token
  margin, leaving 24,320 for input. Context compaction may begin above 23,592.
  Normal chats default to low reasoning. Requests below 512 output tokens
  default to no reasoning unless explicitly enabled. Summaries can turn it off.
- The [overlay](../../compose.production-bienenelfe.yaml) adds only a private
  internal network and a dedicated bearer credential shared with the Hub.
  No host port. Native llama-server binds to loopback inside the container.
  The service runs as UID 999, read-only, with a 22 GiB memory ceiling and
  no container swap. `/readyz` checks availability without loading the model.
- Inference must enter through the Hub. This runtime participates in the
  `b1-gpu` lease alongside Strata, LocalAI and local media. It never uses the
  P40 lease. The idle grace period on B1 is 300 seconds; a local peer can
  request an earlier unload. Do not start a parallel standalone lab process.

## Deployment and restoration

Use the repository root. Start with verified backups and both GPU queues idle.
Keep model binaries, licenses, secrets and database snapshots out of Git.

1. For a fresh install, verify the release manifest against the staged file.
   Use the Hub content store under `/srv/b1-ai-hub/models/blobs/<sha256>`
   and the matching Hub's `app.model_lifecycle.create_runtime_views` with a
   **single** models mount so that the runtime view can use a hard link.
   Do not replace an existing blob or fabricate a view marker. Verify the
   blob and GGUF in the runtime view are the same inode.
2. Stage the verified B1 engine files, shared libraries and licenses under
   `/srv/b1-ai-hub/data/bienenelfe` with root-owned `bin` and `runtime-cuda`.
   Use `sudo python3 -B services/bienenelfe/provision_token.py` once the
   root-owned directory exists. This provisions only the runtime credential;
   it never replaces an existing secret or reports its value.
3. The deployment uses local, digest-pinned images. For a new release, build
   the Hub with the regular control-plane Dockerfile, or apply the small
   [release layer](Dockerfile.hub) to the specified prior image. Build the
   bridge with the shared context helper using the named build context below.
   Tag **new** builds separately and pin their resulting digests in the overlay.

   ```sh
   docker build --network=none --pull=false -t b1-ai-hub/control-plane:bee-candidate -f services/bienenelfe/Dockerfile.hub services/control-plane
   docker build --network=none --pull=false --build-context b1_context_common=services/control-plane/app -t b1-ai-hub/bienenelfe:candidate services/bienenelfe
   ```

4. Keep the existing Compose file list. Append
   `compose.production-bienenelfe.yaml` **after** the GPU-pair and Strata
   overlays, then run `docker compose config --quiet`. Activate only
   `bienenelfe` and `control-plane` with `docker compose up -d --wait --no-deps --no-build --pull never`
   followed by the service name(s). Check the Hub and both schedulers.
   Use the authenticated admin install plan and install endpoints for the
   manifest. The B1 release did not need any overrides. Confirm the new
   alias, host, 32K metadata, exact budget and a streaming reply via the
   configured Open WebUI provider before changing defaults.
5. Save an active base model with the name above, no parameters and
   `capabilities.vision=false`. Set `B1_OPEN_WEBUI_DEFAULT_MODELS` in
   `.env` to the alias. This deployment disables persistent config, so
   recreate only `open-webui` with the same Compose options. An existing
   user preference can take precedence: select the same alias as the
   personal default for the intended account. Do not edit historical chats.

**Rollback of the default only:** restore `mistral5-nano-mxfp4-eval` in the
account preference and in `B1_OPEN_WEBUI_DEFAULT_MODELS`, then recreate
`open-webui`. This leaves Bienenelfe available. For runtime rollback,
first drain and disable the alias, unload through the Hub, and retire the
catalog entry through the supported model lifecycle while the current Hub
still recognizes this runtime. Only then remove this overlay from the active
list and return to the previous Hub. Preserve weights, backups and other overlays.

## Checks

Run the protocol tests against the installed image without GPU, network,
model files or credentials:

```sh
docker run --rm --pull=never --network=none --read-only --cap-drop=ALL \
  --mount "type=bind,src=$PWD/services/bienenelfe/test_bridge.py,dst=/app/test_bridge.py,readonly" \
  --entrypoint python b1-ai-hub/bienenelfe:1.1-20261224-32k-1 -B -m unittest -q test_bridge
```

Also run the Hub's `test_gpu_devices`, `test_adapters`, `test_executor`,
`test_catalog`, runtime administration and Open WebUI wrapper tests. For live
checks, use a synthetic new chat. Verify the two B1 worker status events, visible
text, stream completion, no lingering device leases and eventual unload. Do not
record private messages, hidden reasoning, or service credentials.
