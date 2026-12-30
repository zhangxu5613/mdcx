import errno
import os
import unittest
from unittest.mock import patch

from . import service as s
from . import test_monitor as base


class Modes(unittest.TestCase):
    setUp = base.TestRouting.setUp
    ready = base.TestRouting.ready
    override = base.TestRouting.override

    def perform(self, runner=base.success, status="success", **opts):
        self.override(**opts)
        self.ready()
        self.assertTrue(s.process_one(runner))
        j = s.state()["jobs"][0]
        self.assertEqual(j["status"], status, j)
        return j

    def test_soft(self):
        sub = self.src.with_suffix(".chs.srt")
        sub.write_text("test")
        j = self.perform(organize_mode="symlink")
        self.assertEqual(j["mode"], "symlink")
        self.assertTrue(self.good.is_symlink() and self.good.samefile(self.src))
        self.assertFalse(os.path.isabs(os.readlink(self.good)))
        self.assertTrue(self.good.with_suffix(".chs.srt").samefile(sub))
        self.assertEqual(s.detail(1)["job"]["mode"], "symlink")

    def test_copy_then_dedup(self):
        self.perform(organize_mode="copy")
        self.assertFalse(self.good.samefile(self.src))
        extra = self.src.with_name("other.mp4")
        extra.write_bytes(self.src.read_bytes())
        self.ready()
        s.process_one(base.success)
        self.assertEqual(s.state()["counts"], {"success": 1, "duplicate": 1})

    def test_move(self):
        self.perform(organize_mode="move", move_prune=True)
        self.assertFalse(self.src.parent.exists())
        self.assertTrue(self.src.parent.parent.is_dir())
        self.assertEqual(self.good.read_bytes(), b"data")

    def test_move_cross_device(self):
        with patch("os.link", side_effect=OSError(errno.EXDEV, "cross mount")):
            self.perform(organize_mode="move")
        self.assertFalse(self.src.exists())
        self.assertEqual(self.good.read_bytes(), b"data")

    def test_move_verification(self):
        with (
            patch("os.link", side_effect=OSError(errno.EXDEV, "cross mount")),
            patch.object(s.organize, "hash_file", side_effect=[b"a", b"b"]),
        ):
            self.perform(organize_mode="move", status="error")
        self.assertTrue(self.src.exists())
        self.assertFalse(self.good.exists())

    def test_move_failure_retry(self):
        self.perform(lambda p: (False, "miss"), "failed", failure_mode="move", move_prune=True)
        self.assertFalse(self.src.exists())
        self.assertEqual(self.bad.read_bytes(), b"data")
        s.change({"action": "retry", "id": 1})
        self.assertTrue(self.src.exists())
        self.ready()
        s.process_one(base.success)
        self.assertFalse(self.bad.exists())
        self.assertTrue(self.good.samefile(self.src))

    def test_failure_copy(self):
        self.perform(lambda p: (False, "miss"), "failed", failure_mode="copy")
        self.assertFalse(self.bad.samefile(self.src))
        self.assertEqual(self.bad.read_bytes(), b"data")

    def test_failure_symlink(self):
        self.perform(lambda p: (False, "miss"), "failed", failure_mode="symlink")
        self.assertTrue(self.bad.is_symlink() and self.bad.samefile(self.src))

    def test_inplace(self):
        poster = self.src.parent / "poster.jpg"
        poster.write_bytes(b"existing")
        self.perform(organize_mode="inplace", output_template="alternate")
        self.assertTrue(self.src.exists() and self.src.with_suffix(".nfo").exists())
        self.assertFalse(self.good.exists())
        self.assertEqual(poster.read_bytes(), b"existing")

    def test_read(self):
        def forbidden(_):
            raise AssertionError

        self.src.with_suffix(".nfo").write_text("<movie><title>local</title></movie>")
        self.perform(forbidden, scrape_mode="read")
        self.assertEqual(self.good.with_suffix(".nfo").read_text(), "<movie><title>local</title></movie>")

    def test_video(self):
        self.perform(scrape_mode="video")
        self.assertTrue(self.good.samefile(self.src))
        self.assertEqual(list(self.good.parent.iterdir()), [self.good])

    def test_move_collision(self):
        self.good.parent.mkdir(parents=True)
        self.good.write_bytes(b"existing")
        self.perform(status="error", organize_mode="move")
        self.assertEqual(self.src.read_bytes(), b"data")
        self.assertEqual(self.good.read_bytes(), b"existing")

    def test_mounted_target(self):
        with patch.object(s, "submounts", return_value={s.MEDIA / "A"}):
            self.perform(organize_mode="copy")

    def test_subtitle_download(self):
        self.perform(organize_mode="symlink", subtitle_auto=True, subtitle_sources=["subtitlecat"])
        with patch.object(s.subtitles, "search", return_value=("zh-CN", "1\n00:00:01,000 --> 00:00:02,000\ntest\n")):
            s.subtitles.process(s)
        self.assertTrue(self.good.with_suffix(".zh-CN.srt").exists())
        self.assertFalse(self.src.with_suffix(".zh-CN.srt").exists())

    def test_dir_cleanup(self):
        root = self.src.parent.parent
        empty = root / "empty"
        empty.mkdir()
        art = root / "art"
        art.mkdir()
        (art / "x.nfo").write_text("original")
        self.override(no_video_cleanup="empty", no_video_age=0)
        s.scan()
        self.assertFalse(empty.exists())
        self.assertTrue(art.exists())
        self.override(no_video_cleanup="trash", no_video_age=0)
        s.scan()
        self.assertFalse(art.exists())
        self.assertEqual(next(root.glob(".mdcx-no-video/*/art/x.nfo")).read_text(), "original")
        self.assertTrue(self.src.is_file())

    def test_dir_protection(self):
        root = self.src.parent.parent
        for f in [
            "nested/sub/clip.mkv",
            "excluded/cover.jpg",
            "incomplete/clip.part",
            "download.PARTIAL/sub/note.txt",
            "file.crdownload/cover.jpg",
            "d/.hidden",
            "special/sample.strm",
            "keep/tiny.mp4",
        ]:
            x = root / f
            x.parent.mkdir(parents=True)
            x.write_bytes(b"x")
        (root / "link").symlink_to(root / "excluded")
        self.override(no_video_cleanup="trash", no_video_age=0, min_mb=100, blocked_dirs=["excluded"])
        s.scan()
        self.assertFalse((root / ".mdcx-no-video").exists())
        self.assertTrue(root.is_dir())

    def test_dir_disabled_and_grace(self):
        d = self.src.parent.parent / "empty"
        d.mkdir()
        s.scan()
        self.assertTrue(d.exists())
        self.override(no_video_cleanup="trash")
        s.scan()
        self.assertTrue(d.exists())

    def test_update(self):
        self.perform()
        self.override(scrape_mode="update")
        s.create_task({"path": str(self.src)})

        def runner(p):
            p.with_suffix(".nfo").write_text("<movie><title>updated</title></movie>")
            return True, "updated"

        s.process_one(runner)
        self.assertEqual(s.state()["counts"], {"success": 1})
        self.assertIn("updated", self.good.with_suffix(".nfo").read_text())
        self.assertTrue(self.good.samefile(self.src))

    def test_manual_excluded(self):
        self.override(no_video_cleanup="trash", no_video_age=0, blocked_dirs=["sub"])
        with self.assertRaises(ValueError):
            s.create_task({"path": str(self.src.parent)})
        self.assertTrue(self.src.exists())

    def test_failure_no_archive(self):
        self.perform(lambda p: (False, "not found"), "failed", failure_mode="move", send_failed=False)
        self.assertTrue(self.src.exists())
        self.assertFalse(self.bad.exists())

    def test_manual_cleanup(self):
        d = self.src.parent.parent / "old"
        d.mkdir()
        (d / "x.jpg").write_bytes(b"art")
        self.override(no_video_cleanup="trash", no_video_age=0)
        s.create_task({"path": str(self.src.parent.parent)})
        self.assertFalse(d.exists())
        self.assertTrue(self.src.is_file())
