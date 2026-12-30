"""Ordered subtitle lookups. Credentials are scoped to the corresponding API."""

import json
import re
import time
from urllib.parse import urlsplit

import httpx

SOURCES = {
    "subtitlecat": "Subtitle Cat",
    "xunlei": "迅雷字幕",
    "assrt": "ASSRT（射手网伪）",
    "opensubtitles": "OpenSubtitles",
}
DEFAULT_SOURCES = ["subtitlecat", "xunlei"]
KEYS = {"assrt": "assrt_token", "opensubtitles": "opensubtitles_key"}
LANGS = {
    "zh-CN": ("zh-cn", "zh", "zh-hans", "zh-hans-cn", "chs", "sc", "简体", "简中", "简", "简体中文", "langchs"),
    "zh-TW": ("zh-tw", "ze", "zt", "zh-hant", "cht", "tc", "繁体", "繁中", "繁", "繁體", "繁体中文", "langcht"),
    "en": ("en", "eng", "英语", "英文", "英", "langeng"),
    "ja": ("ja", "jpn", "日语", "日文", "日", "langjap"),
    "ko": ("ko", "kor", "韩语", "韩文", "韩", "langkor"),
}
HOSTS = {
    "xunlei": r"subtitle\.v\.(?:geilijiasu|xunlei)\.com",
    "assrt": r"(?:file\d*|api|dl)\.assrt\.net",
    "opensubtitles": r"(?:[a-z0-9-]+\.)*opensubtitles\.(?:com|org)",
}
ASSRT = "https://api.assrt.net/v1/sub/"
OPEN = "https://api.opensubtitles.com/api/v1/"
THUNDER = "https://api-shoulei-ssl.xunlei.com/oracle/subtitle"
_next_assrt = 0.0


def read(client, url, method="GET", **kwargs):
    with client.stream(method, url, follow_redirects=False, **kwargs) as res:
        res.raise_for_status()
        buf = bytearray()
        for chunk in res.iter_bytes(65536):
            buf.extend(chunk)
            if len(buf) > 4 * 1024 * 1024:
                raise ValueError("响应过大")
        return bytes(buf)


def language(tags):
    if isinstance(tags, str):
        tags = [tags]
    values = {str(tag).lower() for tag in tags}
    return [lang for lang, names in LANGS.items() if values.intersection(names)]


def valid_srt(text):
    return (
        "\x00" not in text
        and not re.search(r"<(?:html|script|!doctype)\b", text, re.I)
        and re.search(
            r"(?m)^[ \t]*\d{1,3}:\d{2}:\d{2}[,.]\d{3}\s*-->\s*\d{1,3}:\d{2}:\d{2}[,.]\d{3}[ \t]*\n[ \t]*\S", text
        )
    )


def decode(data):
    encodings = ["utf-16"] if data.startswith((b"\xff\xfe", b"\xfe\xff")) else ["utf-8-sig", "gb18030"]
    for enc in encodings:
        try:
            text = data.decode(enc).replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeError:
            continue
        if valid_srt(text):
            return text
    return None


def fetch(client, source, url):
    for _ in range(3):
        parsed = urlsplit(url)
        if parsed.scheme not in ("https", "http") or not re.fullmatch(HOSTS[source], parsed.netloc.lower()):
            return None
        try:
            return decode(read(client, parsed._replace(scheme="https").geturl()))
        except httpx.HTTPStatusError as exc:
            if not exc.response.is_redirect:
                raise
            url = str(exc.request.url.join(exc.response.headers["location"]))
    return None


def pick(client, source, langs, files):
    for lang in langs:
        for tags, url in files:
            if lang in tags:
                try:
                    text = fetch(client, source, url)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code == 404:
                        continue
                    raise
                if text:
                    return lang, text
    return None


def xunlei(client, key, langs, codes):
    for name in (key, key.replace("-", "")):
        obj = json.loads(read(client, THUNDER, params={"name": name}))
        if obj.get("code") != 0:
            raise ValueError("API error")
        files = [
            (language(item.get("languages", [])), item["url"])
            for item in obj.get("data") or []
            if item.get("ext", "").lower() == "srt" and key in codes(item.get("name", "")) and item.get("url")
        ]
        if files:
            hit = pick(client, "xunlei", langs, files[:8])
            if hit:
                return hit
    return None


class ApiFailure(Exception):
    pass


def assrt(client, key, langs, codes, token):
    def api(action, **params):
        global _next_assrt
        time.sleep(max(0, _next_assrt - time.monotonic()))
        _next_assrt = time.monotonic() + 3.1
        obj = json.loads(read(client, ASSRT + action, "POST", data={"token": token, **params}))
        if obj.get("status") == 20900:
            return []
        if obj.get("status") != 0:
            raise ApiFailure
        return obj["sub"].get("subs") or []

    files = []
    matches = [
        m
        for m in api("search", q=key)
        if key in codes(" ".join(str(m.get(k, "")) for k in ("title", "filename", "native_name")))
    ]
    for result in matches[:3]:
        for detail in api("detail", id=result["id"]):
            langlist = detail.get("lang", {}).get("langlist", {})
            fallback = language([k for k, v in langlist.items() if v])
            for item in detail.get("filelist") or [{"f": detail.get("filename", ""), "url": detail.get("url")}]:
                name = item["f"]
                if not name.lower().endswith(".srt") or not item.get("url") or (codes(name) and key not in codes(name)):
                    continue
                tags = language(re.split(r"[. _\[\]()]+", name))
                files.append((tags or (fallback if len(fallback) == 1 else []), item["url"]))
        if any(langs[0] in tags for tags, _ in files):
            break
    return pick(client, "assrt", langs, files)


def opensubtitles(client, key, langs, codes, opts):
    headers = {"Api-Key": opts["opensubtitles_key"], "User-Agent": "MDCxMonitor v1.0", "Accept": "application/json"}

    def api(path, **kw):
        return json.loads(read(client, OPEN + path, "POST" if "json" in kw else "GET", headers=headers, **kw))

    files = []
    for item in api("subtitles", params={"query": key})["data"]:
        attr = item["attributes"]
        tags = language(attr.get("language", ""))
        for f in attr.get("files", []):
            ids = codes(f.get("file_name", "")) or codes(attr.get("release", ""))
            if key in ids:
                files.append((tags, f["file_id"]))
    for lang in langs:
        for tags, file_id in files:
            if lang not in tags:
                continue
            if opts.get("opensubtitles_user") and opts.get("opensubtitles_password"):
                token = api(
                    "login", json={"username": opts["opensubtitles_user"], "password": opts["opensubtitles_password"]}
                )["token"]
                headers["Authorization"] = "Bearer " + token
            url = api("download", json={"file_id": file_id, "sub_format": "srt"})["link"]
            text = fetch(client, "opensubtitles", url)
            return (lang, text) if text else None
    return None


def lookup(client, key, opts, codes, cat):
    langs = opts["subtitle_languages"]
    attempts = []
    for source in opts["subtitle_sources"]:
        name = SOURCES[source]
        if source in KEYS and not opts.get(KEYS[source]):
            attempts.append(name + " 未配置")
            continue
        try:
            if source == "subtitlecat":
                hit = cat(client, key, langs)
            elif source == "xunlei":
                hit = xunlei(client, key, langs, codes)
            elif source == "assrt":
                hit = assrt(client, key, langs, codes, opts["assrt_token"])
            elif source == "opensubtitles":
                hit = opensubtitles(client, key, langs, codes, opts)
            if hit and hit[0] in langs and valid_srt(hit[1]):
                attempts.append(name + " 命中")
                return hit, source, " → ".join(attempts)
            reason = "未命中"
        except httpx.HTTPStatusError as exc:
            reason = f"HTTP {exc.response.status_code}"
        except httpx.HTTPError:
            reason = "网络错误"
        except ApiFailure:
            reason = "接口拒绝"
        except Exception:
            # Do not include request data, API tokens or signed URLs in the UI.
            reason = "响应异常"
        attempts.append(name + " " + reason)
    return None, None, " → ".join(attempts)
