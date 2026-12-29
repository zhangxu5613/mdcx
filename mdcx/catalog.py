"""Additional MDCx providers. No second engine or running companion service."""

import asyncio
import contextvars
import json
import re
import time
import unicodedata
from urllib.parse import urlsplit, urljoin, quote
from datetime import datetime
from collections import defaultdict
import threading
import httpx
from lxml import html

MOVIES = dict(
    avbase="www.avbase.net",
    avmoo="avmoo.website",
    avsox="avsox.shop",
    carib="www.caribbeancom.com",
    hbox_jp="hbox.jp",
    miss_av="missav123.com",
    stashdb="stashdb.org",
    xiao_huang_shu="xchina.co",
)
ACTORS = dict(
    gfriends="raw.githubusercontent.com",
    graphis="graphis.ne.jp",
    tmdb="api.themoviedb.org",
    wikidata="www.wikidata.org",
    actor_tpdb="api.theporndb.net",
)
CURRENT = contextvars.ContextVar("site", default=None)
POLICIES = {}
STATS = []
GUARD = threading.Lock()
LIMITS = {}
LAST = defaultdict(float)


def policy(site):
    return POLICIES.get(site, {})


def limit(site, cap):
    with GUARD:
        return LIMITS.setdefault((site, cap), threading.BoundedSemaphore(cap))


def cooldown(site, seconds):
    if not seconds:
        return
    with GUARD:
        now = time.monotonic()
        wait = max(0, LAST[site] + seconds - now)
        LAST[site] = now + wait
    time.sleep(wait)


def client_kwargs(p, site):
    conf = p.get("rules", {}).get(site, policy(site))
    proxy = conf.get("proxy") or (p.get("proxy") if p.get("use_proxy") and not conf.get("direct") else None)
    return dict(proxy=proxy or None, timeout=p.get("timeout", 10), trust_env=False)


class Network:
    def __init__(self, site, cfg):
        self.site = site
        self.cfg = cfg
        custom = (cfg.get("site_configs", {}).get(site, {}) or {}).get("custom_url")
        self.base = (custom or "https://" + (MOVIES | ACTORS)[site]).rstrip("/")
        self.rule = policy(site)
        self.checked_host = False

    def __call__(self, path, **kw):
        url = urljoin(self.base + "/", path)
        if urlsplit(url)[:2] != urlsplit(self.base)[:2]:
            raise ValueError("详情链接跨站")
        if not self.checked_host and not client_kwargs(self.cfg, self.site)["proxy"]:
            import ipaddress, socket

            for entry in socket.getaddrinfo(urlsplit(url).hostname, None, type=socket.SOCK_STREAM):
                ip = ipaddress.ip_address(entry[4][0])
                if not ip.is_global or ip.is_multicast:
                    raise ValueError("DNS 非公网地址")
            self.checked_host = True
        headers = {
            "User-Agent": self.rule.get("ua") or "MDCx/1.0 (https://github.com/zhangxu5613/mdcx)",
            **kw.pop("headers", {}),
        }
        if self.rule.get("cookie"):
            headers["Cookie"] = self.rule["cookie"]
        retry = self.rule.get("retry", -1)
        if retry < 0:
            retry = self.cfg.get("retry", 0)
        with (
            limit(self.site, self.rule.get("parallel", 3)),
            httpx.Client(**client_kwargs(self.cfg, self.site)) as client,
        ):
            for i in range(retry + 1):
                cooldown(self.site, self.rule.get("delay", 0))
                try:
                    r = client.request("POST" if "json" in kw else "GET", url, headers=headers, **kw)
                    for _ in range(3):
                        if not r.is_redirect:
                            break
                        target = urljoin(str(r.url), r.headers["location"])
                        if urlsplit(target)[:2] != urlsplit(self.base)[:2]:
                            raise ValueError("站点已变更域名")
                        r = client.get(target, headers=headers)
                    r.raise_for_status()
                    if len(r.content) > (40000000 if self.site == "gfriends" else 10000000):
                        raise ValueError("响应过大")
                    return r
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    if i == retry or (isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code < 500):
                        raise
                    time.sleep(min(2**i, 4))


def norm(v):
    return re.sub(r"[^\w]|_", "", unicodedata.normalize("NFKC", str(v)).casefold())


def match(code, text):
    pattern = r"[-_. ]?".join(map(re.escape, re.findall(r"[a-zA-Z]+|\d+|[^\x00-\x7f]+", code)))
    return bool(pattern and re.search(r"(?<![A-Za-z0-9])" + pattern + r"(?![A-Za-z0-9])", str(text), re.I))


def clean(v):
    return " ".join(re.sub(r"<[^>]+>", " ", str(v or "")).split())


def pick(d, *keys):
    return next((d[k] for k in keys if d.get(k)), "")


def names(items, *keys):
    return list(dict.fromkeys(v for x in items or [] if (v := clean(pick(x, *keys) if isinstance(x, dict) else x))))


def one(doc, x):
    result = doc.xpath(x)
    return clean(result[0]) if result else ""


def text(doc, x):
    return list(dict.fromkeys(t for e in doc.xpath(x) if (t := clean(e.text_content()))))


def absolute(base, url):
    if isinstance(url, list):
        url = next(iter(url), "")
    if isinstance(url, dict):
        url = url.get("url", "")
    if not url:
        return ""
    full = urljoin(base, str(url))
    return full if urlsplit(full).scheme in ("https", "http") else ""


def html_movie(net, code):
    site = net.site
    q = quote(code, safe="")
    xid = re.fullmatch(r"(?:XCHINA|XHS)[-_]([A-Za-z0-9]{5,40})", code, re.I)
    if site == "xiao_huang_shu" and xid:
        path = "/video/id-" + xid[1] + ".html"
    elif site == "carib":
        if not re.fullmatch(r"\d{6}-\d{3,4}", code):
            return {}
        path = f"/moviepages/{q}/index.html"
    elif site == "avbase":
        path = "/works/" + q.upper()
    elif site == "miss_av":
        path = "/ja/" + q.lower()
    else:
        paths = {
            "xiao_huang_shu": ["/search-" + q + ".html", "/search?keyword=" + q],
            "avmoo": ["/cn/search/" + q, "/ja/search/" + q],
        }
        path = ""
        for search in paths[site]:
            try:
                doc = html.fromstring(net(search).content.decode("utf8", "replace"))
            except httpx.HTTPStatusError as e:
                if e.response.status_code == 404:
                    continue
                raise
            for a in doc.xpath("//a[@href]"):
                href = a.get("href")
                if not re.search(r"/(?:movie/|video/|video-|photo/|photo-|album/)", href):
                    continue
                if any(
                    match(code, x)
                    for x in [href, a.text_content(), a.get("title", ""), *a.xpath(".//img/@alt|.//date/text()")]
                ):
                    path = urljoin(net.base + search, href)
                    break
            if path:
                break
        if not path:
            return {}
    res = net(path)
    url = str(res.url)
    doc = html.fromstring(
        res.content.decode(
            "euc-jp" if site == "carib" and b"euc-jp" in res.content[:1500].lower() else "utf8", "replace"
        )
    )
    if site == "carib":
        if path not in url or not doc.xpath('//h1[@itemprop="name"]'):
            return {}
        duration = one(doc, '//*[@itemprop="duration"]/@content')
        m = re.search(r"(\d+)H(\d+)M", duration)
        return dict(
            title=one(doc, '//h1[@itemprop="name"]/text()'),
            outline=one(doc, '//p[@itemprop="description"]/text()'),
            actors=text(doc, '//*[contains(@class,"movie-info")]//a[@itemprop="actor"]'),
            studio="Caribbeancom",
            series=one(doc, '//a[starts-with(@href,"/series/")]/text()'),
            tags=text(
                doc, '//*[contains(@class,"movie-info")]//a[contains(@href,"/listpages/") and @class="spec-item"]'
            ),
            mosaic="无码",
            release=datetime.strptime(code[:6], "%m%d%y").strftime("%Y-%m-%d"),
            runtime=str(int(m[1]) * 60 + int(m[2])) if m else "",
            thumb=urljoin(url, "images/l_l.jpg"),
            extrafanart=[urljoin(url, x) for x in doc.xpath('//a[contains(@href,"/images/l/")]/@href')],
            website=url,
        )
    meta = {}
    for raw in doc.xpath('//script[@type="application/ld+json"]/text()'):
        try:
            obj = json.loads(raw)
        except ValueError:
            continue
        for part in obj if isinstance(obj, list) else [obj]:
            if isinstance(part, dict) and part.get("@type") in ("VideoObject", "Movie", "Product"):
                meta = part
    title = (
        meta.get("name")
        or next(iter(text(doc, '//h1|//div[contains(@class,"container")]/h3|//div[@class="title"]/h2')), "")
        or one(doc, '//meta[@property="og:title"]/@content')
    )
    if not title or re.search("captcha|just a moment|not found|404 error|access denied", title, re.I):
        return {}
    if not (site == "xiao_huang_shu" and xid and urlsplit(url).path == path) and not any(
        match(code, x)
        for x in [title, meta.get("sku", ""), *doc.xpath("//span/text()|//p/text()|//dd/text()|//strong/text()")]
    ):
        return {}
    actor = meta.get("actor") or []
    if not isinstance(actor, list):
        actor = [actor]
    actors = names(actor, "name") or text(
        doc,
        '//*[@id="avatar-waterfall"]/a/span|//a[contains(@href,"/actress/") or contains(@href,"/actresses/") or contains(@href,"/star/") or contains(@href,"/person/") or contains(@href,"/model/")]',
    )
    cover = one(
        doc, '//a[contains(@class,"bigImage")]/@href|//meta[@property="og:image"]/@content|//video/@poster'
    ) or pick(meta, "image", "thumbnailUrl")
    release = pick(meta, "datePublished", "uploadDate", "releaseDate") or one(doc, "//time/@datetime")
    if not release:
        found = re.search(r"20\d\d[-/]\d\d[-/]\d\d", clean(doc.text_content()))
        if found:
            release = found[0]
    return dict(
        title=title,
        actors=actors,
        outline=meta.get("description") or one(doc, '//meta[@name="description"]/@content'),
        thumb=absolute(url, cover),
        website=url,
        release=str(release)[:10].replace("/", "-"),
        studio=one(
            doc, '//a[contains(@href,"/studio/") or contains(@href,"/makers/") or contains(@href,"/maker/")]/text()'
        ),
        tags=text(doc, '//a[contains(@href,"/genre") or contains(@href,"/tag")]'),
    )


def javu(net, code):
    def api(name, args):
        return net("/javu/data/api/" + name, json=args, headers={"Referer": net.base + "/cn/"}).json()["data"]

    rows = api("search", [{"search": code, "lang": "cn"}, 60, 1])
    row = next((r for r in rows if r["movieFanHao"].casefold() == code.casefold()), None)
    if not row:
        row = next((r for r in rows if norm(r["movieFanHao"]) == norm(code)), None)
    if not row:
        return {}
    obj = api("getMovie", [row["movieId"], "cn"])
    if norm(obj["movieFanHao"]) != norm(code):
        return {}
    return dict(
        title=pick(obj, "title_cn", "title", "title_ja"),
        originaltitle=obj.get("title_ja"),
        outline=pick(obj, "description_cn", "description_ja"),
        actors=names(obj.get("star"), "starName", "starName_ja"),
        tags=names(obj.get("genre"), "genreName", "genreName_cn"),
        studio=pick(obj.get("studio") or {}, "studioName", "studioName_ja"),
        series=pick(obj.get("series") or {}, "seriesName", "seriesName_ja"),
        release=obj.get("releaseDate"),
        runtime=str(obj.get("length") or ""),
        thumb=obj.get("posterLarge"),
        poster=obj.get("posterSmall"),
        extrafanart=obj.get("sampleLarge") or [],
        website=net.base + "/cn/movies/" + str(row["movieId"]),
    )


def hbox(net, code):
    m = re.fullmatch(r"(?:hbox|hboxjp|cid)[-_]?(\d+)", code, re.I)
    if m:
        cid = m[1]
    else:
        data = net("/home_api/search_result/", params={"q": code, "page": 1}).json()
        items = [
            i for i in data["contents"] if match(code, i.get("title")) or norm(i.get("product_code")) == norm(code)
        ]
        if len(items) != 1:
            return {}
        cid = items[0]["content_id"]
    obj = net("/home_api/content/" + str(cid)).json()["content"]
    if str(obj.get("content_id")) != str(cid):
        return {}
    date = pick(obj, "release_date", "opening_date")
    if date.startswith("0000"):
        date = obj.get("opening_date", "")
    url = f"/home/category/{obj['category_code']}/{obj['subcategory_code']}/=/cid/{cid}"
    return dict(
        title=obj["title"],
        actors=names(obj.get("casts"), "cast_name", "name"),
        tags=names(obj.get("tags"), "tag_name", "name"),
        studio=obj.get("maker_name"),
        publisher=obj.get("label_name"),
        series=obj.get("series_name"),
        release=date[:10],
        outline=obj.get("description"),
        thumb=absolute(net.base, obj.get("img_src")),
        website=net.base + url,
    )


STASH_QUERY = """query Search($q:String!){searchScenes(term:$q,limit:15){scenes{id title code release_date details duration director studio{name} performers{performer{name}} tags{name} images{url}}}}"""


def stash(net, code):
    key = net.cfg.get("stashdb_key")
    if not key:
        raise ValueError("请先配置 StashDB API Key")
    exact = []
    if file_hash := net.cfg.get("oshash"):
        query = """query Match($f:[[FingerprintQueryInput!]!]!){findScenesBySceneFingerprints(fingerprints:$f){id title code release_date details duration director studio{name} performers{performer{name}} tags{name} images{url}}}"""
        body = net(
            "/graphql",
            headers={"ApiKey": key},
            json={"query": query, "variables": {"f": [[{"hash": file_hash, "algorithm": "OSHASH"}]]}},
        ).json()
        found = (body.get("data") or {}).get("findScenesBySceneFingerprints") or []
        if found and len(found[0]) == 1:
            exact = found[0]
    if not exact:
        body = net("/graphql", headers={"ApiKey": key}, json={"query": STASH_QUERY, "variables": {"q": code}}).json()
        if body.get("errors"):
            raise ValueError("StashDB 查询失败，请检查 API Key 和权限")
        rows = body["data"]["searchScenes"]["scenes"]
        exact = [
            x
            for x in rows
            if norm(x.get("code") or "") == norm(code) or match(code, x.get("title")) or x.get("id") == code
        ]
    if len(exact) != 1:
        return {}
    x = exact[0]
    return dict(
        title=x["title"],
        outline=x.get("details"),
        release=x.get("release_date"),
        studio=(x.get("studio") or {}).get("name"),
        runtime=str(x["duration"] // 60) if x.get("duration") else "",
        actors=names([p["performer"] for p in x["performers"]], "name"),
        tags=names(x.get("tags"), "name"),
        director=x.get("director"),
        thumb=absolute(net.base, x.get("images")),
        website=net.base + "/scenes/" + x["id"],
    )


def movie(net, code):
    if not norm(code) or len(code) > 110 or not re.fullmatch(r"[\w .-]+", code):
        raise ValueError("无效番号")
    result = {"avsox": javu, "stashdb": stash, "hbox_jp": hbox}.get(net.site, html_movie)(net, code.strip())
    if not result.get("title"):
        return {}
    result = {k: v if isinstance(v, list) else clean(v) for k, v in result.items() if v}
    result.update(number=code, source=net.site, image_download=True, year=result.get("release", "")[:4])
    result.setdefault("originaltitle", result["title"])
    result.setdefault("originalplot", result.get("outline", ""))
    result["all_actors"] = result.get("actors", [])
    return result


def crawler(site):
    async def run(number, **kwargs):
        from .config.manager import manager

        cfg = manager.config.model_dump(mode="json")
        cfg.update(KEYS)
        if site == "stashdb" and cfg.get("stash_hash") and kwargs.get("file_path"):
            from pathlib import Path
            import oshash

            path = Path(kwargs["file_path"])
            if path.is_file() and path.stat().st_size >= 131072:
                cfg["oshash"] = await asyncio.to_thread(oshash.oshash, str(path))
        net = Network(site, cfg)
        obj = await asyncio.to_thread(movie, net, number)
        return {site: {"jp": obj}}

    return run


KEYS = {}


def actor(net, name):
    if not 1 <= len(name) <= 100:
        raise ValueError("请填写姓名")
    if net.site == "graphis":
        doc = html.fromstring(net("/monthly/", params={"K": name}).content.decode("utf8", "replace"))
        for box in doc.xpath('//div[contains(@class,"gp-model-box")]'):
            if name in text(box, './/li[@class="name-jp"]/span'):
                url = absolute(net.base, one(box, ".//ul/li/a/img/@src"))
                if url:
                    return dict(name=name, photo=url)
        return {}
    if net.site == "gfriends":
        if not hasattr(net, "index"):
            data = net("/gfriends/gfriends/master/Filetree.json").json()["Content"]
            net.index = {}
            for group, files in data.items():
                for filename, resource in files.items():
                    if filename.lower().endswith((".jpg", ".png")):
                        net.index.setdefault(
                            filename[:-4],
                            net.base + "/gfriends/gfriends/master/Content/" + quote(group) + "/" + quote(resource),
                        )
        return dict(name=name, photo=net.index[name]) if name in net.index else {}
    if net.site == "wikidata":
        params = {
            "action": "wbsearchentities",
            "format": "json",
            "language": "zh" if re.search("[一-鿿]", name) else "en",
            "search": name,
            "limit": 8,
        }
        rows = net("/w/api.php", params=params).json()["search"]
        for item in rows:
            if norm(name) not in [norm(s) for s in [item.get("label"), *item.get("aliases", [])]]:
                continue
            if not re.fullmatch("Q[0-9]+", item["id"]):
                continue
            e = net("/wiki/Special:EntityData/" + item["id"] + ".json").json()["entities"][item["id"]]

            def claim(k):
                return [
                    x["mainsnak"]["datavalue"]["value"] for x in e["claims"].get(k, []) if "datavalue" in x["mainsnak"]
                ]

            if not any(v.get("id") == "Q5" for v in claim("P31")):
                continue
            born = next(iter(claim("P569")), {}).get("time", "").lstrip("+")[:10]
            info = next(
                (e["descriptions"][k]["value"] for k in ["zh", "zh-cn", "ja", "en"] if k in e["descriptions"]), ""
            )
            return dict(
                name=name,
                id=item["id"],
                bio=info,
                birthday=born,
                aliases=[v["value"] for v in e["labels"].values() if v["language"] in ("zh", "ja", "en")],
            )
        return {}
    if net.site == "tmdb":
        token = net.cfg.get("tmdb_key", "")
        if not token:
            raise ValueError("请先配置 TMDB 密钥")
        headers = {"Authorization": "Bearer " + token} if len(token) > 40 else {}
        params = {"language": "zh-CN"}
        if not headers:
            params["api_key"] = token
        rows = net(
            "/3/search/person", params={**params, "query": name, "include_adult": "true"}, headers=headers
        ).json()["results"]
        candidates = [i for i in rows if norm(name) in [norm(i.get("name")), norm(i.get("original_name"))]]
        if len(candidates) != 1:
            return {}
        x = net("/3/person/" + str(candidates[0]["id"]), params=params, headers=headers).json()
        return dict(
            name=x["name"],
            id=x["id"],
            bio=x.get("biography"),
            birthday=x.get("birthday"),
            aliases=x.get("also_known_as", []),
            photo="https://image.tmdb.org/t/p/w500" + x["profile_path"] if x.get("profile_path") else "",
        )
    token = net.cfg.get("theporndb_api_token")
    if not token:
        raise ValueError("请先在网络代理中配置 ThePornDB Token")
    rows = net(
        "/performers", params={"q": name}, headers={"Authorization": "Bearer " + token, "Accept": "application/json"}
    ).json()["data"]
    found = [x for x in rows if norm(name) in [norm(x.get("name")), *map(norm, names(x.get("aliases"), "name"))]]
    if len(found) != 1:
        return {}
    x = found[0]
    return dict(
        name=x["name"],
        id=x["id"],
        bio=x.get("bio"),
        birthday=(x.get("extras") or {}).get("birthday"),
        aliases=names(x.get("aliases"), "name"),
        photo=pick(x, "image", "thumbnail"),
    )


def outcome(site, start, ok, status=""):
    STATS.append(dict(site=site, ok=bool(ok), ms=int((time.monotonic() - start) * 1000), status=status[:64]))


def lookup(site, query, cfg, net=None):
    start = time.monotonic()
    try:
        net = net or Network(site, cfg)
        result = (actor if site in ACTORS else movie)(net, query)
        outcome(site, start, result, "命中" if result else "无精确匹配")
        return result
    except Exception as exc:
        outcome(site, start, False, type(exc).__name__)
        raise


def scoped_request(fn):
    """Apply saved limits to existing adapters that share the MDCx HTTP client."""
    from functools import wraps

    @wraps(fn)
    async def request(self, method, url, **kw):
        import copy

        ctx = CURRENT.get()
        if not ctx:
            return await fn(self, method, url, **kw)
        site, host = ctx
        conf = policy(site)
        if not conf:
            return await fn(self, method, url, **kw)
        scoped = copy.copy(self)
        if conf.get("direct"):
            scoped.proxy = None
        if conf.get("proxy"):
            scoped.proxy = conf["proxy"]
        if conf.get("retry", -1) >= 0:
            scoped.retry = conf["retry"] + 1
        headers = dict(kw.get("headers") or {})
        if conf.get("ua"):
            headers["User-Agent"] = conf["ua"]
        if conf.get("cookie") and urlsplit(url).hostname == host:
            headers["Cookie"] = conf["cookie"]
            kw["allow_redirects"] = False
        kw["headers"] = headers
        gate = limit(site, conf.get("parallel", 3))
        while not gate.acquire(False):
            await asyncio.sleep(0.05)
        try:
            await asyncio.to_thread(cooldown, site, conf.get("delay", 0))
            return await fn(scoped, method, url, **kw)
        finally:
            gate.release()

    return request
