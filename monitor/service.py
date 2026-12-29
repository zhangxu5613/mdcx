"""MDCx watch service. Nginx authenticates requests on a private Unix socket."""

import contextlib
import http.server
import json
import os
import re
import socketserver
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
MEDIA = Path("/media")
STATE = Path("/state")
PROFILE = Path("/profile")
SOCK = Path("/socket/monitor.sock")
DEFAULT = dict(
    source="/media/incoming",
    success="/media/A",
    failure="/media/B",
    stable=60,
    enabled=True,
)
lock = threading.RLock()
wake = threading.Event()
last_scan = 0
warning = ""
scanning = False


@contextlib.contextmanager
def database():
    with contextlib.closing(sqlite3.connect(STATE / "monitor.db", timeout=10)) as db:
        db.row_factory = sqlite3.Row
        with db:
            yield db


def initialize():
    with database() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, source TEXT, signature TEXT,
        config TEXT, status TEXT, changed REAL, result TEXT DEFAULT '', note TEXT DEFAULT '',
        UNIQUE(source,signature,config));
        CREATE TABLE IF NOT EXISTS events(at REAL, message TEXT);
        CREATE INDEX IF NOT EXISTS by_status ON jobs(status,id);
        """)
        db.execute("INSERT OR IGNORE INTO settings VALUES(1,?)", (json.dumps(DEFAULT),))
        db.execute(
            "UPDATE jobs SET status='waiting',changed=? WHERE status IN ('running','queued')",
            (time.time(),),
        )


def config(db):
    return json.loads(db.execute("SELECT value FROM settings").fetchone()[0])


def log(db, msg):
    db.execute("INSERT INTO events VALUES(?,?)", (time.time(), msg))
    db.execute(
        "DELETE FROM events WHERE rowid <= (SELECT max(rowid) - 500 FROM events)"
    )


def paths(cfg):
    roots = []
    for key in ("source", "success", "failure"):
        p = Path(cfg[key])
        if (
            not p.is_relative_to(MEDIA)
            or p == MEDIA
            or ".." in p.parts
            or p.resolve() != p
            or any(t.startswith(".") for t in p.relative_to(MEDIA).parts)
        ):
            raise ValueError("目录必须在 /media 下，不可使用隐藏路径、上级路径或软链接")
        if any(p.is_relative_to(q) or q.is_relative_to(p) for q in roots):
            raise ValueError("监控、成功和失败目录必须分开，且不能互相嵌套")
        roots.append(p)
    if not roots[0].is_dir():
        raise ValueError("监控目录不存在，请先在服务器创建")
    for p in roots[1:]:
        p.mkdir(parents=True, exist_ok=True)
        if p.stat().st_dev != roots[0].stat().st_dev:
            raise ValueError("硬链接要求三个目录在同一文件系统")
    return roots


def profile():
    path = Path((PROFILE / "MDCx.config").read_text().strip())
    rel = path.relative_to("/config")
    f = (PROFILE / rel).resolve(strict=True)
    if not f.is_relative_to(PROFILE) or f.suffix != ".json":
        raise ValueError("请在桌面版选择 /config 下的 JSON 配置")
    return f


def signature(p):
    s = p.stat()
    return f"{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}"


def key(cfg):
    return json.dumps([cfg[x] for x in ("source", "success", "failure")])


def scan(manual=False):
    global last_scan, warning, scanning
    with lock, database() as db:
        cfg = config(db)
        if not cfg["enabled"] and not manual and not scanning:
            return
        if manual:
            scanning = True
            log(db, "手动扫描已启动")
        source, _, _ = paths(cfg)
        extensions = {
            ext.lower() for ext in json.loads(profile().read_text())["media_type"]
        } - {".strm"}
        now = time.time()
        k = key(cfg)
        found = set()

        def onerror(e):
            raise e

        for folder, dirs, files in os.walk(source, onerror=onerror):
            dirs[:] = [
                d
                for d in dirs
                if not d.startswith(".")
                and not d.endswith((".part", ".tmp", ".downloading"))
            ]
            for name in files:
                p = Path(folder) / name
                if (
                    name.startswith(".")
                    or p.suffix.lower() not in extensions
                    or p.is_symlink()
                ):
                    continue
                try:
                    if not p.is_file() or p.stat().st_size == 0 or p.resolve() != p:
                        continue
                    sig = signature(p)
                except FileNotFoundError:
                    continue
                found.add((str(p), sig))
                db.execute(
                    "INSERT OR IGNORE INTO jobs(source,signature,config,status,changed) VALUES(?,?,?,'waiting',?)",
                    (str(p), sig, k, now),
                )
        for r in db.execute(
            "SELECT * FROM jobs WHERE status IN ('waiting','queued')"
        ).fetchall():
            if k != r["config"] or (r["source"], r["signature"]) not in found:
                db.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
            elif r["status"] == "waiting" and now - r["changed"] >= cfg["stable"]:
                db.execute(
                    "UPDATE jobs SET status='queued',changed=? WHERE id=?",
                    (now, r["id"]),
                )
        if not db.execute(
            "SELECT 1 FROM jobs WHERE status IN ('waiting','queued','running')"
        ).fetchone():
            scanning = False
        last_scan = now
        warning = ""


def scrape(p):
    try:
        process = subprocess.run(
            [sys.executable, str(BASE / "worker.py"), str(p), str(profile())],
            stdout=subprocess.DEVNULL,
            check=False,
            stderr=subprocess.STDOUT,
            timeout=900,
        )
    except subprocess.TimeoutExpired:
        return False, "刮削超时"
    if process.returncode == 0 and any(p.parent.glob("*.nfo")):
        return True, "已生成 NFO"
    if process.returncode == 2:
        return False, "刮削失败，请核对番号、站点或网络"
    if process.returncode == 0:
        return False, "未生成 NFO"
    return False, f"刮削进程异常退出 ({process.returncode})，请检查配置后重试"


def place(row, cfg, runner=scrape):
    src = Path(row["source"])
    root, a, b = paths(cfg)

    def check():
        if (
            not src.is_relative_to(root)
            or src.resolve() != src
            or signature(src) != row["signature"]
        ):
            raise ValueError("源文件已变动，等待重新扫描")

    check()
    relative = src.relative_to(root)

    # Preserve the relative parent and give each title its own sidecar directory.
    def destination(out):
        d = out / relative.parent / src.stem
        if d.resolve() != d or not d.is_relative_to(out) or src.stem in (".", ".."):
            raise ValueError("目标目录越界或存在软链接")
        return d / src.name

    good, bad = destination(a), destination(b)

    def same(p):
        return not p.is_symlink() and p.is_file() and p.samefile(src)

    def clear_failed():
        if row["result"] == str(bad) and same(bad):
            bad.unlink()
            with contextlib.suppress(OSError):
                bad.parent.rmdir()

    if same(good) and any(good.parent.glob("*.nfo")):
        clear_failed()
        return "success", str(good), "目标已存在，已核对硬链接"
    staging = MEDIA / ".mdcx-tmp"
    if staging.resolve() != staging:
        raise ValueError("临时目录不可为软链接")
    staging.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=staging) as work:
        staged = Path(work) / src.name
        os.link(src, staged, follow_symlinks=False)
        ok, note = runner(staged)
        check()
        dest = good if ok else bad
        if ok:
            if not any(Path(work).glob("*.nfo")):
                raise ValueError("刮削缺少 NFO")
            if not same(staged):
                raise ValueError("临时硬链接异常")
            dest.parent.parent.mkdir(parents=True, exist_ok=True)
            if dest.parent.exists():
                raise FileExistsError("成功目录已占用，未覆盖")
            Path(work).rename(dest.parent)
            clear_failed()
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not same(dest):
                os.link(src, dest, follow_symlinks=False)
            elif row["result"] != str(dest):
                raise FileExistsError("失败路径已存在，未接管原有链接")
        return ("success" if ok else "failed"), str(dest), note


def process_one(runner=scrape):
    with lock, database() as db:
        cfg = config(db)
        if not cfg["enabled"] and not scanning:
            return False
        row = db.execute(
            "SELECT * FROM jobs WHERE status='queued' AND config=? ORDER BY id LIMIT 1",
            (key(cfg),),
        ).fetchone()
        if not row:
            return False
        db.execute(
            "UPDATE jobs SET status='running',changed=? WHERE id=?",
            (time.time(), row["id"]),
        )
        log(db, "开始刮削 " + row["source"])
    try:
        status, result, note = place(row, cfg, runner)
    except Exception as e:
        status, result, note = "error", row["result"], str(e)[:350]
    with database() as db:
        db.execute(
            "UPDATE jobs SET status=?,result=?,note=?,changed=? WHERE id=?",
            (status, result, note, time.time(), row["id"]),
        )
        log(db, row["source"] + " · " + note + " " + result)
    return True


def loop(work):
    global warning
    while True:
        try:
            if work():
                continue
        except Exception as e:
            warning = str(e)[:250]
            print(warning)
        if work == scan:
            wake.wait(4)
            wake.clear()
        else:
            time.sleep(1)


def change(data):
    global scanning
    action = data["action"]
    if action == "scan":
        scan(True)
        return
    with lock, database() as db:
        cfg = config(db)
        if action == "save":
            new = {k: data[k] for k in DEFAULT}
            if (
                type(new["stable"]) != int
                or not 5 <= new["stable"] <= 3600
                or type(new["enabled"]) != bool
            ):
                raise ValueError("稳定时间应为 5 至 3600 秒")
            if (
                key(cfg) != key(new)
                and db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone()
            ):
                raise ValueError("请等待当前任务结束再更换路径")
            paths(new)
            db.execute("UPDATE settings SET value=?", (json.dumps(new),))
            if key(cfg) != key(new):
                db.execute("DELETE FROM jobs WHERE status IN ('waiting','queued')")
            scanning = False
            log(db, "保存设置 · " + ("监控已启用" if new["enabled"] else "监控已暂停"))
        elif action == "retry":
            count = db.execute(
                "UPDATE jobs SET status='waiting',changed=? WHERE id=? AND status IN ('failed','error') AND config=?",
                (time.time(), int(data["id"]), key(cfg)),
            ).rowcount
            if not count:
                raise ValueError("该记录不可重试，请检查目录设置")
            scanning = True
            log(db, "安排重试 #" + str(data["id"]))
        else:
            raise ValueError("未知操作")
    wake.set()


def state(offset=0):
    with database() as db:
        jobs = [
            dict(r)
            for r in db.execute(
                "SELECT id,source,status,changed,result,note FROM jobs ORDER BY changed DESC,id DESC LIMIT 50 OFFSET ?",
                (offset,),
            )
        ]
        active = [
            dict(r)
            for r in db.execute(
                "SELECT id,source,status,changed,result,note FROM jobs WHERE status IN ('running','waiting','queued') ORDER BY status='running' DESC,id LIMIT 50"
            )
        ]
        counts = dict(db.execute("SELECT status,count(*) FROM jobs GROUP BY status"))
        events = [
            dict(r)
            for r in db.execute("SELECT * FROM events ORDER BY rowid DESC LIMIT 120")
        ]
        week = db.execute(
            "SELECT count(*) FROM jobs WHERE status='success' AND changed>?",
            (time.time() - 604800,),
        ).fetchone()[0]
        return dict(
            cfg=config(db),
            jobs=jobs,
            active=active,
            counts=counts,
            events=events,
            week=week,
            last=last_scan,
            warning=warning,
            manual=scanning,
        )


class Handler(http.server.BaseHTTPRequestHandler):
    def address_string(self):
        return "nginx"

    def reply(self, obj, status=200):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header(
            "Content-Type",
            ("text/html" if isinstance(obj, bytes) else "application/json")
            + "; charset=utf-8",
        )
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            self.reply((BASE / "index.html").read_bytes())
        elif self.path == "/health":
            self.reply({"ok": True})
        elif re.fullmatch(r"/state(?:\?offset=\d{1,7})?", self.path):
            self.reply(state(int(self.path.split("=")[-1]) if "=" in self.path else 0))
        else:
            self.reply({}, 404)

    def do_POST(self):
        if self.path != "/action" or self.headers.get("X-MDCX") != "1":
            return self.reply({}, 403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size < 8192:
                raise ValueError("请求长度错误")
            change(json.loads(self.rfile.read(size)))
            self.reply({"ok": True})
        except Exception as e:
            self.reply({"error": str(e)[:250]}, 400)


if __name__ == "__main__":
    initialize()
    for fn in (scan, process_one):
        threading.Thread(target=loop, args=(fn,), daemon=True).start()
    SOCK.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(SOCK), Handler) as server:
        SOCK.chmod(0o660)
        server.serve_forever()
