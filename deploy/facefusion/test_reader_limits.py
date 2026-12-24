"""Run in the unprivileged, offline FaceFusion image on temporary test patterns."""
import concurrent.futures
import shutil
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from facefusion import ffmpeg, frame_store, video_manager as manager, vision

CG = Path('/sys/fs/cgroup')
READERS = manager.VIDEO_POOL_SET['reader']


def task_count():
    return int((CG / 'pids.current').read_text())


def children():
    return [int(pid) for f in Path('/proc/self/task').glob('*/children')
            if f.exists() for pid in f.read_text().split()]


class PreviewTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.clips = [str(Path(temp.name) / f'{i}.mp4') for i in range(10)]
        subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i',
                        'testsrc2=size=480x270:rate=25:duration=2', '-filter_threads', '2',
                        '-threads', '4', '-c:v', 'libx264', '-g', '25', cls.clips[0]],
                       check=True, timeout=20)
        for dest in cls.clips[1:]:
            shutil.copyfile(cls.clips[0], dest)
        cls.initial = (CG / 'pids.events').read_text()

    def tearDown(self):
        manager.clear_video_readers()
        self.assertFalse(READERS)
        self.assertFalse(frame_store.FRAME_STORE_SET)
        self.assertEqual(children(), [])
        self.assertEqual(self.initial, (CG / 'pids.events').read_text())

    def test_switch_and_seek(self):
        baseline = peak = task_count()
        threads = []
        last = []
        for clip in self.clips:
            first = vision.read_video_frame(clip, 3)
            self.assertEqual(first.shape, (270, 480, 3))
            self.assertTrue(all(p.poll() is not None and p.stdout.closed for p in last))
            self.assertFalse(frame_store.FRAME_STORE_SET)
            window = vision.select_video_frames(clip, 3)
            np.testing.assert_array_equal(first, window[2])
            self.assertFalse(np.array_equal(vision.read_video_frame(clip, 22), first))
            np.testing.assert_array_equal(vision.read_video_frame(clip, 3), first)
            self.assertEqual(len(READERS), 2)
            last = [r['process'] for r in READERS.values()]
            self.assertCountEqual(children(), [p.pid for p in last])
            for p in last:
                threads.append(len(list(Path(f'/proc/{p.pid}/task').iterdir())))
            peak = max(peak, task_count())
        print('10 switches: baseline tasks', baseline, 'max sampled tasks', peak,
              'max threads per FFmpeg', max(threads))
        self.assertLessEqual(max(threads), 32)
        self.assertLessEqual(peak - baseline, 64)

    def test_overlap_and_target_clear(self):
        from facefusion.uis.components import target
        gate = threading.Barrier(8, timeout=15)

        def read(i):
            gate.wait()
            if i % 2:
                return vision.select_video_frames(self.clips[0], 10)[2]
            return vision.read_video_frame(self.clips[0], 10)

        with concurrent.futures.ThreadPoolExecutor(8) as pool:
            result = list(pool.map(read, range(8)))
        for frame in result[1:]:
            np.testing.assert_array_equal(frame, result[0])
        self.assertEqual(len(children()), 2)
        with patch.dict(manager.VIDEO_POOL_SET['writer'], {'active': object()}), \
                patch.object(target, 'state_manager'), patch.object(target, 'gradio'):
            target.update(None)
            self.assertIn('active', manager.VIDEO_POOL_SET['writer'])
            self.assertFalse(READERS)

    def test_pressure_refuses_spawn_and_recovers_after_failed_seek(self):
        vision.read_video_frame(self.clips[0], 16)
        with patch.object(Path, 'read_text', side_effect=['1024', '900']), \
                patch.object(ffmpeg, 'open_ffmpeg') as spawn:
            with self.assertRaisesRegex(RuntimeError, 'thread capacity'):
                vision.read_video_frame(self.clips[0], 0)
            spawn.assert_not_called()
        self.assertFalse(READERS)
        self.assertEqual(children(), [])
        self.assertIsNotNone(vision.read_video_frame(self.clips[0], 0))

    def test_context_limit(self):
        for i in range(5):
            with manager.use_reader(self.clips[0], str(i)):
                self.assertLessEqual(len(children()), 2)
                self.assertLessEqual(len(READERS), 2)


if __name__ == '__main__':
    unittest.main()
