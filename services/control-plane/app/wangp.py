"""Private P40 WanGP jobs. No raw graphs, model path or arbitrary CLI parameter."""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import hashlib
from time import monotonic
from pathlib import Path
import re

import httpx

from . import database, gpu_devices, media_artifacts

RUNTIME = "lan-p40-wangp"
ALIAS = "wangp-wan22-i2v-quality"
TEXT = "wangp-wan22-t2v-quality"
MODES = {ALIAS: ("i2v", "image-to-video"), TEXT: ("t2v", "text-to-video")}
VERSION = "1.0.0"
CLIPS = {("384x256", 17), ("640x352", 33)}
WEB = Path("/opt/b1/wangp-web")


class RecoveryRequired(RuntimeError):
    """Unverified lease or teardown. Do not retry the job automatically."""


def ui_file(name):
    name = name or "index.html"
    if name not in {"index.html", "config.js", "studio.js", "theme.css", "LICENSE.txt"} and not re.fullmatch(
            r"assets/(?:svelte/)?[A-Za-z0-9._-]+\.(?:js|css|woff2?|ttf|svg|png|wasm)", name):
        return None
    try:
        path = (WEB / name).resolve(strict=True)
        if path.is_file() and path.is_relative_to(WEB):
            return path
    except (OSError, RuntimeError):
        pass
    return None


def validate(params, alias=ALIAS):
    fields = {"prompt", "resolution", "frames", "seed"}
    if alias == ALIAS:
        fields.add("source_image")
    if alias not in MODES or not isinstance(params, dict) or set(params) != fields:
        raise ValueError("WanGP expects only " + ", ".join(sorted(fields)))
    prompt = params["prompt"]
    if not (isinstance(prompt, str) and 1 <= len(prompt) <= 1500 and prompt.strip() and prompt.isprintable()
            and prompt.strip()[0].isalnum() and not set("{}[]<>|\\/@#$!;") & set(prompt)):
        raise ValueError("WanGP requires a single plain-text description (no templates, links or directives)")
    if (type(params["seed"]) is not int or not 0 <= params["seed"] < 2**31 or type(params["frames"]) is not int
            or not isinstance(params["resolution"], str) or (params["resolution"], params["frames"]) not in CLIPS):
        raise ValueError("Use a qualified WanGP resolution and frame count with a nonnegative 31-bit seed")


async def cooling(runner):
    """Return to the normal queue without touching GPU ownership or models."""
    snapshot = await runner.runtime_metrics(RUNTIME)
    devices = ((snapshot or {}).get("gpu") or {}).get("devices") or []
    if len(devices) != 1 or not isinstance(devices[0], dict):
        return False  # load and start gates still reject missing/invalid telemetry
    gpu = devices[0]
    return (gpu.get("name") == "Tesla P40" and gpu.get("power_limit_w") == 125
            and type(gpu.get("temperature_c")) is int and 45 < gpu["temperature_c"] < 88)


async def fence(owner, epoch):
    try:
        pg = await asyncio.wait_for(database.get_scheduler_owner(gpu_devices.P40), timeout=5)
        rd = (pg or {}).get("redis_lease")
    except Exception as exc:
        raise RecoveryRequired("WanGP: lost contact with the P40 scheduler") from exc
    if not (pg and rd and gpu_devices.group_of(owner) == gpu_devices.P40 and pg["id"] == "p40-gpu"
            and pg["owner"] == rd.get("owner") == owner and pg["epoch"] == rd.get("epoch") == epoch
            and rd.get("reachable") and (pg["lease_expires_at"] - datetime.now(timezone.utc)).total_seconds() > 55):
        raise RecoveryRequired("WanGP: no verifiable P40 lease")


def endpoint(runner):
    base = runner.runtime_urls.get(RUNTIME, "")
    if not base.startswith("https://") or not base.endswith("/wangp") or not runner.runtime_control_token:
        raise RuntimeError("WanGP runtime not configured")
    return httpx.AsyncClient(base_url=base + "/b1/jobs/", timeout=20,
                             headers={"Authorization": "Bearer " + runner.runtime_control_token},
                             **runner.runtime_httpx_kwargs(RUNTIME))


def settings(runner, job):
    payload = runner.request_input(job)
    alias = job["model_alias"]
    if (alias not in MODES or job["runtime"] != RUNTIME or job["operation"] != MODES[alias][1]
            or payload.get("workflow_id") != alias or payload.get("workflow_version") != VERSION):
        raise ValueError("WanGP requires a matching published video job")
    params = payload["parameters"]
    validate(params, alias)
    if alias == TEXT:
        return {"mode": "t2v", **params}
    image = params["source_image"]
    trusted = media_artifacts.staged_input_reference_for_upload_id(
        runner.artifact_root, owner_id=job["owner_id"], upload_id=image["id"])
    if trusted["sha256"] != image["sha256"] or trusted["bytes"] > 8 * 1024**2:
        raise ValueError("WanGP input changed or too large")
    data, mime, _ = media_artifacts.read_staged_input_bytes(runner.artifact_root, trusted)
    if mime != "image/png":
        raise ValueError("WanGP requires PNG")
    return {"mode": "i2v", **{k: v for k, v in params.items() if k != "source_image"},
            "image": base64.b64encode(data).decode("ascii")}


async def preview(runner, job):
    ident = job.get("native_prompt_id") or ""
    if job.get("runtime") != RUNTIME or job.get("state") != "running" or not ident.startswith("wangp-"):
        return None
    async with endpoint(runner) as client:
        reply = await client.post("preview", json={"job_id": job["id"], "epoch": int(ident[6:])})
        if reply.status_code == 200 and reply.headers.get("content-type") == "image/jpeg":
            return reply.content
    return None


async def run(runner, job):
    job_id = job["id"]
    epoch = job["_wangp_epoch"]
    params = settings(runner, job)
    fence_key = {"job_id": job_id, "epoch": epoch}
    previous, progress = None, 16
    cancelled = False
    accepted = False
    async with endpoint(runner) as client:
        await fence(runner.lease_owner, epoch)
        try:
            response = await client.post("start", json={**fence_key, "settings": params})
            if response.status_code != 202:
                reason = "worker refused job"
                if response.status_code in {422, 503}:
                    reason = response.json().get("reason") or reason
                raise RuntimeError(f"WanGP {response.status_code}: {reason}")
            accepted = True
            await database.update_job(job_id, stage="wangp_starting", native_prompt_id=f"wangp-{epoch}")
            deadline = monotonic() + 1800
            while monotonic() < deadline:
                await fence(runner.lease_owner, epoch)
                record = await database.get_job(job_id)
                if record and record["state"] in {"cancelling", "cancelled"}:
                    cancelled = True
                    break
                if not record or record["state"] != "running":
                    raise RuntimeError("WanGP: job is no longer running")
                status = (await client.post("heartbeat", json=fence_key)).raise_for_status().json()
                values = status.get("metrics") or {}
                if "peak_vram_mib" in values and "peak_host_bytes" in values:
                    await runner.record_peak_resources_from_metrics(job, {
                        "gpu": {"available": True, "devices": [{"memory_used_mib": values["peak_vram_mib"]}]},
                        "memory": {"available": True, "used_bytes": values["peak_host_bytes"]},
                    })
                if status["status"] == "completed":
                    clip = (await client.post("fetch", json=fence_key)).raise_for_status().content
                    if (hashlib.sha256(clip).hexdigest() != status["sha256"]
                            or media_artifacts.sniff_media_mime_type(clip) != "video/mp4"):
                        raise RuntimeError("WanGP: invalid artifact")
                    break
                if status["status"] != "running":
                    raise RuntimeError("WanGP: " + (status.get("reason") or "interrupted"))
                phase = status.get("phase", "loading")
                if phase == "inference" and status.get("steps") == 4:
                    phase += "_" + str(status["step"]) + "_of_4"
                progress = max(progress, min(97, int(status.get("progress", 0))))
                if previous != (phase, progress):
                    await database.update_job(job_id, stage="wangp_" + phase, progress=progress)
                    previous = phase, progress
                await asyncio.sleep(2)
            else:
                raise RuntimeError("WanGP: render deadline expired")

        finally:
            # Close by job AND acquisition, never a global interrupt. On loss of
            # transport keep the fence through the worker's orphan timeout.
            try:
                reply = await client.post("close", json=fence_key)
                if accepted or reply.status_code != 404:
                    reply.raise_for_status()
                    if "released_mib" not in reply.json()["metrics"]:
                        raise RuntimeError("WanGP: release not verified")
            except (httpx.HTTPError, RuntimeError, ValueError, KeyError, TypeError):
                await asyncio.sleep(65)
                raise RecoveryRequired("WanGP: remote stop could not be verified") from None
    if cancelled or await runner.cancel_if_requested(job_id):
        if cancelled:
            await runner.cancel_if_requested(job_id)
        return
    await fence(runner.lease_owner, epoch)
    await database.update_job(job_id, stage="wangp_saving", progress=98)
    artifact = media_artifacts.write_artifact_bytes(
        runner.artifact_root, namespace="wangp", job_id=job_id, index=0, content=clip,
        mime_type="video/mp4", source="wangp", metadata={"wangp": status["metrics"]})
    if not await runner.cancel_if_requested(job_id):
        await database.update_job(job_id, state="completed", stage="completed", progress=100, artifacts=[artifact])
