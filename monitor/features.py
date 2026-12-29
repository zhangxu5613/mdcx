"""Post-processing for monitor jobs; source videos are never used as write targets."""

import os
import re
import shutil
import uuid
from pathlib import Path
from xml.etree import ElementTree as ET

SUBS = {".srt", ".ass", ".ssa", ".vtt", ".sub", ".idx"}


def verify(src, work, opt):
    if opt["local_cover"] and not any(work.glob("*poster.*")):
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            file = src.with_suffix(ext)
            if file.is_file() and not file.is_symlink():
                name = "poster" if opt.get("pic_simple_name") else src.stem + "-poster"
                shutil.copyfile(file, work / (name + ext))
                break
    if opt["strict_images"]:
        for kind in {"poster", "thumb", "fanart"}.intersection(opt["download_files"]):
            if not any(f.is_file() and f.stem.endswith(kind) and f.stat().st_size for f in work.iterdir()):
                return "缺少图片 " + kind
    if opt["strict_metadata"]:
        nfo = next(work.glob("*.nfo"), None)
        if not nfo:
            return "缺少 NFO"
        meta = ET.parse(nfo).getroot()
        if not all(
            any((meta.findtext(n) or "").strip() for n in names)
            for names in [["title"], ["actor/name"], ["releasedate", "premiered", "release", "year"]]
        ):
            return "元数据不完整"
    return ""


def score(src, policy):
    quality = next((n for n in [2160, 1440, 1080, 720, 480] if str(n) in src.stem), 0)
    if "4k" in src.stem.lower():
        quality = 2160
    sub = bool(re.search(r"字幕|中字|[-_.]c(?:\b|_)", src.stem, re.I))
    size = src.stat().st_size
    if policy == "small":
        return (-size, quality, sub)
    if policy == "subtitle":
        return (sub, quality, size)
    if policy == "quality":
        return (quality, size, sub)
    return (quality + 600 * sub, size)


def number(work):
    nfo = next(work.glob("*.nfo"), None)
    if not nfo or nfo.is_symlink():
        return ""
    m = ET.parse(nfo).getroot()
    return (m.findtext("num") or m.findtext("id") or "").strip().casefold()


def compare(src, work, a, options, previous):
    if options["wash_mode"] == "off":
        return None, ""
    key = number(work)
    if not key:
        return None, "未识别番号，跳过洗版"
    for record in previous:
        video = Path(record["result"])
        old = Path(record["source"])
        if not video.is_relative_to(a) or video.parent == a or video.resolve() != video or not video.is_file():
            continue
        if not old.is_file() or not video.samefile(old) or old.samefile(src):
            continue
        if number(video.parent) != key:
            continue
        if any(
            f.is_symlink()
            or f.is_dir()
            or (f != video and f.suffix.lower() not in SUBS | {".jpg", ".jpeg", ".png", ".webp", ".nfo"})
            for f in video.parent.iterdir()
        ):
            raise ValueError("旧目录含其他文件，跳过自动洗版")
        policy = options["wash_policy"]
        win = score(src, policy) > score(old, policy)
        msg = "新版胜出" if win else "保留旧版"
        if options["wash_mode"] == "simulate":
            return None, "模拟洗版 · " + msg
        if not win:
            return False, msg
        return video, msg
    return None, ""


def publish(work, dest, old, a, options):
    if dest.parent.exists() and (not old or dest.parent != old.parent):
        raise FileExistsError("成功目录已占用，未覆盖")
    if not old:
        work.rename(dest.parent)
        return ""
    if dest.parent.is_relative_to(old.parent) and dest.parent != old.parent:
        raise ValueError("洗版目标重叠")
    trash = a / ".mdcx-trash"
    if trash.resolve() != trash:
        raise ValueError("回收站路径异常")
    trash.mkdir(exist_ok=True)
    target = trash / uuid.uuid4().hex
    if options["inherit_subs"] and not any(x.suffix.lower() in SUBS for x in work.iterdir()):
        for f in old.parent.iterdir():
            if f.suffix.lower() in SUBS and f.name.startswith(old.stem + "."):
                os.link(f, work / (dest.stem + f.name[len(old.stem) :]))
    old.parent.rename(target)
    try:
        work.rename(dest.parent)
    except Exception:
        target.rename(old.parent)
        raise
    return " · 旧版归档 " + str(target)


def notify(opt, src, status, result, note):
    if status not in opt["notify_events"]:
        return []
    import httpx

    errors = []
    data = dict(status=status, file=Path(src).name, result=result, message=note)
    with httpx.Client(timeout=opt["notify_timeout"], trust_env=False) as client:
        if opt["webhook_enabled"]:
            try:
                client.post(opt["webhook_url"], json=data).raise_for_status()
            except Exception:
                errors.append("Webhook")
        if opt["telegram_enabled"]:
            base = "https://api.telegram.org/bot" + opt["telegram_token"] + "/"
            chat = opt["telegram_chat"]
            text = f"MDCx · {status}\n{data['file']}\n{note}"
            if opt["telegram_photo"] and status == "success" and result:
                try:
                    photo = next(
                        f
                        for f in Path(result).parent.glob("*poster.*")
                        if not f.is_symlink()
                        and f.suffix.lower() in (".jpg", ".png", ".jpeg")
                        and f.stat().st_size < 10000000
                    )
                    with photo.open("rb") as stream:
                        client.post(
                            base + "sendPhoto", data={"chat_id": chat, "caption": text}, files={"photo": stream}
                        ).raise_for_status()
                    return errors
                except Exception:
                    pass
            try:
                client.post(base + "sendMessage", json={"chat_id": chat, "text": text}).raise_for_status()
            except Exception:
                errors.append("Telegram")
    return errors
