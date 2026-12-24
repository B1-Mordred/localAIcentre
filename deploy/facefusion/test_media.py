import fcntl
import json
import os
from pathlib import Path
import tempfile
import unittest

import b1_media as media


class MediaTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "output"
        self.out.mkdir()
        self.clip = self.out / "demo.mp4"
        self.clip.write_bytes(b"fixture")
        self.upload = self.root / "temp" / "gradio" / ("b"*64)
        self.upload.mkdir(parents=True)
        (self.upload / "input.mp4").write_bytes(b"source")
        (self.upload / "image.webp").write_bytes(b"preview")

    def get(self, name):
        return next(e for e in media.catalog(self.root).values() if e[0]["name"] == name)

    def test_allowed_files_only(self):
        (self.out / "private.txt").touch()
        (self.out / "link.mp4").symlink_to(self.clip)
        (self.out / "multi.mp4").touch()
        os.link(self.out / "multi.mp4", self.out / "multi2.mp4")
        (self.upload.parent / ("a"*64)).symlink_to(self.out)
        self.assertEqual({e[0]["name"] for e in media.catalog(self.root).values()}, {"input.mp4", "demo.mp4"})

    def test_rename_safety_and_stale_handle(self):
        original = self.get("demo.mp4")
        for value in ("../escape.mp4", "/demo.mp4", "x.mov", ".a.mp4", "a\nb.mp4", None):
            with self.assertRaises(media.Error):
                media.change(self.root, original, "rename", value)
        media.change(self.root, original, "rename", "Köln.mp4")
        self.clip.touch()
        with self.assertRaises(media.Error):
            media.change(self.root, original, "trash")
        self.assertTrue(self.clip.exists())
        self.assertEqual((self.out / "Köln.mp4").read_bytes(), b"fixture")

    def test_bin_restore_collision_and_purge(self):
        for name in ("demo.mp4", "input.mp4"):
            original = self.get(name)
            path = self.root.joinpath(*original[1], name)
            with self.assertRaises(media.Error):
                media.change(self.root, original, "purge")
            media.change(self.root, original, "trash")
            trash = self.get(name)
            self.assertTrue(trash[0]["trash"])
            path.touch()
            with self.assertRaises(FileExistsError):
                media.change(self.root, trash, "restore")
            path.unlink()
            media.change(self.root, trash, "restore")
            self.assertGreater(path.stat().st_size, 0)
            media.change(self.root, self.get(name), "trash")
            media.change(self.root, self.get(name), "purge")
        self.assertFalse(media.catalog(self.root))

    def test_job_inputs_and_outputs(self):
        folder = self.root / "jobs" / "queued"
        folder.mkdir(parents=True)
        job = {"steps":[{"args":{"target_path":"/data/temp/gradio/"+self.upload.name+"/input.mp4",
                                 "output_path":"/data/output/reserved.mp4"}}]}
        (folder / "test.json").write_text(json.dumps(job))
        with self.assertRaises(media.Error):
            media.change(self.root, self.get("input.mp4"), "trash")
        with self.assertRaises(media.Error):
            media.change(self.root, self.get("demo.mp4"), "rename", "reserved.mp4")

    def test_editor_and_render_lock(self):
        for name, busy in (("input.mp4", False), ("demo.mp4", True)):
            with self.assertRaises(media.Error):
                media.handle(self.root, dict(id=self.get(name)[0]["id"], action="trash", editor=True, busy=busy))
        with media.directory(self.root, ("output",)) as guard:
            fcntl.flock(guard, fcntl.LOCK_SH)
            with self.assertRaises(BlockingIOError):
                media.handle(self.root, dict(id=self.get("demo.mp4")[0]["id"], action="trash", editor=False, busy=False))

    def test_ranges(self):
        for header, expected in ((None,(0,9)), ("bytes=4-",(4,9)), ("bytes=-2",(7,9)),
                                 ("bytes=0-0",(0,1)), ("bytes=3-20",(3,9))):
            self.assertEqual(media.byte_range(header, 9), expected)
        for header in ("bytes=9-", "bytes=-0", "bytes=-", "bytes=3-1", "bytes=1-3,5-7"):
            with self.assertRaises(media.Error) as caught:
                media.byte_range(header, 9)
            self.assertEqual(caught.exception.status, 416)
