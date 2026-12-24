"""Protocol fixtures only. Do not send a request to a model during these tests."""
import json
import os
import unittest
from unittest.mock import patch

import httpx
import measure


class StreamAccounting(unittest.TestCase):
    def setUp(self):
        def status(text, done):
            return {"event": {"type": "status", "data": {"description": text, "done": done}}}

        self.chunks = [
            status("Waiting for the B1 worker", False),
            status("B1 worker acquired", True),
            {"choices": [{"delta": {"role": "assistant", "reasoning_content": "ignored"}}]},
            {"choices": [{"delta": {"content": "   "}}]},
            {"choices": [{"delta": {"content": "Küste"}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
            {"usage": {"prompt_tokens": 58, "completion_tokens": 128},
             "timings": {"predicted_per_second": 9.5, "cache_n": 1, "private": "not for report"}},
            "[DONE]",
        ]

    def run_stream(self):
        def respond(request):
            self.assertTrue(request.headers["x-chat"].startswith("b1-compact-perf-"))
            body = json.loads(request.content)
            self.assertEqual(body["model"], measure.MODEL)
            self.assertEqual(body["b1_tools"], [])
            self.assertEqual(body["temperature"], 0)
            self.assertTrue(body["stream"])
            self.assertEqual(body["max_tokens"], 128)
            lines = [": keep-alive"] + ["data: " + (c if isinstance(c, str) else json.dumps(c)) for c in self.chunks]
            return httpx.Response(200, text="\n\n".join(lines) + "\n\n")

        with httpx.Client(transport=httpx.MockTransport(respond), base_url="http://test/v1/") as c:
            with patch.dict(os.environ, FORWARD_SESSION_INFO_HEADER_CHAT_ID="X-Chat"):
                return measure.measure(c, "fixture only")

    def test_only_visible_text_starts_timer(self):
        with patch.object(measure, "time") as clock:
            clock.monotonic.side_effect = range(9)
            r = self.run_stream()
        self.assertEqual([r[k] for k in ("waiting_s", "acquired_s", "ttft_s", "total_s")], [1, 2, 5, 8])
        self.assertEqual(r["engine"], {"predicted_per_second": 9.5, "cache_n": 1})
        self.assertEqual(r["e2e_tps"], 16)
        self.assertNotIn("Küste", repr(r))

    def test_wrong_device_rejected(self):
        self.chunks[1]["event"]["data"]["description"] = "P40 worker acquired"
        with self.assertRaisesRegex(RuntimeError, "expected B1"):
            self.run_stream()

    def test_missing_done_rejected(self):
        self.chunks.pop()
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.run_stream()

    def test_missing_text_rejected(self):
        self.chunks.pop(4)
        with self.assertRaisesRegex(RuntimeError, "visible=False"):
            self.run_stream()

    def test_error_after_first_token_rejected(self):
        self.chunks.insert(5, {"error": {"code": "interrupted", "message": "discard me"}})
        with self.assertRaisesRegex(RuntimeError, "interrupted") as caught:
            self.run_stream()
        self.assertNotIn("discard me", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
