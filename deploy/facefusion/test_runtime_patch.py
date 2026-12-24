from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from facefusion import content_analyser, core, state_manager
from facefusion.jobs import job_manager, job_runner
from facefusion.uis.components import execution


class ProviderPolicyTests(unittest.TestCase):
    def test_empty_or_unqualified_provider_selection_normalizes_to_cuda(self) -> None:
        execution.resolve_file_paths = lambda _pattern: []
        execution.get_processors_modules = lambda _paths: []
        for module in (
            execution.content_analyser,
            execution.face_classifier,
            execution.face_detector,
            execution.face_landmarker,
            execution.face_masker,
            execution.face_recognizer,
            execution.voice_extractor,
        ):
            module.clear_inference_pool = lambda: None
        execution.update_execution_providers([])
        self.assertEqual(state_manager.STATE_SET["ui"].get("execution_providers"), ["cuda"])
        execution.update_execution_providers(["tensorrt", "cpu", "cuda"])
        self.assertEqual(state_manager.STATE_SET["ui"].get("execution_providers"), ["cuda"])


class DisabledContentAnalysisTests(unittest.TestCase):
    def test_analyser_publishes_no_models_or_downloads(self) -> None:
        self.assertEqual(content_analyser.create_static_model_set("full"), {})
        self.assertEqual(content_analyser.collect_model_downloads(), ({}, {}))
        self.assertEqual(content_analyser.get_inference_pool(), {})
        self.assertTrue(content_analyser.pre_check())

    def test_image_video_frame_and_stream_analysis_are_disabled(self) -> None:
        marker = object()
        self.assertFalse(content_analyser.analyse_frame(marker))
        self.assertFalse(content_analyser.analyse_stream(marker, 25.0))
        self.assertFalse(content_analyser.analyse_image("not-read.jpg"))
        self.assertFalse(content_analyser.analyse_video("not-read.mp4", 0, 250))
        self.assertTrue(core.common_pre_check())


class JobRecoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.jobs_path = str(Path(self.temp_dir.name) / "jobs")
        self.assertTrue(job_manager.init_jobs(self.jobs_path))

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def create_queued_job(self, job_id: str) -> None:
        self.assertTrue(job_manager.create_job(job_id))
        self.assertTrue(job_manager.add_step(job_id, {"output_path": str(Path(self.temp_dir.name) / "output.jpg")}))
        self.assertTrue(job_manager.submit_job(job_id))

    def test_exception_marks_step_and_job_failed(self) -> None:
        self.create_queued_job("exceptional")

        def fail(_job_id: str, _step_index: int, _step_args: dict) -> bool:
            raise RuntimeError("expected test failure")

        with self.assertRaisesRegex(RuntimeError, "expected test failure"):
            job_runner.run_job("exceptional", fail)
        self.assertIn("exceptional", job_manager.find_job_ids("failed"))
        self.assertEqual(job_manager.get_steps("exceptional")[0]["status"], "failed")

    def test_startup_reconciles_interrupted_started_job(self) -> None:
        self.create_queued_job("interrupted")
        self.assertTrue(job_manager.set_step_status("interrupted", 0, "started"))
        job_manager.RECOVERED_PATHS.clear()  # Fresh interpreter after an interrupted render.
        self.assertTrue(job_manager.init_jobs(self.jobs_path))
        self.assertIn("interrupted", job_manager.find_job_ids("failed"))
        self.assertEqual(job_manager.get_steps("interrupted")[0]["status"], "failed")

    def test_submit_does_not_reconcile_live_jobs(self) -> None:
        self.create_queued_job("active")
        self.assertTrue(job_manager.set_step_status("active", 0, "started"))
        self.assertTrue(job_manager.init_jobs(self.jobs_path))
        self.assertEqual(job_manager.get_steps("active")[0]["status"], "started")
        self.assertIn("active", job_manager.find_job_ids("queued"))

    def test_render_signals_are_paired_on_failure(self) -> None:
        import socket
        from unittest.mock import patch
        from facefusion import b1_render

        self.create_queued_job("abort")
        reader, writer = socket.socketpair(type=socket.SOCK_DGRAM)
        reader.settimeout(1)
        with reader, writer, patch.object(b1_render, "_channel", writer):
            def failing(*args):
                self.assertEqual(reader.recv(16), b"1")
                b1_render.progress()
                raise RuntimeError("fail")
            with self.assertRaisesRegex(RuntimeError, "fail"):
                job_runner.run_job("abort", failing)
            self.assertEqual(reader.recv(16), b"0")

    def test_outputs_do_not_collide(self) -> None:
        from unittest.mock import patch
        from facefusion.uis import ui_helper
        with patch.object(ui_helper, "is_image", return_value=True):
            a, b = [ui_helper.suggest_output_path("/data/output", "input.png") for _ in range(2)]
        self.assertNotEqual(a, b)
        self.assertEqual(Path(a).parent, Path("/data/output"))


if __name__ == "__main__":
    unittest.main()
