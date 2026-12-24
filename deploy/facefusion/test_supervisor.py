from __future__ import annotations

import importlib.util
import socket
import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch


MODULE_PATH = Path(__file__).with_name("b1-facefusion-supervisor.py")
SPEC = importlib.util.spec_from_file_location("b1_facefusion_supervisor", MODULE_PATH)
assert SPEC and SPEC.loader
supervisor = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = supervisor
SPEC.loader.exec_module(supervisor)


class LeaseDeadlineTests(unittest.TestCase):
    def test_valid_deadline_is_converted_to_epoch(self) -> None:
        now = datetime(2026, 9, 12, 12, 0, tzinfo=UTC)
        with patch.object(supervisor.time, "time", return_value=1_000.0):
            deadline = supervisor.parse_lease_deadline((now + timedelta(seconds=90)).isoformat(), now=now)
        self.assertAlmostEqual(deadline, 1_090.0)

    def test_missing_naive_expired_and_long_deadlines_are_rejected(self) -> None:
        now = datetime(2026, 9, 12, 12, 0, tzinfo=UTC)
        for value, reason in (
            (None, "lease_expires_at_required"),
            ("2026-09-12T12:00:10", "lease_expires_at_timezone_required"),
            ((now - timedelta(seconds=1)).isoformat(), "lease_expired"),
            ((now + timedelta(seconds=301)).isoformat(), "lease_horizon_too_large"),
        ):
            with self.subTest(reason=reason), self.assertRaisesRegex(ValueError, reason):
                supervisor.parse_lease_deadline(value, now=now)


class FixedCommandTests(unittest.TestCase):
    def test_arbitrary_command_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "command is fixed"):
            supervisor.FaceFusionProcessSupervisor(("bash", "-c", "id"))

    def test_child_environment_strips_secrets_and_binds_private_container_interface(self) -> None:
        instance = object.__new__(supervisor.FaceFusionProcessSupervisor)
        with patch.dict(
            supervisor.os.environ,
            {"B1_RUNTIME_CONTROL_TOKEN_FILE": "/run/secrets/token", "SOME_SECRET": "secret", "NORMAL_VALUE": "visible"},
            clear=True,
        ):
            environment = instance._child_environment()
        self.assertNotIn("B1_RUNTIME_CONTROL_TOKEN_FILE", environment)
        self.assertNotIn("SOME_SECRET", environment)
        self.assertEqual(environment["NORMAL_VALUE"], "visible")
        self.assertEqual(environment["GRADIO_SERVER_NAME"], "0.0.0.0")
        self.assertEqual(supervisor.SUPERVISOR_VERSION, "0.3.1")

    def test_child_command_is_pinned_to_cuda_and_managed_paths(self) -> None:
        joined = " ".join(supervisor.CHILD_COMMAND)
        self.assertIn("--execution-providers cuda", joined)
        self.assertIn("--temp-path /data/temp", joined)
        self.assertIn("--jobs-path /data/jobs", joined)
        self.assertIn("--output-path /data/output", joined)
        self.assertNotIn("--open-browser", joined)
        self.assertNotIn("--download-scope", joined)

    def test_readiness_wait_fails_closed_after_lease_expiry(self) -> None:
        instance = object.__new__(supervisor.FaceFusionProcessSupervisor)
        instance.process = Mock()
        instance.process.poll.return_value = None
        instance.lease_deadline_epoch = 999.0
        instance.last_error = ""
        with patch.object(supervisor.time, "time", return_value=1_000.0):
            self.assertFalse(instance._wait_ready_locked(1.0))
        self.assertIn("lease expired", instance.last_error)


class RenderTests(unittest.TestCase):
    def setUp(self):
        self.worker = object.__new__(supervisor.FaceFusionProcessSupervisor)
        w = self.worker
        w.lock = supervisor.threading.RLock()
        w.progress_socket, self.sender = socket.socketpair(type=socket.SOCK_DGRAM)
        self.addCleanup(w.progress_socket.close)
        self.addCleanup(self.sender.close)
        w.progress_socket.setblocking(False)
        w.last_progress = 0
        w.render_count = 0
        w.process = Mock()
        w.process.poll.return_value = None
        w.session = "job_42"
        w.lease_deadline_epoch = supervisor.time.time() + 30

    def test_health_does_not_wait_for_start_or_claim_idle(self):
        worker = self.worker
        results = []
        with worker.lock:
            probe = supervisor.threading.Thread(target=lambda: results.append(worker.health()))
            probe.start()
            probe.join(1)
            self.assertFalse(probe.is_alive())
        self.assertEqual(results[0]["state"], "transitioning")
        self.assertNotIn("session", results[0])

    def test_activity_and_completion(self):
        self.assertFalse(self.worker._render_locked()["active"])
        self.sender.send(b"1")
        self.assertTrue(self.worker._render_locked()["active"])
        self.sender.send(b"0")
        self.assertFalse(self.worker._render_locked()["active"])

    def test_fenced_renewal_and_expiry(self):
        deadline = supervisor.time.time() + 299
        self.assertEqual(self.worker.renew("job_41", deadline)["status"], "failed")
        self.assertEqual(self.worker.renew("job_42", deadline)["status"], "ok")
        self.assertEqual(self.worker.lease_deadline_epoch, deadline)
        self.worker.lease_deadline_epoch = 1
        self.assertEqual(self.worker.renew("job_42", deadline)["status"], "failed")
        self.worker.process = None
        self.assertEqual(self.worker.renew("job_42", deadline)["status"], "failed")

    def test_progress_resets_stall_but_time_alone_cannot(self):
        self.sender.send(b"1")
        self.worker._render_locked()
        self.worker.last_progress -= supervisor.STALL_SECONDS + 1
        self.assertTrue(self.worker._render_locked()["stalled"])
        self.assertEqual(self.worker.renew("job_42", supervisor.time.time() + 299)["status"], "failed")
        self.sender.send(b"1")
        self.assertFalse(self.worker._render_locked()["stalled"])


if __name__ == "__main__":
    unittest.main()
