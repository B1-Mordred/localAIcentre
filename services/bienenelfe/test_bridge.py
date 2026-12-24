"""Protocol tests, no model or GPU required. Run inside the Bienenelfe image."""
import json
import unittest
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

    def handle(self, request):
        self.seen.append(request)
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/props":
            return httpx.Response(200, json={"default_generation_settings": {"n_ctx": self.window},
                "model_alias": bridge.MODEL, "total_slots": 1, "chat_template": "thinking_disabled"})
        if request.url.path == "/apply-template":
            return httpx.Response(200, json={"prompt": "formatted with template"})
        if request.url.path == "/tokenize":
            self.assertEqual(json.loads(request.content), {"content": "formatted with template",
                                                           "add_special": True, "parse_special": True})
            return httpx.Response(200, json={"tokens": [42] * self.count})
        self.assertEqual(request.url.path, "/v1/chat/completions")
        if json.loads(request.content).get("stream"):
            return httpx.Response(200, headers={"content-type":"text/event-stream"}, content=b"data: [DONE]\n\n")
        return httpx.Response(200, json={"choices":[{"message":{"content":"OK"}}]})

    async def test_fixed_profile_and_readiness(self):
        args = bridge.command()
        for arg, value in (("--ctx-size", "32768"), ("--parallel", "1"), ("--alias", bridge.MODEL),
                           ("--moe-cache-mib", "896"), ("--host", "127.0.0.1")):
            self.assertEqual(args[args.index(arg) + 1], value)
        self.assertIn("--no-context-shift", args)
        self.window = 8192
        self.assertFalse(await self.engine.healthy())
        self.window = 32768
        self.assertTrue(await self.engine.healthy())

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
        self.assertEqual([x.url.path for x in self.seen], ["/apply-template", "/tokenize"] * 2)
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
                **self.data, "stream": stream, "lora": True, "b1_resolved_model_version": bridge.REF})
            self.assertEqual(r.status_code, 200)
            self.assertIn("[DONE]" if stream else "OK", r.text)
            self.assertFalse(self.engine.active)
        self.engine.stop.assert_not_awaited()
        for request in self.seen:
            self.assertNotIn("authorization", request.headers)
            self.assertNotIn("lora", json.loads(request.content))
            self.assertNotIn("b1_resolved_model_version", json.loads(request.content))

    def test_effort_defaults_alias_and_safe_tools(self):
        for opts, expected in (({}, "low"), ({"max_tokens": 511}, "none"),
                               ({"max_completion_tokens": 512}, "low"),
                               ({"max_tokens": 12, "enable_thinking": True}, "low"),
                               ({"chat_template_kwargs": {"enable_thinking": False}}, "none"),
                               ({"reasoning_effort": "max"}, "high")):
            data = bridge.generation_payload({**self.data, "model": bridge.MANIFEST["aliases"][0],
                "tools": [{"type": "function", "function": {"name": "time"}}],
                "cache_prompt": True, "id_slot": 4, "logit_bias": {}, **opts})
            self.assertEqual(data["model"], bridge.MODEL)
            self.assertEqual(data["tools"][0]["function"]["name"], "time")
            self.assertEqual(data["reasoning_effort"], expected)
            self.assertEqual(data["chat_template_kwargs"]["enable_thinking"], expected != "none")
            self.assertFalse(data["cache_prompt"])
            self.assertNotIn("id_slot", data)
            self.assertNotIn("logit_bias", data)

    async def test_invalid_options_and_limits_never_reach_engine(self):
        for opts, status in (({"reasoning_effort": "invalid"}, 422),
                             ({"enable_thinking": "true"}, 422),
                             ({"b1_resolved_model_version": "other@0"}, 404),
                             ({"max_tokens": 42, "n_predict": 1}, 400)):
            r = await self.api.post("/v1/chat/completions", json={**self.data, **opts})
            self.assertEqual(r.status_code, status)
        self.assertFalse(self.seen)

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
