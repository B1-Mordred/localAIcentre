"""Run in the offline image, on CPU, without models or real credentials."""
import base64
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock

from PIL import Image
import worker


def idle(**kwargs):
    return {**dict(name="Tesla P40", uuid="test", power_limit_w=125, temperature_c=33,
                   power_draw_w=12, memory_free_mib=22906, host_available_mib=92000,
                   memory_used_mib=0, swap=0, swap_max=0, oom=0, oom_kill=0,
                   host_used_bytes=1920, container_bytes=1024), **kwargs}


def png(fmt="PNG", size=(80, 60)):
    buf = io.BytesIO()
    Image.new("RGB", size).save(buf, fmt)
    return base64.b64encode(buf.getvalue()).decode("ascii")


class TestWanWorker(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.req = dict(mode="i2v", prompt="Sun on a red cup.", seed=245, resolution="384x256", frames=17, image=png())
        self.fence = dict(job_id="job_" + "1" * 32, epoch=31)
        self.task = worker.Task(**self.fence, directory=self.folder, before=idle())
        self.queue = worker.Queue()
        self.queue.current = self.task
        self.queue.last_epoch = 31

    def test_safety(self):
        for key, bad in dict(power_limit_w=124, temperature_c=88, memory_free_mib=1023, uuid="wrong",
                             host_available_mib=8191, oom=1, oom_kill=1, swap_max=1, swap=1,
                             power_draw_w=float("nan")).items():
            with self.subTest(key=key):
                self.assertIsNotNone(worker.gate(idle(**{key:bad}), idle()))
        self.assertIsNone(worker.gate(idle(temperature_c=87, memory_free_mib=1024, host_available_mib=8192), idle()))
        self.assertIsNotNone(worker.gate(idle(temperature_c=46)))

    def test_input_restrictions(self):
        for patch_ in (dict(image="!"), dict(image=png("JPEG")), dict(image=png(size=(10, 10))),
                       dict(prompt="@file"), dict(prompt="x\nnext"), dict(prompt="abc {1}"),
                       dict(seed=True), dict(frames=33), dict(cli="test"), dict(resolution="640x352")):
            with self.subTest(key=next(iter(patch_))), self.assertRaises((ValueError, OSError)):
                worker.prepare({**self.req, **patch_}, self.folder)
        self.assertFalse((self.folder / "request.json").exists())
        worker.prepare(self.req.copy(), self.folder)
        self.assertNotIn("image", json.loads((self.folder / "request.json").read_text()))

    def test_release_sample_preserves_sampler_evidence(self):
        proof = dict(solver="unipc", timesteps=[999, 899, 749, 499], estimates=4, fp32_video_sdpa=160)
        self.task.stats.update(proof)
        with patch.object(worker, "snapshot", return_value=idle()):
            self.task.sample()
        self.assertTrue(proof.items() <= self.task.state()["metrics"].items())

    def test_conditioning_is_explicit(self):
        text = {k: v for k, v in self.req.items() if k != "image"}
        for row in (text, {**text, "mode": "bad"}, {**self.req, "mode": "t2v"},
                    {k: v for k, v in self.req.items() if k != "mode"}):
            with self.assertRaises(ValueError):
                worker.prepare(row, self.folder)
        request = dict(text, mode="t2v")
        worker.prepare(request, self.folder)
        self.assertEqual(json.loads((self.folder / "request.json").read_text()), request)
        self.assertFalse((self.folder / "input.png").exists())
        for mode, image in (("t2v", None), ("i2v", "a.png")):
            config = worker.render.settings(dict(text, mode=mode), image)
            self.assertEqual(config["model_type"], f"b1_wan22_{mode}")
            self.assertEqual(config.get("image_start"), image)
            self.assertEqual(config["image_prompt_type"], "S" if image else "")
            self.assertTrue(all(mode in name for name in config["activated_loras"]))
            self.assertTrue(all(mode.upper() in name for name in worker.render.weights(mode)[0]))
            with self.assertRaises(ValueError):
                worker.render.settings(dict(text, mode=mode), None if image else "a.png")

    def test_stale_commands_do_not_renew_stop_or_fetch(self):
        before = self.task.ping
        for stale in ({**self.fence, "epoch":30}, {**self.fence, "job_id":"job_"+"2"*32}):
            for action in ("close", "heartbeat", "preview", "fetch"):
                self.assertEqual(self.queue.job(action, stale)[0], 404)
            self.assertEqual(self.queue.control("cancel", stale)[0], 409)
        for action in ("recover", "unload", "warm", "load"):
            self.assertEqual(self.queue.control(action, {})[0], 409)
        self.assertEqual(self.queue.job("start", dict(self.fence, epoch=32))[0], 409)
        self.assertFalse(self.task.cancel.is_set())
        self.assertEqual(self.task.ping, before)
        self.assertEqual(self.queue.job("heartbeat", self.fence)[0], 200)

    def test_preview_observes_one_clean_frame_without_changing_unipc_output(self):
        import sys
        import torch
        from types import SimpleNamespace
        frame = torch.arange(5.).view(1, 1, 5, 1, 1).expand(1, 16, 5, 32, 48)
        result = SimpleNamespace(pred_original_sample=frame, prev_sample=frame + 10)
        snapshot = result.prev_sample.clone()
        unipc = SimpleNamespace(FlowUniPCMultistepScheduler=type("UniPC", (), {
            "step": lambda *_: result, "model_outputs": [frame], "predict_x0": True}))
        module = SimpleNamespace(generate_preview=lambda _, payload: payload)
        with patch.dict(sys.modules, {"wgp": module,
                                      "shared.utils.fm_solvers_unipc": unipc}):
            trace = worker.render.install_frame_preview()
            self.assertIsNone(module.generate_preview("a", "initial"))
            solver = unipc.FlowUniPCMultistepScheduler()
            self.assertIs(solver.step(None, 999, None), result)
            self.assertEqual(trace, {"solver": "unipc", "timesteps": [999], "estimates": 1})
            sample = module.generate_preview("a", "noisy")
            self.assertEqual(tuple(sample.shape), (16, 1, 32, 48))
            self.assertTrue(torch.all(sample == 2))
            self.assertTrue(torch.equal(snapshot, result.prev_sample))

    def test_finish_retention_and_epoch_reuse(self):
        self.task.done.set()
        self.task.ping -= worker.RETENTION + 1
        self.queue.expire()
        self.assertIsNone(self.queue.current)
        self.assertFalse(self.folder.exists())
        self.assertEqual(self.queue.job("start", self.fence)[0], 409)
        self.assertEqual(self.queue.job("start", dict(self.fence, epoch=True))[0], 422)

    def test_child_orphan_is_killed_and_release_checked(self):
        self.task.ping = time.monotonic() - worker.HEARTBEAT - 1
        proc = Mock(pid=999999, poll=Mock(return_value=None))
        with patch.object(worker.sp, "Popen", return_value=proc), patch.object(worker.os, "killpg") as kill, \
                patch.object(worker, "snapshot", return_value=idle()):
            self.task.run(self.req)
        kill.assert_called_once_with(proc.pid, worker.signal.SIGKILL)
        self.assertTrue(self.task.done.is_set())
        self.assertEqual(self.task.error, "lost_owner")
        self.assertEqual(self.task.stats["released_mib"], 22906)
        self.assertEqual(self.queue.job("fetch", self.fence)[0], 404)
        self.assertEqual(self.queue.job("close", self.fence)[0], 200)

    def test_unverified_release_fails_closed(self):
        self.task.done.set()
        self.assertEqual(self.queue.control("recover", {})[0], 503)
        self.assertEqual(self.queue.job("close", self.fence)[0], 503)


if __name__ == "__main__":
    unittest.main()
