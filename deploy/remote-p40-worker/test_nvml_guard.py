from __future__ import annotations

import importlib.util
import io
import json
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Sequence


MODULE_PATH = Path(__file__).with_name("b1-p40-nvml-guard.py")
SPEC = importlib.util.spec_from_file_location("b1_p40_nvml_guard", MODULE_PATH)
assert SPEC and SPEC.loader
guard = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = guard
SPEC.loader.exec_module(guard)


class FakeRunner:
    def __init__(self, stale=(), active_service=None, media_state="suspended", pinokio_state="suspended", host_nvml=True, metrics_available=True, gpu_service=None, created=(), start_fails=False):
        self.stale = set(stale)
        self.active_service = active_service
        self.media_state = media_state
        self.pinokio_state = pinokio_state
        self.host_nvml = host_nvml
        self.metrics_available = metrics_available
        self.gpu_service = gpu_service
        self.created = set(created)
        self.start_fails = start_fails
        self.commands: list[tuple[str, ...]] = []
        self.recovered: set[str] = set()

    def __call__(self, command: Sequence[str], timeout: int):
        command = tuple(command)
        self.commands.append(command)
        if command[0] == "nvidia-smi":
            if "--query-compute-apps=pid" in command:
                return guard.CommandResult(0, "1234\n" if self.gpu_service else "")
            return guard.CommandResult(0, "GPU-test, 125.00\n") if self.host_nvml else guard.CommandResult(1, "", "host NVML error")
        if command[:3] == ("docker", "ps", "-aq"):
            service = command[-1].rsplit("=", 1)[1]
            return guard.CommandResult(0, f"container-{service}\n")
        if command[:3] == ("docker", "inspect", "--format"):
            service = command[-1].removeprefix("container-")
            state = "created" if service in self.created and service not in self.recovered else "running"
            return guard.CommandResult(0, state + "\n")
        if command[:2] == ("docker", "exec") and command[-2:] == ("nvidia-smi", "-L"):
            service = command[2].removeprefix("container-")
            if service in self.stale and service not in self.recovered:
                return guard.CommandResult(1, "", "Failed to initialize NVML: Unknown Error")
            return guard.CommandResult(0, "GPU 0: Tesla P40\n")
        if command[:2] == ("docker", "exec") and "python3" in command:
            if not self.metrics_available:
                return guard.CommandResult(1, "", "metrics unavailable")
            service = command[2].removeprefix("container-")
            if service == "media-manager":
                body = {"comfyui_supervisor": {"state": self.media_state}}
            elif service == "pinokio-worker":
                body = {"state": self.pinokio_state}
            else:
                active = 1 if service == self.active_service else 0
                body = {"work": {"active_requests": active, "queued_requests": 0}}
            return guard.CommandResult(0, json.dumps(body))
        if command[:2] == ("docker", "top"):
            service = command[2].removeprefix("container-")
            pid = "1234" if service == self.gpu_service else "4321"
            return guard.CommandResult(0, f"PID\n{pid}\n")
        if command[:2] == ("docker", "compose"):
            if "start" in command:
                index = command.index("start")
                if self.start_fails:
                    return guard.CommandResult(1, "", "dependency is starting")
            else:
                index = command.index("--no-deps")
            self.recovered.update(command[index + 1 :])
            return guard.CommandResult(0, "")
        raise AssertionError(command)


class NvmlGuardTests(unittest.TestCase):
    def invoke(self, runner, dry_run=False):
        output = io.StringIO()
        with redirect_stdout(output):
            status = guard.run_guard(
                compose_file=Path("/worker/compose.yaml"),
                env_file=Path("/worker/.env"),
                project="b1-p40-worker",
                dry_run=dry_run,
                runner=runner,
            )
        events = [json.loads(line) for line in output.getvalue().splitlines()]
        return status, events

    def test_healthy_is_noop(self):
        runner = FakeRunner()
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["status"], "healthy")
        self.assertFalse(any(command[:2] == ("docker", "compose") for command in runner.commands))

    def test_stale_idle_services_are_selectively_recreated(self):
        runner = FakeRunner(stale={"laguna-router", "localai-worker"})
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["status"], "recovered")
        self.assertEqual(set(events[-1]["services"]), {"laguna-router", "localai-worker"})
        compose = [
            command for command in runner.commands
            if command[:2] == ("docker", "compose")
        ]
        self.assertEqual(len(compose), 2)
        self.assertTrue(all("--no-deps" in command for command in compose))
        self.assertTrue(all("gateway" not in command for command in compose))
        self.assertEqual({command[-1] for command in compose}, {"laguna-router", "localai-worker"})

    def test_created_router_is_started_without_force_recreate(self):
        runner = FakeRunner(created={"laguna-router"})
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        starts = [event for event in events if event["event"] == "router_start"]
        self.assertEqual(starts[-1]["status"], "started")
        self.assertEqual(starts[-1]["services"], ["laguna-router"])
        command = next(
            command for command in runner.commands
            if command[:2] == ("docker", "compose")
        )
        self.assertIn("start", command)
        self.assertNotIn("--force-recreate", command)

    def test_created_router_dry_run_does_not_start_it(self):
        runner = FakeRunner(created={"laguna-router"})
        status, events = self.invoke(runner, dry_run=True)
        self.assertEqual(status, 0)
        self.assertEqual(events[0]["status"], "dry_run")
        self.assertFalse(any(command[:2] == ("docker", "compose") for command in runner.commands))

    def test_stale_dependency_is_recovered_before_created_router_start(self):
        runner = FakeRunner(stale={"localai-worker"}, created={"laguna-router"})
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        compose = [
            command for command in runner.commands
            if command[:2] == ("docker", "compose")
        ]
        self.assertEqual(len(compose), 2)
        self.assertIn("--no-deps", compose[0])
        self.assertEqual(compose[0][-1], "localai-worker")
        self.assertIn("start", compose[1])
        self.assertEqual(compose[1][-1], "laguna-router")
        self.assertEqual(events[-1]["status"], "started")

    def test_created_router_dependency_delay_is_deferred_without_unit_failure(self):
        runner = FakeRunner(created={"laguna-router"}, start_fails=True)
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["event"], "router_start")
        self.assertEqual(events[-1]["status"], "deferred")

    def test_active_request_defers_all_recovery(self):
        runner = FakeRunner(stale={"deepseek-router"}, active_service="deepseek-router")
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["status"], "deferred")
        self.assertEqual(events[-1]["reasons"]["deepseek-router"], "deepseek-router_requests_active")
        self.assertFalse(any(command[:2] == ("docker", "compose") for command in runner.commands))

    def test_running_comfyui_defers_recovery(self):
        runner = FakeRunner(stale={"media-comfyui"}, media_state="running")
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["reasons"]["media-comfyui"], "media_comfyui_running")

    def test_active_pinokio_session_without_gpu_pid_defers_recovery(self):
        runner = FakeRunner(stale={"pinokio-worker"}, pinokio_state="running")
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["reasons"]["pinokio-worker"], "pinokio_running")
        self.assertFalse(any(command[:2] == ("docker", "compose") for command in runner.commands))

    def test_suspended_pinokio_is_safe_to_recover(self):
        runner = FakeRunner(stale={"pinokio-worker"}, pinokio_state="suspended")
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["status"], "recovered")
        self.assertEqual(events[-1]["services"], ["pinokio-worker"])

    def test_dry_run_reports_without_mutation(self):
        runner = FakeRunner(stale={"laguna-router"})
        status, events = self.invoke(runner, dry_run=True)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["status"], "dry_run")
        self.assertFalse(any(command[:2] == ("docker", "compose") for command in runner.commands))

    def test_non_allowlisted_recovery_is_rejected(self):
        with self.assertRaises(guard.GuardError):
            guard.recover_services(
                ["postgres"],
                compose_file=Path("/worker/compose.yaml"),
                env_file=Path("/worker/.env"),
                project="b1-p40-worker",
                runner=FakeRunner(),
            )

    def test_host_nvml_failure_never_mutates_containers(self):
        runner = FakeRunner(stale={"deepseek-router"}, host_nvml=False)
        status, events = self.invoke(runner)
        self.assertEqual(status, 2)
        self.assertEqual(events[-1]["event"], "host_nvml_unavailable")
        self.assertFalse(any(command[:2] == ("docker", "compose") for command in runner.commands))

    def test_missing_activity_metrics_fails_closed(self):
        runner = FakeRunner(stale={"deepseek-router"}, metrics_available=False)
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[-1]["status"], "deferred")
        self.assertEqual(events[-1]["reasons"]["deepseek-router"], "deepseek-router_metrics_unavailable")

    def test_loaded_gpu_runtime_is_deferred_while_other_stale_services_recover(self):
        runner = FakeRunner(stale={"deepseek-router", "laguna-router"}, gpu_service="deepseek-router")
        status, events = self.invoke(runner)
        self.assertEqual(status, 0)
        self.assertEqual(events[0]["reasons"]["deepseek-router"], "deepseek-router_gpu_process_active")
        self.assertEqual(events[-1]["status"], "recovered")
        self.assertEqual(events[-1]["services"], ["laguna-router"])


if __name__ == "__main__":
    unittest.main()
