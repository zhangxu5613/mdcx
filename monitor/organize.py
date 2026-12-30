"""Publish a verified staged video. Never remove the input before publication."""

import contextlib
import hashlib
import os
import shutil
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

MODES = {"hardlink": "硬链接", "symlink": "软链接", "copy": "复制", "move": "移动", "inplace": "原地整理"}
ENGINES = {"normal": "正常模式", "video": "视频模式", "update": "更新模式", "read": "读取模式"}


def signature(p):
    s = p.stat()
    return f"{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}"


def valid(p, source, mode, sig):
    if p.parent.resolve() != p.parent or not p.is_file():
        return False
    if mode == "symlink":
        if not p.is_symlink() or p.resolve() != Path(source):
            return False
    elif p.is_symlink():
        return False
    return signature(p) == sig


def hash_file(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").digest()


def checked_copy(src, dest):
    before = signature(src)
    with src.open("rb") as inp, dest.open("xb") as out:
        shutil.copyfileobj(inp, out, 1024 * 1024)
        out.flush()
        os.fsync(out.fileno())
    shutil.copystat(src, dest, follow_symlinks=False)
    if hash_file(src) != hash_file(dest) or signature(src) != before:
        raise ValueError("复制校验失败，原文件已保留")


def materialize(src, temp, final, mode):
    if mode == "symlink":
        temp.symlink_to(os.path.relpath(src, final.parent))
    elif mode == "copy":
        checked_copy(src, temp)
    elif mode in ("hardlink", "move"):
        try:
            os.link(src, temp, follow_symlinks=False)
        except OSError:
            if mode != "move":
                raise
            checked_copy(src, temp)
    else:
        raise ValueError("不支持的整理方式")


def finish_move(src, dest, sig, output_sig, root, prune):
    if (
        src.resolve() != src
        or signature(src) != sig
        or dest.resolve() != dest
        or signature(dest) != output_sig
        or dest == src
    ):
        raise ValueError("移动前文件已变化，保留源路径")
    src.unlink()
    if prune:
        parent = src.parent
        while parent != root and parent.is_relative_to(root) and parent.resolve() == parent:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent


def failure(src, dest, mode, row, root, prune):
    if dest.is_symlink() or dest.exists():
        if (
            row["result"] == str(dest)
            and row["mode"] == mode
            and valid(dest, src, mode, row["output_signature"] or row["signature"])
        ):
            return
        raise FileExistsError("失败路径已存在，未覆盖")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.parent.resolve() != dest.parent:
        raise ValueError("失败目录包含软链接")
    if mode in ("symlink", "hardlink"):
        materialize(src, dest, dest, mode)
    else:
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".mdcx-") as tmp:
            staged = Path(tmp) / src.name
            materialize(src, staged, dest, mode)
            if signature(src) != row["signature"]:
                raise ValueError("源文件已变动")
            publish_file(staged, dest)
    if mode == "move":
        output_sig = signature(dest)
        if not dest.samefile(src) and hash_file(dest) != hash_file(src):
            raise ValueError("移动前目标校验失败")
        finish_move(src, dest, row["signature"], output_sig, root, prune)


def publish_file(staged, dest):
    """Exclusive creation on both POSIX and shares without hardlink support."""
    try:
        os.link(staged, dest, follow_symlinks=False)
    except FileExistsError:
        raise
    except OSError:
        checked_copy(staged, dest)


def restore(row, cfg):
    """An explicit retry of a moved failure returns its video to its original path."""
    src = Path(row["source"])
    backup = Path(row["result"])
    if (
        not backup.is_relative_to(Path(cfg["failure"]))
        or backup.name != src.name
        or not valid(backup, src, "move", row["output_signature"])
        or src.resolve() != src
        or src.is_symlink()
        or src.exists()
    ):
        raise ValueError("无法重试：失败归档已变动或原路径被占用")
    src.parent.mkdir(parents=True, exist_ok=True)
    publish_file(backup, src)
    if signature(backup) != row["output_signature"] or not backup.samefile(src) and hash_file(backup) != hash_file(src):
        raise ValueError("恢复校验失败，保留失败归档")
    backup.unlink()
    with contextlib.suppress(OSError):
        backup.parent.rmdir()
    return signature(src)


def read_local(src, work):
    nfo = src.with_suffix(".nfo")
    if not nfo.is_file():
        nfo = src.parent / "movie.nfo"
    if not nfo.is_file() or nfo.is_symlink():
        return False, "未找到本地 NFO"
    try:
        ET.parse(nfo)
    except ET.ParseError:
        return False, "本地 NFO 格式无效"
    shutil.copy2(nfo, work / src.with_suffix(".nfo").name)
    for image in src.parent.iterdir():
        if (
            not image.is_symlink()
            and image.is_file()
            and image.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
            and (image.stem in {"poster", "fanart", "thumb", src.stem} or image.name.startswith(src.stem + "-"))
        ):
            shutil.copy2(image, work / image.name)
    return True, "已读取本地 NFO"


def sidecars(work, src, replace, staged_name=None):
    # Keep an undo copy during publication. No video path is ever a replacement target.
    allowed = {".nfo", ".jpg", ".jpeg", ".png", ".webp", ".gif", ".xml", ".avif"}
    pairs = []
    for f in work.iterdir():
        if f.name == src.name or f.name == staged_name:
            continue
        dest = src.parent / f.name
        if f.is_symlink() or dest.is_symlink():
            raise ValueError("附属文件不可为软链接")
        if dest.exists():
            if not replace or not dest.is_file() or f.suffix.lower() not in allowed:
                continue
        pairs.append((f, dest))
    undo = []
    with tempfile.TemporaryDirectory(dir=work) as saved:
        try:
            for f, dest in pairs:
                old = None
                if dest.exists():
                    old = Path(saved) / f.name
                    dest.rename(old)
                undo.append((dest, old))
                f.rename(dest)
        except Exception:
            for dest, old in reversed(undo):
                if dest.exists():
                    dest.rename(work / dest.name)
                if old:
                    old.rename(dest)
            raise


PARTIAL_SUFFIXES = (".part", ".tmp", ".downloading", ".crdownload", ".!qb", ".aria2", ".partial", ".!ut")
VIDEO_EXTENSIONS = set(
    ".mp4 .avi .rmvb .wmv .mov .mkv .webm .iso .mpg .mpeg .m4v .ts .flv .strm .vob .m2ts .m2t .mts .rm .asf .divx .3gp .ogv .f4v .mxf .bdmv .ifo .m3u8 .h264 .h265 .hevc .av1 .mks .mka .y4m .m4s .dvr-ms .wtv .ogm .mpv .dv .m2v .mp2v .3g2 .bik .fli .qt .rmv .vdr".split()
)


def clean_dirs(visited, root, protected, opts, extensions, now, report):
    """Only consider complete, stable subtrees visited by the scanner, never filtered job counts."""
    mode = opts["no_video_cleanup"]
    if mode == "off" or not visited:
        return
    cutoff = now - opts["no_video_age"] * 60
    eligible = set()
    for parent in reversed(visited):
        if any(part.lower().endswith(PARTIAL_SUFFIXES) for part in parent.relative_to(root).parts):
            continue
        if parent == root or any(parent.is_relative_to(p) or p.is_relative_to(parent) for p in protected):
            continue
        try:
            if parent.resolve() != parent or parent.stat().st_mtime > cutoff:
                continue
            entries = list(parent.iterdir())
            if mode == "empty":
                if not entries:
                    parent.rmdir()
                    report("移除空目录 " + str(parent))
                continue
            if mode != "trash":
                continue
            for f in entries:
                if (
                    f.is_symlink()
                    or f.name.startswith(".")
                    or f.name.lower().endswith(PARTIAL_SUFFIXES)
                    or f.stat().st_mtime > cutoff
                ):
                    break
                if f.is_dir():
                    if f not in eligible:
                        break
                elif not f.is_file() or f.suffix.lower() in VIDEO_EXTENSIONS | extensions:
                    break
            else:
                eligible.add(parent)
        except OSError:
            continue
    if not eligible:
        return
    trash = root / ".mdcx-no-video"
    if trash.is_symlink() or trash.resolve() != trash or trash in protected:
        return
    for parent in sorted(eligible):
        if parent.parent in eligible:
            continue
        try:
            if parent.resolve() != parent or parent.stat().st_mtime > cutoff:
                continue
            trash.mkdir(exist_ok=True)
            dest = Path(tempfile.mkdtemp(dir=trash)) / parent.relative_to(root)
            dest.parent.mkdir(parents=True, exist_ok=True)
            parent.rename(dest)
            report(f"无视频目录移入回收站 {parent} → {dest}")
        except OSError as exc:
            report(f"无视频目录清理失败 {parent} · {exc}")
