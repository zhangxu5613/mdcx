"""One background subtitle worker. No caller-supplied URL or destination."""

import os
import re
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

import httpx
from lxml import html

BASE = "https://www.subtitlecat.com/"
LANG = {"zh-CN": "简体中文", "zh-TW": "繁体中文", "en": "英语", "ja": "日语", "ko": "韩语"}
CODE = re.compile(
    r"(?<![A-Z0-9])(?:(FC2)[-_. ]?(?:PPV[-_. ]?)?(\d{5,9})|([A-Z]{2,10})[-_. ]?(\d{2,7}))(?![A-Z0-9])", re.I | re.ASCII
)
TIMING = re.compile(r"(?m)^\s*\d{1,3}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{1,3}:\d{2}:\d{2}[,.]\d{3}\s*$")


def codes(text):
    return {
        ("FC2-PPV-" + n if fc else prefix.upper() + "-" + digits)
        for fc, n, prefix, digits in CODE.findall(text)
        if prefix.upper()
        not in {"CD", "PART", "DISC", "DVD", "HEVC", "AVC", "H264", "S", "EP", "HD", "FHD", "UHD", "MP", "AAC"}
    }


def number(video, source):
    for nfo in (video.with_suffix(".nfo"), video.parent / "movie.nfo"):
        if nfo.is_file() and not nfo.is_symlink() and nfo.stat().st_size <= 2**20:
            try:
                xml = ET.parse(nfo).getroot()
                raw = xml.findtext("num") or xml.findtext("id")
                if raw:
                    ids = codes(raw)
                    if len(ids) == 1:
                        return ids.pop()
            except ET.ParseError:
                pass
    ids = codes(Path(source).stem)
    return ids.pop() if len(ids) == 1 else ""


def read(client, url):
    with client.stream("GET", url) as res:
        res.raise_for_status()
        buf = bytearray()
        for chunk in res.iter_bytes(65536):
            buf.extend(chunk)
            if len(buf) > 4 * 1024 * 1024:
                raise ValueError("响应过大")
        return bytes(buf)


def safe(url, ext):
    dest = urljoin(BASE, url)
    parts = urlsplit(dest)
    path = unquote(parts.path)
    if (
        parts.scheme == "https"
        and parts.netloc == "www.subtitlecat.com"
        and not parts.query
        and path.startswith("/subs/")
        and path.endswith(ext)
        and ".." not in path
        and "\\" not in path
    ):
        return dest


def search(client, key, langs):
    links = {}
    for query in dict.fromkeys((key, key.replace("-", ""))):
        page = html.fromstring(read(client, BASE + "index.php?search=" + query))
        for el in page.xpath("//a[@href]"):
            dest = safe(el.get("href"), ".html")
            if dest and key in codes(el.text_content()) and key in codes(unquote(urlsplit(dest).path.split("/")[-1])):
                links[dest] = True
        if links:
            break
    candidates = {k: [] for k in langs}
    for url in list(links)[:5]:
        try:
            doc = html.fromstring(read(client, url))
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                continue
            raise
        for el in doc.xpath("//a[starts-with(@id,'download_') and @href]"):
            lang = el.get("id")[9:]
            dest = safe(el.get("href"), ".srt")
            if dest and lang in candidates and key in codes(unquote(urlsplit(dest).path.split("/")[-1])):
                candidates[lang].append(dest)
        if candidates[langs[0]]:
            break
    for lang, urls in candidates.items():
        for url in dict.fromkeys(urls):
            try:
                text = read(client, url).decode("utf-8-sig").replace("\r\n", "\n")
            except UnicodeDecodeError:
                continue
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    continue
                raise
            if "\x00" not in text and not re.search(r"<(?:html|script|!doctype)\b", text, re.I) and TIMING.search(text):
                return lang, text
    return None


def initialize(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sub_batches(
            id INTEGER PRIMARY KEY, path TEXT, mode TEXT, created REAL);
        CREATE TABLE IF NOT EXISTS sub_files(
            id INTEGER PRIMARY KEY, batch INTEGER, path TEXT, signature TEXT,
            status TEXT DEFAULT 'queued', note TEXT DEFAULT '');
        CREATE INDEX IF NOT EXISTS sub_batch ON sub_files(batch,status);
        CREATE INDEX IF NOT EXISTS sub_queue ON sub_files(status,id);
        CREATE UNIQUE INDEX IF NOT EXISTS sub_active ON sub_files(path)
            WHERE status IN ('queued','running');
        UPDATE sub_files SET status='queued' WHERE status='running';
    """)
    db.execute("CREATE TABLE IF NOT EXISTS subtitles(job INTEGER PRIMARY KEY,status TEXT,note TEXT,updated REAL)")
    db.execute("UPDATE subtitles SET status='queued',note='等待下载' WHERE status='running'")


def queue(db, job):
    db.execute(
        """INSERT INTO subtitles VALUES(?,'queued','等待下载',?)
        ON CONFLICT(job) DO UPDATE SET status='queued',note='等待下载',updated=excluded.updated
        WHERE status NOT IN ('queued','running')""",
        (job, time.time()),
    )


def allowed(path, root, mounts):
    return (
        path.is_relative_to(root)
        and not any(p.startswith(".") for p in path.relative_to(root).parts)
        and not any(path.is_relative_to(m) for m in mounts)
        and path.resolve() == path
    )


def create(service, data):
    root = service.MEDIA
    path = Path(data.get("path", ""))
    mode = data.get("mode", "missing")
    mounts = service.submounts()
    if not allowed(path, root, mounts) or mode not in ("missing", "all"):
        raise ValueError("请选择 /media 内的真实视频或目录和有效下载方式")
    with service.database() as db:
        cfg = service.config(db)
        extensions = service.media_extensions(service.overrides(db))

    def candidates():
        if path.is_file():
            yield path
            return
        if not path.is_dir():
            raise ValueError("目录或文件已不存在")

        def failed(exc):
            raise exc

        # Do not scan the output trees twice. Users can explicitly select either tree.
        skip = service.exclusions(cfg) | mounts
        for folder, dirs, files in os.walk(path, onerror=failed):
            parent = Path(folder)
            dirs[:] = sorted(
                d
                for d in dirs
                if not d.startswith(".")
                and not d.endswith((".part", ".tmp", ".downloading"))
                and parent / d not in skip
                and not (parent / d).is_symlink()
            )
            for name in sorted(files):
                if not name.startswith("."):
                    yield parent / name

    rows = []
    for f in candidates():
        if f.suffix.lower() in extensions and allowed(f, root, mounts) and f.is_file() and f.stat().st_size:
            rows.append((str(f), service.signature(f)))
    if not rows:
        raise ValueError("没有找到可处理的视频文件")
    with service.database() as db:
        batch = db.execute(
            "INSERT INTO sub_batches(path,mode,created) VALUES(?,?,?)", (str(path), mode, time.time())
        ).lastrowid
        count = db.executemany(
            "INSERT OR IGNORE INTO sub_files(batch,path,signature) VALUES(?,?,?)", ((batch, f, sig) for f, sig in rows)
        ).rowcount
        if not count:
            raise ValueError("所选视频已在字幕队列中")
        service.log(db, f"手动字幕 #{batch} · {path} · 加入 {count} 个视频")
        return {"task": batch, "count": count, "busy": len(rows) - count}


def listing(db, batch, offset):
    if batch:
        where = " WHERE b.id=?"
        args = (batch,)
    else:
        where = ""
        args = ()
    batches = [
        dict(r)
        for r in db.execute(
            """SELECT b.*,count(*) total,
        sum(f.status='success') done,sum(f.status='skipped') skipped,
        sum(f.status='failed') failed,sum(f.status='running') running
        FROM sub_batches b JOIN sub_files f ON f.batch=b.id"""
            + where
            + " GROUP BY b.id ORDER BY b.id DESC LIMIT 50 OFFSET ?",
            (*args, 0 if batch else offset),
        )
    ]
    files = (
        [
            dict(r)
            for r in db.execute(
                "SELECT path,status,note FROM sub_files WHERE batch=? ORDER BY id LIMIT 50 OFFSET ?", (batch, offset)
            )
        ]
        if batch
        else []
    )
    total = (
        (batches[0]["total"] if batches else 0)
        if batch
        else db.execute("SELECT count(*) FROM sub_batches").fetchone()[0]
    )
    return {"batches": batches, "files": files, "total": total, "batch": batch}


def embedded(video):
    try:
        data = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts,flv,asf,rm,ogg",
                "-select_streams",
                "s",
                "-show_entries",
                "stream=index",
                "-of",
                "csv=p=0",
                str(video),
            ],
            timeout=12,
            stderr=subprocess.DEVNULL,
        )
        return bool(data.strip())
    except (OSError, subprocess.SubprocessError):
        return False


def download(service, job, cfg, opts, manual=False):
    video = Path(job["result"])

    def check():
        if (
            not video.is_relative_to(service.MEDIA if manual else Path(cfg["success"]))
            or video.resolve() != video
            or not video.is_file()
            or service.signature(video) != job["signature"]
            or any(video.is_relative_to(m) for m in service.submounts())
        ):
            raise ValueError("视频已变动")

    def exists():
        return any(
            p.name.casefold().startswith(video.stem.casefold() + ".")
            and p.suffix.lower() in service.features.SUBS
            and p.is_file()
            for p in video.parent.iterdir()
        )

    check()
    if opts["subtitle_skip"] and exists():
        return "已有外挂字幕"
    if manual and opts["subtitle_skip"] and embedded(video):
        return "已有内嵌字幕轨"
    key = number(video, job["source"])
    if not key:
        return "无法识别唯一番号"
    with httpx.Client(
        proxy=opts.get("proxy") if opts.get("use_proxy") else None, trust_env=False, timeout=12, follow_redirects=False
    ) as client:
        hit = search(client, key, opts["subtitle_languages"])
    if not hit:
        return "未找到匹配字幕 · " + key
    lang, text = hit
    dest = video.with_name(video.stem + "." + lang + ".srt")
    with service.lock, service.database() as db:
        if not manual and service.key(service.config(db)) != job["config"]:
            raise ValueError("目录配置已改变")
        check()
        if opts["subtitle_skip"] and exists():
            return "已有外挂字幕"
        with tempfile.NamedTemporaryFile(dir=video.parent, prefix=".mdcx-sub-", mode="w", encoding="utf-8") as tmp:
            tmp.write(text)
            tmp.flush()
            os.fchmod(tmp.fileno(), 0o644)
            check()
            try:
                os.link(tmp.name, dest, follow_symlinks=False)
            except FileExistsError:
                if not manual or opts["subtitle_skip"] or dest.is_symlink() or not dest.is_file():
                    return "目标字幕已存在，未覆盖"
                if dest.stat().st_size == tmp.tell() and dest.read_bytes() == text.encode():
                    return "已有相同字幕"
                dest = video.with_name(video.stem + ".subtitlecat." + lang + ".srt")
                try:
                    os.link(tmp.name, dest, follow_symlinks=False)
                except FileExistsError:
                    return "目标字幕已存在，未覆盖"
    return "已下载 " + LANG[lang] + " · " + dest.name


def process(service):
    with service.database() as db:
        job = db.execute("""SELECT j.* FROM subtitles s JOIN jobs j ON s.job=j.id
            WHERE s.status='queued' AND j.status='success' ORDER BY s.updated LIMIT 1""").fetchone()
        manual = job is None
        if manual:
            job = db.execute("""SELECT f.id,f.path AS source,f.path AS result,f.signature,b.mode,b.id batch
                                FROM sub_files f JOIN sub_batches b ON b.id=f.batch
                                WHERE f.status='queued' ORDER BY f.id LIMIT 1""").fetchone()
            if not job:
                return False
        cfg = service.config(db)
        opts = {**service.opt.CUSTOM, **service.json.loads(service.profile().read_text()), **service.overrides(db)}
        if manual:
            opts["subtitle_skip"] = job["mode"] == "missing"
            db.execute("UPDATE sub_files SET status='running' WHERE id=?", (job["id"],))
        else:
            db.execute("UPDATE subtitles SET status='running',note='正在下载' WHERE job=?", (job["id"],))
    try:
        if not manual and job["config"] != service.key(cfg):
            raise ValueError("目录配置已改变")
        msg = download(service, job, cfg, opts, manual)
    except httpx.HTTPStatusError as exc:
        msg = f"站点返回 HTTP {exc.response.status_code}"
    except httpx.HTTPError:
        msg = "网络连接失败，请检查代理"
    except (OSError, ValueError, RuntimeError) as exc:
        msg = (
            "下载失败 · " + str(exc)[:120]
            if isinstance(exc, ValueError) and str(exc) in ("响应过大", "目录配置已改变", "视频已变动")
            else "下载失败，请检查站点或写入权限"
        )
    except Exception:
        msg = "字幕解析失败"
    with service.database() as db:
        if manual:
            status = (
                "success"
                if msg.startswith("已下载")
                else "skipped"
                if msg.startswith(("已有", "目标字幕已存在"))
                else "failed"
            )
            db.execute("UPDATE sub_files SET status=?,note=? WHERE id=?", (status, msg, job["id"]))
            service.log(db, f"手动字幕 #{job['batch']} · {job['source']} · {msg}")
            return status == "skipped" and msg.startswith("已有")
        db.execute("UPDATE subtitles SET status='done',note=?,updated=? WHERE job=?", (msg, time.time(), job["id"]))
        service.log(db, f"字幕 #{job['id']} · Subtitle Cat · " + msg)
    return False
