"""Protocol tests, no model or GPU required. Run inside the Strata image."""
import asyncio
import json
import unittest
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import bridge


class BridgeTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = bridge.Engine()
        await self.engine.client.aclose()
        self.seen = []
        self.count = 23
        self.engine.client = httpx.AsyncClient(base_url=bridge.LOCAL, transport=httpx.MockTransport(self.handle))
        self.engine.ready = True
        self.enterContext(patch.object(self.engine, "alive", return_value=True))
        self.engine.stop = AsyncMock()
        self.addAsyncCleanup(self.engine.close)
        self.token = "not-a-production-token-" * 2
        bridge.app.state.engine = self.engine
        bridge.app.state.token = self.token.encode()
        self.api = httpx.AsyncClient(transport=httpx.ASGITransport(app=bridge.app), base_url="http://test",
                                     headers={"Authorization": "Bearer " + self.token})
        self.addAsyncCleanup(self.api.aclose)
        self.data = {"model": bridge.MODEL, "messages": [{"role": "user", "content": "test"}]}

    @staticmethod
    def profile():
        return dict(args=["--max-context", "32768", "--vram-reserve-mib", "1920",
                          "--ram-keep-gib", "6", "--kv", "int8", "--prefill", "512"],
                    env={"STRATA_KV_AUTO_RESIDENT": "0", "STRATA_PREFILL_LM_MARGIN_MIB": "1088"},
                    qwen4_mtp_mode="off")

    def test_only_fixed_32k_profile_is_ready(self):
        self.assertEqual(bridge.WINDOW, 32768)
        self.assertTrue(bridge.matches_profile(self.profile()))
        for extra in (["--kv-grow"], ["--kv-resident", "8192"], ["--max-context", "8192"], ["--mtp", "draft"]):
            cfg = self.profile()
            cfg["args"].extend(extra)
            self.assertFalse(bridge.matches_profile(cfg))
        cfg = self.profile()
        cfg["args"][1] = "8192"
        self.assertFalse(bridge.matches_profile(cfg))
        self.assertFalse(bridge.matches_profile({**self.profile(), "qwen4_mtp_mode": "auto"}))
        self.assertFalse(bridge.matches_profile({**self.profile(), "env": {}}))

    def handle(self, request):
        self.seen.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"service": "strata", "max_context": bridge.WINDOW, "loaded": True})
        if request.url.path == "/v1/tokenize":
            return httpx.Response(200, json={"count": self.count, "max_model_len": bridge.WINDOW})
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, headers={"content-type":"text/event-stream"}, content=b"data: [DONE]\n\n")
        return httpx.Response(200, json={"choices":[{"message":{"content":"OK"}}]})

    async def test_prepared_checks_converted_outputs_and_revision(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            profile = root / "compact.json"
            base = root / "main/compact"
            self.enterContext(patch.multiple(bridge, PROFILE=profile, WEIGHTS=root,
                ENGINE=Path("/bin/sh"), CLI=Path("/bin/sh"),
                MANIFEST={"files": [{"path": "main.strata", "size_bytes": 1}]}))
            self.assertEqual((await self.api.get("/readyz")).status_code, 503)
            for name in ("Compact.gguf", "profile.bin", "pack/native_experts.txt", "pack/tokenizer/vocab.json",
                         "mtp/rt/dense.bin", "mtp/rt/dense.txt", "mtp/rt/experts.txt"):
                (base / name).parent.mkdir(parents=True, exist_ok=True)
                (base / name).write_bytes(b"x")
            (root / "main.strata").write_bytes(b"s")
            profile.write_text(json.dumps({**self.profile(), "model_name": bridge.MODEL, "exe": "/bin/sh",
                                           "host": "127.0.0.1", "port": 8765}))
            self.assertEqual((await self.api.get("/readyz")).status_code, 200)
            (base / "mtp/rt/experts.txt").write_bytes(b"")
            self.assertEqual((await self.api.get("/readyz")).status_code, 503)

    async def test_authorization_and_revision(self):
        for path in ("/b1/runtime/load", "/v1/chat/completions"):
            r = await self.api.post(path, headers={"Authorization": "Bearer bad"}, json=self.data)
            self.assertEqual(r.status_code, 401)
        self.assertEqual((await self.api.post("/b1/runtime/load", json=self.data)).status_code, 404)
        self.assertEqual((await self.api.post("/v1/chat/completions", json={**self.data, "model": "other"})).status_code, 404)
        self.assertFalse(self.seen)

    async def test_malformed_model_id(self):
        r = await self.api.post("/v1/chat/completions", json={**self.data, "model": ["not-a-model"]})
        self.assertEqual(r.status_code, 404)
        self.assertFalse(self.seen)

    async def test_budget_and_context_overflow(self):
        r = await self.api.post("/b1/runtime/context", json={**self.data, "max_tokens": 256})
        self.assertEqual(r.json()["n_prompt_tokens"], self.count)
        self.assertEqual(r.json()["context_tokens"], 32768)
        self.assertEqual(r.json()["input_limit_tokens"], 32256)
        self.count = 24321
        r = await self.api.post("/v1/chat/completions", json=self.data)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["error"]["code"], "context_budget_exceeded")
        self.assertEqual([x.url.path for x in self.seen], ["/v1/tokenize"] * 2)
        self.assertFalse(self.engine.active)

    async def test_32k_full_window_and_one_token_overflow(self):
        self.count = 32384
        msg = {**self.data, "max_tokens": 128}
        ok = await self.api.post("/v1/chat/completions", json=msg)
        self.assertEqual(ok.status_code, 200)
        self.count += 1
        too_long = await self.api.post("/v1/chat/completions", json=msg)
        self.assertEqual(too_long.status_code, 400)
        self.assertEqual(too_long.json()["error"]["input_limit_tokens"], 32384)

    async def test_closed_when_not_loaded_or_already_active(self):
        self.engine.ready = False
        self.assertEqual((await self.api.post("/v1/chat/completions", json=self.data)).status_code, 503)
        self.engine.active = True
        self.assertEqual((await self.api.post("/v1/chat/completions", json=self.data)).status_code, 409)
        self.assertEqual((await self.api.post("/b1/runtime/unload")).status_code, 409)
        r = await self.api.post("/b1/runtime/cancel")
        self.assertEqual(r.status_code, 200)
        self.engine.stop.assert_awaited_once()
        self.assertFalse(self.seen)

    async def test_stream_and_non_stream_cleanup(self):
        for stream in (False, True):
            r = await self.api.post("/v1/chat/completions", json={
                **self.data, "stream": stream, "strata_mcp": True, "b1_resolved_model_version": bridge.REF})
            self.assertEqual(r.status_code, 200)
            self.assertIn("[DONE]" if stream else "OK", r.text)
            self.assertFalse(self.engine.active)
        self.engine.stop.assert_not_awaited()
        for request in self.seen:
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("strata_mcp", json.loads(request.content))
            self.assertNotIn("b1_resolved_model_version", json.loads(request.content))

    async def test_no_local_files_or_images(self):
        data = {**self.data, "messages": [{"role":"user", "content":[{"type":"image_url", "image_url":"file:///tmp/no"}]}]}
        r = await self.api.post("/v1/chat/completions", json=data)
        self.assertEqual(r.status_code, 422)
        self.assertFalse(self.seen)

    async def test_disconnect_before_headers_releases_engine(self):
        async def broken_send(message):
            raise OSError("receiver went away")
        response = httpx.Response(200, content=b"data: [DONE]\n\n")
        relay = bridge.Relay(response, self.engine)
        self.engine.active = True
        with self.assertRaises(Exception):
            await relay({"type": "http", "asgi": {"spec_version": "2.4"}}, AsyncMock(), broken_send)
        self.assertFalse(self.engine.active)
        self.engine.stop.assert_awaited_once()
        self.assertTrue(response.is_closed)


if __name__ == "__main__":
    unittest.main()
