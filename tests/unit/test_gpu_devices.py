from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, UTC
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "control-plane"))
from app import gpu_devices as devices

try:
    from app import database, executor, main
    from app.adapters import build_runtime_registry, RuntimeResolutionError
except ModuleNotFoundError:
    database = None


@unittest.skipIf(database is None, "control-plane dependencies unavailable")
class DeviceSchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_device_mapping_and_opaque_owner(self):
        same = "p40-gpu:sync-same"
        self.assertEqual(database.scheduler_key(same), "gpu")
        owners = [devices.LeaseOwner.for_runtime(same, t) for t in ("strata", "lan-qwen-worker")]
        self.assertEqual([database.scheduler_key(deepcopy(o)) for o in owners], ["gpu", "p40-gpu"])
        self.assertEqual([str(o) for o in owners], [same, same])
        self.assertEqual(set(devices.peers("strata")), {"strata", "bienenelfe", "comfyui", "localai", "voicebox", "lipsync"})
        self.assertEqual(set(devices.peers("lan-p40-media")), executor.LAN_MANAGED_GPU_RUNTIMES)
        self.assertFalse(set(devices.LOCAL_RUNTIMES) & set(devices.REMOTE_RUNTIMES))
        with self.assertRaises(KeyError):
            devices.LeaseOwner.for_runtime(same, "other")
        with self.assertRaises(ValueError):
            devices.LeaseOwner(same, "other")

    async def test_waiters_with_identical_names_are_independent(self):
        b1, p40 = [devices.LeaseOwner("shared", g) for g in devices.GROUPS]
        with patch.object(database, "interactive_gpu_waiters", {}):
            await database.register_interactive_gpu_waiter(b1, 120)
            self.assertTrue(await database.has_interactive_gpu_waiter(devices.B1))
            self.assertFalse(await database.has_interactive_gpu_waiter(devices.P40))
            await database.register_interactive_gpu_waiter(p40, 120)
            await database.unregister_interactive_gpu_waiter(b1)
            self.assertFalse(await database.has_interactive_gpu_waiter(devices.B1))
            self.assertTrue(await database.has_interactive_gpu_waiter(devices.P40))

    async def test_only_peers_ever_receive_unload_even_when_state_is_missing(self):
        runner = executor.GpuJobRunner(Path("/tmp"), runtime_urls={key: "http://unused" for key in executor.GPU_RUNTIMES})
        runner.record_runtime_state_for_job = AsyncMock()
        runner.failed_p40_load_release = AsyncMock(return_value=None)
        for target in executor.GPU_RUNTIMES:
            for states in ({}, {name: {"active_model": "something"} for name in executor.GPU_RUNTIMES}):
                runner.current_runtime_state_by_name = AsyncMock(return_value=states)
                runner.graceful_or_forced_unload_runtime = AsyncMock(return_value=({"status": "ok"}, {}))
                await runner.unload_other_gpu_runtimes({"runtime": target, "id": "test"})
                calls = runner.graceful_or_forced_unload_runtime.await_args_list
                self.assertEqual({call.args[0] for call in calls}, set(devices.peers(target)) - {target})

    async def test_only_own_expired_runtime_selected(self):
        then = datetime.now(tz=UTC) - timedelta(hours=1)
        states = [{"runtime": runtime, "updated_at": then, "status": "idle", "active_model": runtime}
                  for runtime in ["lan-p40-media", "strata"]]
        for group, runtime in ((devices.B1, "strata"), (devices.P40, "lan-p40-media")):
            runner = executor.GpuJobRunner(Path("/tmp"), device_group=group, default_idle_timeout_seconds=42)
            with patch.object(database, "list_runtime_states", AsyncMock(return_value=states)):
                candidate, _, _ = await runner.expired_idle_runtime_state()
                self.assertEqual(candidate["runtime"], runtime)

    async def test_renewal_failure_cancels_only_own_job_and_releases_epoch(self):
        for group, runtime in ((devices.B1, "strata"), (devices.P40, "lan-p40-media")):
            runner = executor.GpuJobRunner(Path("/tmp"), device_group=group)
            runner.lease_ttl_seconds = 0.06
            closed = asyncio.Event()
            async def block(job):
                try:
                    await asyncio.Event().wait()
                finally:
                    closed.set()
            runner.run_claimed_job = block
            runner.interrupt_owned_video = AsyncMock()
            job = {"id": "test", "runtime": runtime, "modality": "video" if group == devices.P40 else "llm"}
            acquire = AsyncMock(return_value={"acquired": True, "epoch": 29})
            renew = AsyncMock(return_value={"renewed": False})
            release = AsyncMock()
            update = AsyncMock()
            with patch.multiple(database, acquire_scheduler_owner=acquire, renew_scheduler_owner=renew,
                                release_scheduler_owner=release, update_job=update):
                self.assertTrue(await asyncio.wait_for(runner.run_leased_job(job), 2))
            self.assertTrue(closed.is_set())
            self.assertEqual(devices.group_of(renew.await_args.args[0]), group)
            self.assertEqual(devices.group_of(release.await_args.args[0]), group)
            release.assert_awaited_once_with(runner.lease_owner, expected_epoch=29)
            self.assertEqual(update.await_args.kwargs["state"], "recovery_required")
            self.assertEqual(runner.interrupt_owned_video.await_count, int(group == devices.P40))

    async def test_silent_stream_renewal_and_fenced_shutdown(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest.mock import Mock

        real_watcher = main.watch_stream_lease
        for runtime, phase in (("strata", "ok"), ("strata", "headers"), ("lan-qwen-worker", "body")):
            owner = devices.LeaseOwner.for_runtime("sync-test", runtime)
            renewed = asyncio.Event()
            closed = asyncio.Event()
            resolution = SimpleNamespace(runtime=runtime, requires_gpu=True, resolved_model_version="test@1",
                                         public_alias="synthetic", model_id="test")

            async def renew(candidate):
                self.assertIs(candidate, owner)
                renewed.set()
                return phase == "ok"

            async def body():
                await renewed.wait()
                if phase == "body":
                    await asyncio.Event().wait()
                yield b"data: [DONE]\n\n"

            @asynccontextmanager
            async def stream(*args, **kwargs):
                try:
                    if phase == "headers":
                        await asyncio.Event().wait()
                    yield SimpleNamespace(status_code=200, aiter_bytes=body)
                finally:
                    closed.set()

            @asynccontextmanager
            async def client(*args, **kwargs):
                yield SimpleNamespace(stream=stream)

            adapter = Mock()
            adapter.httpx_client_kwargs.return_value = {}
            adapter.request_headers.return_value = {}
            adapter.openai_payload.return_value = {}
            release, cancel, idle = AsyncMock(), AsyncMock(), AsyncMock()
            with patch.multiple(main, openai_runtime_adapter=Mock(return_value=adapter),
                                acquire_inference_lease=AsyncMock(return_value=owner),
                                prepare_sync_gpu_runtime=AsyncMock(return_value=True),
                                enforce_context_budget=AsyncMock(), renew_inference_lease=renew,
                                watch_stream_lease=lambda who, _: real_watcher(who, .03),
                                release_inference_lease=release, cancel_sync_gpu_runtime=cancel,
                                mark_sync_gpu_runtime_idle=idle), patch.object(main.httpx, "AsyncClient", client):
                async with asyncio.timeout(2):
                    response = await main.call_openai_runtime_stream("/v1/chat/completions", {}, resolution, "chat")
                    chunks = [c async for c in response.body_iterator]
                    await response.background()
                self.assertTrue(renewed.is_set() and closed.is_set())
                cancel.assert_not_awaited()
                if phase == "ok":
                    self.assertEqual(chunks, [b"data: [DONE]\n\n"])
                    release.assert_awaited_once_with(owner)
                    idle.assert_awaited_once()
                else:
                    self.assertEqual(len(chunks), 2)
                    self.assertIn("scheduler_lease_lost", chunks[0])
                    self.assertEqual(chunks[1], "data: [DONE]\n\n")
                    release.assert_not_awaited()
                    idle.assert_not_awaited()

    async def test_optional_private_strata_runtime(self):
        defaults = dict(localai_url="http://localai:8000", comfyui_url="http://comfyui:8000",
                        voicebox_url="http://voicebox:8000", audio_cpu_url="http://audio-cpu:8000",
                        allow_external=False)
        self.assertIsNone(build_runtime_registry(**defaults).adapter("strata"))
        with self.assertRaises(RuntimeResolutionError):
            build_runtime_registry(**defaults, strata_url="http://untrusted:8000", strata_token="cannot-send")
        reg = build_runtime_registry(**defaults, strata_url="http://strata:8000", strata_token="local-token")
        adapter = reg.adapter("strata")
        self.assertFalse(adapter.private_lan)
        self.assertEqual(adapter.operations, ("chat",))
        self.assertEqual(adapter.request_headers(), {"Authorization": "Bearer local-token"})
        self.assertNotIn("local-token", str(adapter.public_dict()))
        self.assertEqual(adapter.adapter_contract()["surfaces"]["device_group"], devices.B1)
        self.assertEqual(main.inference_host("strata"), "B1")
        self.assertEqual(main.inference_host("lan-qwen-worker"), "P40")
        runner = executor.GpuJobRunner(Path("/tmp"), runtime_control_token="worker-only")
        self.assertNotIn("strata", runner.configured_gpu_runtimes())
        self.assertNotIn("bienenelfe", runner.configured_gpu_runtimes())

    async def test_private_bienenelfe_uses_only_b1_and_its_own_token(self):
        defaults = dict(localai_url="http://localai:8000", comfyui_url="http://comfyui:8000",
                        voicebox_url="http://voicebox:8000", audio_cpu_url="http://audio-cpu:8000",
                        allow_external=False, strata_url="http://strata:8000", strata_token="strata-only")
        self.assertIsNone(build_runtime_registry(**defaults).adapter("bienenelfe"))
        for url, token in (("http://strata:8000", "bee-only"), ("http://bienenelfe:8000", "")):
            with self.assertRaises(RuntimeResolutionError):
                build_runtime_registry(**defaults, bienenelfe_url=url, bienenelfe_token=token)
        reg = build_runtime_registry(**defaults, bienenelfe_url="http://bienenelfe:8000", bienenelfe_token="bee-only")
        adapter = reg.adapter("bienenelfe")
        self.assertEqual(adapter.request_headers(), {"Authorization": "Bearer bee-only"})
        self.assertEqual(reg.adapter("strata").request_headers(), {"Authorization": "Bearer strata-only"})
        self.assertNotIn("bee-only", str(adapter.public_dict()))
        self.assertEqual(adapter.httpx_client_kwargs(), {"trust_env": False})
        self.assertEqual(adapter.operations, ("chat",))
        self.assertEqual(adapter.adapter_contract()["surfaces"]["device_group"], devices.B1)
        self.assertEqual(devices.peers("bienenelfe"), devices.peers("strata"))
        self.assertEqual(main.inference_host("bienenelfe"), "B1")
        runner = executor.GpuJobRunner(Path("/tmp"), runtime_control_token="worker-only",
            runtime_urls={"bienenelfe": "http://strata:8000"}, bienenelfe_token="bee-only")
        with self.assertRaises(executor.RuntimePreparationError):
            await runner.post_runtime_control("bienenelfe", "load", {})
        self.assertIsNone(await runner.remote_runtime_get("bienenelfe", "status"))
        with self.assertRaises(executor.RuntimePreparationError):
            runner.assert_runtime_prepared("bienenelfe", "load", {"status": "unsupported"})
