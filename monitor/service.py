"""MDCx watch service. Nginx authenticates requests on a private Unix socket."""

import xml.etree.ElementTree as ET

if __package__:
    from . import options as opt
else:
    import options as opt
if __package__:
    from . import cleanup, dedup, features, organize, subtitles
else:
    import cleanup
    import dedup
    import features
    import organize
    import subtitles
import contextlib
import hmac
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
from urllib.parse import parse_qs, urlsplit

BASE = Path(__file__).resolve().parent
MEDIA = Path("/media")
STATE = Path("/state")
PROFILE = Path("/profile")
SOCK = Path("/socket/monitor.sock")
DEFAULT = dict(
    source="/media",
    success="/media/A",
    failure="/media/B",
    stable=60,
    enabled=True,
    workers=5,
)
STATUS_FILTERS = {
    "success": ("success", "resolved"),
    "failed": ("failed", "error"),
    "running": ("running",),
    "queued": ("queued", "waiting"),
    "duplicate": ("duplicate",),
}
lock = threading.RLock()
wake = threading.Event()
last_scan = 0
warning = ""
scanning = False
manual_burst = 0


@contextlib.contextmanager
def database():
    with contextlib.closing(sqlite3.connect(STATE / "monitor.db", timeout=10)) as db:
        db.row_factory = sqlite3.Row
        with db:
            yield db


def initialize():
    # Import defaults once. Running jobs and settings never read a second live profile.
    target = STATE / "defaults.json"
    if not target.exists():
        base = desktop_profile().read_bytes()
        json.loads(base)
        temp = STATE / "defaults.tmp"
        temp.write_bytes(base)
        temp.replace(target)
    with database() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS performance(site TEXT PRIMARY KEY, total INTEGER, hits INTEGER, elapsed INTEGER, last TEXT, updated INTEGER);
        CREATE TABLE IF NOT EXISTS probes(site TEXT PRIMARY KEY,result TEXT);
        CREATE TABLE IF NOT EXISTS overrides(id INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS settings(id INTEGER PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, source TEXT, signature TEXT,
        config TEXT, status TEXT, changed REAL, result TEXT DEFAULT '', note TEXT DEFAULT '',
        UNIQUE(source,signature,config));
        CREATE TABLE IF NOT EXISTS events(at REAL, message TEXT);
        CREATE TABLE IF NOT EXISTS tasks(id INTEGER PRIMARY KEY, path TEXT, kind TEXT, created REAL, changed REAL);
        CREATE TABLE IF NOT EXISTS job_logs(id INTEGER PRIMARY KEY, job INTEGER, at REAL, message TEXT);
        CREATE INDEX IF NOT EXISTS by_status ON jobs(status,id);
        CREATE INDEX IF NOT EXISTS by_job ON job_logs(job,id);
        """)
        if "task" not in {r[1] for r in db.execute("PRAGMA table_info(jobs)")}:
            db.execute("ALTER TABLE jobs ADD COLUMN task INTEGER")
        db.execute("CREATE INDEX IF NOT EXISTS by_task ON jobs(task)")
        columns = {r[1] for r in db.execute("PRAGMA table_info(jobs)")}
        for field, default in (("mode", "hardlink"), ("output_signature", ""), ("engine", "normal")):
            if field not in columns:
                db.execute(f"ALTER TABLE jobs ADD COLUMN {field} TEXT DEFAULT '{default}'")
        dedup.initialize(db)
        cleanup.initialize(db)
        subtitles.initialize(db)
        db.execute("INSERT OR IGNORE INTO settings VALUES(1,?)", (json.dumps(DEFAULT),))
        saved = json.loads(db.execute("SELECT value FROM settings WHERE id=1").fetchone()[0])
        if any(k not in saved for k in DEFAULT):
            db.execute("UPDATE settings SET value=? WHERE id=1", (json.dumps({**DEFAULT, **saved}),))
        db.execute("CREATE TABLE IF NOT EXISTS migrations(name TEXT PRIMARY KEY)")
        if not db.execute("SELECT 1 FROM migrations WHERE name='catalog42'").fetchone():
            old = overrides(db)
            for key, order in old.items():
                extra = (
                    opt.pv.catalog.MOVIES
                    if key.endswith(".site_prority")
                    else opt.DEFAULTS.get(key.removeprefix("website_"), [])
                )
                if extra and isinstance(order, list) and order:
                    order.extend(k for k in extra if k not in order)
            db.execute("INSERT OR REPLACE INTO overrides VALUES(1,?)", (json.dumps(old),))
            db.execute("INSERT INTO migrations VALUES('catalog42')")
        db.execute(
            "UPDATE jobs SET status='waiting',changed=? WHERE status IN ('running','queued') "
            "AND (task IS NULL OR task IN (SELECT id FROM tasks WHERE kind='auto'))",
            (time.time(),),
        )
        db.execute(
            "UPDATE jobs SET status='queued',changed=? WHERE status IN ('running','waiting') "
            "AND task IN (SELECT id FROM tasks WHERE kind IN ('folder','file'))",
            (time.time(),),
        )


def overrides(db):
    row = db.execute("SELECT value FROM overrides WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def record(items):
    with database() as db:
        for item in items:
            db.execute(
                """INSERT INTO performance VALUES(?,1,?,?,?,?) ON CONFLICT(site) DO UPDATE SET total=total+1,hits=hits+excluded.hits,elapsed=elapsed+excluded.elapsed,last=excluded.last,updated=excluded.updated""",
                (item["site"], int(item["ok"]), item["ms"], item["status"], int(time.time())),
            )


def engine_options():
    with database() as db:
        return dict(
            fields=opt.FIELDS,
            rules={
                k: {f: (bool(v) if f in ("cookie", "proxy") else v) for f, v in rule.items()}
                for k, rule in overrides(db).get("rules", {}).items()
            },
            metrics={r["site"]: dict(r) for r in db.execute("SELECT * FROM performance")},
            added=list(opt.pv.catalog.MOVIES),
            actor_names=opt.pv.ACTOR_NAMES,
            metadata=opt.pv.FIELDS,
            sites=opt.pv.NAMES,
            categories=opt.pv.CATEGORIES,
            actor_origins=opt.pv.ACTOR_ORIGINS,
            addresses={k: opt.pv.address(k, {}) for k in opt.pv.SITES},
            results={k: json.loads(v) for k, v in db.execute("SELECT * FROM probes")},
            values=opt.public(json.loads(profile().read_text()), overrides(db)),
            customized=list(overrides(db)),
            vars=opt.VARS,
        )


def config(db):
    return json.loads(db.execute("SELECT value FROM settings").fetchone()[0])


def log(db, msg):
    db.execute("INSERT INTO events VALUES(?,?)", (time.time(), msg))
    db.execute("DELETE FROM events WHERE rowid <= (SELECT max(rowid) - 500 FROM events)")


def log_job(db, job, msg):
    if job is None:
        return
    db.execute("INSERT INTO job_logs(job,at,message) VALUES(?,?,?)", (int(job), time.time(), str(msg)[:1000]))


def submounts():
    """st_dev alone cannot distinguish two bind mounts of the same device."""
    info = Path("/proc/self/mountinfo")
    if not info.is_file():
        return set()
    mounts = set()
    for line in info.read_bytes().splitlines():
        raw = re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m[1], 8)]), line.split()[4])
        path = Path(os.fsdecode(raw))
        if path != MEDIA and path.is_relative_to(MEDIA):
            mounts.add(path)
    return mounts


def exclusions(cfg):
    return {Path(cfg["success"]), Path(cfg["failure"]), MEDIA / ".mdcx-tmp", MEDIA / ".mdcx-duplicates"}


def paths(cfg, options=None):
    opts = {**opt.CUSTOM, **(options or cfg.get("options", {}))}
    roots = []
    for key in ("source", "success", "failure"):
        p = Path(cfg[key])
        if (
            not p.is_relative_to(MEDIA)
            or (p == MEDIA and key != "source")
            or ".." in p.parts
            or p.resolve() != p
            or any(t.startswith(".") for t in p.relative_to(MEDIA).parts)
        ):
            raise ValueError("目录必须在 /media 下，不可使用隐藏路径、上级路径或软链接")
        if any(p.is_relative_to(q) or q.is_relative_to(p) for q in roots if q != MEDIA):
            raise ValueError("输出目录不能相同或嵌套，只有监控 /media 时允许包含输出目录")
        roots.append(p)
    if not roots[0].is_dir():
        raise ValueError("监控目录不存在，请先在服务器创建")
    mounts = submounts()

    def volume(path):
        return max((m for m in mounts if path.is_relative_to(m)), key=lambda m: len(m.parts), default=MEDIA)

    for p, mode in zip(
        roots[1:], (opts["organize_mode"], opts["failure_mode"] if opts["send_failed"] else "inplace"), strict=True
    ):
        if mode == "inplace":
            continue
        if any(m != p and m.is_relative_to(p) for m in mounts):
            raise ValueError("目标目录内存在独立挂载")
        if mode == "hardlink" and volume(p) != volume(roots[0]):
            raise ValueError("检测到独立挂载，硬链接需要只挂载一次共同父目录 /media")
        p.mkdir(parents=True, exist_ok=True)
        if mode == "hardlink" and p.stat().st_dev != roots[0].stat().st_dev:
            raise ValueError("硬链接要求源和目标目录在同一文件系统")
    return roots


def profile():
    return STATE / "defaults.json"


def desktop_profile():
    path = Path((PROFILE / "MDCx.config").read_text().strip())
    rel = path.relative_to("/config")
    f = (PROFILE / rel).resolve(strict=True)
    if not f.is_relative_to(PROFILE) or f.suffix != ".json":
        raise ValueError("请在桌面版选择 /config 下的 JSON 配置")
    return f


def signature(p):
    return organize.signature(p)


def key(cfg):
    return json.dumps([cfg[x] for x in ("source", "success", "failure")])


def directories(cfg, options):
    roots = paths(cfg, options)
    inputs = [roots[0]]
    for name in options.get("extra_sources", []):
        src = paths({**cfg, "source": name}, options)[0]
        if any(src.is_relative_to(p) or p.is_relative_to(src) or src.name == p.name for p in inputs):
            raise ValueError("监控目录不能重名或嵌套")
        inputs.append(src)
    return inputs


def scan(manual=False):
    global last_scan, warning, scanning, manual_burst
    with lock, database() as db:
        cfg = config(db)
        warning = ""
        if not cfg["enabled"] and not manual and not scanning:
            return
        if manual:
            scanning = True
            log(db, "手动扫描已启动")
        options = {**opt.CUSTOM, **overrides(db)}
        extensions = {
            ext.lower() for ext in options.get("media_type", json.loads(profile().read_text())["media_type"])
        } - {".strm"}
        now = time.time()
        k = key(cfg)
        found = set()

        def onerror(e):
            raise e

        mounts = submounts()
        skip = exclusions(cfg) | mounts
        roots = directories(cfg, options)
        visited = {root: [] for root in roots}
        for root, (folder, dirs, files) in ((r, item) for r in roots for item in os.walk(r, onerror=onerror)):
            parent = Path(folder)
            if options["no_video_cleanup"] != "off":
                visited[root].append(parent)
            dirs[:] = [
                d
                for d in dirs
                if options["recurse"]
                and parent / d not in skip
                and d not in options["blocked_dirs"]
                and not d.startswith(".")
                and not d.lower().endswith(organize.PARTIAL_SUFFIXES)
            ]
            for name in files:
                p = parent / name
                if (
                    p in skip
                    or name.startswith(".")
                    or p.suffix.lower() not in extensions
                    or any(word.casefold() in name.casefold() for word in options["exclude"])
                    or (options["skip_existing"] and p.with_suffix(".nfo").is_file())
                    or p.is_symlink()
                ):
                    continue
                try:
                    if not p.is_file() or p.stat().st_size < max(1, options["min_mb"] * 1048576) or p.resolve() != p:
                        continue
                    sig = signature(p)
                except FileNotFoundError:
                    continue
                found.add((str(p), sig))
        for root in roots:
            organize.clean_dirs(
                visited[root],
                root,
                skip | {r for r in roots if r != root},
                options,
                extensions,
                now,
                lambda msg: log(db, msg),
            )
        known = {
            (r["source"], r["signature"]) for r in db.execute("SELECT source,signature FROM jobs WHERE config=?", (k,))
        }
        new_items = sorted(item for item in found if item not in known)
        if new_items:
            task_id = db.execute(
                "INSERT INTO tasks(path,kind,created,changed) VALUES(?,?,?,?)",
                (cfg["source"], "auto", now, now),
            ).lastrowid
            for src, sig in new_items:
                db.execute(
                    "INSERT OR IGNORE INTO jobs(source,signature,config,status,changed,task) VALUES(?,?,?,'waiting',?,?)",
                    (src, sig, k, now, task_id),
                )
            log(db, f"自动任务 #{task_id} · 发现 {len(new_items)} 个新增文件")
        for r in db.execute("SELECT * FROM jobs WHERE status IN ('waiting','queued')").fetchall():
            if k != r["config"] or (r["source"], r["signature"]) not in found:
                if db.execute("SELECT 1 FROM retries WHERE job=? AND at IS NULL", (r["id"],)).fetchone():
                    db.execute("UPDATE jobs SET status='failed' WHERE id=?", (r["id"],))
                else:
                    db.execute("DELETE FROM jobs WHERE id=?", (r["id"],))
            elif r["status"] == "waiting" and now - r["changed"] >= cfg["stable"]:
                db.execute(
                    "UPDATE jobs SET status='queued',changed=? WHERE id=?",
                    (now, r["id"]),
                )
        # 自动任务发现的文件若已从监控范围移除，清掉没有关联记录的空自动任务
        db.execute(
            "DELETE FROM tasks WHERE kind='auto' AND id NOT IN "
            "(SELECT DISTINCT task FROM jobs WHERE task IS NOT NULL)"
        )
        if manual:
            scanning = False
            manual_burst = db.execute(
                "SELECT count(*) FROM jobs WHERE status IN ('waiting','queued') AND config=?", (k,)
            ).fetchone()[0]
        last_scan = now
        warning = ""


def scrape(p, options=None, job=None):
    options = options or {}
    trace = ""
    with tempfile.TemporaryDirectory() as folder:
        stats = Path(folder) / "counts.json"
        logfile = Path(folder) / "trace.log"
        try:
            process = subprocess.run(
                [sys.executable, str(BASE / "worker.py"), str(p), str(profile()), str(stats), str(logfile)],
                stdout=subprocess.PIPE,
                check=False,
                stderr=subprocess.STDOUT,
                timeout=options.get("deadline", 900),
                input=json.dumps(options).encode(),
            )
        except subprocess.TimeoutExpired:
            if logfile.exists():
                trace = logfile.read_text(errors="replace")
            if trace:
                with database() as db:
                    for line in trace.splitlines():
                        if line.strip():
                            log_job(db, job, line.strip())
            return False, "刮削超时"
        if logfile.exists():
            trace = logfile.read_text(errors="replace")
        out = process.stdout.decode(errors="replace") if process.stdout else ""
        if out.strip():
            trace = (trace + "\n" + out) if trace else out
        if stats.exists():
            record(json.loads(stats.read_text()))
    if trace:
        with database() as db:
            for line in trace.splitlines():
                if line.strip():
                    log_job(db, job, line.strip())
    if process.returncode == 0 and not options.get("write_nfo", True):
        return True, "刮削完成"
    if process.returncode == 0 and any(p.parent.glob("*.nfo")):
        return True, "已生成 NFO"
    if process.returncode == 2:
        return False, "刮削失败，请核对番号、站点或网络"
    if process.returncode == 0:
        return False, "未生成 NFO"
    return False, f"刮削进程异常退出 ({process.returncode})，请检查配置后重试"


SUBTITLE_EXTS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".iso", ".wmv", ".flv", ".webm", ".ts", ".m2ts", ".rmvb", ".mpg", ".mpeg"}
_target_index = {"root": "", "at": 0.0, "by_key": {}}


def video_number(text):
    m = re.search(r"([A-Za-z]{2,8}[-_ ]?\d{2,5})", text)
    return m.group(1).upper().replace(" ", "-").replace("_", "-") if m else ""


def subtitle_next_to(video):
    """Return a real subtitle file matching the video stem, if any."""
    try:
        for f in sorted(video.parent.iterdir()):
            if (
                f.is_file()
                and not f.is_symlink()
                and f.suffix.lower() in SUBTITLE_EXTS
                and (f.stem == video.stem or f.name.startswith(video.stem + "."))
            ):
                return f
    except OSError:
        pass
    return None


def nfo_next_to(video):
    """Return an NFO file next to the video, if any."""
    nfo = video.with_suffix(".nfo")
    if nfo.is_file() and not nfo.is_symlink():
        return nfo
    try:
        for f in sorted(video.parent.glob("*.nfo")):
            if f.is_file() and not f.is_symlink():
                return f
    except OSError:
        pass
    return None


def target_index(root):
    """Cached index of success-dir videos keyed by stem and video number (60s TTL)."""
    now = time.time()
    if _target_index["root"] == str(root) and now - _target_index["at"] < 60:
        return _target_index["by_key"]
    with lock:
        if _target_index["root"] == str(root) and time.time() - _target_index["at"] < 60:
            return _target_index["by_key"]
        by_key = {}
        for base, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = [d for d in dirs if not d.startswith(".") and not (Path(base) / d).is_symlink()]
            for name in files:
                p = Path(base) / name
                if p.suffix.lower() not in VIDEO_EXTS or p.is_symlink():
                    continue
                stem = p.stem.upper()
                for key in dict.fromkeys(x for x in (stem, video_number(stem)) if x):
                    by_key.setdefault(key, []).append(p)
        _target_index.update(root=str(root), at=time.time(), by_key=by_key)
        return by_key


def existing_target(src, cfg, options, good):
    """Find an already-scraped output in the success dir that has a subtitle or NFO."""
    if not options.get("skip_existing_result", True) or options.get("wash_mode", "off") != "off":
        return None
    out = Path(cfg["success"])
    if not out.is_dir():
        return None
    num = video_number(src.stem)
    keys = list(dict.fromkeys(x for x in (src.stem.upper(), num) if x))
    index = target_index(out)
    candidates = [good]
    for key in keys:
        candidates.extend(index.get(key, []))
    try:
        with database() as db:
            for (r,) in db.execute(
                "SELECT result FROM jobs WHERE status='success' AND result!='' AND result LIKE ? ORDER BY id DESC LIMIT 100",
                (str(out) + "%",),
            ):
                p = Path(r)
                if p.stem.upper() == src.stem.upper() or (num and (num in p.name.upper() or num in p.parent.name.upper())):
                    candidates.append(p)
    except (sqlite3.Error, OSError):
        pass
    strict = options.get("skip_existing_subtitle_only", False)
    seen = set()
    for p in candidates:
        try:
            if p in seen or not p.is_file() or p.is_symlink() or not p.is_relative_to(out):
                continue
            seen.add(p)
            sub = subtitle_next_to(p)
            nfo = None if strict else nfo_next_to(p)
            if sub or nfo:
                return p, sub or nfo
        except OSError:
            continue
    return None


def place(row, cfg, runner=scrape):
    src = Path(row["source"])
    root, a, b = paths(cfg)
    if any(src.is_relative_to(p) for p in exclusions(cfg)):
        raise ValueError("输出、临时目录及独立挂载内的文件不能作为源视频")
    if not src.is_relative_to(root):
        root = next(p for p in directories(cfg, cfg["options"]) if src.is_relative_to(p))
        a, b = a / root.name, b / root.name

    if any(src.is_relative_to(p) and not root.is_relative_to(p) for p in submounts()):
        raise ValueError("不可扫描未配置的独立挂载")

    def check():
        if not src.is_relative_to(root) or src.resolve() != src or signature(src) != row["signature"]:
            raise ValueError("源文件已变动，等待重新扫描")

    check()
    relative = src.relative_to(root)

    # Preserve the relative parent and give each title its own sidecar directory.
    def destination(out):
        d = out / relative.parent / src.stem
        if d.resolve() != d or not d.is_relative_to(out) or src.stem in (".", ".."):
            raise ValueError("目标目录越界或存在软链接")
        return d / src.name

    options = {**opt.CUSTOM, **cfg.get("options", {})}
    mode = options["organize_mode"]
    engine = options["scrape_mode"]
    if mode not in organize.MODES or engine not in organize.ENGINES:
        raise ValueError("无效的整理或刮削模式")
    options["video_only"] = engine == "video"
    if options["video_only"]:
        options.update(strict_images=False, strict_metadata=False, local_cover=False, write_nfo=True)
    good, bad = destination(a), destination(b)
    cfg["_mode"] = mode

    if engine not in ("update", "read"):
        hit = existing_target(src, cfg, options, good)
        if hit:
            target, evidence = hit
            kind = "字幕" if evidence.suffix.lower() in SUBTITLE_EXTS else "NFO"
            with database() as db:
                log_job(db, row["id"], f"目标已存在且有{kind}，跳过刮削 · {target} · {evidence.name}")
            return "duplicate", str(target), f"目标已存在且有{kind}，已跳过刮削（{evidence.name}）"

    def same(p):
        return not p.is_symlink() and p.is_file() and p.samefile(src)

    if (
        mode == "hardlink"
        and engine == "normal"
        and options["folder_template"] == options["output_template"] == "{source}"
        and same(good)
        and any(good.parent.glob("*.nfo"))
    ):
        return "success", str(good), "目标已存在，已核对硬链接"
    if options["dedup_enabled"] and engine not in ("update", "read"):
        match = dedup.find(database, signature, row, Path(cfg["success"]), options)
        check()
        if match:
            cfg["_match"] = match
            if options["dedup_skip"] and match["method"] in ("inode", "sha256"):
                if options["dedup_archive"]:
                    match["archive"] = dedup.archive(MEDIA, src, row["id"])
                check()
                with database() as db:
                    log_job(db, row["id"], f"去重命中 · {match['method']} · 与成功记录 #{match['original']} 内容一致")
                return "duplicate", match["result"], f"与成功记录 #{match['original']} 内容一致，已跳过刮削"
    staging = src.parent if mode == "inplace" else a / ".mdcx-tmp"
    if staging.resolve() != staging:
        raise ValueError("临时目录不可为软链接")
    staging.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=staging, prefix=".mdcx-work-") as work:
        staged = Path(work) / src.name
        try:
            os.link(src, staged, follow_symlinks=False)
        except OSError:
            if mode == "hardlink":
                raise
            try:
                staged.symlink_to(src)
            except OSError:
                if mode not in ("copy", "move", "inplace"):
                    raise
                organize.checked_copy(src, staged)
                options["_staged_copy"] = signature(staged)
        options["_input"] = str(src)
        with database() as db:
            log_job(db, row["id"], f"准备刮削 · {organize.ENGINES[engine]} · {organize.MODES[mode]}")
        if engine == "read":
            ok, note = organize.read_local(src, Path(work))
        if engine != "read" or (not ok and options["read_fallback"]):
            ok, note = runner(staged, options, row["id"]) if runner is scrape else runner(staged)
        check()
        if ok:
            issue = features.verify(src, Path(work), options)
            if issue:
                ok, note = False, issue
        dest = good if ok else bad
        if ok:
            if options.get("write_nfo", True) and not any(Path(work).glob("*.nfo")):
                raise ValueError("刮削缺少 NFO")
            if not staged.samefile(src) and options.get("_staged_copy") != signature(staged):
                raise ValueError("临时视频校验失败")
            if mode == "inplace":
                if not options["video_only"]:
                    with lock:
                        check()
                        organize.sidecars(Path(work), src, options["replace_metadata"])
                return "success", str(src), note + " · 原地整理"

            values = {"source": src.stem}
            if any("{" in options[k].replace("{source}", "") for k in ("folder_template", "output_template")):
                meta = ET.parse(next(Path(work).glob("*.nfo"))).getroot()
                for k in ("title", "year", "studio", "director"):
                    values[k] = meta.findtext(k)
                values.update(
                    number=meta.findtext("num") or meta.findtext("id") or src.stem,
                    actor=meta.findtext("actor/name"),
                    series=meta.findtext("set/name") or meta.findtext("set"),
                )
                values = {k: v or "未知" for k, v in values.items()}
            folder = opt.render_name(options["folder_template"], values, True)
            stem = str(opt.render_name(options["output_template"], values))
            dest = a / relative.parent / folder / (stem + src.suffix)
            if dest.parent.resolve() != dest.parent or not dest.is_relative_to(a):
                raise ValueError("目标目录存在软链接或路径异常")
            if (
                engine == "update"
                and row["result"] == str(dest)
                and row["mode"] == mode
                and organize.valid(dest, src, mode, row["output_signature"] or row["signature"])
            ):
                with lock:
                    check()
                    organize.sidecars(Path(work), dest, True, staged.name)
                return "success", str(dest), note + " · 已更新原有输出的元数据"
            if dest.resolve() != dest and options["conflict"] != "number":
                raise ValueError("目标路径异常")
            if options["conflict"] == "number" and dest.parent.exists():
                for i in range(1, 10000):
                    alt = dest.parent.with_name(dest.parent.name + f" ({i})")
                    if not alt.exists() and not alt.is_symlink():
                        dest = alt / dest.name
                        break
            if stem != src.stem:
                for f in list(Path(work).iterdir()):
                    if f.is_file() and (f.name.startswith(src.stem + ".") or f.name.startswith(src.stem + "-")):
                        renamed = f.with_name(stem + f.name[len(src.stem) :])
                        if renamed.exists():
                            raise ValueError("附属文件重名")
                        f.rename(renamed)
            staged = Path(work) / dest.name
            if not staged.samefile(src) and options.get("_staged_copy") != signature(staged):
                raise ValueError("临时视频异常")
            if options["video_only"]:
                for file in Path(work).iterdir():
                    if file != staged and file.is_file():
                        file.unlink()
            if (mode in ("symlink", "copy") and not options.get("_staged_copy")) or staged.is_symlink():
                staged.unlink()
                organize.materialize(src, staged, dest, mode)
            output_sig = signature(src if mode == "symlink" else staged)
            if options["keep_subs"]:
                for sub in src.parent.iterdir():
                    if (
                        sub.name.startswith(src.stem + ".")
                        and sub.suffix.lower() in {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}
                        and not sub.is_symlink()
                        and sub.is_file()
                    ):
                        new = Path(work) / (stem + sub.name[len(src.stem) :])
                        if not new.exists():
                            organize.materialize(sub, new, dest.parent / new.name, "copy" if mode == "move" else mode)
            check()
            dest.parent.parent.mkdir(parents=True, exist_ok=True)
            old = None
            if options["wash_mode"] != "off":
                with database() as db:
                    previous = db.execute(
                        "SELECT source,result FROM jobs WHERE status='success' AND config=? ORDER BY id DESC",
                        (key(cfg),),
                    ).fetchall()
                old, msg = features.compare(src, Path(work), a, options, previous)
                note += " · " + msg if msg else ""
                if old is False:
                    return "success", "", note
            with lock:
                check()
                note += features.publish(Path(work), dest, old, a, options)
                if not organize.valid(dest, src, mode, output_sig):
                    raise ValueError("发布校验失败，原文件已保留")
                if mode == "move":
                    organize.finish_move(src, dest, row["signature"], output_sig, root, options["move_prune"])
        else:
            cfg["_mode"] = options["failure_mode"] if options["send_failed"] else "keep"
            if not options["send_failed"]:
                return "failed", "", note
            with lock:
                check()
                organize.failure(src, dest, cfg["_mode"], row, root, options["move_prune"])
        return ("success" if ok else "failed"), str(dest), note


def process_one(runner=scrape):
    global manual_burst
    with lock, database() as db:
        cfg = config(db)
        cfg["options"] = {k: v for k, v in overrides(db).items() if not k.startswith(("assrt_", "opensubtitles_"))}
        raw = json.loads(profile().read_text())
        cfg["options"].setdefault("tpdb_hash", "theporndb_no_hash" not in raw.get("switch_on", []))
        for field in ("download_files", "pic_simple_name"):
            if field in raw:
                cfg["options"].setdefault(field, raw[field])
        if not cfg["enabled"] and not scanning:
            # 目录监控关闭时仍处理手动任务；手动扫描触发的当前队列只处理一次
            row = db.execute(
                "SELECT * FROM jobs WHERE status='queued' AND config=? "
                "AND task IN (SELECT id FROM tasks WHERE kind IN ('folder','file')) ORDER BY id LIMIT 1",
                (key(cfg),),
            ).fetchone()
            if not row and manual_burst > 0:
                row = db.execute(
                    "SELECT * FROM jobs WHERE status IN ('waiting','queued') AND config=? ORDER BY id LIMIT 1",
                    (key(cfg),),
                ).fetchone()
                if row:
                    manual_burst -= 1
                    if row["status"] == "waiting":
                        db.execute("UPDATE jobs SET status='queued',changed=? WHERE id=?", (time.time(), row["id"]))
        else:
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
        if not any(Path(row["source"]).is_relative_to(src) for src in directories(cfg, cfg["options"])):
            db.execute("DELETE FROM jobs WHERE id=?", (row["id"],))
            return True
        log(db, "开始刮削 " + row["source"])
        log_job(db, row["id"], "任务开始 · 源文件 " + row["source"])
    try:
        status, result, note = place(row, cfg, runner)
    except Exception as e:
        status, result, note = "error", row["result"], str(e)[:350]
    settings = {**opt.CUSTOM, **cfg["options"]}
    output_signature = row["output_signature"]
    try:
        output_signature = (
            signature(Path(result)) if result and status in ("success", "failed") else row["output_signature"]
        )
        cfg["_output_signature"] = output_signature
        cleanup.resolve(sys.modules[__name__], row, cfg, settings, status, result)
    except Exception as exc:
        note += f" · 失败链接清理异常 {exc}"
    with database() as db:
        db.execute(
            "UPDATE jobs SET status=?,result=?,note=?,changed=?,mode=?,output_signature=?,engine=? WHERE id=?",
            (
                status,
                result,
                note,
                time.time(),
                cfg.get("_mode", "hardlink") if status != "error" else row["mode"],
                output_signature,
                settings["scrape_mode"],
                row["id"],
            ),
        )
        log_job(db, row["id"], f"刮削结束 · 状态 {status} · 输出 {result or '无'} · {note}")
        dedup.finish(db, row, status, result, cfg.get("_match"))
        if (
            settings["subtitle_auto"]
            and settings["scrape_mode"] not in ("video", "read")
            and status == "success"
            and result
        ):
            subtitles.queue(db, row["id"])
        log(db, row["source"] + " · " + note + " " + result)
    if settings["telegram_enabled"] or settings["webhook_enabled"]:
        failures = features.notify(settings, row["source"], status, result, note)
        if failures:
            with database() as db:
                log(db, "通知失败 · " + ", ".join(failures))
    return True


def worker_count(db):
    try:
        return max(1, min(8, int(config(db).get("workers", DEFAULT["workers"]))))
    except (TypeError, ValueError):
        return DEFAULT["workers"]


def _scrape_worker(slot):
    global warning
    while True:
        try:
            with database() as db:
                want = worker_count(db)
            if slot >= want:
                return
            if process_one():
                continue
        except Exception as e:
            warning = str(e)[:250]
            print(warning)
        time.sleep(1)


def loop(work):
    global warning
    if work == process_one:
        threads = []
        while True:
            try:
                with database() as db:
                    want = worker_count(db)
            except Exception as e:
                warning = str(e)[:250]
                print(warning)
                want = DEFAULT["workers"]
            live = {int(t.name.split("-")[-1]): t for t in threads if t.is_alive()}
            threads = [live[s] for s in sorted(live) if s < want]
            for slot in range(want):
                if slot not in live:
                    t = threading.Thread(
                        target=_scrape_worker,
                        args=(slot,),
                        name="scrape-" + str(slot),
                        daemon=True,
                    )
                    t.start()
                    threads.append(t)
            time.sleep(1)
    while True:
        try:
            if work():
                continue
        except Exception as e:
            warning = str(e)[:250]
            print(warning)
        if work == scan:
            with database() as db:
                interval = overrides(db).get("interval", 4)
            wake.wait(interval)
            wake.clear()
        else:
            time.sleep(1)


def change(data):
    global scanning, manual_burst
    action = data["action"]
    if action == "scan":
        scan(True)
        return
    if action == "manual_subtitle":
        return subtitles.create(sys.modules[__name__], data)
    if action == "task":
        return {"ok": True, "task": create_task(data)}
    if action == "delete":
        delete_records(data.get("ids"))
        return {"ok": True}
    with lock, database() as db:
        cfg = config(db)
        if action == "save":
            new = {k: data[k] for k in DEFAULT}
            if type(new["stable"]) != int or not 5 <= new["stable"] <= 3600 or type(new["enabled"]) != bool:
                raise ValueError("稳定时间应为 5 至 3600 秒")
            if "workers" in new and (type(new["workers"]) != int or not 1 <= new["workers"] <= 8):
                raise ValueError("同时刮削任务数应为 1 至 8")
            if key(cfg) != key(new) and db.execute("SELECT 1 FROM jobs WHERE status='running'").fetchone():
                raise ValueError("请等待当前任务结束再更换路径")
            if "options" in data:
                prev = overrides(db)
                for name in data.get("reset", []):
                    prev.pop(name, None)
                opts = opt.validate(data["options"], prev, json.loads(profile().read_text()))
                db.execute("INSERT OR REPLACE INTO overrides VALUES(1,?)", (json.dumps(opts),))
            directories(new, overrides(db))
            if set(data.get("options", {})).intersection({"proxy", "use_proxy", "timeout"}):
                db.execute("DELETE FROM probes")
            for credential, site in [
                ("stashdb_key", "stashdb"),
                ("tmdb_key", "tmdb"),
                ("theporndb_api_token", "actor_tpdb"),
                ("theporndb_api_token", "theporndb"),
            ]:
                if credential in data.get("options", {}) or credential in data.get("reset", []):
                    db.execute("DELETE FROM probes WHERE site=?", (site,))
            for site in data.get("options", {}).get("rules", {}):
                db.execute("DELETE FROM probes WHERE site=?", (site,))
            for name in data.get("options", {}):
                if name.startswith("site_configs."):
                    db.execute("DELETE FROM probes WHERE site=?", (name.split(".")[1],))
            db.execute("UPDATE settings SET value=?", (json.dumps(new),))
            if key(cfg) != key(new):
                db.execute("""UPDATE jobs SET status='failed' WHERE status IN ('waiting','queued')
                              AND id IN (SELECT job FROM retries WHERE at IS NULL)""")
                db.execute("DELETE FROM jobs WHERE status IN ('waiting','queued')")
            scanning = False
            manual_burst = 0
            log(db, "保存设置 · " + ("监控已启用" if new["enabled"] else "监控已暂停"))
        elif action == "rescrape":
            job = db.execute(
                "SELECT * FROM jobs WHERE id=? AND config=? AND status='duplicate'", (int(data["id"]), key(cfg))
            ).fetchone()
            if not job or not Path(job["source"]).is_file() or signature(Path(job["source"])) != job["signature"]:
                raise ValueError("源文件或配置已变化，请重新扫描")
            db.execute("UPDATE matches SET bypass=1 WHERE job=?", (job["id"],))
            db.execute(
                "UPDATE jobs SET status='queued',changed=?,result='',note='' WHERE id=?", (time.time(), job["id"])
            )
            log(db, "单独刮削 #" + str(job["id"]))
            log_job(db, job["id"], "手动安排单独刮削")
        elif action == "subtitle":
            ids = [int(i) for i in data["ids"]] if "ids" in data else [int(data["id"])]
            jobs = [
                i
                for i in ids
                if db.execute(
                    "SELECT 1 FROM jobs WHERE id=? AND config=? AND status='success' AND result!=''", (i, key(cfg))
                ).fetchone()
            ]
            if not jobs:
                raise ValueError("仅支持当前目录的成功输出")
            for job in jobs:
                subtitles.queue(db, job)
            log(db, "安排下载字幕 #" + ", #".join(str(i) for i in jobs[:20]))
        elif action == "retry":
            ids = [int(i) for i in data["ids"]] if "ids" in data else [int(data["id"])]
            count, retried = 0, []
            for job in ids:
                moved = db.execute(
                    "SELECT * FROM jobs WHERE id=? AND status='failed' AND mode='move' AND config=?", (job, key(cfg))
                ).fetchone()
                if moved:
                    origin = Path(moved["source"])
                    if not any(origin.is_relative_to(r) for r in directories(cfg, overrides(db))) or any(
                        origin.is_relative_to(p) for p in exclusions(cfg)
                    ):
                        raise ValueError("原路径不在当前监控范围内")
                    sig = organize.restore(moved, cfg)
                    db.execute("UPDATE jobs SET signature=?,result='',output_signature='' WHERE id=?", (sig, job))
                cleanup.remember(db, job)
                n = db.execute(
                    "UPDATE jobs SET status='waiting',changed=? WHERE id=? AND status IN ('failed','error') AND config=?",
                    (time.time(), job, key(cfg)),
                ).rowcount
                if n:
                    count += n
                    retried.append(job)
                    log_job(db, job, "手动安排重试")
            if not count:
                raise ValueError("该记录不可重试，请检查目录设置")
            scanning = True
            log(db, "安排重试 #" + ", #".join(str(i) for i in retried[:20]))
        else:
            raise ValueError("未知操作")
    wake.set()


def media_extensions(options):
    return {ext.lower() for ext in options.get("media_type", json.loads(profile().read_text())["media_type"])} - {
        ".strm"
    }


def browse(rel="", subtitle=False):
    rel = str(rel or "").strip("/")
    parts = Path(rel).parts
    if ".." in parts or any(p.startswith(".") for p in parts):
        raise ValueError("路径不合法")
    current = MEDIA.joinpath(*parts)
    if not current.is_dir() or current.is_symlink() or current.resolve() != current:
        raise ValueError("目录不存在或不可访问")
    with database() as db:
        cfg = config(db)
        options = {**opt.CUSTOM, **overrides(db)}
    extensions = media_extensions(options)
    skip = submounts() if subtitle else exclusions(cfg) | submounts()
    if any(current.is_relative_to(s) for s in skip):
        raise ValueError("不可访问该目录")
    folders, files = [], []
    for entry in sorted(current.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold())):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if any(entry.is_relative_to(s) or (not subtitle and s.is_relative_to(entry)) for s in skip):
            continue
        if entry.is_dir():
            folders.append(dict(name=entry.name, path=str(entry.relative_to(MEDIA))))
        elif entry.is_file() and entry.suffix.lower() in extensions:
            files.append(dict(name=entry.name, path=str(entry.relative_to(MEDIA)), size=entry.stat().st_size))
    return dict(path="" if current == MEDIA else str(current.relative_to(MEDIA)), folders=folders, files=files)


def create_task(data):
    global scanning
    raw = str(data.get("path", "")).strip()
    target = Path(raw)
    if (
        not target.is_absolute()
        or ".." in target.parts
        or not target.is_relative_to(MEDIA)
        or target.resolve() != target
        or target.is_symlink()
    ):
        raise ValueError("路径必须在 /media 下，不可使用上级路径或软链接")
    if any(part.startswith(".") for part in target.relative_to(MEDIA).parts):
        raise ValueError("不可选择隐藏目录或文件")
    with lock, database() as db:
        cfg = config(db)
        options = {**opt.CUSTOM, **overrides(db)}
        if any(target.is_relative_to(s) for s in exclusions(cfg)) or any(
            target.is_relative_to(s) and not Path(cfg["source"]).is_relative_to(s) for s in submounts()
        ):
            raise ValueError("输出目录、临时目录及独立挂载内不可创建任务")
        roots = directories(cfg, options)
        if not any(target.is_relative_to(r) for r in roots):
            raise ValueError("请选择监控目录内的文件夹或视频文件")
        extensions = media_extensions(options)
        minimum = max(1, options["min_mb"] * 1048576)
        now = time.time()
        k = key(cfg)
        candidates = []
        if target.is_dir():
            skip = exclusions(cfg) | submounts()
            active_root = next(r for r in roots if target.is_relative_to(r))
            if set(target.relative_to(active_root).parts).intersection(options["blocked_dirs"]):
                raise ValueError("目标目录已排除")
            visited = []
            for folder, dirs, files in os.walk(target, onerror=lambda e: (_ for _ in ()).throw(e)):
                parent = Path(folder)
                visited.append(parent)
                dirs[:] = [
                    d
                    for d in dirs
                    if options["recurse"]
                    and parent / d not in skip
                    and d not in options["blocked_dirs"]
                    and not d.startswith(".")
                    and not d.lower().endswith(organize.PARTIAL_SUFFIXES)
                ]
                for name in files:
                    p = parent / name
                    if (
                        p in skip
                        or name.startswith(".")
                        or p.suffix.lower() not in extensions
                        or any(word.casefold() in name.casefold() for word in options["exclude"])
                        or (options["skip_existing"] and p.with_suffix(".nfo").is_file())
                        or p.is_symlink()
                    ):
                        continue
                    try:
                        if not p.is_file() or p.stat().st_size < minimum or p.resolve() != p:
                            continue
                        candidates.append((p, signature(p)))
                    except FileNotFoundError:
                        continue
            organize.clean_dirs(visited, active_root, skip, options, extensions, now, lambda msg: log(db, msg))
            kind = "folder"
        elif target.is_file():
            if target.suffix.lower() not in extensions or target.stat().st_size < minimum:
                raise ValueError("请选择受支持的视频文件")
            candidates = [(target, signature(target))]
            kind = "file"
        else:
            raise ValueError("路径不存在")
        task_id = db.execute(
            "INSERT INTO tasks(path,kind,created,changed) VALUES(?,?,?,?)", (str(target), kind, now, now)
        ).lastrowid
        for p, sig in candidates:
            old = db.execute(
                "SELECT id,status FROM jobs WHERE source=? AND signature=? AND config=?", (str(p), sig, k)
            ).fetchone()
            if old and old["status"] == "running":
                continue
            if old:
                if old["status"] == "failed":
                    cleanup.remember(db, old["id"])
                db.execute(
                    "UPDATE jobs SET task=?,status='queued',changed=?,result=CASE WHEN status IN ('success','failed') THEN result ELSE '' END,note='' WHERE id=?",
                    (task_id, now, old["id"]),
                )
                job_id = old["id"]
            else:
                job_id = db.execute(
                    "INSERT INTO jobs(source,signature,config,status,changed,task) VALUES(?,?,?,'queued',?,?)",
                    (str(p), sig, k, now, task_id),
                ).lastrowid
            log_job(db, job_id, f"手动任务 #{task_id} · {'重新入队' if old else '已入队'}")
        log(
            db,
            f"创建任务 #{task_id} · {'文件夹' if kind == 'folder' else '单文件'} · {target} · {len(candidates)} 个文件",
        )
    wake.set()
    return task_id


def delete_records(ids):
    if not isinstance(ids, list) or not ids:
        raise ValueError("请选择要删除的记录")
    ids = list(dict.fromkeys(int(i) for i in ids))
    with lock, database() as db:
        for start in range(0, len(ids), 400):
            chunk = ids[start : start + 400]
            marks = ",".join("?" * len(chunk))
            job_ids = [r[0] for r in db.execute(f"SELECT id FROM jobs WHERE id IN ({marks})", chunk)]
            if job_ids:
                marks = ",".join("?" * len(job_ids))
                db.execute(f"DELETE FROM job_logs WHERE job IN ({marks})", job_ids)
                db.execute(f"DELETE FROM subtitles WHERE job IN ({marks})", job_ids)
                db.execute(f"DELETE FROM jobs WHERE id IN ({marks})", job_ids)
            resolved = [i for i in chunk if i not in set(job_ids)]
            if resolved:
                marks = ",".join("?" * len(resolved))
                db.execute(f"DELETE FROM retries WHERE job IN ({marks})", resolved)
        log(
            db,
            "删除记录 #"
            + ", #".join(str(i) for i in ids[:20])
            + (" ... 共 " + str(len(ids)) + " 条" if len(ids) > 20 else ""),
        )


def nfo_info(result):
    """Read the metadata and images produced by MDCx next to a successful output."""
    try:
        p = Path(result or "")
        if not p.is_file() or not p.is_relative_to(MEDIA):
            return {}, []
        nfo = p.with_suffix(".nfo")
        if not nfo.is_file():
            cands = sorted(nfo.parent.glob("*.nfo"))
            nfo = cands[0] if cands else None
        if not nfo or not nfo.is_file() or nfo.is_symlink():
            parent_nfo = sorted(q for q in p.parent.parent.glob("*.nfo") if not q.is_symlink())
            nfo = parent_nfo[0] if parent_nfo else None
        if not nfo or not nfo.is_file() or nfo.is_symlink():
            return {}, []
        root = ET.parse(nfo).getroot()
    except Exception:
        return {}, []

    def text(tag):
        el = root.find(tag)
        return (el.text or "").strip() if el is not None else ""

    def many(tag):
        return list(dict.fromkeys((e.text or "").strip() for e in root.findall(tag) if (e.text or "").strip()))

    meta = {
        k: text(k)
        for k in (
            "num",
            "title",
            "originaltitle",
            "plot",
            "outline",
            "premiered",
            "releasedate",
            "year",
            "runtime",
            "mpaa",
            "countrycode",
            "director",
            "studio",
            "maker",
            "publisher",
            "label",
            "rating",
            "tagline",
        )
    }
    meta["actors"] = many("actor/name")
    meta["genres"] = many("tag") or many("genre")
    meta["set"] = text("set/name") or text("set")
    images = []
    try:
        for folder in (p.parent, p.parent.parent):
            for f in sorted(folder.iterdir()):
                if f.is_file() and not f.is_symlink() and f.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                    rel = str(f.relative_to(MEDIA))
                    if rel not in images:
                        images.append(rel)
            if len(images) >= 12:
                break
    except (OSError, ValueError):
        pass
    return meta, images[:12]


def image(rel):
    rel = str(rel or "").strip("/")
    parts = Path(rel).parts
    if not parts or ".." in parts or any(p.startswith(".") for p in parts):
        raise ValueError("路径不合法")
    p = MEDIA.joinpath(*parts)
    if not p.is_file() or p.is_symlink() or p.resolve() != p or not p.is_relative_to(MEDIA):
        raise ValueError("文件不存在")
    types = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
    ctype = types.get(p.suffix.lower())
    if not ctype or p.stat().st_size > 8 * 1024 * 1024:
        raise ValueError("不支持的图片")
    return p.read_bytes(), ctype


def detail(job_id):
    job_id = int(job_id)
    with database() as db:
        row = db.execute("SELECT * FROM job_history WHERE id=?", (job_id,)).fetchone()
        if not row:
            return None
        item = dict(row)
        if item["status"] == "success" and item["result"]:
            sub = db.execute("SELECT status,note,updated FROM subtitles WHERE job=?", (job_id,)).fetchone()
            if sub:
                item["subtitle"] = dict(sub)
        match = db.execute("SELECT * FROM matches WHERE job=?", (job_id,)).fetchone()
        if match:
            item["match"] = dict(match)
        retry = db.execute("SELECT * FROM retries WHERE job=?", (job_id,)).fetchone()
        if retry and retry["at"] is not None:
            item["retry"] = dict(retry)
        logs = [dict(r) for r in db.execute("SELECT at,message FROM job_logs WHERE job=? ORDER BY id", (job_id,))]
        meta, images = nfo_info(item.get("result"))
        item["meta"] = meta
        item["images"] = images
        return dict(job=item, logs=logs)


def task_detail(task_id, offset=0):
    """Aggregate the scraped results of one task, with NFO metadata and images."""
    task_id = int(task_id)
    with database() as db:
        row = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not row:
            return None
        task = dict(row)
        task["stats"] = dict(
            db.execute("SELECT status,count(*) FROM jobs WHERE task=? GROUP BY status", (task_id,))
        )
        task["total"] = sum(task["stats"].values())
        jobs = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM job_history WHERE task=? ORDER BY id DESC LIMIT 50 OFFSET ?",
                (task_id, max(0, min(int(offset), 9999999))),
            )
        ]
        for item in jobs:
            meta, images = nfo_info(item.get("result"))
            item["meta"] = meta
            item["images"] = images
        return dict(task=task, jobs=jobs)


def history_where(db, status="", task="", q="", no_subtitle=False, no_result=False, manual=False):
    show = overrides(db).get("show_resolved", True)
    statuses = set()
    raw = {"success", "resolved", "failed", "error", "running", "queued", "waiting", "duplicate"}
    for key in [s.strip() for s in status.split(",")] if status else []:
        if key in STATUS_FILTERS:
            statuses.update(STATUS_FILTERS[key])
        elif key in raw:
            statuses.add(key)
    clauses = ["(? OR status!='resolved')"]
    params = [show]
    if statuses:
        clauses.append("status IN (" + ",".join("?" * len(statuses)) + ")")
        params.extend(sorted(statuses))
    if task:
        try:
            clauses.append("task=?")
            params.append(int(task))
        except ValueError:
            clauses.append("1=0")
    q = q.strip()
    if q:
        like = "%" + q + "%"
        clauses.append("(source LIKE ? OR result LIKE ? OR note LIKE ? OR CAST(task AS TEXT)=?)")
        params.extend([like, like, like, q])
    if no_subtitle:
        clauses.append("NOT (status='success' AND result!='' AND id IN (SELECT job FROM subtitles))")
    if no_result:
        clauses.append("(result IS NULL OR result='')")
    if manual:
        clauses.append("task IS NOT NULL")
    return " AND ".join(clauses), params, statuses


def ids(status="", task="", q="", no_subtitle=False, no_result=False, manual=False):
    with database() as db:
        where, params, _ = history_where(db, status, task, q, no_subtitle, no_result, manual)
        return [
            r[0]
            for r in db.execute("SELECT id FROM job_history WHERE " + where + " ORDER BY changed DESC,id DESC", params)
        ]


def state(offset=0, duplicates=False, status="", task="", q="", no_subtitle=False, no_result=False, manual=False):
    with database() as db:
        show = overrides(db).get("show_resolved", True)
        where, params, statuses = history_where(db, status, task, q, no_subtitle, no_result, manual)
        jobs = [
            dict(r)
            for r in db.execute(
                "SELECT * FROM job_history WHERE " + where + " ORDER BY changed DESC,id DESC LIMIT 50 OFFSET ?",
                (*params, offset),
            )
        ]
        elapsed = {}
        if jobs:
            marks = ",".join("?" * len(jobs))
            for r in db.execute(
                "SELECT job,max(at)-min(at) FROM job_logs WHERE job IN (" + marks + ") GROUP BY job",
                [j["id"] for j in jobs],
            ):
                elapsed[r[0]] = max(0.0, r[1] or 0.0)
        covers = {}
        for j in jobs:
            j["elapsed"] = round(elapsed.get(j["id"], 0.0), 2)
            if j["status"] == "success" and j["result"]:
                sub = db.execute("SELECT status,note FROM subtitles WHERE job=?", (j["id"],)).fetchone()
                if sub:
                    j["subtitle"] = dict(sub)
                if j["result"] not in covers:
                    _, imgs = nfo_info(j["result"])
                    covers[j["result"]] = next(
                        (p for p in imgs if "poster" in p.lower()), imgs[0] if imgs else ""
                    )
                j["cover"] = covers[j["result"]]
        active = [
            dict(r)
            for r in db.execute(
                "SELECT id,source,status,changed,result,note,task FROM jobs WHERE status IN ('running','waiting','queued') ORDER BY status='running' DESC,id LIMIT 50"
            )
        ]
        counts = dict(
            db.execute("SELECT status,count(*) FROM job_history WHERE ? OR status!='resolved' GROUP BY status", (show,))
        )
        filtered_total = (
            db.execute("SELECT count(*) FROM job_history WHERE " + where, params).fetchone()[0]
            if statuses or task or q or no_subtitle or no_result or manual
            else sum(counts.values())
        )
        # 任务列表只展示手动创建的任务；自动监控任务按扫描批次单独列出
        tasks = [
            dict(r, stats={})
            for r in db.execute(
                "SELECT * FROM tasks WHERE kind IN ('folder','file') ORDER BY id DESC LIMIT 100"
            )
        ]
        auto_tasks = [
            dict(r, stats={})
            for r in db.execute(
                "SELECT * FROM tasks WHERE kind='auto' ORDER BY id DESC LIMIT 100"
            )
        ]
        for t in tasks + auto_tasks:
            t["stats"] = dict(db.execute("SELECT status,count(*) FROM jobs WHERE task=? GROUP BY status", (t["id"],)))
            t["total"] = sum(t["stats"].values())
        auto_tasks = [t for t in auto_tasks if t["total"] > 0][:50]
        events = [dict(r) for r in db.execute("SELECT * FROM events ORDER BY rowid DESC LIMIT 120")]
        week = db.execute(
            "SELECT count(*) FROM jobs WHERE status='success' AND changed>?",
            (time.time() - 604800,),
        ).fetchone()[0]
        return dict(
            version=os.getenv("MONITOR_REVISION", "MDCx")[:12],
            cfg=config(db),
            interval=overrides(db).get("interval", 4),
            refresh=overrides(db).get("refresh_seconds", 6),
            duplicates=dedup.listing(db, offset) if duplicates else None,
            jobs=jobs,
            active=active,
            counts=counts,
            tasks=tasks,
            auto_tasks=auto_tasks,
            filtered_total=filtered_total,
            events=events,
            week=week,
            last=last_scan,
            warning=warning,
            manual=scanning,
        )


def save_probe(site, result):
    with database() as db:
        row = db.execute("SELECT result FROM probes WHERE site=?", (site,)).fetchone()
        prev = json.loads(row[0]) if row else {}
        result["samples"] = prev.get("samples", int(bool(prev))) + 1
        result["passed"] = prev.get("passed", int(prev.get("label") == "可用")) + int(result["label"] == "可用")
        db.execute("INSERT OR REPLACE INTO probes VALUES(?,?)", (site, json.dumps(result)))


def scheduled_probes():
    last = time.monotonic()
    while True:
        time.sleep(30)
        try:
            with database() as db:
                opts = overrides(db)
            interval = opts.get("status_minutes", 0) * 60
            if not interval or time.monotonic() - last < interval:
                continue
            last = time.monotonic()
            for site in [*opt.pv.SITES, *opt.pv.ACTOR_ORIGINS]:
                with database() as db:
                    opts = overrides(db)
                if not opts.get("status_minutes"):
                    break
                if site == "official" or site in opts.get("disabled_sites", []) + opts.get("disabled_actors", []):
                    continue
                cfg = opt.merge(json.loads(profile().read_text()), opts)
                cfg.update({k: opts.get(k, opt.CUSTOM[k]) for k in ("tmdb_key", "stashdb_key", "rules")})
                with contextlib.suppress(Exception):
                    save_probe(site, opt.pv.probe(site, cfg))
        except Exception:
            continue


def preview(data, cfg):
    import httpx

    site = data["site"]
    q = data["query"].strip()
    cat = opt.pv.catalog
    if site not in cat.MOVIES and site not in cat.ACTORS or not q or len(q) > 100:
        raise ValueError("请输入有效番号或姓名")
    if not opt.pv.slots.acquire(False):
        raise ValueError("请稍后再试")
    start = time.monotonic()
    obj = {}
    try:
        net = cat.Network(site, cfg)
        net.rule = cfg["rules"].get(site, {})
        net.cfg = {**cfg, "retry": 0, "timeout": min(cfg["timeout"], 12)}
        obj = (cat.actor if site in cat.ACTORS else cat.movie)(net, q)
        msg = "命中" if obj else "无精确匹配"
    except httpx.HTTPStatusError as exc:
        msg = "HTTP " + str(exc.response.status_code)
    except httpx.TimeoutException:
        msg = "连接超时"
    except (httpx.RequestError, OSError):
        msg = "网络连接失败"
    except ValueError as exc:
        msg = str(exc) if str(exc).startswith(("请先", "DNS 非公网地址", "StashDB 查询失败")) else "站点响应无法解析"
    except Exception:
        msg = "站点响应无法解析"
    finally:
        opt.pv.slots.release()
    elapsed = int((time.monotonic() - start) * 1000)
    record([dict(site=site, ok=bool(obj), ms=elapsed, status=msg)])
    return dict(
        status=msg,
        ms=elapsed,
        fields=list(obj),
        summary=str(obj.get("title") or obj.get("name") or "")[:160],
        date=obj.get("release") or obj.get("birthday") or "",
    )


class Handler(http.server.BaseHTTPRequestHandler):
    def address_string(self):
        return "nginx"

    def reply(self, obj, status=200, ctype=None):
        data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
        self.send_response(status)
        self.send_header(
            "Content-Type",
            ctype or (("text/html" if isinstance(obj, bytes) else "application/json") + "; charset=utf-8"),
        )
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        parts = urlsplit(self.path)
        if parts.path == "/":
            self.reply((BASE / "index.html").read_bytes())
        elif self.path == "/options":
            try:
                self.reply(engine_options())
            except Exception:
                self.reply({"error": "配置加载失败，请检查当前的桌面 JSON 配置"}, 400)
        elif self.path == "/health":
            self.reply({"ok": True})
        elif parts.path == "/state":
            q = parse_qs(parts.query, keep_blank_values=True)
            try:
                offset = min(max(int(q.get("offset", ["0"])[0]), 0), 9999999)
            except ValueError:
                offset = 0
            if "subtasks" in q:
                try:
                    batch = int(q["subtasks"][0])
                    if not 0 <= batch < 2**63:
                        raise ValueError
                except ValueError:
                    return self.reply({"error": "无效字幕任务"}, 400)
                with database() as db:
                    return self.reply(subtitles.listing(db, batch, offset))
            self.reply(
                state(
                    offset,
                    "duplicates" in q,
                    q.get("status", [""])[0],
                    q.get("task", [""])[0],
                    q.get("q", [""])[0],
                    "no_subtitle" in q,
                    "no_result" in q,
                    "manual" in q,
                )
            )
        elif parts.path == "/ids":
            q = parse_qs(parts.query, keep_blank_values=True)
            self.reply(
                {
                    "ids": ids(
                        q.get("status", [""])[0],
                        q.get("task", [""])[0],
                        q.get("q", [""])[0],
                        "no_subtitle" in q,
                        "no_result" in q,
                        "manual" in q,
                    )
                }
            )
        elif parts.path == "/image":
            q = parse_qs(parts.query, keep_blank_values=True)
            try:
                body, ctype = image(q.get("path", [""])[0])
                self.reply(body, ctype=ctype)
            except ValueError:
                self.reply({"error": "图片不存在"}, 404)
        elif parts.path == "/browse":
            q = parse_qs(parts.query, keep_blank_values=True)
            try:
                self.reply(browse(q.get("path", [""])[0], "subtitle" in q))
            except (ValueError, OSError, RuntimeError):
                self.reply({"error": "目录不存在或不可访问"}, 400)
        elif parts.path == "/detail":
            q = parse_qs(parts.query, keep_blank_values=True)
            try:
                item = detail(q.get("id", [""])[0])
            except ValueError:
                item = None
            self.reply(item or {"error": "记录不存在"}, 200 if item else 404)
        elif parts.path == "/task_detail":
            q = parse_qs(parts.query, keep_blank_values=True)
            try:
                item = task_detail(q.get("id", [""])[0], q.get("offset", ["0"])[0])
            except (ValueError, TypeError):
                item = None
            self.reply(item or {"error": "任务不存在"}, 200 if item else 404)
        else:
            self.reply({}, 404)

    def do_POST(self):
        if self.path == "/trigger":
            with database() as db:
                opts = overrides(db)
            if not opts.get("trigger_enabled") or not hmac.compare_digest(
                self.headers.get("X-Webhook-Token", "").encode(), opts["webhook_token"].encode()
            ):
                return self.reply({}, 403)
            wake.set()
            return self.reply({"ok": True}, 202)
        if self.path != "/action" or self.headers.get("X-MDCX") != "1":
            return self.reply({}, 403)
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size < 1048576:
                raise ValueError("请求长度错误")
            data = json.loads(self.rfile.read(size))
            if data["action"] in ("probe", "lookup"):
                with database() as db:
                    opts = overrides(db)
                    cfg = opt.merge(json.loads(profile().read_text()), opts)
                    cfg.update({k: opts.get(k, opt.CUSTOM[k]) for k in ("tmdb_key", "stashdb_key", "rules")})
            if data["action"] == "lookup":
                return self.reply(preview(data, cfg))
            if data["action"] == "probe":
                site = data["site"]

                try:
                    result = opt.pv.probe(site, cfg)
                except Exception:
                    return self.reply({"error": "地址或代理无效，或同时测试过多，请检查配置后重试"}, 400)
                save_probe(site, result)
                return self.reply(result)
            self.reply(change(data) or {"ok": True})
        except Exception as e:
            self.reply({"error": str(e)[:250]}, 400)


if __name__ == "__main__":
    initialize()
    threading.Thread(target=scheduled_probes, daemon=True).start()
    for fn in (scan, process_one, lambda: subtitles.process(sys.modules[__name__])):
        threading.Thread(target=loop, args=(fn,), daemon=True).start()
    port = int(os.environ.get("MONITOR_PORT", "0"))
    host = os.environ.get("MONITOR_HOST", "127.0.0.1")
    if port:
        with socketserver.ThreadingTCPServer((host, port), Handler) as server:
            server.daemon_threads = True
            server.serve_forever()
    else:
        SOCK.unlink(missing_ok=True)
        with socketserver.ThreadingUnixStreamServer(str(SOCK), Handler) as server:
            SOCK.chmod(0o660)
            server.serve_forever()
