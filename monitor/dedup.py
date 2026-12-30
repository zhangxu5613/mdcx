"""Compare stable inputs to live, successfully published hard links only."""

import hashlib
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from . import organize
else:
    import organize


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS published(job INTEGER PRIMARY KEY, bytes INTEGER);
    CREATE INDEX IF NOT EXISTS published_size ON published(bytes);
    CREATE TABLE IF NOT EXISTS fingerprints(signature TEXT, kind TEXT, stamp TEXT, digest TEXT,
        PRIMARY KEY(signature,kind));
    CREATE TABLE IF NOT EXISTS matches(job INTEGER PRIMARY KEY, original INTEGER, method TEXT,
        bytes INTEGER, at REAL, archive TEXT, bypass INTEGER DEFAULT 0);
    CREATE TRIGGER IF NOT EXISTS forget_match AFTER DELETE ON jobs BEGIN
      DELETE FROM matches WHERE job=OLD.id;
      DELETE FROM published WHERE job=OLD.id;
    END;
    """)
    for row in db.execute("""SELECT id,signature FROM jobs WHERE status='success' AND result!=''
                             AND id NOT IN (SELECT job FROM published)""").fetchall():
        index(db, row)


def index(db, row):
    db.execute("INSERT OR REPLACE INTO published VALUES(?,?)", (row["id"], int(row["signature"].split(":")[2])))


def digest(p, kind):
    if kind == "frames":
        return frames(p)
    h = hashlib.sha256()
    with p.open("rb") as f:
        if kind == "sample":
            size = p.stat().st_size
            for pos in (0, max(0, (size - 1048576) // 2), max(0, size - 1048576)):
                f.seek(pos)
                h.update(f.read(1048576))
        else:
            for block in iter(lambda: f.read(2**20), b""):
                h.update(block)
    return h.hexdigest()


def frames(p):
    def run(program, *args):
        return subprocess.check_output(
            [
                program,
                "-v",
                "error",
                "-protocol_whitelist",
                "file",
                "-format_whitelist",
                "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts,flv,asf,rm",
                *args,
            ],
            stderr=subprocess.DEVNULL,
            timeout=15,
        )

    try:
        duration = float(run("ffprobe", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)))
        if not 0 < duration < 86400:
            return ""
        values = [str(round(duration))]
        for part in (0.2, 0.5, 0.8):
            buf = run(
                "ffmpeg",
                "-nostdin",
                "-threads",
                "1",
                "-ss",
                str(duration * part),
                "-i",
                str(p),
                "-frames:v",
                "1",
                "-vf",
                "scale=9:8",
                "-pix_fmt",
                "gray",
                "-f",
                "rawvideo",
                "-",
            )
            if len(buf) != 72 or max(buf) - min(buf) < 16:
                return ""
            values.append(str(sum((buf[i] > buf[i + 1]) << i for i in range(71) if i % 9 != 8)))
        return ",".join(values)
    except (OSError, ValueError, subprocess.SubprocessError):
        return ""


def similar(x, y):
    if not x or not y:
        return False
    a, b = [list(map(int, s.split(","))) for s in (x, y)]
    return abs(a[0] - b[0]) <= 2 and all((i ^ j).bit_count() <= 6 for i, j in zip(a[1:], b[1:], strict=True))


def find(database, signature, row, root, opts):
    src = Path(row["source"])
    size = src.stat().st_size
    with database() as db:
        if db.execute("SELECT 1 FROM matches WHERE job=? AND bypass=1", (row["id"],)).fetchone():
            return None
        sql = """SELECT j.*,p.bytes FROM published p CROSS JOIN jobs j ON j.id=p.job
               WHERE j.config=? AND j.status='success' AND j.result!=''"""
        args = [row["config"]]
        if not opts["dedup_visual"]:
            sql += " AND p.bytes=?"
            args.append(size)
        candidates = db.execute(
            sql + " ORDER BY p.bytes=? DESC, j.signature=? DESC,j.id", (*args, size, row["signature"])
        ).fetchall()

    def cached(job, kind):
        p = Path(job["result"] if job != row else job["source"])
        sig = (job["output_signature"] or job["signature"]) if job != row else row["signature"]
        stamp = str(p.stat().st_ctime_ns)
        if not organize.valid(p, job["source"], job["mode"] if job != row else "hardlink", sig):
            raise ValueError("文件已变化")
        with database() as db:
            hit = db.execute(
                "SELECT digest FROM fingerprints WHERE signature=? AND kind=? AND stamp=?", (sig, kind, stamp)
            ).fetchone()
        if hit:
            return hit[0]
        value = digest(p, kind)
        if signature(p) != sig or str(p.stat().st_ctime_ns) != stamp:
            raise ValueError("读取期间文件已变化")
        with database() as db:
            db.execute("INSERT OR REPLACE INTO fingerprints VALUES(?,?,?,?)", (sig, kind, stamp, value))
        return value

    def valid(p, old):
        return (
            (p.is_relative_to(root) or (old["mode"] == "inplace" and p == Path(old["source"])))
            and organize.valid(p, old["source"], old["mode"], old["output_signature"] or old["signature"])
            and (
                opts.get("video_only")
                or not opts.get("write_nfo", True)
                or any(f.is_file() and not f.is_symlink() for f in p.parent.glob("*.nfo"))
            )
        )

    tentative = None
    with ThreadPoolExecutor(max_workers=opts["dedup_threads"]) as pool:
        for old in candidates:
            dest = Path(old["result"])

            def pair(kind, old=old):
                return tuple(pool.map(lambda j: cached(j, kind), (row, old)))

            try:
                if old["id"] == row["id"] or not valid(dest, old):
                    continue
                method = None
                if opts["dedup_inode"] and dest.samefile(src):
                    method = "inode"
                elif size == old["bytes"] and (not opts["dedup_sample"] or len(set(pair("sample"))) == 1):
                    if opts["dedup_full"]:
                        if len(set(pair("full"))) == 1:
                            method = "sha256"
                    elif opts["dedup_sample"]:
                        method = "sample"
                if not method and opts["dedup_visual"] and not tentative and similar(*pair("frames")):
                    method = "frames"
                if method and valid(dest, old) and signature(src) == row["signature"]:
                    match = {"original": old["id"], "result": str(dest), "method": method, "size": size, "archive": ""}
                    if method in ("inode", "sha256"):
                        return match
                    if not tentative or method == "sample":
                        tentative = match
            except (OSError, ValueError):
                # A missing or unreadable comparison file cannot justify skipping.
                continue
    return tentative


def archive(media, src, job):
    dest = media / ".mdcx-duplicates" / str(job) / src.name
    if dest.resolve() != dest:
        raise ValueError("重复归档路径包含软链接")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        os.link(src, dest, follow_symlinks=False)
    if not dest.samefile(src):
        raise ValueError("归档已存在，未覆盖")
    return str(dest)


def finish(db, row, status, result, match):
    if status == "success" and result:
        index(db, row)
    if match:
        db.execute(
            "INSERT OR REPLACE INTO matches VALUES(?,?,?,?,?,?,0)",
            (row["id"], match["original"], match["method"], match["size"], time.time(), match["archive"]),
        )
    else:
        db.execute("UPDATE matches SET bypass=0 WHERE job=?", (row["id"],))


def listing(db, offset):
    sql = """ FROM matches m JOIN jobs j ON j.id=m.job JOIN jobs o ON o.id=m.original"""
    return {
        "total": db.execute("SELECT count(*)" + sql).fetchone()[0],
        "items": [
            dict(r)
            for r in db.execute(
                """SELECT j.id,j.source,j.status,o.source AS first_path,o.result,
        m.original,m.method,m.bytes,m.at,m.archive"""
                + sql
                + " ORDER BY m.at DESC LIMIT 50 OFFSET ?",
                (offset,),
            )
        ],
    }
