from __future__ import annotations

import asyncio
import sys
import unittest
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "control-plane"))

try:
    from app import main  # noqa: E402
except ModuleNotFoundError as exc:  # pragma: no cover
    if exc.name not in {"anyio", "fastapi", "httpx", "pydantic", "redis", "sqlalchemy"}:
        raise
    main = None
    MISSING_DEPENDENCY = exc.name
else:
    MISSING_DEPENDENCY = ""


@unittest.skipIf(main is None, f"{MISSING_DEPENDENCY} is not installed")
class FaceFusionRuntimeTests(unittest.TestCase):
    def patch_attr(self, name: str, value: Any) -> None:
        original = getattr(main, name)
        setattr(main, name, value)
        self.addCleanup(lambda: setattr(main, name, original))

    def patch_settings(self, **changes: Any) -> None:
        self.patch_attr("settings", replace(main.settings, **changes))

    def auth(self, *, session_id: str = "session_1") -> Any:
        return main.AuthContext(subject_id="admin_1", role=main.Role.ADMIN, scopes=frozenset({"*"}), session_id=session_id)

    def request(self, *, origin: str | None, compatibility: str | None) -> Any:
        headers = [(b"host", b"facefusion.example.test"), (b"cookie", b"b1_ai_hub_session=session-secret")]
        if origin is not None:
            headers.append((b"origin", origin.encode("ascii")))
        if compatibility is not None:
            headers.append((b"x-b1-compatibility", compatibility.encode("ascii")))
        return main.Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "POST",
                "scheme": "https",
                "path": "/gradio_api/call/process",
                "raw_path": b"/gradio_api/call/process",
                "query_string": b"",
                "headers": headers,
                "client": ("192.0.2.20", 1234),
                "server": ("facefusion.example.test", 443),
            }
        )

    def test_facefusion_is_a_managed_p40_runtime(self) -> None:
        self.assertIn(main.FACEFUSION_RUNTIME, main.GPU_RUNTIMES)
        self.assertEqual(main.facefusion_resolution().runtime, main.FACEFUSION_RUNTIME)

    def test_scheduler_owner_is_stable_and_session_bound(self) -> None:
        first = main.facefusion_scheduler_owner(self.auth(session_id="session_a"))
        self.assertEqual(first, main.facefusion_scheduler_owner(self.auth(session_id="session_a")))
        self.assertNotEqual(first, main.facefusion_scheduler_owner(self.auth(session_id="session_b")))
        self.assertTrue(first.startswith("facefusion-session-"))

    def test_runtime_job_passes_deadline_without_command(self) -> None:
        expiry = datetime.now(tz=UTC) + timedelta(seconds=90)
        job = main.facefusion_runtime_job("owner", expiry)
        payload = main.GpuJobRunner(Path("/tmp")).runtime_control_payload(job)
        self.assertEqual(payload["runtime"], main.FACEFUSION_RUNTIME)
        self.assertEqual(payload["lease_expires_at"], expiry.isoformat())
        self.assertNotIn("command", payload)

    def test_power_limit_requires_confirmed_125_watts(self) -> None:
        self.assertTrue(main.facefusion_power_limit_is_safe({"gpu": {"devices": [{"power_limit_w": 125.0}]}}))
        self.assertFalse(main.facefusion_power_limit_is_safe({"gpu": {"devices": [{"power_limit_w": 250.0}]}}))
        self.assertFalse(main.facefusion_power_limit_is_safe(None))

    def test_worker_url_requires_lan_validation_and_ca(self) -> None:
        self.patch_settings(
            lan_facefusion_worker_url="https://p40-worker.test:9443/facefusion",
            lan_facefusion_worker_hostname="p40-worker.test",
            lan_facefusion_worker_allowed_cidrs=("192.0.2.10/32",),
            lan_facefusion_worker_tls_ca_file="/ca.pem",
            runtime_control_token="runtime-token",
        )
        self.patch_attr("validate_lan_runtime_base_url", lambda *args, **kwargs: (args[0], None))
        self.assertEqual(main.validated_facefusion_worker_url(), "https://p40-worker.test:9443/facefusion")

    def test_touch_rejects_different_scheduler_owner(self) -> None:
        async def get_scheduler_owner(device_group: str) -> dict[str, Any]:
            self.assertEqual(device_group, "p40-gpu")
            return {
                "id": "gpu",
                "owner": "other-runtime",
                "epoch": 7,
                "lease_expires_at": datetime.now(tz=UTC) + timedelta(seconds=90),
                "updated_at": datetime.now(tz=UTC),
            }

        self.patch_attr("database", SimpleNamespace(get_scheduler_owner=get_scheduler_owner))
        with self.assertRaises(main.HTTPException) as caught:
            asyncio.run(main.touch_facefusion_session(self.auth(), force=True))
        self.assertEqual(caught.exception.status_code, 409)

    def test_native_mutation_requires_exact_https_origin_and_stamp(self) -> None:
        self.patch_settings(host_facefusion="facefusion.example.test")
        self.assertTrue(main.facefusion_same_origin_mutation(self.request(origin="https://facefusion.example.test", compatibility="facefusion-native")))
        self.assertFalse(main.facefusion_same_origin_mutation(self.request(origin="https://attacker.example.test", compatibility="facefusion-native")))
        self.assertFalse(main.facefusion_same_origin_mutation(self.request(origin="https://facefusion.example.test", compatibility=None)))

    def test_proxy_headers_strip_b1_cookie_and_override_authority(self) -> None:
        self.patch_settings(runtime_control_token="runtime-token", session_cookie_name="b1_ai_hub_session", host_facefusion="facefusion.example.test")
        request = main.Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "https",
                "path": "/",
                "raw_path": b"/",
                "query_string": b"",
                "headers": [(b"cookie", b"b1_ai_hub_session=secret; gradio_state=ok"), (b"authorization", b"Bearer attacker")],
                "client": ("192.0.2.20", 1234),
                "server": ("facefusion.example.test", 443),
            }
        )
        headers = main.facefusion_request_headers(request)
        self.assertEqual(headers["Cookie"], "gradio_state=ok")
        self.assertNotIn("secret", str(headers))
        self.assertEqual(headers["Authorization"], "Bearer runtime-token")

    def test_launcher_never_embeds_runtime_secret(self) -> None:
        self.patch_settings(runtime_control_token="super-secret-runtime-token")
        html = main.facefusion_launcher_html()
        self.assertNotIn("super-secret-runtime-token", html)
        self.assertIn("/b1/facefusion/session/start", html)


if __name__ == "__main__":
    unittest.main()
