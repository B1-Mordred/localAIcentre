import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi import HTTPException, Request

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "services" / "control-plane"))
from app import main as m


class LibraryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.auth = m.AuthContext("fixture", m.Role.ADMIN, frozenset({"*"}), session_id="test", csrf_token="fixture")
        self.key = "c" * 64

    def request(self, method="GET", headers=(), body=b""):
        async def receive():
            return {"type":"http.request", "body":body, "more_body":False}
        return Request({"type":"http", "method":method, "path":"/b1/facefusion/media/list",
                        "headers":list(headers)}, receive)

    def test_links(self):
        self.assertIn('href="/b1/facefusion/library"', m.facefusion_launcher_html())
        self.assertNotIn("/b1/facefusion/library", m.pinokio_launcher_html())

    async def test_login_and_permissions(self):
        with patch.object(m, "optional_authenticate", AsyncMock(return_value=None)):
            response = await m.facefusion_library(self.request())
            self.assertEqual(response.status_code, 303)
            self.assertEqual(response.headers["location"], "/b1/facefusion/launcher?library=1")
        operator = m.AuthContext("fixture", m.Role.OPERATOR, frozenset())
        with self.assertRaises(HTTPException) as exc:
            await m.facefusion_media("list", self.request(), operator)
        self.assertEqual(exc.exception.status_code, 403)

    async def test_only_allowlisted_routes_and_csrf(self):
        for op, method, code in (("trash/"+self.key,"GET",404),("play/../private","GET",404),
                                 ("list","POST",404),("purge/"+self.key,"POST",403)):
            with self.assertRaises(HTTPException) as exc:
                await m.facefusion_media(op, self.request(method), self.auth)
            self.assertEqual(exc.exception.status_code, code)

    async def test_range_proxy_no_session_or_secret_forwarding(self):
        def reply(request):
            self.assertEqual(request.headers["range"],"bytes=4-6")
            self.assertEqual(request.headers["accept-encoding"],"identity")
            self.assertNotIn("cookie",request.headers)
            self.assertEqual(request.url.path, "/facefusion/b1/media/play/"+self.key)
            return httpx.Response(206, headers={"Content-Range":"bytes 4-6/7", "Content-Length":"3",
                                  "Set-Cookie":"forbidden", "Accept-Ranges":"bytes"}, stream=httpx.ByteStream(b"ure"))
        client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(m, "validated_facefusion_worker_url", return_value="https://fixture/facefusion"), \
             patch.object(m.httpx, "AsyncClient", return_value=client), \
             patch.object(m, "touch_facefusion_session") as lease:
            req = self.request(headers=[(b"range",b"bytes=4-6"), (b"cookie",b"fixture")])
            response = await m.facefusion_media("play/"+self.key, req, self.auth)
            self.assertEqual(response.status_code,206)
            self.assertNotIn("set-cookie",response.headers)
            self.assertEqual(response.headers["content-range"],"bytes 4-6/7")
            self.assertEqual(b"".join([part async for part in response.body_iterator]), b"ure")
            lease.assert_not_called()
            self.assertTrue(client.is_closed)

    async def test_confirmed_mutation_audited(self):
        body = ('{"confirm":"' + self.key + '"}').encode()
        def reply(request):
            self.assertEqual(request.content.replace(b" ", b""),body)
            self.assertNotIn("x-b1-csrf",request.headers)
            return httpx.Response(200,stream=httpx.ByteStream(b'{"ok":true}'))
        client = httpx.AsyncClient(transport=httpx.MockTransport(reply))
        with patch.object(m, "validated_facefusion_worker_url", return_value="https://fixture/facefusion"), \
             patch.object(m.httpx, "AsyncClient", return_value=client), \
             patch.object(m, "record_audit_event") as audit:
            req = self.request("POST", [(b"x-b1-csrf",b"fixture")],body)
            response = await m.facefusion_media("trash/"+self.key, req, self.auth)
            self.assertEqual(b"".join([chunk async for chunk in response.body_iterator]), b'{"ok":true}')
            audit.assert_awaited_once_with(self.auth,"facefusion.media_trash",target_type="media",target_id=self.key)
