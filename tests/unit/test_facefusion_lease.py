"""FaceFusion lease renewal tests. No real GPUs or scheduler mutations."""
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "control-plane"))
from app import main


class FaceFusionLeases(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.owner = "facefusion-session-" + "7" * 64
        self.lease = dict(owner=self.owner, epoch=31, lease_expires_at=datetime.now(UTC) + timedelta(seconds=42))
        self.worker = dict(runtime=main.FACEFUSION_RUNTIME, state="running", status="ok", pid=42,
                           desired_state="running", render=dict(active=True, stalled=False),
                           session=main.facefusion_runtime_job(self.owner, "")["id"] + "_31")
        self.get = self.enterContext(patch.object(main.database, "get_scheduler_owner", AsyncMock(return_value=self.lease)))
        self.renew = self.enterContext(patch.object(main.database, "renew_scheduler_owner",
            AsyncMock(return_value=dict(self.lease, renewed=True, lease_expires_at=datetime.now(UTC) + timedelta(seconds=300)))))
        self.enterContext(patch.object(main.database, "acquire_scheduler_owner", AsyncMock(side_effect=AssertionError)))
        self.status = self.enterContext(patch.object(main, "facefusion_worker_status", AsyncMock(return_value=self.worker)))
        self.runner = main.GpuJobRunner(Path("/tmp"))
        self.runner.post_runtime_control = AsyncMock(return_value=dict(status="ok", action="renew"))
        self.runner.record_runtime_idle_for_job = AsyncMock()
        self.enterContext(patch.object(main, "runtime_control_runner", return_value=self.runner))
        self.enterContext(patch.object(main, "settings", replace(main.settings, facefusion_session_lease_ttl_seconds=300)))
        self.enterContext(patch.object(main, "facefusion_runtime_heartbeat_last", {}))

    async def test_no_browser_renew_and_finish(self):
        await main.facefusion_render_tick()
        self.renew.assert_awaited_once_with(self.owner, 300, expected_epoch=31)
        runtime, action, payload = self.runner.post_runtime_control.await_args.args
        self.assertEqual((runtime, action, payload["job_id"]), (main.FACEFUSION_RUNTIME, "renew", self.worker["session"]))
        self.assertIn("lease_expires_at", payload)
        main.facefusion_runtime_heartbeat_last.clear()
        self.worker["render"]["active"] = False
        await main.facefusion_render_tick()
        self.renew.assert_awaited_once()

    async def test_other_owner_expired_and_lost_mirror(self):
        for row in (None, dict(self.lease, owner="other"), dict(self.lease, lease_expires_at=datetime.now(UTC)),
                    dict(self.lease, redis_lease=dict(enabled=True, owner="other", epoch=30))):
            self.get.return_value = row
            await main.facefusion_render_tick()
        self.status.assert_not_awaited()
        self.renew.assert_not_awaited()

    async def test_stalled_busy_suspended_and_wrong_generation(self):
        for changes in (dict(render=dict(active=True, stalled=True)), dict(render={}), dict(state="suspended"),
                        dict(pid=None), dict(session="stale")):
            self.status.return_value = dict(self.worker, **changes)
            await main.facefusion_render_tick()
        self.renew.assert_not_awaited()

    async def test_epoch_race_never_reaches_worker(self):
        self.renew.return_value = dict(acquired=False, renewed=False)
        with self.assertRaises(main.HTTPException):
            await main.facefusion_render_tick()
        self.runner.post_runtime_control.assert_not_awaited()

    async def test_no_ack_does_not_record_success(self):
        self.runner.post_runtime_control.return_value = dict(status="unsupported")
        with self.assertRaises(main.HTTPException):
            await main.facefusion_render_tick()
        self.runner.record_runtime_idle_for_job.assert_not_awaited()
        self.assertNotIn(self.owner, main.facefusion_runtime_heartbeat_last)

    async def test_connected_user_can_renew_idle_ui(self):
        self.worker["render"]["active"] = False
        await main.renew_facefusion_session(self.lease, render_only=False)
        self.renew.assert_awaited_once()

    async def test_duplicate_start_during_render_only_renews(self):
        with patch.object(main, "validated_facefusion_worker_url"), \
                patch.object(main, "facefusion_scheduler_owner", return_value=self.owner):
            status = await main.prepare_facefusion_session(object())
        self.assertTrue(status["active"])
        self.assertEqual(self.runner.post_runtime_control.await_count, 1)
        self.assertEqual(self.runner.post_runtime_control.await_args.args[1], "renew")
