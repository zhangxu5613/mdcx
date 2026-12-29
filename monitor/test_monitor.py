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
