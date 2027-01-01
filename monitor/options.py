"""Per-monitor overrides. The original Qt profile remains read-only."""

import re
from pathlib import Path
from string import Formatter
from urllib.parse import urlsplit

if __package__:
    from .organize import ENGINES, MODES
    from .subtitle_sources import DEFAULT_SOURCES, SOURCES
    from .subtitles import LANG
else:
    from organize import ENGINES, MODES
    from subtitle_sources import DEFAULT_SOURCES, SOURCES
    from subtitles import LANG

CUSTOM = dict(
    organize_mode="hardlink",
    failure_mode="hardlink",
    scrape_mode="normal",
    read_fallback=False,
    move_prune=False,
    replace_metadata=False,
    no_video_cleanup="off",
    no_video_age=60,
    subtitle_auto=False,
    subtitle_sources=DEFAULT_SOURCES,
    assrt_token="",
    opensubtitles_key="",
    opensubtitles_user="",
    opensubtitles_password="",
    subtitle_languages=["zh-CN", "zh-TW"],
    subtitle_skip=True,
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
    "mode",
    "scrape_mode",
    "刮削模式",
    "select",
    ENGINES,
    "正常模式联网刮削；视频模式仅查询命名信息；更新模式重新获取并更新同一视频的元数据；读取模式使用本地 NFO 和图片。",
)
field(
    "mode",
    "organize_mode",
    "成功后的整理方式",
    "select",
    MODES,
    "硬链接需同一挂载。软链接依赖原路径。复制占用额外空间。移动会移除源路径。原地整理保留原名，附属文件写在视频旁。",
)
field("mode", "send_failed", "失败时归档至 B 目录", help="关闭后失败视频保留在原位置。")
field(
    "mode",
    "failure_mode",
    "失败后的整理方式",
    "select",
    {k: v for k, v in MODES.items() if k != "inplace"},
    "独立于成功设置。移动后重试会先把视频恢复到原路径。",
)
field("mode", "move_prune", "移动后清理空源目录", help="仅移除已空的父目录，保留监控根目录。")
field("mode", "read_fallback", "读取模式缺少 NFO 时联网刮削")
field(
    "mode",
    "replace_metadata",
    "原地整理时更新已有 NFO 和图片",
    help="默认仅补缺，开启后替换同名元数据，不覆盖视频和字幕。",
)
field(
    "common",
    "no_video_cleanup",
    "扫描后清理无视频目录",
    "select",
    {"off": "关闭", "empty": "只删除空目录", "trash": "将无视频目录移入回收站"},
    "递归判断，不按过滤后的任务数判断。回收站位于各监控根目录下的 .mdcx-no-video，保留相对路径。",
)
field(
    "common",
    "no_video_age",
    "清理前静置时间（分钟）",
    "number",
    [0, 525600],
    "默认 60 分钟。设为 0 会在扫描时立即处理。",
)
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
    "成功和失败目录按路径自动排除。手动添加的名称会匹配所有层级。",
)
field(
    "common",
    "conflict",
    "同名目标处理",
    "select",
    {"error": "保留并记录冲突", "number": "自动追加序号"},
)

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
    "随视频整理同名外挂字幕",
    help="支持 srt、ass、ssa、vtt、sub、idx。移动时先复制字幕，保留源字幕。",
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
    "text",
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
    category_first=False,
    status_minutes=0,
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
    skip_existing_result=True,
    skip_existing_subtitle_only=False,
)
field(
    "providers", "status_minutes", "自动测速间隔（分钟）", "number", [0, 10080], "0 关闭。定时检测启用的影片和演员源。"
)
field(
    "providers", "category_first", "优先使用影片分类的顺序", help="开启后先按影片分类排序，仍只使用该字段已选择的站点。"
)
field("providers", "disabled_sites", "禁用的数据源", "multi", pv.NAMES)
field("providers", "scrape_like", "网站查询方式", "select", {"info": "多网站 · 按字段优先级", "single": "仅指定网站"})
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
field(
    "common",
    "skip_existing_result",
    "目标结果已存在且有字幕或 NFO 时跳过刮削",
    help="在成功目录中找到对应视频及同名字幕或 NFO 时直接跳过，不启动 MDCx 刮削。",
)
field(
    "common",
    "skip_existing_subtitle_only",
    "必须同时有字幕才跳过",
    help="开启后，目标只有 NFO 没有字幕时仍会继续刮削。",
)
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

CUSTOM.update(
    stashdb_key="",
    stash_hash=False,
    tpdb_hash=False,
    tmdb_key="",
    enrich_actors=False,
    actor_limit=5,
    actor_info_order=["wikidata", "tmdb", "actor_tpdb"],
    actor_image_order=["tmdb", "actor_tpdb", "gfriends", "graphis"],
    disabled_actors=[],
    rules={},
    category_words=[],
    path_words=[],
)
field("providers", "stash_hash", "使用本地文件指纹", help="向 StashDB 发送 OSHASH 指纹，未命中再按番号查询。")
field("providers", "tpdb_hash", "使用本地文件指纹", help="允许 ThePornDB 按本地影片的 OSHASH 指纹查询。")
field("providers", "stashdb_key", "StashDB API Key", "secret")
field(
    "providers",
    "category_words",
    "按番号指定分类",
    "list",
    None,
    "例如 国产=MD, 欧美=ABC，支持有码、无码、素人、FC2、欧美、国产。",
)
field("providers", "path_words", "按源路径指定分类", "list", None, "例如 欧美=/Western/。先匹配番号，再匹配路径。")
field("actors", "tmdb_key", "TMDB API Key 或 Read Access Token", "secret")
field(
    "actors",
    "enrich_actors",
    "入库时补全演员资料与头像",
    help="按姓名精确匹配，将资料写入成品目录 .actors。接口未配置或未匹配时跳过，不影响影片入库。",
)
field("actors", "actor_limit", "每部影片最多查询演员数", "number", [1, 30])
field(
    "actors", "actor_info_order", "演员资料优先级", "order", {k: pv.ACTOR_NAMES[k] for k in CUSTOM["actor_info_order"]}
)
field(
    "actors",
    "actor_image_order",
    "演员头像优先级",
    "order",
    {k: pv.ACTOR_NAMES[k] for k in CUSTOM["actor_image_order"]},
)
field("actors", "disabled_actors", "禁用演员源", "multi", pv.ACTOR_NAMES)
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
CUSTOM.update(
    cleanup_failed=True,
    cleanup_empty=True,
    show_resolved=True,
    dedup_enabled=True,
    dedup_inode=True,
    dedup_sample=True,
    dedup_full=True,
    dedup_skip=True,
    dedup_archive=False,
    dedup_visual=False,
    dedup_threads=1,
)
field(
    "dedup",
    "dedup_enabled",
    "开启重复检测",
    help="在新任务刮削前比对当前目录配置下仍有效的成功记录。失败记录不参与拦截。",
)
field("dedup", "dedup_inode", "识别同一文件的硬链接", help="设备和 inode 相同即可确认，改名后也能识别。")
field("dedup", "dedup_sample", "分段快速筛选", help="同大小文件各读取开头、中间、结尾最多 1 MiB。")
field("dedup", "dedup_full", "完整 SHA-256 校验", help="关闭后，仅凭分段相同不会跳过刮削。")
field("dedup", "dedup_threads", "哈希读取并发数", "number", [1, 2], "机械硬盘建议 1，设为 2 可同时读取两个文件。")
field("dedup", "dedup_skip", "跳过已确认的重复文件", help="关闭后记录匹配关系并继续刮削。")
field(
    "dedup",
    "dedup_archive",
    "为跳过的文件额外创建硬链接",
    help="归档到 /media/.mdcx-duplicates/任务编号/，不扫描该目录。",
)
field(
    "dedup",
    "dedup_visual",
    "检测相似画面（实验）",
    help="用 FFmpeg 比较时长和三帧画面，可能较慢。只提示人工核对，仍正常刮削。",
)
field(
    "dedup",
    "cleanup_failed",
    "成功后清理同内容失败硬链接",
    help="仅清理 B 内本服务记录的硬链接。独立副本必须完整校验 SHA-256，关闭重复检测也会执行此校验。",
)
field("dedup", "cleanup_empty", "清理失败目录中的空文件夹", help="清理链接后逐层移除空目录，保留 B 根目录和非空目录。")
field("dedup", "show_resolved", "显示已解决的历史失败记录", help="关闭只隐藏已解决记录，仍保留历史和关联的成功任务。")
field(
    "subtitles",
    "subtitle_auto",
    "刮削成功后自动下载字幕",
    help="按优先级向已启用的字幕源查询番号，不上传原视频。手动补下无需打开此开关。",
)
field(
    "subtitles",
    "subtitle_sources",
    "字幕源优先级",
    "order",
    SOURCES,
    "勾选启用，箭头调整顺序。按站点依次查询，找不到所选语言或请求失败时自动切换。",
)
field(
    "subtitles",
    "subtitle_languages",
    "字幕语言优先级",
    "order",
    LANG,
    "勾选允许的语言，用箭头排序。在每个源内按此顺序匹配，只保存首个有效结果。",
)
field("subtitles", "subtitle_skip", "已有外挂字幕时跳过", help="关闭后可补充其他语言。已有的同名字幕始终保留。")
field("subtitles", "assrt_token", "ASSRT Token", "secret", help="未填写时自动跳过 ASSRT。")
field("subtitles", "opensubtitles_key", "OpenSubtitles API Key", "secret", help="未填写时自动跳过 OpenSubtitles。")
field(
    "subtitles",
    "opensubtitles_user",
    "OpenSubtitles 用户名",
    "secret",
    help="可选。下载需要登录时，请同时填写用户名和密码。",
)
field("subtitles", "opensubtitles_password", "OpenSubtitles 密码", "secret")
SECRETS = {f["key"] for f in FIELDS if f["kind"] == "secret"}
VIRTUAL = {"auto_photo", "write_nfo", *ACTOR_FLAGS}


def get(d, name):
    for part in name.split("."):
        d = d[part]
    return d


DEFAULTS = {
    "youma": ["avbase", "avmoo", "miss_av", "hbox_jp"],
    "wuma": ["carib", "avsox", "avmoo", "miss_av", "avbase"],
    "suren": ["avbase", "miss_av", "avmoo", "avsox", "carib"],
    "fc2": ["avsox", "miss_av"],
    "guochan": ["xiao_huang_shu"],
    "oumei": ["stashdb"],
}


def merge(base, options):
    import copy

    d = copy.deepcopy(base)
    for cat, items in DEFAULTS.items():
        group = d.get("website_" + cat, [])
        if group:
            group.extend(x for x in items if x not in group)
    for config in d.get("field_configs", {}).values():
        order = config.get("site_prority", [])
        if order:
            order.extend(x for x in pv.catalog.MOVIES if x not in order)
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
    for k, flag in [("gfriends", "actor_photo_net"), ("graphis", "graphis_face"), ("graphis", "graphis_backdrop")]:
        if k in options.get("disabled_actors", []):
            d["emby_on"] = [x for x in d["emby_on"] if x != flag]
    return d


def public(profile, opts):
    d = merge(profile, opts)
    d.update({**CUSTOM, **{k: v for k, v in opts.items() if k in CUSTOM}})
    d.update(
        tpdb_hash=opts.get("tpdb_hash", "theporndb_no_hash" not in d.get("switch_on", [])),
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
    for fieldname in ("category_words", "path_words"):
        for rule in out.get(fieldname, []):
            cat, sep, term = rule.partition("=")
            if cat not in pv.CATEGORIES.values() or not term.strip():
                raise ValueError("分类规则应写成 类别=关键词")
    if "rules" in values:
        import copy

        rules = copy.deepcopy(old.get("rules", {}))
        for site, patch in values["rules"].items():
            if site not in pv.SITES and site not in pv.ACTOR_ORIGINS:
                raise ValueError("未知网站")
            rule = rules.setdefault(site, {})
            for key, value in patch.items():
                if key not in pv.RULES or type(value) != type(pv.RULES[key]):
                    raise ValueError("无效的站点选项")
                if key == "parallel" and not 1 <= value <= 16:
                    raise ValueError("并发数应为 1–16")
                if key == "retry" and not -1 <= value <= 10:
                    raise ValueError("重试次数应为 -1–10")
                if key == "delay" and not 0 <= value <= 120:
                    raise ValueError("冷却时间应为 0–120 秒")
                if key == "blocked" and not all(x in pv.FIELDS for x in value):
                    raise ValueError("无效字段")
                if isinstance(value, str) and (
                    len(value) > 8192 or not value.isascii() or any(ord(c) < 32 for c in value)
                ):
                    raise ValueError("请求头或地址格式不正确")
                if key == "proxy" and value:
                    u = urlsplit(value)
                    if not u.hostname or not u.port or u.scheme not in ("http", "https", "socks5", "socks5h"):
                        raise ValueError("请填写有效的代理地址和端口")
                rule[key] = value
        out["rules"] = rules
    view = public(profile, out)
    if view["organize_mode"] == "inplace" and view["wash_mode"] != "off":
        raise ValueError("原地整理不迁移视频，请关闭洗版")
    if view["scrape_mode"] == "video" and view["wash_mode"] != "off":
        raise ValueError("视频模式不生成 NFO，请关闭洗版")
    if not view["subtitle_sources"]:
        raise ValueError("请至少选择一个字幕源")
    if bool(view["opensubtitles_user"]) != bool(view["opensubtitles_password"]):
        raise ValueError("请同时填写或清除 OpenSubtitles 用户名和密码")
    if not view["subtitle_languages"]:
        raise ValueError("请至少选择一种字幕语言")
    if view["enrich_actors"] and not view["write_nfo"]:
        raise ValueError("演员补全需要开启 NFO")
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
