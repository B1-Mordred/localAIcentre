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
    if exc.name not in {"fastapi", "httpx", "pydantic", "redis", "sqlalchemy"}:
        raise
    main = None
    MISSING_DEPENDENCY = exc.name
else:
    MISSING_DEPENDENCY = ""


@unittest.skipIf(main is None, f"{MISSING_DEPENDENCY} is not installed")
class PinokioRuntimeTests(unittest.TestCase):
    def patch_attr(self, name: str, value: Any) -> None:
        original = getattr(main, name)
        setattr(main, name, value)
        self.addCleanup(lambda: setattr(main, name, original))

    def patch_settings(self, **changes: Any) -> None:
        self.patch_attr("settings", replace(main.settings, **changes))

    def auth(self, *, role=None, session_id: str = "session_1") -> Any:
        return main.AuthContext(
            subject_id="admin_1",
            role=role or main.Role.ADMIN,
            scopes=frozenset({"*"}),
            session_id=session_id,
        )

    def request(
        self,
        *,
        host: str,
        origin: str | None,
        compatibility: str | None,
        referer: str | None = None,
        fetch_site: str | None = None,
    ) -> Any:
        headers = [(b"host", host.encode("ascii")), (b"cookie", b"b1_ai_hub_session=session-secret")]
        if origin is not None:
            headers.append((b"origin", origin.encode("ascii")))
        if compatibility is not None:
            headers.append((b"x-b1-compatibility", compatibility.encode("ascii")))
        if referer is not None:
            headers.append((b"referer", referer.encode("ascii")))
        if fetch_site is not None:
            headers.append((b"sec-fetch-site", fetch_site.encode("ascii")))
        return main.Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "POST",
                "scheme": "http",
                "path": "/pinokio/install",
                "raw_path": b"/pinokio/install",
                "query_string": b"",
                "headers": headers,
                "client": ("192.0.2.20", 1234),
                "server": ("control-plane", 8000),
            }
        )

    def test_pinokio_is_a_managed_p40_runtime(self) -> None:
        self.assertIn(main.PINOKIO_RUNTIME, main.GPU_RUNTIMES)
        runner = main.runtime_control_runner()
        self.assertIn(main.PINOKIO_RUNTIME, runner.runtime_urls or {}) if main.settings.lan_pinokio_worker_url else None

    def test_scheduler_owner_is_stable_and_session_bound(self) -> None:
        first = main.pinokio_scheduler_owner(self.auth(session_id="session_a"))
        second = main.pinokio_scheduler_owner(self.auth(session_id="session_a"))
        other = main.pinokio_scheduler_owner(self.auth(session_id="session_b"))
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        self.assertTrue(first.startswith("pinokio-session-"))

    def test_runtime_job_passes_exact_lease_deadline_to_hook(self) -> None:
        expiry = datetime.now(tz=UTC) + timedelta(seconds=90)
        job = main.pinokio_runtime_job("owner", expiry)
        runner = main.GpuJobRunner(Path("/tmp"))
        payload = runner.runtime_control_payload(job)
        self.assertEqual(payload["runtime"], main.PINOKIO_RUNTIME)
        self.assertEqual(payload["lease_expires_at"], expiry.isoformat())
        self.assertNotIn("command", payload)

    def test_power_limit_requires_confirmed_125_watts(self) -> None:
        self.assertTrue(
            main.pinokio_power_limit_is_safe(
                {"gpu": {"devices": [{"power_limit_w": 125.0}]}}
            )
        )
        self.assertFalse(main.pinokio_power_limit_is_safe({"gpu": {"devices": [{"power_limit_w": 250.0}]}}))
        self.assertFalse(main.pinokio_power_limit_is_safe(None))

    def test_worker_url_requires_lan_validation_and_ca(self) -> None:
        self.patch_settings(
            lan_pinokio_worker_url="https://p40-worker.test:9443/pinokio",
            lan_pinokio_worker_hostname="p40-worker.test",
            lan_pinokio_worker_allowed_cidrs=("192.0.2.10/32",),
            lan_pinokio_worker_tls_ca_file="/ca.pem",
            runtime_control_token="runtime-token",
        )
        self.patch_attr("validate_lan_runtime_base_url", lambda *args, **kwargs: (args[0], None))
        self.assertEqual(main.validated_pinokio_worker_url(), "https://p40-worker.test:9443/pinokio")

        self.patch_settings(lan_pinokio_worker_tls_ca_file="")
        with self.assertRaises(main.HTTPException) as caught:
            main.validated_pinokio_worker_url()
        self.assertEqual(caught.exception.status_code, 503)

    def test_touch_rejects_a_different_scheduler_owner(self) -> None:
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
            asyncio.run(main.touch_pinokio_session(self.auth(), force=True))
        self.assertEqual(caught.exception.status_code, 409)

    def test_launcher_does_not_embed_a_runtime_secret(self) -> None:
        self.patch_settings(runtime_control_token="super-secret-runtime-token")
        html = main.pinokio_launcher_html()
        self.assertNotIn("super-secret-runtime-token", html)
        self.assertIn("/b1/pinokio/session/start", html)

    def test_native_pinokio_mutation_accepts_only_exact_https_origin(self) -> None:
        self.patch_settings(host_pinokio="pinokio.example.test")

        self.assertTrue(
            main.pinokio_same_origin_mutation(
                self.request(
                    host="pinokio.example.test",
                    origin="https://pinokio.example.test",
                    compatibility="pinokio-native",
                )
            )
        )
        self.assertFalse(
            main.pinokio_same_origin_mutation(
                self.request(
                    host="pinokio.example.test",
                    origin="https://attacker.example.test",
                    compatibility="pinokio-native",
                )
            )
        )
        self.assertFalse(
            main.pinokio_same_origin_mutation(
                self.request(
                    host="pinokio.example.test",
                    origin="https://pinokio.example.test",
                    compatibility=None,
                )
            )
        )
        self.assertFalse(
            main.pinokio_same_origin_mutation(
                self.request(host="pinokio.example.test", origin=None, compatibility="pinokio-native")
            )
        )

    def test_native_pinokio_mutation_accepts_exact_referer_with_same_origin_fetch_metadata(self) -> None:
        self.patch_settings(host_pinokio="pinokio.example.test")

        self.assertTrue(
            main.pinokio_same_origin_mutation(
                self.request(
                    host="pinokio.example.test",
                    origin=None,
                    compatibility="pinokio-native",
                    referer="https://pinokio.example.test/browser/update",
                    fetch_site="same-origin",
                )
            )
        )
        self.assertFalse(
            main.pinokio_same_origin_mutation(
                self.request(
                    host="pinokio.example.test",
                    origin=None,
                    compatibility="pinokio-native",
                    referer="https://attacker.example.test/",
                    fetch_site="same-origin",
                )
            )
        )
        self.assertFalse(
            main.pinokio_same_origin_mutation(
                self.request(
                    host="pinokio.example.test",
                    origin="https://attacker.example.test",
                    compatibility="pinokio-native",
                    referer="https://pinokio.example.test/browser/update",
                    fetch_site="same-origin",
                )
            )
        )

    def test_pinokio_csrf_alternative_requires_a_valid_browser_session(self) -> None:
        async def get_browser_session_by_hash(_session_hash: str) -> dict[str, str]:
            return {"csrf_token": "expected-token"}

        self.patch_settings(host_pinokio="pinokio.example.test", session_cookie_name="b1_ai_hub_session")
        self.patch_attr("database", SimpleNamespace(get_browser_session_by_hash=get_browser_session_by_hash))
        allowed = self.request(
            host="pinokio.example.test",
            origin="https://pinokio.example.test",
            compatibility="pinokio-native",
        )
        rejected = self.request(
            host="pinokio.example.test",
            origin="https://attacker.example.test",
            compatibility="pinokio-native",
        )

        self.assertIsNone(asyncio.run(main.csrf_failure_response(allowed)))
        failure = asyncio.run(main.csrf_failure_response(rejected))
        self.assertIsNotNone(failure)
        self.assertEqual(failure.status_code, 403)

    def test_proxy_headers_strip_b1_session_cookie_but_preserve_pinokio_cookies(self) -> None:
        self.patch_settings(
            runtime_control_token="runtime-token",
            session_cookie_name="b1_ai_hub_session",
            host_pinokio="pinokio.example.test",
        )
        request = main.Request(
            {
                "type": "http",
                "http_version": "1.1",
                "method": "GET",
                "scheme": "https",
                "path": "/",
                "raw_path": b"/",
                "query_string": b"",
                "headers": [
                    (
                        b"cookie",
                        b"b1_ai_hub_session=browser-secret; b1_pinokio_app_session=app-secret; pinokio_session=workspace-state",
                    ),
                    (b"authorization", b"Bearer app-token"),
                    (b"x-b1-pinokio-upstream-authorization", b"injected-token"),
                    (b"user-agent", b"test-client"),
                ],
                "client": ("192.0.2.20", 1234),
                "server": ("pinokio.example.test", 443),
            }
        )

        headers = main.pinokio_request_headers(request)

        self.assertEqual(headers["Cookie"], "pinokio_session=workspace-state")
        self.assertNotIn("browser-secret", str(headers))
        self.assertNotIn("app-secret", str(headers))
        self.assertEqual(headers["Authorization"], "Bearer runtime-token")
        self.assertEqual(headers["X-B1-Public-Host"], "pinokio.example.test")
        self.assertNotIn("X-B1-Pinokio-Upstream-Authorization", headers)

        app_headers = main.pinokio_request_headers(request, app_port=7860)
        self.assertEqual(app_headers["Authorization"], "Bearer runtime-token")
        self.assertEqual(app_headers["X-B1-Pinokio-Upstream-Authorization"], "Bearer app-token")

    def test_app_hostname_allows_only_safe_non_reserved_ports(self) -> None:
        self.patch_settings(host_pinokio="pinokio.example.test")
        self.assertEqual(main.pinokio_app_port_from_hostname("p-7860.pinokio.example.test"), 7860)
        self.assertEqual(main.pinokio_app_port_from_hostname("P-50000.PINOKIO.EXAMPLE.TEST"), 50000)
        self.assertIsNone(main.pinokio_app_port_from_hostname("p-8090.pinokio.example.test"))
        self.assertIsNone(main.pinokio_app_port_from_hostname("p-42000.pinokio.example.test"))
        self.assertIsNone(main.pinokio_app_port_from_hostname("p-7860.attacker.example"))
        self.assertIsNone(main.pinokio_app_port_from_hostname("p-22.pinokio.example.test"))

    def test_process_urls_are_rewritten_to_authenticated_app_hosts(self) -> None:
        self.patch_settings(host_pinokio="pinokio.example.test")
        payload = {
            "info": [
                {
                    "pid": 123,
                    "port": 7860,
                    "ip": "127.0.0.1:7860",
                    "url": "http://127.0.0.1:7860",
                    "protocol": "http",
                    "urls": {"http": ["http://127.0.0.1:7860"], "https": []},
                },
                {"pid": 456, "port": 8090, "url": "http://127.0.0.1:8090"},
            ]
        }

        rewritten = main.rewrite_pinokio_process_urls(payload)

        self.assertEqual(rewritten["info"][0]["url"], "https://p-7860.pinokio.example.test")
        self.assertEqual(rewritten["info"][0]["protocol"], "https")
        self.assertEqual(
            rewritten["info"][0]["urls"],
            {"http": [], "https": ["https://p-7860.pinokio.example.test"]},
        )
        self.assertEqual(rewritten["info"][1]["url"], "http://127.0.0.1:8090")

    def test_app_session_cookie_is_scoped_to_pinokio_subdomains(self) -> None:
        self.patch_settings(host_pinokio="pinokio.example.test", session_cookie_secure=True)
        response = main.Response()

        main.set_pinokio_app_session_cookie(response, "session-secret")

        header = response.headers["set-cookie"]
        self.assertIn("b1_pinokio_app_session=session-secret", header)
        self.assertIn("Domain=pinokio.example.test", header)
        self.assertIn("HttpOnly", header)
        self.assertIn("Secure", header)


if __name__ == "__main__":
    unittest.main()
