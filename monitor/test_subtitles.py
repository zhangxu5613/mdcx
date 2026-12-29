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
