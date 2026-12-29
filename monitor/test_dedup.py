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
        self.assertEqual(state["counts"], {"success": 1, "resolved": 1})
        self.assertEqual(state["duplicates"]["total"], 0)
        self.assertTrue(self.src.samefile(other))
        self.assertFalse(self.bad.exists())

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

    def fail_once(self):
        self.run_file(lambda p: (False, "previous failure"))
        self.other = self.src.with_name("renamed.mp4")

    def test_move_and_prune(self):
        self.fail_once()
        self.src.rename(self.other)
        s.initialize()
        state = self.run_file()
        self.assertEqual(state["counts"], {"resolved": 1, "success": 1})
        self.assertTrue(self.other.is_file())
        self.assertFalse(self.bad.parent.parent.exists())
        self.assertTrue((s.MEDIA / "B").is_dir())
        history = next(j for j in state["jobs"] if j["status"] == "resolved")
        self.assertIn("previous failure", history["note"])
        self.assertIn("关联成功 #2", history["note"])
        self.override(show_resolved=False)
        self.assertEqual(s.state()["counts"], {"success": 1})
        self.override(show_resolved=True)
        self.assertEqual(s.state()["counts"]["resolved"], 1)

    def test_several_copies_and_unmanaged(self):
        self.fail_once()
        extra = self.src.with_name("extra.mp4")
        shutil.copyfile(self.src, extra)
        self.run_file(lambda p: (False, "failure 2"))
        unmanaged = self.bad.parent / "unmanaged.mp4"
        os.link(self.src, unmanaged)
        shutil.copyfile(self.src, self.other)
        self.override(dedup_enabled=False, dedup_full=False)
        state = self.run_file()
        self.assertEqual(state["counts"], {"success": 1, "resolved": 2})
        self.assertTrue(unmanaged.samefile(self.src))
        self.assertFalse(self.bad.exists())
        self.assertFalse((self.bad.parent.parent / "extra").exists())
        for p in [extra, self.other, self.src]:
            self.assertEqual(p.read_bytes(), b"data")
        self.assertIn("SHA-256", next(j for j in state["jobs"] if j["status"] == "resolved")["note"])

    def test_replaced_bad(self):
        self.fail_once()
        self.bad.unlink()
        shutil.copyfile(self.src, self.bad)
        os.link(self.bad, self.bad.with_suffix(".bak"))
        self.src.rename(self.other)
        self.assertEqual(self.run_file()["counts"], {"success": 1, "failed": 1})
        self.assertTrue(self.bad.exists())

    def test_symlink_bad(self):
        self.fail_once()
        self.bad.unlink()
        self.bad.symlink_to(self.src)
        os.link(self.src, self.other)
        self.run_file()
        self.assertTrue(self.bad.is_symlink())
        self.assertTrue(self.src.exists())

    def test_single_remaining_link(self):
        self.fail_once()
        shutil.copyfile(self.src, self.other)
        self.src.unlink()
        self.run_file()
        self.assertTrue(self.bad.is_file())

    def test_cleanup_disabled(self):
        self.fail_once()
        self.override(cleanup_failed=False)
        self.src.rename(self.other)
        self.assertEqual(self.run_file()["counts"], {"success": 1, "failed": 1})
        self.assertTrue(self.bad.samefile(self.other))

    def test_keep_directory_on_retry(self):
        self.fail_once()
        self.override(cleanup_empty=False)
        s.change({"action": "retry", "id": 1})
        self.assertEqual(self.run_file()["counts"], {"success": 1, "resolved": 1})
        self.assertTrue(self.bad.parent.is_dir())
        self.assertFalse(self.bad.exists())

    def test_different_content_same_sample(self):
        self.src.write_bytes(bytes(5 * 1024 * 1024))
        self.fail_once()
        shutil.copyfile(self.src, self.other)
        with self.other.open("r+b") as out:
            out.seek(1500000)
            out.write(b"X")
        self.override(dedup_full=False)
        self.assertEqual(self.run_file()["counts"], {"success": 1, "failed": 1})
        self.assertTrue(self.bad.samefile(self.src))

    def test_cleanup_error_isolated(self):
        self.fail_once()
        self.src.rename(self.other)
        with patch.object(s.cleanup, "prune", side_effect=OSError("protected")):
            state = self.run_file()
        self.assertEqual(state["counts"].get("success"), 1)
        self.assertTrue(self.other.exists())

    def test_retry_renamed_while_waiting(self):
        self.fail_once()
        s.change({"action": "retry", "id": 1})
        self.src.rename(self.other)
        self.assertEqual(self.run_file()["counts"], {"success": 1, "resolved": 1})
        self.assertFalse(self.bad.exists())

    def test_missing_result_keeps_failure(self):
        self.fail_once()
        self.src.rename(self.other)
        with patch.object(s.features, "publish", return_value=""):
            self.run_file()
        self.assertTrue(self.bad.samefile(self.other))

    def test_duplicate_resolves_old_failure(self):
        self.fail_once()
        self.override(cleanup_failed=False)
        shutil.copyfile(self.src, self.other)
        self.run_file()
        self.override(cleanup_failed=True)
        os.link(self.other, self.src.with_name("third.mp4"))
        self.assertEqual(self.run_file()["counts"], {"success": 1, "resolved": 1, "duplicate": 1})
        self.assertFalse(self.bad.exists())
