import unittest
from unittest.mock import patch

import httpx

from . import service as s
from . import subtitles as sub
from . import test_monitor as base

SRT = "1\n00:00:00,100 --> 00:00:02,500\n字幕测试\n"


class SubtitleTest(unittest.TestCase):
    setUp = base.TestRouting.setUp
    ready = base.TestRouting.ready
    override = base.TestRouting.override

    def publish(self, **opts):
        self.override(subtitle_auto=True, **opts)
        self.ready()
        self.assertTrue(s.process_one(base.success))

    def test_live_flow(self):
        self.publish()
        self.assertEqual(s.state()["jobs"][0]["subtitle"]["status"], "queued")
        s.initialize()
        self.good.with_suffix(".nfo").write_text("<movie><num>ABC-002</num></movie>")
        with patch.object(sub, "search", return_value=("zh-CN", SRT)) as request:
            sub.process(s)
            self.assertEqual(request.call_args.args[1], "ABC-002")
        self.assertEqual(self.good.with_suffix(".zh-CN.srt").read_text(), SRT)
        self.assertFalse(self.src.with_suffix(".zh-CN.srt").exists())
        self.assertTrue(self.src.samefile(self.good))

    def test_manual(self):
        self.ready()
        s.process_one(base.success)
        self.assertNotIn("subtitle", s.state()["jobs"][0])
        for _ in range(2):
            s.change({"action": "subtitle", "id": 1})
        with patch.object(sub, "search", return_value=None) as find:
            sub.process(s)
            sub.process(s)
            self.assertEqual(find.call_count, 1)
        self.assertIn("未找到", s.state()["jobs"][0]["subtitle"]["note"])

    def test_failure(self):
        self.publish()
        with patch.object(sub, "search", side_effect=httpx.ReadTimeout("timeout")):
            sub.process(s)
        self.assertIn("网络", s.state()["jobs"][0]["subtitle"]["note"])
        self.assertTrue(self.src.samefile(self.good))
        self.assertFalse(self.bad.exists())
        self.assertEqual(s.state()["counts"], {"success": 1})

    def test_skip_existing(self):
        self.src.with_suffix(".ass").write_text("original")
        self.publish()
        with patch.object(sub, "search") as find:
            sub.process(s)
            find.assert_not_called()

    def test_never_overwrite(self):
        self.publish(subtitle_skip=False)
        dest = self.good.with_suffix(".zh-CN.srt")
        dest.write_text("original")
        with patch.object(sub, "search", return_value=("zh-CN", SRT)):
            sub.process(s)
        self.assertEqual(dest.read_text(), "original")

    def test_missing_output(self):
        self.publish()
        self.good.unlink()
        with patch.object(sub, "search") as find:
            sub.process(s)
            find.assert_not_called()
        self.assertTrue(self.src.exists())

    def test_reject_failed(self):
        self.ready()
        s.process_one(lambda p: (False, "failed"))
        with self.assertRaises(ValueError):
            s.change({"action": "subtitle", "id": 1})

    def test_code(self):
        self.assertEqual(sub.codes("FC2-PPV-1234567 CD01"), {"FC2-PPV-1234567"})
        self.assertEqual(sub.codes("abc123.zh"), {"ABC-123"})
        self.assertNotIn("ABC-123", sub.codes("ABC-1234"))

    def test_search(self):
        def respond(req):
            if req.url.path == "/index.php":
                return httpx.Response(
                    200, text='<a href="subs/1/ABC-1234.html">ABC-1234</a><a href="subs/1/ABC123.html">ABC123</a>'
                )
            if req.url.path == "/subs/1/ABC123.html":
                return httpx.Response(
                    200,
                    text='<a id="download_zh-CN" href="/subs/1/ABC123-zh-CN.srt"></a><a id="download_en" href="/subs/1/ABC123-en.srt"></a>',
                )
            if req.url.path == "/subs/1/ABC123-zh-CN.srt":
                return httpx.Response(200, text="<html>not a subtitle</html>")
            self.assertEqual(req.url.path, "/subs/1/ABC123-en.srt")
            return httpx.Response(200, text=SRT)

        with httpx.Client(transport=httpx.MockTransport(respond)) as client:
            self.assertEqual(sub.search(client, "ABC-123", ["zh-CN", "en"]), ("en", SRT))
        self.assertFalse(sub.safe("https://example.org/subs/ABC123.srt", ".srt"))
        self.assertFalse(sub.safe("/subs/%2e%2e/ABC123.srt", ".srt"))


class ManualSubtitleTest(unittest.TestCase):
    setUp = base.TestRouting.setUp

    def submit(self, path, mode="missing"):
        return s.change({"action": "manual_subtitle", "path": str(path), "mode": mode})

    def results(self, batch):
        with s.database() as db:
            return sub.listing(db, batch["task"], 0)

    def test_file_no_scrape_or_history(self):
        batch = self.submit(self.src, "all")
        with patch.object(sub, "search", return_value=("zh-CN", SRT)):
            sub.process(s)
        self.assertEqual(self.src.with_suffix(".zh-CN.srt").read_text(), SRT)
        self.assertEqual(self.results(batch)["files"][0]["status"], "success")
        self.assertEqual(s.state()["counts"], {})
        self.assertEqual(self.src.read_bytes(), b"data")

    def test_folder_mode(self):
        other = self.src.parent.parent / "TEST-456.mp4"
        other.write_bytes(b"data")
        other.with_suffix(".chs.ASS").write_text("original")
        self.src.with_suffix(".txt").write_text("ignored")
        batch = self.submit(other.parent)
        self.assertEqual(batch["count"], 2)
        with patch.object(sub, "search", return_value=("zh-CN", SRT)) as search:
            sub.process(s)
            sub.process(s)
            self.assertEqual(search.call_count, 1)
        self.assertEqual(self.results(batch)["batches"][0]["skipped"], 1)
        batch = self.submit(other.parent, "all")
        with patch.object(sub, "search", return_value=("zh-CN", SRT + "new")) as search:
            sub.process(s)
            sub.process(s)
            self.assertEqual(search.call_count, 2)
        self.assertEqual(self.src.with_suffix(".zh-CN.srt").read_text(), SRT)
        self.assertEqual(self.src.with_suffix(".subtitlecat.zh-CN.srt").read_text(), SRT + "new")
        self.assertEqual(other.with_suffix(".chs.ASS").read_text(), "original")
        self.assertEqual(self.results(batch)["batches"][0]["done"], 2)

    def test_duplicate_and_restart(self):
        batch = self.submit(self.src)
        with self.assertRaises(ValueError):
            self.submit(self.src)
        with s.database() as db:
            db.execute("UPDATE sub_files SET status='running'")
        s.initialize()
        with patch.object(sub, "search", return_value=None):
            sub.process(s)
        self.assertIn("未找到", self.results(batch)["files"][0]["note"])
        self.assertEqual(self.submit(self.src)["count"], 1)

    def test_explicit_output_subtree(self):
        self.good.parent.mkdir(parents=True)
        self.good.write_bytes(b"other")
        self.assertEqual(self.submit(s.MEDIA)["count"], 1)
        self.assertEqual(self.submit(s.MEDIA / "A")["count"], 1)
        self.assertIn("A", [r["name"] for r in s.browse("", subtitle=True)["folders"]])

    def test_unsafe_and_changed(self):
        bad = self.src.with_name("link.mp4")
        bad.symlink_to(self.src)
        hidden = self.src.with_name(".secret.mp4")
        hidden.write_bytes(b"test")
        for invalid in (bad, hidden, s.MEDIA.parent, self.src / "..", s.MEDIA / "config.json"):
            with self.assertRaises(ValueError):
                self.submit(invalid)
        self.assertEqual(self.submit(self.src.parent)["count"], 1)
        self.src.write_bytes(b"new contents")
        with patch.object(sub, "search") as search:
            sub.process(s)
            search.assert_not_called()

    def test_real_embedded(self):
        import shutil
        import subprocess

        if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
            self.skipTest("requires ffmpeg and ffprobe")
        track = s.MEDIA / "track.srt"
        track.write_text(SRT)
        subprocess.run(
            [
                "ffmpeg",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=s=64x64:d=3",
                "-i",
                str(track),
                "-c:v",
                "mpeg4",
                "-c:s",
                "mov_text",
                str(self.src),
            ],
            check=True,
        )
        self.assertTrue(sub.embedded(self.src))
        batch = self.submit(self.src.parent)
        with patch.object(sub, "search") as find:
            sub.process(s)
            find.assert_not_called()
        self.assertIn("内嵌", self.results(batch)["files"][0]["note"])
