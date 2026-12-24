"""Source and image checks for the manually approved WanGP rollout."""
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "hub"))
import check as gate


class RunningTests(unittest.TestCase):
    def setUp(self):
        self.pins = {}
        for service, file in gate.SERVICES.items():
            ref, = re.findall(r"@(sha256:[a-f0-9]{64})", (gate.HERE / file).read_text())
            self.pins[service] = ref
        locks = json.loads((gate.HERE / "paths.json").read_text())
        self.mapping = {Path(path).name: v[0] for path, v in locks.items() if v[0]}
        self.restart = False
        self.health = "healthy"
        self.checks = 0

    def inspect(self, *args):
        if args[0] == "inspect":
            service, = (name for name in gate.SERVICES if args[-1] == "b1-ai-hub-" + name + "-1")
            self.checks += 1
            start = "second" if self.restart and self.checks > 2 else "first"
            return " ".join(["a" * 64, self.pins[service], "true", self.health, "b1-ai-hub", service, start])
        self.assertEqual(args[:2], ("exec", "a" * 64))
        if args[2] == "sha256sum":
            return "\n".join(f"{self.mapping[Path(f).name]}  {f}" for f in args[3:])
        self.assertEqual(args[2:5], ("test", "!", "-e"))
        self.assertIn(args[-1], ("/app/app/wangp.py", "/opt/b1/wangp-web"))
        return ""

    def verify(self):
        with patch.object(gate, "docker", side_effect=self.inspect):
            gate.check_running()

    def test_exact_live_images_and_sources(self):
        self.verify()
        self.assertEqual(self.checks, 4)

    def test_newer_application_or_outdated_image(self):
        for service in gate.SERVICES:
            with self.subTest(service=service), patch.dict(self.pins, {service: "sha256:" + "f" * 64}):
                with self.assertRaisesRegex(SystemExit, "unexpected live"):
                    self.verify()

    def test_modified_mounted_module(self):
        self.mapping["gpu_devices.py"] = "0" * 64
        with self.assertRaisesRegex(SystemExit, "differs"):
            self.verify()

    def test_restart_during_preflight(self):
        self.restart = True
        with self.assertRaisesRegex(SystemExit, "services changed"):
            self.verify()

    def test_unhealthy(self):
        self.health = "starting"
        with self.assertRaisesRegex(SystemExit, "health"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
