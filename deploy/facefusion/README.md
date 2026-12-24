# B1-managed FaceFusion

This image adds a fixed-function scheduler supervisor to the digest-pinned
official FaceFusion 3.8.3 CUDA image. The supervisor is the container PID 1 and
starts the unprivileged FaceFusion UI only while a valid B1 P40 lease is renewed.
It exposes no host port and accepts no caller-provided command.

Gradio listens on port 7860 on the service's isolated Docker network because
the authenticated Caddy gateway is a separate container. Docker publishes no
FaceFusion port; the B1 gateway is the only route to this listener.

The upstream ONNX assets are pre-fetched into a versioned B1 model view. The
view is mounted read-only at `/facefusion/.assets`; mutable uploads, jobs,
outputs, temporary files, and the general cache stay under `/data`. FaceFusion
3.8.3 also hard-codes a provider cache below `/facefusion/.caches`; Compose
supplies that path as a bounded 1 GiB UID-1000 tmpfs so the root filesystem and
model view remain read-only.

The B1 runtime patch limits the interactive execution-provider control to the
qualified CUDA provider and normalizes an empty or crafted selection back to
CUDA. It also marks exceptional jobs failed and reconciles a queued job whose
step was left `started` after an interruption. B1 and worker gateway logging
redacts the basename-bearing portion of Gradio file-serving URLs; operators
should still treat logs created before this repair as potentially sensitive.

The B1 build intentionally disables FaceFusion's `content_analyser`. No NSFW
classifier is advertised, downloaded, loaded, or executed, and image, video,
preview, and stream analysis entry points return immediately without blocking
or obscuring content. The compatibility entry points remain present because
the pinned upstream workflows and processor pre-checks import them. Existing
NSFW files in an older immutable asset view are unused and retained solely for
rollback; removing those files is not required to disable the filter.

Do not use `force-download --download-scope lite` as a minimal production
bootstrap: in FaceFusion 3.8.3 it also selects the optional, multi-gigabyte
celebrity Deep Swapper DFM collection. Populate a `.partial` staging tree from
the pinned standard UI/model selection, validate it against the versioned B1
catalog manifest, generate the inventory with `attest-assets.py`, make the tree
read-only, and rename the version directory to its final name atomically. The
original 3.8.3 standard view contains 76 files and 8,335,149,080 bytes; Deep
Swapper DFM files are intentionally excluded. That view does not include the
optional LivePortrait models required by Expression Restorer and Face Editor.

The current `facefusion-3.8.3-liveportrait-v1` view extends that unchanged baseline
with the six LivePortrait ONNX/hash pairs named by the pinned 3.8.3 processor
source: feature extractor, motion extractor, generator, eye retargeter, lip
retargeter, and stitcher. It has 88 files and 8,674,329,070 bytes. The additional
models are pinned to official `facefusion/models-3.0.0` Hugging Face revision
`728b9659bd9691bf32cbf7f61af478d94b7ba81e` and verified using byte counts,
upstream LFS SHA-256, and FaceFusion's native CRC32 hash sidecars. LivePortrait is
MIT-licensed according to the pinned FaceFusion model metadata; other bundled
models retain their existing licenses and restrictions.

Reproduce this additive publication on the worker with:

```bash
sudo python3 /opt/b1-p40-worker/deploy/facefusion/provision-liveportrait.py \
  /srv/b1-p40-worker/models/media/versions/facefusion-3.8.3 \
  /srv/b1-p40-worker/models/media/versions/facefusion-3.8.3-liveportrait-v1
```

The provisioner verifies every baseline asset before hard-linking immutable
files into a separate staging tree, downloads only these six additional pairs
through `.partial` files, writes an attestation, and atomically publishes a
read-only tree. Existing model views are never overwritten. An interrupted
download can be retried with the same command; a published version is verified
rather than replaced. Compose selects the version through
`B1_P40_FACEFUSION_ASSET_VERSION`, defaulting to `facefusion-3.8.3-liveportrait-v1`.
Recreate only `facefusion-worker`, and only when no user job is running.

For rollback, restore the backed-up seed catalog manifest on B1, refresh its
catalog, set `B1_P40_FACEFUSION_ASSET_VERSION=facefusion-3.8.3`, and recreate only
the suspended FaceFusion service. Keep both asset versions; neither an image
rebuild nor a model re-download nor a power-limit change is required.

## Operator access and lifecycle

Open `https://facefusion.ai.b1.germering/` with an existing B1 administrator
account, or use the FaceFusion tile in Command Centre. B1 acquires the shared
`p40-gpu` lease before starting the application. Browser activity can renew an
idle session. During a render B1 also checks authenticated progress every 20 s
without browser credentials. Only the matching live owner and lease epoch can
renew the running child. A duplicate Start renews rather than recovering VRAM.
Renewal cannot start a child or reclaim a lost lease. With no browser activity
and no ongoing render, the last lease expires within 300 s. Explicit Stop cancels
work. Do not start the child manually.

The child sends job start/end and advancing frame counts as activity signals
on a private inherited datagram socket, not via a second network service.
Status includes `render.active`, `render.progress_age_seconds` and `render.stalled`
only on the authenticated runtime route. The supervisor stops a stuck job after
900 s without progress, including a long processing stage without frame updates.
An outage longer than the remaining lease still stops work. Reconnecting does
not restore a lost Gradio browser view; look in the persistent output directory.
The default is `/data/output` on the existing data bind mount. The UI copies
the finished file into its own Gradio cache for preview. Keep disk space for
both copies. Explicitly choosing a temporary path bypasses persistence.

### Reader and control capacity (worker 0.3.1)

The worker still has a 1,024-task limit. Each raw video reader requests four
decoder threads, two filter threads and one raw output thread. FFmpeg may
use additional helper threads. Two readers at most (single frame and window)
share the current video. A change of target closes reader pipes, waits for
the children and clears their frame stores, never the active render writer.
These limits also apply to input frames consumed by memory-mode rendering.
The output encoder is unchanged.

The worker checks its private cgroup before starting a reader or seeking:
allow 32 tasks for a reader and keep 128 for other work. This is an admission
check, not a hard partition. If other activity still prevents a new HTTP
handler thread, the supervisor logs `facefusion_control_thread_pressure` and
handles control requests inline. Media requests on this fallback get HTTP
503. Check `pids.current` and `pids.events` under /sys/fs/cgroup in the worker.
Do not increase the PID limit as a substitute for reaping readers.

### Video Library and uploads

Open [Video Library](https://facefusion.ai.b1.germering/b1/facefusion/library)
from the launcher or editor with a B1 administrator account. No GPU start is
necessary. The list refreshes every 15 seconds while visible. Renders are
regular media files in `/data/output`; Uploads shows media in Gradio's hashed
upload directories, excluding known job output copies and generated previews.
Names shared with previews can be omitted unless a job references them.
Preview uses the original codec; download the original if the browser cannot
decode it. Downloads support single HTTP byte ranges and ETags.

Select one or more files, then **Move to bin**. This moves the originals to
`/data/.b1-trash` on the same volume; it does not free space. Restore never
overwrites a file. **Delete permanently** in Recycle bin needs confirmation
and cannot be undone. There is no auto-purge. Cached previews, backup copies
and job records are separate and are not deleted. Renaming or deleting an
upload can break replay of a historical job. Queued and draft references are
protected. Writes pause while rendering. To change uploads, wait for the job
to finish and end the FaceFusion editor session on the launcher.

The worker exposes fixed media operations under its existing authenticated
`/b1/media/` API. B1 requires an administrator and checks the CSRF token for
browser writes. The worker resolves opaque file IDs afresh, runs file access
as the existing media UID and takes an exclusive nonblocking render lock
before a change. The library never starts or extends an editor session.

### Runtime inspection

Inspect only this runtime on the P40 worker with:

```bash
docker compose -f /opt/b1-p40-worker/compose.yaml -p b1-p40-worker ps facefusion-worker
docker compose -f /opt/b1-p40-worker/compose.yaml -p b1-p40-worker logs --tail=200 facefusion-worker
```

The fixed child command is:

```text
python /facefusion/facefusion.py run --execution-providers cuda --ui-layouts default --temp-path /data/temp --jobs-path /data/jobs --output-path /data/output --video-memory-strategy strict
```

The Gradio and supervisor ports are private Docker-network listeners. No
FaceFusion port is bound on the host or directly exposed to the LAN.
