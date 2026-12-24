"""Offline startup/rollback drill, never import this in production."""
import os
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import httpx
import uvicorn
from app import main, database as db, executor, gpu_devices as devices, wangp
from artifact_server.main import app as artifact_app
from deploy.wangp import wangp_profile as profile


def confined():
    s = main.settings
    if not (__debug__ and s.database_url == "postgresql+asyncpg://lab@127.0.0.1:5432/wangp_rehearsal"
            and s.redis_url == "redis://127.0.0.1:6379/9" and s.artifact_root == "/tmp/artifacts"
            and s.lan_p40_media_url == "https://127.0.0.1:9443"
            and s.artifact_base_url == "http://127.0.0.1:8009" and s.model_catalog_dir == "/lab/model-catalog"
            and not s.dev_auth_bypass and set(os.listdir("/sys/class/net")) == {"lo"}):
        raise SystemExit("NOT a disposable WAN lab")
    return s


async def register(api, policy, workflow):
    alias = workflow["model_alias"]
    path = "/admin/models/aliases/" + alias + "/policy"
    before = await db.get_workflow(alias, wangp.VERSION, include_unpublished=True)
    if before and before["status"] == "published":
        raise RuntimeError("fresh lab required")
    (await api.put(path, json=policy)).raise_for_status()
    for verb in ("validate", "published"):
        result = (await api.post("/workflows/v1/" + verb, json={"workflow":workflow})).raise_for_status().json()
        assert result["publishable"] and result["execution_summary"]["selected_runtime"] == wangp.RUNTIME
    print("ok validate, private policy, publication", flush=True)


async def revoke(api, policy, alias):
    path = "/admin/models/aliases/" + alias + "/policy"
    (await api.put(path, json={**policy, "enabled": False})).raise_for_status()
    result = (await api.delete("/workflows/v1/published/" + alias + "/versions/" + wangp.VERSION)).raise_for_status()
    assert result.json()["status"] == "unpublished"
    assert not await db.get_workflow(alias, wangp.VERSION)

async def exercise(api, on):
    assert (await api.get("/healthz")).status_code == 200
    runner, = [r for r in main.job_runners if isinstance(r, executor.GpuJobRunner) and r.device_group == devices.P40]
    assert (wangp.RUNTIME in runner.runtime_names) == on
    assert (wangp.RUNTIME in main.runtime_registry_snapshot().adapters) == on
    assert (wangp.RUNTIME in main.scheduler_runtime_urls()) == on
    assert runner.lease_ttl_seconds == 300
    assert (await api.get("/v1/media/wangp/")).status_code == (200 if on else 404)
    print("ok startup; enabled =", on, "P40 TTL", runner.lease_ttl_seconds, flush=True)
    if not on:
        return
    # Explicit, lab-only runner option. At most one physical GPU qualification
    # per outer maintenance lease. No production service imports this file.
    mode = os.getenv("WANGP_TEST_SINGLE_MODE")
    if mode:
        assert mode in profile.ALIASES
        assert Path("/proof").is_dir()
        await exercise_mode(api, mode)
    else:
        for mode in profile.ALIASES:
            await exercise_mode(api, mode)


async def exercise_mode(api, mode):
    wf=profile.workflow(mode)
    alias=wf["model_alias"]
    policy=dict(modality="video",preferred_runtime=wangp.RUNTIME,enabled=True,status="installed",
                visibility_roles=profile.ROLES,idle_timeout_seconds=60,notes="Private B1 qualification")
    issued = Path("/verified-registration") / mode
    if os.getenv("WANGP_TEST_SINGLE_MODE") or issued.is_dir():
        assert issued.is_dir()
        assert json.loads((issued/"workflow.json").read_text()) == {"workflow":wf}
        policy = json.loads((issued/"policy.json").read_text())
        assert policy["enabled"] and policy["preferred_runtime"] == wangp.RUNTIME
        assert json.loads((issued/"disable.json").read_text()) == {**policy, "enabled": False}
        filename = f"b1-wangp-wan22-{mode}-quality.manifest.json"
        assert (issued/filename).read_bytes() == (Path("/lab/model-catalog/seed")/filename).read_bytes()
        print("verified exact registration", mode, flush=True)
    await register(api, policy, wf)
    params = dict(wf["presets"][0]["values"])
    if mode == "i2v":
        upload = await api.post("/v1/media/uploads",content=Path("/lab-cup.png").read_bytes(),
            headers={"Content-Type":"image/png","X-B1-Field":"source_image","X-B1-Filename":"source.png"})
        params["source_image"] = upload.raise_for_status().json()["input"]["id"]
    body={"modality":"video","operation":wf["operation"],"model":alias,"input":params}
    wrong = "text-to-video" if mode == "i2v" else "image-to-video"
    assert (await api.post("/v1/media/jobs",json={**body,"operation":wrong})).status_code==422
    assert (await api.post("/v1/media/jobs",json={**body,"input":{**body["input"],"frames":81}})).status_code==422
    job=(await api.post("/v1/media/jobs",json=body)).raise_for_status().json()
    route="/v1/media/jobs/"+job["id"]
    stages=[]
    for _ in range(1500 if os.getenv("WANGP_TEST_SINGLE_MODE") else 180):
        row=await db.get_job(job["id"])
        stage=(row["stage"],row["progress"])
        if not stages or stages[-1]!=stage:
            print("stage",*stage,flush=True)
            assert not stages or stages[-1][1]<=stage[1]
            stages.append(stage)
        if row["state"] in main.TERMINAL_JOB_STATES:
            break
        assert all(not t.done() for t in main.job_runner_tasks)
        await asyncio.sleep(.5)
    assert row["state"]=="completed",row.get("failure_message")
    artifact,=(await api.get(route+"/artifacts")).raise_for_status().json()["artifacts"]
    await revoke(api,policy,alias)
    assert (await api.post("/v1/media/jobs",json=body)).status_code in (403,404,409,422,424)
    clip=(await api.get(artifact["url"])).raise_for_status().content
    assert hashlib.sha256(clip).hexdigest()==artifact["sha256"]
    if os.getenv("WANGP_TEST_SINGLE_MODE"):
        assert artifact["wangp"]["solver"] == "unipc"
        assert artifact["wangp"]["fp32_video_sdpa"] == 160
        print("artifact",artifact["sha256"],artifact["wangp"],flush=True)
        with Path("/proof/output.mp4").open("xb") as target:
            target.write(clip)
    # Postgres retains the previous owner and epoch for fencing. Release expires
    # that row and removes the Redis entry; test real handoff as well.
    pg=await db.get_scheduler_owner(devices.P40)
    assert pg["lease_expires_at"]<=datetime.now(timezone.utc)
    assert pg["redis_lease"]["reachable"] and not pg["redis_lease"]["owner"]
    next_owner=devices.LeaseOwner.for_runtime("after-rollback","lan-qwen-worker")
    take=await db.acquire_scheduler_owner(next_owner,90)
    assert take["acquired"] and take["epoch"]>pg["epoch"]
    assert (await db.release_scheduler_owner(next_owner,expected_epoch=take["epoch"]))["released"]
    print("ok background runner, lease release, rollback, protected artifact",artifact["sha256"],flush=True)


async def run():
    s=confined()
    Path(s.artifact_root).mkdir(exist_ok=True)
    db.configure_engine(s.database_url)
    await db.init_schema()
    await db.upsert_runtime_state(dict(runtime="lan-p40-media", status="idle", stage="idle"))
    await db.engine.dispose()
    server=uvicorn.Server(uvicorn.Config(artifact_app,host="127.0.0.1",port=8009,log_level="warning"))
    artifact=asyncio.create_task(server.serve())
    try:
        async with main.app.router.lifespan_context(main.app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app),
                base_url="https://test.local",headers={"Authorization":"Bearer "+s.admin_bootstrap_key}) as api:
                await exercise(api,s.lan_p40_wangp_enabled)
    finally:
        server.should_exit=True
        await asyncio.wait_for(artifact,5)
        await db.engine.dispose()
    print("ok normal shutdown",flush=True)


if __name__=="__main__":
    asyncio.run(run())
