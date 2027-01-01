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
            workers=5,
        )
        st = patch.multiple(s, MEDIA=root, STATE=root, PROFILE=root, DEFAULT=cfg, scanning=False)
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
            db.execute("INSERT OR REPLACE INTO overrides VALUES(1,?)", (json.dumps(fields),))

    def test_template_subtitles(self):
        self.override(folder_template="{studio}/{number}", output_template="{number}-{year}")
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
        extra = self.good.parent.with_name(self.good.parent.name + " (1)") / self.src.name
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

    def test_media_root(self):
        s.change(dict(s.DEFAULT, source=str(s.MEDIA), action="save"))
        video = s.MEDIA / "root.mp4"
        video.write_bytes(b"video")
        for folder in ("A/deep", "B/deep", ".mdcx-tmp/active"):
            dest = s.MEDIA / folder
            dest.mkdir(parents=True)
            (dest / "ignore.mp4").write_bytes(b"ignore")
        self.ready()
        self.assertEqual(s.state()["counts"], {"queued": 2})

        def runner(p):
            return success(p) if p.name == video.name else (False, "failure")

        self.assertTrue(s.process_one(runner))
        self.assertTrue(s.process_one(runner))
        self.assertTrue(video.samefile(s.MEDIA / "A/root/root.mp4"))
        self.assertTrue(self.src.samefile(s.MEDIA / "B/in/sub/TEST-123/TEST-123.mp4"))
        s.scan(True)
        self.ready()
        self.assertEqual(s.state()["counts"], {"success": 1, "failed": 1})

    def test_exact_exclusions(self):
        cfg = dict(s.DEFAULT, source=str(s.MEDIA), success=str(s.MEDIA / "out/A"), failure=str(s.MEDIA / "out/B"))
        s.change(dict(cfg, action="save"))
        for folder in ("out/A", "out/B", "in/A", "in/B", "out/other"):
            path = s.MEDIA / folder
            path.mkdir(parents=True, exist_ok=True)
            (path / "sample.mp4").write_bytes(b"video")
        self.ready()
        self.assertEqual(s.state()["counts"], {"queued": 4})
        with self.assertRaises(ValueError):
            s.place({"source": str(s.MEDIA / "out/A/sample.mp4")}, cfg, success)
        for target in [s.MEDIA, s.MEDIA / "out", s.MEDIA / "out/A/more", s.MEDIA / "out/A"]:
            with self.assertRaises(ValueError):
                s.paths(dict(cfg, failure=str(target)))

    def test_nested_mounts(self):
        cfg = dict(s.DEFAULT, source=str(s.MEDIA))
        with patch.object(s, "submounts", return_value={s.MEDIA / "A"}):
            with self.assertRaisesRegex(ValueError, "独立挂载"):
                s.paths(cfg)
        with patch.object(s, "submounts", return_value={s.MEDIA / "in"}):
            s.change(dict(cfg, action="save"))
            self.ready()
            self.assertEqual(s.state()["counts"], {})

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

    def test_extra_sources(self):
        second = s.MEDIA / "second"
        second.mkdir()
        extra = second / "two.mp4"
        extra.write_bytes(b"test")
        self.override(extra_sources=[str(second)])
        self.ready()
        self.assertTrue(s.process_one(success))
        self.assertTrue(s.process_one(success))
        self.assertTrue((s.MEDIA / "A/second/two/two.mp4").samefile(extra))
        self.assertTrue(self.good.samefile(self.src))

    def test_overlap(self):
        with self.assertRaises(ValueError):
            s.directories(s.DEFAULT, {"extra_sources": [str(self.src.parent)]})

    def test_strict(self):
        self.override(strict_metadata=True)
        self.ready()
        s.process_one(success)
        self.assertTrue(self.bad.samefile(self.src))
        self.assertFalse(self.good.exists())

    def test_source_merge(self):
        cfg = {"site_configs": {}, "field_configs": {"title": {"language": "jp"}}}
        out = s.opt.merge(
            cfg,
            {
                "field_configs.title.site_prority": ["javdb", "javbus"],
                "website_youma": ["javdb"],
                "site_configs.javdb.custom_url": "https://example.org",
                "disabled_sites": ["dmm"],
            },
        )
        self.assertEqual(out["field_configs"]["title"], {"language": "jp", "site_prority": ["javdb", "javbus"]})
        self.assertEqual(out["site_configs"]["javdb"]["custom_url"], "https://example.org")
        self.assertEqual(out["website_youma"], ["javdb"])
        self.assertNotIn("disabled_sites", out)
        self.assertFalse(cfg["site_configs"])

    def test_probe_boundaries(self):
        for url in (
            "http://127.0.0.1",
            "file:///etc/hosts",
            "https://localhost",
            "https://local.internal",
            "https://example.org/?token=xyz",
        ):
            self.assertFalse(s.opt.pv.valid_origin(url))
        for site in s.opt.pv.SITES:
            if site != "official":
                self.assertTrue(s.opt.pv.valid_origin(s.opt.pv.address(site, {})))

    def test_nonpublic_probe(self):
        import sys

        with patch.dict(sys.modules, {"httpx": __import__("unittest.mock").mock.Mock()}) as modules:
            with patch("socket.getaddrinfo", return_value=[(None, None, None, None, ("127.0.0.1", 443))]):
                result = s.opt.pv.probe("javdb", {})
                self.assertEqual(result["label"], "DNS 非公网地址")
                modules["httpx"].Client.assert_not_called()

    def test_batch_actions(self):
        import time

        now = time.time()
        with s.database() as db:
            k = s.key(s.config(db))
            rows = [
                ("f1.mp4", "failed", ""),
                ("f2.mp4", "error", ""),
                ("s1.mp4", "success", "/media/A/s1.mp4"),
                ("s2.mp4", "success", "/media/A/s2.mp4"),
            ]
            ids = [
                db.execute(
                    "INSERT INTO jobs(source,signature,config,status,changed,result) VALUES(?,?,?,?,?,?)",
                    (src, str(i), k, status, now + i, result),
                ).lastrowid
                for i, (src, status, result) in enumerate(rows, 1)
            ]
        s.change({"action": "retry", "ids": ids[:2]})
        with s.database() as db:
            statuses = [r[0] for r in db.execute("SELECT status FROM jobs WHERE id IN (?,?) ORDER BY id", ids[:2])]
        self.assertEqual(statuses, ["waiting", "waiting"])
        s.change({"action": "subtitle", "ids": ids[2:]})
        with s.database() as db:
            subs = [r[0] for r in db.execute("SELECT status FROM subtitles WHERE job IN (?,?) ORDER BY job", ids[2:])]
        self.assertEqual(subs, ["queued", "queued"])

    def test_proxy_field_is_visible(self):
        field = next(f for f in s.opt.FIELDS if f["key"] == "proxy")
        self.assertEqual(field["kind"], "text")
        self.assertNotIn("proxy", s.opt.SECRETS)

    def test_actor_flags(self):
        cfg = s.opt.merge(
            {"emby_on": ["actor_info_miss", "graphis_new"]}, {"actor_photo_net": True, "graphis_new": False}
        )
        self.assertEqual(cfg["emby_on"], ["actor_info_miss", "actor_photo_net"])

    def test_auto_wash(self):
        def scrape(path):
            path.with_suffix(".nfo").write_text("<movie><num>TEST-123</num></movie>")
            return True, "ok"

        self.override(wash_mode="auto")
        self.ready()
        s.process_one(scrape)
        newer = self.src.with_name("TEST-123-2160.mp4")
        newer.write_bytes(b"4k")
        self.ready()
        s.process_one(scrape)
        self.assertTrue(next((s.MEDIA / "A/.mdcx-trash").glob("*/*.mp4")).samefile(self.src))
        self.assertTrue((s.MEDIA / "A/sub/TEST-123-2160" / newer.name).samefile(newer))
        self.assertEqual(self.src.read_bytes(), b"data")

    def test_state_status_filter(self):
        import time

        now = time.time()
        rows = [
            ("s1.mp4", "success"),
            ("s2.mp4", "success"),
            ("f1.mp4", "failed"),
            ("e1.mp4", "error"),
            ("r1.mp4", "running"),
            ("q1.mp4", "queued"),
            ("w1.mp4", "waiting"),
            ("d1.mp4", "duplicate"),
        ]
        with s.database() as db:
            for i, (src, status) in enumerate(rows, 1):
                db.execute(
                    "INSERT INTO jobs(source,signature,config,status,changed) VALUES(?,?,?,?,?)",
                    (src, str(i), "cfg", status, now + i),
                )
        self.assertEqual(s.state()["filtered_total"], len(rows))
        cases = {
            "success": {"s1.mp4", "s2.mp4"},
            "failed": {"f1.mp4", "e1.mp4"},
            "running": {"r1.mp4"},
            "queued": {"q1.mp4", "w1.mp4"},
        }
        for status, expected in cases.items():
            result = s.state(status=status)
            self.assertEqual(result["filtered_total"], len(expected))
            self.assertEqual({j["source"] for j in result["jobs"]}, expected)
        page = s.state(offset=1, status="success")
        self.assertEqual(page["filtered_total"], 2)
        self.assertEqual(len(page["jobs"]), 1)
        self.assertEqual(s.state(status="unknown")["filtered_total"], len(rows))

    def test_state_multi_status_search_and_elapsed(self):
        import time

        now = time.time()
        with s.database() as db:
            for i, (src, status) in enumerate(
                [("IPZZ-178.mp4", "success"), ("f1.mp4", "failed"), ("d1.mp4", "duplicate")], 1
            ):
                db.execute(
                    "INSERT INTO jobs(source,signature,config,status,changed) VALUES(?,?,?,?,?)",
                    (src, "m" + str(i), "cfg", status, now + i),
                )
            jid = db.execute("SELECT id FROM jobs WHERE source='IPZZ-178.mp4'").fetchone()[0]
            db.execute("INSERT INTO job_logs(job,at,message) VALUES(?,?,?)", (jid, now, "start"))
            db.execute("INSERT INTO job_logs(job,at,message) VALUES(?,?,?)", (jid, now + 3.25, "done"))
        self.assertEqual(s.state(status="success,failed")["filtered_total"], 2)
        self.assertEqual(s.state(status="failed,duplicate")["filtered_total"], 2)
        self.assertEqual(s.state(status="success,unknown")["filtered_total"], 1)
        self.assertEqual(s.state(q="IPZZ")["filtered_total"], 1)
        self.assertEqual(s.state(q="no-such")["filtered_total"], 0)
        one = s.state(status="success", q="IPZZ")["jobs"][0]
        self.assertEqual(one["elapsed"], 3.25)
        self.assertEqual(s.ids(status="waiting"), [])
        self.assertEqual(s.ids(status="error"), [])
        self.assertEqual(s.ids(status="success,unknown"), [1])
        self.assertEqual(s.ids(status="failed,error"), [2])

    def test_ids_and_chips(self):
        import time

        now = time.time()
        with s.database() as db:
            db.execute(
                "INSERT INTO jobs(source,signature,config,status,changed,result,task) VALUES(?,?,?,?,?,?,?)",
                ("A-001.mp4", "c1", "cfg", "success", now + 1, "/out/A-001.mp4", 7),
            )
            db.execute(
                "INSERT INTO jobs(source,signature,config,status,changed,result,task) VALUES(?,?,?,?,?,?,?)",
                ("B-002.mp4", "c2", "cfg", "success", now + 2, "/out/B-002.mp4", None),
            )
            db.execute(
                "INSERT INTO jobs(source,signature,config,status,changed,result,task) VALUES(?,?,?,?,?,?,?)",
                ("C-003.mp4", "c3", "cfg", "failed", now + 3, "", 7),
            )
            db.execute("INSERT INTO subtitles(job,status,note) VALUES(?,?,?)", (1, "done", "ok"))
        self.assertEqual(s.ids(), [3, 2, 1])
        self.assertEqual(s.ids(status="success,failed"), [3, 2, 1])
        self.assertEqual(s.ids(task="7"), [3, 1])
        self.assertEqual(s.ids(q="B-002"), [2])
        self.assertEqual(s.ids(no_subtitle=True), [3, 2])
        self.assertEqual(s.ids(no_result=True), [3])
        self.assertEqual(s.ids(manual=True), [3, 1])
        self.assertEqual(s.ids(status="success", manual=True), [1])
        self.assertEqual(s.state(no_subtitle=True)["filtered_total"], 2)
        self.assertEqual(s.state(manual=True)["filtered_total"], 2)

    def test_browse(self):
        root = s.browse("")
        self.assertIn("in", [f["name"] for f in root["folders"]])
        self.assertNotIn("A", [f["name"] for f in root["folders"]])
        sub = s.browse("in/sub")
        self.assertIn("TEST-123.mp4", [f["name"] for f in sub["files"]])
        with self.assertRaises(ValueError):
            s.browse("../..")

    def test_create_task_list_detail_delete(self):
        tid = s.create_task({"path": str(self.src.parent)})
        st = s.state()
        self.assertEqual(len(st["tasks"]), 1)
        self.assertEqual(st["tasks"][0]["id"], tid)
        self.assertEqual(st["tasks"][0]["kind"], "folder")
        self.assertEqual(st["tasks"][0]["total"], 1)
        self.assertEqual(len(st["jobs"]), 1)
        job = st["jobs"][0]
        self.assertEqual(job["task"], tid)
        self.assertEqual(job["status"], "queued")
        self.assertEqual(s.state(task=str(tid))["filtered_total"], 1)
        self.assertEqual(s.state(task="999")["filtered_total"], 0)
        self.assertEqual(s.state(status="queued", task=str(tid))["filtered_total"], 1)
        d = s.detail(job["id"])
        self.assertEqual(d["job"]["task"], tid)
        self.assertTrue(any("手动任务" in l["message"] for l in d["logs"]))
        s.process_one(lambda p: (True, "ok"))
        d = s.detail(job["id"])
        self.assertIn("任务开始", "\n".join(l["message"] for l in d["logs"]))
        self.assertIn("刮削结束", "\n".join(l["message"] for l in d["logs"]))

        tid2 = s.create_task({"path": str(self.src)})
        self.assertEqual(tid2, tid + 1)
        self.assertEqual(s.state()["tasks"][0]["kind"], "file")
        self.assertEqual(s.state(task=str(tid2))["filtered_total"], 1)
        other = self.src.with_name("TEST-456.mp4")
        other.write_bytes(b"data2")
        tid3 = s.create_task({"path": str(other)})
        other_job = next(j for j in s.state()["jobs"] if j["source"] == str(other))
        s.delete_records([job["id"]])
        self.assertIsNone(s.detail(job["id"]))
        self.assertEqual(s.state(task=str(tid2))["filtered_total"], 0)
        self.assertEqual(s.state(task=str(tid3))["filtered_total"], 1)
        self.assertIsNotNone(s.detail(other_job["id"]))
        with self.assertRaises(ValueError):
            s.create_task({"path": str(s.MEDIA / "A")})
        with self.assertRaises(ValueError):
            s.create_task({"path": str(s.MEDIA.parent)})

    def test_delete_many_records(self):
        import time

        now = time.time()
        with s.database() as db:
            for i in range(450):
                db.execute(
                    "INSERT INTO jobs(source,signature,config,status,changed) VALUES(?,?,?,?,?)",
                    ("bulk-%03d.mp4" % i, "sig" + str(i), "cfg", "failed", now + i),
                )
        all_ids = s.ids()
        self.assertEqual(len(all_ids), 450)
        s.change({"action": "delete", "ids": all_ids})
        self.assertEqual(s.ids(), [])
        with s.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM job_logs").fetchone()[0], 0)

    def test_workers_setting(self):
        import json

        with s.database() as db:
            self.assertEqual(db.execute("SELECT value FROM settings").fetchone()[0].count('"workers"'), 1)
            self.assertEqual(s.worker_count(db), 5)
            db.execute("UPDATE settings SET value=?", (json.dumps({**s.DEFAULT, "workers": 3}),))
            self.assertEqual(s.worker_count(db), 3)
            db.execute("UPDATE settings SET value=?", (json.dumps({**s.DEFAULT, "workers": 99}),))
            self.assertEqual(s.worker_count(db), 8)
            db.execute("UPDATE settings SET value=?", (json.dumps({k: v for k, v in s.DEFAULT.items() if k != "workers"}),))
        s.initialize()
        with s.database() as db:
            self.assertEqual(s.config(db)["workers"], 5)
        s.change({"action": "save", **{**s.DEFAULT, "workers": 2}})
        with s.database() as db:
            self.assertEqual(s.config(db)["workers"], 2)
        with self.assertRaises(ValueError):
            s.change({"action": "save", **{**s.DEFAULT, "workers": 0}})
        with self.assertRaises(ValueError):
            s.change({"action": "save", **{**s.DEFAULT, "workers": 9}})

    def test_detail_scraped_metadata(self):
        import time

        out = s.MEDIA / "A" / "ABP-123.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"video")
        out.with_suffix(".nfo").write_text(
            "<movie><num>ABP-123</num><title>标题</title><plot>简介</plot>"
            "<premiered>2026-01-01</premiered><year>2026</year><runtime>120</runtime>"
            "<mpaa>JP-18+</mpaa><studio>SOD</studio><actor><name>演员A</name></actor>"
            "<actor><name>演员B</name></actor><tag>中字</tag><tag>1080P</tag></movie>",
            encoding="utf-8",
        )
        (out.parent / "ABP-123-poster.jpg").write_bytes(b"jpg")
        with s.database() as db:
            db.execute(
                "INSERT INTO jobs(source,signature,config,status,changed,result,note) VALUES(?,?,?,?,?,?,?)",
                (str(s.MEDIA / "in" / "ABP-123.mp4"), "sig", "cfg", "success", time.time(), str(out), "已生成 NFO"),
            )
        d = s.detail(s.ids()[0])
        meta = d["job"]["meta"]
        self.assertEqual(meta["num"], "ABP-123")
        self.assertEqual(meta["title"], "标题")
        self.assertEqual(meta["plot"], "简介")
        self.assertEqual(meta["actors"], ["演员A", "演员B"])
        self.assertEqual(meta["genres"], ["中字", "1080P"])
        self.assertEqual(d["job"]["images"], ["A/ABP-123-poster.jpg"])
        self.assertEqual(s.state()["jobs"][0]["cover"], "A/ABP-123-poster.jpg")
        body, ctype = s.image("A/ABP-123-poster.jpg")
        self.assertEqual(body, b"jpg")
        self.assertEqual(ctype, "image/jpeg")
        with self.assertRaises(ValueError):
            s.image("../../etc/passwd")

    def test_scan_creates_auto_task(self):
        self.ready()
        with s.database() as db:
            tasks = [dict(r) for r in db.execute("SELECT * FROM tasks")]
            self.assertEqual(len(tasks), 1)
            self.assertEqual(tasks[0]["kind"], "auto")
            self.assertEqual(tuple(db.execute("SELECT task,status FROM jobs").fetchone()), (tasks[0]["id"], "queued"))
        self.ready()
        with s.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 1)

    def test_manual_task_runs_when_monitor_disabled(self):
        import json

        with s.database() as db:
            saved = json.loads(db.execute("SELECT value FROM settings").fetchone()[0])
            db.execute("UPDATE settings SET value=?", (json.dumps({**saved, "enabled": False}),))
        tid = s.create_task({"path": str(self.src.parent)})
        self.assertEqual(s.state()["jobs"][0]["status"], "queued")
        self.assertEqual(s.state()["jobs"][0]["task"], tid)
        with patch.object(s, "place", return_value=("success", "", "ok")), patch.object(s.cleanup, "resolve"):
            self.assertTrue(s.process_one())
        self.assertEqual(s.state()["jobs"][0]["status"], "success")

    def test_restart_preserves_manual_task(self):
        import json

        with s.database() as db:
            saved = json.loads(db.execute("SELECT value FROM settings").fetchone()[0])
            db.execute("UPDATE settings SET value=?", (json.dumps({**saved, "enabled": False}),))
        tid = s.create_task({"path": str(self.src)})
        s.initialize()
        self.assertEqual(s.state()["jobs"][0]["status"], "queued")
        self.assertEqual(s.state()["jobs"][0]["task"], tid)

    def test_task_list_excludes_auto_tasks(self):
        self.ready()
        auto_id = s.state()["jobs"][0]["task"]
        extra = self.src.with_name("TEST-456.mp4")
        extra.write_bytes(b"other")
        manual_id = s.create_task({"path": str(extra)})
        data = s.state()
        self.assertEqual([t["id"] for t in data["tasks"]], [manual_id])
        self.assertEqual(data["tasks"][0]["kind"], "file")
        self.assertEqual([t["id"] for t in data["auto_tasks"]], [auto_id])
        self.assertEqual(data["auto_tasks"][0]["total"], 1)
        self.assertTrue(any(j["task"] == auto_id for j in data["jobs"]))
        self.assertEqual(s.state(task=str(auto_id))["filtered_total"], 1)
        self.src.unlink()
        s.scan()
        with s.database() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks WHERE kind='auto'").fetchone()[0], 0)
        self.assertEqual(s.state()["auto_tasks"], [])

    def test_skip_when_target_exists_with_subtitle(self):
        succ = s.MEDIA / "succ"
        cfg = dict(s.DEFAULT, source=str(s.MEDIA / "in"), success=str(succ), failure=str(s.MEDIA / "fail"))
        s.change(dict(cfg, action="save"))
        src = s.MEDIA / "in" / "ABP-138.mp4"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"video")
        tid = s.create_task({"path": str(src)})
        with s.database() as db:
            row = dict(db.execute("SELECT * FROM jobs WHERE task=?", (tid,)).fetchone())
            real_cfg = s.config(db)
        target = succ / "ABP-138" / "ABP-138.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"existing")
        sub = target.parent / "ABP-138.zh-CN.srt"
        self.assertIsNone(s.existing_target(src, real_cfg, s.opt.CUSTOM, succ / "in" / "ABP-138" / "ABP-138.mp4"))
        sub.write_text("1\n00:00:00,000 --> 00:00:01,000\nhi\n")
        hit = s.existing_target(src, real_cfg, s.opt.CUSTOM, succ / "in" / "ABP-138" / "ABP-138.mp4")
        self.assertEqual(hit, (target, sub))
        forbid = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should skip scrape"))
        self.assertTrue(s.process_one(forbid))
        job = s.state()["jobs"][0]
        self.assertEqual(job["status"], "duplicate")
        self.assertEqual(job["result"], str(target))
        self.assertIn("目标已存在且有字幕", job["note"])
        off = {**s.opt.CUSTOM, "skip_existing_result": False}
        self.assertIsNone(s.existing_target(src, real_cfg, off, succ / "in" / "ABP-138" / "ABP-138.mp4"))

    def test_skip_when_nested_succ_target_has_nfo(self):
        succ = s.MEDIA / "succ"
        cfg = dict(s.DEFAULT, source=str(s.MEDIA / "in"), success=str(succ), failure=str(s.MEDIA / "fail"))
        s.change(dict(cfg, action="save"))
        src = s.MEDIA / "in" / "大桥未久" / "MIGD-154" / "MIGD-154-破解.mp4"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"video")
        tid = s.create_task({"path": str(src)})
        target = succ / "MIGD" / "MIGD-154-破解" / "MIGD-154-破解.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"existing")
        nfo = target.with_suffix(".nfo")
        nfo.write_text("<movie><num>MIGD-154</num></movie>")
        hit = s.existing_target(src, cfg, dict(s.opt.CUSTOM), succ / "in" / "大桥未久" / "MIGD-154" / "MIGD-154-破解.mp4")
        self.assertEqual(hit, (target, nfo))
        forbid = lambda *a, **k: (_ for _ in ()).throw(AssertionError("should skip scrape"))
        self.assertTrue(s.process_one(forbid))
        job = s.state()["jobs"][0]
        self.assertEqual(job["status"], "duplicate")
        self.assertEqual(job["result"], str(target))
        self.assertIn("目标已存在且有NFO", job["note"])
        strict = {**s.opt.CUSTOM, "skip_existing_subtitle_only": True}
        self.assertIsNone(s.existing_target(src, cfg, strict, succ / "in" / "大桥未久" / "MIGD-154" / "MIGD-154-破解.mp4"))

    def test_task_detail_returns_scraped_results(self):
        import time

        out = s.MEDIA / "A" / "ABP-789" / "ABP-789.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"video")
        (s.MEDIA / "A" / "ABP-789.nfo").write_text(
            "<movie><num>ABP-789</num><title>任务刮削标题</title><year>2026</year>"
            "<studio>SOD</studio><actor><name>演员A</name></actor></movie>",
            encoding="utf-8",
        )
        (s.MEDIA / "A" / "ABP-789-poster.jpg").write_bytes(b"jpg")
        tid = s.create_task({"path": str(self.src)})
        with s.database() as db:
            db.execute(
                "UPDATE jobs SET status='success',result=?,changed=? WHERE task=?",
                (str(out), time.time(), tid),
            )
        d = s.task_detail(tid)
        self.assertEqual(d["task"]["id"], tid)
        self.assertEqual(d["task"]["stats"]["success"], 1)
        self.assertEqual(len(d["jobs"]), 1)
        self.assertEqual(d["jobs"][0]["meta"]["title"], "任务刮削标题")
        self.assertEqual(d["jobs"][0]["meta"]["actors"], ["演员A"])
        self.assertIn("A/ABP-789-poster.jpg", d["jobs"][0]["images"])
        self.assertIsNone(s.task_detail(999999))


if __name__ == "__main__":
    unittest.main()
