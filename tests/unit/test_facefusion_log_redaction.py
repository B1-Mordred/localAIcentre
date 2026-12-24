from __future__ import annotations

import logging
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "services" / "control-plane"))

from app import run  # noqa: E402


class FaceFusionLogRedactionTests(unittest.TestCase):
    def test_redacts_decoded_and_encoded_gradio_file_paths(self) -> None:
        for path in (
            "/gradio_api/file=/data/temp/gradio/token/private-name.mp4",
            "/gradio_api/file%3D/data/temp/gradio/token/private-name.mp4",
            "/facefusion/ui/gradio_api/file=/data/temp/gradio/token/private-name.mp4",
        ):
            with self.subTest(path=path):
                redacted = run.redact_sensitive_request_path(path)
                self.assertNotIn("private-name", redacted)
                self.assertTrue(redacted.endswith("REDACTED"))

    def test_preserves_unrelated_paths(self) -> None:
        path = "/v1/chat/completions?model=deepseek-quality"
        self.assertEqual(run.redact_sensitive_request_path(path), path)

    def test_filter_redacts_uvicorn_access_log_arguments(self) -> None:
        record = logging.LogRecord(
            "uvicorn.access",
            logging.INFO,
            __file__,
            1,
            '%s - "%s %s HTTP/%s" %d',
            ("192.0.2.1", "GET", "/gradio_api/file%3D/data/private.jpg", "1.1", 200),
            None,
        )
        self.assertTrue(run.SensitiveRequestPathFilter().filter(record))
        self.assertNotIn("private.jpg", record.getMessage())
        self.assertIn("REDACTED", record.getMessage())

    def test_uvicorn_handlers_install_the_filter(self) -> None:
        config = run.uvicorn_log_config()
        self.assertIn("b1_sensitive_request_paths", config["filters"])
        for handler in config["handlers"].values():
            self.assertIn("b1_sensitive_request_paths", handler["filters"])


if __name__ == "__main__":
    unittest.main()
