"""Cross-runtime recovery must not infer an idle GPU from a load failure."""
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "control-plane"))
from app.executor import GpuJobRunner


LAGUNA = "lan-localai-worker"
QWEN = "lan-qwen-worker"
DEEPSEEK = "lan-deepseek-worker"


def metrics(runtime, available):
    counts = dict(active_requests=0, queued_requests=0)
    child = dict(**counts, loaded=False, child_pid=None, active_model=None, active_job_id=None)
    devices = [dict(name="Tesla P40", memory_used_mib=151)] if available else []
    result = dict(runtime=runtime, action="metrics", status="ok" if available else "degraded",
                  gpu=dict(available=available, devices=devices), work=child)
    if runtime == LAGUNA:
        result.update(work=counts, laguna=child)
    return result


class FailedLoadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.runner = GpuJobRunner(Path("."), runtime_control_token="test",
            runtime_urls={r: "https://worker:9443/" + r for r in (LAGUNA, DEEPSEEK, QWEN)})
        self.state = dict(status="load_failed", stage="loading", active_model="b1-poolside-laguna-s-2.1-q4km-current-p40")
        self.runner.configured_gpu_runtimes = lambda: [LAGUNA, QWEN]
        self.runner.current_runtime_state_by_name = AsyncMock(return_value={LAGUNA: self.state})
        self.runner.upsert_runtime_state = AsyncMock()
        self.runner.graceful_or_forced_unload_runtime = AsyncMock(return_value=({"status": "ok"}, {}))
        self.job = dict(id="test", runtime=QWEN)

    async def test_switch_persists_release_only_after_double_check(self):
        self.runner.runtime_metrics = AsyncMock(side_effect=[metrics(LAGUNA, False), metrics(QWEN, True), metrics(LAGUNA, False)])
        results = await self.runner.unload_other_gpu_runtimes(self.job)
        self.assertEqual(results[0]["reason"], "failed_load_verified_idle")
        self.runner.graceful_or_forced_unload_runtime.assert_not_awaited()
        row = self.runner.upsert_runtime_state.await_args.args[0]
        self.assertIsNone(row["active_model"])
        self.assertEqual(row["details"]["vram_verification"]["memory_used_mib"], 151)

    async def test_unreliable_evidence_uses_normal_hooks(self):
        for key, value in (("loaded", True), ("child_pid", 200), ("active_model", "other"),
                           ("active_job_id", "x"), ("queued_requests", 1), ("active_requests", False)):
            with self.subTest(key=key):
                changed = metrics(LAGUNA, False)
                changed["laguna"][key] = value
                self.runner.runtime_metrics = AsyncMock(side_effect=[metrics(LAGUNA, False), metrics(QWEN, True), changed])
                hook = self.runner.graceful_or_forced_unload_runtime
                hook.reset_mock()
                await self.runner.unload_other_gpu_runtimes(self.job)
                hook.assert_awaited_once()

    async def test_bad_peer_reading_cannot_clear_state(self):
        for value in (257, -1, False, "0", None):
            with self.subTest(value=value):
                peer = metrics(QWEN, True)
                peer["gpu"]["devices"][0]["memory_used_mib"] = value
                self.runner.runtime_metrics = AsyncMock(side_effect=[metrics(LAGUNA, False), peer])
                self.assertIsNone(await self.runner.failed_p40_load_release(LAGUNA, QWEN, self.state))

    async def test_incomplete_or_conflicting_reports(self):
        missing = metrics(LAGUNA, False)
        del missing["laguna"]["child_pid"]
        for source in (None, {}, missing, metrics(LAGUNA, True), metrics(DEEPSEEK, False)):
            self.runner.runtime_metrics = AsyncMock(side_effect=[source])
            self.assertIsNone(await self.runner.failed_p40_load_release(LAGUNA, QWEN, self.state))

    async def test_never_skip_normal_load_or_dispatcher_or_unrelated_host(self):
        self.runner.runtime_metrics = AsyncMock(side_effect=AssertionError)
        check = self.runner.failed_p40_load_release
        for state in (None, dict(self.state, status="idle"), dict(self.state, active_model="localai")):
            self.assertIsNone(await check(LAGUNA, QWEN, state))
        self.assertIsNone(await check(QWEN, LAGUNA, self.state))
        self.runner.runtime_urls[QWEN] = "https://another:9443/qwen"
        self.assertIsNone(await check(LAGUNA, QWEN, self.state))
