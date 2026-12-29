import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

if __package__:
    from . import service as s
else:
    import service as s


def success(p):
    p.with_suffix(".nfo").write_text("<movie/>")
    (p.parent / "poster.jpg").write_bytes(b"poster")
    return True, "ok"


class TestRouting(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        cfg = dict(
            source=str(root / "in"),
            success=str(root / "A"),
            failure=str(root / "B"),
            stable=5,
            enabled=True,
        )
        st = patch.multiple(
            s, MEDIA=root, STATE=root, PROFILE=root, DEFAULT=cfg, scanning=False
        )
        st.start()
        self.addCleanup(st.stop)
        (root / "MDCx.config").write_text("/config/config.json")
        (root / "config.json").write_text('{"media_type":[".mp4"]}')
        self.src = root / "in/sub/TEST-123.mp4"
        self.src.parent.mkdir(parents=True)
        self.src.write_bytes(b"data")
        self.good = root / "A/sub/TEST-123/TEST-123.mp4"
        self.bad = root / "B/sub/TEST-123/TEST-123.mp4"
        s.initialize()

    def ready(self):
        s.scan()
        with s.database() as db:
            db.execute("UPDATE jobs SET changed=changed-6")
        s.scan()

    def override(self, **fields):
        import json

        with s.database() as db:
            db.execute(
                "INSERT OR REPLACE INTO overrides VALUES(1,?)", (json.dumps(fields),)
            )

    def test_template_subtitles(self):
        self.override(
            folder_template="{studio}/{number}", output_template="{number}-{year}"
        )
        subtitle = self.src.with_suffix(".zh.srt")
        subtitle.write_text("sample")
        self.ready()

        def make(p):
            p.with_suffix(".nfo").write_text(
                "<movie><num>TEST-456</num><year>2026</year><studio>Sample</studio></movie>"
            )
            return True, "ok"

        s.process_one(make)
        file = self.good.parent.parent / "Sample/TEST-456/TEST-456-2026.mp4"
        self.assertTrue(file.samefile(self.src))
        self.assertTrue(file.with_suffix(".nfo").is_file())
        self.assertTrue(subtitle.samefile(file.with_suffix(".zh.srt")))

    def test_skip_disabled_nfo(self):
        self.override(write_nfo=False)
        self.ready()
        s.process_one(lambda p: (True, "ok"))
        self.assertTrue(self.good.samefile(self.src))
        self.assertFalse(self.good.with_suffix(".nfo").exists())

    def test_filters(self):
        for cfg in [
            dict(exclude=["test"]),
            dict(blocked_dirs=["sub"]),
            dict(recurse=False),
            dict(min_mb=2),
            dict(media_type=[".mkv"]),
        ]:
            self.override(**cfg)
            self.ready()
            self.assertEqual(s.state()["counts"], {})

    def test_no_failed_link(self):
        self.override(send_failed=False)
        self.ready()
        s.process_one(lambda p: (False, "failure"))
        self.assertEqual(s.state()["counts"], {"failed": 1})
        self.assertFalse(self.bad.exists())

    def test_no_conflicting_watcher(self):
        import json

        cfg = s.MEDIA / "ng.json"
        cfg.write_text(
            json.dumps(
                dict(
                    common=dict(
                        watcher_enabled=True,
                        watch_dirs=[dict(path=str(self.src.parent))],
                    )
                )
            )
        )
        with patch.object(s.opt, "NG_CONFIG", cfg):
            self.ready()
            self.assertFalse(s.process_one(success))
            self.assertTrue(s.state()["ng_active"])
        self.ready()
        self.assertTrue(s.process_one(success))

    def test_template_traversal(self):
        for t in ["../x", "/foo", "{bad}", "{actor.__class__}"]:
            with self.assertRaises(ValueError):
                s.opt.render_name(t, {}, True)
        rendered = s.opt.render_name("{source}", {"source": "a/b"})
        self.assertEqual(str(rendered), "a_b")

    def test_secret_fields_and_worker_merge(self):
        base = {
            "download_files": ["poster", "nfo"],
            "translate_config": {"llm_key": "base"},
            "emby_on": [],
        }
        options = {
            "write_nfo": False,
            "translate_config.llm_key": "new",
            "download_files": ["thumb"],
        }
        merged = s.opt.merge(base, options)
        self.assertEqual(merged["download_files"], ["thumb"])
        self.assertEqual(merged["translate_config"]["llm_key"], "new")
        self.assertEqual(base["translate_config"]["llm_key"], "base")
        self.assertIn("translate_config.llm_key", s.opt.SECRETS)

    def test_numbered_destination(self):
        self.override(conflict="number")
        self.good.parent.mkdir(parents=True)
        self.good.write_bytes(b"occupied")
        self.ready()
        s.process_one(success)
        extra = (
            self.good.parent.with_name(self.good.parent.name + " (1)") / self.src.name
        )
        self.assertTrue(extra.samefile(self.src))
        self.assertEqual(self.good.read_bytes(), b"occupied")

    def test_retry(self):
        self.ready()
        s.process_one(lambda p: (False, "failure"))
        self.assertTrue(self.src.samefile(self.bad))
        self.assertFalse(self.good.exists())
        s.change(dict(action="retry", id=1))
        self.ready()
        s.process_one(success)
        self.assertTrue(self.src.samefile(self.good))
        self.assertEqual(self.src.stat().st_nlink, 2)
        self.assertFalse(self.bad.exists())
        self.assertTrue(self.good.with_suffix(".nfo").exists())
        self.assertTrue((self.good.parent / "poster.jpg").exists())
        self.assertFalse(self.src.with_suffix(".nfo").exists())
        s.initialize()
        self.ready()
        self.assertFalse(s.process_one(success))

    def test_collision(self):
        self.good.parent.mkdir(parents=True)
        self.good.write_bytes(b"other")
        self.ready()
        s.process_one(success)
        self.assertEqual(self.good.read_bytes(), b"other")
        self.assertEqual(s.state()["counts"], {"error": 1})

    def test_stability(self):
        s.scan()
        self.assertFalse(s.process_one(success))
        self.src.write_bytes(b"new")
        s.scan()
        self.assertEqual(s.state()["counts"], {"waiting": 1})

    def test_roots(self):
        for target in (s.DEFAULT["source"] + "/A", "/etc", str(s.MEDIA / "../bad")):
            with self.assertRaises(ValueError):
                s.paths(dict(s.DEFAULT, success=target))

    def test_ignore(self):
        self.src.with_name("link.mp4").symlink_to(self.src)
        self.src.with_name("file.mp4.part").touch()
        self.ready()
        self.assertEqual(s.state()["counts"], {"queued": 1})

    def test_pause(self):
        s.change(dict(s.DEFAULT, action="save", enabled=False))
        self.ready()
        self.assertFalse(s.process_one(success))
        s.scan(True)
        self.ready()
        self.assertTrue(s.process_one(success))


if __name__ == "__main__":
    unittest.main()
