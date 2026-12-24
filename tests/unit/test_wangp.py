from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone, timedelta
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "control-plane"))

from app import adapters, catalog, database, executor, gpu_devices, main, media_artifacts, wangp, workflows
from app.auth import AuthContext, Role
from deploy.wangp import wangp_profile as profile


def run_test(coro):
    return asyncio.run(coro)


class WanGPTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.alias = profile.ALIAS
        self.runtime = profile.RUNTIME
        self.params = dict(profile.workflow()["presets"][0]["values"])
        self.job = "job_" + "a" * 32
        self.png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        self.owner = gpu_devices.LeaseOwner.for_runtime("test", wangp.RUNTIME)

    def test_device_and_manifest(self):
        self.assertEqual(gpu_devices.group_of(self.owner), gpu_devices.P40)
        self.assertNotIn(profile.RUNTIME, gpu_devices.peers("strata"))
        self.assertIn(profile.RUNTIME, gpu_devices.peers("lan-qwen-worker"))
        model = catalog.parse_manifest_payload(profile.manifest())
        self.assertEqual(model.preferred_runtime, self.runtime)
        self.assertEqual(len(model.files), 6)
        wf = workflows.parse_workflow(profile.workflow())
        self.assertEqual(wf.backend_policy, "non-comfy-only")
        self.assertEqual(wf.workflow_json, {})
        self.assertTrue(workflows.workflow_requires_gpu_lease(wf.to_dict(), [self.runtime], self.runtime))
        self.assertEqual(wangp.CLIPS, {(p[2], p[3]) for p in profile.PRESETS})

    def test_published_workflow_uses_only_private_wangp_adapter(self):
        opts = dict(localai_url="", comfyui_url="", voicebox_url="", audio_cpu_url="", allow_external=False,
                    lan_p40_media_url="https://p40.test:9443", lan_p40_media_hostname="p40.test",
                    lan_p40_media_allowed_cidrs=("192.168.10.0/24",), lan_p40_media_tls_ca_file="/test/cert")
        with patch.object(adapters, "resolve_hostname_addresses", return_value=["192.168.10.7"]):
            self.assertNotIn(self.runtime, adapters.build_runtime_registry(**opts, lan_p40_media_api_key="test").adapters)
            opts["lan_p40_wangp_enabled"] = True
            self.assertFalse(adapters.build_runtime_registry(**opts).adapters[self.runtime].configured)
            registry = adapters.build_runtime_registry(**opts, lan_p40_media_api_key="test")
            runtime = registry.adapters[self.runtime]
            self.assertTrue(runtime.configured and runtime.private_lan)
            self.assertNotIn("api_key", runtime.public_dict())
            self.assertEqual(runtime.request_headers(), {"Authorization":"Bearer test"})
            policy = dict(alias=self.alias, modality="video", enabled=True, preferred_runtime=self.runtime,
                          status="installed", idle_timeout_seconds=60, visibility_roles=profile.ROLES, notes="test")
            models = catalog.load_catalog(ROOT / "model-catalog", main.resource_policy(),
                                          extra_manifests=[profile.manifest()], alias_policies=[policy])
            wf = workflows.parse_workflow(profile.workflow())
            resolved = registry.resolve(models.require_alias(self.alias), wf.operation)
            self.assertEqual(resolved.runtime, self.runtime)
            self.assertTrue(resolved.requires_gpu)
            main.enforce_workflow_backend_policy(wf.to_dict(), resolved)
            result = workflows.workflow_record(wf, models.model_or_alias_record, set(registry.adapters),
                                                lambda *_: None)
            self.assertTrue(result["publishable"])
            self.assertEqual(result["execution_summary"]["selected_runtime"], self.runtime)
            models = catalog.load_catalog(ROOT / "model-catalog", main.resource_policy(),
                                          extra_manifests=[profile.manifest("t2v")],
                                          alias_policies=[dict(policy, alias=wangp.TEXT)])
            text = registry.resolve(models.require_alias(wangp.TEXT), profile.workflow("t2v")["operation"])
            self.assertTrue(text.requires_gpu)
            self.assertEqual(text.runtime, self.runtime)

    def test_validate_reference_and_recheck_owner(self):
        params = dict(self.params)
        ref = media_artifacts.write_staged_input_bytes(self.root, owner_id="creator", field_name="source_image",
                                                       content=self.png, declared_mime_type="image/png")
        params["source_image"] = dict(ref, path="inputs/someone/else")
        submitted = main.MediaJobCreate(model=self.alias, modality="video", operation="image-to-video", input=params)
        with patch.object(main, "settings", SimpleNamespace(artifact_root=self.root)):
            resolved = main.prepare_wangp_request(SimpleNamespace(subject_id="creator"), submitted)
            trusted = media_artifacts.staged_input_reference_for_upload_id(
                self.root, owner_id="creator", upload_id=ref["id"])
            self.assertEqual(resolved.input["parameters"]["source_image"], trusted)
            with self.assertRaises(main.HTTPException):
                main.prepare_wangp_request(SimpleNamespace(subject_id="different"), submitted)
        workflows.validate_workflow_job_request(profile.workflow(), resolved.model_dump())
        runner = executor.GpuJobRunner(self.root, device_group=gpu_devices.P40)
        job = dict(model_alias=self.alias, runtime=self.runtime, operation="image-to-video",
                   request_params={"input": resolved.input}, owner_id="creator")
        self.assertEqual(base64.b64decode(wangp.settings(runner, job)["image"]), self.png)
        with self.assertRaises((ValueError, FileNotFoundError)):
            wangp.settings(runner, dict(job, owner_id="unrelated"))

    def test_queued_identity_and_idempotent_replay(self):
        auth = AuthContext(subject_id="creator", role=Role.CREATOR,
                           scopes=frozenset({"jobs:read", "jobs:write", "workflows:read"}))
        uploaded = media_artifacts.write_staged_input_bytes(self.root, owner_id=auth.subject_id,
            field_name="source_image", content=self.png, declared_mime_type="image/png")
        res = SimpleNamespace(runtime=self.runtime, resolved_model_version="b1-" + self.alias + "@1.0.0")
        wf = dict(manifest=profile.workflow(), status="published", dependency_status={"ready": True},
                  created_at=None, updated_at=None)
        settings = SimpleNamespace(artifact_root=self.root, upload_max_bytes=8 << 20, service_name="test",
                                   lan_p40_wangp_enabled=True)
        rows = {}

        async def insert(row):
            self.assertFalse(rows)
            rows[row["id"]] = row
            return row

        async def update(job_id, **kwargs):
            rows[job_id].update(kwargs)
            return rows[job_id]

        async def submit(seed=245):
            params = {**self.params, "source_image": uploaded["id"], "seed": seed}
            body = main.MediaJobCreate(model=self.alias, modality="video", operation="image-to-video", input=params)
            return await main.media_job_create(body, "wangp_test_key", None, None)

        fake = SimpleNamespace(get_job_by_idempotency_key=AsyncMock(side_effect=lambda *_: next(iter(rows.values()), None)),
                               get_workflow=AsyncMock(return_value=wf), insert_job=insert, update_job=update)
        with patch.multiple(main, settings=settings, database=fake, authenticate=AsyncMock(return_value=auth),
                            resolve_catalog_alias_for_auth=lambda *_, **kw: res, require_not_in_maintenance=lambda *_: None,
                            enforce_queue_admission=AsyncMock(), enforce_artifact_storage_headroom=lambda *_: None):
            first = run_test(submit())
            self.assertEqual(first["state"], "queued")
            self.assertEqual(first["runtime"], self.runtime)
            self.assertEqual(first["id"], run_test(submit())["id"])
            with self.assertRaises(main.HTTPException) as raised:
                run_test(submit(246))
            self.assertEqual(raised.exception.status_code, 409)
            runner = executor.GpuJobRunner(self.root, device_group=gpu_devices.P40)
            self.assertEqual(wangp.settings(runner, rows[first["id"]])["image"], base64.b64encode(self.png).decode())

    def test_inference_only_route_cannot_queue_private_video(self):
        auth = AuthContext(subject_id="creator", role=Role.CREATOR, scopes=frozenset({"inference:write"}))
        create = AsyncMock()
        with patch.multiple(main, authenticate=AsyncMock(return_value=auth), require_not_in_maintenance=lambda *_: None,
                            media_image_input_from_request=AsyncMock(return_value={"model": self.alias}),
                            resolve_catalog_alias_for_auth=lambda *_a, **_kw: SimpleNamespace(runtime=self.runtime),
                            create_job_record=create):
            with self.assertRaises(main.HTTPException) as raised:
                run_test(main.image_to_video(None, None, None))
            self.assertEqual(raised.exception.status_code, 422)
            with self.assertRaises(main.HTTPException) as raised:
                run_test(main.video_generations({"model": wangp.TEXT}, None, None))
        self.assertEqual(raised.exception.status_code, 422)
        create.assert_not_awaited()

    def test_text_profile_and_typed_payload(self):
        auth = AuthContext(subject_id="creator", role=Role.CREATOR, scopes=frozenset({"jobs:write"}))
        wf = profile.workflow("t2v")
        self.assertEqual(wf["model_alias"], wangp.TEXT)
        self.assertEqual(wf["operation"], "text-to-video")
        self.assertNotIn("source_image", wf["input_schema"]["properties"])
        self.assertEqual(len(catalog.parse_manifest_payload(profile.manifest("t2v")).files), 6)
        self.assertEqual(workflows.parse_workflow(wf).model_alias, wangp.TEXT)
        body = main.MediaJobCreate(model=wangp.TEXT, modality="video", operation=wf["operation"], input=self.params)
        payload = main.prepare_wangp_request(auth, body).input
        job = dict(model_alias=wangp.TEXT, runtime=self.runtime, operation=wf["operation"])
        runner = SimpleNamespace(request_input=lambda _: payload)
        self.assertEqual(wangp.settings(runner, job), dict(self.params, mode="t2v"))
        with self.assertRaises(ValueError):
            wangp.settings(runner, dict(job, model_alias=self.alias))
        for change in ({"operation":"image-to-video"}, {"model":self.alias},
                       {"input":dict(self.params, source_image="unexpected")},
                       {"input":dict(payload, workflow_id=self.alias)}):
            with self.assertRaises(main.HTTPException):
                main.prepare_wangp_request(auth, body.model_copy(update=change))

    def test_unavailable_adapter_does_not_queue(self):
        auth = AuthContext(subject_id="creator", role=Role.CREATOR, scopes=frozenset({"jobs:read", "jobs:write"}))
        body = main.MediaJobCreate(model=self.alias, modality="video", operation="image-to-video",
                                   input={**self.params, "source_image": "upload"})
        with patch.multiple(main, authenticate=AsyncMock(return_value=auth),
                            settings=SimpleNamespace(lan_p40_wangp_enabled=False),
                            require_not_in_maintenance=lambda *_: None):
            with self.assertRaises(main.HTTPException) as raised:
                run_test(main.media_job_create(body, None, None, None))
        self.assertEqual(raised.exception.status_code, 404)

    def test_strict_settings(self):
        for item in ({"frames": 81}, {"seed": True}, {"prompt": "Hi\n!loop 25"}, {"prompt": "Hi [model]"},
                     {"cli": "--download"}, {"prompt": "Test {{name}}"}, {"resolution": "4k"}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                wangp.validate({**self.params, "source_image": "upload", **item})

    def test_refusal_cannot_close_a_different_job(self):
        requests = []
        job = {"id": self.job, "_wangp_epoch": 28}
        runner = SimpleNamespace(lease_owner=self.owner)

        def fake(request):
            requests.append(request.url.path)
            if request.url.path == "/start":
                return httpx.Response(409, json={"reason": "busy_or_stale"})
            return httpx.Response(404, json={"reason": "unknown_job"})

        with patch.object(wangp, "settings", return_value={}), patch.object(wangp, "fence", AsyncMock()), \
                patch.object(wangp, "endpoint", return_value=httpx.AsyncClient(
                    base_url="https://invalid/", transport=httpx.MockTransport(fake))):
            with self.assertRaisesRegex(RuntimeError, "409"):
                run_test(wangp.run(runner, job))
        self.assertEqual(requests, ["/start", "/close"])

    def test_hot_start_waits_before_lease(self):
        runner = executor.GpuJobRunner(self.root, device_group=gpu_devices.P40,
                                       runtime_urls={self.runtime: "https://p40.test/wangp"})
        device = dict(name="Tesla P40", temperature_c=79, power_limit_w=125)
        runner.runtime_metrics = AsyncMock(return_value={"gpu":{"devices":[device]}})
        runner.run_leased_job = AsyncMock()
        runner.interactive_waiter_pending = AsyncMock(return_value=False)
        runner.unload_expired_idle_runtime = AsyncMock(return_value=False)
        job = dict(id=self.job, runtime=self.runtime)
        with patch.object(database, "claim_next_job", AsyncMock(side_effect=[job, None])) as claim, \
                patch.object(database, "mark_wangp_cooling", AsyncMock()) as defer:
            self.assertFalse(run_test(runner.run_once()))
            self.assertFalse(run_test(runner.run_once()))
            runner.run_leased_job.assert_not_awaited()
            defer.assert_awaited_once_with(self.job)
            self.assertFalse(claim.await_args_list[0].kwargs["defer_wangp"])
            self.assertTrue(claim.await_args_list[1].kwargs["defer_wangp"])
        for value in (45, 88, None):
            device["temperature_c"] = value
            self.assertFalse(run_test(wangp.cooling(runner)))

    def test_disabled_p40_cannot_claim_wangp(self):
        runner = executor.GpuJobRunner(self.root, device_group=gpu_devices.P40,
                                       runtime_urls={"lan-p40-media": "https://p40.test/media"})
        self.assertNotIn(wangp.RUNTIME, runner.runtime_names)
        self.assertIn("lan-p40-media", runner.runtime_names)

    def test_disappearing_worker_requires_recovery_before_releasing_lease(self):
        job = {"id": self.job, "_wangp_epoch": 29}
        runner = SimpleNamespace(lease_owner=self.owner)
        requests = []

        def fake(request):
            requests.append(request.url.path)
            if request.url.path == "/start":
                return httpx.Response(202)
            return httpx.Response(404)

        delay = AsyncMock()
        with patch.object(wangp, "settings", return_value={}), patch.object(wangp, "fence", AsyncMock()), \
                patch.object(asyncio, "sleep", delay), patch.object(database, "update_job", AsyncMock()), \
                patch.object(database, "get_job", AsyncMock(return_value={"state": "running"})), \
                patch.object(wangp, "endpoint", return_value=httpx.AsyncClient(
                    base_url="https://invalid/", transport=httpx.MockTransport(fake))):
            with self.assertRaises(wangp.RecoveryRequired):
                run_test(wangp.run(runner, job))
        delay.assert_awaited_once_with(65)
        self.assertEqual(requests, ["/start", "/heartbeat", "/close"])

    def test_stale_epoch_or_different_owner_fails(self):
        row = dict(id="p40-gpu", owner="test", epoch=54, lease_expires_at=datetime.now(timezone.utc)+timedelta(seconds=150))
        row["redis_lease"] = {"reachable": True, **row}
        with patch.object(database, "get_scheduler_owner", AsyncMock(return_value=row)):
            run_test(wangp.fence(self.owner, 54))
            for owner, epoch in ((self.owner, 53), ("test", 54), (gpu_devices.LeaseOwner("other", gpu_devices.P40), 54)):
                with self.assertRaises(RuntimeError):
                    run_test(wangp.fence(owner, epoch))
            for change in ({"epoch": 53}, {"reachable": False}, {"owner": "other"}):
                with patch.dict(row["redis_lease"], change), self.assertRaises(wangp.RecoveryRequired):
                    run_test(wangp.fence(self.owner, 54))
