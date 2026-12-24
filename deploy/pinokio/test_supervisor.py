from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).with_name("b1-pinokio-supervisor.py")
SPEC = importlib.util.spec_from_file_location("b1_pinokio_supervisor", MODULE_PATH)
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

    def test_missing_deadline_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "lease_expires_at_required"):
            supervisor.parse_lease_deadline(None)

    def test_naive_deadline_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "lease_expires_at_timezone_required"):
            supervisor.parse_lease_deadline("2026-09-12T12:00:00")

    def test_expired_deadline_is_rejected(self) -> None:
        now = datetime(2026, 9, 12, 12, 0, tzinfo=UTC)
        with self.assertRaisesRegex(ValueError, "lease_expired"):
            supervisor.parse_lease_deadline((now - timedelta(seconds=1)).isoformat(), now=now)

    def test_excessive_horizon_is_rejected(self) -> None:
        now = datetime(2026, 9, 12, 12, 0, tzinfo=UTC)
        with self.assertRaisesRegex(ValueError, "lease_horizon_too_large"):
            supervisor.parse_lease_deadline((now + timedelta(seconds=301)).isoformat(), now=now)


class FixedCommandTests(unittest.TestCase):
    def test_arbitrary_command_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "command is fixed"):
            supervisor.PinokioProcessSupervisor(("bash", "-c", "id"))

    def test_child_environment_strips_secrets(self) -> None:
        instance = object.__new__(supervisor.PinokioProcessSupervisor)
        with patch.dict(
            supervisor.os.environ,
            {
                "B1_RUNTIME_CONTROL_TOKEN_FILE": "/run/secrets/token",
                "SOME_SECRET": "secret",
                "NORMAL_VALUE": "visible",
            },
            clear=True,
        ):
            environment = instance._child_environment()
        self.assertNotIn("B1_RUNTIME_CONTROL_TOKEN_FILE", environment)
        self.assertNotIn("SOME_SECRET", environment)
        self.assertEqual(environment["NORMAL_VALUE"], "visible")
        self.assertEqual(environment["PINOKIO_HOME"], "/data/home")

    def test_child_privilege_drop_sets_private_umask(self) -> None:
        instance = object.__new__(supervisor.PinokioProcessSupervisor)
        instance.child_uid = 1000
        instance.child_gid = 1000
        with (
            patch.object(supervisor.os, "umask") as umask,
            patch.object(supervisor.os, "setgroups") as setgroups,
            patch.object(supervisor.os, "setgid") as setgid,
            patch.object(supervisor.os, "setuid") as setuid,
        ):
            instance._drop_child_privileges()
        umask.assert_called_once_with(0o077)
        setgroups.assert_called_once_with([])
        setgid.assert_called_once_with(1000)
        setuid.assert_called_once_with(1000)


if __name__ == "__main__":
    unittest.main()
