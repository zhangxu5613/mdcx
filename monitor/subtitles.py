"""One background subtitle worker. No caller-supplied URL or destination."""

import os
import re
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
    db.execute("CREATE TABLE IF NOT EXISTS subtitles(job INTEGER PRIMARY KEY,status TEXT,note TEXT,updated REAL)")
    db.execute("UPDATE subtitles SET status='queued',note='等待下载' WHERE status='running'")


def queue(db, job):
    db.execute(
        """INSERT INTO subtitles VALUES(?,'queued','等待下载',?)
        ON CONFLICT(job) DO UPDATE SET status='queued',note='等待下载',updated=excluded.updated
        WHERE status NOT IN ('queued','running')""",
        (job, time.time()),
    )


def download(service, job, cfg, opts):
    video = Path(job["result"])

    def check():
        if (
            not video.is_relative_to(Path(cfg["success"]))
            or video.resolve() != video
            or not video.is_file()
            or service.signature(video) != job["signature"]
            or any(video.is_relative_to(m) for m in service.submounts())
        ):
            raise ValueError("成功输出已失效")

    def exists():
        return any(
            p.name.startswith(video.stem + ".") and p.suffix.lower() in service.features.SUBS
            for p in video.parent.iterdir()
        )

    check()
    if opts["subtitle_skip"] and exists():
        return "已有外挂字幕"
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
        if service.key(service.config(db)) != job["config"]:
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
                return "目标字幕已存在，未覆盖"
    return "已下载 " + LANG[lang] + " · " + dest.name


def process(service):
    with service.database() as db:
        job = db.execute("""SELECT j.* FROM subtitles s JOIN jobs j ON s.job=j.id
            WHERE s.status='queued' AND j.status='success' ORDER BY s.updated LIMIT 1""").fetchone()
        if not job:
            return False
        cfg = service.config(db)
        opts = {**service.opt.CUSTOM, **service.json.loads(service.profile().read_text()), **service.overrides(db)}
        db.execute("UPDATE subtitles SET status='running',note='正在下载' WHERE job=?", (job["id"],))
    try:
        if job["config"] != service.key(cfg):
            raise ValueError("目录配置已改变")
        msg = download(service, job, cfg, opts)
    except httpx.HTTPStatusError as exc:
        msg = f"站点返回 HTTP {exc.response.status_code}"
    except httpx.HTTPError:
        msg = "网络连接失败，请检查代理"
    except (OSError, ValueError, RuntimeError) as exc:
        msg = (
            "下载失败 · " + str(exc)[:120]
            if isinstance(exc, ValueError) and str(exc) in ("响应过大", "目录配置已改变", "成功输出已失效")
            else "下载失败，请检查站点或写入权限"
        )
    except Exception:
        msg = "字幕解析失败"
    with service.database() as db:
        db.execute("UPDATE subtitles SET status='done',note=?,updated=? WHERE job=?", (msg, time.time(), job["id"]))
        service.log(db, f"字幕 #{job['id']} · Subtitle Cat · " + msg)
    return False
