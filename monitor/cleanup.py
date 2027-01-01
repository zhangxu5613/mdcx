"""Resolve tracked failures only after a verified publication."""

import os
import time
from pathlib import Path

if __package__:
    from . import dedup, organize
else:
    import dedup
    import organize


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS retries(job INTEGER PRIMARY KEY,source TEXT,result TEXT,note TEXT,at REAL,task INTEGER);
    CREATE TRIGGER IF NOT EXISTS forget_retry AFTER DELETE ON jobs BEGIN
        DELETE FROM retries WHERE job=OLD.id;
    END;
    """)
    if "task" not in {r[1] for r in db.execute("PRAGMA table_info(retries)")}:
        db.execute("ALTER TABLE retries ADD COLUMN task INTEGER")
    for field, default in (("mode", "hardlink"), ("engine", "normal")):
        if field not in {r[1] for r in db.execute("PRAGMA table_info(retries)")}:
            db.execute(f"ALTER TABLE retries ADD COLUMN {field} TEXT DEFAULT '{default}'")
    db.execute("DROP VIEW IF EXISTS job_history")
    db.execute("""
    CREATE VIEW job_history AS
      SELECT id,source,status,changed,result,note,task,mode,engine FROM jobs
      UNION ALL SELECT job,source,'resolved',at,result,note,task,mode,engine FROM retries WHERE at IS NOT NULL;
    """)


def remember(db, job):
    db.execute(
        """INSERT OR REPLACE INTO retries SELECT id,source,result,note,NULL,task,mode,engine
                  FROM jobs WHERE id=? AND status='failed'""",
        (job,),
    )


def stamp(p):
    st = p.stat()
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def prune(parent, root):
    while parent != root and parent.is_relative_to(root) and parent.resolve() == parent:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


def resolve(service, row, cfg, opts, status, result):
    if not opts["cleanup_failed"] or not result or status not in ("success", "duplicate"):
        return
    good = Path(result)
    a, b = Path(cfg["success"]), Path(cfg["failure"])
    match = cfg.get("_match")
    if status == "duplicate" and not match:
        return
    success = match["original"] if status == "duplicate" else row["id"]
    with service.database() as db:
        record = db.execute("SELECT * FROM jobs WHERE id=?", (success,)).fetchone()
        if not record:
            return
        mode = record["mode"] if status == "duplicate" else cfg["_mode"]
        target = (
            (record["output_signature"] or record["signature"]) if status == "duplicate" else cfg["_output_signature"]
        )
        if mode == "inplace":
            if good != Path(record["source"]):
                return
        elif not good.is_relative_to(a):
            return

        def valid_success():
            return organize.valid(good, record["source"], mode, target)

        failures = db.execute(
            """SELECT id,source,signature,result,mode FROM jobs
          WHERE config=? AND status='failed' AND id!=?""",
            (row["config"], row["id"]),
        ).fetchall()
        retry = db.execute("SELECT * FROM retries WHERE job=? AND at IS NULL", (row["id"],)).fetchone()
    if retry:
        failures.append({**dict(row), "result": retry["result"]})
    if not failures:
        return
    mounts = service.submounts()
    cached_stamp = None
    full = None
    sample = None
    for old in failures:
        path = Path(old["result"] or old["source"])
        linked = bool(old["result"])
        try:
            if old["signature"].split(":")[2] != target.split(":")[2]:
                continue
            if linked and (
                not path.is_relative_to(b)
                or path.name != Path(old["source"]).name
                or path.parent.name != path.stem
                or path.parent == b
            ):
                continue
            if not linked and (
                not path.is_relative_to(service.MEDIA) or any(path.is_relative_to(p) for p in service.exclusions(cfg))
            ):
                continue
            if any(path.is_relative_to(p) and p != b or good.is_relative_to(p) and p != a for p in mounts):
                continue
            if not valid_success() or (linked and old["mode"] != "hardlink"):
                continue
            if (
                opts["scrape_mode"] != "video"
                and opts.get("write_nfo", True)
                and not any(f.is_file() and not f.is_symlink() for f in good.parent.glob("*.nfo"))
            ):
                return
            if path.resolve() != path or not path.is_file() or service.signature(path) != old["signature"]:
                continue
            before = stamp(path)
            published = stamp(good)
            method = "同一硬链接"
            if before[:2] != published[:2]:
                if cached_stamp != published:
                    sample = full = None
                    cached_stamp = published
                if sample is None:
                    sample = dedup.digest(good, "sample")
                if sample != dedup.digest(path, "sample"):
                    continue
                if full is None:
                    full = dedup.digest(good, "full")
                if full != dedup.digest(path, "full"):
                    continue
                method = "SHA-256"
            with service.lock, service.database() as db:
                current = db.execute(
                    "SELECT status FROM jobs WHERE id=? AND signature=? AND config=?",
                    (old["id"], old["signature"], row["config"]),
                ).fetchone()
                same = old["id"] == row["id"]
                if not current or current[0] != ("running" if same else "failed"):
                    continue
                if not valid_success() or stamp(good) != published:
                    return
                if (
                    opts["scrape_mode"] != "video"
                    and opts.get("write_nfo", True)
                    and not any(f.is_file() and not f.is_symlink() for f in good.parent.glob("*.nfo"))
                ):
                    return
                if path.resolve() != path or stamp(path) != before:
                    continue
                action = "无失败链接"
                if linked:
                    if path.stat().st_nlink < 2:
                        action = "保留仅剩的文件"
                    else:
                        # Pin the parent and check the directory entry again without following symlinks.
                        fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
                        try:
                            st = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
                            if (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns) != before:
                                continue
                            os.unlink(path.name, dir_fd=fd)
                        finally:
                            os.close(fd)
                        action = "已清理失败链接"
                        if opts["cleanup_empty"]:
                            try:
                                prune(path.parent, b)
                            except (OSError, RuntimeError) as exc:
                                service.log(db, f"空目录保留 {path.parent} · {exc}")
                detail = f" · {action} · {method} · 关联成功 #{success} {good}"
                now = time.time()
                if same:
                    db.execute("UPDATE retries SET at=?,note=note||? WHERE job=?", (now, detail, old["id"]))
                else:
                    db.execute(
                        "UPDATE jobs SET status='resolved',changed=?,note=note||? WHERE id=?", (now, detail, old["id"])
                    )
                service.log(db, f"已解决 #{old['id']} {path}" + detail)
        except (OSError, RuntimeError, ValueError) as exc:
            with service.database() as db:
                service.log(db, f"未清理 #{old['id']} {path} · {exc}")
