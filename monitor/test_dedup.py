import os
import shutil
import subprocess
import unittest
from unittest.mock import patch

from . import dedup
from . import service as s
from . import test_monitor as base


class TestDedup(unittest.TestCase):
    setUp = base.TestRouting.setUp
    ready = base.TestRouting.ready
    override = base.TestRouting.override

    def run_file(self, runner=base.success):
        self.ready()
        self.assertTrue(s.process_one(runner))
        return s.state(0, True)

    def copy(self):
        self.run_file()
        self.other = self.src.with_name("NEW-001.mp4")
        shutil.copyfile(self.src, self.other)

    def test_skip_archive_and_force(self):
        self.copy()
        self.override(dedup_archive=True, dedup_threads=2)
        s.initialize()
        state = self.run_file()
        self.assertEqual(state["counts"], {"success": 1, "duplicate": 1})
        hit = state["duplicates"]["items"][0]
        self.assertEqual(hit["method"], "sha256")
        self.assertTrue(os.path.samefile(hit["archive"], self.other))
        self.assertFalse(self.src.samefile(self.other))
        self.assertTrue(self.good.samefile(self.src))
        s.change({"action": "rescrape", "id": hit["id"]})
        self.assertEqual(self.run_file()["counts"], {"success": 2})
        self.assertTrue(self.other.exists() and self.src.exists())

    def test_renamed_success(self):
        self.run_file()
        self.src.rename(self.src.with_name("RENAMED.mp4"))
        self.assertEqual(self.run_file()["duplicates"]["items"][0]["method"], "inode")

    def test_failed_new_name(self):
        self.run_file(lambda p: (False, "no metadata"))
        self.assertTrue(self.bad.samefile(self.src))
        other = self.src.with_name("NEW-001.mp4")
        os.link(self.src, other)
        state = self.run_file()
        self.assertEqual(state["counts"], {"success": 1, "failed": 1})
        self.assertEqual(state["duplicates"]["total"], 0)
        self.assertTrue(self.src.samefile(other))
        self.assertTrue(self.bad.samefile(other))

    def test_stale(self):
        self.copy()
        self.good.unlink()
        self.assertEqual(self.run_file()["counts"], {"success": 2})

    def test_missing_nfo(self):
        self.copy()
        self.good.with_suffix(".nfo").unlink()
        self.assertEqual(self.run_file()["counts"], {"success": 2})

    def test_sample_collision(self):
        self.src.write_bytes(bytes(8 * 1024 * 1024))
        self.copy()
        with self.other.open("r+b") as f:
            f.seek(2 * 1024 * 1024)
            f.write(b"X")
        self.assertEqual(dedup.digest(self.src, "sample"), dedup.digest(self.other, "sample"))
        self.assertEqual(self.run_file()["counts"], {"success": 2})

    def test_sample_only(self):
        self.copy()
        self.override(dedup_full=False)
        state = self.run_file()
        self.assertEqual(state["counts"], {"success": 2})
        self.assertEqual(state["duplicates"]["items"][0]["method"], "sample")

    def test_disable(self):
        self.copy()
        self.override(dedup_enabled=False)
        self.assertEqual(self.run_file()["duplicates"]["total"], 0)

    def test_cached(self):
        self.copy()
        self.run_file()
        shutil.copyfile(self.src, self.src.with_name("NEW-002.mp4"))
        with patch.object(dedup, "digest", wraps=dedup.digest) as digest:
            self.assertEqual(self.run_file()["counts"]["duplicate"], 2)
            self.assertEqual(digest.call_count, 2)

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires ffmpeg")
    def test_video(self):
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=120x100:duration=3",
                "-c:v",
                "mpeg4",
                str(self.src),
            ],
            check=True,
        )
        self.run_file()
        other = self.src.with_name("NEW-001.mp4")
        subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(self.src), "-c:v", "mpeg4", "-q:v", "4", str(other)], check=True
        )
        self.override(dedup_visual=True)
        state = self.run_file()
        self.assertEqual(state["counts"], {"success": 2})
        self.assertEqual(state["duplicates"]["items"][0]["method"], "frames")
