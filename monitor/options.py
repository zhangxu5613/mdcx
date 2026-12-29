"""Per-monitor overrides. The original Qt profile remains read-only."""

import re
from pathlib import Path
from string import Formatter
from urllib.parse import urlsplit

CUSTOM = dict(
    min_mb=0,
    exclude=[],
    recurse=True,
    interval=4,
    deadline=900,
    output_template="{source}",
    folder_template="{source}",
    conflict="error",
    send_failed=True,
    keep_subs=True,
    blocked_dirs=[],
    refresh_seconds=6,
)
FIELDS = []


def field(tab, key, label, kind="check", values=None, help=""):
    FIELDS.append(dict(tab=tab, key=key, label=label, kind=kind, values=values, help=help))


def labels(names, values):
    return dict(zip(names.split(), values.split(), strict=True))


field(
    "common",
    "min_mb",
    "最小文件大小（MiB）",
    "number",
    [0, 1048576],
    "小于阈值的文件跳过，不删除。填 0 关闭过滤。",
)
field(
    "common",
    "media_type",
    "视频扩展名",
    "list",
    None,
    "用逗号分隔，例如 .mp4, .mkv。自动任务跳过 .strm 和软链接。",
)
field(
    "common",
    "exclude",
    "文件名黑名单",
    "list",
    None,
    "文件名包含任一关键词时跳过，忽略大小写。",
)
field(
    "common",
    "blocked_dirs",
    "排除的文件夹",
    "list",
    None,
    "按文件夹名称匹配，用逗号分隔。",
)
field(
    "common",
    "conflict",
    "同名目标处理",
    "select",
    {"error": "保留并记录冲突", "number": "自动追加序号"},
)
field("common", "send_failed", "失败时在 B 目录建立硬链接")
field("watch-dir", "recurse", "递归检查子目录")
field("watch-dir", "interval", "轮询间隔（秒）", "number", [2, 3600])
field(
    "download",
    "download_files",
    "下载与处理",
    "multi",
    labels(
        "poster thumb fanart extrafanart trailer extrafanart_extras extrafanart_copy theme_videos ignore_pic_fail ignore_youma ignore_wuma ignore_fc2 ignore_guochan ignore_size",
        "海报 缩略图 背景图 剧照 预告片 剧照扩展 剧照副本 主题视频 忽略图片失败 忽略有码 忽略无码 忽略FC2 忽略国产 忽略尺寸",
    ),
)
field(
    "download",
    "download_hd_pics",
    "高清图片来源",
    "multi",
    labels(
        "poster thumb amazon official google goo_only",
        "海报 缩略图 Amazon 官网 Google 仅Google",
    ),
)
field(
    "download",
    "keep_subs",
    "一并硬链接同名外挂字幕",
    help="支持 srt、ass、ssa、vtt、sub、idx 及语言后缀。",
)
field("download", "pic_simple_name", "图片使用简短名称")
field("download", "trailer_simple_name", "预告片使用简短名称")
field(
    "naming",
    "folder_template",
    "成功子目录模板",
    "template",
    None,
    "支持多级目录，源文件原有的相对父路径会保留。",
)
field(
    "naming",
    "output_template",
    "视频文件名模板",
    "template",
    None,
    "不含扩展名。视频、NFO 与同名附属文件一起改名，源文件保留。",
)
field(
    "naming",
    "naming_media",
    "NFO 标题模板",
    "text",
    None,
    "使用 MDCx 原生语法，例如 number title。",
)
field("naming", "actor_name_max", "最多演员数", "number", [1, 100])
field("naming", "actor_no_name", "未知演员名称", "text")
for k, v in [("poster", "海报"), ("thumb", "缩略图"), ("fanart", "背景图")]:
    field("watermark", k + "_mark", v + "水印", "flag")
field(
    "watermark",
    "mark_type",
    "角标类型",
    "multi",
    labels("sub youma umr leak uncensored hd", "中文字幕 有码 破解 流出 无码 高清"),
)
field("watermark", "mark_size", "角标大小", "number", [1, 30])
field(
    "watermark",
    "mark_fixed",
    "角标排列",
    "select",
    labels("not_fixed fixed corner", "顺时针排列 同一角横排 按类型固定"),
)
for k, v in zip(
    ["", "_corner", "_sub", "_mosaic", "_hd"],
    ["起始角", "横排位置", "字幕位置", "影片类型位置", "清晰度位置"],
):
    field(
        "watermark",
        "mark_pos" + k,
        v,
        "select",
        labels("top_left top_right bottom_left bottom_right", "左上 右上 左下 右下"),
    )
field("network", "use_proxy", "启用代理")
field(
    "network",
    "proxy",
    "代理地址",
    "secret",
    None,
    "支持 HTTP、HTTPS 和 SOCKS5。容器中的 localhost 指向容器自身。",
)
field("network", "timeout", "请求超时（秒）", "number", [1, 600])
field("network", "retry", "重试次数", "number", [0, 15])
for k, v in [
    ("javdb", "JavDB Cookie"),
    ("javbus", "JavBus Cookie"),
    ("theporndb_api_token", "ThePornDB Token"),
]:
    field("network", k, v, "secret")
for k, v in [
    ("title_sehua", "引用色花堂标题"),
    ("title_sehua_zh", "优先使用中文标题"),
    ("actor_realname", "使用演员真实姓名"),
]:
    field("metadata", k, v)
for k, v in [("title", "标题"), ("outline", "简介")]:
    field("metadata", "field_configs." + k + ".translate", "翻译" + v)
    field(
        "metadata",
        "field_configs." + k + ".language",
        v + "语言",
        "select",
        labels(
            "undefined unknown zh_cn zh_tw jp en",
            "不指定 未知 简体中文 繁体中文 日文 英文",
        ),
    )
field(
    "metadata",
    "translate_config.translate_by",
    "翻译服务优先级",
    "order",
    labels("youdao google deepl llm", "有道 Google DeepL OpenAI兼容"),
)
for k, v in [
    ("deepl_key", "DeepL 密钥"),
    ("llm_url", "模型接口地址"),
    ("llm_key", "模型密钥"),
    ("llm_model", "模型名称"),
    ("llm_prompt", "翻译提示词"),
]:
    field(
        "metadata",
        "translate_config." + k,
        v,
        "secret" if k.endswith("key") or k.endswith("url") else "text",
    )
field(
    "metadata",
    "translate_config.llm_read_timeout",
    "模型超时（秒）",
    "number",
    [1, 1800],
)
field("metadata", "translate_config.llm_max_try", "模型最大尝试次数", "number", [1, 20])
field("nfo", "write_nfo", "生成 NFO 文件", help="关闭后模板只能使用源文件名。")
field("nfo", "nfo_tagline", "宣传语模板", "text")
field(
    "nfo",
    "nfo_tag_include",
    "附加标签",
    "multi",
    labels(
        "actor letters series studio publisher cnword mosaic definition",
        "演员 番号前缀 系列 片商 发行商 中文字幕 影片类型 分辨率",
    ),
)
field(
    "nfo",
    "nfo_include_new",
    "XML 字段",
    "multi",
    labels(
        "sorttitle originaltitle title_cd outline plot_ originalplot outline_no_cdata release_ releasedate premiered country mpaa customrating year runtime wanted score criticrating actor actor_all director series tag genre actor_set series_set studio maker publisher label poster cover trailer website",
        "排序标题 原始标题 分集标识 简介 剧情 原始简介 简介纯文本 发行日 上映日 首映日 国家 分级 自定义分级 年份 时长 想看 评分 影评 演员 完整演员 导演 系列 标签 类型 演员合集 系列合集 片商 制作商 发行商 厂牌 海报 封面 预告片 来源",
    ),
)
field("actress", "actor_photo_kodi_auto", "生成 Kodi 演员头像")
field(
    "actress",
    "server_type",
    "媒体服务器",
    "select",
    {"emby": "Emby", "jellyfin": "Jellyfin"},
)
for k, v in [
    ("emby_url", "服务器地址"),
    ("api_key", "API Key"),
    ("user_id", "用户 ID"),
]:
    field("actress", k, v, "secret")
field("actress", "auto_photo", "刮削后更新媒体库演员头像")
field("system", "deadline", "单个任务超时（秒）", "number", [30, 7200])
field("system", "refresh_seconds", "页面刷新间隔（秒）", "number", [3, 300])
if __package__:
    from . import providers as pv
else:
    import providers as pv

CUSTOM.update(
    disabled_sites=[],
    wash_mode="off",
    wash_policy="balanced",
    inherit_subs=True,
    webhook_url="",
    webhook_enabled=False,
    telegram_token="",
    telegram_chat="",
    telegram_enabled=False,
    notify_events=["success", "failed", "error"],
    notify_timeout=15,
    telegram_photo=False,
    extra_sources=[],
    strict_images=False,
    strict_metadata=False,
    local_cover=False,
    webhook_token="",
    trigger_enabled=False,
    skip_existing=False,
)
field("providers", "disabled_sites", "禁用的数据源", "multi", pv.NAMES)
field("providers", "scrape_like", "刮削模式", "select", {"info": "多网站 · 按字段优先级", "single": "仅指定网站"})
field("providers", "website_single", "单站模式使用", "select", pv.NAMES)
for k, v in pv.CATEGORIES.items():
    field("providers", "website_" + k, v, "multi", pv.NAMES)
for k, v in pv.FIELDS.items():
    field("priorities", "field_configs." + k + ".site_prority", v, "order", pv.NAMES)
for k in sorted(pv.CUSTOM_URL):
    field("providers", "site_configs." + k + ".custom_url", pv.NAMES[k] + " 自定义域名", "origin")
field("providers", "site_configs.dmm.use_browser", "DMM 使用无头浏览器", help="需要运行环境中安装浏览器。")
field("network", "javdb_time", "JavDB 请求间隔（秒）", "number", [0, 600])
field(
    "watch-dir",
    "extra_sources",
    "其他监控目录",
    "list",
    None,
    "多个绝对路径用逗号分隔。共享本页规则，结果按各自根目录名称分组。",
)
field(
    "watch-dir",
    "trigger_enabled",
    "允许外部触发扫描",
    help="POST /mdcx/trigger，需站点登录及 X-Webhook-Token。仍会等待文件稳定。",
)
field("watch-dir", "webhook_token", "触发令牌（至少 24 位）", "secret")
field("common", "skip_existing", "跳过已有同名 NFO 的源视频")
field("common", "cnword_char", "中文字幕标识", "list")
field("common", "hd_get", "分辨率识别", "select", labels("video path none", "读取视频 从路径识别 不识别"))
field(
    "download", "local_cover", "海报缺失时使用同名本地图片", help="按 jpg、jpeg、png、webp 顺序查找，复制到成品目录。"
)
field("metadata", "strict_images", "要求下载的海报、缩略图和背景图全部存在")
field("metadata", "strict_metadata", "要求标题、演员和发行日期齐全")
for k, label in [("series", "系列"), ("actor", "演员"), ("studio", "片商"), ("publisher", "发行商")]:
    field("nfo", "nfo_tag_" + k, label + "标签模板", "text")
field("nfo", "nfo_tag_actor_contains", "演员标签白名单", "list")
field("naming", "release_rule", "发行日期格式", "text")
field("naming", "actor_name_more", "演员超出上限的后缀", "text")
field(
    "wash",
    "wash_mode",
    "入库智能洗版",
    "select",
    labels("off simulate auto", "关闭 模拟演练 自动替换"),
    "按成功目录中相同番号的已归档作品比较。仅替换受管理的硬链接目录，旧版移至 A/.mdcx-trash，永久保留。",
)
field(
    "wash",
    "wash_policy",
    "评分策略",
    "select",
    labels("balanced subtitle quality small", "均衡优先 字幕优先 分辨率优先 节省空间"),
)
field("wash", "inherit_subs", "保留旧版外挂字幕")
field("webhook", "webhook_enabled", "启用 HTTP 通知")
field("webhook", "webhook_url", "Webhook 地址", "secret", None, "POST JSON，包含状态、文件名和处理结果。")
field("webhook", "telegram_enabled", "启用 Telegram 通知")
field("webhook", "telegram_token", "Bot Token", "secret")
field("webhook", "telegram_chat", "Chat ID", "secret")
field("webhook", "telegram_photo", "附带成品海报")
field("webhook", "notify_events", "触发事件", "multi", labels("success failed error", "成功 失败 异常"))
field("webhook", "notify_timeout", "通知超时（秒）", "number", [1, 120])

ACTOR_FLAGS = {
    "actor_photo_net": "通过 Gfriends 获取网络头像",
    "actor_photo_miss": "只补充缺失的头像",
    "graphis_backdrop": "Graphis 背景图",
    "graphis_face": "Graphis 人像",
    "graphis_new": "优先使用 Graphis 新图",
}
field(
    "actress", "actor_photo_folder", "本地头像目录", "text", None, "关闭网络头像后使用此目录。请填写 /media 下的路径。"
)
for k, v in ACTOR_FLAGS.items():
    field("actress", k, v)
SECRETS = {f["key"] for f in FIELDS if f["kind"] == "secret"}
VIRTUAL = {"auto_photo", "write_nfo", *ACTOR_FLAGS}


def get(d, name):
    for part in name.split("."):
        d = d[part]
    return d


def merge(base, options):
    import copy

    d = copy.deepcopy(base)
    for k, v in options.items():
        if k in CUSTOM or k in VIRTUAL:
            continue
        path = k.split(".")
        target = d
        for part in path[:-1]:
            target = target.setdefault(part, {})
        target[path[-1]] = (v or None) if k.endswith(".custom_url") else v
    for name, item, flag in [
        ("download_files", "nfo", "write_nfo"),
        ("emby_on", "actor_photo_auto", "auto_photo"),
        *(("emby_on", key, key) for key in ACTOR_FLAGS),
    ]:
        if flag not in options:
            continue
        d[name] = [x for x in d[name] if x != item]
        if options[flag]:
            d[name].append(item)
    return d


def public(profile, opts):
    d = merge(profile, opts)
    d.update({**CUSTOM, **{k: v for k, v in opts.items() if k in CUSTOM}})
    d.update(
        write_nfo=opts.get("write_nfo", True),
        auto_photo="actor_photo_auto" in d["emby_on"],
    )
    d.update({k: k in d["emby_on"] for k in ACTOR_FLAGS})
    result = {}
    for f in FIELDS:
        k = f["key"]
        if k.endswith(".custom_url"):
            v = d.get("site_configs", {}).get(k.split(".")[1], {}).get("custom_url")
            value = v if v and pv.valid_origin(v) else ""
        elif k.endswith(".site_prority"):
            value = d["field_configs"].get(k.split(".")[1], {}).get("site_prority", [])
        else:
            value = get(d, k)
        if k in SECRETS:
            value = bool(value)
        elif k == "download_files":
            value = [x for x in value if x != "nfo"]
        result[k] = value
    return result


def validate(values, old, profile):
    if not isinstance(values, dict):
        raise ValueError("设置格式错误")
    out = old.copy()
    for f in FIELDS:
        k = f["key"]
        if k not in values:
            continue
        val = values[k]
        kind = f["kind"]
        choices = f["values"]
        valid = False
        if kind == "origin":
            valid = isinstance(val, str) and (not val or pv.valid_origin(val))
        elif kind == "check":
            valid = type(val) == bool
        elif kind == "flag":
            valid = type(val) == int and val in (0, 1)
        elif kind == "number":
            valid = type(val) == int and choices[0] <= val <= choices[1]
        elif kind == "select":
            valid = type(val) == str and val in choices
        elif kind in ("multi", "list", "order"):
            valid = (
                isinstance(val, list)
                and len(val) < 150
                and all(type(v) == str and 0 < len(v) < 180 and (not choices or v in choices) for v in val)
            )
            if valid:
                val = list(dict.fromkeys(val))
            if valid and k == "media_type":
                valid = bool(val) and all(re.fullmatch(r"\.[a-zA-Z0-9]{1,10}", v) for v in val)
        else:
            valid = type(val) == str and len(val) <= 4096 and "\x00" not in val
            if valid and kind == "template":
                render_name(val, dict.fromkeys(VARS, "Example"), k == "folder_template")
            if valid and val and k in ("proxy", "translate_config.llm_url", "emby_url", "webhook_url"):
                url = urlsplit(val)
                valid = url.hostname and url.scheme in (
                    ["http", "https", "socks5", "socks5h"] if k == "proxy" else ["http", "https"]
                )
        if not valid:
            raise ValueError("请检查「" + f["label"] + "」")
        out[k] = val
    view = public(profile, out)
    if not view["write_nfo"] and any(
        "{" in view[k].replace("{source}", "") for k in ("folder_template", "output_template")
    ):
        raise ValueError("请启用 NFO 后再使用元数据变量")
    if view["use_proxy"] and not view["proxy"]:
        raise ValueError("请填写代理地址")
    if out.get("actor_photo_folder"):
        path = Path(out["actor_photo_folder"])
        if not path.is_relative_to("/media") or path.resolve() != path or not path.is_dir():
            raise ValueError("请选择 /media 下已有的本地头像目录")
    if view["trigger_enabled"] and len(out.get("webhook_token", "")) < 24:
        raise ValueError("请设置至少 24 位触发令牌")
    if view["webhook_enabled"] and not view["webhook_url"]:
        raise ValueError("请配置 Webhook 地址")
    if view["telegram_enabled"] and not (view["telegram_chat"] and view["telegram_token"]):
        raise ValueError("请配置 Telegram Token 和 Chat ID")
    if not view["write_nfo"] and (view["strict_metadata"] or view["wash_mode"] != "off"):
        raise ValueError("严格校验与洗版需要生成 NFO")
    if view["scrape_like"] == "single" and view["website_single"] in view["disabled_sites"]:
        raise ValueError("单站模式的网站已禁用")
    return out


VARS = ("source", "number", "title", "year", "actor", "studio", "series", "director")


def render_name(template, values, folder=False):
    for _, name, spec, conversion in Formatter().parse(template):
        if name is not None and (name not in VARS or spec or conversion):
            raise ValueError("模板包含无效变量")
    if not folder and "/" in template:
        raise ValueError("文件名不能包含目录分隔符")
    parts = template.split("/")
    if len(parts) > 8:
        raise ValueError("子目录层级过多")

    def clean(v):
        return re.sub(r"[\\/\x00-\x1f]", "_", str(v)).strip() or "未知"

    out = []
    for part in parts:
        rendered = part.format(**{k: clean(values.get(k, "")) for k in VARS}).strip()
        if not rendered or rendered.startswith(".") or "\\" in rendered:
            raise ValueError("模板不能生成空名称、隐藏路径或上级目录")
        out.append(rendered.encode()[:220].decode(errors="ignore"))
    return Path(*out)
