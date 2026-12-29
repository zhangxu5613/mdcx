"""MDCx's registered metadata adapters. Probe the configured origin, never a caller-supplied URL."""

import re
import threading
import time
from urllib.parse import urlsplit

SITES = dict(
    line.split()
    for line in """airav_cc airav.io
cableav cableav.tv
cnmdb cnmdb.net
dahlia dahlia-av.jp
dmm www.dmm.co.jp
fantastica http://fantastica-vr.com
fc2 adult.contents.fc2.com
fc2hub javten.com
fc2ppvdb fc2ppvdb.com
freejavbt freejavbt.com
getchu http://www.getchu.com
getchu_dmm http://www.getchu.com
giga www.giga-web.jp
hdouban ormtgu.com
hscangku http://hsck.net
iqqtv iqqtv.net
jable jable.tv
jav321 www.jav321.com
javbus www.javbus.com
javday javday.app
javdb javdb.com
javfree javfree.me
javlibrary www.javlibrary.com
kin8 www.kin8tengoku.com
lulubar lulubar.co
madou madou.com
madouqu madouqu.com
mdtv www.mdpjzip.xyz
mgstage www.mgstage.com
7mmtv www.7mmtv.sx
mywife mywife.cc
official -
theporndb api.theporndb.net
xcity xcity.jp""".splitlines()
)
from mdcx import catalog

SITES.update(catalog.MOVIES)
NAMES = {s: s.upper() for s in SITES}
NAMES.update(
    avbase="Avbase",
    avmoo="Avmoo",
    avsox="Avsox",
    carib="Carib",
    hbox_jp="Hbox_jp",
    miss_av="Miss_av",
    stashdb="StashDB",
    xiao_huang_shu="Xiao_huang_shu",
    official="片商官网",
    javdb="JavDB",
    javbus="JavBus",
    theporndb="ThePornDB",
    javlibrary="JavLibrary",
    airav_cc="Airav",
    javfree="JavFree",
    mgstage="MGStage",
    fc2hub="FC2Hub",
)
CUSTOM_URL = set(
    "airav_cc cableav fc2hub hdouban hscangku iqqtv jable javbus javday javdb javfree javlibrary madou madouqu mdtv 7mmtv".split()
)
CUSTOM_URL.update(set(catalog.MOVIES) - {"stashdb"})
CATEGORIES = dict(youma="有码", wuma="无码", suren="素人", fc2="FC2", oumei="欧美", guochan="国产")
FIELDS = dict(
    zip(
        "title originaltitle outline originalplot actors all_actors tags directors series studio publisher thumb poster extrafanart trailer release runtime score wanted".split(),
        "标题 原标题 简介 原始简介 演员 全部演员 标签 导演 系列 片商 发行商 缩略图 海报 剧照 预告片 发行日期 时长 评分 想看人数".split(),
        strict=True,
    )
)
slots = threading.BoundedSemaphore(4)


ACTOR_ORIGINS = {"gfriends": "https://github.com", "graphis": "https://graphis.ne.jp"}


ACTOR_ORIGINS.update({k: "https://" + v for k, v in catalog.ACTORS.items()})
ACTOR_NAMES = dict(gfriends="Gfriends", graphis="Graphis", tmdb="TMDB", wikidata="Wikidata", actor_tpdb="ThePornDB")
RULES = dict(proxy="", ua="", cookie="", direct=False, parallel=3, delay=0, retry=-1, blocked=[])


def address(site, profile):
    if site in ACTOR_ORIGINS:
        return ACTOR_ORIGINS[site]
    if site == "official":
        return ""
    base = SITES[site]
    default = base if "://" in base else "https://" + base
    custom = profile.get("site_configs", {}).get(site, {}).get("custom_url") if site in CUSTOM_URL else None
    return custom or default


def valid_origin(url):
    # Only public DNS names, no URL credentials, tokens, ports, or local literals.
    u = urlsplit(url)
    return bool(
        re.fullmatch(r"https?://(?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,}/?", url)
        and not u.hostname.endswith((".local", ".internal", ".localhost"))
    )


def probe(site, profile):
    import ipaddress
    import socket

    import httpx

    if (
        (site not in SITES and site not in ACTOR_ORIGINS)
        or not (url := address(site, profile))
        or not valid_origin(url)
    ):
        raise ValueError("该站点没有可测试的固定公网地址")
    if not slots.acquire(False):
        raise ValueError("测速繁忙，请稍后再试")
    t = time.monotonic()
    status = 0
    try:
        host = urlsplit(url).hostname
        conf = profile.get("rules", {}).get(site, {})
        proxy = conf.get("proxy") or (
            profile.get("proxy") if profile.get("use_proxy") and not conf.get("direct") else None
        )
        headers = {"User-Agent": conf.get("ua") or "MDCx/1.0 (https://github.com/zhangxu5613/mdcx)"}
        if conf.get("cookie"):
            headers["Cookie"] = conf["cookie"]
        method = "GET"
        extra = {}
        if site in ("stashdb", "tmdb", "actor_tpdb", "theporndb"):
            key = profile.get({"stashdb": "stashdb_key", "tmdb": "tmdb_key"}.get(site, "theporndb_api_token"))
            if not key:
                return dict(label="未配置密钥", status=0, ms=0, at=int(time.time()))
            if site == "stashdb":
                method = "POST"
                url += "/graphql"
                extra["json"] = {"query": "query { __typename }"}
                headers["ApiKey"] = key
            elif site == "tmdb":
                url += "/3/configuration"
                if len(key) > 40:
                    headers["Authorization"] = "Bearer " + key
                else:
                    extra["params"] = {"api_key": key}
            else:
                url += "/performers?per_page=1" if site == "actor_tpdb" else "/scenes?per_page=1"
                headers["Authorization"] = "Bearer " + key
        if site == "wikidata":
            url += "/w/api.php?action=wbsearchentities&language=en&search=Test&limit=1&format=json"
        if not proxy:
            for item in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM):
                ip = ipaddress.ip_address(item[4][0])
                if not ip.is_global or ip.is_multicast:
                    return dict(
                        label="DNS 非公网地址", status=0, ms=round((time.monotonic() - t) * 1000), at=int(time.time())
                    )
        with httpx.Client(
            proxy=proxy, timeout=min(15, profile["timeout"]), trust_env=False, follow_redirects=False
        ) as client:
            with client.stream(method, url, headers=headers, **extra) as response:
                status = response.status_code
                label = (
                    "可用"
                    if 200 <= status < 300
                    else "重定向"
                    if 300 <= status < 400
                    else "访问受限"
                    if status in (401, 403, 429)
                    else "请求失败"
                )
                if site == "stashdb" and status == 200:
                    response.read()
                    if response.json().get("errors"):
                        label = "接口错误"
    except httpx.TimeoutException:
        label = "超时"
    except socket.gaierror:
        label = "DNS 解析失败"
    except httpx.ProxyError:
        label = "代理异常"
    except (httpx.HTTPError, OSError):
        label = "连接失败"
    except ImportError:
        label = "代理依赖缺失"
    finally:
        slots.release()
    return dict(label=label, status=status, ms=round((time.monotonic() - t) * 1000), at=int(time.time()))
